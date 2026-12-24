"""Montador enxuto de contexto no pré-voo de delegações (2026.4777.p2, r3, r9).

Compõe o prompt de sistema da delegação diretamente a partir da projeção compilada
(`projecoes/current/delegacoes/<slug>.yaml`), sem passar por `expediente abrir` nem
alterar `shape:roteiro`:
- júnior e pleno: só a instrução padrão, os parâmetros, com a régua citada pela chave já aberta, o
  que a senioridade manda fazer diante do não previsto e o fecho, por `montar_instrucao`, que o
  compilador da projeção também chama;
- sênior: a cadeira dita no despacho, com ofício, persona, chapéu opcional e instrumento/força, lidos
  pelo leitor único, mais superfície, peças, skills e fecho.

O fecho tem três saídas: `concluiu`, `parou-no-teto` e `faltou-informacao`. A peça que o despacho
cita e a Olaria não tem é recusada: a delegação trabalharia sem ela e responderia como se a tivesse.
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
    DESFECHO_FALTOU_INFORMACAO,
    DESFECHO_PAROU_NO_TETO,
    DESFECHO_SEM_DECLARACAO,
    RE_DESFECHO,
    SAIDA_DEPENDENCIA,
    SAIDA_OK,
    SAIDA_USO,
    SENIORIDADE_SENIOR,
    ErroDelegacao,
)

VERSAO_FORMATO_DELEGACOES = 1
_RE_SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_RE_CHAVE_DE_PECA = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*:[a-z0-9][A-Za-z0-9._/-]*")
PARAMETRO_REGUA = "regua"
SENIORIDADE_PLENO = "pleno"
# A primeira que a casa tiver no ar vale; a segunda é o nome anterior da mesma instrução.
CHAVES_DA_INSTRUCAO_DA_SENIOR = (
    "instrucao:trabalhar-como-cadeirinha-senior",
    "instrucao:trabalhar-como-cadeira-delegada",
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
    """Saída declarada na linha final ou, sem ela, `sem-desfecho-declarado`."""
    achados = RE_DESFECHO.findall(texto or "")
    return achados[-1].lower() if achados else DESFECHO_SEM_DECLARACAO


def _texto_da_peca(chave: str, ler_ficha: LeitorFichaFn) -> str:
    """Texto da peça que o despacho cita; a que não existe recusa o despacho."""
    conteudo = ler_ficha(chave)
    if isinstance(conteudo, Mapping):
        return f"```json\n{json.dumps(conteudo, ensure_ascii=False, indent=2)}\n```"
    if not (conteudo or "").strip():
        raise ErroDelegacao(SAIDA_USO, "peca-inexistente", f"{chave} não existe na Olaria ou não tem texto")
    return str(conteudo).strip()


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
        texto_chapeu = _texto_da_peca(chave_chapeu, leitor_ficha)
        pecas_lidas.append(chave_chapeu)
        linhas.extend(["", "## Chapéu", "", texto_chapeu])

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


def _bloco_abertura_da_senior(
    abertura_delegada: Mapping[str, Any],
    projecao: Mapping[str, Any],
    parametros: Mapping[str, Any],
    pecas_lidas: list[str],
) -> tuple[str, dict[str, Any]]:
    roteiro = str(abertura_delegada.get("roteiro") or "").strip()
    cadeira_slug = str(abertura_delegada.get("cadeira") or parametros.get("cadeira") or "").strip().removeprefix("cadeira:")
    persona_slug = str(abertura_delegada.get("persona") or "").strip() or None
    chapeu_slug = str(abertura_delegada.get("chapeu") or "").strip() or None
    instrumento = str(projecao.get("instrumento_de_delegacao") or "pedido-de-parecer")
    forca = str(projecao.get("forca_do_parecer") or "")
    for parte in abertura_delegada.get("partes") or ():
        if isinstance(parte, Mapping):
            ref = str(parte.get("ref") or "").strip()
            if ref and not ref.endswith(":") and ref not in pecas_lidas:
                pecas_lidas.append(ref)
    ator_res = {
        "tipo": "especialista",
        "chave": f"persona:{persona_slug or cadeira_slug}",
        "slug": cadeira_slug,
        "cadeira": cadeira_slug,
        "persona": persona_slug,
        "chapeu": chapeu_slug,
        "instrumento": instrumento,
        "forca_do_parecer": forca or None,
        "modo": str(abertura_delegada.get("modo") or "cadeirinha-senior"),
        "sessao_id": abertura_delegada.get("sessao_id"),
        "origem_sessao": abertura_delegada.get("origem_sessao"),
    }
    return roteiro, ator_res


def _bloco_instrucao_da_senior(
    ler_ficha: LeitorFichaFn,
    pecas_lidas: list[str],
) -> str:
    nova, anterior = CHAVES_DA_INSTRUCAO_DA_SENIOR
    # Sem o documento no ar, a leitura devolve a ficha em mapa, que não serve de instrução.
    chave = nova if isinstance(ler_ficha(nova), str) else anterior
    texto = _texto_da_peca(chave, ler_ficha)
    corpo = _RE_LINHA_ENTIDADE.sub("", texto.strip(), count=1)
    corpo = re.sub(r"\n{3,}", "\n\n", corpo).strip()
    if chave not in pecas_lidas:
        pecas_lidas.append(chave)
    return corpo


def _bloco_superficie_e_teto(projecao: Mapping[str, Any], *, eh_cadeira: bool = False) -> str:
    superficie = projecao.get("superficie") if isinstance(projecao.get("superficie"), Mapping) else {}
    verbos = list(superficie.get("verbos") or ())
    atos_por_verbo = superficie.get("atos_por_verbo") if isinstance(superficie.get("atos_por_verbo"), Mapping) else {}
    teto = projecao.get("teto") if isinstance(projecao.get("teto"), Mapping) else {}

    linhas = ["## Perfil e teto" if eh_cadeira else "## Superfície e teto", ""]
    if eh_cadeira:
        instrumento = str(projecao.get("instrumento_de_delegacao") or "").strip()
        forca = str(projecao.get("forca_do_parecer") or "").strip()
        if instrumento:
            sufixo = f" (força do parecer: {forca})" if forca else ""
            linhas.append(f"- Instrumento de delegação: {instrumento}{sufixo}.")
    if not verbos:
        linhas.append("- Modo sem ferramentas: avalie apenas a entrada entregue, sem acionar ferramentas externas.")
    elif eh_cadeira:
        linhas.append(
            "- Ferramentas disponíveis pela porta normal com o alcance de quem chamou, "
            "sem recorte de verbo, ato ou alvo, salvo delegar."
        )
        linhas.append(
            "- Não abra nem encerre expediente nem envie `sessao_id`: a sessão delegada já está aberta no servidor."
        )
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
        texto_peca = _texto_da_peca(chave, ler_ficha)
        pecas_lidas.append(chave)
        blocos.append(f"## Peça de referência: {chave}\n\n{texto_peca}")

    for skill_slug in pre_voo.get("skills") or ():
        s_limpo = str(skill_slug).strip()
        if not s_limpo:
            continue
        texto_skill = ler_skill(s_limpo)
        if texto_skill:
            skills_lidas.append(s_limpo)
            blocos.append(f"## Skill: {s_limpo}\n\n{texto_skill}")

    return "\n\n".join(blocos), pecas_lidas, skills_lidas


def _bloco_fecho_tres_saidas(em_nome_de: str | None = None, *, eh_cadeira: bool = False) -> str:
    leitor = ""
    if eh_cadeira or em_nome_de:
        chamador = (em_nome_de or "").strip()
        if chamador:
            leitor = (
                f"Quem chamou esta execução e lê a sua resposta é `{chamador}` "
                "(o dono não está nesta conversa). "
            )
        else:
            leitor = (
                "Quem chamou esta execução e lê a sua resposta é a cadeira chamadora "
                "(o dono não está nesta conversa). "
            )
    return (
        "## Contrato de encerramento (obrigatório)\n\n"
        f"{leitor}"
        "Esta execução corre em disparo único, sem ida e volta com quem chamou. "
        "Ao concluir, encerre a resposta com exatamente uma linha final no formato `DESFECHO: <valor>`, "
        "escolhendo uma das três saídas canônicas:\n"
        f"- `DESFECHO: {DESFECHO_CONCLUIU}` — encargo entregue.\n"
        f"- `DESFECHO: {DESFECHO_PAROU_NO_TETO}` — teto de turnos, chamadas ou tempo atingido antes de concluir; "
        "devolva o que já foi apurado e o que faltou.\n"
        f"- `DESFECHO: {DESFECHO_FALTOU_INFORMACAO}` — sem um dado que o encargo não traz, não dá para seguir; "
        "diga o que falta e devolva o que já foi apurado."
    )


def _bloco_nao_previsto(projecao: Mapping[str, Any]) -> str:
    """O que a cadeirinha faz diante do que a instrução não prevê, conforme a senioridade.

    A senioridade diz quanto se decide; o que se alcança é do recorte, igual nas duas.
    """
    parar = f"não decida: diga o que falta e encerre com `DESFECHO: {DESFECHO_FALTOU_INFORMACAO}`"
    segue = "Quando a instrução já diz o que fazer com o caso, siga a instrução."
    if projecao.get("senioridade") == SENIORIDADE_PLENO:
        regra = (
            f"{segue} No caso que ela não prevê, decida dentro da régua recebida e aponte o trecho da régua "
            f"que sustenta a decisão. Se nenhum trecho da régua cobre o caso, {parar}."
        )
    else:
        regra = f"{segue} No caso que ela não prevê, {parar}."
    return f"## O que a instrução não prevê\n\n{regra}"


_RE_LINHA_ENTIDADE = re.compile(r"(?m)^Entidade:[^\n]*\n?")


def montar_instrucao(
    projecao: Mapping[str, Any],
    *,
    corpo_instrucao: str = "",
    valores: Mapping[str, Any] | None = None,
) -> str:
    """O texto literal que a cadeirinha recebe como instrução.

    Na compilação, `corpo_instrucao` é o texto da instrução padrão, e cada parâmetro obrigatório
    fica como marcador `{nome}`. No despacho, o molde é o `instrucao_montada` da projeção, e os
    marcadores recebem os `valores`. A troca corre numa passada só, para um valor que contenha
    `{outro}` não ser preenchido de novo.
    """
    parametros = [str(p) for p in projecao.get("parametros_obrigatorios") or ()]
    molde = str(projecao.get("instrucao_montada") or "")
    if not molde:
        corpo = _RE_LINHA_ENTIDADE.sub("", corpo_instrucao.strip(), count=1)
        corpo = re.sub(r"\n{3,}", "\n\n", corpo).strip()
        if not corpo:
            perfil = projecao.get("perfil") if isinstance(projecao.get("perfil"), Mapping) else {}
            corpo = (
                "Você faz a tarefa recebida, uma vez só, sem ferramenta e sem ter a quem perguntar. "
                f"{perfil.get('resumo') or ''}"
            ).strip()
        blocos = [corpo]
        if parametros:
            entradas = "\n\n".join(f"<{p}>\n{{{p}}}\n</{p}>" for p in parametros)
            blocos.append(f"## Parâmetros recebidos\n\n{entradas}")
        blocos.append(_bloco_nao_previsto(projecao))
        blocos.append(_bloco_fecho_tres_saidas())
        molde = "\n\n".join(blocos) + "\n"
    if valores is None or not parametros:
        return molde
    marcador = re.compile(r"\{(" + "|".join(re.escape(p) for p in parametros) + r")\}")
    return marcador.sub(lambda m: str(valores.get(m.group(1)) or "").strip(), molde)


def _montar_instrucao_dita(projecao: Mapping[str, Any]) -> str:
    """Instrução da cadeirinha feita na hora: o texto do despacho, sem retoque, e os dois blocos da casa."""
    blocos = (str(projecao["instrucao_dita"]).strip(), _bloco_nao_previsto(projecao), _bloco_fecho_tres_saidas())
    return "\n\n".join(blocos) + "\n"


def _abrir_regua(
    parametros: Mapping[str, Any], ler_ficha: LeitorFichaFn
) -> tuple[Mapping[str, Any], tuple[str, ...]]:
    """Troca a régua citada pela chave pelo texto dela; régua escrita no despacho passa como veio."""
    chaves = str(parametros.get(PARAMETRO_REGUA) or "").replace(",", " ").split()
    if not chaves or not all(_RE_CHAVE_DE_PECA.fullmatch(chave) for chave in chaves):
        return parametros, ()
    textos = [f"{chave}\n\n{_texto_da_peca(chave, ler_ficha)}" for chave in chaves]
    return {**parametros, PARAMETRO_REGUA: "\n\n".join(textos)}, tuple(chaves)


def _contexto_cadeirinha(
    projecao: Mapping[str, Any], parametros: Mapping[str, Any], ler_ficha: LeitorFichaFn
) -> ContextoMontado:
    """A cadeirinha recebe só a instrução da projeção: a montada, com os valores do despacho, ou a dita nele."""
    dita = bool(str(projecao.get("instrucao_dita") or "").strip())
    if not dita and not str(projecao.get("instrucao_montada") or "").strip():
        raise ErroDelegacao(
            SAIDA_DEPENDENCIA,
            "projecao-delegacoes-invalida",
            f"projeção de {projecao.get('delegacao')!r} sem instrucao_montada",
        )
    chave_instrucao = str((projecao.get("pre_voo") or {}).get("instrucao") or "")
    ator = projecao.get("ator") if isinstance(projecao.get("ator"), Mapping) else {}
    ator_res = {
        "tipo": str(ator.get("tipo") or ""),
        "chave": str(ator.get("chave") or ""),
        "slug": str(ator.get("slug") or ""),
        "rotulo": str(ator.get("rotulo") or ator.get("slug") or ""),
    }
    valores, reguas = _abrir_regua(parametros, ler_ficha)
    return ContextoMontado(
        delegacao=str(projecao["delegacao"]),
        sistema=_montar_instrucao_dita(projecao) if dita else montar_instrucao(projecao, valores=valores),
        projecao=dict(projecao),
        ator_resolvido=ator_res,
        pecas_lidas=((chave_instrucao,) if chave_instrucao else ()) + reguas,
        skills_lidas=(),
    )


def montar_contexto(
    slug: str,
    parametros: Mapping[str, Any] | None = None,
    *,
    opcoes: OpcoesMontador | None = None,
    abertura_delegada: Mapping[str, Any] | None = None,
    em_nome_de: str | None = None,
) -> ContextoMontado:
    """Monta o contexto enxuto de pré-voo para a delegação informada."""
    opts = opcoes or OpcoesMontador()
    params = dict(parametros or {})
    projecao = carregar_projecao_delegacao(slug, projecoes_dir=opts.projecoes_dir)
    _validar_parametros_obrigatorios(projecao, params)

    ler_ficha = opts.leitor_ficha or ler_ficha_pelo_leitor
    if projecao.get("senioridade") != SENIORIDADE_SENIOR:
        return _contexto_cadeirinha(projecao, params, ler_ficha)

    ler_skill = opts.leitor_skill or (lambda s: ler_skill_padrao(s, harness_dir=opts.harness_dir))
    pecas_lidas: list[str] = []

    if isinstance(abertura_delegada, Mapping) and str(abertura_delegada.get("roteiro") or "").strip():
        bloco_ator, ator_res = _bloco_abertura_da_senior(
            abertura_delegada, projecao, params, pecas_lidas
        )
    else:
        bloco_ator, ator_res = _bloco_ator_especialista(projecao, params, ler_ficha, pecas_lidas)

    bloco_instrucao = _bloco_instrucao_da_senior(ler_ficha, pecas_lidas)
    blocos = [
        bloco_ator,
        bloco_instrucao,
        _bloco_superficie_e_teto(projecao, eh_cadeira=True),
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
    quem_chamou = (em_nome_de or str((abertura_delegada or {}).get("em_nome_de") or "")).strip() or None
    blocos.append(_bloco_fecho_tres_saidas(em_nome_de=quem_chamou, eh_cadeira=True))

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
        abertura_delegada = (
            pedido.get("abertura_delegada")
            if isinstance(pedido.get("abertura_delegada"), Mapping)
            else None
        )
        em_nome_de = str(pedido.get("em_nome_de") or "").strip() or None
        ctx = montar_contexto(
            slug,
            params,
            opcoes=OpcoesMontador(projecoes_dir=args.projecoes_dir),
            abertura_delegada=abertura_delegada,
            em_nome_de=em_nome_de,
        )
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
