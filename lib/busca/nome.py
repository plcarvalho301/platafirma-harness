"""nome.py — resolução de nome, cortes com qualificador, candidatos, conceitos e alvos (story 4427, DTs 1554 e 1555).

Contratos:
- platafirma-casa@referencias/instancias/verbo/busca.md, «Como um nome vira ficha»,
  «O que o verbo faz com o que voltou» e «O que o ler faz com a consulta por nome».
"""
from __future__ import annotations

import re
import shlex
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from cliente_io.recusa import Recusa, Recusas

from . import catalogo_db as casa_db
from . import catalogo_db as resolvedor
from .conceito import (
    ConceitoDeclarado,
    ErroDependenciaConceito,
    ResolvedorConceito,
    buscar_conceitos_por_nome,
    montar_ficha_conceito,
    normalizar_termo,
)
from .pedido import FILTROS_DISPONIVEIS, Pedido

REGRA_NOME = "verbo:busca §Como um nome vira ficha"
REGRA_PLANO = "verbo:busca §Como a condição vira plano"
_PREPOSICOES = frozenset({"de", "da", "do", "das", "dos"})
_STOPWORDS_PT = frozenset({
    "a", "ao", "aos", "as", "com", "da", "das", "de", "do", "dos", "e", "em",
    "na", "nas", "no", "nos", "o", "os", "ou", "para", "pela", "pelas", "pelo",
    "pelos", "por", "que", "se", "sem", "um", "uma", "umas", "uns",
})
_CLASSES_BIBLIOTECA = frozenset({"obra", "secao"})
_RE_PALAVRA_ESPACO = re.compile(r"\S+")

# O motor atende só a partição biblioteca (#4425); a frase nos documentos e nas fichas da casa
# se procura com `busca buscar casa --frase`, que não passa por ele.
PARTICAO_BUSCA_PELO_SENTIDO = "biblioteca"
TETO_CANDIDATOS = 10
# O passo de `resolver_nomes.sql` que acha a cadeia e a peça pelo apelido de um passo de cadeia de instruções.
PASSO_DO_APELIDO = 5
TETO_CLASSES_DISPONIVEIS = 10
_PISO_CANDIDATO = 0.50
_PISO_RATIO_NOME = 0.62
_PISO_RATIO_TOKEN = 0.80
_MIN_LEN_SUBSTRING = 3
_MIN_LEN_FRASE_TEXTO = 4
_MIN_LEN_TOKEN_FUZZY = 4


def chamada_busca_pelo_sentido(termo: str) -> str:
    """Chamada pronta da busca pelo sentido na biblioteca para pergunta de literatura."""
    return f"busca buscar {PARTICAO_BUSCA_PELO_SENTIDO} --necessidade {shlex.quote(termo)}"


def chamada_busca_na_casa(termo: str) -> str:
    """Chamada pronta para procurar o termo nos documentos e nas fichas da casa."""
    return f"busca buscar casa --frase {shlex.quote(termo)}"


def tokens_significativos(termo: str) -> list[str]:
    """Tokens normalizados do termo sem palavras funcionais curtas."""
    partes = [p for p in normalizar_termo(termo).split() if len(p) >= 2]
    filtrados = [p for p in partes if p not in _STOPWORDS_PT]
    return filtrados or partes


def eh_termo_da_casa(
    termo: str,
    candidatos: Sequence[Mapping[str, Any]],
    classes_disponiveis: Sequence[str] = (),
) -> bool:
    """Decide de forma determinística se o termo sem casamento é da casa ou de literatura."""
    limpo = (termo or "").strip()
    if ":" in limpo:
        prefixo = normalizar_termo(limpo.split(":", 1)[0]).replace(" ", "-")
        if prefixo and prefixo not in _CLASSES_BIBLIOTECA:
            if not classes_disponiveis or prefixo in classes_disponiveis:
                return True
    return bool(candidatos)


def proximo_termo_nao_casou(
    termo: str,
    candidatos: Sequence[Mapping[str, Any]],
    classes_disponiveis: Sequence[str] = (),
) -> list[dict[str, str]]:
    """Monta `proximo` apontando a busca na casa quando o termo é da casa, e biblioteca para literatura."""
    chamada = (
        chamada_busca_na_casa(termo)
        if eh_termo_da_casa(termo, candidatos, classes_disponiveis)
        else chamada_busca_pelo_sentido(termo)
    )
    return [
        {"tipo": "busca", "chamada": chamada},
        {"tipo": "nome-candidato", "termo": termo},
    ]


@dataclass(frozen=True)
class CorteQualificador:
    nucleo: str
    qualificador: str


def gerar_cortes_qualificador(termo: str) -> list[CorteQualificador]:
    """Gera cortes nas palavras `de`, `da`, `do`, `das` e `dos`, do núcleo mais longo ao mais curto."""
    partes = list(_RE_PALAVRA_ESPACO.finditer(termo))
    cortes: list[CorteQualificador] = []
    for idx in range(len(partes) - 2, 0, -1):
        m = partes[idx]
        if m.group(0).lower() in _PREPOSICOES:
            nucleo = termo[: m.start()].strip()
            qualificador = termo[m.end() :].strip()
            if nucleo and qualificador:
                cortes.append(CorteQualificador(nucleo=nucleo, qualificador=qualificador))
    return cortes


def gerar_subtermos_aproximados(termo: str) -> list[str]:
    """Extrai pares de palavras vizinhas e palavras significativas do termo, sem repetir o termo inteiro."""
    palavras = re.findall(r"\w+", termo)
    termo_limpo = " ".join(palavras).lower()
    vistos: set[str] = {termo_limpo, termo.strip().lower()}
    subtermos: list[str] = []

    for i in range(len(palavras) - 1):
        par = f"{palavras[i]} {palavras[i + 1]}"
        k = par.lower()
        if k not in vistos and any(ch.isalnum() for ch in par):
            vistos.add(k)
            subtermos.append(par)

    for p in palavras:
        k = p.lower()
        if k in _STOPWORDS_PT or len(k) < 2:
            continue
        if k not in vistos and any(ch.isalnum() for ch in p):
            vistos.add(k)
            subtermos.append(p)

    return subtermos


def _pontuar_nome(norm_termo: str, tokens: set[str], nm: str) -> float:
    if not nm or not norm_termo:
        return 0.0
    if nm == norm_termo:
        return 1.0
    melhor = 0.0
    if norm_termo in nm or (len(nm) >= _MIN_LEN_SUBSTRING and nm in norm_termo):
        melhor = max(melhor, 0.86)
    nm_tokens = {p for p in nm.split() if len(p) >= 2 and p not in _STOPWORDS_PT}
    if tokens and nm_tokens:
        comuns = len(tokens & nm_tokens)
        if comuns > 0:
            cobertura_pedido = comuns / len(tokens)
            cobertura_nome = comuns / len(nm_tokens)
            if cobertura_pedido >= 0.5 or cobertura_nome == 1.0:
                melhor = max(melhor, 0.52 + 0.32 * min(1.0, (cobertura_pedido + cobertura_nome) / 2.0))
        else:
            for t in tokens:
                if len(t) < _MIN_LEN_TOKEN_FUZZY:
                    continue
                for nt in nm_tokens:
                    if len(nt) >= _MIN_LEN_TOKEN_FUZZY and SequenceMatcher(None, t, nt).ratio() >= _PISO_RATIO_TOKEN:
                        melhor = max(melhor, 0.56)
    ratio = SequenceMatcher(None, norm_termo, nm).ratio()
    if ratio >= _PISO_RATIO_NOME:
        melhor = max(melhor, 0.40 + 0.40 * ratio)
    return melhor


def _pontuar_texto(norm_termo: str, tokens: set[str], texto_norm: str) -> float:
    if not texto_norm or not norm_termo:
        return 0.0
    if len(norm_termo) >= _MIN_LEN_FRASE_TEXTO and norm_termo in texto_norm:
        return 0.78
    if not tokens:
        return 0.0
    palavras_txt = set(texto_norm.split())
    comuns = sum(1 for t in tokens if t in palavras_txt)
    if comuns == 0:
        return 0.0
    if len(tokens) >= 2 and comuns == len(tokens):
        return 0.72
    frac = comuns / len(tokens)
    if len(tokens) >= 2 and frac > 0.5:
        return 0.52 + 0.16 * frac
    return 0.0


def pontuar_proximidade(
    norm_termo: str,
    tokens: Sequence[str],
    nomes_norm: Sequence[str],
    texto_norm: str,
) -> float:
    """Calcula pontuação determinística [0..1] de proximidade entre `termo` e uma classe ou ficha."""
    tok_set = set(tokens)
    melhor_nome = max((_pontuar_nome(norm_termo, tok_set, nm) for nm in nomes_norm if nm), default=0.0)
    melhor_texto = _pontuar_texto(norm_termo, tok_set, texto_norm)
    return max(melhor_nome, melhor_texto)


def rankear_classes_proximas(
    termo: str,
    classes: Sequence[str],
    *,
    limite: int = TETO_CLASSES_DISPONIVEIS,
) -> list[str]:
    """Ordena slugs de classes por proximidade com `termo` e corta no teto."""
    norm_termo = normalizar_termo(termo)
    tokens = set(tokens_significativos(termo))
    unicas = list(dict.fromkeys(str(c) for c in classes if c))

    def _chave(slug: str) -> tuple[float, float, int, str]:
        nm = normalizar_termo(slug)
        score = _pontuar_nome(norm_termo, tokens, nm)
        ratio = SequenceMatcher(None, norm_termo, nm).ratio() if norm_termo else 0.0
        return (-score, -ratio, len(slug), slug)

    return sorted(unicas, key=_chave)[:limite]


def _agrupar_por_ord(linhas: Sequence[dict]) -> dict[int, list[dict]]:
    grupos: dict[int, list[dict]] = {}
    for ln in linhas:
        grupos.setdefault(int(ln["ord"]), []).append(ln)
    return grupos


def _sem_apelido(linhas: Sequence[dict]) -> list[dict]:
    """Tira o que só o apelido achou: ele vale para procurar, e nunca como alvo de ligação nem como classe."""
    return [ln for ln in linhas if ln.get("passo") != PASSO_DO_APELIDO]


def _fichas_do_grupo(grupo: Sequence[dict]) -> list[dict]:
    vistas: set[str] = set()
    saida: list[dict] = []
    for ln in grupo:
        ch = ln.get("chave")
        if ch and ch not in vistas:
            vistas.add(str(ch))
            saida.append(ln)
    return saida


def _resolver_alvo_conceito(
    sessao: casa_db.SessaoLeitura,
    alvo_txt: str,
    *,
    resolvedor_conceito: ResolvedorConceito | None = None,
) -> resolvedor.Ficha | None:
    fn = resolvedor_conceito or buscar_conceitos_por_nome
    try:
        conceitos = fn(alvo_txt)
    except ErroDependenciaConceito:
        return None
    if len(conceitos) != 1 or not conceitos[0].chave_casa:
        return None
    return sessao.ficha_da_chave(conceitos[0].chave_casa)


def resolver_alvo_ligacao(
    sessao: casa_db.SessaoLeitura,
    alvo_txt: str,
    *,
    onde: str,
    classe_restrita: str | None = None,
    resolvedor_conceito: ResolvedorConceito | None = None,
) -> tuple[resolvedor.Ficha | None, Recusa | None]:
    """Resolve um alvo como chave humana exata primeiro, depois pelos quatro passos do nome e tesauro."""
    exata = sessao.ficha_da_chave(alvo_txt)
    if exata is not None and (classe_restrita is None or exata.classe == classe_restrita):
        return exata, None

    res = sessao.resolver_nomes([alvo_txt])
    if 1 in res.ords_negados:
        raise Recusa(
            4,
            "acesso-negado",
            onde=onde,
            recebido=alvo_txt,
            regra=REGRA_NOME,
            cura=f"acesso negado para ler as fichas nomeadas por «{alvo_txt}»",
            proximo="busca consultar --classe shape",
        )
    achadas = _fichas_do_grupo(_sem_apelido(res.linhas))
    if classe_restrita is not None:
        achadas = [ln for ln in achadas if ln.get("classe") == classe_restrita]

    if not achadas and classe_restrita in (None, "conceito"):
        f_conc = _resolver_alvo_conceito(sessao, alvo_txt, resolvedor_conceito=resolvedor_conceito)
        if f_conc is not None:
            return f_conc, None

    if not achadas:
        sugestao = f"busca consultar --classe {shlex.quote(classe_restrita or 'shape')}"
        return None, Recusa(
            2,
            "alvo-inexistente",
            onde=onde,
            recebido=alvo_txt,
            regra=REGRA_PLANO,
            cura=f"«{alvo_txt}» não é chave nem nome de ficha nenhuma",
            proximo=sugestao,
        )

    if len(achadas) > 1:
        lista_cand = ", ".join(f"{ln['chave']} ({ln['classe']})" for ln in achadas)
        primeira_chave = str(achadas[0]["chave"])
        return None, Recusa(
            2,
            "alvo-ambiguo",
            onde=onde,
            recebido=alvo_txt,
            regra=REGRA_PLANO,
            cura=f"«{alvo_txt}» nomeia {len(achadas)} fichas: {lista_cand}; passe a chave exata",
            proximo=f"busca consultar {shlex.quote(primeira_chave)}",
        )

    ficha_unica = sessao.ficha_da_chave(str(achadas[0]["chave"]))
    if ficha_unica is None:
        raise Recusa(
            5,
            "falha-interna",
            onde=onde,
            recebido=alvo_txt,
            regra=REGRA_PLANO,
            cura="a resolução do alvo devolveu chave ausente de casa.ficha",
            proximo="busca consultar --classe shape",
        )
    return ficha_unica, None


def _buscar_candidatos_aproximados(
    sessao: casa_db.SessaoLeitura,
    termo: str,
    *,
    limite: int = TETO_CANDIDATOS,
) -> list[dict[str, Any]]:
    norm_termo = normalizar_termo(termo)
    tokens = tokens_significativos(termo)
    melhor_por_chave: dict[str, tuple[float, bool, dict[str, Any]]] = {}

    def _registrar(chave: str, classe: str, rotulo: Any, score: float, *, e_classe: bool) -> None:
        if score < _PISO_CANDIDATO:
            return
        atual = melhor_por_chave.get(chave)
        if atual is None or score > atual[0]:
            melhor_por_chave[chave] = (
                score,
                e_classe,
                {"chave": chave, "classe": classe, "rotulo": rotulo},
            )

    subtermos = gerar_subtermos_aproximados(termo)
    if subtermos:
        res = sessao.resolver_nomes(subtermos)
        for ln in res.linhas:
            ch = ln.get("chave")
            if not ch:
                continue
            ord_idx = int(ln.get("ord") or 1) - 1
            sub = subtermos[ord_idx] if 0 <= ord_idx < len(subtermos) else ""
            eh_par = " " in sub
            score_sub = 0.92 if eh_par else 0.76
            _registrar(
                str(ch),
                str(ln["classe"]),
                ln.get("rotulo"),
                score_sub,
                e_classe=bool(ln.get("e_classe")),
            )

    if hasattr(sessao, "candidatos_proximos"):
        for ln in sessao.candidatos_proximos(tokens):
            ch = str(ln.get("chave") or "")
            cls = str(ln.get("classe") or "")
            if not ch or not cls:
                continue
            nomes = ln.get("nomes_norm") or [normalizar_termo(ch)]
            texto = str(ln.get("texto_norm") or "")
            score = pontuar_proximidade(norm_termo, tokens, nomes, texto)
            _registrar(ch, cls, ln.get("rotulo"), score, e_classe=bool(ln.get("e_classe")))

    ordenados = sorted(
        melhor_por_chave.values(),
        key=lambda item: (-item[0], not item[1], len(item[2]["chave"]), item[2]["chave"]),
    )
    return [item[2] for item in ordenados[:limite]]


@dataclass(frozen=True)
class _CorteResolvido:
    termo: str
    corte: CorteQualificador
    classe_slug: str
    fichas_qualificador: Sequence[dict]


def _executar_condicao_de_corte(
    sessao: casa_db.SessaoLeitura,
    resolvido: _CorteResolvido,
    *,
    tamanho_pagina: int = 50,
) -> dict[str, Any]:
    classe_slug = resolvido.classe_slug
    classe_uuid = sessao.uuid_da_classe(classe_slug)
    if classe_uuid is None:
        raise Recusa(
            5, "falha-interna", onde="classe", recebido=classe_slug, regra=REGRA_NOME,
            cura=f"a classe {classe_slug} sumiu do catálogo no retrato",
            proximo="busca consultar --classe shape",
        )
    sessao.exigir_autorizacao(classe_slug)

    alvos_uuids: list[str] = []
    chaves_qual: list[str] = []
    for fq in resolvido.fichas_qualificador:
        ch = str(fq["chave"])
        f_obj = sessao.ficha_da_chave(ch)
        if f_obj is not None:
            alvos_uuids.append(f_obj.uuid)
            chaves_qual.append(ch)

    pred = casa_db.PredicadoLigacao(
        n=1,
        propriedade_id=None,
        sentido="qualquer",
        alvos=tuple(alvos_uuids),
        passos=1,
    )
    resultado_db = sessao.consultar_fichas(
        {"classes_uuids": [classe_uuid], "ligacoes": [pred]},
        tamanho_pagina=tamanho_pagina,
    )
    return {
        "tipo_resultado": "condicao-por-nome",
        "termo": resolvido.termo,
        "classe": classe_slug,
        "classes_uuids": [classe_uuid],
        "condicao": {
            "nucleo": resolvido.corte.nucleo,
            "qualificador": resolvido.corte.qualificador,
            "chaves": chaves_qual,
        },
        "consulta": resultado_db,
    }


def _tentar_cortes_qualificador(
    sessao: casa_db.SessaoLeitura,
    termo: str,
    cortes: Sequence[CorteQualificador],
    grupos: dict[int, list[dict]],
    *,
    tamanho_pagina: int,
) -> dict[str, Any] | None:
    for idx, corte in enumerate(cortes):
        fichas_nuc = _fichas_do_grupo(grupos.get(2 + idx * 2, []))
        classes_nuc = [ln for ln in fichas_nuc if ln.get("e_classe")]
        fichas_qual = _fichas_do_grupo(grupos.get(3 + idx * 2, []))
        if len(classes_nuc) == 1 and fichas_qual:
            return _executar_condicao_de_corte(
                sessao,
                _CorteResolvido(termo, corte, str(classes_nuc[0]["chave"]), fichas_qual),
                tamanho_pagina=tamanho_pagina,
            )
    return None


def _proximo_shape_instanciavel(
    sessao: casa_db.SessaoLeitura,
    ficha: Mapping[str, Any] | None,
) -> list[dict[str, Any]] | None:
    """Sugere `busca consultar --classe <slug>` com contagem quando a ficha casada é shape instanciável."""
    if not isinstance(ficha, Mapping) or ficha.get("classe") != "shape":
        return None
    decl = ficha.get("declaracao")
    if not isinstance(decl, Mapping) or decl.get("instanciavel") is not True:
        return None
    slug = str(decl.get("slug") or "").strip()
    if not slug:
        slug = str(ficha.get("chave") or "").removeprefix("shape:").strip()
    if not slug or not hasattr(sessao, "contar_instancias"):
        return None
    contagem = sessao.contar_instancias(slug)
    if contagem is None:
        return None
    return [
        {
            "tipo": "instancias",
            "chamada": f"busca consultar --classe {shlex.quote(slug)}",
            "contagem": int(contagem),
        }
    ]


def _consultar_chave_humana_exata(
    sessao: casa_db.SessaoLeitura,
    ped: Pedido,
    termo: str,
) -> dict[str, Any] | None:
    try:
        exata = sessao.ficha_da_chave(termo.strip())
    except Recusa as exc:
        raise Recusas([exc]) from None
    if exata is None:
        return None
    ficha_lida: dict[str, Any] | None = None
    if ped.origem != "leitura":
        ficha_lida = sessao.ler_ficha(exata.chave, com_ligacoes=(ped.com_ligacoes == "com"))
    return {
        "tipo_resultado": "nome-casou",
        "termo": termo,
        "digest": sessao.digest_universo(),
        "fichas": [
            {
                "chave": exata.chave,
                "classe": exata.classe,
                "rotulo": None,
                "estado": None,
                "caminho": None,
                "passo": 1,
                "definicao": None,
            }
        ],
        "ficha": ficha_lida,
        "proximo": _proximo_shape_instanciavel(sessao, ficha_lida),
    }


def _consultar_conceito_declarado(
    sessao: casa_db.SessaoLeitura,
    ped: Pedido,
    termo: str,
    *,
    resolvedor_conceito: ResolvedorConceito | None = None,
) -> dict[str, Any] | None:
    fn = resolvedor_conceito or buscar_conceitos_por_nome
    try:
        conceitos = fn(termo)
    except ErroDependenciaConceito as exc:
        if termo.strip().lower().startswith("conceito:"):
            raise Recusas([Recusa(
                exc.saida,
                exc.codigo,
                onde="termo",
                recebido=termo,
                regra=REGRA_NOME,
                cura=exc.cura,
                proximo=f"busca consultar {shlex.quote(termo)}",
            )]) from None
        return None
    if not conceitos:
        return None
    if not sessao.autorizar("conceito"):
        raise Recusas([Recusa(
            4,
            "acesso-negado",
            onde="termo",
            recebido=termo,
            regra=REGRA_NOME,
            cura=f"acesso negado para ler a classe conceito nomeada por «{termo}»",
            proximo="busca consultar --classe shape",
        )])

    ficha_lida: dict[str, Any] | None = None
    if len(conceitos) == 1 and ped.origem != "leitura":
        c0 = conceitos[0]
        com_ligs = ped.com_ligacoes == "com"
        f_casa_dict: dict[str, Any] | None = None
        if c0.chave_casa:
            f_obj = sessao.ficha_da_chave(c0.chave_casa)
            if f_obj is not None:
                f_casa_dict = sessao.ficha_inteira(f_obj, com_ligacoes=com_ligs)
        ficha_lida = montar_ficha_conceito(c0, ficha_casa=f_casa_dict, com_ligacoes=com_ligs)

    return {
        "tipo_resultado": "nome-casou",
        "termo": termo,
        "fichas": [
            {
                "chave": c.chave,
                "classe": "conceito",
                "rotulo": c.rotulo,
                "estado": None,
                "caminho": None,
                "passo": c.passo,
                "definicao": c.definicao or None,
            }
            for c in conceitos
        ],
        "ficha": ficha_lida,
        "conceitos": list(conceitos),
    }


def _consultar_desenho_publicado(
    sessao: casa_db.SessaoLeitura,
    termo: str,
    digest: str | None,
) -> dict[str, Any] | None:
    if not hasattr(sessao, "consultar_desenhos"):
        return None
    desenhos = sessao.consultar_desenhos(termo)
    if not desenhos:
        return None
    fichas = [
        {
            "chave": f"desenho:{d['id']}",
            "classe": "desenho",
            "rotulo": str(d.get("titulo") or ""),
            "estado": None,
            "caminho": None,
            "passo": 1,
            "definicao": f"{d.get('tipo') or 'desenho'} em {d.get('formato') or ''}, versão {d.get('numero')}",
        }
        for d in desenhos
        if d.get("id")
    ]
    if not fichas:
        return None
    proximo = (
        [{"tipo": "ler", "chamada": f"busca ler {fichas[0]['chave']}"}]
        if len(fichas) == 1
        else None
    )
    return {
        "tipo_resultado": "nome-casou",
        "termo": termo,
        "digest": digest,
        "fichas": fichas,
        "ficha": None,
        "proximo": proximo,
    }


def registrar_termo_nao_casou(
    termo: str,
    ped: Pedido,
    *,
    candidatos_n: int,
    diretorio_log: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Grava o termo sem casamento no log da porta por cadeira, sem bloquear o retorno se falhar."""
    try:
        import oplog

        diretorio = (
            Path(diretorio_log)
            if diretorio_log is not None
            else (oplog.diretorio_do_ambiente(env) if env is not None else None)
        )
        ato = "ler" if ped.origem == "leitura" else "consultar"
        evento = {
            "evento": "termo_nao_casou",
            "tool": "busca",
            "ato": ato,
            "cadeira": ped.contexto.cadeira,
            "sessao_id": ped.contexto.sessao,
            "ordem_id": ped.contexto.ordem,
            "sujeito": ped.contexto.sujeito,
            "termo": termo,
            "candidatos_n": int(candidatos_n),
        }
        return bool(oplog.emitir(evento, diretorio_=diretorio))
    except Exception as exc:  # noqa: BLE001 - falha no log nunca bloqueia o retorno da consulta
        sys.stderr.write(f"[busca] aviso: falha ao gravar termo_nao_casou no oplog: {exc!r}\n")
        sys.stderr.flush()
        return False


def _montar_retorno_achadas(
    sessao: casa_db.SessaoLeitura,
    ped: Pedido,
    termo: str,
    digest: str | None,
    achadas: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    ficha_lida: dict[str, Any] | None = None
    if len(achadas) == 1 and ped.origem != "leitura":
        ficha_lida = sessao.ler_ficha(str(achadas[0]["chave"]), com_ligacoes=(ped.com_ligacoes == "com"))
    return {
        "tipo_resultado": "nome-casou",
        "termo": termo,
        "digest": digest,
        "fichas": [
            {
                "chave": str(ln["chave"]),
                "classe": str(ln["classe"]),
                "rotulo": ln.get("rotulo"),
                "estado": None,
                "caminho": None,
                "passo": int(ln["passo"]),
                "definicao": ln.get("definicao"),
            }
            for ln in achadas
        ],
        "ficha": ficha_lida,
        "proximo": _proximo_shape_instanciavel(sessao, ficha_lida),
    }


@dataclass(frozen=True)
class _LogNaoCasou:
    registrar: bool
    diretorio: Path | str | None
    env: Mapping[str, str] | None


def _montar_nao_casou(
    sessao: casa_db.SessaoLeitura,
    ped: Pedido,
    termo: str,
    digest: str | None,
    log_cfg: _LogNaoCasou,
) -> dict[str, Any]:
    candidatos = _buscar_candidatos_aproximados(sessao, termo)
    classes_todas: list[str] = []
    disponiveis: dict[str, Any] | None = None
    if not candidatos:
        classes_todas = sessao.classes_disponiveis()
        disponiveis = {
            "classes": rankear_classes_proximas(termo, classes_todas),
            "filtros": list(FILTROS_DISPONIVEIS),
        }
    if log_cfg.registrar:
        registrar_termo_nao_casou(
            termo,
            ped,
            candidatos_n=len(candidatos),
            diretorio_log=log_cfg.diretorio,
            env=log_cfg.env,
        )
    return {
        "tipo_resultado": "termo-nao-casou",
        "termo": termo,
        "digest": digest,
        "candidatos": candidatos if candidatos else None,
        "disponiveis": disponiveis,
        "proximo": proximo_termo_nao_casou(termo, candidatos, classes_todas),
    }


def consultar_por_nome(
    sessao: casa_db.SessaoLeitura,
    ped: Pedido,
    *,
    tamanho_pagina: int = 50,
    resolvedor_conceito: ResolvedorConceito | None = None,
    registrar_log: bool = True,
    diretorio_log: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve `ped.termo` como chave humana exata, passos do nome, cortes, tesauro ou `termo-nao-casou`."""
    if ped.termo is None:
        raise ValueError("consultar_por_nome exige pedido com termo")
    termo = ped.termo
    res_exato = _consultar_chave_humana_exata(sessao, ped, termo)
    if res_exato is not None:
        return res_exato
    cortes = gerar_cortes_qualificador(termo)
    termos_lote: list[str] = [termo]
    for c in cortes:
        termos_lote.append(c.nucleo)
        termos_lote.append(c.qualificador)

    res = sessao.resolver_nomes(termos_lote)
    grupos = _agrupar_por_ord(res.linhas)
    grupos_dos_cortes = {n: _sem_apelido(grupo) for n, grupo in grupos.items()}

    if 1 in res.ords_negados:
        raise Recusas([Recusa(
            4,
            "acesso-negado",
            onde="termo",
            recebido=termo,
            regra=REGRA_NOME,
            cura=f"acesso negado a todas as classes das fichas nomeadas por «{termo}»",
            proximo="busca consultar --classe shape",
        )])

    grupo_termo = grupos.get(1, [])
    norm_termo = str(grupo_termo[0].get("norm") or "") if grupo_termo else ""
    if not norm_termo:
        raise Recusas([Recusa(
            2,
            "termo-sem-letra",
            onde="termo",
            recebido=termo,
            regra=REGRA_NOME,
            cura="o termo normalizou para vazio no banco; passe letras de a a z ou números",
            proximo="busca consultar gabarito",
        )])

    achadas = _fichas_do_grupo(grupo_termo)
    if achadas:
        return _montar_retorno_achadas(sessao, ped, termo, res.digest, achadas)

    res_corte = _tentar_cortes_qualificador(sessao, termo, cortes, grupos_dos_cortes, tamanho_pagina=tamanho_pagina)
    if res_corte is not None:
        return res_corte

    res_conceito = _consultar_conceito_declarado(
        sessao, ped, termo, resolvedor_conceito=resolvedor_conceito,
    )
    if res_conceito is not None:
        res_conceito = dict(res_conceito)
        res_conceito["digest"] = res.digest
        return res_conceito

    res_desenho = _consultar_desenho_publicado(sessao, termo, res.digest)
    if res_desenho is not None:
        return res_desenho

    return _montar_nao_casou(
        sessao,
        ped,
        termo,
        res.digest,
        _LogNaoCasou(registrar_log, diretorio_log, env),
    )
