"""Montador enxuto de contexto no pré-voo de delegações (2026.4777.p2, r3, r9).

Compõe o prompt de sistema da delegação diretamente a partir da projeção compilada
(`projecoes/current/delegacoes/<slug>.yaml`) e das fichas vigentes lidas pelo leitor
único da casa, sem passar por `expediente abrir` nem alterar `shape:roteiro`:
- ramo `cadeirinha`: rótulo, domínios/chapéus e postura preferida sem voz nem cadeira;
- ramo `especialista`: ofício da cadeira, persona, chapéu opcional e instrumento/força;
- perfil, fronteira, o que não faz, superfície de ferramentas, peças, skills e fecho
  obrigatório de três saídas (`concluiu`, `parou-no-teto`, `parou-por-decisao-de-negocio`).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import raizes
import yaml

from . import (
    DESFECHO_CONCLUIU,
    DESFECHO_PAROU_NEGOCIO,
    DESFECHO_PAROU_NO_TETO,
    SAIDA_DEPENDENCIA,
    SAIDA_OK,
    SAIDA_USO,
    ErroDelegacao,
)

VERSAO_FORMATO_DELEGACOES = 1
_RE_SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_RE_DESFECHO = re.compile(
    r"(?im)^\s*(?:DESFECHO|FECHO)\s*:\s*(concluiu|parou-no-teto|parou-por-decisao-de-negocio)\s*$"
)
_PAGINAS_MAX = 200

LeitorFichaFn = Callable[[str], str | Mapping[str, Any] | None]
LeitorSkillFn = Callable[[str], str | None]


@dataclass(frozen=True, slots=True)
class OpcoesMontador:
    """Dependências injetáveis para o montador enxuto de pré-voo."""

    projecoes_dir: Path | None = None
    leitor_ficha: LeitorFichaFn | None = None
    leitor_skill: LeitorSkillFn | None = None
    harness_dir: Path | None = None


@dataclass(frozen=True, slots=True)
class ContextoMontado:
    """Resultado do pré-voo de uma delegação pronto para o adaptador de execução."""

    delegacao: str
    sistema: str
    projecao: dict[str, Any]
    ator_resolvido: dict[str, Any]
    pecas_lidas: tuple[str, ...]
    skills_lidas: tuple[str, ...]


def diretorio_projecoes_delegacao(projecoes_dir: Path | None = None) -> Path:
    """Resolve o diretório `projecoes/current/delegacoes` vigente."""
    if projecoes_dir is not None:
        return Path(projecoes_dir)
    env_proj = (os.environ.get("PF_PROJECOES_DIR") or "").strip()
    if env_proj:
        base = Path(env_proj)
        if base.name == "delegacoes":
            return base
        if (base / "delegacoes").is_dir():
            return base / "delegacoes"
        return base / "current" / "delegacoes"
    return raizes.release_raiz() / "projecoes" / "current" / "delegacoes"


def listar_delegacoes_compiladas(*, projecoes_dir: Path | None = None) -> frozenset[str]:
    """Devolve o conjunto de slugs de delegações compiladas na projeção vigente."""
    pasta = diretorio_projecoes_delegacao(projecoes_dir)
    if not pasta.is_dir():
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "projecao-delegacoes-ausente",
            f"projeção compilada de delegações ausente em {pasta}",
        )
    indice = pasta / "indice.json"
    try:
        doc = json.loads(indice.read_text(encoding="utf-8"))
    except FileNotFoundError:
        doc = None
    except (OSError, ValueError) as exc:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "projecao-delegacoes-ilegivel",
            f"índice de delegações ilegível em {indice}: {exc}",
        ) from exc
    itens = doc.get("delegacoes") if isinstance(doc, Mapping) else None
    if isinstance(itens, list):
        return frozenset(
            str(it.get("slug") or "").strip()
            for it in itens
            if isinstance(it, Mapping) and str(it.get("slug") or "").strip()
        )
    return frozenset(arq.stem for arq in pasta.glob("*.yaml") if _RE_SLUG.fullmatch(arq.stem))


def carregar_projecao_delegacao(
    slug: str,
    *,
    projecoes_dir: Path | None = None,
) -> dict[str, Any]:
    """Carrega e valida a projeção compilada `<slug>.yaml` da delegação."""
    limpo = slug.strip().removeprefix("delegacao:")
    if not limpo or not _RE_SLUG.fullmatch(limpo):
        raise ErroDelegacao(
            SAIDA_USO,
            "chave-invalida",
            f"slug de delegação inválido: {slug!r}",
        )
    pasta = diretorio_projecoes_delegacao(projecoes_dir)
    if not pasta.is_dir():
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "projecao-delegacoes-ausente",
            f"projeção compilada de delegações ausente em {pasta}",
        )
    arq = pasta / f"{limpo}.yaml"
    try:
        doc = yaml.safe_load(arq.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ErroDelegacao(
            SAIDA_USO,
            "alvo-desconhecido",
            f"delegação {limpo!r} fora da lista compilada em {pasta}",
        ) from exc
    except (OSError, yaml.YAMLError) as exc:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "projecao-delegacoes-ilegivel",
            f"projeção da delegação {limpo!r} ilegível: {exc}",
        ) from exc
    if not isinstance(doc, dict) or doc.get("versao_formato") != VERSAO_FORMATO_DELEGACOES:
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "projecao-delegacoes-invalida",
            f"projeção da delegação {limpo!r} fora do formato versão {VERSAO_FORMATO_DELEGACOES}",
        )
    return doc


def _extrair_item_leitor(resp: Mapping[str, Any]) -> Mapping[str, Any]:
    itens = resp.get("resultados")
    if isinstance(itens, list) and itens and isinstance(itens[0], Mapping):
        return itens[0]
    if isinstance(resp.get("resultado"), Mapping):
        return {"ok": bool(resp.get("ok", True)), "resultado": resp["resultado"]}
    if resp.get("ok") is False and isinstance(resp.get("recusa"), Mapping):
        return {"ok": False, "recusa": resp["recusa"]}
    return {}


def ler_ficha_pelo_leitor(chave: str) -> str | dict[str, Any] | None:
    """Lê ficha ou documento vigente pelo leitor único (`ClienteLeitor`)."""
    from cliente_io.leitor import (
        INTEIRO_MAX,
        ClienteLeitor,
        ContextoChamada,
        ErroClienteLeitor,
        SeletorParte,
    )

    cli = ClienteLeitor()
    ctx = ContextoChamada(
        sujeito=os.environ.get("PF_SUJEITO") or os.environ.get("PF_CADEIRA") or "delegacao",
        sessao_id=os.environ.get("PF_SESSAO") or None,
        ordem_id=os.environ.get("PF_ORDEM_ID") or None,
        verbo="busca",
        origem_autenticada="delegacao-montador",
        origem_declarada="delegacao-montador",
        prazo_ms=30_000,
    )
    pedaco = ""
    offset: int | None = None
    versao: str | None = None
    eh_markdown = False

    for _ in range(_PAGINAS_MAX):
        sel = SeletorParte(inteiro=True, max_bytes=INTEIRO_MAX, offset=offset, versao_pedida=versao)
        try:
            resp = cli.ler(ctx, [chave], seletor=sel)
        except (ErroClienteLeitor, OSError) as exc:
            raise ErroDelegacao(
                SAIDA_DEPENDENCIA,
                "leitor-indisponivel",
                f"leitor único indisponível ao ler {chave}: {exc}",
            ) from exc
        item = _extrair_item_leitor(resp)
        if not item or not item.get("ok"):
            rec = item.get("recusa") if isinstance(item.get("recusa"), Mapping) else {}
            if str(rec.get("saida") or "") in {"3", "5"} or str(rec.get("codigo") or "") in {
                "morada-sem-resposta",
                "tempo-esgotado",
                "dependencia-indisponivel",
                "leitor-ocupado",
            }:
                raise ErroDelegacao(
                    SAIDA_DEPENDENCIA,
                    "leitor-indisponivel",
                    f"leitor único indisponível ao ler {chave}: {rec.get('cura') or rec.get('codigo')}",
                )
            return None
        res = item.get("resultado")
        if not isinstance(res, Mapping):
            return None
        # Quando o arquivo em git ainda aguarda promoção, o leitor devolve a ficha JSON
        # da Olaria com morada="git", referencia=None e aviso de fallback; só texto de
        # arquivo publicado (referencia preenchida) deve pular o parse JSON.
        avisos = res.get("avisos") or ()
        eh_fallback_ficha = any("aguarda promocao" in str(a) for a in avisos)
        if res.get("referencia") and not eh_fallback_ficha:
            eh_markdown = True
        pedaco += str(res.get("conteudo") or "")
        if not res.get("parcial"):
            if eh_markdown:
                return pedaco.strip()
            try:
                parsed = json.loads(pedaco)
                return parsed if isinstance(parsed, dict) else pedaco.strip()
            except ValueError:
                return pedaco.strip()
        faixa = res.get("bytes") or [0, len(pedaco.encode("utf-8"))]
        offset = int(faixa[1])
        versao = str(res.get("versao") or "") or None
    raise ErroDelegacao(SAIDA_DEPENDENCIA, "ficha-longa-demais", f"ficha {chave} excedeu paginação")


def ler_skill_padrao(slug: str, *, harness_dir: Path | None = None) -> str | None:
    """Lê `skills/<slug>/SKILL.md` da árvore do harness ou da release vigente."""
    limpo = slug.strip().removeprefix("skill:")
    if not limpo or not _RE_SLUG.fullmatch(limpo):
        return None
    candidatos: list[Path] = []
    if harness_dir is not None:
        candidatos.append(Path(harness_dir) / "skills" / limpo / "SKILL.md")
    env_h = (os.environ.get("PF_HARNESS_DIR") or "").strip()
    if env_h:
        candidatos.append(Path(env_h) / "skills" / limpo / "SKILL.md")
    candidatos.append(Path(__file__).resolve().parents[2] / "skills" / limpo / "SKILL.md")
    candidatos.append(raizes.release() / "harness" / "skills" / limpo / "SKILL.md")
    for arq in candidatos:
        try:
            return arq.read_text(encoding="utf-8").strip()
        except OSError:
            continue
    return None


def extrair_desfecho(texto: str) -> str:
    """Extrai a saída declarada do fecho (`concluiu`, `parou-no-teto`, `parou-por-decisao-de-negocio`)."""
    achados = _RE_DESFECHO.findall(texto or "")
    if not achados:
        return DESFECHO_CONCLUIU
    ultimo = achados[-1].strip().lower()
    if ultimo == DESFECHO_PAROU_NEGOCIO:
        return DESFECHO_PAROU_NEGOCIO
    if ultimo == DESFECHO_PAROU_NO_TETO:
        return DESFECHO_PAROU_NO_TETO
    return DESFECHO_CONCLUIU


def _dado_texto(ficha: Mapping[str, Any] | None, campo: str) -> str:
    if not isinstance(ficha, Mapping):
        return ""
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else ficha
    bruto = dados.get(campo)
    if isinstance(bruto, list):
        return "\n".join(str(x).strip() for x in bruto if str(x).strip())
    return str(bruto or "").strip()


def _ligacoes_saida(ficha: Mapping[str, Any] | None, nome: str) -> list[str]:
    if not isinstance(ficha, Mapping):
        return []
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return []
    saida = ligs.get("saida") if isinstance(ligs.get("saida"), Mapping) else ligs
    bruto = saida.get(nome)
    if not isinstance(bruto, list):
        return [str(bruto).strip()] if isinstance(bruto, str) and bruto.strip() else []
    return [str(x).strip() for x in bruto if isinstance(x, str) and x.strip()]


def _validar_parametros_obrigatorios(
    projecao: Mapping[str, Any],
    parametros: Mapping[str, Any],
) -> None:
    pre_voo = projecao.get("pre_voo") if isinstance(projecao.get("pre_voo"), Mapping) else {}
    obrigatorios = pre_voo.get("parametros_obrigatorios") or ()
    faltando = [
        str(nome)
        for nome in obrigatorios
        if not str(parametros.get(str(nome)) or "").strip()
    ]
    if faltando:
        raise ErroDelegacao(
            SAIDA_USO,
            "parametro-obrigatorio-ausente",
            f"parâmetro(s) obrigatório(s) ausente(s) para delegacao:{projecao.get('delegacao')}: {', '.join(faltando)}",
        )


def _bloco_ator_cadeirinha(
    ator: Mapping[str, Any],
    leitor_ficha: LeitorFichaFn,
    pecas_lidas: list[str],
) -> tuple[str, dict[str, Any]]:
    slug = str(ator.get("slug") or "").strip()
    chave = str(ator.get("chave") or f"cadeirinha:{slug}")
    rotulo = str(ator.get("rotulo") or slug)
    ficha = leitor_ficha(chave)
    linhas = [
        f"# Ator: cadeirinha {rotulo} ({chave})",
        "",
        (
            "Você atua como cadeirinha auxiliar sob delegação da PlataFirma: sem cadeira própria, "
            "sem voz humana, sem rotina de expediente e sem autoridade para decidir o negócio."
        ),
    ]
    if isinstance(ficha, Mapping):
        pecas_lidas.append(chave)
        dominios = _ligacoes_saida(ficha, "domina")
        if dominios:
            linhas.append(f"- Domínios/chapéus declarados: {', '.join(dominios)}")
        posturas = _ligacoes_saida(ficha, "prefere")
        if posturas:
            postura_chave = posturas[0]
            linhas.append(f"- Postura preferida: {postura_chave}")
            texto_postura = leitor_ficha(postura_chave)
            if isinstance(texto_postura, str) and texto_postura.strip():
                pecas_lidas.append(postura_chave)
                linhas.extend(["", texto_postura.strip()])
    ator_res = {
        "tipo": "cadeirinha",
        "chave": chave,
        "slug": slug,
        "rotulo": rotulo,
    }
    return "\n".join(linhas), ator_res


def _bloco_ator_especialista(
    projecao: Mapping[str, Any],
    parametros: Mapping[str, Any],
    leitor_ficha: LeitorFichaFn,
    pecas_lidas: list[str],
) -> tuple[str, dict[str, Any]]:
    ator = projecao.get("ator") if isinstance(projecao.get("ator"), Mapping) else {}
    dinamico = bool(ator.get("dinamico"))
    param_nome = str(ator.get("parametro") or "cadeira")
    cadeira_slug = (
        str(parametros.get(param_nome) or "").strip().removeprefix("cadeira:")
        if dinamico
        else str(ator.get("slug") or "").strip()
    )
    if not cadeira_slug or not _RE_SLUG.fullmatch(cadeira_slug):
        raise ErroDelegacao(
            SAIDA_USO,
            "parametro-invalido",
            f"parâmetro '{param_nome}' inválido para especialista: {cadeira_slug!r}",
        )
    chapeu_slug = str(parametros.get("chapeu") or "").strip().removeprefix("chapeu:")
    instrumento = str(projecao.get("instrumento_de_delegacao") or "pedido-de-parecer")
    forca = str(projecao.get("forca_do_parecer") or "")

    linhas = [
        f"# Ator: especialista da cadeira {cadeira_slug}",
        "",
        f"Instrumento de delegação: {instrumento}"
        + (f" (força do parecer: {forca})" if forca else "")
        + ".",
        "Você responde pelo ofício técnico desta cadeira em disparo único, sem rotina de expediente humano.",
    ]

    chave_cadeira = f"cadeira:{cadeira_slug}"
    doc_cadeira = leitor_ficha(chave_cadeira)
    if doc_cadeira is None:
        raise ErroDelegacao(
            SAIDA_USO,
            "cadeira-inexistente",
            f"cadeira {cadeira_slug!r} não encontrada no fichário",
        )
    pecas_lidas.append(chave_cadeira)
    if isinstance(doc_cadeira, str) and doc_cadeira.strip():
        linhas.extend(["", "## Ofício da cadeira", "", doc_cadeira.strip()])

    chave_persona = f"persona:{cadeira_slug}"
    doc_persona = leitor_ficha(chave_persona)
    if isinstance(doc_persona, str) and doc_persona.strip():
        pecas_lidas.append(chave_persona)
        linhas.extend(["", "## Persona", "", doc_persona.strip()])

    if chapeu_slug:
        chave_chapeu = f"chapeu:{chapeu_slug}"
        doc_chapeu = leitor_ficha(chave_chapeu)
        if isinstance(doc_chapeu, str) and doc_chapeu.strip():
            pecas_lidas.append(chave_chapeu)
            linhas.extend(["", "## Chapéu", "", doc_chapeu.strip()])

    ator_res = {
        "tipo": "especialista",
        "chave": chave_persona,
        "slug": cadeira_slug,
        "cadeira": cadeira_slug,
        "chapeu": chapeu_slug or None,
        "instrumento": instrumento,
        "forca_do_parecer": forca or None,
    }
    return "\n".join(linhas), ator_res


def _bloco_perfil_e_superficie(
    projecao: Mapping[str, Any],
    leitor_ficha: LeitorFichaFn,
    pecas_lidas: list[str],
) -> str:
    perfil = projecao.get("perfil") if isinstance(projecao.get("perfil"), Mapping) else {}
    perfil_chave = str(perfil.get("chave") or f"perfil:{perfil.get('slug', '')}")
    ficha_perfil = leitor_ficha(perfil_chave)
    if isinstance(ficha_perfil, Mapping):
        pecas_lidas.append(perfil_chave)

    resumo = _dado_texto(ficha_perfil if isinstance(ficha_perfil, Mapping) else None, "resumo") or str(
        perfil.get("resumo") or ""
    )
    fronteira = _dado_texto(ficha_perfil if isinstance(ficha_perfil, Mapping) else None, "fronteira") or str(
        perfil.get("fronteira") or ""
    )
    nao_faz = _dado_texto(ficha_perfil if isinstance(ficha_perfil, Mapping) else None, "nao-faz") or str(
        projecao.get("nao_faz") or ""
    )
    fecho_ficha = _dado_texto(ficha_perfil if isinstance(ficha_perfil, Mapping) else None, "fecho")

    superficie = projecao.get("superficie") if isinstance(projecao.get("superficie"), Mapping) else {}
    verbos = list(superficie.get("verbos") or ())
    atos_por_verbo = superficie.get("atos_por_verbo") if isinstance(superficie.get("atos_por_verbo"), Mapping) else {}
    teto = projecao.get("teto") if isinstance(projecao.get("teto"), Mapping) else {}

    linhas = [
        f"## Perfil: {perfil.get('rotulo') or perfil.get('slug')} ({perfil_chave})",
    ]
    if resumo:
        linhas.extend(["", resumo])
    if fronteira:
        linhas.extend(["", "### Fronteira", "", fronteira])
    if nao_faz and nao_faz != fronteira:
        linhas.extend(["", "### O que não faz", "", nao_faz])
    if fecho_ficha:
        linhas.extend(["", "### Fecho do perfil", "", fecho_ficha])

    linhas.extend(["", "### Superfície e teto", ""])
    if not verbos:
        linhas.append("- Modo sem ferramentas: avalie apenas a entrada entregue, sem acionar ferramentas externas.")
    else:
        for v in verbos:
            atos = atos_por_verbo.get(v) or ()
            atos_txt = ", ".join(str(a) for a in atos) if atos else "(conforme porta)"
            linhas.append(f"- Verbo `{v}`: atos permitidos [{atos_txt}]")
        linhas.append(
            "- Não abra expediente humano nem envie `sessao_id`: a subsessão já está autenticada no servidor."
        )
    linhas.append(
        f"- Teto fixo: {teto.get('turnos', '?')} turno(s), {teto.get('chamadas', '?')} chamada(s) de ferramenta, "
        f"{teto.get('tempo_maximo', '?')} s."
    )
    return "\n".join(linhas)


def _bloco_pecas_e_skills(
    projecao: Mapping[str, Any],
    parametros: Mapping[str, Any],
    *,
    ler_ficha: LeitorFichaFn,
    ler_skill: LeitorSkillFn,
) -> tuple[str, list[str], list[str]]:
    pre_voo = projecao.get("pre_voo") if isinstance(projecao.get("pre_voo"), Mapping) else {}
    chaves_pecas: list[str] = [str(p).strip() for p in (pre_voo.get("pecas") or ()) if str(p).strip()]
    for campo_param, prefixo in (("procedimento", "procedimento:"), ("gabarito", "gabarito:")):
        val = str(parametros.get(campo_param) or "").strip()
        if val:
            chave = val if ":" in val else f"{prefixo}{val}"
            if chave not in chaves_pecas:
                chaves_pecas.append(chave)

    blocos: list[str] = []
    pecas_lidas: list[str] = []
    skills_lidas: list[str] = []
    for chave in chaves_pecas:
        conteudo = ler_ficha(chave)
        if isinstance(conteudo, str) and conteudo.strip():
            pecas_lidas.append(chave)
            blocos.append(f"## Peça de referência: {chave}\n\n{conteudo.strip()}")
        elif isinstance(conteudo, Mapping):
            pecas_lidas.append(chave)
            blocos.append(
                f"## Peça de referência: {chave}\n\n```json\n{json.dumps(conteudo, ensure_ascii=False, indent=2)}\n```"
            )

    for skill_slug in pre_voo.get("skills") or ():
        s_limpo = str(skill_slug).strip()
        if not s_limpo:
            continue
        texto_skill = ler_skill(s_limpo)
        if texto_skill:
            skills_lidas.append(s_limpo)
            blocos.append(f"## Skill: {s_limpo}\n\n{texto_skill}")

    return "\n\n".join(blocos), pecas_lidas, skills_lidas


def _bloco_fecho_tres_saidas() -> str:
    return (
        "## Contrato de encerramento (obrigatório)\n\n"
        "Esta execução corre em disparo único, sem ida e volta com quem chamou. "
        "Ao concluir, encerre a resposta com exatamente uma linha final no formato `DESFECHO: <valor>`, "
        "escolhendo uma das três saídas canônicas:\n"
        f"- `DESFECHO: {DESFECHO_CONCLUIU}` — encargo entregue dentro da fronteira declarada.\n"
        f"- `DESFECHO: {DESFECHO_PAROU_NO_TETO}` — teto de turnos, chamadas ou tempo atingido antes de concluir; "
        "devolva o que já foi apurado e o que faltou.\n"
        f"- `DESFECHO: {DESFECHO_PAROU_NEGOCIO}` — esbarrou em decisão de negócio, escolha de escopo ou desvio sem regra "
        "fora da fronteira; devolva explicitamente o ponto em aberto a quem chamou, sem alterar o catálogo."
    )


_RE_LINHA_ENTIDADE = re.compile(r"(?m)^Entidade:[^\n]*\n?")


def _contexto_so_instrucao(
    projecao: Mapping[str, Any],
    chave_instrucao: str,
    ler_ficha: LeitorFichaFn,
) -> ContextoMontado:
    """Monta o texto de sistema só com o corpo da instrução injetada declarada no pré-voo.

    Modelo pequeno segue instrução pura e não segura contexto genérico: quando a delegação
    aponta uma instrução, ela é todo o texto de sistema, sem os blocos de ator, perfil e fecho.
    O fecho de três saídas passa a ser responsabilidade do texto da instrução.
    """
    texto = ler_ficha(chave_instrucao)
    if not isinstance(texto, str) or not texto.strip():
        raise ErroDelegacao(
            SAIDA_USO,
            "instrucao-inexistente",
            f"instrução {chave_instrucao!r} sem texto no fichário",
        )
    corpo = _RE_LINHA_ENTIDADE.sub("", texto.strip(), count=1)
    corpo = re.sub(r"\n{3,}", "\n\n", corpo).strip()
    ator = projecao.get("ator") if isinstance(projecao.get("ator"), Mapping) else {}
    ator_res = {
        "tipo": str(ator.get("tipo") or ""),
        "chave": str(ator.get("chave") or ""),
        "slug": str(ator.get("slug") or ""),
        "rotulo": str(ator.get("rotulo") or ator.get("slug") or ""),
    }
    return ContextoMontado(
        delegacao=str(projecao["delegacao"]),
        sistema=corpo + "\n",
        projecao=dict(projecao),
        ator_resolvido=ator_res,
        pecas_lidas=(chave_instrucao,),
        skills_lidas=(),
    )


def montar_contexto(
    slug: str,
    parametros: Mapping[str, Any] | None = None,
    *,
    opcoes: OpcoesMontador | None = None,
) -> ContextoMontado:
    """Monta o contexto enxuto de pré-voo para a delegação informada."""
    opts = opcoes or OpcoesMontador()
    params = dict(parametros or {})
    projecao = carregar_projecao_delegacao(slug, projecoes_dir=opts.projecoes_dir)
    _validar_parametros_obrigatorios(projecao, params)

    ler_ficha = opts.leitor_ficha or ler_ficha_pelo_leitor
    pre_voo_proj = projecao.get("pre_voo") if isinstance(projecao.get("pre_voo"), Mapping) else {}
    chave_instrucao = str(pre_voo_proj.get("instrucao") or "").strip()
    if chave_instrucao:
        return _contexto_so_instrucao(projecao, chave_instrucao, ler_ficha)

    ler_skill = opts.leitor_skill or (lambda s: ler_skill_padrao(s, harness_dir=opts.harness_dir))
    pecas_lidas: list[str] = []

    ator = projecao.get("ator") if isinstance(projecao.get("ator"), Mapping) else {}
    tipo_ator = str(ator.get("tipo") or "")
    if tipo_ator == "cadeirinha":
        bloco_ator, ator_res = _bloco_ator_cadeirinha(ator, ler_ficha, pecas_lidas)
    elif tipo_ator == "especialista":
        bloco_ator, ator_res = _bloco_ator_especialista(projecao, params, ler_ficha, pecas_lidas)
    else:
        raise ErroDelegacao(
            SAIDA_USO,
            "ator-nao-suportado",
            f"tipo de ator não suportado no montador: {tipo_ator!r}",
        )

    blocos = [
        bloco_ator,
        _bloco_perfil_e_superficie(projecao, ler_ficha, pecas_lidas),
    ]
    bloco_extra, pecas_extra, skills_lidas = _bloco_pecas_e_skills(
        projecao,
        params,
        ler_ficha=ler_ficha,
        ler_skill=ler_skill,
    )
    pecas_lidas.extend(pecas_extra)
    if bloco_extra:
        blocos.append(bloco_extra)
    blocos.append(_bloco_fecho_tres_saidas())

    return ContextoMontado(
        delegacao=str(projecao["delegacao"]),
        sistema="\n\n".join(blocos) + "\n",
        projecao=projecao,
        ator_resolvido=ator_res,
        pecas_lidas=tuple(pecas_lidas),
        skills_lidas=tuple(skills_lidas),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI por processo `python -m delegacao.montador --stdin-json`."""
    parser = argparse.ArgumentParser(prog="delegacao.montador")
    parser.add_argument("--stdin-json", action="store_true")
    parser.add_argument("--projecoes-dir", type=Path, default=None)
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        bruto = sys.stdin.read()
        pedido = json.loads(bruto) if bruto.strip() else {}
        if not isinstance(pedido, Mapping):
            raise ErroDelegacao(SAIDA_USO, "entrada-invalida", "stdin deve ser objeto JSON")
        slug = str(pedido.get("delegacao") or "").strip()
        params = pedido.get("parametros") if isinstance(pedido.get("parametros"), Mapping) else {}
        ctx = montar_contexto(slug, params, opcoes=OpcoesMontador(projecoes_dir=args.projecoes_dir))
    except ErroDelegacao as exc:
        sys.stderr.write(
            json.dumps({"erro": exc.detalhe, "codigo": exc.codigo}, ensure_ascii=False) + "\n"
        )
        return exc.saida
    except ValueError as exc:
        sys.stderr.write(
            json.dumps({"erro": f"JSON inválido: {exc}", "codigo": "entrada-invalida"}, ensure_ascii=False)
            + "\n"
        )
        return SAIDA_USO

    sys.stdout.write(
        json.dumps(
            {
                "delegacao": ctx.delegacao,
                "sistema": ctx.sistema,
                "projecao": ctx.projecao,
                "ator_resolvido": ctx.ator_resolvido,
                "pecas_lidas": list(ctx.pecas_lidas),
                "skills_lidas": list(ctx.skills_lidas),
            },
            ensure_ascii=False,
        )
        + "\n"
    )
    return SAIDA_OK


if __name__ == "__main__":
    raise SystemExit(main())
