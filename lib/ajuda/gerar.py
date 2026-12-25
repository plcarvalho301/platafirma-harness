"""Compilador da ajuda dos verbos e do mapa de alcance para `registro/ajuda/`.

Invocado por `release promover` ao materializar uma revisão de `platafirma-harness`:
1. Lê as fichas de `verbo`, `ato` e `gatilho` pelo leitor único (política 0012).
2. Lê `registro/porta.yaml`, `registro/atos.yaml` e cada `registro/verbos/<verbo>.yaml`.
3. Valida cada arquivo contra `registro/esquemas/atendente.schema.json` e confere as formas
   de ato contra o executável `bin/<verbo>`.
4. Monta a ajuda do verbo (<= 4096 B) e a ajuda de cada ato (<= 2048 B).
5. Grava atomicamente `registro/ajuda/<verbo>.yaml` e `registro/ajuda/mapa.yaml`.
6. Lista sem falhar (saída 0) verbos de `porta.yaml` ainda sem ficha ou sem `alcanca`.

Códigos de saída:
- 0: todos os artefatos validados e gravados (ou validados em `--ensaio`)
- 2: erro de argumentos de linha de comando
- 3: Olaria indisponível ou segredo ausente
- 4: esquema inválido, teto de bytes estourado ou divergência contra o executável
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Auto-reexec no Python do venv harness quando chamado pelo python3 do sistema sem PyYAML.
try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover
    _VENV_PY = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current")) / "venv" / "harness" / "bin" / "python"
    if _VENV_PY.is_file() and Path(sys.executable).resolve() != _VENV_PY.resolve():
        os.execv(str(_VENV_PY), [str(_VENV_PY), *sys.argv])
    raise

from .baldes import montar_ajuda_dos_baldes
from .degraus import (
    TETO_ATO_BYTES,
    TETO_VERBO_BYTES,
    OpcoesCarregamentoEspecificacao,
    construir_especificacao,
    ficha_verbo_legivel_na_casa,
    gravar_texto_atomico,
    montar_ajuda_ato,
    montar_ajuda_subcomando,
    montar_ajuda_verbo,
)
from .validar_chamadores import validar_chamadores_ajuda

SAIDA_OK = 0
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
SAIDA_COMPILACAO = 4


PRAZO_OLARIA_S = 10.0
HTTP_OK = 200
_PARES_ATO_SUBCOMANDO = 2

_RE_ATOS_CABECALHO = re.compile(r"^#\s*atos\s*:\s*(.+)$", re.MULTILINE)


class ErroOlariaIndisponivel(RuntimeError):
    """Olaria não respondeu ou recusou credencial antes de compilar."""


@dataclass(frozen=True, slots=True)
class ErroCompilacaoAjuda:
    """Violação individual apurada durante a compilação da ajuda."""

    verbo: str
    degrau: str
    regra: str
    detalhe: str

    def formatar(self) -> str:
        """Formata a violação nomeando verbo, degrau e regra."""
        return f"{self.verbo} [{self.degrau}] ({self.regra}): {self.detalhe}"


class FalhaCompilacaoAjuda(RuntimeError):
    """Conjunto de violações que bloqueiam a gravação da ajuda (saída 4)."""

    def __init__(self, erros: Sequence[ErroCompilacaoAjuda]) -> None:
        self.erros = tuple(erros)
        super().__init__("; ".join(e.formatar() for e in self.erros))


@dataclass(frozen=True, slots=True)
class DadosFicharioAjuda:
    """Recorte do fichário da Olaria necessário para compilar a ajuda."""

    fornada: str
    verbos: Mapping[str, Mapping[str, Any]]
    atos: Mapping[str, Mapping[str, Any]]
    gatilhos: Mapping[str, Mapping[str, Any]]
    esquema_classes: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ContextoCompilacao:
    """Insumos compartilhados na validação de cada `registro/verbos/<verbo>.yaml`."""

    arvore: Path
    esquema: Mapping[str, Any]
    catalogo_atos: Mapping[str, Any]
    porta_dados: Mapping[str, Any]
    fichario: DadosFicharioAjuda
    casa_dir: Path | None = None
    pasta_baldes: Path | None = None


@dataclass(frozen=True, slots=True)
class ResultadoCompilacaoAjuda:
    """Resumo imutável dos artefatos gerados e das pendências do fichário."""

    fornada: str
    verbos_compilados: tuple[str, ...]
    sem_ficha: tuple[str, ...]
    sem_alcanca: tuple[str, ...]
    mapa_caminho: Path


def _digest_canonicamente(dados: Mapping[str, Any]) -> str:
    serializado = json.dumps(dados, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serializado.encode("utf-8")).hexdigest()


def _indexar_fichas_olaria(classe: str, texto_yaml: str) -> tuple[str, dict[str, dict[str, Any]]]:
    carregado = yaml.safe_load(texto_yaml) if texto_yaml else {}
    if isinstance(carregado, list):
        fichas_lista: Any = carregado
    elif isinstance(carregado, Mapping):
        fichas_lista = carregado.get("fichas") or ()
    else:
        fichas_lista = ()

    indice: dict[str, dict[str, Any]] = {}
    fornada_ficha = ""
    prefixo = f"{classe}:"
    if not isinstance(fichas_lista, Sequence) or isinstance(fichas_lista, (str, bytes)):
        return fornada_ficha, indice

    for item in fichas_lista:
        if not isinstance(item, Mapping):
            continue
        chave = str(item.get("chave") or item.get("slug") or "")
        slug = chave.removeprefix(prefixo)
        if slug:
            indice[slug] = dict(item)
            if not fornada_ficha and item.get("versao"):
                fornada_ficha = str(item["versao"])
    return fornada_ficha, indice


def _indexar_lista_fichas(classe: str, fichas: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    indice: dict[str, dict[str, Any]] = {}
    prefixo = f"{classe}:"
    for item in fichas:
        chave = str(item.get("chave") or item.get("slug") or "")
        slug = chave.removeprefix(prefixo)
        if slug:
            indice[slug] = dict(item)
    return indice


def consultar_fichario_olaria(env: Mapping[str, str] | None = None) -> DadosFicharioAjuda:
    """Consulta `verbo`, `ato`, `gatilho` e `shape` pelo leitor único (política 0012)."""
    del env
    from projecoes.compilador import (
        _abrir_cliente_leitor,
        _contexto_compilador,
        _ler_classe_pelo_leitor,
    )

    try:
        leitor = _abrir_cliente_leitor()
        ctx = _contexto_compilador()
        f_verbo, brutos_verbo = _ler_classe_pelo_leitor(leitor, ctx, "verbo")
        f_ato, brutos_ato = _ler_classe_pelo_leitor(leitor, ctx, "ato")
        f_gat, brutos_gat = _ler_classe_pelo_leitor(leitor, ctx, "gatilho")
        f_shape, brutos_shape = _ler_classe_pelo_leitor(leitor, ctx, "shape")
    except Exception as exc:
        raise ErroOlariaIndisponivel(f"leitor único indisponível ao compilar ajuda: {exc}") from exc

    verbos = _indexar_lista_fichas("verbo", brutos_verbo)
    atos = _indexar_lista_fichas("ato", brutos_ato)
    gatilhos = _indexar_lista_fichas("gatilho", brutos_gat)
    shapes = _indexar_lista_fichas("shape", brutos_shape)
    fornada = f_verbo or f_ato or f_gat or f_shape or "desconhecida"
    return DadosFicharioAjuda(
        fornada=fornada,
        verbos=verbos,
        atos=atos,
        gatilhos=gatilhos,
        esquema_classes={"classes": shapes} if shapes else None,
    )


def _resolver_ref_esquema(raiz_esquema: Mapping[str, Any], ref: str) -> Mapping[str, Any]:
    alvo: Any = raiz_esquema
    for parte in ref.removeprefix("#/").split("/"):
        alvo = alvo[parte]
    return alvo


def _validar_valor_simples(
    verbo: str,
    onde: str,
    instancia: Any,
    sub: Mapping[str, Any],
    tipo: str,
) -> list[ErroCompilacaoAjuda]:
    erros: list[ErroCompilacaoAjuda] = []
    if "enum" in sub and instancia not in sub["enum"]:
        erros.append(ErroCompilacaoAjuda(verbo, "esquema", f"enum:{onde}", f"valor {instancia!r} fora de {sub['enum']!r}"))
    if tipo == "string":
        if "minLength" in sub and len(instancia) < int(sub["minLength"]):
            erros.append(ErroCompilacaoAjuda(verbo, "esquema", f"minLength:{onde}", f"texto vazio ou curto em {onde}"))
        if "pattern" in sub and re.fullmatch(str(sub["pattern"]), instancia) is None:
            erros.append(ErroCompilacaoAjuda(verbo, "esquema", f"pattern:{onde}", f"valor {instancia!r} fora do padrão"))
    elif tipo == "integer" and "minimum" in sub and instancia < int(sub["minimum"]):
        erros.append(ErroCompilacaoAjuda(verbo, "esquema", f"minimum:{onde}", f"inteiro {instancia} < {sub['minimum']}"))
    return erros


def _validar_array_esquema(
    verbo: str,
    trilha: tuple[str | int, ...],
    instancia: Sequence[Any],
    sub: Mapping[str, Any],
    raiz_esquema: Mapping[str, Any],
) -> list[ErroCompilacaoAjuda]:
    onde = "/".join(str(p) for p in trilha) or "(raiz)"
    erros: list[ErroCompilacaoAjuda] = []
    if "minItems" in sub and len(instancia) < int(sub["minItems"]):
        erros.append(ErroCompilacaoAjuda(verbo, "esquema", f"minItems:{onde}", f"lista com menos de {sub['minItems']} item(ns)"))
    if "maxItems" in sub and len(instancia) > int(sub["maxItems"]):
        erros.append(ErroCompilacaoAjuda(verbo, "esquema", f"maxItems:{onde}", f"lista excede {sub['maxItems']} item(ns)"))
    esquema_item = sub.get("items")
    if isinstance(esquema_item, Mapping):
        for idx, elem in enumerate(instancia):
            erros.extend(_validar_no_esquema(verbo, elem, esquema_item, raiz_esquema, (*trilha, idx)))
    return erros


def _validar_objeto_esquema(
    verbo: str,
    trilha: tuple[str | int, ...],
    instancia: Mapping[str, Any],
    sub: Mapping[str, Any],
    raiz_esquema: Mapping[str, Any],
) -> list[ErroCompilacaoAjuda]:
    props = sub.get("properties") if isinstance(sub.get("properties"), Mapping) else {}
    add_props = sub.get("additionalProperties")
    erros: list[ErroCompilacaoAjuda] = []
    for obrig in sub.get("required") or ():
        if obrig not in instancia:
            onde_ob = "/".join(str(p) for p in (*trilha, obrig))
            erros.append(ErroCompilacaoAjuda(verbo, "esquema", f"required:{onde_ob}", f"campo obrigatório '{obrig}' ausente"))
    for ch, val in instancia.items():
        if ch in props:
            erros.extend(_validar_no_esquema(verbo, val, props[ch], raiz_esquema, (*trilha, ch)))
        elif add_props is False:
            onde_ch = "/".join(str(p) for p in (*trilha, ch))
            erros.append(ErroCompilacaoAjuda(verbo, "esquema", f"additionalProperties:{onde_ch}", f"chave não permitida '{ch}'"))
        elif isinstance(add_props, Mapping):
            erros.extend(_validar_no_esquema(verbo, val, add_props, raiz_esquema, (*trilha, ch)))
    return erros


def _validar_no_esquema(
    verbo: str,
    instancia: Any,
    sub: Mapping[str, Any],
    raiz_esquema: Mapping[str, Any],
    trilha: tuple[str | int, ...] = (),
) -> list[ErroCompilacaoAjuda]:
    if "$ref" in sub:
        alvo = _resolver_ref_esquema(raiz_esquema, str(sub["$ref"]))
        return _validar_no_esquema(verbo, instancia, alvo, raiz_esquema, trilha)

    onde = "/".join(str(p) for p in trilha) or "(raiz)"
    tipo = str(sub.get("type") or "")
    checar_tipo: dict[str, Callable[[Any], bool]] = {
        "object": lambda x: isinstance(x, Mapping),
        "array": lambda x: isinstance(x, list),
        "string": lambda x: isinstance(x, str),
        "boolean": lambda x: isinstance(x, bool),
        "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
    }
    if tipo in checar_tipo and not checar_tipo[tipo](instancia):
        return [ErroCompilacaoAjuda(verbo, "esquema", f"type:{onde}", f"esperado {tipo}, recebido {type(instancia).__name__}")]

    if tipo in ("string", "integer", "boolean"):
        return _validar_valor_simples(verbo, onde, instancia, sub, tipo)
    if tipo == "array":
        return _validar_array_esquema(verbo, trilha, instancia, sub, raiz_esquema)
    if tipo == "object":
        return _validar_objeto_esquema(verbo, trilha, instancia, sub, raiz_esquema)
    return []


def _extrair_atos_cabecalho_executavel(texto_bin: str) -> set[str]:
    """Extrai os atos declarados na linha `# atos:` do cabeçalho do executável."""
    cabecalho: list[str] = []
    for idx, linha in enumerate(texto_bin.splitlines(keepends=True)):
        if idx == 0 and linha.startswith("#!"):
            continue
        s = linha.strip()
        if not s.startswith("#"):
            if s == "":
                continue
            break
        cabecalho.append(linha)
    bloco = "".join(cabecalho)
    m = _RE_ATOS_CABECALHO.search(bloco)
    if not m:
        return set()
    sem_parenteses = re.sub(r"\([^)]*\)", "", m.group(1))
    partes = re.split(r"[,·]", sem_parenteses)
    return {p.strip() for p in partes if p.strip()}


def _carregar_fontes_executavel(arvore: Path, verbo: str) -> tuple[str, str]:
    caminho_bin = arvore / "bin" / verbo
    with caminho_bin.open(encoding="utf-8", errors="replace") as fh:
        texto_bin = fh.read()
    partes = [texto_bin]
    pasta_apoio = arvore / "bin" / f"_{verbo}"
    if pasta_apoio.is_dir():
        for dirpath, _, filenames in os.walk(pasta_apoio):
            base_dir = Path(dirpath)
            for nome_arq in sorted(filenames):
                arq = base_dir / nome_arq
                if arq.suffix in (".py", ".sh", ""):
                    with arq.open(encoding="utf-8", errors="replace") as fh_ap:
                        partes.append(fh_ap.read())
    return texto_bin, "\n".join(partes)


def _conferir_contra_executavel(
    arvore: Path,
    verbo: str,
    nomes_atos_yaml: Sequence[str],
    subcomandos_por_ato: Mapping[str, set[str]] | None = None,
) -> list[ErroCompilacaoAjuda]:
    try:
        texto_bin, fonte_exec = _carregar_fontes_executavel(arvore, verbo)
    except OSError as exc:
        return [ErroCompilacaoAjuda(verbo, "verbo", "executavel-ausente", f"bin/{verbo} ilegível ou ausente: {exc}")]

    erros: list[ErroCompilacaoAjuda] = []
    atos_cab = _extrair_atos_cabecalho_executavel(texto_bin)
    conjunto_yaml = set(nomes_atos_yaml)
    sub_mapa = subcomandos_por_ato or {}
    todos_subcomandos = {s for conjunto in sub_mapa.values() for s in conjunto}
    for ato_faltante in sorted(atos_cab - conjunto_yaml):
        partes_comp = ato_faltante.split()
        if (
            len(partes_comp) == _PARES_ATO_SUBCOMANDO
            and partes_comp[0] in conjunto_yaml
            and partes_comp[1] in sub_mapa.get(partes_comp[0], set())
        ):
            continue
        if len(partes_comp) == 1 and ato_faltante in todos_subcomandos:
            continue
        erros.append(
            ErroCompilacaoAjuda(
                verbo,
                f"ato:{ato_faltante}",
                "ato-ausente-no-registro",
                f"ato '{ato_faltante}' declarado em bin/{verbo} (# atos:) não consta em registro/verbos/{verbo}.yaml",
            )
        )

    for ato_decl in nomes_atos_yaml:
        padrao = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(ato_decl)}(?![A-Za-z0-9_-])")
        if padrao.search(fonte_exec) is None:
            erros.append(
                ErroCompilacaoAjuda(
                    verbo,
                    f"ato:{ato_decl}",
                    "ato-ausente-no-executavel",
                    f"ato '{ato_decl}' em registro/verbos/{verbo}.yaml não aparece no executável bin/{verbo}",
                )
            )
    return erros


def _frase_do_gatilho(gatilhos: Mapping[str, Mapping[str, Any]], verbo: str) -> str:
    ficha = gatilhos.get(verbo) or gatilhos.get(f"verbo-{verbo}")
    if not isinstance(ficha, Mapping):
        return ""
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
    for campo in ("acao-e-objeto", "frase", "descricao", "resumo"):
        valor = str(dados.get(campo) or "").strip()
        if valor:
            return valor.split("·", 1)[0].strip()
    return ""


def _lista_ligacao(ficha: Mapping[str, Any], nome_lig: str) -> list[str]:
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return []
    valor = ligs.get(nome_lig)
    if isinstance(valor, str):
        return [valor.strip()] if valor.strip() else []
    if isinstance(valor, Sequence) and not isinstance(valor, (str, bytes)):
        return [str(v).strip() for v in valor if str(v).strip()]
    return []


def _apurar_mapa_e_pendencias(
    porta_dados: Mapping[str, Any],
    fichario: DadosFicharioAjuda,
) -> tuple[dict[str, dict[str, list[str]]], tuple[str, ...], tuple[str, ...]]:
    verbos_porta = porta_dados.get("verbos")
    nomes_porta = sorted(map(str, verbos_porta.keys())) if isinstance(verbos_porta, Mapping) else []
    sem_ficha: list[str] = []
    sem_alcanca: list[str] = []
    mapa_verbos: dict[str, dict[str, list[str]]] = {}

    todos_slugs = sorted(set(nomes_porta) | set(fichario.verbos.keys()))
    for slug in todos_slugs:
        ficha = fichario.verbos.get(slug)
        if ficha is None:
            if slug in nomes_porta:
                sem_ficha.append(slug)
            continue
        aceita = sorted(s.removeprefix("ato:") for s in _lista_ligacao(ficha, "aceita"))
        alcanca = sorted(s.removeprefix("shape:").removeprefix("classe:") for s in _lista_ligacao(ficha, "alcanca"))
        mapa_verbos[slug] = {"aceita": aceita, "alcanca": alcanca}
        if slug in nomes_porta and not alcanca:
            sem_alcanca.append(slug)

    return mapa_verbos, tuple(sem_ficha), tuple(sem_alcanca)


def _compilar_um_verbo(caminho_yaml: Path, ctx: ContextoCompilacao) -> tuple[str, dict[str, Any] | None, list[ErroCompilacaoAjuda]]:
    slug = caminho_yaml.stem
    try:
        bruto = yaml.safe_load(caminho_yaml.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        return slug, None, [ErroCompilacaoAjuda(slug, "esquema", "yaml-invalido", str(exc))]

    if not isinstance(bruto, Mapping):
        return slug, None, [ErroCompilacaoAjuda(slug, "esquema", "raiz-objeto", "esperado mapeamento YAML na raiz")]

    erros = _validar_no_esquema(slug, bruto, ctx.esquema, ctx.esquema)
    if str(bruto.get("verbo") or "") != slug:
        erros.append(
            ErroCompilacaoAjuda(slug, "esquema", "slug-divergente", f"campo verbo={bruto.get('verbo')!r} difere de '{slug}.yaml'")
        )

    verbos_porta = ctx.porta_dados.get("verbos")
    retirados_porta = ctx.porta_dados.get("retirados")
    em_retirados = isinstance(retirados_porta, Mapping) and slug in retirados_porta
    if isinstance(verbos_porta, Mapping) and slug not in verbos_porta and not em_retirados:
        erros.append(
            ErroCompilacaoAjuda(slug, "verbo", "ausente-em-porta-yaml", f"verbo '{slug}' não consta em registro/porta.yaml")
        )
    if erros:
        return slug, None, erros

    frase_gat = _frase_do_gatilho(ctx.fichario.gatilhos, slug)
    ficha_verbo = ctx.fichario.verbos.get(slug)
    classes_ficha = _lista_ligacao(ficha_verbo, "alcanca") if ficha_verbo else None
    tem_ficha = bool(ficha_verbo is not None and ficha_verbo_legivel_na_casa(slug, ctx.casa_dir))
    espec = construir_especificacao(
        bruto,
        ctx.catalogo_atos,
        ctx.porta_dados,
        opcoes=OpcoesCarregamentoEspecificacao(
            frase=frase_gat or None,
            classes=classes_ficha if (bruto.get("multiclasse") and classes_ficha) else None,
            tem_ficha=tem_ficha,
        ),
    )

    subcomandos_por_ato = _subcomandos_por_ato(bruto)
    erros.extend(_conferir_contra_executavel(ctx.arvore, slug, [a.nome for a in espec.atos], subcomandos_por_ato))
    ajuda_verbo, ajuda_atos, erros_teto = _montar_ajuda_e_validar_tetos(slug, espec)
    erros.extend(erros_teto)
    if erros:
        return slug, None, erros

    corpo_sem_proc: dict[str, Any] = {
        "verbo": slug,
        "frase": espec.frase,
        "tem_ficha": espec.tem_ficha,
        "classes": list(espec.classes),
        "ajuda_verbo": ajuda_verbo,
        "ajuda_atos": ajuda_atos,
    }
    nomes_dos_baldes = _acrescentar_ajuda_dos_baldes(espec, ctx.pasta_baldes, ajuda_atos)
    if nomes_dos_baldes:
        corpo_sem_proc["baldes"] = nomes_dos_baldes
    if bruto.get("multiclasse") and isinstance(ctx.fichario.esquema_classes, Mapping):
        corpo_sem_proc["esquema_classes"] = dict(ctx.fichario.esquema_classes)
    return slug, corpo_sem_proc, []


def _subcomandos_por_ato(bruto: Mapping[str, Any]) -> dict[str, set[str]]:
    mapa: dict[str, set[str]] = {}
    for op in bruto.get("operacoes") or ():
        if isinstance(op, Mapping) and op.get("nome"):
            subs = {str(s).strip() for s in (op.get("subcomandos") or ()) if str(s).strip()}
            if subs:
                mapa[str(op["nome"])] = subs
    return mapa


def _acrescentar_ajuda_dos_baldes(espec: Any, pasta: Path | None, ajuda_atos: dict[str, str]) -> list[str]:
    """Põe em `ajuda_atos` a ajuda de cada balde e devolve os nomes aceitos, vazios em verbo sem balde."""
    nomes: list[str] = []
    ponteiro = f"ficha: busca ler verbo:{espec.verbo}" if espec.tem_ficha else ""
    for ato, sub in ((a, s) for a in espec.atos for s in a.subcomandos if s.campos_por_balde is not None):
        chave_sub = f"{ato.nome} {sub.nome}"
        baldes = montar_ajuda_dos_baldes(
            pasta, f"{espec.verbo} {chave_sub}", sub.campos_por_balde, ponteiro=ponteiro
        )
        if not baldes.frases:
            continue
        ajuda_atos.update({f"{chave_sub} {balde}": texto for balde, texto in baldes.textos.items()})
        ajuda_atos[chave_sub] = montar_ajuda_subcomando(espec, ato.nome, sub.nome, baldes=baldes.frases)
        nomes = list(baldes.frases)
    return nomes


def _montar_ajuda_e_validar_tetos(slug: str, espec: Any) -> tuple[str, dict[str, str], list[ErroCompilacaoAjuda]]:
    erros: list[ErroCompilacaoAjuda] = []
    ajuda_verbo = montar_ajuda_verbo(espec)
    bytes_verbo = len(ajuda_verbo.encode("utf-8"))
    if bytes_verbo > TETO_VERBO_BYTES:
        erros.append(
            ErroCompilacaoAjuda(slug, "verbo", "teto-verbo-4096", f"ajuda do verbo tem {bytes_verbo} bytes (teto {TETO_VERBO_BYTES})")
        )

    ajuda_atos: dict[str, str] = {}
    for ato in espec.atos:
        texto_ato = montar_ajuda_ato(espec, ato.nome) or ""
        bytes_ato = len(texto_ato.encode("utf-8"))
        if bytes_ato > TETO_ATO_BYTES:
            erros.append(
                ErroCompilacaoAjuda(
                    slug,
                    f"ato:{ato.nome}",
                    "teto-ato-2048",
                    f"ajuda do ato '{ato.nome}' tem {bytes_ato} bytes (teto {TETO_ATO_BYTES})",
                )
            )
        ajuda_atos[ato.nome] = texto_ato
        for alias in ato.aliases:
            if alias and alias not in ajuda_atos:
                ajuda_atos[alias] = texto_ato
        for sub in ato.subcomandos:
            chave_sub = f"{ato.nome} {sub.nome}"
            texto_sub = montar_ajuda_subcomando(espec, ato.nome, sub.nome) or ""
            bytes_sub = len(texto_sub.encode("utf-8"))
            if bytes_sub > TETO_ATO_BYTES:
                erros.append(
                    ErroCompilacaoAjuda(
                        slug,
                        f"ato:{chave_sub}",
                        "teto-ato-2048",
                        f"ajuda do subcomando '{chave_sub}' tem {bytes_sub} bytes (teto {TETO_ATO_BYTES})",
                    )
                )
            ajuda_atos[chave_sub] = texto_sub
    return ajuda_verbo, ajuda_atos, erros


def _gravar_artefatos_compilados(
    destino_dir: Path,
    fornada: str,
    sha: str,
    prontos: Sequence[tuple[str, dict[str, Any]]],
    mapa_verbos: Mapping[str, Any],
) -> None:
    compilado_em = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for slug, corpo in prontos:
        documento = {
            "procedencia": {
                "fornada": fornada,
                "sha": sha,
                "compilado_em": compilado_em,
                "digest": f"sha256:{_digest_canonicamente(corpo)}",
            },
            **corpo,
        }
        gravar_texto_atomico(destino_dir / f"{slug}.yaml", yaml.safe_dump(documento, sort_keys=False, allow_unicode=True))

    corpo_mapa = {"verbos": dict(mapa_verbos)}
    doc_mapa = {
        "procedencia": {
            "fornada": fornada,
            "sha": sha,
            "compilado_em": compilado_em,
            "digest": f"sha256:{_digest_canonicamente(corpo_mapa)}",
        },
        **corpo_mapa,
    }
    gravar_texto_atomico(destino_dir / "mapa.yaml", yaml.safe_dump(doc_mapa, sort_keys=False, allow_unicode=True))


def compilar_ajuda(
    *,
    arvore: Path,
    sha: str,
    saida_dir: Path | None = None,
    ensaio: bool = False,
    consultar_fichario: Callable[[], DadosFicharioAjuda] | None = None,
    pasta_baldes: Path | None = None,
) -> ResultadoCompilacaoAjuda:
    """Valida e compila todos os arquivos em `registro/verbos/` e `mapa.yaml`.

    `pasta_baldes` é o registro dos baldes; sem ela, a ajuda sai sem o texto de cada balde, com aviso.
    """
    raiz = Path(arvore).resolve()
    esquema_path = raiz / "registro" / "esquemas" / "atendente.schema.json"
    porta_path = raiz / "registro" / "porta.yaml"
    atos_path = raiz / "registro" / "atos.yaml"
    verbos_dir = raiz / "registro" / "verbos"
    destino_dir = Path(saida_dir) if saida_dir is not None else (raiz / "registro" / "ajuda")

    ctx = ContextoCompilacao(
        arvore=raiz,
        esquema=json.loads(esquema_path.read_text(encoding="utf-8")),
        catalogo_atos=yaml.safe_load(atos_path.read_text(encoding="utf-8")) or {},
        porta_dados=yaml.safe_load(porta_path.read_text(encoding="utf-8")) or {},
        fichario=(consultar_fichario or consultar_fichario_olaria)(),
        pasta_baldes=pasta_baldes,
    )

    arquivos_verbos = sorted(verbos_dir.glob("*.yaml")) if verbos_dir.is_dir() else []
    erros_totais: list[ErroCompilacaoAjuda] = []
    prontos: list[tuple[str, dict[str, Any]]] = []

    for arq in arquivos_verbos:
        slug, corpo, erros = _compilar_um_verbo(arq, ctx)
        if erros:
            erros_totais.extend(erros)
        elif corpo is not None:
            prontos.append((slug, corpo))

    verbos_validos = {arq.stem for arq in arquivos_verbos}
    for inv in validar_chamadores_ajuda(raiz, verbos_validos):
        erros_totais.append(
            ErroCompilacaoAjuda(
                inv.verbo,
                f"chamador:{inv.arquivo}:{inv.linha}",
                "chamador-verbo-ausente",
                f"{inv.arquivo}:{inv.linha} chama {inv.funcao} com verbo '{inv.verbo}' "
                f"sem registro/verbos/{inv.verbo}.yaml",
            )
        )

    if erros_totais:
        raise FalhaCompilacaoAjuda(erros_totais)

    mapa_verbos, sem_ficha, sem_alcanca = _apurar_mapa_e_pendencias(ctx.porta_dados, ctx.fichario)
    if not ensaio:
        _gravar_artefatos_compilados(destino_dir, ctx.fichario.fornada, sha, prontos, mapa_verbos)

    return ResultadoCompilacaoAjuda(
        fornada=ctx.fichario.fornada,
        verbos_compilados=tuple(slug for slug, _ in prontos),
        sem_ficha=sem_ficha,
        sem_alcanca=sem_alcanca,
        mapa_caminho=destino_dir / "mapa.yaml",
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada CLI usado por `release promover`."""
    parser = argparse.ArgumentParser(prog="ajuda.gerar", description="Compila artefatos de ajuda da release.")
    parser.add_argument("--arvore", required=True, help="Caminho da árvore materializada de platafirma-harness.")
    parser.add_argument("--sha", required=True, help="SHA da revisão promovida.")
    parser.add_argument("--saida", default=None, help="Diretório de saída alternativo (default: <arvore>/registro/ajuda).")
    parser.add_argument("--ensaio", action="store_true", help="Apenas valida sem gravar artefatos.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        res = compilar_ajuda(
            arvore=Path(args.arvore),
            sha=args.sha,
            saida_dir=Path(args.saida) if args.saida else None,
            ensaio=bool(args.ensaio),
        )
    except ErroOlariaIndisponivel as exc:
        sys.stderr.write(f"ajuda:     ERRO — Olaria indisponível: {exc}\n")
        return SAIDA_DEPENDENCIA
    except FalhaCompilacaoAjuda as exc:
        sys.stderr.write(f"ajuda:     RECUSA — {len(exc.erros)} violação(ões) na compilação da ajuda:\n")
        for erro in exc.erros:
            sys.stderr.write(f"  - {erro.formatar()}\n")
        return SAIDA_COMPILACAO

    modo = "validado (ensaio)" if args.ensaio else "compilado"
    lista_comp = ", ".join(res.verbos_compilados) if res.verbos_compilados else "(nenhum)"
    sys.stdout.write(
        f"ajuda:     {len(res.verbos_compilados)} verbo(s) {modo} (fornada {res.fornada[:12]}): {lista_comp}\n"
    )
    if res.sem_ficha:
        sys.stdout.write(f"ajuda:     pendência de ficha (não bloqueia): {', '.join(res.sem_ficha)}\n")
    if res.sem_alcanca:
        sys.stdout.write(f"ajuda:     pendência de alcanca (não bloqueia): {', '.join(res.sem_alcanca)}\n")
    return SAIDA_OK


if __name__ == "__main__":
    raise SystemExit(main())
