"""Compilador da vista de alcance (`registro/vista-alcance.yaml`) na promoção (incidente #4498).

Deriva `casa.capacidades` e `casa.classes_legadas_escrita` diretamente da fonte única
de verdade — o catálogo vivo de `shape` lido pelo leitor único — mantendo intactos
os contratos estáticos declarados em `registro/vista-alcance.yaml` (`versao`, metadados de
`casa`, `outros_verbos` e `verificar`), conforme Política 0001 e Política 0003.

Regras de derivação:
1. Classes reservadas a outros verbos cuja morada não é `git` (hoje `tarefas` no rastreador
   e `seg`, que grava a ficha de segredo no banco da Olaria) e `segredo` nunca entram no
   alcance de escrita de `casa`; o valor do segredo mora no cofre, fora do escritor.
2. Cada capacidade já declarada em `casa.capacidades` recebe as classes da Olaria ligadas
   a ela.
3. Toda outra classe da Olaria que seja instanciável (`instanciavel != false`), não seja
   calculada de eventos (`calculada_de_eventos != true`) e não esteja reservada em
   `outros_verbos` entra em `casa.classes_legadas_escrita`, eliminando bloqueios classe a
   classe enquanto a capacidade dona não liga seu próprio escritor.
4. A seção `permitido` sai das fichas de `verbo` e de `substrato` (incidente #4557): cada
   ficha declara `permitido` (`todos` ou `granular`), e a vista leva o valor de cada uma. O
   verbo com `todos` escreve e lê sem a conferência verbo × classe no leitor-escritor. O que
   libera a escrita deixa de ser o `aceita_escrever` escrito à mão em `outros_verbos`, que
   segue só como regime e morada de cada classe. A ficha sem o campo conta como `granular`.
5. O artefato grava metadados de procedência (`fornada`, `sha`, `compilado_em`, `digest`)
   e troca o arquivo atomicamente; em falha, não altera o arquivo existente.

Códigos de saída:
- 0: vista compilada e gravada (ou validada em `--ensaio`)
- 2: erro de argumentos de linha de comando
- 3: Olaria indisponível, segredo ausente ou resposta sem catálogo
- 4: `registro/vista-alcance.yaml` base inválido ou capacidade declarada sem classes
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Auto-reexec no Python do venv harness quando chamado pelo python3 do sistema sem PyYAML.
try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover
    _VENV_PY = (
        Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
        / "venv"
        / "harness"
        / "bin"
        / "python"
    )
    if _VENV_PY.is_file() and Path(sys.executable).resolve() != _VENV_PY.resolve():
        os.execv(str(_VENV_PY), [str(_VENV_PY), *sys.argv])
    raise

from projecoes.compilador import (
    _abrir_cliente_leitor,
    _contexto_compilador,
    _ler_classe_pelo_leitor,
)

SAIDA_OK = 0
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
SAIDA_COMPILACAO = 4
PERMITIDO_VALORES = frozenset({"todos", "granular"})
PERMITIDO_PADRAO = "granular"
_CABECALHO_YAML = (
    "# registro/vista-alcance.yaml — espelho derivado da vista de alcance na release (Política 0001).\n"
    "#\n"
    "# Fonte única lida por platafirma-leitor-escritor@escrita/portao.py e @leitura/resolvedor.py e por lib/verificador/portoes.py\n"
    "# sem chamada de rede no arranque. Compilado do catálogo vivo de shapes da Olaria na promoção\n"
    "# (`python -m vista_alcance.gerar`); não remende classes à mão sem recompilar.\n"
)


class ErroOlariaIndisponivel(RuntimeError):
    """Olaria inacessível, sem credencial ou devolveu resposta inválida."""


class ErroCompilacaoVista(RuntimeError):
    """Base de vista-alcance inválida ou catálogo inconsistente (saída 4)."""


@dataclass(frozen=True, slots=True)
class DadosCatalogoShapes:
    """Recorte do catálogo de `shape` lido da Olaria."""

    fornada: str
    shapes: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True, slots=True)
class DadosPermitido:
    """Fichas de `verbo` e de `substrato`, cada uma com o dado `permitido`."""

    verbos: tuple[Mapping[str, Any], ...] = ()
    substratos: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class OpcoesCompilacaoVista:
    """Opções de execução da compilação de `registro/vista-alcance.yaml`."""

    saida: Path | None = None
    ensaio: bool = False
    consultar_shapes: Callable[[], DadosCatalogoShapes] | None = None
    consultar_permitido: Callable[[], DadosPermitido] | None = None
    compilado_em: str | None = None


@dataclass(frozen=True, slots=True)
class ResultadoCompilacaoVista:
    """Resumo imutável da compilação da vista de alcance."""

    fornada: str
    digest: str
    caminho: Path
    total_capacidades: int
    total_legadas: int
    total_classes_casa: int


def _digest_canonico(dados: Mapping[str, Any]) -> str:
    serializado = json.dumps(dados, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serializado.encode("utf-8")).hexdigest()


def _gravar_texto_atomico(destino: Path, texto: str) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_nome = tempfile.mkstemp(
        prefix=f".{destino.name}.",
        suffix=".tmp",
        dir=str(destino.parent),
    )
    tmp_path = Path(tmp_nome)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as arq:
            arq.write(texto)
            arq.flush()
            os.fsync(arq.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, destino)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _extrair_shapes_yaml(texto_yaml: str) -> tuple[str, tuple[dict[str, Any], ...]]:
    try:
        carregado = yaml.safe_load(texto_yaml) if texto_yaml else {}
    except yaml.YAMLError as exc:
        raise ErroOlariaIndisponivel(f"YAML inválido devolvido pela Olaria para shape: {exc}") from exc

    if isinstance(carregado, Mapping):
        brutos = carregado.get("classes") or carregado.get("fichas") or ()
    elif isinstance(carregado, list):
        brutos = carregado
    else:
        brutos = ()

    if not isinstance(brutos, Sequence) or isinstance(brutos, (str, bytes)):
        raise ErroOlariaIndisponivel("resposta da Olaria para shape não trouxe lista de classes")

    shapes: list[dict[str, Any]] = []
    fornada = ""
    for item in brutos:
        if not isinstance(item, Mapping):
            continue
        slug = str(item.get("slug") or item.get("chave") or "").strip().removeprefix("shape:")
        if not slug:
            continue
        normalizado = dict(item)
        normalizado["slug"] = slug
        shapes.append(normalizado)
        if not fornada and item.get("versao"):
            fornada = str(item["versao"]).strip()
    if not shapes:
        raise ErroOlariaIndisponivel("catálogo de shape na Olaria veio vazio")
    return fornada, tuple(shapes)


def consultar_shapes_olaria(env: Mapping[str, str] | None = None) -> DadosCatalogoShapes:
    """Consulta todas as `shape` do catálogo vivo pelo leitor único (política 0012)."""
    del env
    try:
        leitor = _abrir_cliente_leitor()
        fornada, brutos = _ler_classe_pelo_leitor(leitor, _contexto_compilador(), "shape")
    except Exception as exc:  # noqa: BLE001
        raise ErroOlariaIndisponivel(f"leitor único indisponível ao ler shape: {exc}") from exc

    shapes: list[dict[str, Any]] = []
    for item in brutos:
        slug = str(item.get("slug") or item.get("chave") or "").strip().removeprefix("shape:")
        if not slug:
            continue
        normalizado = dict(item)
        normalizado["slug"] = slug
        shapes.append(normalizado)
    if not shapes:
        raise ErroOlariaIndisponivel("catálogo de shape no leitor único veio vazio")
    return DadosCatalogoShapes(fornada=fornada or "desconhecida", shapes=tuple(shapes))


def consultar_permitido_olaria(env: Mapping[str, str] | None = None) -> DadosPermitido:
    """Consulta as fichas de `verbo` e de `substrato` pelo leitor único (política 0012)."""
    del env
    try:
        leitor = _abrir_cliente_leitor()
        ctx = _contexto_compilador()
        _, verbos = _ler_classe_pelo_leitor(leitor, ctx, "verbo")
        _, substratos = _ler_classe_pelo_leitor(leitor, ctx, "substrato")
    except Exception as exc:  # noqa: BLE001
        raise ErroOlariaIndisponivel(f"leitor único indisponível ao ler verbo e substrato: {exc}") from exc
    if not verbos:
        raise ErroOlariaIndisponivel("o leitor único não devolveu nenhuma ficha de verbo")
    return DadosPermitido(verbos=tuple(verbos), substratos=tuple(substratos))


def _valor_permitido(ficha: Mapping[str, Any], onde: str) -> str:
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
    valor = dados.get("permitido", ficha.get("permitido"))
    if isinstance(valor, list) and len(valor) == 1:
        valor = valor[0]
    if valor is None or valor == "":
        return PERMITIDO_PADRAO
    texto = str(valor).strip().removeprefix("permitido:")
    if texto not in PERMITIDO_VALORES:
        raise ErroCompilacaoVista(
            f"{onde} declara permitido {valor!r}; valores aceitos: {', '.join(sorted(PERMITIDO_VALORES))}"
        )
    return texto


def derivar_permitido(dados: DadosPermitido) -> dict[str, dict[str, str]]:
    """Mapas `verbos` (slug) e `substratos` (chave) com o valor de `permitido`, em ordem de chave."""
    saida: dict[str, dict[str, str]] = {}
    for secao, prefixo, fichas in (
        ("verbos", "verbo:", dados.verbos),
        ("substratos", "", dados.substratos),
    ):
        mapa: dict[str, str] = {}
        for ficha in fichas:
            chave = str(ficha.get("chave") or ficha.get("slug") or "").strip()
            if not chave:
                continue
            mapa[chave.removeprefix(prefixo) if prefixo else chave] = _valor_permitido(ficha, chave)
        saida[secao] = dict(sorted(mapa.items()))
    return saida


def _classes_reservadas(outros_verbos: Mapping[str, Any]) -> frozenset[str]:
    """Classes reservadas a verbos de morada não-git (ex.: rastreador, cofre) + `segredo`."""
    reservadas: set[str] = {"segredo"}
    for nome_verbo, spec in outros_verbos.items():
        if not isinstance(spec, Mapping):
            raise ErroCompilacaoVista(f"outros_verbos.{nome_verbo} deve ser um objeto")
        if str(spec.get("morada") or "").strip() == "git":
            continue
        classes = spec.get("classes")
        if not isinstance(classes, list) or not all(isinstance(c, str) and c.strip() for c in classes):
            raise ErroCompilacaoVista(f"outros_verbos.{nome_verbo}.classes deve ser lista de nomes")
        reservadas.update(c.strip() for c in classes)
    return frozenset(reservadas)


def _validar_base_vista(
    base: Mapping[str, Any],
) -> tuple[int, Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]]:
    versao = base.get("versao")
    if isinstance(versao, bool) or not isinstance(versao, int) or versao <= 0:
        raise ErroCompilacaoVista(f"versao inválida na base: {versao!r}")
    casa_base = base.get("casa")
    outros_base = base.get("outros_verbos")
    if not isinstance(casa_base, Mapping) or not isinstance(outros_base, Mapping):
        raise ErroCompilacaoVista("base de vista-alcance deve declarar as seções `casa` e `outros_verbos`")
    caps_base = casa_base.get("capacidades")
    if not isinstance(caps_base, Mapping) or not caps_base:
        raise ErroCompilacaoVista("base de vista-alcance deve declarar `casa.capacidades` não vazio")
    return versao, casa_base, caps_base, outros_base


def _classificar_shapes(
    shapes: Sequence[Mapping[str, Any]],
    caps_declaradas: Sequence[str],
    reservadas: frozenset[str],
) -> tuple[dict[str, list[str]], list[str]]:
    por_capacidade: dict[str, set[str]] = {cap: set() for cap in caps_declaradas}
    elegiveis_legadas: set[str] = set()

    for shape in shapes:
        slug = str(shape.get("slug") or "").strip()
        if not slug or slug in reservadas:
            continue
        cap = str(shape.get("capacidade") or "").strip().removeprefix("capacidade:").strip()
        if cap in por_capacidade:
            por_capacidade[cap].add(slug)
        elif shape.get("instanciavel") is not False and shape.get("calculada_de_eventos") is not True:
            elegiveis_legadas.add(slug)

    capacidades_out: dict[str, list[str]] = {}
    em_capacidades: set[str] = set()
    for cap in caps_declaradas:
        itens = sorted(por_capacidade[cap])
        if not itens:
            raise ErroCompilacaoVista(
                f"capacidade declarada `casa.capacidades.{cap}` ficou sem nenhuma classe na Olaria"
            )
        capacidades_out[cap] = itens
        em_capacidades.update(itens)

    return capacidades_out, sorted(elegiveis_legadas - em_capacidades - reservadas)


_CLASSES_CATALOGO_BANCO = frozenset(
    {"shape", "dicionario", "tipo-de-ligacao", "axioma", "tipo-de-evento"}
)
_RE_MARCADORES_MOLDE = re.compile(r"<[^<>/]+>(?:[/-]<[^<>/]+>)*")
# A referência de classe mora fora das pastas de instância e não sai do molde de nenhuma shape (DT 1803).
_MOLDE_REFERENCIA_DE_CLASSE = "referencias/classes/<slug>.md"
# Verbete de valor de dicionário mora em verbetes/<dicionario>/<valor>.md (dt-2028).
_MOLDE_VERBETE_DICIONARIO = "verbetes/<dicionario>/<valor>.md"
# Referência de interface de verbo mora em referencias/instancias/interface-de-verbo/<slug>.md sem shape na Olaria (pe-2115).
_MOLDE_INTERFACE_DE_VERBO = "referencias/instancias/interface-de-verbo/<slug>.md"


def _normalizar_molde_casa(raw: object, slug: str) -> str | None:
    if not isinstance(raw, str):
        return None
    molde = raw.split(",", 1)[0].strip()
    prefixos = (f"instancias/{slug}/", f"referencias/instancias/{slug}/")
    if not molde.startswith(prefixos) or not molde.endswith(".md") or "<" not in molde:
        return None
    fixo = molde[: molde.index("<")]
    resto = molde[len(fixo) : -len(".md")]
    if not fixo.endswith(f"/{slug}/") or not _RE_MARCADORES_MOLDE.fullmatch(resto):
        return None
    return molde


def _extrair_molde_secao(raw: object, slug: str) -> str | None:
    entradas: list[Mapping[str, Any]] = []
    if isinstance(raw, Mapping):
        entradas.append(raw)
    elif isinstance(raw, list):
        entradas.extend(it for it in raw if isinstance(it, Mapping))
    for item in entradas:
        molde = _normalizar_molde_casa(item.get("endereco"), slug)
        if molde is not None:
            return molde
    return None


def _molde_de_shape(shape: Mapping[str, Any], slug: str) -> str | None:
    return _extrair_molde_secao(shape.get("golden"), slug) or _extrair_molde_secao(
        shape.get("referencia"), slug
    )


def _moldes_git_de_shape(shape: Mapping[str, Any], slug: str) -> str | dict[str, str] | None:
    molde_golden = _extrair_molde_secao(shape.get("golden"), slug)
    molde_ref = _extrair_molde_secao(shape.get("referencia"), slug)
    moldes: dict[str, str] = {}
    if molde_golden:
        moldes["golden"] = molde_golden
        if slug == "figura" and molde_golden.endswith(".md"):
            moldes["html"] = f"{molde_golden[:-3]}.html"
    if molde_ref:
        moldes["referencia"] = molde_ref
    if len(moldes) > 1:
        return moldes
    return next(iter(moldes.values()), None)


def derivar_moldes_documento(
    shapes: Sequence[Mapping[str, Any]],
    reservadas: frozenset[str],
) -> dict[str, str]:
    """Deriva o mapa ordenado `classe -> molde .md em platafirma-casa` a partir das shapes (DT 1636)."""
    moldes: dict[str, str] = {}
    for shape in shapes:
        slug = str(shape.get("slug") or "").strip()
        if not slug or slug in reservadas:
            continue
        molde = (
            _extrair_molde_secao(shape.get("referencia"), slug)
            if slug in _CLASSES_CATALOGO_BANCO
            else _molde_de_shape(shape, slug)
        )
        if molde is not None:
            moldes[slug] = molde
    return dict(sorted(moldes.items()))


def derivar_moradas_casa(
    casa_base: Mapping[str, Any],
    shapes: Sequence[Mapping[str, Any]],
    reservadas: frozenset[str],
) -> list[dict[str, Any]]:
    """Deriva `casa.moradas` (morada `git`, regime `comum`) a partir dos moldes das shapes (#4761)."""
    moldes_git: dict[str, str | dict[str, str]] = {}
    for shape in shapes:
        slug = str(shape.get("slug") or "").strip()
        if not slug or slug in reservadas:
            continue
        entrada: str | dict[str, str] | None = (
            _extrair_molde_secao(shape.get("referencia"), slug)
            if slug in _CLASSES_CATALOGO_BANCO
            else _moldes_git_de_shape(shape, slug)
        )
        if entrada is not None:
            moldes_git[slug] = entrada
    moldes_git.setdefault("shape", _MOLDE_REFERENCIA_DE_CLASSE)
    moldes_git.setdefault("verbete", _MOLDE_VERBETE_DICIONARIO)
    moldes_git.setdefault("interface-de-verbo", _MOLDE_INTERFACE_DE_VERBO)

    outras_moradas: list[dict[str, Any]] = []
    base_git: Mapping[str, Any] = {}
    brutas = casa_base.get("moradas")
    if isinstance(brutas, Sequence) and not isinstance(brutas, (str, bytes)):
        for item in brutas:
            if not isinstance(item, Mapping):
                continue
            if str(item.get("morada") or "").strip() == "git":
                base_git = item
            else:
                outras_moradas.append(dict(item))

    if not moldes_git:
        return outras_moradas

    formas_raw = base_git.get("formas_suportadas")
    formas = (
        [str(f).strip() for f in formas_raw if str(f).strip()]
        if isinstance(formas_raw, Sequence) and not isinstance(formas_raw, (str, bytes))
        else []
    ) or ["gravar"]
    morada_git: dict[str, Any] = {
        "regime": str(base_git.get("regime") or "comum").strip(),
        "morada": "git",
        "formas_suportadas": formas,
        "moldes": dict(sorted(moldes_git.items())),
    }
    return [morada_git, *outras_moradas]


def _derivar_verificar(
    verificar_base: object,
    casa_out: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Mantém o bloco `verificar` sincronizado com as classes derivadas de `casa` (DT 1862)."""
    if not isinstance(verificar_base, Mapping):
        return None
    saida: dict[str, Any] = {}
    outras_alcancas: set[str] = set()
    for nome_verbo, cfg in verificar_base.items():
        verbo = str(nome_verbo).strip()
        if isinstance(cfg, Mapping):
            copia = dict(cfg)
            alc = cfg.get("alcanca")
            if isinstance(alc, list):
                itens = [str(c).strip() for c in alc if str(c).strip()]
                copia["alcanca"] = itens
                if verbo.lower() != "casa":
                    outras_alcancas.update(itens)
            saida[verbo] = copia
        else:
            saida[verbo] = cfg

    cfg_casa = saida.get("casa")
    if isinstance(cfg_casa, dict) and isinstance(cfg_casa.get("alcanca"), list):
        base_casa: list[str] = list(cfg_casa["alcanca"])
        existentes = set(base_casa)
        classes_casa: set[str] = set()
        caps = casa_out.get("capacidades")
        if isinstance(caps, Mapping):
            for lista in caps.values():
                if isinstance(lista, list):
                    classes_casa.update(str(c).strip() for c in lista if str(c).strip())
        legadas = casa_out.get("classes_legadas_escrita")
        if isinstance(legadas, list):
            classes_casa.update(str(c).strip() for c in legadas if str(c).strip())
        moradas = casa_out.get("moradas")
        if isinstance(moradas, list):
            for morada in moradas:
                moldes = morada.get("moldes") if isinstance(morada, Mapping) else None
                if isinstance(moldes, Mapping):
                    classes_casa.update(str(c).strip() for c in moldes if str(c).strip())
        novas = sorted(classes_casa - existentes - outras_alcancas)
        if novas:
            cfg_casa["alcanca"] = [*base_casa, *novas]
    return saida


def derivar_vista_alcance(
    base: Mapping[str, Any],
    catalogo: DadosCatalogoShapes,
    *,
    sha: str,
    compilado_em: str | None = None,
    permitido: DadosPermitido | None = None,
) -> dict[str, Any]:
    """Deriva o documento completo de `vista-alcance.yaml` preservando contratos estáticos."""
    versao, casa_base, caps_base, outros_base = _validar_base_vista(base)
    reservadas = _classes_reservadas(outros_base)
    caps_nomes = [str(c) for c in caps_base]
    capacidades_out, legadas_out = _classificar_shapes(catalogo.shapes, caps_nomes, reservadas)
    documentos_out = derivar_moldes_documento(catalogo.shapes, reservadas)
    moradas_out = derivar_moradas_casa(casa_base, catalogo.shapes, reservadas)

    casa_out: dict[str, Any] = {
        "verbo_dono": str(casa_base.get("verbo_dono") or "").strip(),
        "variantes": list(casa_base.get("variantes") or []),
        "regime": str(casa_base.get("regime") or "").strip(),
        "morada": str(casa_base.get("morada") or "").strip(),
        "formas_suportadas": list(casa_base.get("formas_suportadas") or []),
        "capacidades": capacidades_out,
        "classes_legadas_escrita": legadas_out,
    }
    if moradas_out:
        casa_out["moradas"] = moradas_out
    if not casa_out["verbo_dono"] or not casa_out["regime"] or not casa_out["morada"]:
        raise ErroCompilacaoVista("seção `casa` incompleta na base de vista-alcance")

    verificar_out = _derivar_verificar(base.get("verificar"), casa_out)
    corpo_sem_proc: dict[str, Any] = {
        "versao": versao,
        "casa": casa_out,
        "outros_verbos": dict(outros_base),
    }
    if verificar_out is not None:
        corpo_sem_proc["verificar"] = verificar_out
    permitido_out = derivar_permitido(permitido) if permitido is not None else None
    if permitido_out is not None:
        corpo_sem_proc["permitido"] = permitido_out
    if documentos_out:
        corpo_sem_proc["documentos"] = documentos_out

    digest = _digest_canonico(corpo_sem_proc)
    agora = compilado_em or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    resultado: dict[str, Any] = {
        "versao": versao,
        "procedencia": {
            "fonte": "olaria:shape",
            "fornada": catalogo.fornada,
            "sha": sha,
            "compilado_em": agora,
            "digest": digest,
        },
        "casa": casa_out,
        "outros_verbos": dict(outros_base),
    }
    if verificar_out is not None:
        resultado["verificar"] = verificar_out
    if permitido_out is not None:
        resultado["permitido"] = permitido_out
    if documentos_out:
        resultado["documentos"] = documentos_out
    return resultado


def compilar_vista_alcance(
    *,
    arvore: Path,
    sha: str,
    opcoes: OpcoesCompilacaoVista | None = None,
) -> ResultadoCompilacaoVista:
    """Lê a base em `<arvore>/registro/vista-alcance.yaml`, deriva da Olaria e grava atomicamente."""
    cfg = opcoes or OpcoesCompilacaoVista()
    origem = arvore / "registro" / "vista-alcance.yaml"
    destino = origem if cfg.saida is None else cfg.saida

    try:
        bruto = origem.read_text(encoding="utf-8")
    except OSError as exc:
        raise ErroCompilacaoVista(f"não foi possível ler {origem}: {exc}") from exc

    try:
        base = yaml.safe_load(bruto)
    except yaml.YAMLError as exc:
        raise ErroCompilacaoVista(f"YAML inválido em {origem}: {exc}") from exc

    if not isinstance(base, Mapping):
        raise ErroCompilacaoVista(f"topo de {origem} deve ser um objeto YAML")

    leitor = cfg.consultar_shapes or consultar_shapes_olaria
    catalogo = leitor()
    leitor_permitido = cfg.consultar_permitido or consultar_permitido_olaria
    derivado = derivar_vista_alcance(
        base,
        catalogo,
        sha=sha,
        compilado_em=cfg.compilado_em,
        permitido=leitor_permitido(),
    )

    if not cfg.ensaio:
        texto = _CABECALHO_YAML + yaml.safe_dump(
            derivado,
            allow_unicode=True,
            sort_keys=False,
        )
        _gravar_texto_atomico(destino, texto)

    caps = derivado["casa"]["capacidades"]
    legadas = derivado["casa"]["classes_legadas_escrita"]
    total_caps = sum(len(v) for v in caps.values())
    return ResultadoCompilacaoVista(
        fornada=catalogo.fornada,
        digest=str(derivado["procedencia"]["digest"]),
        caminho=destino,
        total_capacidades=total_caps,
        total_legadas=len(legadas),
        total_classes_casa=total_caps + len(legadas),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vista_alcance.gerar",
        description="Compila registro/vista-alcance.yaml a partir do catálogo de shapes da Olaria.",
    )
    parser.add_argument("--arvore", required=True, help="Raiz da árvore do harness.")
    parser.add_argument("--sha", required=True, help="SHA do commit sendo promovido.")
    parser.add_argument(
        "--saida",
        default=None,
        help="Caminho alternativo de saída (default: <arvore>/registro/vista-alcance.yaml).",
    )
    parser.add_argument("--ensaio", action="store_true", help="Valida e deriva sem gravar no disco.")
    try:
        ns = parser.parse_args(argv)
    except SystemExit as exc:
        return SAIDA_USO if exc.code != 0 else SAIDA_OK

    try:
        res = compilar_vista_alcance(
            arvore=Path(ns.arvore),
            sha=str(ns.sha),
            opcoes=OpcoesCompilacaoVista(
                saida=Path(ns.saida) if ns.saida else None,
                ensaio=bool(ns.ensaio),
            ),
        )
    except ErroOlariaIndisponivel as exc:
        sys.stderr.write(f"vista-alcance: dependência indisponível: {exc}\n")
        return SAIDA_DEPENDENCIA
    except ErroCompilacaoVista as exc:
        sys.stderr.write(f"vista-alcance: recusa: {exc}\n")
        return SAIDA_COMPILACAO

    prefixo = "ensaio" if ns.ensaio else "compilada"
    sys.stdout.write(
        f"vista-alcance: {prefixo} · {res.total_classes_casa} classes "
        f"({res.total_capacidades} capacidades, {res.total_legadas} legadas) "
        f"· fornada {res.fornada}\n"
    )
    return SAIDA_OK


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
