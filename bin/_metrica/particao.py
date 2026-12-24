"""metrica com fonte: a leitura da partição `log` do acervo, que `dia`, `verbos` e `turnos` usam.

    D5.5  GET /acervo/log/dias               a linhagem: cobertura, motivo e versão do extrator por dia
    D5.7  GET /acervo/log/giros/medida       giros por tool, ato, classe, origem e cadeira (contagem ou latência)
    D5.8  GET /acervo/log/turnos/medida      sessão > turno > giro, sempre por `turno_fonte`

MODULO IMPORTAVEL (como `abertura`): `bin/metrica` o carrega e passa a API, a data de hoje e a pergunta «o
bruto desse dia não existe?». Aqui não se abre arquivo de log: quem lê o bruto é só `lib/oplog`.

DIA SEM PASSADA NÃO É ZERO. O dia fechado que a partição não tem sai `ausente` com o motivo, e nunca com
contagem: `sem_arquivo` (o bruto do dia não existe), `nao_extraido` (existe e a passada não rodou),
`extracao_falhou` (a passada reprovou). O dia ABERTO (hoje) sai `ausente` com `dia_aberto`: D5.1 recusa dia
aberto, e a partição só o recebe depois da meia-noite. Quem quer o número de hoje lê o bruto (`--fonte bruto`).

O QUE A PARTIÇÃO NÃO RESPONDE, e sai declarado em `so_no_bruto` em vez de sumir: D5.7 agrega por dia, hora,
tool, ato, classe, origem e cadeira, então a fita (`ordem_id`), a cadeia de erro, o pedido de ajuda e a
deduplicação por lote só existem no bruto. A partição não leva argumento, e é por isso que `casos`, `tateio` e
`comportamento` ficam no bruto (D5.9).

A CONTA DE ERRO é a da classe do giro: erro é `gramatica`, `negada`, `execucao` ou `interrompida`;
`ok` e `negativa` (o veredito exit 1) não são. O bruto de antes de 15/09 contava `exit != 0` fora de predicado;
as duas contas diferem na `negativa` de verbo que não é predicado, e `negativas` sai à parte para a diferença
não sumir.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, timedelta

import oplog_extracao as extracao

FONTE = "partição"
BRUTO = "bruto"
MOTIVO_ABERTO = "dia_aberto"

CLASSES = extracao.CLASSES
CLASSES_DE_ERRO = ("gramatica", "negada", "execucao", "interrompida")

# O que o bruto responde e a partição não: o texto do aviso e o ato que o traz.
SO_NO_BRUTO_DIA = ("giros_por_fita", "profundidade_de_cadeia", "giros_de_help")
SO_NO_BRUTO_VERBOS = ("giros_distintos", "erros_distintos", "taxa_distinta", "ajuda", "itens e lotes do transporte")

# Os sinais que `casos`, `tateio` e `comportamento` leem do bruto e que a partição ainda NÃO leva (D1: o giro
# não tem esses campos). Antes do primeiro corte (#3354) cada um precisa atravessar, ou o ato perde a leitura.
SINAIS_QUE_FALTAM = {
    "classe_erro": "tateio, verbos: caminho, faixa, binario, gramatica e recusado; a `classe` do giro os junta em "
                   "negativa, gramatica e negada",
    "evento": "tateio, casos, dia: sem_verbo, cwd_recusado e escrita_recusada; a `classe` os junta com o exit 2 em "
              "gramatica, e a recusa da porta deixa de se separar do uso invalido",
    "verbo recusado": "casos: o nome do verbo que a porta recusou (hoje texto digitado, que não atravessa)",
    "ajuda": "dia, tateio, comportamento: o pedido de ajuda se deduz do argumento (--help), que não atravessa",
    "veredito": "dia, tateio: `repo git ... grep` sem achado é veredito e se deduz do argumento",
    "via": "verbos: o despachante do lote (malote ou run_command) que carrega o item; no bruto, `metrica eventos` "
           "e `metrica dia --fonte bruto` (`giros_por_via`) já o leem (#3414)",
    "poda_modo": "verbos: o modo da poda (inteiro, igual, intocavel) dos bytes servidos pelo transporte",
}


def dias_entre(desde: str, ate: str) -> list[str]:
    a, b = date.fromisoformat(desde), date.fromisoformat(ate)
    return [(a + timedelta(days=n)).isoformat() for n in range((b - a).days + 1)]


# --- a cobertura (D5.5) -----------------------------------------------------------------------------

def cobertura(api, dias: list[str], hoje: date, bruto_ausente, detalhe: bool = False) -> list[dict]:
    """Uma linha por dia pedido, todos, em ordem: `{dia, cobertura, motivo, versao_extrator}`. `ausente` leva o
    motivo; `completo` e `parcial` não. Com `detalhe`, também o sha256 e a passada (as contagens que fecham a
    conta do dia). `bruto_ausente(dia)` diz se o arquivo do bruto não existe: separa `sem_arquivo` de
    `nao_extraido`, que a API não sabe (ela só conhece o dia que alguém declarou)."""
    fechados = [d for d in dias if date.fromisoformat(d) < hoje]
    achados: dict[str, dict] = {}
    if fechados:
        _, corpo = api.chamar("GET", "/acervo/log/dias", params={"desde": fechados[0], "ate": fechados[-1]})
        achados = {linha["dia"]: linha for linha in (corpo or {}).get("itens", [])}
    saida = []
    for d in dias:
        if d not in fechados:
            saida.append({"dia": d, "cobertura": "ausente", "motivo": MOTIVO_ABERTO, "versao_extrator": None})
            continue
        linha = achados.get(d) or {}
        cob = linha.get("cobertura") or "ausente"
        motivo = None
        if cob == "ausente":
            motivo = linha.get("motivo") or "nao_extraido"
            if motivo == "nao_extraido" and bruto_ausente(d):
                motivo = "sem_arquivo"
        item = {"dia": d, "cobertura": cob, "motivo": motivo, "versao_extrator": linha.get("versao_extrator")}
        if detalhe and cob != "ausente":
            item["sha256"] = linha.get("sha256")
            item["passada"] = linha.get("passada")
        saida.append(item)
    return saida


def _ausentes(cob: list[dict]) -> list[str]:
    return [c["dia"] for c in cob if c["cobertura"] == "ausente"]


def _versoes(cob: list[dict]) -> list[str]:
    return sorted({c["versao_extrator"] for c in cob if c.get("versao_extrator")})


# --- as medidas (D5.7, D5.8) --------------------------------------------------------------------------

def medir_giros(api, desde: str, ate: str, por: list[str], medida: str = "contagem") -> dict:
    _, corpo = api.chamar("GET", "/acervo/log/giros/medida",
                          params={"desde": desde, "ate": ate, "por": ",".join(por), "medida": medida})
    return corpo or {}


def medir_turnos(api, desde: str, ate: str, por: list[str]) -> dict:
    params = {"desde": desde, "ate": ate}
    if por:
        params["por"] = ",".join(por)
    _, corpo = api.chamar("GET", "/acervo/log/turnos/medida", params=params)
    return corpo or {}


# --- a conta dos giros: uma só, para as duas fontes ---------------------------------------------------

def contas(por_tool_e_classe: Counter, por_origem: Counter) -> dict:
    """As chaves que `metrica dia` dá nas DUAS fontes, com as mesmas regras de agrupamento, para a conferência
    ser uma diferença de dois JSON: giros por tool e classe, por tool, por classe e por origem."""
    por_tool, por_classe = Counter(), Counter()
    for (tool, classe), n in por_tool_e_classe.items():
        por_tool[tool] += n
        por_classe[classe] += n
    def ordem(c: Counter) -> dict:
        return dict(sorted(c.items(), key=lambda kv: (-kv[1], str(kv[0]))))
    return {
        "giros_tipo_giro": sum(por_tool_e_classe.values()),
        "giros_por_origem": ordem(por_origem),
        "giros_por_classe": ordem(por_classe),
        "giros_por_tool": ordem(por_tool),
        "giros_por_tool_e_classe": {f"{t}:{c}": n for (t, c), n in sorted(por_tool_e_classe.items())},
    }


def contas_do_bruto(giros: list[dict]) -> dict:
    """Das linhas do bruto que o dia lê (`giros_do_dia`): as que a partição guarda como `giro` ou `abertura` entram,
    pela MESMA regra do extrator (`tipo_particao`, `classe_do_giro`, `origem_do_evento`). A linha que não tem
    tradução fica fora e conta em `sem_traducao`."""
    por_tc, por_origem, sem = Counter(), Counter(), Counter()
    for g in giros:
        reg = g["bruto"]
        try:
            tipo = extracao.tipo_particao(reg)
            if tipo == "abertura":
                por_tc[("monta_sessao", "ok")] += 1
                por_origem[extracao.origem_do_evento(reg)] += 1
                continue
            if tipo != "giro":
                continue
            bloco = extracao.bloco_giro(reg)
        except extracao.SemTraducao as e:
            sem[e.evento] += 1
            continue
        por_tc[(bloco["tool"], bloco["classe"])] += 1
        por_origem[extracao.origem_do_evento(reg)] += 1
    r = contas(por_tc, por_origem)
    if sem:
        r["sem_traducao"] = dict(sorted(sem.items()))
    return r


# --- metrica dia ---------------------------------------------------------------------------------------

def _regra_de_erro() -> dict:
    return {"erro": list(CLASSES_DE_ERRO), "fora_do_erro": [c for c in CLASSES if c not in CLASSES_DE_ERRO]}


def _aberturas_do_dia(api, dia: str) -> list[dict]:
    """Lê os eventos de tipo `abertura` do dia (D5.6) para recuperar hora, cadeira e origem."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    fuso = ZoneInfo("America/Sao_Paulo")
    series = Counter()
    cursor = None
    for _ in range(20):
        params = {"tipo": "abertura", "limite": 1000}
        if cursor:
            params["cursor"] = cursor
        _, corpo = api.chamar("GET", f"/acervo/log/dias/{dia}/eventos", params=params)
        itens = (corpo or {}).get("itens") or []
        for it in itens:
            ts = it.get("ts")
            hora = None
            if isinstance(ts, str) and ts:
                try:
                    hora = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(fuso).hour
                except ValueError:
                    hora = None
            series[(dia, hora, it.get("cadeira"), it.get("origem") or "cadeira")] += 1
        cursor = (corpo or {}).get("proximo")
        if not cursor:
            break
    return [{"chave": {"tool": "monta_sessao", "ato": None, "classe": "ok",
                       "dia": d, "hora": h, "cadeira": c, "origem": o}, "n": n}
            for (d, h, c, o), n in sorted(series.items(), key=lambda kv: str(kv[0]))]


def _series_abertura(api, cob_detalhe: list[dict], series_giros: list[dict],
                     precisa_detalhe: bool = False) -> list[dict]:
    """A abertura que deu certo entra na partição como `tipo = 'abertura'`, fora de `log_giro`. Soma as aberturas de
    cada dia concluído como `monta_sessao` `ok` (pelo `por_tipo.abertura` de D5.5, ou por D5.6 quando o recorte pede
    cadeira, origem ou hora) para que a partição conte cada chamada de `monta_sessao` como o bruto."""
    por_dia = {}
    for c in cob_detalhe:
        if c.get("cobertura") == "ausente":
            continue
        n_ab = int(((c.get("passada") or {}).get("por_tipo") or {}).get("abertura") or 0)
        if n_ab > 0:
            por_dia[c["dia"]] = n_ab
    if not por_dia:
        return []
    ja_ok = sum(int(s.get("n") or 0) for s in series_giros
                if (s.get("chave") or {}).get("tool") == "monta_sessao"
                and (s.get("chave") or {}).get("classe") == "ok")
    if ja_ok >= sum(por_dia.values()):
        return []
    if not precisa_detalhe:
        return [{"chave": {"tool": "monta_sessao", "ato": None, "classe": "ok", "dia": d}, "n": n}
                for d, n in sorted(por_dia.items())]
    out = []
    for d, n_ab in sorted(por_dia.items()):
        det = _aberturas_do_dia(api, d)
        if det:
            out.extend(det)
        else:
            out.append({"chave": {"tool": "monta_sessao", "ato": None, "classe": "ok",
                                  "dia": d, "origem": "cadeira"}, "n": n_ab})
    return out


def dia_da_particao(api, dia: str, hoje: date, bruto_ausente, cadeira: str | None = None) -> dict:
    """`metrica dia` pela partição. O dia sem passada sai `ausente` com o motivo e sem uma única contagem."""
    cob = cobertura(api, [dia], hoje, bruto_ausente, detalhe=True)
    base = {"dia": dia, "fonte": FONTE, "versao_extrator": cob[0].get("versao_extrator"), "cobertura": cob}
    if cob[0]["cobertura"] == "ausente":
        return {**base, "resultado": "ausente", "motivo": cob[0]["motivo"], "so_no_bruto": list(SO_NO_BRUTO_DIA)}
    por = ["tool", "ato", "classe", "origem"] + (["cadeira"] if cadeira else [])
    series = medir_giros(api, dia, dia, por).get("series", [])
    series = list(series) + _series_abertura(api, cob, series, precisa_detalhe=True)
    if cadeira:
        series = [s for s in series if (s.get("chave") or {}).get("cadeira") == cadeira]
    por_tc, por_origem, erros_ato = Counter(), Counter(), defaultdict(Counter)
    negativas = erros = 0
    for s in series:
        chave, n = s.get("chave") or {}, int(s.get("n") or 0)
        tool, classe = chave.get("tool"), chave.get("classe")
        por_tc[(tool, classe)] += n
        por_origem[chave.get("origem")] += n
        if classe in CLASSES_DE_ERRO:
            erros += n
            erros_ato[tool][chave.get("ato") or "-"] += n
        elif classe == "negativa":
            negativas += n
    c = contas(por_tc, por_origem)
    erros_por_verbo = {t: {"total": sum(a.values()), "por_ato": dict(sorted(a.items()))}
                       for t, a in sorted(erros_ato.items(), key=lambda kv: (-sum(kv[1].values()), kv[0] or ""))}
    r = {**base,
         "total": {"giros": c["giros_tipo_giro"], "erros": erros, "negativas": negativas,
                   "por_origem": c["giros_por_origem"]},
         **{k: v for k, v in c.items() if k != "giros_tipo_giro"},
         "giros_tipo_giro": c["giros_tipo_giro"],
         "erros_por_verbo": erros_por_verbo,
         "regra_de_erro": _regra_de_erro(),
         "so_no_bruto": list(SO_NO_BRUTO_DIA)}
    if cadeira:
        r["cadeira"] = cadeira
    return r


# --- metrica verbos ------------------------------------------------------------------------------------

POR_VERBOS = ("dia", "hora", "cadeira", "origem")
COLS_VERBOS_PARTICAO = ("verbo", "giros", "erros", "taxa", "gramatica", "execucao", "negativa", "negada",
                        "interrompida")


def _processar_contagens(series: list[dict], transporte: tuple) -> tuple[dict, dict, dict]:
    por_tool: dict = defaultdict(lambda: Counter())
    for s in series:
        chave, n = s.get("chave") or {}, int(s.get("n") or 0)
        por_tool[chave.get("tool")][chave.get("classe")] += n
    linhas = {}
    for tool, cl in por_tool.items():
        giros = sum(cl.values())
        erros = sum(cl[c] for c in CLASSES_DE_ERRO)
        linhas[tool] = {"giros": giros, "erros": erros, "taxa": round(erros / giros, 4) if giros else 0,
                        "gramatica": cl["gramatica"], "execucao": cl["execucao"], "negativa": cl["negativa"],
                        "negada": cl["negada"], "interrompida": cl["interrompida"]}
    verbo = {t: d for t, d in linhas.items() if t not in transporte}
    transp = {t: linhas[t] for t in transporte if t in linhas}
    ordenado = dict(sorted(verbo.items(), key=lambda kv: (-kv[1]["erros"], -kv[1]["giros"], kv[0] or "")))
    tg, te = sum(d["giros"] for d in verbo.values()), sum(d["erros"] for d in verbo.values())
    tot = {"verbos": len(verbo), "giros": tg, "erros": te, "taxa": round(te / tg, 4) if tg else 0}
    return ordenado, dict(sorted(transp.items(), key=lambda kv: -kv[1]["giros"])), tot


def verbos_da_particao(api, dias: list[str], rotulo: str, hoje: date, bruto_ausente, transporte: tuple,
                       cadeira: str | None = None, latencia: bool = False, bytes_: bool = False,
                       origem: str | None = None, por: list[str] | None = None) -> dict:
    """`metrica verbos` pela partição, numa janela de dias. Dia sem passada fica fora da conta e dentro de
    `cobertura` (e de `dias_sem_log`) com o motivo: a taxa da janela é a dos dias que a partição tem. Com
    `latencia`, também o tempo por verbo e por verbo:ato (`latencia_da_particao`, #3414)."""
    cob_det = cobertura(api, dias, hoje, bruto_ausente, detalhe=True)
    cob = [{k: v for k, v in c.items() if k not in ("sha256", "passada")} for c in cob_det]
    base = {"dia": rotulo, "dias": dias, "dias_sem_log": _ausentes(cob), "fonte": FONTE,
            "versoes_extrator": _versoes(cob), "cobertura": cob}
    if len(_ausentes(cob)) == len(dias):
        return {**base, "resultado": "ausente", "so_no_bruto": list(SO_NO_BRUTO_VERBOS)}
    dims = ["tool", "ato", "classe"]
    if cadeira and "cadeira" not in dims:
        dims.append("cadeira")
    if origem and "origem" not in dims:
        dims.append("origem")
    for p in (por or []):
        if p not in dims:
            dims.append(p)
    series = medir_giros(api, dias[0], dias[-1], dims).get("series", [])
    precisa_det = bool(cadeira or origem or (set(por or ()) - {"dia"}))
    series = list(series) + _series_abertura(api, cob_det, series, precisa_detalhe=precisa_det)
    if cadeira:
        series = [s for s in series if (s.get("chave") or {}).get("cadeira") == cadeira]
    if origem:
        series = [s for s in series if (s.get("chave") or {}).get("origem") == origem]
    ordenado, transp_ord, total = _processar_contagens(series, transporte)
    r = {**base, "por_verbo": ordenado,
         "transporte": transp_ord,
         "total": total,
         "regra_de_erro": _regra_de_erro(),
         "so_no_bruto": list(SO_NO_BRUTO_VERBOS)}
    if por:
        r["por"] = por
        grupos = defaultdict(list)
        for s in series:
            ch = s.get("chave") or {}
            k = tuple(ch.get(campo) for campo in por)
            grupos[k].append(s)
        particoes = []
        for k, s_grupo in grupos.items():
            ord_p, transp_p, tot_p = _processar_contagens(s_grupo, transporte)
            particoes.append({"chave": dict(zip(por, k)), "total": tot_p, "por_verbo": ord_p, "transporte": transp_p})
        particoes.sort(key=lambda p: (-p["total"]["giros"], -p["total"]["erros"], tuple(str(p["chave"].get(x)) for x in por)))
        r["particoes"] = particoes
    if latencia:
        r["latencia"] = latencia_da_particao(api, dias[0], dias[-1], transporte, cadeira)
    if bytes_:
        r["bytes"] = bytes_da_particao(api, dias[0], dias[-1], transporte, cadeira, origem, por=por)
    if cadeira:
        r["cadeira"] = cadeira
    return r


# --- metrica verbos --bytes -------------------------------------------------------------------------------

REGRA_BYTES = ("servidos = o que a porta entregou (bytes_servidos); podados = produzidos menos servidos, onde os dois "
               "existem; cortados = giros com produzidos maior que servidos; p50 e p90 = percentil discreto de "
               "bytes_servidos, por linha, medido pela partição (não se soma); % = fração dos servidos do recorte. "
               "Byte não é token, e o byte conta uma vez: não pesa os giros que a fita dá depois do retorno")
SOMAS_BYTES = ("n", "com_bytes", "servidos", "produzidos", "podados", "cortados")


def _series_bytes(api, desde: str, ate: str, por: list[str], cadeira: str | None, origem: str | None,
                  por_dims: list[str] | None = None) -> list[dict]:
    dims = list(por)
    for p in (por_dims or []):
        if p not in dims:
            dims.append(p)
    if origem and "origem" not in dims:
        dims.append("origem")
    if cadeira and "cadeira" not in dims:
        dims.append("cadeira")
    series = medir_giros(api, desde, ate, dims, medida="bytes").get("series", [])
    if origem:
        series = [s for s in series if (s.get("chave") or {}).get("origem") == origem]
    if cadeira:
        series = [s for s in series if (s.get("chave") or {}).get("cadeira") == cadeira]
    return series


def _juntar_bytes(series: list[dict], chave_de) -> dict:
    """Soma as séries pela chave; o percentil fica só quando a chave tem uma série (não se soma percentil)."""
    soma: dict = defaultdict(Counter)
    perc: dict = defaultdict(list)
    for s in series:
        k = chave_de(s.get("chave") or {})
        for campo in SOMAS_BYTES:
            soma[k][campo] += int(s.get(campo) or 0)
        perc[k].append((s.get("p50"), s.get("p90")))
    saida = {}
    for k, c in soma.items():
        p50, p90 = perc[k][0] if len(perc[k]) == 1 else (None, None)
        saida[k] = {**{campo: c[campo] for campo in SOMAS_BYTES}, "p50": p50, "p90": p90}
    return saida


def bytes_da_particao(api, desde: str, ate: str, transporte: tuple, cadeira: str | None = None,
                      origem: str | None = None, por: list[str] | None = None) -> dict:
    """D5.7 com medida=bytes, por verbo e por verbo:ato, numa ordem só (servidos desc). O transporte (ler_arquivo,
    malote...) entra na mesma ordem, porque o custo é de quem entrega bytes, e sai marcado em `transporte`."""
    s_tools = _series_bytes(api, desde, ate, ["tool"], cadeira, origem, por_dims=por)
    s_atos = _series_bytes(api, desde, ate, ["tool", "ato"], cadeira, origem, por_dims=por)
    tools = _juntar_bytes(s_tools, lambda c: c.get("tool") or "-")
    atos = _juntar_bytes(s_atos, lambda c: f"{c.get('tool') or '-'}:{c.get('ato') or '-'}")
    total = sum(d["servidos"] for d in tools.values())
    def com_pct(d: dict, tot: int) -> dict:
        out = {}
        for k, v in sorted(d.items(), key=lambda kv: (-kv[1]["servidos"], kv[0])):
            out[k] = {**v, "pct": round(v["servidos"] / tot, 4) if tot else 0}
        return out
    r = {"medida": "bytes", "regra": REGRA_BYTES,
         "total": {"servidos": total, "podados": sum(d["podados"] for d in tools.values()),
                   "giros": sum(d["n"] for d in tools.values())},
         "por_verbo": com_pct(tools, total), "por_ato": com_pct(atos, total),
         "transporte": sorted(t for t in tools if t in transporte)}
    if por:
        r["por"] = por
        grupos_tools = defaultdict(list)
        for s in s_tools:
            k = tuple((s.get("chave") or {}).get(campo) for campo in por)
            grupos_tools[k].append(s)
        grupos_atos = defaultdict(list)
        for s in s_atos:
            k = tuple((s.get("chave") or {}).get(campo) for campo in por)
            grupos_atos[k].append(s)
        todas_chaves = sorted(set(grupos_tools.keys()) | set(grupos_atos.keys()),
                              key=lambda k: tuple((v is None, v) for v in k))
        particoes = []
        for k in todas_chaves:
            p_tools = _juntar_bytes(grupos_tools.get(k, []), lambda c: c.get("tool") or "-")
            p_atos = _juntar_bytes(grupos_atos.get(k, []), lambda c: f"{c.get('tool') or '-'}:{c.get('ato') or '-'}")
            p_total = sum(d["servidos"] for d in p_tools.values())
            particoes.append({
                "chave": dict(zip(por, k)),
                "total": {"servidos": p_total, "podados": sum(d["podados"] for d in p_tools.values()),
                          "giros": sum(d["n"] for d in p_tools.values())},
                "por_verbo": com_pct(p_tools, p_total),
                "por_ato": com_pct(p_atos, p_total),
                "transporte": sorted(t for t in p_tools if t in transporte)
            })
        particoes.sort(key=lambda p: (-p["total"]["servidos"], -p["total"]["giros"], tuple(str(p["chave"].get(x)) for x in por)))
        r["particoes"] = particoes
    if origem:
        r["origem"] = origem
    return r


def _tam(v: int | None) -> str:
    if v is None:
        return "-"
    if v >= 1_000_000:
        return f"{v / 1_000_000:.2f} MB"
    return f"{v / 1000:.1f} KB" if v >= 1000 else f"{v} B"


COLS_BYTES = ("verbo", "ato", "giros", "com_bytes", "servidos", "pct", "p50", "p90", "podados", "cortados")


def bytes_csv(r: dict) -> list[str]:
    """Uma linha por verbo:ato, na ordem dos bytes servidos."""
    linhas = [",".join(COLS_BYTES)]
    for chave, d in r["bytes"]["por_ato"].items():
        verbo, _, ato = chave.partition(":")
        celulas = [verbo, ato, d["n"], d["com_bytes"], d["servidos"], d["pct"], d["p50"], d["p90"], d["podados"],
                   d["cortados"]]
        linhas.append(",".join("" if c is None else str(c) for c in celulas))
    return linhas


def bytes_texto(r: dict, top_atos: int = 20) -> list[str]:
    linhas = [_cabecalho("verbos --bytes", r), *_cobertura_texto(r["cobertura"])]
    if r.get("resultado") == "ausente":
        linhas.append("ausente: nenhum dia da janela está na partição")
        return linhas
    b = r["bytes"]
    recorte = f" · origem {b['origem']}" if b.get("origem") else ""
    linhas.append(f"{_tam(b['total']['servidos'])} servidos · {_tam(b['total']['podados'])} podados · "
                  f"{b['total']['giros']} giros{recorte}")

    def _tabela_bytes(b_bloco: dict) -> list[str]:
        out = ["bytes por verbo, do maior total servido ao menor (* = transporte):",
               f"{'verbo':16s} {'giros':>6s} {'servidos':>10s} {'%':>6s} {'p50':>9s} {'p90':>9s} "
               f"{'podados':>10s} {'cortes':>6s}"]
        for v, d in b_bloco["por_verbo"].items():
            nome = v + ("*" if v in b_bloco["transporte"] else "")
            out.append(f"{nome:16s} {d['n']:6d} {_tam(d['servidos']):>10s} {d['pct']:6.1%} {_tam(d['p50']):>9s} "
                       f"{_tam(d['p90']):>9s} {_tam(d['podados']):>10s} {d['cortados']:6d}")
        out.append("")
        out.append(f"atos (top {top_atos} por bytes servidos):")
        for a, d in list(b_bloco["por_ato"].items())[:top_atos]:
            out.append(f"  {a:28s} {d['n']:6d} giros · {_tam(d['servidos'])} ({d['pct']:.1%}) · p50 {_tam(d['p50'])}")
        return out

    if b.get("particoes"):
        for p in b["particoes"]:
            ch = " · ".join(f"{k}={v}" for k, v in p["chave"].items())
            pt = p["total"]
            linhas.append("")
            linhas.append(f"--- {ch}: {_tam(pt['servidos'])} servidos · {_tam(pt['podados'])} podados · {pt['giros']} giros ---")
            linhas.extend(_tabela_bytes(p))
    else:
        linhas.extend(_tabela_bytes(b))

    linhas.append("")
    linhas.append("regra: " + b["regra"])
    return linhas


# --- metrica verbos --latencia --------------------------------------------------------------------------

# Os baldes de D5.7 em ms, na ordem: o nome do balde é o teto dele (`250` = até 250 ms), e `acima` passa de 120000.
BALDES_MS = (250, 500, 1000, 2500, 5000, 10000, 30000, 120000)
REGRA_LATENCIA = ("faixa do percentil = o balde onde ele cai (de, ate] em ms; `ate` nulo = acima de 120000. "
                  "tempo estimado = soma de n x meio do balde, com `acima` contado a 120000 (piso). "
                  "`sem_duracao` (dur_ms nulo, como a linha de fecho do malote) fica fora do percentil e do tempo")


def _limites() -> list[tuple[int, int | None, str]]:
    """(de, ate, nome do balde), na ordem de D5.7."""
    saida, de = [], 0
    for teto in BALDES_MS:
        saida.append((de, teto, str(teto)))
        de = teto
    saida.append((de, None, "acima"))
    return saida


def _faixa(baldes: dict, n: int, p: float) -> dict | None:
    """O balde onde cai o percentil `p` dos `n` giros com duração: o primeiro cuja contagem acumulada chega a p·n."""
    if not n:
        return None
    alvo, acum = p * n, 0
    for de, ate, nome in _limites():
        acum += int(baldes.get(nome) or 0)
        if acum >= alvo:
            return {"de": de, "ate": ate}
    return None


def _tempo_estimado_ms(baldes: dict) -> int:
    total = 0.0
    for de, ate, nome in _limites():
        total += int(baldes.get(nome) or 0) * ((de + ate) / 2 if ate is not None else de)
    return round(total)


def _linha_latencia(baldes: dict, sem_duracao: int) -> dict:
    n = sum(int(baldes.get(nome) or 0) for _, _, nome in _limites())
    return {"n": n, "sem_duracao": sem_duracao, "p50": _faixa(baldes, n, 0.5), "p90": _faixa(baldes, n, 0.9),
            "tempo_estimado_ms": _tempo_estimado_ms(baldes),
            "baldes": {nome: int(baldes.get(nome) or 0) for _, _, nome in _limites()}}


def latencia_da_particao(api, desde: str, ate: str, transporte: tuple, cadeira: str | None = None) -> dict:
    """D5.7 com medida=latência, por verbo e por verbo:ato, cada linha com os baldes, `sem_duracao`, a faixa do p50
    e do p90 e o tempo total estimado; ordem: tempo estimado desc. O transporte (malote, ler_arquivo...) sai à parte,
    como na contagem."""
    por = ["tool", "ato"] + (["cadeira"] if cadeira else [])
    series = medir_giros(api, desde, ate, por, medida="latencia").get("series", [])
    if cadeira:
        series = [s for s in series if (s.get("chave") or {}).get("cadeira") == cadeira]
    soma_tool: dict = defaultdict(Counter)
    soma_ato: dict = defaultdict(Counter)
    sem_tool, sem_ato = Counter(), Counter()
    for s in series:
        chave = s.get("chave") or {}
        tool, ato = chave.get("tool"), chave.get("ato") or "-"
        for nome, n in (s.get("baldes") or {}).items():
            soma_tool[tool][nome] += int(n or 0)
            soma_ato[(tool, ato)][nome] += int(n or 0)
        sem_tool[tool] += int(s.get("sem_duracao") or 0)
        sem_ato[(tool, ato)] += int(s.get("sem_duracao") or 0)
    def ordem(d: dict) -> dict:
        return dict(sorted(d.items(), key=lambda kv: (-kv[1]["tempo_estimado_ms"], -kv[1]["n"], kv[0])))
    tools = {t or "-": _linha_latencia(b, sem_tool[t]) for t, b in soma_tool.items()}
    atos = {f"{t or '-'}:{a}": _linha_latencia(b, sem_ato[(t, a)]) for (t, a), b in soma_ato.items()
            if t not in transporte}
    return {"medida": "latencia", "regra": REGRA_LATENCIA,
            "por_verbo": ordem({t: d for t, d in tools.items() if t not in transporte}),
            "por_ato": ordem(atos),
            "transporte": ordem({t: d for t, d in tools.items() if t in transporte})}


def _balde_de_ms(dur_ms: float | int) -> str:
    for teto in BALDES_MS:
        if dur_ms <= teto:
            return str(teto)
    return "acima"


def latencia_do_bruto(giros: list[dict], transporte: tuple) -> dict:
    """Calcula a tabela de latência (mesmos baldes de D5.7) sobre os giros do bruto."""
    soma_tool: dict = defaultdict(Counter)
    soma_ato: dict = defaultdict(Counter)
    sem_tool, sem_ato = Counter(), Counter()
    for g in giros:
        tool = g.get("tool")
        ato = g.get("ato") or "-"
        dur = g.get("dur_ms")
        if dur is None:
            sem_tool[tool] += 1
            sem_ato[(tool, ato)] += 1
        else:
            balde = _balde_de_ms(dur)
            soma_tool[tool][balde] += 1
            soma_ato[(tool, ato)][balde] += 1

    def ordem(d: dict) -> dict:
        return dict(sorted(d.items(), key=lambda kv: (-kv[1]["tempo_estimado_ms"], -kv[1]["n"], kv[0])))

    todas_tools = set(soma_tool) | set(sem_tool)
    todos_atos = set(soma_ato) | set(sem_ato)
    tools = {t or "-": _linha_latencia(soma_tool[t], sem_tool[t]) for t in todas_tools}
    atos = {
        f"{t or '-'}:{a}": _linha_latencia(soma_ato[(t, a)], sem_ato[(t, a)])
        for (t, a) in todos_atos
        if t not in transporte
    }
    return {
        "medida": "latencia",
        "regra": REGRA_LATENCIA,
        "por_verbo": ordem({t: d for t, d in tools.items() if t not in transporte}),
        "por_ato": ordem(atos),
        "transporte": ordem({t: d for t, d in tools.items() if t in transporte}),
    }


def _ms(v: int | None) -> str:
    if v is None:
        return "…"
    return f"{v} ms" if v < 1000 else f"{v / 1000:g} s"


def _faixa_texto(f: dict | None) -> str:
    if not f:
        return "-"
    return f"> {_ms(f['de'])}" if f["ate"] is None else f"{_ms(f['de'])}–{_ms(f['ate'])}"


COLS_LATENCIA = ("verbo", "ato", "n", "sem_duracao", "p50_de_ms", "p50_ate_ms", "p90_de_ms", "p90_ate_ms",
                 "tempo_estimado_s")


def latencia_csv(r: dict) -> list[str]:
    """Uma linha por verbo:ato, na ordem do tempo estimado. `ate` vazio = acima de 120000 ms."""
    linhas = [",".join(COLS_LATENCIA)]
    for chave, d in r["latencia"]["por_ato"].items():
        verbo, _, ato = chave.partition(":")
        p50, p90 = d["p50"] or {}, d["p90"] or {}
        celulas = [verbo, ato, d["n"], d["sem_duracao"], p50.get("de"), p50.get("ate"), p90.get("de"), p90.get("ate"),
                   round(d["tempo_estimado_ms"] / 1000, 1)]
        linhas.append(",".join("" if c is None else str(c) for c in celulas))
    return linhas


def latencia_texto(r: dict, top_atos: int = 20) -> list[str]:
    linhas = [_cabecalho("verbos --latencia", r), *_cobertura_texto(r.get("cobertura") or [])]
    if r.get("resultado") == "ausente":
        linhas.append("ausente: nenhum dia da janela está na partição")
        return linhas
    lat = r["latencia"]
    total = sum(d["tempo_estimado_ms"] for d in lat["por_verbo"].values()) or 1
    linhas.append("tempo por verbo, do maior tempo total estimado ao menor:")
    linhas.append(f"{'verbo':16s} {'giros':>6s} {'s/dur':>5s} {'p50':>14s} {'p90':>14s} {'total':>9s} {'%':>5s}")
    for v, d in lat["por_verbo"].items():
        linhas.append(f"{v:16s} {d['n']:6d} {d['sem_duracao']:5d} {_faixa_texto(d['p50']):>14s} "
                      f"{_faixa_texto(d['p90']):>14s} {d['tempo_estimado_ms'] / 1000:8.0f}s "
                      f"{d['tempo_estimado_ms'] / total:5.0%}")
    linhas.append("")
    linhas.append(f"atos (top {top_atos} por tempo total estimado):")
    for a, d in list(lat["por_ato"].items())[:top_atos]:
        linhas.append(f"  {a:28s} {d['n']:6d} giros · p50 {_faixa_texto(d['p50'])} · p90 {_faixa_texto(d['p90'])} · "
                      f"{d['tempo_estimado_ms'] / 1000:.0f}s")
    if lat.get("transporte"):
        linhas.append("")
        linhas.append("transporte (não é verbo da planilha):")
        for v, d in lat["transporte"].items():
            linhas.append(f"  {v:14s} {d['n']:6d} com duração · {d['sem_duracao']:5d} sem · p50 {_faixa_texto(d['p50'])}")
    linhas.append("")
    linhas.append("regra: " + lat["regra"])
    return linhas


def verbos_csv(r: dict) -> list[str]:
    """Uma linha por verbo. As colunas são as da partição (a conta de erro é a da classe), e não as da planilha
    antiga: `giros_distintos`, `erros_distintos`, `taxa_distinta` e `ajuda` só o bruto tem."""
    linhas = [",".join(COLS_VERBOS_PARTICAO)]
    for t, d in r.get("por_verbo", {}).items():
        linhas.append(",".join([t or "-"] + [str(d[c]) for c in COLS_VERBOS_PARTICAO[1:]]))
    return linhas


# --- metrica turnos ------------------------------------------------------------------------------------

POR_TURNOS = ("dia", "superficie", "cadeira", "origem")


def turnos_da_particao(api, dias: list[str], rotulo: str, hoje: date, bruto_ausente, por: list[str]) -> dict:
    """`metrica turnos` pela partição (D5.8). `turno_fonte` está na chave de toda série, e nada aqui soma séries
    de fontes diferentes. Série sem `turno_fonte` é contrato violado: levanta, não completa."""
    cob = cobertura(api, dias, hoje, bruto_ausente)
    base = {"dia": rotulo, "dias": dias, "dias_sem_log": _ausentes(cob), "fonte": FONTE,
            "versoes_extrator": _versoes(cob), "cobertura": cob, "por": por}
    if len(_ausentes(cob)) == len(dias):
        return {**base, "resultado": "ausente"}
    r = medir_turnos(api, dias[0], dias[-1], por)
    series = r.get("series", [])
    for s in series:
        if "turno_fonte" not in (s.get("chave") or {}):
            raise extracao.Falha(5, "D5.8 devolveu uma série sem `turno_fonte` na chave: o contrato foi violado "
                                    "e as séries de fontes diferentes não podem ser lidas separadas")
    return {**base, "giros_sem_turno": r.get("giros_sem_turno", 0),
            "turno_fontes": sorted({s["chave"]["turno_fonte"] for s in series}),
            "soma_entre_fontes": "nunca", "series": series}


# --- o texto (--resumo) --------------------------------------------------------------------------------

def _cabecalho(ato: str, r: dict) -> str:
    if r.get("fonte") == BRUTO:
        return f"== metrica {ato} — {r['dia']} · fonte: {r['fonte']} =="
    versao = r.get("versao_extrator") or ", ".join(r.get("versoes_extrator") or []) or "-"
    return f"== metrica {ato} — {r['dia']} · fonte: {r['fonte']} · extrator {versao} =="


def _cobertura_texto(cob: list[dict]) -> list[str]:
    if not cob:
        return []
    if len(cob) == 1:
        c = cob[0]
        return [f"cobertura: {c['cobertura']}" + (f" ({c['motivo']})" if c.get("motivo") else "")]
    conta = Counter(c["cobertura"] for c in cob)
    linhas = ["cobertura: " + " · ".join(f"{k}={v}" for k, v in sorted(conta.items()))]
    for c in cob:
        if c["cobertura"] != "completo":
            linhas.append(f"  {c['dia']}  {c['cobertura']}" + (f" ({c['motivo']})" if c.get("motivo") else ""))
    return linhas


def dia_texto(r: dict) -> list[str]:
    linhas = [_cabecalho("dia", r), *_cobertura_texto(r["cobertura"])]
    if r.get("resultado") == "ausente":
        linhas.append(f"ausente: {r['motivo']} — a partição não tem esse dia, e dia sem passada não é zero")
        return linhas
    t = r["total"]
    linhas.append(f"{t['giros']} giros · {t['erros']} erros · {t['negativas']} negativas")
    linhas.append("origem: " + " · ".join(f"{k}={v}" for k, v in t["por_origem"].items()))
    linhas.append("classe: " + " · ".join(f"{k}={v}" for k, v in r["giros_por_classe"].items()))
    linhas.append("")
    linhas.append("giros por verbo (top 15):")
    for k, v in list(r["giros_por_tool"].items())[:15]:
        linhas.append(f"  {v:6d}  {k}")
    linhas.append("")
    linhas.append("erros por verbo:")
    for tool, d in r["erros_por_verbo"].items():
        atos = " ".join(f"{a}={n}" for a, n in d["por_ato"].items())
        linhas.append(f"  {d['total']:6d}  {tool}  ({atos})")
    linhas.append("")
    linhas.append("só no bruto (--fonte bruto): " + ", ".join(r["so_no_bruto"]))
    return linhas


def verbos_texto(r: dict) -> list[str]:
    linhas = [_cabecalho("verbos", r), *_cobertura_texto(r["cobertura"])]
    if r.get("resultado") == "ausente":
        linhas.append("ausente: nenhum dia da janela está na partição")
        return linhas
    t = r["total"]
    linhas.append(f"{t['giros']} giros · {t['erros']} erros · taxa {t['taxa']:.1%} · {t['verbos']} verbos")

    def _tabela_verbos(por_verbo: dict, transporte: dict | None) -> list[str]:
        out = [f"{'verbo':16s} {'giros':>6s} {'erros':>6s} {'taxa':>7s} {'gram':>5s} {'exec':>5s} "
               f"{'negat':>5s} {'negad':>5s} {'inter':>5s}"]
        for v, d in por_verbo.items():
            out.append(f"{(v or '-'):16s} {d['giros']:6d} {d['erros']:6d} {d['taxa']:7.1%} {d['gramatica']:5d} "
                       f"{d['execucao']:5d} {d['negativa']:5d} {d['negada']:5d} {d['interrompida']:5d}")
        if transporte:
            out.append("")
            out.append("transporte (não é verbo da planilha):")
            for v, d in transporte.items():
                out.append(f"  {v:14s} {d['giros']:6d} giros · {d['erros']:5d} erros")
        return out

    if r.get("particoes"):
        for p in r["particoes"]:
            ch = " · ".join(f"{k}={v}" for k, v in p["chave"].items())
            pt = p["total"]
            linhas.append("")
            linhas.append(f"--- {ch}: {pt['giros']} giros · {pt['erros']} erros · taxa {pt['taxa']:.1%} · {pt['verbos']} verbos ---")
            linhas.extend(_tabela_verbos(p["por_verbo"], p.get("transporte")))
    else:
        linhas.extend(_tabela_verbos(r["por_verbo"], r.get("transporte")))

    linhas.append("")
    linhas.append("só no bruto (--fonte bruto): " + ", ".join(r["so_no_bruto"]))
    return linhas


def turnos_texto(r: dict) -> list[str]:
    linhas = [_cabecalho("turnos", r), *_cobertura_texto(r["cobertura"])]
    if r.get("resultado") == "ausente":
        linhas.append("ausente: nenhum dia da janela está na partição")
        return linhas
    linhas.append(f"{len(r['series'])} séries · {r['giros_sem_turno']} giros sem turno (anteriores à #3345) · "
                  f"séries de turno_fonte diferentes não se somam")
    for s in r["series"]:
        chave = " ".join(f"{k}={v}" for k, v in s["chave"].items())
        linhas.append(f"- {chave}: {s.get('sessoes', '-')} sessões · {s.get('turnos', '-')} turnos"
                      + (f" · ajuste: {s['ajuste']}" if s.get("ajuste") else ""))
        linhas.append("    giros por turno: " + " · ".join(f"{k}={v}" for k, v in s["giros_por_turno"].items()))
        linhas.append("    turnos por sessão: " + " · ".join(f"{k}={v}" for k, v in s["turnos_por_sessao"].items()))
    return linhas
