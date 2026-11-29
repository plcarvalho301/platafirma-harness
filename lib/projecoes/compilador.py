"""Compilador único de projeções da casa (política 0012).

Compila as projeções operacionais diretamente das fichas lidas pelo leitor único
(soquete UNIX ou modo biblioteca em processo, sem chamadas HTTP à Olaria), grava
em diretório imutável por digest (`$PROD_RAIZ/projecoes/<digest>/`), troca os
ponteiros `current` e `anterior` de forma atômica, reaproveita quando a fornada
não mudou e herda `current` com aviso quando o banco ou o leitor estiverem fora
do ar.

Códigos de saída da CLI:
- 0: compilado, reaproveitado, herdado, ativado ou revertido com sucesso
- 2: erro de uso / argumentos
- 3: leitor/banco indisponível e nenhuma projeção `current` válida para herdar
- 4: erro de compilação ou projeção ausente/corrompida
- 5: versão de formato da projeção desconhecida
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_MODO_DIR_PUBLICO = (
    stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH
)

VERSAO_FORMATO: int = 1

SAIDA_OK = 0
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
SAIDA_COMPILACAO = 4
SAIDA_VERSAO = 5

_BANCOS_FORA_DA_CASA = frozenset({"mdm_rh", "mdm-rh"})
_CLASSES_BASE = ("shape", "stack", "repositorio", "servico", "tela")
_CLASSES_COMPOSTAS = ("pipeline", "configuracao", "verbo", "ato", "gatilho")


class ErroProjecao(RuntimeError):
    """Erro base do compilador e leitor de projeções."""


class ErroVersaoProjecao(ErroProjecao):
    """Projeção gravada com `versao_formato` desconhecida ou ausente."""


class ErroLeitorIndisponivel(ErroProjecao):
    """Leitor único (ou banco por trás dele) indisponível e sem projeção para herdar."""


class ErroCompilacaoProjecao(ErroProjecao):
    """Falha de validação ou materialização das projeções."""


@dataclass(frozen=True, slots=True)
class ResultadoCompilacao:
    """Resumo imutável de uma execução do compilador único de projeções."""

    fornada: str
    digest: str
    revisao: str
    compilado_em: str
    caminho: Path
    compilada: bool
    reaproveitada: bool = False
    herdada: bool = False
    ativada: bool = False
    aviso: str = ""
    projecoes: tuple[str, ...] = ()


def raiz_projecoes(
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve o diretório raiz das projeções (`$PROD_RAIZ/projecoes`)."""
    if raiz is not None:
        return Path(raiz)
    amb = os.environ if env is None else env
    override = (amb.get("PF_PROJECOES_DIR") or "").strip()
    if override:
        return Path(override)
    prod_raiz = (
        amb.get("PROD_RAIZ")
        or amb.get("PF_RELEASE_RAIZ")
        or amb.get("PLATAFIRMA_RELEASE_RAIZ")
        or "/opt/platafirma"
    ).strip()
    return Path(prod_raiz) / "projecoes"


def dir_current(
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Devolve o ponteiro `projecoes/current`."""
    return raiz_projecoes(raiz, env) / "current"


def dir_anterior(
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Devolve o ponteiro `projecoes/anterior`."""
    return raiz_projecoes(raiz, env) / "anterior"


def caminho_projecao(
    nome: str,
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Devolve o caminho de um artefato dentro de `projecoes/current`."""
    return dir_current(raiz, env) / nome


def _digest_canonico(dados: Any) -> str:
    serializado = json.dumps(dados, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serializado.encode("utf-8")).hexdigest()


def _agora_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validar_versao_formato(dados: Mapping[str, Any], origem: str = "") -> int:
    """Confere `versao_formato == VERSAO_FORMATO` e recusa versão desconhecida."""
    versao = dados.get("versao_formato")
    if versao is None and isinstance(dados.get("procedencia"), Mapping):
        versao = dados["procedencia"].get("versao_formato")
    if isinstance(versao, bool) or not isinstance(versao, int) or versao != VERSAO_FORMATO:
        detalhe = f" em {origem}" if origem else ""
        raise ErroVersaoProjecao(
            f"versao_formato={versao!r} desconhecida{detalhe}; esperado {VERSAO_FORMATO}"
        )
    return versao


def ler_manifesto(
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Lê e valida `projecoes/current/manifesto.json`."""
    arq = caminho_projecao("manifesto.json", raiz, env)
    if not arq.is_file():
        raise ErroCompilacaoProjecao(f"manifesto de projeções ausente em {arq}")
    try:
        dados = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ErroCompilacaoProjecao(f"manifesto de projeções ilegível em {arq}: {exc}") from exc
    if not isinstance(dados, dict):
        raise ErroCompilacaoProjecao(f"manifesto de projeções inválido em {arq}")
    validar_versao_formato(dados, str(arq))
    return dados


def ler_projecao_json(
    nome: str,
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    *,
    caminho_explicito: Path | str | None = None,
) -> dict[str, Any]:
    """Lê uma projeção JSON e recusa formato desconhecido."""
    arq = Path(caminho_explicito) if caminho_explicito is not None else caminho_projecao(nome, raiz, env)
    if not arq.is_file():
        raise ErroCompilacaoProjecao(f"projeção ausente em {arq}")
    try:
        dados = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ErroCompilacaoProjecao(f"projeção ilegível em {arq}: {exc}") from exc
    if not isinstance(dados, dict):
        raise ErroCompilacaoProjecao(f"projeção inválida em {arq}")
    if "procedencia" in dados or "versao_formato" in dados:
        validar_versao_formato(dados, str(arq))
    return dados


def _carregar_yaml(texto: str) -> Any:
    if not texto or not texto.strip():
        return []
    try:
        import yaml  # type: ignore[import-untyped]
    except ModuleNotFoundError as exc:
        raise ErroCompilacaoProjecao(
            "PyYAML é obrigatório para compilar projeções a partir do YAML do leitor único"
        ) from exc
    return yaml.safe_load(texto)


def _extrair_lista_fichas(texto_yaml: str) -> list[dict[str, Any]]:
    carregado = _carregar_yaml(texto_yaml)
    if isinstance(carregado, list):
        return [dict(item) for item in carregado if isinstance(item, Mapping)]
    if isinstance(carregado, Mapping):
        bruto = carregado.get("fichas")
        if isinstance(bruto, list):
            return [dict(item) for item in bruto if isinstance(item, Mapping)]
    return []


def _slug_da_ficha(ficha: Mapping[str, Any], prefixo: str) -> str:
    slug = str(ficha.get("slug") or "").strip()
    if slug:
        return slug.removeprefix(f"{prefixo}:")
    chave = str(ficha.get("chave") or "").strip()
    if chave:
        return chave.removeprefix(f"{prefixo}:")
    return ""


def _primeiro_campo(ficha: Mapping[str, Any], *nomes: str, padrao: Any = None) -> Any:
    for nome in nomes:
        if nome in ficha and ficha[nome] is not None:
            return ficha[nome]
    props = ficha.get("propriedades")
    if isinstance(props, Mapping):
        for nome in nomes:
            if nome in props and props[nome] is not None:
                return props[nome]
    return padrao


def _lista_texto(valor: Any) -> list[str]:
    if valor is None:
        return []
    if isinstance(valor, str):
        limpo = valor.strip()
        return [limpo] if limpo else []
    if isinstance(valor, Sequence) and not isinstance(valor, (str, bytes)):
        return [str(v).strip() for v in valor if str(v).strip()]
    return []


def _alvos_ligacao(ficha: Mapping[str, Any], nome_ligacao: str) -> list[str]:
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return []
    bruto = ligs.get(nome_ligacao)
    if bruto is None:
        return []
    lista = bruto if isinstance(bruto, list) else [bruto]
    alvos: list[str] = []
    for item in lista:
        if isinstance(item, str) and item.strip():
            alvos.append(item.strip())
        elif isinstance(item, Mapping):
            alvo = str(item.get("alvo") or item.get("chave") or "").strip()
            if alvo:
                alvos.append(alvo)
    return alvos


def compilar_stacks(fichas_stack: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Compila a projeção operacional de stacks a partir das fichas de `stack`."""
    itens: list[dict[str, Any]] = []
    for ficha in fichas_stack:
        slug = _slug_da_ficha(ficha, "stack")
        if not slug:
            continue
        repo = str(
            _primeiro_campo(ficha, "familia-de-release", "familia_de_release", "repo", padrao="")
        ).strip()
        if not repo:
            alvos_repo = _alvos_ligacao(ficha, "vem-de") or _alvos_ligacao(ficha, "repositorio")
            if alvos_repo:
                repo = alvos_repo[0].removeprefix("repositorio:")
        forma = str(_primeiro_campo(ficha, "forma", padrao="conteiner")).strip() or "conteiner"
        papel = str(_primeiro_campo(ficha, "papel", "resumo", padrao="")).strip()
        critico = bool(_primeiro_campo(ficha, "critico", padrao=False))
        projeto = str(_primeiro_campo(ficha, "projeto", padrao="") or "").strip()
        compose = _primeiro_campo(ficha, "compose", padrao="")
        if isinstance(compose, list):
            compose_val: Any = [str(c).strip() for c in compose if str(c).strip()]
        else:
            compose_val = str(compose or "").strip()
        profiles = _lista_texto(_primeiro_campo(ficha, "profiles", "perfis"))
        via = str(
            _primeiro_campo(ficha, "via-de-atualizacao", "via_atualizacao", "via", padrao="") or ""
        ).strip()
        pre_build = str(_primeiro_campo(ficha, "pre-build", "pre_build", padrao="") or "").strip()
        pre_reqs = _lista_texto(_primeiro_campo(ficha, "pre-requisitos", "pre_requisitos"))
        depois = _lista_texto(_primeiro_campo(ficha, "depois"))
        rotas = _primeiro_campo(ficha, "rotas", padrao=[])
        segredos = _primeiro_campo(ficha, "segredos", padrao=[])
        reversao = _primeiro_campo(ficha, "reversao", padrao=None)
        gate = _primeiro_campo(ficha, "gate", padrao=None)
        nota = str(_primeiro_campo(ficha, "nota", padrao="") or "").strip()
        itens.append(
            {
                "slug": slug,
                "forma": forma,
                "repo": repo,
                "papel": papel,
                "critico": critico,
                "projeto": projeto,
                "compose": compose_val,
                "profiles": profiles,
                "via_atualizacao": via,
                "pre_build": pre_build,
                "pre_requisitos": pre_reqs,
                "depois": depois,
                "rotas": rotas if rotas is not None else [],
                "segredos": segredos if segredos is not None else [],
                "reversao": reversao,
                "gate": gate,
                "nota": nota,
            }
        )
    itens.sort(key=lambda item: item["slug"])
    return itens


def compilar_familias(fichas_repo: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Compila o mapa `familia -> url` a partir das fichas de `repositorio`."""
    familias: dict[str, str] = {}
    for ficha in fichas_repo:
        slug = _slug_da_ficha(ficha, "repositorio")
        if not slug:
            continue
        url = str(
            _primeiro_campo(ficha, "url", "url-forge", "url_forge", "forge", "remoto", padrao="") or ""
        ).strip()
        if url:
            familias[slug] = url
    return dict(sorted(familias.items()))


def compilar_bancos(fichas_servico: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Compila o inventário de bancos da casa a partir das fichas de `servico`."""
    bancos: dict[str, dict[str, Any]] = {}
    for ficha in fichas_servico:
        conteiner = str(_primeiro_campo(ficha, "conteiner", "container", padrao="") or "").strip()
        base = str(_primeiro_campo(ficha, "base", "banco-base", "banco_base", padrao="") or "").strip()
        dono = str(_primeiro_campo(ficha, "dono-banco", "dono_banco", "dono", padrao="") or "").strip()
        if not (conteiner and base and dono):
            continue
        slug_banco = str(
            _primeiro_campo(ficha, "banco-slug", "banco_slug", "banco", padrao="") or ""
        ).strip()
        if not slug_banco:
            slug_banco = _slug_da_ficha(ficha, "servico")
        if not slug_banco or slug_banco in _BANCOS_FORA_DA_CASA:
            continue
        entrada: dict[str, Any] = {
            "conteiner": conteiner,
            "base": base,
            "dono": dono,
        }
        porta = _primeiro_campo(ficha, "porta", "porta-banco", "porta_banco")
        if isinstance(porta, int) and not isinstance(porta, bool):
            entrada["porta"] = porta
        elif isinstance(porta, str) and porta.strip().isdigit():
            entrada["porta"] = int(porta.strip())
        ddl = str(_primeiro_campo(ficha, "ddl", "caminho-ddl", "caminho_ddl", padrao="") or "").strip()
        if ddl:
            entrada["ddl"] = ddl
        guarda = str(
            _primeiro_campo(ficha, "o-que-guarda", "o_que_guarda", "resumo", padrao="") or ""
        ).strip()
        if guarda:
            entrada["o_que_guarda"] = guarda
        bancos[slug_banco] = entrada
    return dict(sorted(bancos.items()))


def compilar_telas(fichas_tela: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Compila a lista ordenada de telas da instância a partir das fichas de `tela`."""
    telas: list[dict[str, Any]] = []
    for ficha in fichas_tela:
        slug = _slug_da_ficha(ficha, "tela")
        if not slug:
            continue
        origem = str(_primeiro_campo(ficha, "origem", padrao="") or "").strip()
        href = str(_primeiro_campo(ficha, "href", padrao="") or "").strip()
        if not origem or not href:
            continue
        rotulo = str(_primeiro_campo(ficha, "rotulo", "nome", padrao=slug) or slug).strip()
        pos_bruta = _primeiro_campo(ficha, "posicao", padrao=999)
        try:
            posicao = int(pos_bruta)
        except (TypeError, ValueError):
            posicao = 999
        face = _primeiro_campo(ficha, "face", padrao=None)
        if face is not None:
            face = str(face).strip() or None
        familia = str(
            _primeiro_campo(ficha, "familia-de-release", "familia_de_release", "familia", padrao="") or ""
        ).strip()
        stack = str(_primeiro_campo(ficha, "stack", padrao="") or "").strip()
        if not stack:
            alvos_stack = _alvos_ligacao(ficha, "faz-parte-de")
            if alvos_stack:
                stack = alvos_stack[0].removeprefix("stack:")
        telas.append(
            {
                "id": slug,
                "rotulo": rotulo,
                "origem": origem,
                "href": href,
                "posicao": posicao,
                "face": face,
                "familia": familia,
                "stack": stack,
            }
        )
    telas.sort(key=lambda item: (item["posicao"], item["id"]))
    return telas


def compilar_terceiros(fichas_stack: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Compila a lista de artefatos de terceiros das ligações `depende-de` de `stack`."""
    itens: list[dict[str, str]] = []
    for ficha in fichas_stack:
        ligs = ficha.get("ligacoes")
        if not isinstance(ligs, Mapping):
            continue
        brutos = ligs.get("depende-de")
        if brutos is None:
            continue
        lista = brutos if isinstance(brutos, list) else [brutos]
        for dep in lista:
            if not isinstance(dep, Mapping):
                continue
            destino = str(dep.get("destino") or "").strip()
            pino = str(dep.get("pino") or "").strip()
            familia = str(dep.get("familia") or "").strip()
            if not destino or not pino or not familia:
                continue
            sha256 = pino.removeprefix("sha256:")
            alvo = str(dep.get("alvo") or "")
            nome = str(dep.get("nome") or (alvo.rsplit(":", 1)[-1] if alvo else "")).strip()
            url = str(dep.get("url") or "").strip()
            itens.append(
                {
                    "nome": nome,
                    "familia": familia,
                    "destino": destino,
                    "sha256": sha256,
                    "url": url,
                }
            )
    itens.sort(key=lambda item: (item["familia"], item["destino"], item["nome"]))
    return itens


def _construir_procedencia(
    *,
    fichas: Sequence[str],
    fornada: str,
    revisao: str,
    compilado_em: str,
    conteudo: Any,
) -> dict[str, Any]:
    return {
        "versao_formato": VERSAO_FORMATO,
        "ficha": list(fichas),
        "fornada": fornada,
        "revisao": revisao,
        "digest": _digest_canonico(conteudo),
        "compilado_em": compilado_em,
    }


def _gravar_json_canonico(destino: Path, payload: Mapping[str, Any]) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    texto = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    destino.write_text(texto, encoding="utf-8")


def _trocar_symlink_atomico(link: Path, alvo: str) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp_nome = f".{link.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
    tmp_link = link.parent / tmp_nome
    try:
        os.symlink(alvo, tmp_link)
        os.replace(tmp_link, link)
    except BaseException:
        tmp_link.unlink(missing_ok=True)
        raise


def _abrir_cliente_leitor(*, modo_biblioteca: bool = False) -> Any:
    if modo_biblioteca:
        raiz_le = (os.environ.get("PF_LEITOR_ESCRITOR_RAIZ") or "").strip()
        if not raiz_le:
            rel = Path(
                os.environ.get("PF_RELEASE_CURRENT")
                or (Path(os.environ.get("PLATAFIRMA_RELEASE_RAIZ", "/opt/platafirma")) / "current")
            )
            cand = rel / "leitor-escritor"
            if cand.is_dir():
                raiz_le = str(cand)
        if raiz_le and raiz_le not in sys.path:
            sys.path.insert(0, raiz_le)
        try:
            from leitura.cliente import ClienteLeitor as ClienteBib
        except Exception as exc:
            raise ErroLeitorIndisponivel(f"modo biblioteca do leitor indisponível: {exc}") from exc
        return ClienteBib(modo_biblioteca=True)

    from cliente_io.leitor import ClienteLeitor

    return ClienteLeitor()


def _contexto_compilador() -> Any:
    from cliente_io.leitor import ContextoChamada

    return ContextoChamada(
        sujeito=os.environ.get("PF_CADEIRA") or "ti",
        verbo="ops",
        origem_autenticada="compilador-projecoes",
        origem_declarada="compilador-projecoes",
        prazo_ms=30_000,
    )


def _ler_classe_pelo_leitor(leitor: Any, ctx: Any, classe: str) -> tuple[str, list[dict[str, Any]]]:
    if hasattr(leitor, "ler_fichas_da_classe"):
        resp = leitor.ler_fichas_da_classe(ctx, classe)
    else:
        resp = leitor.enviar_pedido(ctx, "ler_fichas_da_classe", {"classe": classe})
    if not isinstance(resp, Mapping):
        raise ErroLeitorIndisponivel(f"resposta inválida do leitor para classe {classe!r}")
    if resp.get("ok") is False:
        rec = resp.get("recusa")
        if isinstance(rec, Mapping) and str(rec.get("codigo") or "") == "classe-inexistente":
            return str(resp.get("versao") or ""), []
        detalhe = rec.get("cura") if isinstance(rec, Mapping) else str(resp)
        raise ErroLeitorIndisponivel(f"leitor recusou classe {classe!r}: {detalhe}")
    versao = str(resp.get("versao") or resp.get("fornada") or "").strip()
    yaml_txt = str(resp.get("yaml") or "")
    return versao, _extrair_lista_fichas(yaml_txt)


def _coletar_classes_pelo_leitor(
    leitor: Any,
    classes: Sequence[str],
) -> tuple[str, dict[str, list[dict[str, Any]]]]:
    ctx = _contexto_compilador()
    fornada = ""
    por_classe: dict[str, list[dict[str, Any]]] = {}
    for classe in classes:
        versao, fichas = _ler_classe_pelo_leitor(leitor, ctx, classe)
        if not fornada and versao:
            fornada = versao
        por_classe[classe] = fichas
    return fornada or "desconhecida", por_classe


def _indexar_por_slug(classe: str, fichas: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    indice: dict[str, dict[str, Any]] = {}
    for item in fichas:
        slug = _slug_da_ficha(item, classe)
        if slug:
            indice[slug] = dict(item)
    return indice


@dataclass(frozen=True, slots=True)
class _ContextoCompostos:
    arvore_harness: Path
    estagio: Path
    fornada: str
    revisao: str
    compilado_em: str


def _compilar_artefatos_compostos(
    ctx: _ContextoCompostos,
    por_classe: Mapping[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    """Compila vista-alcance, pipelines e ajuda dentro do diretório de estágio."""
    extras: dict[str, dict[str, Any]] = {}

    base_vista = ctx.arvore_harness / "registro" / "vista-alcance.yaml"
    if base_vista.is_file() and por_classe.get("shape"):
        from vista_alcance import gerar as gerar_vista

        dados_shapes = gerar_vista.DadosCatalogoShapes(
            fornada=ctx.fornada,
            shapes=tuple(por_classe["shape"]),
        )
        res_vista = gerar_vista.compilar_vista_alcance(
            ctx.arvore_harness,
            ctx.revisao,
            gerar_vista.OpcoesCompilacaoVista(
                saida=ctx.estagio / "vista-alcance.yaml",
                consultar_shapes=lambda: dados_shapes,
                compilado_em=ctx.compilado_em,
            ),
        )
        extras["vista_alcance"] = {
            "arquivo": "vista-alcance.yaml",
            "ficha": ["classe:shape"],
            "digest": res_vista.digest,
        }

    esquema_pip = ctx.arvore_harness / "registro" / "esquemas" / "pipeline.schema.json"
    if esquema_pip.is_file() and (por_classe.get("pipeline") or por_classe.get("configuracao")):
        from pipelines import gerar as gerar_pip

        pips = _indexar_por_slug("pipeline", por_classe.get("pipeline", ()))
        cfgs = _indexar_por_slug("configuracao", por_classe.get("configuracao", ()))
        dir_pip = ctx.estagio / "pipelines"
        dir_pip.mkdir(parents=True, exist_ok=True)
        res_pip = gerar_pip.compilar_pipelines(
            ctx.arvore_harness,
            ctx.revisao,
            saida=dir_pip,
            leitor_fichario=lambda: (ctx.fornada, pips, cfgs),
            compilado_em=ctx.compilado_em,
        )
        extras["pipelines"] = {
            "arquivo": "pipelines",
            "ficha": ["classe:pipeline", "classe:configuracao"],
            "digest": _digest_canonico({a.slug: a.digest for a in res_pip}),
        }

    dir_verbos = ctx.arvore_harness / "registro" / "verbos"
    if dir_verbos.is_dir() and por_classe.get("verbo"):
        from ajuda import gerar as gerar_ajuda

        verbos = _indexar_por_slug("verbo", por_classe.get("verbo", ()))
        atos = _indexar_por_slug("ato", por_classe.get("ato", ()))
        gatilhos = _indexar_por_slug("gatilho", por_classe.get("gatilho", ()))
        esquema_classes = {
            _slug_da_ficha(s, "shape"): dict(s)
            for s in por_classe.get("shape", ())
            if _slug_da_ficha(s, "shape")
        }
        dados_ajuda = gerar_ajuda.DadosFicharioAjuda(
            fornada=ctx.fornada,
            verbos=verbos,
            atos=atos,
            gatilhos=gatilhos,
            esquema_classes=esquema_classes or None,
        )
        dir_ajuda = ctx.estagio / "ajuda"
        dir_ajuda.mkdir(parents=True, exist_ok=True)
        res_ajuda = gerar_ajuda.compilar_ajuda(
            ctx.arvore_harness,
            ctx.revisao,
            saida=dir_ajuda,
            leitor_fichario=lambda: dados_ajuda,
            compilado_em=ctx.compilado_em,
        )
        mapa_txt = res_ajuda.mapa_caminho.read_text(encoding="utf-8") if res_ajuda.mapa_caminho.is_file() else ""
        extras["ajuda"] = {
            "arquivo": "ajuda",
            "ficha": ["classe:verbo", "classe:ato", "classe:gatilho", "classe:shape"],
            "digest": hashlib.sha256(mapa_txt.encode("utf-8")).hexdigest(),
        }

    return extras


def ativar_projecao(
    digest: str,
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Troca atomicamente `current` (e `anterior`) para `<digest>`."""
    base = raiz_projecoes(raiz, env)
    alvo_dir = base / digest
    manifesto_arq = alvo_dir / "manifesto.json"
    if not manifesto_arq.is_file():
        raise ErroCompilacaoProjecao(f"digest de projeção inexistente em {alvo_dir}")
    manifesto = json.loads(manifesto_arq.read_text(encoding="utf-8"))
    validar_versao_formato(manifesto, str(manifesto_arq))

    link_cur = base / "current"
    link_ant = base / "anterior"
    atual_alvo = os.readlink(link_cur) if link_cur.is_symlink() else None
    if atual_alvo and atual_alvo != digest:
        _trocar_symlink_atomico(link_ant, atual_alvo)
    _trocar_symlink_atomico(link_cur, digest)
    return link_cur


def reverter_projecao(
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """Troca `current` por `anterior` de forma atômica e independente da release."""
    base = raiz_projecoes(raiz, env)
    link_cur = base / "current"
    link_ant = base / "anterior"
    if not link_ant.is_symlink():
        raise ErroCompilacaoProjecao(f"não há projeção anterior em {link_ant}")
    alvo_ant = os.readlink(link_ant)
    manifesto_ant = base / alvo_ant / "manifesto.json"
    if not manifesto_ant.is_file():
        raise ErroCompilacaoProjecao(f"projeção anterior inválida em {manifesto_ant}")
    validar_versao_formato(json.loads(manifesto_ant.read_text(encoding="utf-8")), str(manifesto_ant))

    alvo_cur = os.readlink(link_cur) if link_cur.is_symlink() else ""
    _trocar_symlink_atomico(link_cur, alvo_ant)
    if alvo_cur and alvo_cur != alvo_ant:
        _trocar_symlink_atomico(link_ant, alvo_cur)
    return alvo_cur, alvo_ant


def _herdar_current_ou_falhar(base: Path, exc_leitor: Exception) -> ResultadoCompilacao:
    try:
        manifesto = ler_manifesto(base)
    except ErroProjecao:
        raise ErroLeitorIndisponivel(
            f"leitor/banco indisponível ({exc_leitor}) e sem projeção current em {base}"
        ) from exc_leitor
    fornada = str(manifesto.get("fornada") or "desconhecida")
    compilado_em = str(manifesto.get("compilado_em") or "desconhecida")
    aviso = (
        f"aviso: leitor/banco indisponível ({exc_leitor}); "
        f"herdando projeção current (fornada={fornada}, compilado_em={compilado_em})"
    )
    return ResultadoCompilacao(
        fornada=fornada,
        digest=str(manifesto.get("digest") or ""),
        revisao=str(manifesto.get("revisao") or ""),
        compilado_em=compilado_em,
        caminho=base / "current",
        compilada=False,
        reaproveitada=False,
        herdada=True,
        ativada=False,
        aviso=aviso,
        projecoes=tuple(sorted((manifesto.get("projecoes") or {}).keys())),
    )


def _montar_pacotes_json(
    por_classe: Mapping[str, list[dict[str, Any]]],
    *,
    fornada: str,
    revisao: str,
    ts: str,
) -> dict[str, tuple[str, list[str], dict[str, Any]]]:
    specs = (
        ("stacks", "stacks.json", ["classe:stack"], compilar_stacks(por_classe.get("stack", ()))),
        ("familias", "familias.json", ["classe:repositorio"], compilar_familias(por_classe.get("repositorio", ()))),
        ("bancos", "bancos.json", ["classe:servico"], compilar_bancos(por_classe.get("servico", ()))),
        ("telas", "telas.json", ["classe:tela"], compilar_telas(por_classe.get("tela", ()))),
        ("terceiros", "terceiros.json", ["classe:stack"], compilar_terceiros(por_classe.get("stack", ()))),
    )
    pacotes: dict[str, tuple[str, list[str], dict[str, Any]]] = {}
    for nome, arq, fichas, conteudo in specs:
        pacotes[nome] = (
            arq,
            fichas,
            {
                "procedencia": _construir_procedencia(
                    fichas=fichas,
                    fornada=fornada,
                    revisao=revisao,
                    compilado_em=ts,
                    conteudo=conteudo,
                ),
                nome: conteudo,
            },
        )
    return pacotes


def _materializar_estagio(
    *,
    base: Path,
    pacotes_json: Mapping[str, tuple[str, list[str], dict[str, Any]]],
    indice_projecoes: dict[str, dict[str, Any]],
    ctx_compostos: _ContextoCompostos | None,
    por_classe: Mapping[str, list[dict[str, Any]]],
) -> str:
    base.mkdir(parents=True, exist_ok=True)
    estagio = Path(tempfile.mkdtemp(prefix=".projecoes-estagio-", dir=str(base)))
    try:
        os.chmod(estagio, _MODO_DIR_PUBLICO)
        for arq, _fichas, payload in pacotes_json.values():
            _gravar_json_canonico(estagio / arq, payload)

        if ctx_compostos is not None:
            ctx_com_estagio = _ContextoCompostos(
                arvore_harness=ctx_compostos.arvore_harness,
                estagio=estagio,
                fornada=ctx_compostos.fornada,
                revisao=ctx_compostos.revisao,
                compilado_em=ctx_compostos.compilado_em,
            )
            indice_projecoes.update(_compilar_artefatos_compostos(ctx_com_estagio, por_classe))

        fornada = next(iter(pacotes_json.values()))[2]["procedencia"]["fornada"]
        revisao = next(iter(pacotes_json.values()))[2]["procedencia"]["revisao"]
        ts = next(iter(pacotes_json.values()))[2]["procedencia"]["compilado_em"]
        digest_global = _digest_canonico(
            {"versao_formato": VERSAO_FORMATO, "fornada": fornada, "projecoes": indice_projecoes}
        )
        manifesto = {
            "versao_formato": VERSAO_FORMATO,
            "ficha": sorted({f for meta in indice_projecoes.values() for f in meta["ficha"]}),
            "fornada": fornada,
            "revisao": revisao,
            "digest": digest_global,
            "compilado_em": ts,
            "projecoes": indice_projecoes,
        }
        _gravar_json_canonico(estagio / "manifesto.json", manifesto)

        destino_final = base / digest_global
        if destino_final.exists():
            shutil.rmtree(estagio, ignore_errors=True)
        else:
            os.replace(estagio, destino_final)
        return digest_global
    except BaseException:
        shutil.rmtree(estagio, ignore_errors=True)
        raise


def _reaproveitar_se_mesma_fornada(
    base: Path,
    fornada: str,
    revisao: str,
    ts: str,
) -> ResultadoCompilacao | None:
    arq = caminho_projecao("manifesto.json", base)
    if not arq.is_file():
        return None
    atual = ler_manifesto(base)
    if str(atual.get("fornada") or "") != fornada:
        return None
    return ResultadoCompilacao(
        fornada=fornada,
        digest=str(atual.get("digest") or ""),
        revisao=str(atual.get("revisao") or revisao),
        compilado_em=str(atual.get("compilado_em") or ts),
        caminho=base / "current",
        compilada=False,
        reaproveitada=True,
        herdada=False,
        ativada=False,
        projecoes=tuple(sorted((atual.get("projecoes") or {}).keys())),
    )


def compilar_projecoes(  # noqa: PLR0913 -- pontos de injeção explícitos para promoção e testes
    *,
    raiz: Path | str | None = None,
    arvore_harness: Path | str | None = None,
    revisao: str = "local",
    leitor: Any = None,
    modo_biblioteca: bool = False,
    ativar: bool = False,
    ensaio: bool = False,
    forcar: bool = False,
    incluir_compostos: bool = True,
    compilado_em: str | None = None,
    env: Mapping[str, str] | None = None,
) -> ResultadoCompilacao:
    """Compila todas as projeções operacionais num diretório imutável por digest."""
    from cliente_io.leitor import ErroClienteLeitor

    base = raiz_projecoes(raiz, env)
    ts = compilado_em or _agora_utc()
    classes = (*_CLASSES_BASE, *_CLASSES_COMPOSTAS) if incluir_compostos else _CLASSES_BASE

    try:
        cliente = leitor if leitor is not None else _abrir_cliente_leitor(modo_biblioteca=modo_biblioteca)
        fornada, por_classe = _coletar_classes_pelo_leitor(cliente, classes)
    except (ErroLeitorIndisponivel, ErroClienteLeitor, OSError, TimeoutError, ValueError) as exc:
        return _herdar_current_ou_falhar(base, exc)

    if not forcar:
        reap = _reaproveitar_se_mesma_fornada(base, fornada, revisao, ts)
        if reap is not None:
            return reap

    pacotes_json = _montar_pacotes_json(por_classe, fornada=fornada, revisao=revisao, ts=ts)
    indice_projecoes: dict[str, dict[str, Any]] = {
        nome: {
            "arquivo": arq,
            "ficha": fichas,
            "digest": payload["procedencia"]["digest"],
        }
        for nome, (arq, fichas, payload) in pacotes_json.items()
    }

    if ensaio:
        digest_global = _digest_canonico(
            {"versao_formato": VERSAO_FORMATO, "fornada": fornada, "projecoes": indice_projecoes}
        )
        return ResultadoCompilacao(
            fornada=fornada,
            digest=digest_global,
            revisao=revisao,
            compilado_em=ts,
            caminho=base / digest_global,
            compilada=True,
            ativada=False,
            projecoes=tuple(sorted(indice_projecoes.keys())),
        )

    ctx_compostos = (
        _ContextoCompostos(
            arvore_harness=Path(arvore_harness),
            estagio=base,
            fornada=fornada,
            revisao=revisao,
            compilado_em=ts,
        )
        if incluir_compostos and arvore_harness is not None
        else None
    )
    digest_global = _materializar_estagio(
        base=base,
        pacotes_json=pacotes_json,
        indice_projecoes=indice_projecoes,
        ctx_compostos=ctx_compostos,
        por_classe=por_classe,
    )
    if ativar:
        ativar_projecao(digest_global, base)

    return ResultadoCompilacao(
        fornada=fornada,
        digest=digest_global,
        revisao=revisao,
        compilado_em=ts,
        caminho=base / digest_global,
        compilada=True,
        ativada=ativar,
        projecoes=tuple(sorted(indice_projecoes.keys())),
    )


def _cmd_compilar(ns: argparse.Namespace) -> int:
    try:
        res = compilar_projecoes(
            raiz=ns.raiz,
            arvore_harness=ns.arvore,
            revisao=ns.revisao,
            modo_biblioteca=ns.modo_biblioteca,
            ativar=ns.ativar,
            ensaio=ns.ensaio,
            forcar=ns.forcar,
            incluir_compostos=not ns.sem_compostos,
        )
    except ErroLeitorIndisponivel as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_DEPENDENCIA
    except ErroVersaoProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_VERSAO
    except ErroProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_COMPILACAO

    if res.aviso:
        sys.stderr.write(f"{res.aviso}\n")
    if ns.json:
        sys.stdout.write(
            json.dumps(
                {
                    "fornada": res.fornada,
                    "digest": res.digest,
                    "revisao": res.revisao,
                    "compilado_em": res.compilado_em,
                    "caminho": str(res.caminho),
                    "compilada": res.compilada,
                    "reaproveitada": res.reaproveitada,
                    "herdada": res.herdada,
                    "ativada": res.ativada,
                    "aviso": res.aviso,
                    "projecoes": list(res.projecoes),
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    else:
        estado = "herdada" if res.herdada else ("reaproveitada" if res.reaproveitada else "compilada")
        sys.stdout.write(f"projecoes: {estado} digest={res.digest[:12]} fornada={res.fornada}\n")
    return SAIDA_OK


def _cmd_ativar(ns: argparse.Namespace) -> int:
    try:
        ativar_projecao(ns.digest, raiz=ns.raiz)
    except ErroVersaoProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_VERSAO
    except ErroProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_COMPILACAO
    sys.stdout.write(f"projecoes: current → {ns.digest[:12]}\n")
    return SAIDA_OK


def _cmd_reverter(ns: argparse.Namespace) -> int:
    try:
        antes, depois = reverter_projecao(raiz=ns.raiz)
    except ErroVersaoProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_VERSAO
    except ErroProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_COMPILACAO
    sys.stdout.write(f"projecoes: revertido {antes[:12] if antes else '(nenhum)'} → {depois[:12]}\n")
    return SAIDA_OK


def _cmd_ler(ns: argparse.Namespace) -> int:
    nome = ns.nome if ns.nome.endswith(".json") else f"{ns.nome}.json"
    try:
        dados = ler_projecao_json(nome, raiz=ns.raiz)
    except ErroVersaoProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_VERSAO
    except ErroProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_COMPILACAO
    sys.stdout.write(json.dumps(dados, ensure_ascii=False) + "\n")
    return SAIDA_OK


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="projecoes.compilador")
    sub = parser.add_subparsers(dest="comando", required=True)

    p_comp = sub.add_parser("compilar")
    p_comp.add_argument("--raiz", default=None)
    p_comp.add_argument("--arvore", default=None)
    p_comp.add_argument("--revisao", default="local")
    p_comp.add_argument("--modo-biblioteca", action="store_true")
    p_comp.add_argument("--ativar", action="store_true")
    p_comp.add_argument("--ensaio", action="store_true")
    p_comp.add_argument("--forcar", action="store_true")
    p_comp.add_argument("--sem-compostos", action="store_true")
    p_comp.add_argument("--json", action="store_true")

    p_ativ = sub.add_parser("ativar")
    p_ativ.add_argument("digest")
    p_ativ.add_argument("--raiz", default=None)

    p_rev = sub.add_parser("reverter")
    p_rev.add_argument("--raiz", default=None)

    p_ler = sub.add_parser("ler")
    p_ler.add_argument("nome")
    p_ler.add_argument("--raiz", default=None)

    ns = parser.parse_args(list(argv) if argv is not None else None)
    if ns.comando == "compilar":
        return _cmd_compilar(ns)
    if ns.comando == "ativar":
        return _cmd_ativar(ns)
    if ns.comando == "reverter":
        return _cmd_reverter(ns)
    if ns.comando == "ler":
        return _cmd_ler(ns)
    return SAIDA_USO


if __name__ == "__main__":
    raise SystemExit(main())
