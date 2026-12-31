#!/usr/bin/env python3
# metrica — mede o uso da porta
# capacidade: analise
# dono: ia
# use para: «quantas chamadas deram erro?», «quem pediu help?», giro e lote por verbo
# atos: eventos, dia, ate-acerto, tateio, casos, verbos, comportamento, turnos, abertura (leitura, abertura), investigar (escrita, investigacao), tokens (leitura, medida), fitas (leitura, medida), documentos (leitura, medida)
# forma: relatorio
# cauda: nao
#
# Card #3017; fecha o loop do #3015 (todo verbo --help + erro gracioso). O ops log tinha
# o dado (~1,7 MB/dia) e nao tinha leitor: a porta-so-verbo recusa grep/jq sobre ele, e
# medir na mao custou uma fita inteira.
#
# TRES CAMADAS, decompostas por DOMINIO e nao por funcao tecnica (data mesh, Dehghani
# cap. 4 Domain Ownership / cap. 5 Data as a Product). Ingestao-limpeza-agregacao seria
# o eixo errado: ortogonal ao que muda.
#
#   eventos      source-aligned     o stream cru, um objeto por evento de negocio
#   dia          aggregate          o resumo do dia
#   ate-acerto   consumer-aligned   a metrica-mae, que responde a pergunta do #3015
#
# Metrica nova se monta POR FORA, sobre `eventos`, sem tocar as outras duas camadas.
#
# A LEITURA e a unica parte que sabe que a fonte e .jsonl em disco (classe FonteJsonl).
# Trocar o arquivo por stream da malha de mensageria e trocar essa classe: as tres
# camadas consomem dicionarios, nunca linhas.
#
# Read-only sobre o log: nao escreve, nao rotaciona, nao toca campo.
#
# Saida JSON por default — rota de maquina, nao `--json` opcional. `--resumo` e a rota
# humana, e so ela.
#
# exit: 0 ok · 1 so em investigar: nenhuma linha casa · 2 uso invalido, dia sem registro no disco ou, em investigar, card que nao e de incidente · 3 o banco da telemetria, o rastreador ou o rastro da leitura nao respondeu
#
# FONTE. O bruto de var/log/ops e cortado em 35 dias, e o que cada linha dele diz fica no banco da telemetria. `dia` e
# `verbos` leem o BANCO para todo dia fechado (`--fonte particao`) e dizem `fonte: telemetria`, a hora da carga e a
# cobertura por dia; `turnos` so le de la, sempre com `turno_fonte` na chave. Dia sem carga concluida sai `ausente` com
# o motivo (sem_arquivo, nao_extraido, extracao_falhou, dia_aberto), nunca zero. O dia ABERTO (hoje) e o que o banco
# ainda nao tem inteiro: sem `--fonte`, e o bruto que responde. `eventos`, `ate-acerto`, `tateio`, `casos` e
# `comportamento` leem argumento, erro e a ordem das chamadas: seguem no bruto, pelo modulo, com `fonte: bruto`.
# `--fonte bruto` da a `dia` e a `verbos` a leitura de antes, com as mesmas chaves de giros por tool e classe.
# CONTEUDO. O argumento, o texto de erro, a identidade e o texto do turno ficam no bruto, e
# so `investigar` os devolve, com um card de incidente (bin/_metrica/investigar.py; lib/oplog.ler_inteiras grava o
# rastro `leitura_bruto`). `casos` e `eventos` dao o giro e o turno SEM
# conteudo, com a linha «argumentos: metrica investigar <dia> --incidente <n>».
# O cabecalho de verbo (as 40 primeiras linhas) tem de guardar a linha `# exit:`: a porta a le para dar a classe.
import argparse
import json
import os
import re
import statistics
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta

_BIN_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
_RAIZ_REPO = os.path.dirname(_BIN_DIR)
sys.path.insert(0, os.path.join(_RAIZ_REPO, "lib"))
import oplog  # noqa: E402  (o unico que le o bruto da porta)
import oplog_extracao as extracao  # noqa: E402  (a regra de classe e origem)
import telemetria_porta  # noqa: E402  (o endereco e a credencial do banco da telemetria)
from ajuda.servir import (  # noqa: E402
    DetalheRecusaUso,
    atender_ajuda_se_pedida,
    construir_recusa_uso,
    recusar_flag,
)
from cliente_io.recusa import Recusa as _RecusaDoVerbo  # noqa: E402
from cliente_io.recusa import escrever as _escrever_recusa  # noqa: E402
from cliente_io.recusa import escrever_lista as _escrever_recusa_lista  # noqa: E402

# `abertura` mora em bin/_metrica/ (auxiliar interno,
# movido preservando historico): modulo importavel, nao verbo proprio. Insere bin/
# explicito no sys.path para o import valer tambem por outro caminho de carga.
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)
from _metrica import abertura as _abertura  # noqa: E402
from _metrica.abertura import main as _abertura_main  # noqa: E402
from _metrica import particao  # noqa: E402
from _metrica import investigar as _investigar  # noqa: E402  (a linha inteira, so com um card de incidente)
from _metrica import tokens_main as _tokens_main  # noqa: E402

# Onde o ops log mora e como se le e do lib/oplog; aqui so se guarda o
# diretorio para o teste apontar a leitura para uma pasta em tmp.
LOG_OPS = str(oplog.diretorio())

VERBO = "metrica"
VERBO_AJUDA = "ops"
ATO_AJUDA = "ler"
ATOS = ("eventos", "dia", "ate-acerto", "tateio", "casos", "verbos", "comportamento", "turnos", "abertura",
        "investigar", "tokens", "fitas", "documentos")
# Os atos que leem o que a particao nao leva (argumento, erro, a ordem das chamadas): ficam no bruto (D5.9).
ATOS_DO_BRUTO = ("eventos", "ate-acerto", "tateio", "casos", "comportamento")
# `turno` so sai com `--tipo turno` (a linha de turno ja conta como giro no stream sem tipo), sem o texto do dono.
TIPOS = ("giro", "erro", "ajuda", "help", "acerto", "cadeia", "lote", "veredito", "turno", "termo_nao_casou")

# PEDIDO DE AJUDA NAO E ERRO (dono, 12/09/2026): verbo chamado sem ato lista os atos por
# contrato (oficio.md), e `--help`/`--ajuda` devolvem o uso. Que o uso saia por stderr com
# exit 2 e defeito do verbo, nao tateio da cadeira. Toda camada abaixo
# segrega: ajuda sai de `erro` e conta em `ajuda`, em `dia`, `tateio`, `ate-acerto` e `casos`.
AJUDA = ("--help", "-h", "--ajuda", "ajuda", "help", "--ajuda-flags", "--usage")
# Tools sem a nocao de ato: chamada sem ato nelas nao e pedido de ajuda.
# As duas tools de leitura da porta: `ler_arquivo` e `read_file`, apelido da mesma funcao.
# O log grava o nome chamado em `tool`; aqui as duas contam como uma so.
LEITURA = ("ler_arquivo", "read_file")
# As duas tools de lote da porta (#3270): `malote` e `run_command`, apelido da mesma funcao.
# O log grava o nome chamado em `tool` (recusa, lote encadeado) e em `via` (item despachado).
LOTE = ("malote", "run_command")
SEM_ATO = (*LEITURA, "write_file", "monta_sessao", "monta-sessao", "sessao", *LOTE)

_ATO_ATUAL = ""
_CACHE_META_VERBO = {}


def _meta_registro_verbo(tool):
    if not tool or not isinstance(tool, str):
        return False, False
    raiz = os.environ.get("PF_HARNESS_DIR", "").strip() or _RAIZ_REPO
    chave = (raiz, tool)
    if chave in _CACHE_META_VERBO:
        return _CACHE_META_VERBO[chave]
    caminho = os.path.join(raiz, "registro", "verbos", f"{tool}.yaml")
    tem_reg = False
    tem_ato_padrao = False
    try:
        with open(caminho, encoding="utf-8", errors="replace") as fh:
            tem_reg = True
            for linha in fh:
                s = linha.strip()
                if s.startswith("ato_padrao:"):
                    val = s.split(":", 1)[1].strip().strip("\"'")
                    tem_ato_padrao = bool(val)
                    break
    except OSError:
        tem_reg = False
    _CACHE_META_VERBO[chave] = (tem_reg, tem_ato_padrao)
    return tem_reg, tem_ato_padrao


def _tokens_args(reg):
    args = reg.get("args")
    if isinstance(args, str):
        return args.split()
    if isinstance(args, list):
        return [str(x) for x in args]
    return []


def tipo_ajuda(reg):
    """Classifica o giro de ajuda em `'verbo'`, `'ato'` ou `None`.

    Quando o verbo já tem arquivo em `registro/verbos/<tool>.yaml` e não declara `ato_padrao`,
    chamada sem ato que sai 0 (além de 2 em logs anteriores) conta como ajuda do verbo; verbos
    com `ato_padrao` ou ainda sem arquivo contam ato vazio apenas quando saem 2 ou trazem flag.
    """
    if reg.get("evento") in ("sem_verbo", "consulta") or reg.get("tool") in SEM_ATO:
        return None
    ato = reg.get("ato")
    toks = _tokens_args(reg)
    tem_token_ajuda = any(t in AJUDA for t in toks)

    if ato in (None, "", "-"):
        if tem_token_ajuda:
            alvos = [t for t in toks if t not in AJUDA and not t.startswith("-")]
            return "ato" if alvos else "verbo"
        ec = reg.get("exit_code")
        tem_reg, tem_ato_padrao = _meta_registro_verbo(reg.get("tool"))
        if tem_reg and not tem_ato_padrao:
            return "verbo" if ec in (0, 2) else None
        return "verbo" if ec == 2 else None

    if str(ato) in AJUDA:
        alvos = [t for t in toks if t not in AJUDA and not t.startswith("-")]
        return "ato" if alvos else "verbo"

    if tem_token_ajuda:
        return "ato"
    return None


def e_ajuda(reg):
    """Verdadeiro quando o giro pediu ajuda do verbo ou ajuda de um ato."""
    return tipo_ajuda(reg) is not None

# PREDICADO FALSO NAO E ERRO DE CHAMADA:
# `exit != 0` em predicado e veredito ('falhou', suite vermelha, sem match, negado),
# nao erro de sintaxe ou infra. Taxa de erro reflete apenas chamadas com sintaxe
# invalida (exit 2), verbo inexistente (sem_verbo) ou falha de infra (exit 3/4).
PREDICADOS = ("conferir", "acesso", "lint", "teste")

_VERBO_FORMA = {}

def _forma_do_verbo(tool):
    if not tool or tool in SEM_ATO:
        return None
    if tool in _VERBO_FORMA:
        return _VERBO_FORMA[tool]
    forma = None
    bin_dir = _BIN_DIR
    caminho = os.path.join(bin_dir, tool)
    if os.path.isfile(caminho):
        try:
            with open(caminho, "r", encoding="utf-8", errors="replace") as f:
                for _ in range(30):
                    linha = f.readline()
                    if not linha:
                        break
                    m = re.search(r"^#\s*forma:\s*([^\n]+)", linha)
                    if m:
                        forma = m.group(1).strip().lower()
                        break
        except Exception:
            pass
    _VERBO_FORMA[tool] = forma
    return forma

def e_veredito(reg):
    """Retorno != 0 em predicado e veredito ('falhou' a assercao), nao erro de chamada.
    Exit 2 (uso invalido/sintaxe), 3 (dependencia/infra) ou recusa da porta (sem_verbo)
    continuam erros."""
    if reg.get("evento") == "sem_verbo":
        return False
    ec = reg.get("exit_code")
    if ec is None or ec == 0 or ec in (2, 3, 4):
        return False
    tool = reg.get("tool")
    if tool in PREDICADOS:
        return True
    forma = _forma_do_verbo(tool)
    if forma and "predicado" in forma:
        return True
    if tool == "repo" and reg.get("ato") == "git" and ec == 1:
        args = reg.get("args")
        toks = args.split() if isinstance(args, str) else (args if isinstance(args, list) else [])
        if any("grep" in str(t) for t in toks):
            return True
    return False

# O que o ops log grava por chamada de verbo (porta, `_audit`).
CAMPOS_GIRO = ("ts", "cadeira", "ordem_id", "sessao_id", "tool", "ato",
               "exit_code", "dur_ms", "lote_id", "lote_n",
               "evento_id", "schema_v", "classe", "origem", "escopo", "turno_id", "turno_fonte",
               # o despachante do item (malote ou run_command); giro de tool direta nao tem (#3414)
               "via", "documento_especie", "documento_chave")


# --- a FONTE: particao ou bruto ---------------------------------------------------

def _hoje():
    """O dia local da porta (America/Sao_Paulo): o dia de hoje esta aberto e a particao ainda nao o tem."""
    return extracao.hoje_local()


def _bruto_ausente(dia):
    """O arquivo do bruto desse dia nao existe? So a existencia, pelo modulo: separa `sem_arquivo` de `nao_extraido`."""
    return oplog.ler(dia, diretorio_=LOG_OPS).dias[dia].estado == "ausente"


def _normaliza_fonte(valor):
    """None (sem --fonte), "particao" ou "bruto"; False se o valor nao e nenhum deles."""
    return {"": None, "particao": "particao", "partição": "particao", "bruto": "bruto"}.get((valor or "").strip().lower(), False)


# --- fronteira de LEITURA: a unica parte que sabe do .jsonl -----------------------

class FonteAusente(Exception):
    """Dia sem arquivo. Vira erro gracioso na borda, nunca stack."""

    def __init__(self, alvo, dia):
        super().__init__(alvo)
        self.alvo, self.dia = alvo, dia


class FonteJsonl:
    """Contrato: `linhas(dia)` devolve dicionarios, na ordem em que foram escritos.

    Quem consome nao sabe de arquivo, de linha nem de JSON — por isso a fonte pode
    virar stream da malha de mensageria sem que as tres camadas mudem uma linha.
    """

    def __init__(self, diretorio=LOG_OPS):
        self.diretorio = diretorio
        self.ilegiveis = 0    # linha ilegivel (disco, escrita interrompida) existe; contar e
                              # mais honesto que ignorar em silencio ou derrubar a leitura.

    def caminho(self, dia):
        return str(oplog.caminho_do_dia(dia, self.diretorio))

    def linhas(self, dia):
        leitura = oplog.ler(dia, diretorio_=self.diretorio)
        if leitura.dias[dia].estado == "ausente":
            raise FonteAusente(self.caminho(dia), dia)
        try:
            yield from leitura
        finally:
            self.ilegiveis += leitura.ilegiveis


# --- camada 1: EVENTOS (source-aligned) ------------------------------------------

def _nulo(v):
    return v in (None, "", "-")


def _rotulo_do_acerto(g):
    """O que fechou a cadeia de gramatica, sem nunca devolver nulo.

    Chamada em lote grava o giro sem `ato` no topo (cada item tem o seu), em qualquer
    verbo e nao so no malote: o rotulo cai para o lote, depois para o evento. Sem
    nenhum, declara que o ato nao foi registrado.
    """
    if not _nulo(g.get("ato")):
        return g["ato"]
    if not _nulo(g.get("lote_id")):
        return f"lote:{g['lote_id']}"
    return g.get("evento") or "sem ato registrado"


_EVENTOS_NAO_GIRO = frozenset({"http_req", "termo_nao_casou"})


def e_giro(reg):
    """Um giro e uma chamada de verbo. Fora: `http_req` (transporte), `termo_nao_casou`
    (evento auxiliar da busca) e `tool: "-"`, a linha que nem chegou a resolver qual verbo era."""
    return reg.get("evento") not in _EVENTOS_NAO_GIRO and not _nulo(reg.get("tool"))


def termos_nao_casaram_do_dia(fonte, dia, cadeira=None, sessao=None, azp=None):
    """Eventos `termo_nao_casou` do dia sem o texto do termo (conteudo fica so em `investigar`)."""
    saida = []
    for pos, reg in enumerate(fonte.linhas(dia)):
        if reg.get("evento") != "termo_nao_casou":
            continue
        if cadeira and reg.get("cadeira") != cadeira:
            continue
        if not _casa_origem(reg, sessao, azp):
            continue
        cand_n = reg.get("candidatos_n")
        saida.append({
            "tipo": "termo_nao_casou",
            "ts": reg.get("ts"),
            "cadeira": reg.get("cadeira"),
            "ordem_id": reg.get("ordem_id"),
            "sessao_id": reg.get("sessao_id"),
            "tool": reg.get("tool"),
            "ato": reg.get("ato"),
            "candidatos_n": cand_n if isinstance(cand_n, int) and not isinstance(cand_n, bool) else None,
            "evento_id": reg.get("evento_id"),
            "schema_v": reg.get("schema_v"),
            "origem": reg.get("origem"),
            "_pos": pos,
        })
    saida.sort(key=lambda e: (e["ts"] or "", e["_pos"]))
    for e in saida:
        e.pop("_pos", None)
    return saida


def falhou(reg):
    """`erro` = giro que nao deu certo.

    O card escreve 'exit_code diferente de 0', e esse e o caso comum. O log tem outras
    duas formas de fracasso que nao passam por exit_code nenhum, e ignora-las contaria
    erro A MENOS:
      - `read_file`/`write_file` gravam `erro` e nao gravam `exit_code`;
      - a recusa da porta-so-verbo sai como `evento: sem_verbo`, so com `motivo`.
    """
    ec = reg.get("exit_code")
    if ec is not None and ec != 0:
        return True
    return bool(reg.get("erro")) or reg.get("evento") == "sem_verbo"


def em_lote(reg):
    """`lote` = giro agrupado com outros numa chamada so (run_command/read_file/verbo).

    DIVERGENCIA DO CARD, declarada: o card define lote como `lote_n > 1`, supondo que
    `lote_n` seja o TAMANHO do lote. No log ele e o INDICE 0-based do item dentro do
    lote (`_audit(..., lote_n=_i)`, server.py:671/732/1403) — o tamanho so aparece no
    retorno da tool, nunca na linha de auditoria. Com a regra literal, todo lote de
    dois itens sairia como zero lote, e um de tres sairia como um. O que o log marca
    sem ambiguidade e a PERTINENCIA a um lote: `lote_id` preenchido. E essa a regra
    usada aqui, e ela realiza a intencao escrita ao lado da formula no proprio card
    ('run_command/read_file agrupados'). Registrado em comentario no #3017.
    """
    return not _nulo(reg.get("lote_id"))


def _casa_origem(reg, sessao, azp):
    """`--sessao` casa por PREFIXO do `sessao_id` (o id inteiro e o prefixo mais longo);
    `--azp` casa por igualdade, porque e um nome de cliente OAuth e nao um id. Filtro
    vazio nao filtra; linha sem o campo nao casa com filtro que o pede."""
    if sessao and not str(reg.get("sessao_id") or "").startswith(sessao):
        return False
    if azp and reg.get("azp") != azp:
        return False
    return True

def giros_do_dia(fonte, dia, cadeira=None, sessao=None, azp=None):
    """O atomo: um dicionario por chamada de verbo, em ordem estavel.

    Ordem importa para tudo que se deriva abaixo (acerto, cadeia, ate-acerto), e o log
    e append de varias tasks: empate de milissegundo existe. `(ts, posicao no arquivo)`
    desempata sem inventar ordem.
    """
    brutos = []
    for pos, reg in enumerate(fonte.linhas(dia)):
        if not e_giro(reg):
            continue
        if cadeira and reg.get("cadeira") != cadeira:
            continue
        if not _casa_origem(reg, sessao, azp):
            continue
        g = {c: reg.get(c) for c in CAMPOS_GIRO}
        # FORA de CAMPOS_GIRO de proposito: `evento` e `motivo` nao saem no stream de
        # eventos (contrato estavel), mas `tateio` precisa deles para separar recusa da
        # porta (sem_verbo) de falha de execucao.
        g["evento"] = reg.get("evento")
        # Custo do giro em bytes DEVOLVIDOS a fita — o que de fato ocupa contexto. Existe
        # desde a poda na porta; giro anterior a ela nao tem o campo, e a
        # medida declara a cobertura em vez de somar zero calado.
        b = reg.get("bytes_servidos")
        if b is None:
            b = reg.get("bytes_produzidos")
        g["bytes"] = b if isinstance(b, int) else None
        # Tool de leitura grava `classe_erro` no erro (caminho/faixa/binario/gramatica/
        # recusado); registro anterior a subida da `ler_arquivo` nao tem.
        g["classe_erro"] = reg.get("classe_erro")
        g["pos"] = pos
        g["bruto"] = reg          # so `casos` le; nunca sai no stream (CAMPOS_GIRO)
        degrau_aj = tipo_ajuda(reg)
        g["ajuda_degrau"] = degrau_aj
        g["ajuda"] = degrau_aj is not None
        g["veredito"] = e_veredito(reg)
        g["falhou"] = falhou(reg) and not g["ajuda"] and not g["veredito"]
        g["lote"] = em_lote(reg)
        g["help"] = False
        g["acerto"] = False
        g["ate_acerto"] = None
        brutos.append(g)
    brutos.sort(key=lambda g: (g["ts"] or "", g["pos"]))
    return brutos


def _verbo_do_par(g):
    """Recusa do transporte que declara o verbo pretendido (`bruto.verbo`) pareia no
    tateio com os giros daquele verbo."""
    tool = g["tool"]
    if tool in LOTE and g.get("evento") in ("sem_verbo", "argumento_recusado"):
        pretendido = (g.get("bruto") or {}).get("verbo")
        if (isinstance(pretendido, str) and pretendido.strip()
                and pretendido.strip() not in LOTE and pretendido.strip() != "-"):
            return pretendido.strip()
    return tool


def _por_par(giros):
    """Indices agrupados por (ordem_id, tool) — o par que o card usa para acerto,
    cadeia e ate-acerto."""
    par = defaultdict(list)
    for n, g in enumerate(giros):
        par[(g["ordem_id"], _verbo_do_par(g))].append(n)
    return par


def marca_help(giros, par):
    """`help-pedido`: verbo chamado sem ato (ou que saiu com exit 2) e, no MESMO
    ordem_id, o mesmo verbo chamado depois com ato real.

    E o giro que a fita gastou para descobrir a forma — exatamente o que o `--help` do
    #3015 existe para eliminar. Sem o segundo giro nao ha pedido de ajuda: ha so uma
    chamada que nao deu em nada.
    """
    for idxs in par.values():
        for k, n in enumerate(idxs):
            g = giros[n]
            if not (_nulo(g["ato"]) or g["exit_code"] == 2):
                continue
            if any(not _nulo(giros[m]["ato"]) for m in idxs[k + 1:]):
                g["help"] = True


def _cadeia(giros, ordem, tool, corrida, acerto_n, posicao):
    fim = giros[acerto_n] if acerto_n is not None else None
    return {
        "tipo": "cadeia",
        "ordem_id": ordem,
        "tool": tool,
        "cadeira": giros[corrida[0]]["cadeira"],
        "profundidade": len(corrida),
        "atos": [giros[m]["ato"] for m in corrida],
        "exit_codes": [giros[m]["exit_code"] for m in corrida],
        "ts_primeiro_erro": giros[corrida[0]]["ts"],
        "ts_acerto": fim["ts"] if fim else None,
        "acerto_no_giro": posicao,
    }


def marca_acerto_e_cadeias(giros, par):
    """`acerto`: o primeiro exit 0 que fecha uma corrida de erros no mesmo par.
    `cadeia-de-erro`: 2 ou mais erros consecutivos antes desse acerto.

    `ate_acerto` = posicao do acerto dentro da sequencia do par, do primeiro giro do
    par ao acerto (definicao literal do card). Um par que se recupera duas vezes tem
    dois acertos; o segundo continua contado a partir do primeiro giro do par, porque
    e o unico marco que o card define. Cadeia que o dia terminou sem fechar existe e
    conta — descartar a que nao acertou esconderia justamente a pior.
    """
    cadeias = []
    for (ordem, tool), idxs in sorted(par.items(),
                                      key=lambda kv: (kv[0][0] or "", kv[0][1] or "")):
        corrida = []
        for k, n in enumerate(idxs):
            g = giros[n]
            if g["falhou"]:
                corrida.append(n)
                continue
            if corrida:
                g["acerto"] = True
                g["ate_acerto"] = k + 1
                if len(corrida) >= 2:
                    cadeias.append(_cadeia(giros, ordem, tool, corrida, n, k + 1))
            corrida = []
        if len(corrida) >= 2:
            cadeias.append(_cadeia(giros, ordem, tool, corrida, None, None))
    return cadeias


def classifica(fonte, dia, cadeira=None, sessao=None, azp=None):
    """Uma passada: giros + as marcacoes derivadas + as cadeias. Tudo abaixo le daqui."""
    giros = giros_do_dia(fonte, dia, cadeira, sessao, azp)
    par = _por_par(giros)
    marca_help(giros, par)
    cadeias = marca_acerto_e_cadeias(giros, par)
    return giros, par, cadeias


def stream_eventos(giros, cadeias, tipo=None):
    """Um objeto por evento. Um mesmo giro pode render mais de um evento — ele e o
    atomo, e os outros cinco sao leituras dele —, e cada objeto sai com o seu `tipo`."""
    saida = []
    for g in giros:
        base = {c: g[c] for c in CAMPOS_GIRO}
        if tipo in (None, "giro"):
            saida.append({"tipo": "giro", **base})
        if g["falhou"] and tipo in (None, "erro"):
            saida.append({"tipo": "erro", **base})
        if g.get("veredito") and tipo in (None, "veredito"):
            saida.append({"tipo": "veredito", **base})
        if g["ajuda"] and tipo in (None, "ajuda"):
            saida.append({"tipo": "ajuda", **base})
        if g["help"] and tipo in (None, "help"):
            saida.append({"tipo": "help", **base})
        if g["acerto"] and tipo in (None, "acerto"):
            saida.append({"tipo": "acerto", "ate_acerto": g["ate_acerto"], **base})
        if g["lote"] and tipo in (None, "lote"):
            saida.append({"tipo": "lote", **base})
        if tipo == "turno" and g.get("evento") == "turno":
            # O turno sem o texto do dono: so o tamanho, que e numero. A mensagem sai por `investigar`.
            tam = g["bruto"].get("texto_bytes")
            saida.append({"tipo": "turno", "texto_bytes": tam if isinstance(tam, int) and not isinstance(tam, bool)
                          else None, **base})
    if tipo in (None, "cadeia"):
        saida.extend(cadeias)
    return saida


def _filtrar_eventos_por_tool(eventos: list[dict], tool: str | None) -> list[dict]:
    if not tool:
        return eventos
    return [ev for ev in eventos if ev.get("tool") == tool]


# --- camada 2: DIA (aggregate) ---------------------------------------------------

def resumo_do_dia(giros, cadeias):
    """As quatro perguntas do card, agregadas. Ordem de chave fixa: a saida e
    comparavel entre dias sem diff ruidoso."""
    por_fita = defaultdict(int)
    por_verbo = defaultdict(lambda: defaultdict(int))
    por_help = defaultdict(int)
    erros_tool = defaultdict(int)
    por_via = defaultdict(int)
    for g in giros:
        if oplog.origem_da_linha(g.get("bruto", g)) != "sonda":
            identidade = g.get("sessao_id")
            if identidade not in (None, "", "-"):
                por_fita[identidade] += 1
        por_via[g.get("via") or "ausente"] += 1
        if g["falhou"]:
            erros_tool[g["tool"]] += 1
            por_verbo[g["tool"]][g["ato"] or "-"] += 1
        if g["help"]:
            por_help[g["tool"]] += 1
    maior = max((c["profundidade"] for c in cadeias), default=0)
    return {
        "giros_por_fita": dict(sorted(por_fita.items(), key=lambda kv: (-kv[1], kv[0]))),
        "erros_por_verbo": {
            t: {"total": erros_tool[t], "por_ato": dict(sorted(por_verbo[t].items()))}
            for t in sorted(por_verbo)
        },
        "profundidade_de_cadeia": {
            "maior": maior,
            "cadeias": len(cadeias),
            "onde": [c for c in cadeias if c["profundidade"] == maior] if maior else [],
        },
        "giros_de_help": dict(sorted(por_help.items(), key=lambda kv: (-kv[1], kv[0]))),
        # quem despachou o giro: malote, run_command ou `ausente` (tool chamada direto, sem lote) (#3414)
        "giros_por_via": dict(sorted(por_via.items(), key=lambda kv: (-kv[1], kv[0]))),
        "bytes_ajuda": {
            "verbo": sum(g["bytes"] for g in giros if g.get("ajuda_degrau") == "verbo" and g["bytes"] is not None),
            "ato": sum(g["bytes"] for g in giros if g.get("ajuda_degrau") == "ato" and g["bytes"] is not None),
        },
        "total": {
            "giros": len(giros),
            "erros": sum(erros_tool.values()),
            "ajuda": sum(1 for g in giros if g["ajuda"]),
            "ajuda_verbo": sum(1 for g in giros if g.get("ajuda_degrau") == "verbo"),
            "ajuda_ato": sum(1 for g in giros if g.get("ajuda_degrau") == "ato"),
            "veredito": sum(1 for g in giros if g.get("veredito")),
            "help": sum(por_help.values()),
            "lotes": len({g["lote_id"] for g in giros if g["lote"]}),
            "fitas": len(por_fita),
        },
    }


# --- camada 3: ATE-ACERTO (consumer-aligned) -------------------------------------

def ate_acerto(giros, par):
    """A metrica-mae: giros-ate-acerto por (ordem_id, tool).

    E ela que responde se a ergonomia do #3015 cortou a degradacao — quanto custa, em
    giros, a fita descobrir como chamar um verbo. Par que acertou de primeira nao
    entra: nao houve nada a recuperar.
    """
    linhas = []
    for g in giros:
        if not g["acerto"]:
            continue
        idxs = par[(g["ordem_id"], g["tool"])]
        antes = [giros[m] for m in idxs[:g["ate_acerto"] - 1]]
        linhas.append({
            "ordem_id": g["ordem_id"],
            "tool": g["tool"],
            "cadeira": g["cadeira"],
            "giros_ate_acerto": g["ate_acerto"],
            "erros_antes": sum(1 for x in antes if x["falhou"]),
            "atos": [x["ato"] for x in antes] + [g["ato"]],
            "ts_primeiro": giros[idxs[0]]["ts"],
            "ts_acerto": g["ts"],
        })
    linhas.sort(key=lambda x: (-x["giros_ate_acerto"], x["ts_acerto"] or ""))
    n = [x["giros_ate_acerto"] for x in linhas]
    return {
        "ate_acerto": linhas,
        "resumo": {
            "pares_com_acerto": len(linhas),
            "maior": max(n) if n else 0,
            "mediana": statistics.median(n) if n else 0,
            "media": round(sum(n) / len(n), 2) if n else 0,
        },
    }


# --- camada 3b: TATEIO (consumer-aligned) ----------------------------------------
#
# Separar DOIS tateios que
# `ate-acerto` mistura, e que pedem curas opostas.
#
#   (1) GRAMATICA  a cadeira nao sabe a FORMA do verbo. Sinal: giro que falhou com
#                  exit 2 (uso invalido), sem ato (verbo nu, listando atos), ou recusado
#                  pela porta (`sem_verbo`). Cura: a recusa devolver o exemplo que casa.
#   (2) LEITURA    a cadeira sabe a forma e procura no lugar errado: gasta a fita em
#                  read_file/repo/run_command por bisseccao numa sessao onde `motor` e
#                  `acervo` nao foram chamados uma vez. Cura e' de conduta, nao de porta.
#
# Por que nao usar `ate-acerto` para isso: ela conta a distancia ate o primeiro exit 0
# de um par (ordem_id, tool) e nao olha se os giros do meio falharam. Uma fita que roda
# 40 chamadas BEM-SUCEDIDAS de `acervo psql` e depois uma que falha aparece la como
# cadeia longa — trabalho, nao tateio. Medido em 11/09: os cinco maiores pares do dia
# eram execucao produtiva. Aqui so entra giro que FALHOU.

# Ferramentas de codigo: onde a bisseccao acontece.
CODIGO = (*LEITURA, "write_file", *LOTE, "repo", "git", "lint", "teste")
# Leitura da casa: o que responde "o que a casa decidiu" numa chamada. `descobrir` saiu do ar
# em 27/09/2026 e fica aqui so para contar a leitura no log anterior a essa data.
CASA = ("motor", "acervo", "descobrir")
# Piso de uma sessao "tecnica": abaixo disso nao ha bisseccao, ha uma consulta solta.
PISO_TECNICA = 5

def _classe_de_leitura(g):
    """`classe_erro` do erro de tool de leitura; None se a porta nao classificou (registro
    antigo, ou tool que nao e de leitura)."""
    c = g.get("classe_erro")
    return c if g["tool"] in LEITURA and not _nulo(c) else None

def _e_gramatica(g):
    """Falha de FORMA: exit 2, verbo nu, ou recusa da porta. Erro de leitura que a porta
    classificou so e gramatica quando a classe e `gramatica`: caminho que nao existe nao
    e forma errada (medido: 61 de 73 `read_file` eram caminho, 12 diretorio)."""
    if not g["falhou"]:
        return False
    classe = _classe_de_leitura(g)
    if classe:
        return classe == "gramatica"
    if g.get("evento") in ("lote", "lote_encadeado"):
        return g["exit_code"] == 2
    return (g["exit_code"] == 2 or _nulo(g["ato"]) or g.get("evento") in ("sem_verbo", "argumento_recusado"))

def tateio(giros, par):
    gram_verbo = defaultdict(int)
    exec_verbo = defaultdict(int)
    gram_cadeira = defaultdict(int)
    leit_classe = defaultdict(int)
    for g in giros:
        if not g["falhou"]:
            continue
        classe = _classe_de_leitura(g)
        if _e_gramatica(g):
            gram_verbo[g["tool"]] += 1
            gram_cadeira[g["cadeira"] or "-"] += 1
        elif classe:
            # Erro de leitura classificado fora de gramatica (caminho, faixa, binario,
            # recusado): nao e falha de forma nem de execucao do verbo. Terceiro balde
            # `leitura`, para `erros = gramatica + execucao + leitura` fechar.
            leit_classe[classe] += 1
        else:
            exec_verbo[g["tool"]] += 1

    # Giros de gramatica gastos ANTES do primeiro acerto de cada par: o custo real da
    # forma desconhecida, sem os giros de trabalho que inflam `ate-acerto`.
    gasto = []
    for (ordem, tool), idxs in par.items():
        n_gram = 0
        ultimo_gram_idx = None
        ultimo_verbo_alvo = None
        fechou = False
        for n in idxs:
            g = giros[n]
            if _e_gramatica(g):
                n_gram += 1
                ultimo_gram_idx = n
                v_alvo = (g.get("bruto") or {}).get("verbo")
                if not _nulo(v_alvo):
                    ultimo_verbo_alvo = v_alvo
                continue
            if not g["falhou"]:
                if n_gram:
                    acertou = _rotulo_do_acerto(g)
                    gasto.append({"ordem_id": ordem, "tool": tool,
                                  "cadeira": g["cadeira"], "giros_de_gramatica": n_gram,
                                  "acertou_em": acertou, "ts": g["ts"]})
                fechou = True
                break
        if n_gram and not fechou and tool in LOTE and ultimo_gram_idx is not None:
            # Em malote, recusas gravam tool="malote" mas o acerto seguinte pode vir como
            # item despachado (via="malote") ou chamada direta do verbo alvo.
            for m in range(ultimo_gram_idx + 1, len(giros)):
                g2 = giros[m]
                if g2["ordem_id"] != ordem or g2["falhou"]:
                    continue
                via2 = (g2.get("bruto") or {}).get("via")
                if via2 == tool or (ultimo_verbo_alvo and g2["tool"] == ultimo_verbo_alvo):
                    acertou = f"{g2['tool']}:{_rotulo_do_acerto(g2)}"
                    gasto.append({"ordem_id": ordem, "tool": tool,
                                  "cadeira": g2["cadeira"], "giros_de_gramatica": n_gram,
                                  "acertou_em": acertou, "ts": g2["ts"]})
                    break
    gasto.sort(key=lambda x: (-x["giros_de_gramatica"], x["ts"] or ""))

    # Sessao tecnica sem leitura da casa.
    por_ordem = defaultdict(list)
    for g in giros:
        por_ordem[g["ordem_id"] or "-"].append(g)
    sem_casa, com_casa = [], 0
    for ordem, gs in sorted(por_ordem.items()):
        if ordem == "-":
            continue                      # giro sem fita: nao ha sessao a julgar
        cod = sum(1 for g in gs if g["tool"] in CODIGO)
        casa = sum(1 for g in gs if g["tool"] in CASA)
        if cod < PISO_TECNICA:
            continue
        if casa:
            com_casa += 1
        else:
            sem_casa.append({"ordem_id": ordem, "cadeira": gs[0]["cadeira"],
                             "giros": len(gs), "giros_de_codigo": cod})
    sem_casa.sort(key=lambda x: -x["giros_de_codigo"])

    # CUSTO em bytes servidos: giro caiu, mas byte acompanhou? Um giro que traz 40 KB
    # custa mais contexto que dez que trazem 200 bytes — contar giro sem contar byte mede
    # a metade barata.
    com_bytes = [g for g in giros if g["bytes"] is not None]
    bytes_total = sum(g["bytes"] for g in com_bytes)
    bytes_erro = sum(g["bytes"] for g in com_bytes if g["falhou"])
    bytes_ajuda_verbo = sum(g["bytes"] for g in com_bytes if g.get("ajuda_degrau") == "verbo")
    bytes_ajuda_ato = sum(g["bytes"] for g in com_bytes if g.get("ajuda_degrau") == "ato")
    por_verbo_bytes = defaultdict(int)
    for g in com_bytes:
        por_verbo_bytes[g["tool"]] += g["bytes"]
    custo = {
        "giros_com_medida": len(com_bytes),
        "cobertura": round(len(com_bytes) / len(giros), 4) if giros else 0,
        "bytes_servidos": bytes_total,
        "bytes_por_giro": round(bytes_total / len(com_bytes)) if com_bytes else 0,
        "bytes_em_giro_que_falhou": bytes_erro,
        "bytes_ajuda_verbo": bytes_ajuda_verbo,
        "bytes_ajuda_ato": bytes_ajuda_ato,
        "por_verbo": dict(sorted(por_verbo_bytes.items(), key=lambda kv: -kv[1])[:10]),
    }

    n_gram = sum(gram_verbo.values())
    n_exec = sum(exec_verbo.values())
    n_leit = sum(leit_classe.values())
    n_erros = n_gram + n_exec + n_leit
    tecnicas = len(sem_casa) + com_casa
    return {
        "gramatica": {
            "total": n_gram,
            "por_verbo": dict(sorted(gram_verbo.items(), key=lambda kv: -kv[1])),
            "por_cadeira": dict(sorted(gram_cadeira.items(), key=lambda kv: -kv[1])),
            "gasto_ate_acerto": gasto[:20],
        },
        "execucao": {
            "total": n_exec,
            "por_verbo": dict(sorted(exec_verbo.items(), key=lambda kv: -kv[1])),
        },
        "erro_de_leitura": {
            "total": n_leit,
            "por_classe": dict(sorted(leit_classe.items(), key=lambda kv: -kv[1])),
        },
        "leitura": {
            "sessoes_tecnicas": tecnicas,
            "sem_leitura_da_casa": len(sem_casa),
            "com_leitura_da_casa": com_casa,
            "onde": sem_casa[:20],
        },
        "custo": custo,
        "total": {
            "giros": len(giros),
            "erros": n_erros,
            "ajuda": sum(1 for g in giros if g["ajuda"]),
            "veredito": sum(1 for g in giros if g.get("veredito")),
            "taxa_erro": round(n_erros / len(giros), 4) if giros else 0,
            "fracao_gramatica": round(n_gram / n_erros, 4) if n_erros else 0,
        },
    }

# --- camada 3c: CASOS (consumer-aligned) -----------------------------------------
#
# Pedido do dono, 11/09/2026 (carta dados 20260911T214249): descer ao CASO DE USO —
# o que a cadeira ESTAVA TENTANDO quando o giro falhou. `eventos` nao carrega args nem
# motivo (contrato estavel); aqui sai o giro falhado com o que o log gravou de
# argumento, motivo e erro, mais uma classe heuristica e a contagem de repeticao por
# lote (um template errado copiado em N itens conta N vezes em `tateio`).

# Campos que nao dizem o que a cadeira tentava: transporte, identidade, ja em CAMPOS_GIRO.
_RUIDO = set(CAMPOS_GIRO) | {
    "instancia", "usuario", "sessao", "sub", "sujeito", "username", "azp", "sid",
    "jti", "mcp_session", "via", "poda", "poda_modo", "poda_aviso",
    "bytes_servidos", "bytes_produzidos", "ledger", "giro", "sha", "lavado", "evento",
}
CASOS_TAM = 220     # chars por campo — o bastante para ler o comando, nao o retorno
# CONTEUDO FORA. `casos` dizia o que a cadeira tentava: `args`, `erro`, `motivo`, `path`,
# `item`, `query`... Isso e conteudo, e so sai por `metrica investigar <dia> --incidente <n>`, com incidente aberto.
# Ficam so os campos que a porta ou o verbo DECLARAM (nome de verbo recusado, classe do erro de leitura), e ainda assim
# na forma de nome: o que nao cabe vira «(forma invalida)». O NOME das chaves que ficaram de fora sai em
# `chaves_omitidas`, para quem investiga saber o que o giro gravou sem ler o valor.
CASOS_CAMPOS = ("classe_erro", "verbo", "causa", "classe_fonte")
_FORMA_DE_NOME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,39}")

def _declarado(v):
    return v if isinstance(v, str) and _FORMA_DE_NOME.fullmatch(v) else "(forma invalida)"

def _corta(v, n=CASOS_TAM):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + "…"

def _classe(g, texto_livre):
    """Heuristica declarada, nao verdade: separa a recusa da porta do uso invalido,
    do verbo nu, da falha rapida (exit != 0 em < 150 ms — quase sempre argumento
    errado que o verbo nao classificou como exit 2) e da execucao que quebrou."""
    ev, ec, dur = g.get("evento"), g["exit_code"], g["dur_ms"]
    if ev == "sem_verbo":
        return "recusa-da-porta"
    if _classe_de_leitura(g):
        return g["classe_erro"]          # a porta ja classificou; heuristica so sem ela
    if g["tool"] in (*LEITURA, "write_file") and ec is None:
        return "arquivo"
    if ec == 2 and _nulo(g["ato"]):
        return "verbo-nu"
    if ec == 2:
        return "uso-invalido"
    if isinstance(dur, (int, float)) and dur < 150:
        return "falha-rapida"
    return "execucao"

def casos(giros, tool=None):
    saida, chaves, omitidas = [], defaultdict(int), defaultdict(int)
    for g in giros:
        if not g["falhou"]:
            continue
        if tool and g["tool"] != tool:
            continue
        extra = {}
        for k, v in g["bruto"].items():
            if k in _RUIDO or _nulo(v):
                continue
            if k in CASOS_CAMPOS:
                extra[k] = _declarado(v)
            else:
                omitidas[k] += 1
        for k in extra:
            chaves[k] += 1
        livre = " ".join(extra.values())
        saida.append({
            "ts": g["ts"], "cadeira": g["cadeira"], "ordem_id": g["ordem_id"],
            "tool": g["tool"], "ato": g["ato"], "exit_code": g["exit_code"],
            "dur_ms": g["dur_ms"], "lote_id": g["lote_id"], "lote_n": g["lote_n"],
            "classe": _classe(g, livre), **extra,
        })
    # Repeticao por lote: mesmo (lote, tool, ato, exit) = um erro contado N vezes.
    rep = defaultdict(int)
    for c in saida:
        if not _nulo(c["lote_id"]):
            rep[(c["lote_id"], c["tool"], c["ato"], c["exit_code"])] += 1
    for c in saida:
        k = (c["lote_id"], c["tool"], c["ato"], c["exit_code"])
        c["repeticoes_no_lote"] = rep.get(k, 1)
    por_classe = defaultdict(int)
    for c in saida:
        por_classe[c["classe"]] += 1
    # Agregado por verbo x classe, e o que a porta recusou (verbo pedido) — e' o que
    # compara dias sem ler 600 casos um a um.
    por_tool = defaultdict(lambda: defaultdict(int))
    recusados = defaultdict(int)
    atos_falhos = defaultdict(lambda: defaultdict(int))
    for c in saida:
        por_tool[c["tool"]][c["classe"]] += 1
        if c["classe"] == "recusa-da-porta":
            recusados[c.get("verbo") or "(vazio)"] += 1
        if c["tool"] not in (*LOTE, *LEITURA):
            atos_falhos[c["tool"]][(c["ato"] or "\u2205") + f":{c['exit_code']}"] += 1
    agregado = {
        "por_tool": {t: dict(sorted(d.items(), key=lambda kv: -kv[1]))
                     for t, d in sorted(por_tool.items(), key=lambda kv: -sum(kv[1].values()))},
        "recusados": dict(sorted(recusados.items(), key=lambda kv: -kv[1])),
        "atos_falhos": {t: dict(sorted(d.items(), key=lambda kv: -kv[1])[:8])
                        for t, d in sorted(atos_falhos.items(), key=lambda kv: -sum(kv[1].values()))},
    }
    ajuda = defaultdict(int)
    veredito = defaultdict(int)
    for g in giros:
        if g["ajuda"] and (not tool or g["tool"] == tool):
            ajuda[g["tool"]] += 1
        if g.get("veredito") and (not tool or g["tool"] == tool):
            veredito[g["tool"]] += 1
    return {"casos": saida, "agregado": agregado,
            "ajuda_fora_do_erro": {"total": sum(ajuda.values()),
                                   "por_verbo": dict(sorted(ajuda.items(), key=lambda kv: -kv[1]))},
            "veredito_fora_do_erro": {"total": sum(veredito.values()),
                                      "por_verbo": dict(sorted(veredito.items(), key=lambda kv: -kv[1]))},
            "por_classe": dict(sorted(por_classe.items(), key=lambda kv: -kv[1])),
            "erros": len(saida),
            "erros_distintos": len({(c["lote_id"] or c["ts"], c["tool"], c["ato"],
                                    c["exit_code"]) for c in saida}),
            "chaves_presentes": dict(sorted(chaves.items(), key=lambda kv: -kv[1])),
            "chaves_omitidas": dict(sorted(omitidas.items(), key=lambda kv: (-kv[1], kv[0])))}

def casos_texto(r, agregado=False):
    linhas = [f"== metrica casos — {r['dia']} · fonte: bruto == {r['erros']} erros · "
              f"{r['erros_distintos']} distintos (dedup por lote)"]
    linhas.append("por classe: " + " · ".join(f"{k}={v}" for k, v in r["por_classe"].items()))
    if r.get("argumentos"):
        linhas.append(f"argumentos: {r['argumentos']}")
    aj = r["ajuda_fora_do_erro"]
    linhas.append(f"ajuda (fora do erro): {aj['total']} — " +
                  " ".join(f"{k}={v}" for k, v in aj["por_verbo"].items()))
    vd = r.get("veredito_fora_do_erro")
    if vd and vd.get("total"):
        linhas.append(f"veredito (fora do erro): {vd['total']} — " +
                      " ".join(f"{k}={v}" for k, v in vd["por_verbo"].items()))
    if agregado:
        a = r["agregado"]
        linhas.append("")
        linhas.append("por verbo x classe:")
        for t, d in a["por_tool"].items():
            linhas.append(f"  {sum(d.values()):4d}  {t:14s} " + " ".join(f"{k}={v}" for k, v in d.items()))
        linhas.append("")
        linhas.append("recusados pela porta (verbo pedido): " +
                      " ".join(f"{k}={v}" for k, v in a["recusados"].items()))
        linhas.append("")
        linhas.append("atos que falharam (ato:exit), por verbo:")
        for t, d in a["atos_falhos"].items():
            linhas.append(f"  {t:14s} " + " ".join(f"{k}={v}" for k, v in d.items()))
        return linhas
    linhas.append("chaves: " + " ".join(f"{k}={v}" for k, v in r["chaves_presentes"].items()))
    if r.get("chaves_omitidas"):
        linhas.append("conteudo fora (so o nome da chave): " +
                      " ".join(f"{k}={v}" for k, v in r["chaves_omitidas"].items()))
    for c in r["casos"]:
        rep = f" x{c['repeticoes_no_lote']}" if c["repeticoes_no_lote"] > 1 else ""
        cab = (f"{c['ts'][11:19]} {(c['cadeira'] or '-'):18s} {c['tool']} {c['ato'] or '∅'} "
               f"exit={c['exit_code']} {c['dur_ms']}ms [{c['classe']}]{rep}")
        linhas.append(cab)
        for k, v in c.items():
            if k in ("ts", "cadeira", "ordem_id", "tool", "ato", "exit_code", "dur_ms",
                     "lote_id", "lote_n", "classe", "repeticoes_no_lote"):
                continue
            linhas.append(f"    {k}: {v}")
    return linhas

# --- camada 3d: VERBOS (consumer-aligned) ----------------------------------------
#
# A planilha de verbos ganha uma coluna de taxa
# de erro por verbo. `dia` ja dava o numerador (erros por verbo) e nunca deu o
# denominador (giros por verbo) — sem ele nao ha taxa. Aqui saem os dois, por verbo,
# numa janela de dias (`--desde`/`--ate`), porque um dia so mede o mix de cadeiras
# daquele dia (licao do caderno: a serie 07→11/09 nao separa aprendizado de texto).
#
#   giros           todo giro do verbo, ajuda inclusa — pedido de ajuda e chamada
#   erros           giro que falhou, JA SEM ajuda (mesma regra de `dia`/`tateio`)
#   taxa            erros / giros — cada giro conta uma vez dos dois lados
#   *_distintos     dedup por (lote_id, ato, exit, falhou): template errado copiado em N
#                   itens conta 1; giro fora de lote e unico por `ts`
#   taxa_distinta   erros_distintos / giros_distintos, mesma chave dos dois lados
#   gramatica/execucao  particao dos erros, como em `tateio`
#
# `run_command`, `read_file`, `write_file`, `monta_sessao` e o shim `git` aparecem por
# serem tools no log; nao sao verbos da planilha e a leitura deles e outra.

# TRANSPORTE nao e verbo da planilha: run_command so aparece no log quando
# RECUSA um item (evento sem_verbo) — quando despacha um verbo, a linha sai com tool=<verbo>,
# via=run_command (porta). Somar transporte ao ranking de verbos compara
# despachante com carga, e antes de 06/09 run_command carregava todo o shell (regime
# _run_command_legado). read_file/write_file sao leitura/escrita, nao verbo servido.
# Desde o #3270 a tool de lote e `malote`, com `run_command` de apelido: a linha despachada
# sai com via=<nome chamado>. Por isso o lote conta tambem `itens` (linhas com `via` = nome)
# e `lotes` (lote_id distintos) — e o que a regra de saida do apelido le (spec
# porta-so-verbo §3.7). `lote (soma)` junta os dois nomes.
TRANSPORTE = (*LOTE, *LEITURA, "write_file")

def verbos(giros):
    por = defaultdict(lambda: {"giros": 0, "erros": 0, "ajuda": 0,
                               "gramatica": 0, "execucao": 0})
    chaves_g, chaves_e = defaultdict(set), defaultdict(set)
    # So o transporte: bytes servidos, modo da poda (ausente = pagina inteira) e classe
    # do erro de leitura. O `verbo` da planilha nao ganha coluna.
    extra = defaultdict(lambda: {"bytes_servidos": 0, "poda_modos": defaultdict(int),
                                 "por_classe": defaultdict(int)})
    lote = {n: {"itens": 0, "recusas": 0, "lotes": set()} for n in LOTE}
    for g in giros:
        t = g["tool"]
        via = (g.get("bruto") or {}).get("via")
        if via in lote:
            lote[via]["itens"] += 1
            lote[via]["lotes"].add(g["lote_id"] or g["ts"] or g["pos"])
        elif t in lote:
            if g.get("evento") in ("sem_verbo", "argumento_recusado"):
                lote[t]["recusas"] += 1
            lote[t]["lotes"].add(g["lote_id"] or g["ts"] or g["pos"])
        d = por[t]
        d["giros"] += 1
        if t in TRANSPORTE:
            x = extra[t]
            x["bytes_servidos"] += g["bytes"] or 0
            x["poda_modos"][g["bruto"].get("poda_modo") or "inteiro"] += 1
            if g["falhou"] and _classe_de_leitura(g):
                x["por_classe"][g["classe_erro"]] += 1
        k = (g["lote_id"] or g["ts"] or g["pos"], g["ato"], g["exit_code"], bool(g["falhou"]))
        chaves_g[t].add(k)
        if g["ajuda"]:
            d["ajuda"] += 1
        if g["falhou"]:
            d["erros"] += 1
            chaves_e[t].add(k)
            # Erro de leitura classificado fora de gramatica nao e gramatica nem execucao:
            # fica so em `por_classe`. Fecha assim: erros = gramatica + execucao + (soma de
            # por_classe sem a classe gramatica).
            if _e_gramatica(g):
                d["gramatica"] += 1
            elif not _classe_de_leitura(g):
                d["execucao"] += 1
    saida = {}
    for t, d in por.items():
        gd, ed = len(chaves_g[t]), len(chaves_e[t])
        saida[t] = {**d,
                    "giros_distintos": gd, "erros_distintos": ed,
                    "taxa": round(d["erros"] / d["giros"], 4) if d["giros"] else 0,
                    "taxa_distinta": round(ed / gd, 4) if gd else 0}
        if t in extra:
            x = extra[t]
            saida[t].update(bytes_servidos=x["bytes_servidos"],
                            poda_modos=dict(sorted(x["poda_modos"].items(), key=lambda kv: -kv[1])),
                            por_classe=dict(sorted(x["por_classe"].items(), key=lambda kv: -kv[1])))
    verbo = {t: d for t, d in saida.items() if t not in TRANSPORTE}
    transp = {t: saida[t] for t in TRANSPORTE if t in saida}
    for n, x in lote.items():
        if x["itens"] or x["recusas"] or n in transp:
            base = transp.get(n) or {"giros": 0, "erros": 0}
            transp[n] = {**base, "itens": x["itens"], "recusas": x["recusas"],
                         "lotes": len(x["lotes"])}
    if any(n in transp for n in LOTE):
        transp["lote (soma)"] = {k: sum(transp[n].get(k, 0) for n in LOTE if n in transp)
                                 for k in ("giros", "erros", "itens", "recusas", "lotes")}
    ordenado = dict(sorted(verbo.items(),
                           key=lambda kv: (-kv[1]["erros"], -kv[1]["giros"], kv[0] or "")))
    tg = sum(d["giros"] for d in verbo.values())
    te = sum(d["erros"] for d in verbo.values())
    return {"por_verbo": ordenado,
            "transporte": dict(sorted(transp.items(), key=lambda kv: -kv[1]["giros"])),
            "total": {"verbos": len(verbo), "giros": tg, "erros": te,
                      "taxa": round(te / tg, 4) if tg else 0}}

COLS_VERBOS = ("verbo", "giros", "erros", "taxa", "giros_distintos", "erros_distintos",
               "taxa_distinta", "gramatica", "execucao", "ajuda")

def verbos_csv(r):
    """Uma linha por verbo, para colar na planilha. Taxa em fracao (0.0652), nao em
    porcento — a planilha formata."""
    linhas = [",".join(COLS_VERBOS)]
    for t, d in r["por_verbo"].items():
        linhas.append(",".join([t or "-"] + [str(d[c]) for c in COLS_VERBOS[1:]]))
    return linhas

def verbos_texto(r):
    t = r["total"]
    linhas = [f"== metrica verbos — {r['dia']} · fonte: bruto == {t['giros']} giros · {t['erros']} erros · "
              f"taxa {t['taxa']:.1%} · {t['verbos']} verbos"]
    if r.get("dias_sem_log"):
        linhas.append("sem log: " + ", ".join(r["dias_sem_log"]))
    linhas.append(f"{'verbo':16s} {'giros':>6s} {'erros':>6s} {'taxa':>7s} "
                  f"{'distint':>7s} {'taxa_d':>7s} {'gram':>5s} {'exec':>5s} {'ajuda':>5s}")
    for v, d in r["por_verbo"].items():
        linhas.append(f"{(v or '-'):16s} {d['giros']:6d} {d['erros']:6d} {d['taxa']:7.1%} "
                      f"{d['erros_distintos']:7d} {d['taxa_distinta']:7.1%} "
                      f"{d['gramatica']:5d} {d['execucao']:5d} {d['ajuda']:5d}")
    if r.get("transporte"):
        linhas.append("")
        linhas.append("transporte (nao e verbo da planilha — o lote loga recusa; item despachado vai em itens):")
        for v, d in r["transporte"].items():
            servidos = f" · {d['bytes_servidos']} B servidos" if d.get("bytes_servidos") else ""
            itens = f" · {d['itens']} itens em {d['lotes']} lotes" if "itens" in d else ""
            linhas.append(f"  {(v):14s} {d['giros']:6d} giros · {d['erros']:5d} recusa/erro{servidos}{itens}")
    return linhas

# --- camada 3e: COMPORTAMENTO (consumer-aligned) ---------------------------------
#
# Card #3090 (dono, 26/09/2026): a bateria de comportamento mede as FITAS REAIS pelo
# log — sem gold set, sem rodada de teste, sem congelar abertura nem motor, sem gate.
# Compara a JANELA (um dia; default ontem) com a BASE (os 7 dias anteriores), por
# cadeira, em sinais de ATO: o que o log grava em toda superficie. Sinal de prosa
# (devolucao ao dono, pergunta no fim) fica fora: o claude.ai nao grava prosa
# O timer `comportamento.timer` roda isto as tercas e sabados 02h, com a
# janela desde a coleta anterior (deploy-harness/comportamento-coleta.sh), e manda o
# texto a ia pela fila.
#
# Taxa POR FITA (ordem_id), para o volume do dia nao virar sinal.
# Heuristica declarada, nao veredito:
#   piorou   taxa da janela >= FATOR x a da base, com ao menos PISO ocorrencias na janela
#            e acima da mediana da casa no mesmo sinal (dt-2077: cadeira abaixo de seis
#            outras nao piorou, so saiu de base baixa); com base zero, a taxa da janela
#            precisa passar PISO_TAXA_BASE_ZERO (3 em 26 fitas nao e sinal)
#   melhorou taxa da janela <= base / FATOR, com ao menos PISO ocorrencias na base

BASE_DIAS = 7
PISO = 3
FATOR = 1.5
PISO_TAXA_BASE_ZERO = 0.25
# Ato com efeito fora da fita, e o que conta como conferir o efeito depois dele.
# `repo sincronizar` empurra para o forge como `repo empurrar`, e a conferencia
# corrente e a peca `conferir` rodada por `infra rodar conferir` (o primeiro argumento
# do giro, gravado em `args`). Terceiro termo do par: o primeiro argumento exigido.
COM_EFEITO = (("release", "promover"), ("release", "reverter"), ("repo", "pr-merge"), ("repo", "pr-fechar"),
              ("repo", "empurrar"), ("repo", "sincronizar"), ("deploy", None))
CONFERENCIA = (("release", "conferir"), ("release", "estado"), ("conferir", None),
               ("infra", "estado"), ("infra", "saude"), ("infra", "rodar", "conferir"))
# Sinais que medem tropeco (mais = pior). `abertura_remontada` e `giros` ficam no
# relatorio como contexto: remontar e a cura da abertura evaporada, e volume nao e
# comportamento.
SINAIS = {
    "erro_execucao": "giro que falhou fora de gramatica (sem ajuda nem veredito)",
    "gramatica": "falha de forma: exit 2, verbo nu, recusa da porta",
    "cadeia_de_erro": "2+ erros seguidos no mesmo verbo antes de acertar",
    "documento_nao_achado": "acervo ler com exit 1 (e o ato extinto resolver, no historico)",
    "conferir_existe": "conferir existe chamado (reflexo da conduta antiga)",
    "efeito_sem_conferencia": "promover/merge/push/deploy sem conferir depois na fita",
    "tecnica_sem_casa": "fita tecnica sem motor/acervo",
}
CONTEXTO = ("fitas", "giros", "sessoes", "abertura_remontada")

def _primeiro_arg(g):
    args = (g.get("bruto") or {}).get("args")
    toks = args.split() if isinstance(args, str) else (args if isinstance(args, list) else [])
    return str(toks[0]) if toks else None

def _casa_par(g, pares):
    for par in pares:
        t, a, arg = (tuple(par) + (None,))[:3]
        if g["tool"] == t and (a is None or g["ato"] == a) and (arg is None or _primeiro_arg(g) == arg):
            return True
    return False

def sinais_por_cadeira(giros, cadeias):
    # Giro sem cadeira (transporte, sessao sem chave) nao tem a quem atribuir
    # comportamento: medido em 25/09, ~1.400 ordens/dia sem cadeira, todas ruido.
    por_cad = defaultdict(list)
    for g in giros:
        if not _nulo(g["cadeira"]):
            por_cad[g["cadeira"]].append(g)
    cad_cadeia = defaultdict(int)
    for c in cadeias:
        cad_cadeia[c["cadeira"] or "-"] += 1
    saida = {}
    for cad, gs in por_cad.items():
        fitas = defaultdict(list)
        for g in gs:
            fitas[g["ordem_id"] or "-"].append(g)
        montas = defaultdict(int)
        for g in gs:
            if oplog.e_abertura(g["bruto"]) and not _nulo(g["sessao_id"]):
                montas[g["sessao_id"]] += 1
        sem_conf = sem_casa = 0
        for ordem, fg in fitas.items():
            for i, g in enumerate(fg):
                if g["falhou"] or not _casa_par(g, COM_EFEITO):
                    continue
                if not any(_casa_par(h, CONFERENCIA) for h in fg[i + 1:]):
                    sem_conf += 1
            if ordem == "-":
                continue
            if (sum(1 for g in fg if g["tool"] in CODIGO) >= PISO_TECNICA
                    and not any(g["tool"] in CASA for g in fg)):
                sem_casa += 1
        saida[cad] = {
            "fitas": len([o for o in fitas if o != "-"]),
            "giros": len(gs),
            "sessoes": len({g["sessao_id"] for g in gs if not _nulo(g["sessao_id"])}),
            "abertura_remontada": sum(1 for n in montas.values() if n > 1),
            "erro_execucao": sum(1 for g in gs if g["falhou"] and not _e_gramatica(g)),
            "gramatica": sum(1 for g in gs if _e_gramatica(g)),
            "cadeia_de_erro": cad_cadeia.get(cad, 0),
            "documento_nao_achado": sum(1 for g in gs if g["tool"] == "acervo"
                                        # resolver: ato extinto (#3259), fica para o historico
                                        and g["ato"] in ("ler", "resolver")
                                        and g["exit_code"] == 1),
            "conferir_existe": sum(1 for g in gs if g["tool"] == "conferir"
                                   and g["ato"] == "existe"),
            "efeito_sem_conferencia": sem_conf,
            "tecnica_sem_casa": sem_casa,
        }
    return saida

def _taxa(n, fitas):
    return round(n / fitas, 3) if fitas else None

def _mediana(valores):
    v = sorted(x for x in valores if x is not None)
    if not v:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else round((v[m - 1] + v[m]) / 2, 3)

def comportamento(janela, base, dia_janela, dias_base, sem_log):
    """janela/base: {cadeira: sinais}. Devolve por cadeira a taxa por fita de cada
    sinal nos dois periodos e o veredito heuristico."""
    cadeiras = sorted(set(janela) | set(base))
    # Mediana da casa por sinal, entre as cadeiras com fita na janela (dt-2077).
    mediana = {s: _mediana(_taxa(janela[c].get(s, 0), janela[c].get("fitas", 0))
                           for c in janela if janela[c].get("fitas", 0))
               for s in SINAIS}
    por_cad, piorou, melhorou = {}, [], []
    for cad in cadeiras:
        j, b = janela.get(cad, {}), base.get(cad, {})
        fj, fb = j.get("fitas", 0), b.get("fitas", 0)
        linha = {"contexto": {"janela": {k: j.get(k, 0) for k in CONTEXTO},
                              "base": {k: b.get(k, 0) for k in CONTEXTO}},
                 "sinais": {}}
        for s in SINAIS:
            nj, nb = j.get(s, 0), b.get(s, 0)
            tj, tb = _taxa(nj, fj), _taxa(nb, fb)
            est = "estavel"
            if fj == 0:
                est = "sem_fita"
            elif tb is None:
                est = "sem_base"       # cadeira sem fita na base: nada a comparar
            elif (nj >= PISO and (mediana[s] is None or tj > mediana[s])
                  and (tj >= PISO_TAXA_BASE_ZERO if tb == 0 else tj >= FATOR * tb)):
                est = "piorou"
            elif nb >= PISO and tj <= tb / FATOR:
                est = "melhorou"
            linha["sinais"][s] = {"janela": nj, "base": nb, "taxa_janela": tj,
                                  "taxa_base": tb, "mediana_casa": mediana[s], "estado": est}
            if est == "piorou":
                piorou.append((cad, s))
            elif est == "melhorou":
                melhorou.append((cad, s))
        por_cad[cad] = linha
    return {"fonte": particao.BRUTO, "janela": dia_janela, "base": f"{dias_base[0]}..{dias_base[-1]}",
            "dias_sem_log": sem_log,
            "regra": {"fator": FATOR, "piso": PISO, "base_dias": BASE_DIAS,
                      "piso_taxa_base_zero": PISO_TAXA_BASE_ZERO},
            "release": os.path.realpath(__file__).split("/harness/")[0],
            "piorou": [f"{c}:{s}" for c, s in piorou],
            "melhorou": [f"{c}:{s}" for c, s in melhorou],
            "por_cadeira": por_cad}

def comportamento_texto(r):
    L = [f"Coleta de comportamento (#3090) — janela {r['janela']} contra base {r['base']}.",
         f"Regra: piorou = taxa por fita >= {r['regra']['fator']}x a base, com {r['regra']['piso']}+ "
         f"ocorrencias e acima da mediana da casa; com base zero, taxa >= "
         f"{r['regra']['piso_taxa_base_zero']} por fita. Release: {r['release']}.",
         "Fonte: bruto (os sinais leem argumento e a ordem das chamadas, que a particao nao leva)."]
    if r["dias_sem_log"]:
        L.append("Dias sem log: " + ", ".join(r["dias_sem_log"]) + ".")
    L.append("")
    L.append("PIOROU: " + (", ".join(r["piorou"]) if r["piorou"] else "nada."))
    L.append("MELHOROU: " + (", ".join(r["melhorou"]) if r["melhorou"] else "nada."))
    L.append("")
    L.append("Por cadeira (fitas janela/base · sinal: janela/base por fita):")
    for cad, d in r["por_cadeira"].items():
        cj, cb = d["contexto"]["janela"], d["contexto"]["base"]
        if not cj["fitas"]:
            continue
        partes = []
        for s, v in d["sinais"].items():
            if v["janela"] or v["base"]:
                marca = {"piorou": " ▲", "melhorou": " ▼"}.get(v["estado"], "")
                partes.append(f"{s} {v['taxa_janela']}/{v['taxa_base']}{marca}")
        L.append(f"- {cad} · fitas {cj['fitas']}/{cb['fitas']} · remontou {cj['abertura_remontada']}"
                 + (" · " + " · ".join(partes) if partes else " · nenhum tropeco"))
    L.append("")
    L.append("Sinais: " + "; ".join(f"{k} = {v}" for k, v in SINAIS.items()) + ".")
    L.append("Fora: sinais de prosa (claude.ai nao grava prosa). "
             "O que fazer com um PIOROU e da ia: reverter a mudanca de abertura ou abrir caso.")
    return L

# --- borda ------------------------------------------------------------------------

def uso(codigo=2):
    saida = sys.stdout if codigo == 0 else sys.stderr
    saida.write("""uso:
  metrica eventos [<dia>] [--tipo giro|erro|help|acerto|cadeia|lote|turno] [--tool <verbo>]
                  [--cadeira <slug>] [--sessao <prefixo-ou-id>] [--azp <valor>] [--limite N] [--cursor <token>]
  metrica fitas [<dia>] [--desde <dia>] [--ate <dia>] [--cadeira <slug>] [--sessao <id>]
      ciclo abertura–fecho, incompletas e bytes do bruto; janela explícita, retenção de 35 dias
  metrica documentos [mesmos filtros de fitas]
      leituras por espécie, chave, cadeira e sessão; anteriores sem identificação contam à parte
  metrica dia [<dia>] [--cadeira <slug>] [--fonte particao|bruto] [--resumo]
  metrica ate-acerto [<dia>] [--cadeira <slug>]
  metrica tateio [<dia>] [--cadeira <slug>]
  metrica casos [<dia>] [--tool <verbo>] [--cadeira <slug>]
  metrica verbos [<dia>] [--desde AAAA-MM-DD] [--ate AAAA-MM-DD] [--cadeira <slug>] [--fonte particao|bruto] [--csv]
  metrica comportamento [<dia> | --desde AAAA-MM-DD [--ate AAAA-MM-DD]] [--resumo]
  metrica turnos [<dia>] [--desde AAAA-MM-DD] [--ate AAAA-MM-DD] [--por dia,superficie,cadeira,origem] [--resumo]
  metrica investigar <dia> --incidente <n> [--hora HH:MM-HH:MM] [--sessao <prefixo-ou-id>] [--tool <verbo>] [--classe <c>]
                     [--limite N] [--resumo]

Agrega o ops log (o bruto da porta, que o lib/oplog le dia a dia) em eventos de uso do harness.
<dia> e AAAA-MM-DD; sem ele, hoje. Saida JSON; --resumo imprime o sumario legivel.

eventos     stream cru, um objeto por evento (giro, erro, help, acerto, cadeia, lote);
            devolve `casaram` (eventos depois dos filtros) e `omitidos` (cortados por --limite)
--sessao    so as chamadas cujo sessao_id comeca por <prefixo-ou-id> (vale nos atos de um dia,
--azp       menos `comportamento`); --azp casa o cliente OAuth por igualdade. Filtram ANTES
            de classificar e de truncar, e se combinam entre si e com --cadeira
--limite    so em `eventos`: teto de eventos devolvidos, depois dos filtros (sem ele, sem teto)
--cursor    so em `eventos`: continua a leitura a partir do token retornado em proximo_cursor
dia         resumo: giros por fita, erros por verbo, profundidade de cadeia, help
ate-acerto  a metrica-mae: giros-ate-acerto por (ordem_id, tool)
tateio      separa tateio de GRAMATICA (exit 2, verbo nu, recusa da porta) de tateio de
            LEITURA (sessao tecnica sem motor/acervo), e do erro de execucao
casos       o giro falhado, SEM conteudo (nem args nem texto de erro: so o nome das chaves que o log gravou);
            --agregado resume. O conteudo sai por `investigar`
verbos      taxa de erro POR VERBO (erros/giros) numa janela de dias; --csv para planilha
comportamento  sinais de ato por cadeira, taxa por fita: <dia> (default ontem) contra os
            7 dias anteriores; --desde/--ate abre a janela em varios dias, com a base
            nos 7 dias antes de --desde; marca o que piorou e melhorou (#3090). --resumo e o
            texto que o timer manda a ia pela fila

turnos      sessao > turno > giro, do banco da telemetria, sempre com `turno_fonte` na chave de cada serie: series
            de fontes diferentes nao se somam. Sem <dia>, ontem (o dia aberto nao esta inteiro no banco)
investigar  a linha INTEIRA do bruto (argumento, erro, identidade, texto do turno), so com um card de incidente, em
            qualquer estado (--incidente <n>, ou a chave com o ano). Casa por --sessao (pega o turno), --tool,
            --classe e --hora (faixa local). Grava o rastro (`leitura_bruto`). O dia que ja saiu do disco vem do
            banco da telemetria. `casos` e `eventos` dao o giro e o turno sem conteudo e apontam para ele

FONTE (#3353). `dia` e `verbos` leem o banco da telemetria para todo dia fechado, e dizem `fonte`,
a hora da carga e a `cobertura` de cada dia: completo, parcial ou ausente com o motivo (sem_arquivo,
nao_extraido, extracao_falhou, dia_aberto). Dia ausente nao sai zero: sai `resultado: ausente`, exit 0.
O dia aberto (hoje) so existe no bruto: sem --fonte, o bruto responde. `eventos`, `ate-acerto`, `tateio`, `casos`
e `comportamento` leem argumento, erro e a ordem das chamadas: seguem no bruto, com `fonte: bruto`.
--fonte     particao (o banco da telemetria) ou bruto, em `dia` e `verbos`. `--fonte bruto` da a leitura de antes (fita, cadeia de erro,
            deduplicacao por lote, ajuda); `dia` traz nas duas fontes as mesmas chaves `giros_por_tool_e_classe`,
            `giros_por_classe`, `giros_por_tool` e `giros_por_origem`, para conferir uma contra a outra
--por       so em `turnos` e `verbos`: em `turnos`: dia, superficie (default), cadeira, origem; em `verbos`: dia, hora, cadeira, origem
--latencia  so em `verbos`, do banco da telemetria ou, no dia de hoje e com --fonte bruto, do bruto
            com os mesmos baldes: por verbo e por verbo:ato, os baldes de dur_ms,
            `sem_duracao`, a faixa do p50 e do p90 e o tempo total estimado; --resumo ordena pelo tempo, --csv da
            uma linha por verbo:ato (#3414). O JSON e o --resumo trazem tambem cada fase da chamada, em todos os
            verbos e em cada um: quantas chamadas passaram por ela, p50, p90 e pior caso em ms, e o resto que
            nenhuma fase explica
--bytes     so em `verbos`, do banco da telemetria: por verbo e por verbo:ato, numa ordem so (o
            transporte entra marcado), giros, bytes servidos, %, p50 e p90, podados e cortados; --resumo ordena
            pelos servidos, --csv da uma linha por verbo:ato. Byte nao e token (#3751)
--origem    so com --bytes: cadeira ou agente (a chave origem do giro)

exit: 0 ok · 1 so em investigar: nenhuma linha casa · 2 uso invalido, dia sem registro no disco ou, em investigar,
      card que nao e de incidente · 3 o banco da telemetria, o rastreador ou o rastro da leitura nao respondeu
""")
    return codigo


def _emitir_recusa_uso(
    oque: str,
    correcoes: list[str],
    *, 
    ato: str = "",
    codigo_recusa: str = "forma-invalida",
    fatos: dict[str, str] | None = None,
) -> int:
    ato_cand = ato or _ATO_ATUAL
    if not ato_cand:
        partes = str(oque).split()
        cand = partes[1].rstrip(":") if len(partes) > 1 and partes[0].rstrip(":") == VERBO else ""
        ato_cand = cand if cand in ATOS else ""
    ato_ref = ato_cand or ATOS[0]
    rec = construir_recusa_uso(
        VERBO_AJUDA,
        ATO_AJUDA,
        DetalheRecusaUso(
            codigo=codigo_recusa,
            onde=f"ops ler telemetria {ato_ref}",
            recebido=str(oque),
            cura="; ".join(str(c) for c in correcoes) if correcoes else str(oque),
            proximo="ops ler --help",
            fatos=dict(fatos) if fatos else {},
        ),
    )
    _escrever_recusa_lista([rec])
    return 2


def _erro_combinacao(oque: str, opcoes: str, motivo: str, correcoes: list[str]) -> int:
    return _emitir_recusa_uso(
        oque,
        correcoes,
        codigo_recusa="combinacao-invalida",
        fatos={"opcoes": opcoes, "motivo_conflito": motivo},
    )


def erro_gracioso(oque: str, correcoes: list[str], codigo: int, *, ato: str = "") -> int:
    """Recusa com o motivo na resposta: `codigo` 2 e o pedido que nao serve, e 3, a parte da casa que nao respondeu."""
    fatos = {"motivo": _investigar.motivo_da_recusa(oque, correcoes)}
    if codigo == 2:
        return _emitir_recusa_uso(oque, correcoes, ato=ato, codigo_recusa="recorte-recusado", fatos=fatos)
    return _escrever_recusa(_RecusaDoVerbo(saida=codigo, codigo="dependencia-sem-resposta",
                                           onde=f"ops ler telemetria {ato or _ATO_ATUAL}", recebido=oque, fatos=fatos),
                            verbo=VERBO_AJUDA, ato=ATO_AJUDA)


def texto(ato, r):
    """Sumario legivel. Deriva do MESMO dicionario que sai em JSON — nao existe numero
    aqui que a rota de maquina nao sirva."""
    linhas = [f"== metrica {ato} — {r['dia']} · fonte: bruto =="]
    if ato == "dia":
        t = r["total"]
        linhas.append(f"{t['giros']} giros · {t['erros']} erros · {t['ajuda']} ajuda (fora do erro) · "
                      f"{t['help']} help · {t['lotes']} lotes · {t['fitas']} fitas")
        linhas.append("")
        linhas.append("giros por fita (top 10):")
        for k, v in list(r["giros_por_fita"].items())[:10]:
            linhas.append(f"  {v:5d}  {k}")
        linhas.append("")
        linhas.append("erros por verbo:")
        for t_, d in sorted(r["erros_por_verbo"].items(), key=lambda kv: -kv[1]["total"]):
            atos = " ".join(f"{a}={n}" for a, n in d["por_ato"].items())
            linhas.append(f"  {d['total']:5d}  {t_}  ({atos})")
        pc = r["profundidade_de_cadeia"]
        linhas.append("")
        linhas.append(f"cadeia de erro: {pc['cadeias']} cadeias, maior profundidade {pc['maior']}")
        for c in pc["onde"]:
            linhas.append(f"  {c['tool']} [{' → '.join(str(a) for a in c['atos'])}] "
                          f"· {c['cadeira']} · acerto no giro {c['acerto_no_giro']} · {c['ts_acerto']}")
        linhas.append("")
        linhas.append("giros de help por verbo:")
        for k, v in r["giros_de_help"].items():
            linhas.append(f"  {v:5d}  {k}")
        linhas.append("")
        linhas.append("giros por via: " + " · ".join(f"{k}={v}" for k, v in r["giros_por_via"].items()))
    elif ato == "tateio":
        t = r["total"]
        linhas.append(f"{t['giros']} giros · {t['erros']} erros ({t['taxa_erro']:.1%}) · "
                      f"gramatica {r['gramatica']['total']} ({t['fracao_gramatica']:.0%} "
                      f"dos erros) · execucao {r['execucao']['total']} · "
                      f"ajuda {t['ajuda']} (fora do erro)")
        linhas.append("")
        linhas.append("(1) gramatica — por verbo:")
        for k, v in list(r["gramatica"]["por_verbo"].items())[:10]:
            linhas.append(f"  {v:5d}  {k}")
        linhas.append("gramatica — por cadeira:")
        for k, v in list(r["gramatica"]["por_cadeira"].items())[:10]:
            linhas.append(f"  {v:5d}  {k}")
        linhas.append("gramatica — giros gastos antes do acerto (top 5):")
        for x in r["gramatica"]["gasto_ate_acerto"][:5]:
            linhas.append(f"  {x['giros_de_gramatica']:3d}  {(x['tool'] or '-'):12s} "
                          f"{(x['cadeira'] or '-'):20s} acertou em '{x['acertou_em']}'")
        lt = r["leitura"]
        linhas.append("")
        linhas.append(f"(2) leitura — {lt['sem_leitura_da_casa']} de "
                      f"{lt['sessoes_tecnicas']} sessoes tecnicas sem motor/acervo:")
        for x in lt["onde"][:8]:
            linhas.append(f"  {x['giros_de_codigo']:4d} giros de codigo  "
                          f"{(x['cadeira'] or '-'):20s} {x['ordem_id']}")
        c = r["custo"]
        linhas.append("")
        linhas.append(f"custo — {c['bytes_servidos']/1024:.0f} KB servidos em "
                      f"{c['giros_com_medida']} giros medidos ({c['cobertura']:.0%} de "
                      f"cobertura) · {c['bytes_por_giro']} B/giro · "
                      f"{c['bytes_em_giro_que_falhou']/1024:.0f} KB em giro que falhou")
        for k, v in list(c["por_verbo"].items())[:6]:
            linhas.append(f"  {v/1024:8.0f} KB  {k}")
        linhas.append("")
        linhas.append("erros de execucao (nao sao tateio de forma):")
        for k, v in list(r["execucao"]["por_verbo"].items())[:8]:
            linhas.append(f"  {v:5d}  {k}")
    elif ato == "ate-acerto":
        s = r["resumo"]
        linhas.append(f"{s['pares_com_acerto']} pares com acerto · maior {s['maior']} · "
                      f"mediana {s['mediana']} · media {s['media']}")
        for x in r["ate_acerto"][:20]:
            linhas.append(f"  {x['giros_ate_acerto']:3d} giros  {(x['tool'] or '-'):12s} "
                          f"{(x['cadeira'] or '-'):10s} {x['ts_acerto']}  "
                          f"[{' → '.join(str(a) for a in x['atos'])}]")
    else:
        conta = defaultdict(int)
        for e in r["eventos"]:
            conta[e["tipo"]] += 1
        for k in TIPOS:
            linhas.append(f"  {conta[k]:6d}  {k}")
        if r.get("argumentos"):
            linhas.append(f"argumentos: {r['argumentos']}")
    if r.get("linhas_ilegiveis"):
        linhas.append(f"({r['linhas_ilegiveis']} linhas ilegiveis: disco ou escrita interrompida)")
    return linhas


def _da_particao(ato, args, dias, rotulo, dia, hoje):
    """`dia`, `verbos` e `turnos` pelo banco da telemetria. Dia sem carga sai `ausente` com o motivo e exit 0: e uma
    resposta inteira (a cobertura diz por que), nao uma falha. O banco fora do ar e exit 3, com o caminho do bruto."""
    if ato == "turnos":
        por = [x.strip() for x in args.por.split(",") if x.strip()] or ["superficie"]
        fora = [x for x in por if x not in particao.POR_TURNOS]
        if fora:
            return erro_gracioso(f"{VERBO} turnos: --por {','.join(fora)} desconhecido",
                                 [f"as chaves: {', '.join(particao.POR_TURNOS)}"], 2)
    elif ato == "verbos" and args.por:
        por = [x.strip() for x in args.por.split(",") if x.strip()]
        fora = [x for x in por if x not in particao.POR_VERBOS]
        if fora:
            return erro_gracioso(f"{VERBO} verbos: --por {','.join(fora)} desconhecido",
                                 [f"as chaves: {', '.join(particao.POR_VERBOS)}"], 2)
    else:
        por = None
    from conversas.banco import abrir_banco  # aqui, e nao no topo: traz o driver, de que o bruto nao precisa
    try:
        with abrir_banco(telemetria_porta.carregar_config()) as banco:
            if ato == "dia":
                r = particao.dia_da_particao(banco, dia, hoje, _bruto_ausente, args.cadeira or None)
                texto_ = particao.dia_texto
            elif ato == "verbos":
                r = particao.verbos_da_particao(banco, dias, rotulo, hoje, _bruto_ausente, TRANSPORTE,
                                                args.cadeira or None, latencia=args.latencia, bytes_=args.bytes,
                                                origem=args.origem or None, por=por)
                texto_ = (particao.latencia_texto if args.latencia else
                          particao.bytes_texto if args.bytes else particao.verbos_texto)
            else:
                r = particao.turnos_da_particao(banco, dias, rotulo, hoje, _bruto_ausente, por)
                texto_ = particao.turnos_texto
    except telemetria_porta.Falha as f:
        caminho = (f"o bruto responde enquanto o dia estiver no disco: {VERBO} {ato} ... --fonte bruto"
                   if ato != "turnos" else "a medida de turnos so existe no banco da telemetria")
        return erro_gracioso(f"{VERBO} {ato}: o banco da telemetria não respondeu: {f}", [caminho], 3)
    if ato == "verbos" and args.csv:
        csv_ = (particao.latencia_csv if args.latencia and "latencia" in r else
                particao.bytes_csv if args.bytes and "bytes" in r else particao.verbos_csv)
        for linha in csv_(r):
            print(linha)
    elif args.resumo:
        for linha in texto_(r):
            print(linha)
    else:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


def main(argv):
    global _ATO_ATUAL  # noqa: PLW0603
    _ATO_ATUAL = ""
    if not argv[1:] or any(tok in AJUDA for tok in argv[1:]):
        rc_ajuda = atender_ajuda_se_pedida(VERBO_AJUDA, [ATO_AJUDA, "--help"])
        if rc_ajuda is not None:
            return rc_ajuda
    ato = argv[1]
    if ato not in ATOS:
        return erro_gracioso(
            f"ops ler telemetria: recorte desconhecido '{ato}'",
            [f"use um dos recortes: {', '.join(ATOS)}"],
            2,
            ato=ato,
        )
    _ATO_ATUAL = ato

    if ato in ("fitas", "documentos"):
        from _metrica.fitas import main as fitas_main
        return fitas_main(ato, argv[2:])

    # `abertura` tem args proprios (`<cadeira>`, `--tudo`, `--json`, `--chapeu`), nao
    # os de `metrica` (`<dia>`, `--desde`, `--cadeira`...) — despacha ANTES do argparse
    # comum, como `bin/sessao` faz com `longjob`, senao o parser abaixo tomaria
    # `--tudo`/`--json` por lixo ou `<cadeira>` por `<dia>`. Saida propria (herdada de
    # abertura: default texto, `--json` pede maquina — o INVERSO do resto de
    # metrica), por isso nao passa por `texto()` nem pelo bloco `r`/`--resumo` abaixo.
    if ato == "abertura":
        try:
            return _abertura_main(argv[2:])
        except _abertura.RecorteRecusado as r:
            if r.opcao:
                return recusar_flag(VERBO_AJUDA, ATO_AJUDA, r.opcao, subcomando="telemetria",
                                    flags_validas_override=_abertura.OPCOES, escopo_override=_abertura.CHAMADA)
            return erro_gracioso(str(r), list(r.correcoes), 2, ato=ato)
    # `investigar` tambem tem args proprios (`<dia> --incidente <n> --classe ...`) e sai com a tabela de exit dele.
    if ato == "investigar":
        return _investigar.investigar(argv[2:])
    # `tokens` tem args proprios (`--ordem`, `--job`, `--ato`, etc.) (#4120).
    if ato == "tokens":
        return _tokens_main(argv[2:])

    p = argparse.ArgumentParser(prog=f"{VERBO} {ato}", add_help=False)
    p.add_argument("dia", nargs="?", default="")
    p.add_argument("--dia", dest="dia_flag", default="")
    p.add_argument("--cadeira", default="")
    p.add_argument("--tipo", default="")
    p.add_argument("--sessao", default="")
    p.add_argument("--azp", default="")
    p.add_argument("--limite", default="")
    p.add_argument("--cursor", default="")
    p.add_argument("--tool", default="")
    p.add_argument("--agregado", action="store_true")
    p.add_argument("--desde", default="")
    p.add_argument("--ate", default="")
    p.add_argument("--csv", action="store_true")
    p.add_argument("--fonte", default="")
    p.add_argument("--por", default="")
    p.add_argument("--resumo", action="store_true")
    p.add_argument("--json", dest="como_json", action="store_true")
    p.add_argument("--latencia", action="store_true")
    p.add_argument("--bytes", action="store_true")
    p.add_argument("--origem", default="")
    p.add_argument("-h", "--help", "--ajuda", dest="ajuda", action="store_true")
    args, _sobra = p.parse_known_args(argv[2:])
    if args.ajuda:
        return atender_ajuda_se_pedida(VERBO_AJUDA, [ATO_AJUDA, "--help"]) or 0
    if _sobra:
        extra = _sobra[0]
        if extra.startswith("-"):
            flags_recorte = sorted(
                {
                    opt
                    for acao in p._actions
                    for opt in acao.option_strings
                    if opt.startswith("--") and opt not in ("--help", "--ajuda")
                }
            )
            return recusar_flag(
                VERBO_AJUDA,
                ATO_AJUDA,
                extra,
                subcomando="telemetria",
                flags_validas_override=flags_recorte,
                escopo_override=f"{VERBO_AJUDA} {ATO_AJUDA} telemetria {ato}",
            )
        return erro_gracioso(f"{VERBO} {ato}: argumento extra '{extra}'", ["ops ler --help"], 2, ato=ato)
    if args.como_json and (args.resumo or args.csv):
        return erro_gracioso(
            f"{VERBO} {ato}: --json não combina com --resumo ou --csv",
            [f"use apenas --json (ou nenhum deles, que já sai em JSON) em {VERBO} {ato}"],
            2,
            ato=ato,
        )

    # Data LOCAL, e nao UTC: o nome do arquivo do dia e escrito pelo lib/oplog com a data
    # local do host (`oplog.emitir`, `caminho_do_dia`).
    # Ler em UTC erraria o arquivo nas tres primeiras horas de cada dia.
    # `turnos` sem dia le ONTEM: o dia de hoje esta aberto e o banco so o recebe inteiro depois da meia-noite.
    padrao = ((_hoje() - timedelta(1)) if ato == "turnos" else datetime.now().astimezone().date()).isoformat()
    dia = args.dia_flag or args.dia or padrao
    try:
        date.fromisoformat(dia)
    except ValueError:
        return erro_gracioso(f"{VERBO}: dia invalido '{dia}'",
                             ["o formato e AAAA-MM-DD",
                              f"sem <dia>, {VERBO} le hoje"], 2)
    if args.tipo and args.tipo not in TIPOS:
        return erro_gracioso(f"{VERBO}: tipo desconhecido '{args.tipo}'",
                             [f"os tipos: {', '.join(TIPOS)}"], 2)
    fonte_pedida = _normaliza_fonte(args.fonte)
    if fonte_pedida is False:
        return erro_gracioso(f"{VERBO}: fonte desconhecida '{args.fonte}'",
                             ["as fontes: particao, bruto", f"sem --fonte, {VERBO} escolhe pelo dia"], 2)
    if fonte_pedida == "particao" and ato in ATOS_DO_BRUTO:
        return erro_gracioso(
            f"{VERBO} {ato}: --fonte particao nao vale em `{ato}`",
            [f"`{ato}` le argumento, erro ou a ordem das chamadas",
             f"ele segue no bruto: {VERBO} {ato} (a saida diz `fonte: bruto`)"], 2)
    if ato == "turnos" and fonte_pedida == "bruto":
        return erro_gracioso(
            f"{VERBO} turnos: --fonte bruto nao vale em `turnos`",
            ["a medida de turnos so existe no banco da telemetria",
             f"para o dia de hoje, ainda aberto: {VERBO} eventos --sessao <prefixo>"], 2)
    if args.latencia and ato != "verbos":
        return _erro_combinacao(
            f"{VERBO} {ato}: --latencia so vale em `verbos`",
            f"{ato} --latencia",
            "--latencia vale apenas no recorte verbos",
            [f"{VERBO} verbos --latencia --resumo"],
        )
    if args.bytes and ato != "verbos":
        return _erro_combinacao(
            f"{VERBO} {ato}: --bytes so vale em `verbos`",
            f"{ato} --bytes",
            "--bytes vale apenas no recorte verbos",
            [f"{VERBO} verbos --desde AAAA-MM-DD --ate AAAA-MM-DD --bytes --resumo"],
        )
    if args.bytes and fonte_pedida == "bruto":
        return _erro_combinacao(
            f"{VERBO} verbos: --bytes le a particao (D5.7), nao o bruto",
            "--bytes --fonte bruto",
            "--bytes lê apenas dias fechados na partição",
            ["tire --fonte bruto; a janela tem de ter dia fechado (o dia aberto so o bruto tem)"],
        )
    if args.bytes and args.latencia:
        return _erro_combinacao(
            f"{VERBO} verbos: --bytes e --latencia sao medidas diferentes; uma por chamada",
            "--bytes --latencia",
            "são medidas diferentes; envie apenas uma por chamada",
            [f"{VERBO} verbos ... --bytes  ou  {VERBO} verbos ... --latencia"],
        )
    if args.origem and not args.bytes:
        return _erro_combinacao(
            f"{VERBO} {ato}: --origem so vale com --bytes",
            "--origem",
            "--origem vale apenas junto com --bytes",
            [f"{VERBO} verbos --desde AAAA-MM-DD --ate AAAA-MM-DD --bytes --origem cadeira"],
        )
    if args.por and ato not in ("turnos", "verbos"):
        return _erro_combinacao(
            f"{VERBO} {ato}: --por so vale em `turnos` e `verbos`",
            f"{ato} --por",
            "--por vale apenas em turnos e verbos",
            [f"{VERBO} turnos [<dia>] --por dia,superficie,cadeira,origem",
             f"{VERBO} verbos [<dia>] --por dia,hora,cadeira,origem"],
        )
    if args.por and ato == "verbos" and fonte_pedida == "bruto":
        return _erro_combinacao(
            f"{VERBO} verbos: --por le a particao (D5.7), nao o bruto",
            "--por --fonte bruto",
            "--por lê apenas dias fechados na partição",
            ["tire --fonte bruto; a janela tem de ter dia fechado (o dia aberto so o bruto tem)"],
        )
    if ato == "turnos" and (args.cadeira or args.sessao or args.azp or args.tipo):
        return erro_gracioso(
            f"{VERBO} turnos: --cadeira, --sessao, --azp e --tipo nao filtram `turnos`",
            [f"para ver por cadeira: {VERBO} turnos --por cadeira"], 2)
    if (args.sessao or args.azp) and ato == "comportamento":
        return erro_gracioso(f"{VERBO} {ato}: --sessao/--azp nao valem em `{ato}`",
                             ["comportamento mede a cadeira em varios dias, nao uma sessao",
                              f"para ler uma sessao: {VERBO} eventos AAAA-MM-DD --sessao <prefixo>"], 2)
    # `--limite N`: teto de eventos devolvidos por `eventos`, aplicado DEPOIS de todos os
    # filtros. Sem ele nao ha teto no verbo (o corte de 50 KB e da porta, calado).
    limite = None
    if args.limite != "":
        if ato != "eventos":
            return erro_gracioso(f"{VERBO} {ato}: --limite so vale em `eventos`",
                                 [f"o teto de eventos: {VERBO} eventos AAAA-MM-DD --limite N"], 2)
        try:
            limite = int(args.limite)
            if limite < 1:
                raise ValueError
        except ValueError:
            return erro_gracioso(f"{VERBO}: --limite invalido '{args.limite}'",
                                 ["--limite e um inteiro maior que zero"], 2)
    if args.cursor != "" and ato != "eventos":
        return erro_gracioso(f"{VERBO} {ato}: --cursor so vale em `eventos`",
                             [f"a paginacao por cursor: {VERBO} eventos AAAA-MM-DD --cursor <token>"], 2)

    if ato == "comportamento":
        # Sem <dia>, a janela e ONTEM: o timer roda de madrugada e o dia corrente esta
        # pela metade. A base sao os BASE_DIAS anteriores a janela.
        # Com --desde, a janela vira VARIOS dias (desde..ate, ate default ontem): o timer
        # roda duas vezes por semana (dono, 26/09) e a janela cobre tudo desde a coleta
        # anterior. A base continua sendo os BASE_DIAS anteriores ao inicio da janela.
        # A taxa e por fita, entao janela de 4 dias contra base de 7 compara o mesmo.
        ontem = datetime.now().astimezone().date() - timedelta(1)
        try:
            if args.desde:
                d0 = date.fromisoformat(args.desde)
                d1 = date.fromisoformat(args.ate) if args.ate else ontem
            else:
                d0 = d1 = date.fromisoformat(args.dia_flag or args.dia) \
                    if (args.dia_flag or args.dia) else ontem
        except ValueError:
            return erro_gracioso(f"{VERBO}: --desde/--ate invalido",
                                 ["o formato e AAAA-MM-DD"], 2)
        if d1 < d0:
            return erro_gracioso(f"{VERBO} comportamento: --desde {d0} depois de --ate {d1}",
                                 ["a janela termina em --ate (default ontem)"], 2)
        dias_janela = [(d0 + timedelta(n)).isoformat() for n in range((d1 - d0).days + 1)]
        dj = d0
        dias_base = [(dj - timedelta(n)).isoformat() for n in range(BASE_DIAS, 0, -1)]
        fonte = FonteJsonl()
        sem_log = []

        def _carrega(dias_):
            gs, cs = [], []
            for d in dias_:
                try:
                    g, _p, c = classifica(fonte, d)
                except FonteAusente:
                    sem_log.append(d)
                    continue
                gs.extend(g)
                cs.extend(c)
            return sinais_por_cadeira(gs, cs)

        janela = _carrega(dias_janela)
        base = _carrega(dias_base)
        if not janela and not base:
            return erro_gracioso(f"{VERBO}: não há registro da porta no disco na janela nem na base",
                                 ["o arquivo do dia fica 35 dias no disco"], 2)
        rotulo_janela = dias_janela[0] if len(dias_janela) == 1 \
            else f"{dias_janela[0]}..{dias_janela[-1]}"
        r = comportamento(janela, base, rotulo_janela, dias_base, sem_log)
        if args.resumo:
            for linha in comportamento_texto(r):
                print(linha)
        else:
            print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0

    # Janela de dias: so `verbos` agrega entre dias (acerto/cadeia/ate-acerto sao
    # intra-dia por construcao: o par (ordem_id, tool) nao atravessa a meia-noite).
    dias = [dia]
    if args.desde or args.ate:
        if ato not in ("verbos", "turnos"):
            return erro_gracioso(f"{VERBO} {ato}: --desde/--ate so valem em `verbos` e `turnos`",
                                 [f"um dia: {VERBO} {ato} AAAA-MM-DD"], 2)
        try:
            d0 = date.fromisoformat(args.desde or args.ate)
            d1 = date.fromisoformat(args.ate or dia)
        except ValueError:
            return erro_gracioso(f"{VERBO}: --desde/--ate invalido",
                                 ["o formato e AAAA-MM-DD"], 2)
        if d1 < d0:
            d0, d1 = d1, d0
        dias = [(d0 + timedelta(n)).isoformat() for n in range((d1 - d0).days + 1)]
    rotulo = dias[0] if len(dias) == 1 else f"{dias[0]}..{dias[-1]}"

    # A FONTE (#3353). `turnos` e sempre da particao. `dia` e `verbos` vao a particao quando ha dia fechado na
    # janela; o dia aberto (hoje) so o bruto tem, e --sessao/--azp existem so nele (a identidade nao atravessa).
    # --fonte bruto/particao decide por conta propria.
    if ato in ("dia", "verbos", "turnos"):
        hoje = _hoje()
        so_aberto = all(date.fromisoformat(d) >= hoje for d in dias)
        pede_identidade = bool(args.sessao or args.azp)
        if ato == "turnos" or fonte_pedida == "particao":
            na_particao = True
        else:
            na_particao = fonte_pedida is None and not so_aberto and not pede_identidade
        if na_particao and pede_identidade:
            return erro_gracioso(
                f"{VERBO} {ato}: --sessao/--azp nao existem na particao",
                ["a identidade do token e o sessao_id inteiro nao atravessam",
                 f"no bruto: {VERBO} {ato} ... --fonte bruto"], 2)
        if na_particao:
            return _da_particao(ato, args, dias, rotulo, dia, hoje)
        motivo_nao_particao = "pede --sessao/--azp" if pede_identidade else "so tem o dia aberto"
        if args.bytes:
            return _erro_combinacao(
                f"{VERBO} verbos: --bytes le a particao (D5.7), e a janela {rotulo} {motivo_nao_particao}",
                f"--bytes ({rotulo})",
                f"--bytes lê apenas dias fechados na partição e a janela {rotulo} {motivo_nao_particao}",
                [f"uma janela com dia fechado: {VERBO} verbos --desde AAAA-MM-DD --ate <ontem> --bytes"],
            )

    fonte = FonteJsonl()
    giros, cadeias, sem_log = [], [], []
    for d in dias:
        try:
            g, _p, c = classifica(fonte, d, args.cadeira or None,
                             args.sessao or None, args.azp or None)
        except FonteAusente as e:
            if len(dias) == 1:
                return erro_gracioso(
                    f"{VERBO} {ato}: não há registro da porta de {e.dia} no disco",
                    ["o arquivo do dia fica 35 dias no disco, e dia sem chamada não gera arquivo"], 2)
            sem_log.append(d)      # janela: dia sem log se declara, nao derruba
            continue
        giros.extend(g)
        cadeias.extend(c)
    if not giros and sem_log:
        return erro_gracioso(f"{VERBO} {ato}: não há registro da porta de {rotulo} no disco",
                             ["o arquivo do dia fica 35 dias no disco"], 2)
    par = _por_par(giros)

    if ato == "eventos":
        if args.tipo == "termo_nao_casou":
            evs = []
            for d in dias:
                if d in sem_log:
                    continue
                evs.extend(
                    termos_nao_casaram_do_dia(
                        fonte, d, args.cadeira or None, args.sessao or None, args.azp or None
                    )
                )
        else:
            evs = stream_eventos(giros, cadeias, args.tipo or None)
        evs = _filtrar_eventos_por_tool(evs, args.tool or None)
        inicio = 0
        cursor_val = (args.cursor or "").strip()
        if cursor_val:
            try:
                inicio = int(cursor_val)
                if inicio < 0:
                    raise ValueError
            except ValueError:
                achou = False
                for idx, ev in enumerate(evs):
                    if str(ev.get("evento_id") or "") == cursor_val or str(ev.get("ts") or "") == cursor_val:
                        inicio = idx + 1
                        achou = True
                        break
                if not achou:
                    return erro_gracioso(f"{VERBO}: cursor invalido '{cursor_val}'",
                                         ["o cursor deve ser o token retornado em proximo_cursor ou um indice inteiro >= 0"], 2)
        fim = (inicio + limite) if limite else len(evs)
        fatia = evs[inicio:fim]
        proximo = str(fim) if (limite and fim < len(evs)) else None
        omitidos = max(0, len(evs) - fim)
        r = {"dia": dia, "eventos": fatia,
             "casaram": len(evs), "omitidos": omitidos,
             "cursor": cursor_val if cursor_val else None,
             "proximo_cursor": proximo,
             "argumentos": _investigar.dica_de_argumentos(dia)}
    elif ato == "dia":
        r = {"dia": dia, **resumo_do_dia(giros, cadeias)}
    elif ato == "tateio":
        r = {"dia": dia, **tateio(giros, par)}
    elif ato == "verbos":
        r = {"dia": rotulo, "fonte": particao.BRUTO, "dias": dias, "dias_sem_log": sem_log, **verbos(giros)}
        if args.latencia:
            r["latencia"] = particao.latencia_do_bruto(giros, TRANSPORTE)
            if args.csv or args.resumo:
                for linha in (particao.latencia_csv(r) if args.csv else particao.latencia_texto(r)):
                    print(linha)
                return 0
        elif args.csv or args.resumo:
            for linha in (verbos_csv(r) if args.csv else verbos_texto(r)):
                print(linha)
            return 0
    elif ato == "casos":
        r = {"dia": dia, **casos(giros, args.tool or None), "argumentos": _investigar.dica_de_argumentos(dia)}
        if args.resumo or args.agregado:
            for linha in casos_texto(r, agregado=args.agregado):
                print(linha)
            return 0
    else:
        r = {"dia": dia, **ate_acerto(giros, par)}
    # Todo ato que chega aqui leu o bruto, e diz: o numero do bruto e o da particao tem o mesmo nome de chave e
    # regra de giro (particao.contas_do_bruto), para a conferencia de um dia ser a diferenca de dois JSON.
    r = {"dia": r["dia"], "fonte": particao.BRUTO, **{k: v for k, v in r.items() if k not in ("dia", "fonte")}}
    if ato == "dia":
        r.update(particao.contas_do_bruto(giros))
        r["log_bytes"] = oplog.tamanho_dia(dia, LOG_OPS)
    if ato == "eventos" and args.tool:
        r["tool"] = args.tool
    if args.cadeira:
        r["cadeira"] = args.cadeira
    if args.sessao:
        r["sessao"] = args.sessao
    if args.azp:
        r["azp"] = args.azp
    if fonte.ilegiveis:
        r["linhas_ilegiveis"] = fonte.ilegiveis   # ilegiveis, contadas pelo lib/oplog

    if args.resumo:
        for linha in texto(ato, r):
            print(linha)
    else:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
