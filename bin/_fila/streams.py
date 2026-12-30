#!/opt/platafirma/current/venv/harness/bin/python
# fila — lê e envia mensagens entre cadeiras, opera baldes declarados e grava eventos de mensagem em componente:eventos
# capacidade: mensageria
# dono: dados
# componente: verbo-fila
# use para: SEMPRE que o dono disser «mensagem», «carta», «recado», «caixa», «fila» ou «o que chegou?», ou quando não houver pedido ou o pedido já estiver atendido; ler a caixa, tratar mensagem e contestar; enviar carta, handoff, resposta ou pauta a outra cadeira; listar, ler, enviar, trocar e tratar balde declarado; registrar evento de mensagem (afirmação, negativa, decisão, contestação ou recusa com etiquetas e apoios) em componente:eventos sem passar por caixa de cadeira; NÃO dispare para comentar em card (use tarefas), operar a lousa (use expediente) ou encerrar a sessão (use expediente descansar)
# atos: status (leitura, mensagem) · ler (leitura, mensagem) · listar (leitura, trabalho) · tratar (escrita, mensagem) · enviar (escrita, mensagem) · trocar (escrita, trabalho) · tipos (leitura, mensagem) · contestar (escrita, mensagem)
# forma: status,tipos,listar=lista · ler=texto · tratar=lista · enviar,trocar,contestar=objeto
# rotulo: contestar=Contestar o indicador
# volta: contestar=nao
# cauda: nao
# classe: B
# consome: valkey@streams (protocolo redis — sem OpenAPI), eventos-api GET /schemas/baldes*, eventos-api GET/POST /eventos/baldes/*, eventos-api POST /eventos/mensagem, ntfy POST /, ntfy GET /<topico>/json
# ambiente: FILA_REDIS_HOST[=127.0.0.1] · FILA_REDIS_PORT[=6379] · PF_CASA_RAIZ[=/opt/platafirma/current/casa] (personas em instancias/persona/*.md) · PF_CADEIRA (obrigatoria em enviar e em ler/status sem persona; porta) · PF_SESSAO (porta, so log) · EVENTOS_API_URL[=http://127.0.0.1:8111] · EVENTOS_NEGOCIO_TOKEN (ou $PLATAFIRMA_INSTANCIA/segredos/eventos/EVENTOS_NEGOCIO_TOKEN) · PLATAFIRMA_INSTANCIA[=/srv/platafirma/casa] · FILA_NOTIFICACAO_URL[=http://127.0.0.1:8112] · FILA_NOTIFICACAO_PUBLICA_URL[=https://fila.platafirma.org] · FILA_NOTIFICACAO_TOKEN (ou o segredo FILA_NOTIFICACAO_SEGREDO[=ntfy/NTFY_FILA_TOKEN] no armario de chaves) · FILA_BOTAO_TOKEN (ou o segredo FILA_BOTAO_SEGREDO[=ntfy/NTFY_BOTAO_TOKEN] no armario de chaves) · FILA_SELO_CHAVE (ou o segredo FILA_SELO_SEGREDO[=ntfy/NTFY_SELO_CHAVE] no armario de chaves) · FILA_SELO_PRAZO_S[=604800] · FILA_NOTIFICACAO_TIMEOUT_S[=2.5]
# depende: modulo redis no venv; arvore abertura/<cadeira>/persona.md (fonte de destinatario); rede ao loopback da malha
# escreve: enviar=malha,eventos.negocio · trocar=eventos.negocio · tratar=malha,eventos.negocio — XADD na caixa do destinatario, POST /eventos/mensagem (com o banco mudo, arquivo em var/eventos/guardados, que o sinal entrega) ou POST /eventos/baldes/<slug> (componente:eventos); entrega no grupo (ler quente: move o ponteiro; informativa leva XACK+XDEL, acionavel fica pendurada); XACK+XDEL (tratar); nada em status/tipos/ler frio/--penduradas
# substitui: redis-cli XADD/XREADGROUP/XRANGE na caixa; o "cola a mensagem aqui" que a conduta do dono proibe
# conforme: parcial (spec_fila §6)
#
# Substrato: componente msg do motor. Stream por caixa,
# "caixa:<persona>", com consumer group unico "cadeira" — a cadeira dona e o unico
# consumidor. Envelope inalterado: de/tipo/assunto/ref/responde + corpo auto-contido.
#
# LEITURA, PONTEIRO E ACK (decisao do dono, 03/10/2026; revoga a de 09/08)
# Tres estados, os de toda mensageria de producao (Streams, Kafka, RabbitMQ, SQS):
#   nao lida   — depois do ponteiro do grupo (last-delivered-id);
#   pendurada  — entregue e sem XACK: esta na PEL do grupo;
#   tratada    — XACK feito e entrada removida do stream por XDEL.
# `ler` e XREADGROUP ">": entrega e move o ponteiro; informativa leva XACK+XDEL
# imediato e acionavel fica pendurada ate `tratar <id>` ou `--responde`. Antes
# o ack vinha na entrega (o auto-commit do Kafka), e a carta lida pela metade
# sumia sem ninguem ter tratado; por isso o `descansar` relia os 7 dias inteiros.
# `--penduradas` le PEL + nao lidas, sem mover nada — o equivalente da reentrega
# do que nao teve ack (XAUTOCLAIM, visibility timeout). O `descansar` nao le mais a caixa.
#
# `--tudo` e `--desde` sao leitura FRIA (XRANGE): nao movem o ponteiro, entao
# reler historico nunca queima carta nova.
#
# RETENCAO: carta tratada sai da malha no tratamento (XACK+XDEL). Cartas nao
# tratadas (novas ou penduradas) tem teto de 7 dias por idade via XTRIM MINID no
# timer do motor (que tambem varre eventuais tratadas orfas fora da PEL). O que
# tem permanencia vira evento em componente:eventos, card, commit ou documento.
import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

try:
    import redis
except ImportError:
    sys.exit("erro: modulo 'redis' nao instalado neste venv (uv pip install redis)")

# Fonte UNICA de quem e destinatario valido: a ARVORE VIVA `abertura/<cadeira>/`
# (estado vivo). O ledger de
# vinculo e HISTORICO append-only, para consulta — NENHUM codigo vivo o le para
# resolver identidade: o slug antigo com prefixo
# do ledger resolvia como vigente. Antes um roster mantido a mao divergia da fonte
# (faltavam engenharia e politicas-publicas), caixa fantasma (#2431); a arvore nao
# diverge porque e a propria morada da persona. Le-se a MORADA PUBLICADA da instancia
# nunca a arvore de um clone.
sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))), "lib"))
from cliente_io.recusa import Recusa, escrever as _escrever_recusa  # noqa: E402
from fila_tipos import TIPOS_INFORMATIVOS, TIPOS_VALIDOS  # noqa: E402
from raizes import release  # noqa: E402


def _sair_recusa(
    saida: int,
    codigo: str,
    onde: str,
    recebido: str = "",
    *,
    ato: str = "",
    fatos: dict | None = None,
    efeito: str = "nenhum",
    falha_crua: dict | None = None,
) -> None:
    rc = _escrever_recusa(
        Recusa(
            saida=saida,
            codigo=codigo,
            onde=onde,
            recebido=recebido,
            fatos=fatos or {},
            efeito=efeito,
            falha_crua=falha_crua,
        ),
        verbo="fila",
        ato=ato,
    )
    sys.exit(rc)

ABERTURA = os.path.join(
    os.environ.get("PF_CASA_RAIZ") or str(release() / "casa"),
    "instancias", "persona")
# Participantes (DMZ): teriam caixa na malha sem ser cadeira. Lista vazia hoje.
PERSONAS_PARTICIPANTES: tuple = ()
# O dono (ente:dono) nao e cadeira e nao tem persona na arvore: e destinatario valido com caixa
# propria, desde que a arvore tenha cadeiras (fonte vazia nao valida ninguem). Pedido e handoff
# a ele notificam o celular (#4563).
DONO = "dono"
# Identidade de leitura automatica: processo sem sessao, sem caixa e sem mesa.
# Nao entra no roster do ledger de proposito — assim nunca e destinatario valido.
# Pode medir profundidade (status) e reler a caixa nomeada (`ler <cadeira> --tudo`); o resto e negado em so_leitura().
LEITOR = "sonda"
GRUPO = "cadeira"
# O contestar: `--ref` leva o indicador contestado e o
# corpo leva o fundamento. Sem armazenamento novo: os dois campos ja existem em toda carta.
TIPO_CONTESTACAO = "contestacao"

REDIS_HOST = os.environ.get("FILA_REDIS_HOST", "127.0.0.1")
REDIS_PORT = int(os.environ.get("FILA_REDIS_PORT", "6379"))


def r_conn():
    return redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)


def stream_key(persona: str) -> str:
    return f"caixa:{persona}"


def garante_grupo(rc, persona: str):
    """Grupo por caixa, criado no piso do stream. Idempotente."""
    try:
        rc.xgroup_create(stream_key(persona), GRUPO, id="0", mkstream=True)
    except redis.exceptions.ResponseError as e:
        if "BUSYGROUP" not in str(e):
            raise


def personas_validas():
    """Slugs vivos de destinatario (minusculo puro), da arvore de personas da casa nova
    (`casa/instancias/persona/*.md`, ou `PF_ABERTURA_DIR` quando explicitado)
    mais os participantes de PERSONAS_PARTICIPANTES.

    Arvore ausente/ilegivel devolve None — a lista ilegivel NAO e passe livre, e
    valida_persona ja a trata como recusa alta. Arvore presente mas sem nenhuma
    persona tambem devolve None pela mesma razao: fonte vazia nao valida ninguem."""
    try:
        cadeiras = set()
        for d in os.scandir(ABERTURA):
            if d.is_file() and d.name.endswith(".md"):
                cadeiras.add(d.name[:-3])
            elif d.is_dir() and os.path.isfile(os.path.join(d.path, "persona.md")):
                cadeiras.add(d.name)
    except OSError:
        return None
    # toda cadeira com persona.md na arvore viva e destinatario/emissor pleno
    # (dono, 03/09/2026: cadeiras flat, sem diferenca de head — a fabrica manda e
    # recebe como as demais). Participantes externos entram por PERSONAS_PARTICIPANTES.
    if not cadeiras:
        return None
    return cadeiras | set(PERSONAS_PARTICIPANTES) | {DONO}


def _json_mode(args) -> bool:
    """status e ler ganharam --json — os demais nem tem o atributo. O tela do
    harness le saida de verbo, e verbo que so imprime pra humano e lacuna a
    fechar (spec_plano-de-controle-harness §7.2)."""
    return getattr(args, "verbo", None) in ("status", "ler") and bool(getattr(args, "json", False))


def _falha_json(msg: str, code: int):
    """Regra dura do --json: falha e {'erro': ...} em stdout, nunca stdout vazio
    nem mensagem solta em stderr. Exit code preservado pelo chamador."""
    print(json.dumps({"erro": msg}, ensure_ascii=False))
    sys.exit(code)


def canoniza_persona(p: str):
    """Devolve o slug vivo (minusculo puro) do roster, ou None.

    Resolve duas fossilizacoes de digitacao contra o roster vivo (`personas_validas`,
    da arvore `abertura/`):
    - case: "TI"/"Ti" -> "ti" (divergencia de caixa nao vira caixa nova);
    - prefixo legado na ENTRADA descartado para o slug puro. O prefixo ainda em transito
      (formas antigas guardadas por ai) e descartado; nunca e produzido de volta.
      O slug puro e a forma que as cadeiras e os verbos passam (minuta --convoca,
      fila enviar).

    Match e sempre contra o roster (nunca inventa nome): so retorna valor que esta
    em personas_validas().
    """
    validas = personas_validas()
    if not validas:
        return None
    if p in validas:
        return p
    baixo = p.lower()
    for pref in ("claudinho-", "claudinha-"):
        if baixo.startswith(pref):
            baixo = baixo[len(pref):]
            break
    for v in validas:
        if v.lower() == baixo:
            return v
    return None


def valida_persona(p: str, json_mode: bool = False):
    validas = personas_validas()
    # Lista ilegivel NAO e passe livre. Antes, fonte ausente devolvia None e esta
    # funcao retornava calada: dentro de container HOME nao e /home/claudinho, o
    # ledger nao era alcancado, e a validacao ficava DESLIGADA — destinatario com
    # erro de digitacao virava caixa nova, com o remetente vendo sucesso.
    if validas is None:
        _sair_recusa(3, "lista-personas-indisponivel", "fila", ABERTURA)
    if canoniza_persona(p):
        return
    _sair_recusa(1, "destinatario-inexistente", "fila", p, fatos={"destinatario": p})


def resolve_eu(args) -> str:
    """Identidade lida, nunca resolvida.

    A porta resolve `sessao:{id}` e injeta `PF_CADEIRA`; o verbo nunca lê Valkey
    nem arquivos de sessão para descobrir a cadeira.
    """
    eu = (
        getattr(args, "eu", None)
        or os.environ.get("PF_CADEIRA", "")
        or os.environ.get("PLATAFIRMA_CADEIRA", "")
    ).strip()
    if not eu:
        sid = (
            getattr(args, "sessao_id", None)
            or os.environ.get("PF_SESSAO", "")
            or os.environ.get("PLATAFIRMA_SESSAO_ID", "")
            or os.environ.get("PF_SESSAO_ID", "")
        ).strip()
        if sid and sid != "-":
            msg = (
                f"PF_CADEIRA ausente na sessão {sid}: "
                "reabra com monta_sessao(cadeira=<slug>) ou passe --eu <cadeira>"
            )
        else:
            msg = "sem cadeira na sessão (PF_CADEIRA ausente): abra com monta_sessao(cadeira=<slug>) ou passe --eu <cadeira>"
        if _json_mode(args):
            _falha_json(msg, 3)
        sys.stderr.write(f"erro: {msg}\n")
        sys.exit(3)
    # Case/prefixo fossil na entrada (PF_CADEIRA legado, --eu digitado) -> slug puro.
    canon = canoniza_persona(eu)
    return canon if canon else eu


def _tem_cadeira(args: argparse.Namespace) -> bool:
    """Diz se a chamada traz cadeira, por `--eu` ou pela sessao da porta."""
    return bool(
        (
            getattr(args, "eu", None)
            or os.environ.get("PF_CADEIRA", "")
            or os.environ.get("PLATAFIRMA_CADEIRA", "")
        ).strip()
    )


def _resolver_identidade_status(args: argparse.Namespace) -> str:
    """Resolve identidade para `fila status`, liberando face (`PF_SUJEITO`) com alvo explícito."""
    if _tem_cadeira(args):
        return resolve_eu(args)
    if os.environ.get("PF_SUJEITO", "").strip():
        if getattr(args, "todas", False) or getattr(args, "persona", None):
            return LEITOR
        msg = (
            "fila status em sessão de face (PF_SUJEITO sem PF_CADEIRA) exige "
            "<persona> ou --todas"
        )
        if _json_mode(args):
            _falha_json(msg, 3)
        sys.stderr.write(f"erro: {msg}\n")
        sys.exit(3)
    return resolve_eu(args)


def _rele_caixa_nomeada(args: argparse.Namespace) -> bool:
    """Diz se a chamada e `ler <cadeira> --tudo`, a leitura que deixa a caixa como estava.

    `--penduradas` fica fora porque reconcilia a caixa (XACK+XDEL), e o `ler` sem recorte
    move o ponteiro e apaga a carta informativa. Um msgid no lugar da cadeira nao nomeia caixa.
    """
    if args.verbo != "ler" or not args.tudo or not args.persona or _eh_msgid(args.persona):
        return False
    return not (args.penduradas or args.desde or args.enviadas or args.todas or args.msgid)


def _resolver_identidade_ler(args: argparse.Namespace) -> str:
    """Resolve identidade para `fila ler`: a face (`PF_SUJEITO` sem cadeira) so rele a caixa que nomeia."""
    if not _tem_cadeira(args) and os.environ.get("PF_SUJEITO", "").strip() and _rele_caixa_nomeada(args):
        return LEITOR
    return resolve_eu(args)


def so_leitura(eu: str, args: argparse.Namespace) -> None:
    """LEITOR mede profundidade e rele a caixa nomeada. Outra leitura pode consumir (XACK) e
    enviar escreve: os dois movem estado, e leitura automatica nao move estado de ninguem."""
    if eu == LEITOR and args.verbo != "status" and not _rele_caixa_nomeada(args):
        _sair_recusa(4, "nao-autorizado", f"fila {args.verbo}", eu, ato=args.verbo)


RETENCAO_INDICE_SEG = 8 * 86400


def gerar_msgid(de: str, existentes, rc=None) -> str:
    """`<carimbo>-<remetente>`, único por carta (#2856 linha 79): não repete o que já está na caixa do
    destino (`existentes`) nem, com `rc`, o que a mesma remetente mandou a outra caixa no mesmo
    segundo: a reserva `SET NX` vale em todas as caixas e expira com a janela fria (8 dias)."""
    from datetime import timedelta, timezone
    agora = datetime.now(timezone.utc).astimezone()
    seg = 0
    while True:
        candidato = (agora + timedelta(seconds=seg)).strftime("%Y%m%dT%H%M%S") + f"-{de}"
        if candidato not in existentes and (
                rc is None or rc.set(f"msgid:{candidato}", "1", nx=True, ex=RETENCAO_INDICE_SEG)):
            return candidato
        seg += 1


def _registra_msgid(
    rc,
    msgid: str,
    caixa: str,
    tecnico: str,
    de: str,
    *,
    tipo: str = "",
    assunto: str = "",
):
    """Ponteiro O(1) em `msgid:<id>` + indice `enviadas:<de>` (TTL 8d)."""
    if hasattr(rc, "set"):
        dados = {"caixa": caixa, "tecnico": tecnico, "de": de}
        if tipo:
            dados["tipo"] = tipo
        if assunto:
            dados["assunto"] = assunto
        meta = json.dumps(dados, ensure_ascii=False)
        rc.set(f"msgid:{msgid}", meta, ex=RETENCAO_INDICE_SEG)
    if hasattr(rc, "zadd"):
        agora = time.time()
        chave_env = f"enviadas:{de}"
        rc.zadd(chave_env, {msgid: agora})
        if hasattr(rc, "zremrangebyscore"):
            rc.zremrangebyscore(chave_env, "-inf", agora - RETENCAO_INDICE_SEG)
        if hasattr(rc, "expire"):
            rc.expire(chave_env, RETENCAO_INDICE_SEG)


def _ler_meta_msgid(rc, msgid: str):
    if not hasattr(rc, "get"):
        return None
    bruto = rc.get(f"msgid:{msgid}")
    if isinstance(bruto, str) and bruto.startswith("{"):
        try:
            meta = json.loads(bruto)
            if isinstance(meta, dict) and meta.get("caixa") and meta.get("tecnico"):
                return meta
        except json.JSONDecodeError:
            pass
    return None


def _achar_na_malha(rc, msgid: str, caixas_fallback=None):
    """Resolve `msgid` para `(caixa, tecnico, carta)` via ponteiro `msgid:<id>` ou fallback."""
    meta = _ler_meta_msgid(rc, msgid)
    if meta:
        caixa = meta["caixa"]
        tecnico = meta["tecnico"]
        entradas = rc.xrange(stream_key(caixa), min=tecnico, max=tecnico)
        for t, plano in entradas:
            return caixa, t, _campos(plano, t)
        return None
    for caixa in (caixas_fallback or ()):
        for t, plano in rc.xrange(stream_key(caixa), min="-", max="+"):
            if plano.get("id", t) == msgid:
                return caixa, t, _campos(plano, t)
    return None


def _pre_tratadas(rc, persona: str) -> set:
    if not hasattr(rc, "smembers"):
        return set()
    return set(rc.smembers(f"tratadas:{persona}") or ())


def _chave_tratadas_meta(persona: str) -> str:
    return f"tratadas:meta:{canoniza_persona(persona) or persona}"


def _caixa_da_chave_stream(chave: str) -> str:
    return chave[6:] if chave.startswith("caixa:") else chave


def _registra_tratada_meta(
    rc,
    caixa: str,
    msgid: str,
    *,
    tecnico: str = "",
    de: str = "",
    tipo: str = "",
    assunto: str = "",
    motivo: str = "tratada",
) -> None:
    """Guarda cabecalho leve (sem corpo) de carta ja tratada por 8 dias."""
    if not caixa or not msgid:
        return
    caixa_c = canoniza_persona(caixa) or caixa
    meta = _ler_meta_msgid(rc, msgid) or {}
    de_final = de or meta.get("de", "")
    tipo_final = tipo or meta.get("tipo", "")
    assunto_final = assunto or meta.get("assunto", "")
    tecnico_final = meta.get("tecnico") or tecnico
    if hasattr(rc, "set"):
        atualizado = {
            "caixa": caixa_c,
            "tecnico": tecnico_final,
            "de": de_final,
            "tipo": tipo_final,
            "assunto": assunto_final,
            "tratada": True,
            "motivo": motivo,
        }
        rc.set(f"msgid:{msgid}", json.dumps(atualizado, ensure_ascii=False), ex=RETENCAO_INDICE_SEG)
    if hasattr(rc, "hset"):
        chave_meta = _chave_tratadas_meta(caixa_c)
        resumo = {
            "msgid": msgid,
            "de": de_final,
            "tipo": tipo_final,
            "assunto": assunto_final,
            "motivo": motivo,
        }
        rc.hset(chave_meta, msgid, json.dumps(resumo, ensure_ascii=False))
        if hasattr(rc, "expire"):
            rc.expire(chave_meta, RETENCAO_INDICE_SEG)


def _texto_ja_tratada(info: dict) -> str:
    tipo = (info.get("tipo") or "").strip().lower()
    motivo = (info.get("motivo") or "").strip()
    if tipo and (motivo == "informativa-na-leitura" or _eh_informativa(tipo)):
        return f"ja tratada ({tipo} sai da caixa na leitura)"
    return "ja tratada"


def _info_carta_ja_tratada(rc, persona: str, msgid: str) -> dict | None:
    persona_c = canoniza_persona(persona) or persona
    if hasattr(rc, "hget"):
        bruto = rc.hget(_chave_tratadas_meta(persona_c), msgid)
        if isinstance(bruto, str) and bruto.startswith("{"):
            try:
                dado = json.loads(bruto)
                if isinstance(dado, dict):
                    return dado
            except json.JSONDecodeError:
                pass
    meta = _ler_meta_msgid(rc, msgid)
    if meta:
        caixa_meta = canoniza_persona(meta.get("caixa", "")) or meta.get("caixa", "")
        if caixa_meta == persona_c:
            return meta
    return None


def _casa_filtro_tratada(
    mid: str,
    info: dict,
    de_c: str | None,
    tipo: str | None,
    trecho: str,
    ate: str | None,
) -> bool:
    info_de = canoniza_persona(info.get("de", "")) or info.get("de", "")
    if de_c and info_de != de_c:
        return False
    if tipo and info.get("tipo", "") != tipo:
        return False
    if trecho and trecho not in (info.get("assunto") or "").lower():
        return False
    return not (ate and mid[:15] > ate)


def _selecionar_ja_tratadas(
    rc,
    persona: str,
    de: str = None,
    tipo: str = None,
    assunto: str = None,
    ate: str = None,
) -> list[tuple[str, str]]:
    if not hasattr(rc, "hgetall"):
        return []
    bruto = rc.hgetall(_chave_tratadas_meta(persona)) or {}
    de_c = (canoniza_persona(de) or de) if de else None
    trecho = (assunto or "").lower()
    encontradas: list[tuple[str, str]] = []
    for mid, val in sorted(bruto.items()):
        idade = _idade_seg_do_msgid(mid)
        if idade is not None and idade > RETENCAO_INDICE_SEG:
            continue
        if not isinstance(val, str) or not val.startswith("{"):
            continue
        try:
            info = json.loads(val)
        except json.JSONDecodeError:
            continue
        if isinstance(info, dict) and _casa_filtro_tratada(mid, info, de_c, tipo, trecho, ate):
            encontradas.append((mid, _texto_ja_tratada(info)))
    return encontradas


def _apaga_carta(
    rc,
    chave: str,
    tecnico: str,
    *,
    de: str = "",
    msgid: str = "",
    tipo: str = "",
    assunto: str = "",
    motivo: str = "tratada",
) -> None:
    """Remove carta ja tratada do stream da malha e do indice `enviadas:<de>`."""
    _registra_tratada_meta(
        rc,
        _caixa_da_chave_stream(chave),
        msgid,
        tecnico=tecnico,
        de=de,
        tipo=tipo,
        assunto=assunto,
        motivo=motivo,
    )
    if hasattr(rc, "xdel"):
        rc.xdel(chave, tecnico)
    if de and msgid and hasattr(rc, "zrem"):
        de_canon = canoniza_persona(de) or de
        rc.zrem(f"enviadas:{de_canon}", msgid)


def _registra_resposta(rc, autor: str, msgid: str, responde: str) -> None:
    """Registra par `(autor, responde)` e elo `msgid -> responde` fora do stream para reconciliacao apos XDEL."""
    if not responde:
        return
    autor_c = canoniza_persona(autor) or autor
    if autor_c and hasattr(rc, "sadd"):
        chave_resp = f"respondidas:{autor_c}"
        rc.sadd(chave_resp, responde)
        if hasattr(rc, "expire"):
            rc.expire(chave_resp, RETENCAO_INDICE_SEG)
    if msgid and msgid != responde and hasattr(rc, "hset"):
        rc.hset("respondidas:pai", msgid, responde)
        if hasattr(rc, "expire"):
            rc.expire("respondidas:pai", RETENCAO_INDICE_SEG)


def _campos(plano: dict, tecnico: str) -> dict:
    return {
        "tecnico": tecnico,
        "msgid": plano.get("id", tecnico),
        "de": plano.get("de", ""),
        "tipo": plano.get("tipo", ""),
        "assunto": plano.get("assunto", ""),
        "ref": plano.get("ref", ""),
        "responde": plano.get("responde", ""),
        "corpo": plano.get("corpo", ""),
    }


def frias(rc, persona: str, desde: str = None):
    """Historico por XRANGE — NAO move o ponteiro do grupo."""
    piso = "-"
    if desde:
        try:
            d_str = desde.strip()
            if len(d_str) == 10 and d_str.count("-") == 2:
                dt = datetime.strptime(d_str, "%Y-%m-%d")
            elif "T" in d_str and "-" in d_str:
                dt = datetime.fromisoformat(d_str)
            else:
                dt = datetime.strptime(d_str[:15], "%Y%m%dT%H%M%S")
            ms = int(dt.timestamp() * 1000)
            piso = f"{ms}-0"
        except (ValueError, TypeError):
            sys.stderr.write(f"erro: --desde espera carimbo AAAAMMDDTHHMMSS ou AAAA-MM-DD, recebi: {desde}\n")
            sys.exit(2)
    return [_campos(c, t) for t, c in rc.xrange(stream_key(persona), min=piso, max="+")]


def _eh_informativa(tipo: str) -> bool:
    return (tipo or "").strip().lower() in TIPOS_INFORMATIVOS


def _confirma_na_entrega(persona: str, tipo: str) -> bool:
    """Informativa recebe XACK na entrega, salvo o handoff na caixa do dono: ali ele e a notificacao que pode nao ter saido."""
    if persona == DONO and (tipo or "").strip().lower() in TIPOS_QUE_NOTIFICAM:
        return False
    return _eh_informativa(tipo)


def novas(rc, persona: str, quantas: int = 500):
    """XREADGROUP '>': so o que a cadeira ainda nao viu. Entrega e move o ponteiro.
    Cartas acionaveis ficam penduradas ate `tratar` ou `--responde`; cartas informativas
    (resposta, decisao, handoff, recusa) recebem XACK+XDEL imediato na entrega (#4432, #4925).
    Cartas ja pre-tratadas em `tratadas:<persona>` recebem XACK+XDEL imediato e nao sao reentregues."""
    garante_grupo(rc, persona)
    resp = rc.xreadgroup(GRUPO, persona, {stream_key(persona): ">"}, count=quantas)
    if not resp:
        return []
    chave = stream_key(persona)
    pre = _pre_tratadas(rc, persona)
    saida = []
    for tecnico, plano in resp[0][1]:
        if tecnico in pre:
            rc.xack(chave, GRUPO, tecnico)
            _apaga_carta(
                rc, chave, tecnico,
                de=plano.get("de", ""), msgid=plano.get("id", tecnico),
                tipo=plano.get("tipo", ""), assunto=plano.get("assunto", ""),
            )
            if hasattr(rc, "srem"):
                rc.srem(f"tratadas:{persona}", tecnico)
            continue
        if _confirma_na_entrega(persona, plano.get("tipo", "")):
            rc.xack(chave, GRUPO, tecnico)
            _apaga_carta(
                rc, chave, tecnico,
                de=plano.get("de", ""), msgid=plano.get("id", tecnico),
                tipo=plano.get("tipo", ""), assunto=plano.get("assunto", ""),
                motivo="informativa-na-leitura",
            )
        saida.append(_campos(plano, tecnico))
    return saida

def _ids_pendurados(rc, persona: str):
    """Ids tecnicos na PEL do grupo (entregues e sem XACK), mais antigo primeiro."""
    chave = stream_key(persona)
    try:
        bruto = rc.xpending_range(chave, GRUPO, min="-", max="+", count=10_000)
    except AttributeError:
        try:
            bruto = rc.execute_command("XPENDING", chave, GRUPO, "-", "+", 10_000)
        except (AttributeError, redis.exceptions.ResponseError):
            return []
    except redis.exceptions.ResponseError:
        return []
    ids = []
    for item in bruto or []:
        if isinstance(item, dict):
            ids.append(item.get("message_id"))
        else:
            ids.append(item[0])
    return [i for i in ids if i]


def _pares_respondidos_no_stream(rc: object, persona: str, remetentes: set[str]) -> set[tuple[str, str]]:
    """Coleta pares `(autor, msgid_respondido)` em `caixa:<persona>` e nas caixas dos remetentes,
    expandindo ancestrais transitivos na cadeia de `--responde` (#4432)."""
    respondidas: set[tuple[str, str]] = set()
    pais_por_msgid: dict[str, str] = {}
    caixas = [persona] + [r for r in sorted(remetentes) if r != persona]
    for cx in caixas:
        for t, plano in rc.xrange(stream_key(cx), min="-", max="+"):
            mid = (plano.get("id") or t).strip()
            resp_id = (plano.get("responde") or "").strip()
            if resp_id:
                if mid and mid != resp_id:
                    pais_por_msgid[mid] = resp_id
                de_c = canoniza_persona(plano.get("de", "")) or plano.get("de", "")
                if cx == persona or de_c == persona:
                    respondidas.add((de_c, resp_id))
    if hasattr(rc, "smembers"):
        for autor in caixas:
            for resp_id in rc.smembers(f"respondidas:{autor}") or ():
                if resp_id:
                    respondidas.add((autor, resp_id))
    if hasattr(rc, "hgetall"):
        for mid, resp_id in (rc.hgetall("respondidas:pai") or {}).items():
            if mid and resp_id and mid != resp_id:
                pais_por_msgid.setdefault(mid, resp_id)
    # Expansao transitiva: se C responde B e B responde A, A tambem foi superada na conversa.
    expandidas: set[tuple[str, str]] = set(respondidas)
    for autor, alvo in respondidas:
        visitados = {alvo}
        atual = pais_por_msgid.get(alvo)
        while atual and atual not in visitados:
            visitados.add(atual)
            expandidas.add((autor, atual))
            atual = pais_por_msgid.get(atual)
    return expandidas


def _reconcilia_pel_respondidas(rc: object, persona: str) -> list[dict]:
    """Devolve as cartas vivas na PEL (`estado='pendurada'`), reconciliando com XACK:
    (a) entradas na PEL que o XTRIM ja cortou do stream;
    (b) cartas informativas (resposta, decisao, handoff, recusa) que nao pedem ato (#4432); e
    (c) cartas ja respondidas por `persona` (`responde == msgid` na caixa do remetente)
        ou superadas pelo proprio remetente (`responde == msgid` na caixa de `persona`),
        incluindo ancestrais na cadeia de `--responde` (#4289, #4432)."""
    chave = stream_key(persona)
    candidatas: list[tuple[str, dict]] = []
    remetentes: set[str] = set()
    for tecnico in _ids_pendurados(rc, persona):
        entradas = rc.xrange(chave, min=tecnico, max=tecnico)
        if not entradas:
            rc.xack(chave, GRUPO, tecnico)
            continue
        t, plano = entradas[0]
        m = _campos(plano, t)
        if _confirma_na_entrega(persona, m.get("tipo", "")):
            rc.xack(chave, GRUPO, tecnico)
            _apaga_carta(
                rc, chave, tecnico,
                de=m["de"], msgid=m["msgid"],
                tipo=m.get("tipo", ""), assunto=m.get("assunto", ""),
                motivo="informativa-na-leitura",
            )
            continue
        m["estado"] = "pendurada"
        candidatas.append((tecnico, m))
        de_canon = canoniza_persona(m["de"]) or m["de"]
        if de_canon and not de_canon.startswith(("bot:", PREFIXO_ROTINA, PREFIXO_ROTINA_ANTIGO)):
            remetentes.add(de_canon)
    if not candidatas:
        return []
    respondidas = _pares_respondidos_no_stream(rc, persona, remetentes)
    vivas: list[dict] = []
    for tecnico, m in candidatas:
        mid = m["msgid"]
        de_c = canoniza_persona(m["de"]) or m["de"]
        if (persona, mid) in respondidas or (de_c, mid) in respondidas:
            rc.xack(chave, GRUPO, tecnico)
            _apaga_carta(
                rc, chave, tecnico,
                de=m["de"], msgid=m["msgid"],
                tipo=m.get("tipo", ""), assunto=m.get("assunto", ""),
            )
            continue
        vivas.append(m)
    return vivas


def penduradas(rc, persona: str):
    """Leitura FRIA do que nao foi tratado: as penduradas (PEL) e as nao lidas
    (depois do ponteiro). Nao entrega, nao move ponteiro, nao confirma (salvo reconciliar
    carta ja respondida com `--responde` ou ja cortada pelo trim, #4289). Cada carta
    leva `estado` ('pendurada' | 'nao lida')."""
    garante_grupo(rc, persona)
    chave = stream_key(persona)
    saida = list(_reconcilia_pel_respondidas(rc, persona))
    ponteiro = "0-0"
    for g in rc.xinfo_groups(chave):
        if g["name"] == GRUPO:
            ponteiro = g.get("last-delivered-id", "0-0")
            break
    pre = _pre_tratadas(rc, persona)
    for t, plano in rc.xrange(chave, min=f"({ponteiro}", max="+"):
        if t in pre:
            continue
        m = _campos(plano, t)
        m["estado"] = "nao lida"
        saida.append(m)
    return saida

def tratar(rc, persona: str, msgids):
    """XACK+XDEL por msgid. Devolve [(msgid, resultado)] com resultado em
    'tratada' | 'ja tratada' | 'nao lida' | 'nao existe'. Cartas lidas em modo
    frio (`--tudo`/`--desde`/`--penduradas`, ainda a frente do ponteiro) sao
    removidas diretamente por XDEL (ou registradas em `tratadas:<persona>` quando
    o cliente nao expoe XDEL) sem queimar cartas novas de outros remetentes."""
    garante_grupo(rc, persona)
    chave = stream_key(persona)
    por_msgid = {}
    por_tecnico = {}
    for t, plano in rc.xrange(chave, min="-", max="+"):
        mid_plano = plano.get("id", t)
        por_msgid.setdefault(mid_plano, t)
        por_tecnico[t] = (plano.get("de", ""), mid_plano, plano.get("tipo", ""), plano.get("assunto", ""))
    pend = set(_ids_pendurados(rc, persona))
    pre = _pre_tratadas(rc, persona)
    ponteiro = "0-0"
    for g in rc.xinfo_groups(chave):
        if g["name"] == GRUPO:
            ponteiro = g.get("last-delivered-id", "0-0")
            break

    def _id(x):
        ms, _, seq = x.partition("-")
        return (int(ms), int(seq or 0))

    saida = []
    for mid in msgids:
        tecnico = por_msgid.get(mid) or (mid if mid in pend else None)
        if tecnico is None:
            info_tratada = _info_carta_ja_tratada(rc, persona, mid)
            if info_tratada is not None:
                saida.append((mid, _texto_ja_tratada(info_tratada)))
            else:
                saida.append((mid, "nao existe"))
        elif tecnico in pend:
            rc.xack(chave, GRUPO, tecnico)
            de_c, mid_c, tipo_c, assunto_c = por_tecnico.get(tecnico, ("", mid, "", ""))
            _apaga_carta(rc, chave, tecnico, de=de_c, msgid=mid_c, tipo=tipo_c, assunto=assunto_c)
            saida.append((mid, "tratada"))
        elif _id(tecnico) > _id(ponteiro):
            if hasattr(rc, "xdel"):
                de_c, mid_c, tipo_c, assunto_c = por_tecnico.get(tecnico, ("", mid, "", ""))
                _apaga_carta(rc, chave, tecnico, de=de_c, msgid=mid_c, tipo=tipo_c, assunto=assunto_c)
                if tecnico in pre and hasattr(rc, "srem"):
                    rc.srem(f"tratadas:{persona}", tecnico)
                saida.append((mid, "tratada"))
            elif tecnico in pre:
                saida.append((mid, "ja tratada"))
            elif hasattr(rc, "sadd"):
                rc.sadd(f"tratadas:{persona}", tecnico)
                if hasattr(rc, "expire"):
                    rc.expire(f"tratadas:{persona}", RETENCAO_INDICE_SEG)
                pre.add(tecnico)
                saida.append((mid, "tratada"))
            else:
                saida.append((mid, "nao lida"))
        else:
            de_c, mid_c, tipo_c, assunto_c = por_tecnico.get(tecnico, ("", mid, "", ""))
            _apaga_carta(rc, chave, tecnico, de=de_c, msgid=mid_c, tipo=tipo_c, assunto=assunto_c)
            saida.append((mid, "ja tratada"))
    return saida


def _ate_normalizado(ate: str):
    """`--ate` em AAAA-MM-DD (o dia inteiro) ou AAAAMMDDTHHMMSS. Devolve o prefixo de msgid que
    se compara como texto (o msgid comeca pelo carimbo AAAAMMDDTHHMMSS), ou None se nao se le."""
    s = (ate or "").strip()
    if len(s) == 10 and s[4] == s[7] == "-" and (s[:4] + s[5:7] + s[8:]).isdigit():
        return s[:4] + s[5:7] + s[8:] + "T235959"
    if len(s) == 15 and s[8] == "T" and (s[:8] + s[9:]).isdigit():
        return s
    return None


def selecionar(rc, persona: str, de: str = None, tipo: str = None, assunto: str = None,
               ate: str = None):
    """Consumidor seletivo (Hohpe e Woolf, *Enterprise Integration Patterns*, Selective
    Consumer): o seletor avalia os cabecalhos da carta e devolve so as que casam. Le o mesmo
    que `ler --penduradas` (penduradas e nao lidas) e devolve os msgids, mais antigo primeiro,
    cujo remetente, tipo, trecho de assunto (sem caixa) e carimbo (ate `ate`, inclusive) casam
    todos os criterios dados. Nao escreve nada alem do que `penduradas` ja reconcilia."""
    de_c = (canoniza_persona(de) or de) if de else None
    trecho = (assunto or "").lower()
    ids = []
    for m in penduradas(rc, persona):
        if de_c and (canoniza_persona(m["de"]) or m["de"]) != de_c:
            continue
        if tipo and m["tipo"] != tipo:
            continue
        if trecho and trecho not in (m["assunto"] or "").lower():
            continue
        if ate and m["msgid"][:15] > ate:
            continue
        if m["msgid"] not in ids:
            ids.append(m["msgid"])
    return ids


def _idade_seg_do_msgid(msgid: str):
    """Idade em segundos a partir do carimbo embutido no msgid (formato
    AAAAMMDDTHHMMSS-<de>, ver gerar_msgid). Mesma leitura de fuso que `frias()`
    ja faz para --desde: strptime devolve naive e .timestamp() reinterpreta como
    hora local — e assim que o carimbo foi escrito. None se o msgid nao bater
    com o formato esperado (defensivo, nunca derruba o verbo por causa disso)."""
    try:
        ts = datetime.strptime(msgid[:15], "%Y%m%dT%H%M%S").timestamp()
    except (ValueError, TypeError):
        return None
    return max(0, int(datetime.now().timestamp() - ts))


def _parse_xinfo_consumers(bruto):
    """Fallback para redis-py sem xinfo_consumers pronto: RESP2 devolve lista de
    listas achatadas [campo, valor, campo, valor, ...] por consumer."""
    saida = []
    for item in bruto:
        if isinstance(item, dict):
            saida.append(item)
            continue
        it = iter(item)
        saida.append(dict(zip(it, it)))
    return saida


def _idle_consumer_seg(rc, chave: str, persona: str):
    """Idle time (segundos) do consumer da cadeira, via XINFO CONSUMERS. O nome
    do consumer e a propria persona (novas() chama XREADGROUP(GRUPO, persona,
    ...)). None se a persona nunca apareceu como consumer — nunca leu a caixa."""
    try:
        consumidores = rc.xinfo_consumers(chave, GRUPO)
    except AttributeError:
        bruto = rc.execute_command("XINFO", "CONSUMERS", chave, GRUPO)
        consumidores = _parse_xinfo_consumers(bruto)
    except redis.exceptions.ResponseError:
        return None
    for c in consumidores:
        if c.get("name") == persona:
            idle_ms = c.get("idle")
            return None if idle_ms is None else int(idle_ms) // 1000
    return None


def conta_novas(rc, persona: str, detalhado: bool = False):
    """(novas, total vivo na malha) sem mover o ponteiro.

    `lag` do XINFO vem NULO quando o stream ja sofreu XDEL — o servidor perde a
    conta de entradas e devolve indefinido em vez de zero. Contar zero ali diria
    "caixa em dia" com carta nova dentro, entao a contagem usa sempre XRANGE
    exclusivo a partir do ponteiro, que nao depende de entries-read nem de lag.

    Com detalhado=True devolve uma 4-tupla, acrescida de:
    - idade_mais_antiga_seg: idade da carta pendente mais antiga (None se nao
      houver pendente).
    - ultima_leitura_seg: idle do consumer da cadeira (None se nunca leu).
    Usado pelo bloco 2 (Caixas) via `fila status --json`; o caminho sem
    detalhado e o que a saida de texto sempre usou, byte a byte igual.
    """
    garante_grupo(rc, persona)
    chave = stream_key(persona)
    total = rc.xlen(chave)
    n = total
    ponteiro = "0-0"
    pre = _pre_tratadas(rc, persona)
    for g in rc.xinfo_groups(chave):
        if g["name"] != GRUPO:
            continue
        # So o que nao foi entregue. A pendurada (PEL) conta a parte, em
        # conta_penduradas: lida e nao tratada nao e carta nova.
        ponteiro = g.get("last-delivered-id", "0-0")
        depois = [t for t, _ in rc.xrange(chave, min=f"({ponteiro}", max="+") if t not in pre]
        n = len(depois)
        break

    if not detalhado:
        return n, total

    idade_mais_antiga_seg = None
    if n:
        for t, campos in rc.xrange(chave, min=f"({ponteiro}", max="+"):
            if t in pre:
                continue
            idade_mais_antiga_seg = _idade_seg_do_msgid(campos.get("id", ""))
            break

    ultima_leitura_seg = _idle_consumer_seg(rc, chave, persona)
    return n, total, idade_mais_antiga_seg, ultima_leitura_seg


def conta_penduradas(rc, persona: str) -> int:
    """Entregues e sem XACK (PEL do grupo): lidas e ainda nao tratadas."""
    garante_grupo(rc, persona)
    for g in rc.xinfo_groups(stream_key(persona)):
        if g["name"] == GRUPO:
            pend_n = int(g.get("pending", 0) or 0)
            if pend_n and (hasattr(rc, "xpending_range") or hasattr(rc, "execute_command")):
                return len(_reconcilia_pel_respondidas(rc, persona))
            return pend_n
    return 0

def imprime(m: dict):
    print(f"===MSG {m['msgid']}===")
    print(f"de: {m['de']}")
    if m.get("para"):
        print(f"para: {m['para']}")
    print(f"tipo: {m['tipo']}")
    if m.get("estado"):
        print(f"estado: {m['estado']}")
    print(f"assunto: {m['assunto']}")
    contestacao = m["tipo"] == TIPO_CONTESTACAO
    if m["ref"]:
        print(f"{'indicador' if contestacao else 'ref'}: {m['ref']}")
    if m["responde"]:
        print(f"responde: {m['responde']}")
    print()
    if contestacao:
        print("fundamento:")
    print(m["corpo"])
    print()


# ---------- status ----------
def detalhe_status(rc, persona: str) -> dict:
    """Um objeto por persona para `fila status --json` — bloco 2 (Caixas) da
    spec. Estado e so tres valores aqui: 'vazia'/'em_dia'/'parada' — o quarto
    valor do mapa do card ('fechada', porteiro) nao existe nesta versao
    Streams (sem conceito de caixa encerrada neste arquivo; ver relatorio)."""
    n, total, idade_mais_antiga_seg, ultima_leitura_seg = conta_novas(rc, persona, detalhado=True)
    if n:
        estado = "parada"
    elif total:
        estado = "em_dia"
    else:
        estado = "vazia"
    return {
        "persona": persona,
        "pendentes": n,
        "penduradas": conta_penduradas(rc, persona),
        "total_historico": total,
        "estado": estado,
        "idade_mais_antiga_seg": idade_mais_antiga_seg,
        "ultima_leitura_seg": ultima_leitura_seg,
    }


def cmd_status(rc, eu: str, args):
    json_mode = getattr(args, "json", False)

    if args.todas:
        personas = sorted(personas_validas() or set())
    elif args.persona:
        valida_persona(args.persona, json_mode=json_mode)
        personas = [canoniza_persona(args.persona) or args.persona]
    elif eu:
        valida_persona(eu, json_mode=json_mode)
        personas = [eu]
    else:
        eu = resolve_eu(args)
        valida_persona(eu, json_mode=json_mode)
        personas = [eu]

    if json_mode:
        print(json.dumps([detalhe_status(rc, p) for p in personas], ensure_ascii=False))
        return

    for p in personas:
        n, total = conta_novas(rc, p)
        pend = conta_penduradas(rc, p) if total else 0
        if n:
            sufixo = f" · {pend} pendurada(s)" if pend else ""
            print(f"{p}: {n} nova(s){sufixo}")
        elif pend:
            print(f"{p}: nada novo · {pend} pendurada(s)")
        elif total:
            print(f"{p}: caixa em dia · {total} na malha")
        else:
            print(f"{p}: caixa vazia")


# ---------- ler ----------
def _carta_json(m: dict, chaves: tuple) -> dict:
    item = {k: m.get(k, "") for k in chaves}
    item["idade_seg"] = _idade_seg_do_msgid(m.get("msgid", ""))
    # Tipo fora da lista conta como quem pede acao: a tela nao esconde carta que nao sabe classificar.
    item["pede_acao"] = not _eh_informativa(m.get("tipo", ""))
    return item


def _eh_msgid(val: str) -> bool:
    """Identifica um msgid no formato AAAAMMDDTHHMMSS-<de>."""
    if not val or len(val) < 17 or "-" not in val:
        return False
    carimbo = val[:15]
    return len(carimbo) == 15 and carimbo[8] == "T" and carimbo[:8].isdigit() and carimbo[9:15].isdigit()


def _ler_enviadas(rc, remetente: str, filtro_para: str = None) -> list:
    """Leitura fria das cartas enviadas por `remetente` nos ultimos 7-8 dias."""
    msgs = []
    vistos = set()
    if hasattr(rc, "zrange"):
        ids = rc.zrange(f"enviadas:{remetente}", 0, -1) or []
        for mid in ids:
            achou = _achar_na_malha(rc, mid)
            if not achou:
                continue
            caixa, _t, carta = achou
            if filtro_para and caixa != filtro_para:
                continue
            carta["para"] = caixa
            msgs.append(carta)
            vistos.add(carta["msgid"])
    caixas = [filtro_para] if filtro_para else sorted(personas_validas() or set())
    for p in caixas:
        for m in frias(rc, p):
            de_canon = canoniza_persona(m["de"]) or m["de"]
            if de_canon == remetente and m["msgid"] not in vistos:
                m["para"] = p
                msgs.append(m)
                vistos.add(m["msgid"])
    msgs.sort(key=lambda m: m.get("msgid", ""))
    return msgs


def _cmd_ler_id(rc, eu: str, msgid: str, json_mode: bool, caixa_dica: str = None):
    """Leitura fria de uma carta especifica pelo `msgid`, para destinatario ou remetente."""
    todas_caixas = sorted(personas_validas() or set())
    if caixa_dica and caixa_dica in todas_caixas:
        caixas = [caixa_dica] + [c for c in todas_caixas if c != caixa_dica]
    else:
        caixas = todas_caixas
    achou = _achar_na_malha(rc, msgid, caixas)
    if not achou:
        _sair_recusa(
            1,
            "carta-inexistente",
            "fila ler",
            msgid,
            ato="ler",
            fatos={"msgid": msgid},
        )
    caixa, _t, carta = achou
    carta["para"] = caixa
    if json_mode:
        chaves = ("msgid", "de", "para", "tipo", "assunto", "ref", "responde", "corpo")
        print(json.dumps([_carta_json(carta, chaves)], ensure_ascii=False))
        return
    imprime(carta)


def cmd_ler(rc, eu: str, args):
    json_mode = bool(getattr(args, "json", False))
    msgid_alvo = getattr(args, "msgid", None)
    if not msgid_alvo and args.persona and not canoniza_persona(args.persona) and _eh_msgid(args.persona):
        msgid_alvo = args.persona
        args.persona = None
    if msgid_alvo:
        dica = canoniza_persona(args.persona) if args.persona else None
        _cmd_ler_id(rc, eu, msgid_alvo, json_mode, caixa_dica=dica)
        return

    env = bool(getattr(args, "enviadas", False))
    if env:
        filtro_para = (
            getattr(args, "para_opt", None)
            or getattr(args, "remetente", None)
            or (args.persona if args.persona and args.persona != eu else None)
        )
        if filtro_para:
            valida_persona(filtro_para, json_mode=json_mode)
            filtro_para = canoniza_persona(filtro_para)
        msgs = _ler_enviadas(rc, eu, filtro_para)
        if json_mode:
            chaves = ("msgid", "de", "para", "tipo", "assunto", "ref", "responde", "corpo")
            print(json.dumps([_carta_json(m, chaves) for m in reversed(msgs)], ensure_ascii=False))
            return
        if not msgs:
            print("nenhuma carta enviada no historico")
            return
        for m in reversed(msgs):
            imprime(m)
        return

    alvo = "--todas" if getattr(args, "todas", False) else (args.persona or eu)
    if not alvo:
        alvo = resolve_eu(args)
    if getattr(args, "remetente_opt", None):
        args.remetente = args.remetente_opt

    pend = bool(getattr(args, "penduradas", False))
    if args.remetente and not (args.desde or pend):
        # Filtrar na entrega moveria o ponteiro das cartas que o filtro esconde. O recorte por
        # remetente percorre as cartas vivas e deixa a caixa como estava.
        args.tudo = True
    frio = args.tudo or args.desde or pend

    if alvo == "--todas":
        personas = sorted(personas_validas() or set())
    else:
        valida_persona(alvo, json_mode=json_mode)
        alvo = canoniza_persona(alvo) or alvo
        personas = [alvo]

    def _carrega(p):
        if pend:
            return penduradas(rc, p)
        if args.tudo or args.desde:
            return frias(rc, p, args.desde)
        if p != DONO:
            _colher_respostas_do_dono(rc, p)
        return novas(rc, p)

    rem_filtro = (canoniza_persona(args.remetente) or args.remetente) if args.remetente else None

    if json_mode:
        # Contrato de maquina pra tela: SEMPRE JSON. Sucesso = array de cartas
        # (mais nova primeiro); erro ja saiu por _falha_json acima. Cada carta
        # leva idade_seg do carimbo do msgid, como a mesa/status.
        chaves = ("msgid", "de", "tipo", "assunto", "ref", "responde", "corpo")
        if pend:
            chaves = chaves + ("estado",)
        saida = []
        for p in personas:
            msgs = _carrega(p)
            if rem_filtro:
                msgs = [m for m in msgs if (canoniza_persona(m["de"]) or m["de"]) == rem_filtro]
            for m in reversed(msgs):
                item = _carta_json(m, chaves)
                if len(personas) > 1:
                    item["caixa"] = p
                saida.append(item)
        print(json.dumps(saida, ensure_ascii=False))
        return

    vazio = True
    for p in personas:
        msgs = _carrega(p)
        if rem_filtro:
            msgs = [m for m in msgs if (canoniza_persona(m["de"]) or m["de"]) == rem_filtro]
        if not msgs:
            continue
        vazio = False
        if getattr(args, "ids", False):
            # so os msgids, um por linha, para alimentar `fila tratar` ou um script.
            for m in reversed(msgs):
                print(f"{p} {m['msgid']}" if len(personas) > 1 else m["msgid"])
            continue
        if len(personas) > 1:
            print(f"## caixa: {p}\n")
        for m in reversed(msgs):
            imprime(m)
    if vazio:
        if pend:
            print("nada pendurado")
        elif frio:
            print("nada no historico com esse recorte")
        else:
            # Sem carta nova, mas com carta entregue e sem XACK: "caixa em dia" esconderia a
            # pendencia que `status` e `descansar` mostram (#4112). Mesma conta do status.
            penduradas_n = sum(conta_penduradas(rc, p) for p in personas)
            if penduradas_n:
                print(f"nada novo · {penduradas_n} pendurada(s) · `fila ler --penduradas` lista, "
                      "`fila tratar <msgid>` confirma")
            else:
                print("caixa em dia")


# ---------- tratar ----------
def cmd_tratar(rc, eu: str, args):
    """XACK: a carta virou ato (resposta, card, mesa) ou foi superada. Uma linha
    por msgid. Exit 0 se todas trataram (ou ja estavam), 1 se alguma nao existe
    ou ainda nao foi lida."""
    alvo = args.persona or eu
    valida_persona(alvo)
    alvo = canoniza_persona(alvo)
    # tratar em lote pelo seletor (remetente, tipo, trecho de assunto, carimbo), em vez
    # de listar centenas de msgids a mao. O seletor e os msgids se excluem: a mistura deixaria
    # ambiguo o que o ack cobriu.
    filtros = {k: getattr(args, k, None) for k in ("de", "tipo", "assunto", "ate")}
    from ajuda.servir import DetalheRecusaUso, recusar_uso  # noqa: PLC0415

    if any(filtros.values()):
        if args.msgids:
            sys.exit(recusar_uso(
                "fila",
                "tratar",
                DetalheRecusaUso(
                    codigo="combinacao-invalida",
                    onde="fila tratar",
                    recebido=" ".join(args.msgids),
                    regra="fila tratar aceita msgids OU seletor (--de, --tipo, --assunto, --ate), não os dois juntos",
                    cura="Passe apenas os msgids ou apenas o seletor (--de/--tipo/--assunto/--ate).",
                ),
            ))
        ate = None
        from ajuda.servir import construir_recusa_valor_fora_da_lista  # noqa: PLC0415
        from cliente_io.recusa import Recusa, escrever_lista  # noqa: PLC0415

        if filtros["ate"]:
            ate = _ate_normalizado(filtros["ate"])
            if ate is None:
                sys.exit(recusar_uso(
                    "fila",
                    "tratar",
                    DetalheRecusaUso(
                        codigo="forma-invalida",
                        onde="fila tratar --ate",
                        recebido=str(filtros["ate"]),
                        regra="--ate exige formato AAAA-MM-DD ou AAAAMMDDTHHMMSS",
                        cura="Informe uma data no formato AAAA-MM-DD ou AAAAMMDDTHHMMSS.",
                    ),
                ))
        if filtros["tipo"] and filtros["tipo"] not in TIPOS_VALIDOS:
            sys.exit(escrever_lista(
                [construir_recusa_valor_fora_da_lista(
                    "fila", "tratar", "--tipo", str(filtros["tipo"]), sorted(TIPOS_VALIDOS), onde="fila tratar --tipo"
                )],
                verbo="fila",
                ato="tratar",
            ))
        args.msgids = selecionar(rc, alvo, de=filtros["de"], tipo=filtros["tipo"],
                                 assunto=filtros["assunto"], ate=ate)
        if not args.msgids:
            ja_tratadas = _selecionar_ja_tratadas(
                rc, alvo, de=filtros["de"], tipo=filtros["tipo"],
                assunto=filtros["assunto"], ate=ate,
            )
            if ja_tratadas:
                for mid, res in ja_tratadas:
                    print(f"{mid}: {res}")
                return
            sys.exit(escrever_lista(
                [Recusa(
                    saida=1,
                    codigo="carta-inexistente",
                    onde="fila tratar",
                    recebido=alvo,
                    fatos={"msgid": alvo},
                )],
                verbo="fila",
                ato="tratar",
            ))
    if not args.msgids:
        sys.exit(recusar_uso(
            "fila",
            "tratar",
            DetalheRecusaUso(
                codigo="argumento-ausente",
                onde="fila tratar",
                recebido="(ausente)",
                fatos={"argumento": "<msgid>", "formato": "ou seletor --de/--tipo/--assunto/--ate"},
            ),
        ))
    from cliente_io.recusa import Recusa, escrever_lista  # noqa: PLC0415

    resultados = list(tratar(rc, alvo, args.msgids))
    falhas = [(mid, res) for mid, res in resultados if res in ("nao existe", "nao lida")]
    if not falhas:
        for mid, res in resultados:
            print(f"{mid}: {res}")
        return
    efeito = "parcial" if any(res == "ok" for _, res in resultados) else "nenhum"
    recusas = [
        Recusa(
            saida=1,
            codigo="carta-nao-lida" if res == "nao lida" else "carta-inexistente",
            onde="fila tratar",
            recebido=mid,
            fatos={"msgid": mid},
            efeito=efeito,
        )
        for mid, res in falhas
    ]
    sys.exit(escrever_lista(recusas, verbo="fila", ato="tratar"))

# ---------- enviar ----------
# ---- notificacao e resposta do dono (#4563, #4565) ----
# O dono (ente:dono) e destinatario como qualquer cadeira e tem caixa propria. Pedido e handoff a
# ele publicam uma notificacao no topico da cadeira, no servidor de notificacao da casa (ntfy);
# as cartas de outro tipo gravam na caixa dele e nao notificam (4521.r3). A publicacao roda
# DEPOIS de gravar nas caixas, com prazo curto e sem nova tentativa (4521.r5): a carta entra na
# caixa do dono ja tratada quando a notificacao sai (4521.r6) e fica pendurada na PEL quando nao
# sai, que e o canal de cartas mortas. No pedido, os botoes fixos sim e nao levam selo HMAC
# calculado com chave propria (4521.r10, r11); na leitura quente, a cadeira colhe toques e
# textos do dono no proprio topico (4521.r12, r15).
NOTIFICACAO_URL_PADRAO = "http://127.0.0.1:8112"
NOTIFICACAO_PUBLICA_URL_PADRAO = "https://fila.platafirma.org"
NOTIFICACAO_SEGREDO_PADRAO = "ntfy/NTFY_FILA_TOKEN"
BOTAO_SEGREDO_PADRAO = "ntfy/NTFY_BOTAO_TOKEN"
SELO_SEGREDO_PADRAO = "ntfy/NTFY_SELO_CHAVE"
FILA_SELO_PRAZO_S = 604800
NOTIFICACAO_PRAZO_PADRAO_S = 2.5
NOTIFICACAO_PRAZO_MAXIMO_S = 3.0
_HTTP_OK_MIN = 200
_HTTP_OK_MAX = 300
_MARGEM_PRAZO_S = 0.01
_MIN_PEDIDOS_COM_CODIGO = 2
TIPOS_QUE_NOTIFICAM = frozenset({"pedido", "handoff"})
CODIGO_CURTO_ALFABETO = "bcdfghjkmnpqrstvwxyz23456789"
CODIGO_CURTO_TAMANHO = 4
_RE_NUMERO_DE_CARD = re.compile(
    r"^\s*(?:(?:\[#\d+\]|#\d+|[Cc]ard\s+#?\d+)\s*[:·—–-]?\s*|\d{1,7}\s*[:·—–-]\s+)"
)
_RE_SELO_CORPO = re.compile(
    r"^fila-selo:v1\s+pedido=(\S+)\s+resposta=(sim|nao)\s+prazo=(\d+)\s+selo=([0-9a-fA-F]{64})$"
)
_TITULOS_RESPOSTA_BOTAO = {
    "sim": ("respondido: sim",),
    "nao": ("respondido: não", "respondido: nao"),
}


class _NotificacaoFalhou(Exception):
    """A notificacao ou colheita falhou; a mensagem diz por que e nunca leva segredo."""


def _enunciado_sem_numero_de_card(assunto: str) -> str:
    """Enunciado sem o numero de card na frente (`#4563:`, `[#4563]`, `Card 4563 -`, `4563 ·`); data ISO e numero no meio da frase ficam."""
    original = (assunto or "").strip()
    limpo = _RE_NUMERO_DE_CARD.sub("", original, count=1).strip()
    return limpo or original


def _config_notificacao() -> tuple[str, float]:
    url = (os.environ.get("FILA_NOTIFICACAO_URL") or NOTIFICACAO_URL_PADRAO).strip()
    try:
        prazo = float(os.environ.get("FILA_NOTIFICACAO_TIMEOUT_S") or NOTIFICACAO_PRAZO_PADRAO_S)
    except ValueError:
        prazo = NOTIFICACAO_PRAZO_PADRAO_S
    return url, min(max(prazo, 0.05), NOTIFICACAO_PRAZO_MAXIMO_S)


def _url_publica_notificacao() -> str:
    url = (os.environ.get("FILA_NOTIFICACAO_PUBLICA_URL") or NOTIFICACAO_PUBLICA_URL_PADRAO).strip()
    return url if url.endswith("/") else url + "/"


def _prazo_selo_s() -> int:
    bruto = (os.environ.get("FILA_SELO_PRAZO_S") or "").strip()
    if not bruto:
        return FILA_SELO_PRAZO_S
    try:
        return int(float(bruto))
    except ValueError:
        return FILA_SELO_PRAZO_S


def _ler_segredo_notificacao(var_env: str, var_segredo: str, segredo_padrao: str, papel: str) -> str:
    """Le segredo da variavel de ambiente (teste) ou do armario de chaves pelo nome, sem nunca imprimir o valor."""
    valor = (os.environ.get(var_env) or "").strip()
    if valor:
        return valor
    nome = (os.environ.get(var_segredo) or segredo_padrao).strip()
    from pegar_chave_do_armario import SenhaIndisponivel, _armario, _caminho_no_armario, _instancia
    try:
        rel = _caminho_no_armario(_armario(), nome)
        arquivo = Path(rel) if Path(rel).is_absolute() else _instancia() / rel
        valor = arquivo.read_text(encoding="utf-8").strip()
    except (SenhaIndisponivel, OSError):
        valor = ""
    if not valor:
        raise _NotificacaoFalhou(f"{papel} indisponivel: segredo {nome} ausente, vazio ou ilegivel no armario")
    return valor


def _token_notificacao() -> str:
    """Token da fila: FILA_NOTIFICACAO_TOKEN (teste) ou o segredo do armario de chaves, lido pelo nome."""
    return _ler_segredo_notificacao("FILA_NOTIFICACAO_TOKEN", "FILA_NOTIFICACAO_SEGREDO", NOTIFICACAO_SEGREDO_PADRAO, "token da fila")


def _token_botao() -> str:
    """Token do botao: FILA_BOTAO_TOKEN (teste) ou ntfy/NTFY_BOTAO_TOKEN no armario de chaves."""
    return _ler_segredo_notificacao("FILA_BOTAO_TOKEN", "FILA_BOTAO_SEGREDO", BOTAO_SEGREDO_PADRAO, "token do botao")


def _chave_selo() -> str:
    """Chave HMAC do selo: FILA_SELO_CHAVE (teste) ou ntfy/NTFY_SELO_CHAVE no armario de chaves."""
    return _ler_segredo_notificacao("FILA_SELO_CHAVE", "FILA_SELO_SEGREDO", SELO_SEGREDO_PADRAO, "chave do selo")


def _calcula_selo(chave: str, topico: str, pedido: str, resposta: str, prazo: int) -> str:
    """HMAC-SHA256 em hexadecimal sobre v1\n<topico>\n<pedido>\n<resposta>\n<prazo>."""
    carga = f"v1\n{topico}\n{pedido}\n{resposta}\n{prazo}".encode()
    return hmac.new(chave.encode(), carga, hashlib.sha256).hexdigest()


def _acoes_botao_pedido(topico: str, pedido: str, token_botao: str, chave_selo: str, prazo: int) -> list[dict]:
    """Botoes fixos sim e nao com acao http POST / JSON UTF-8 e clear: true (evita ã em cabecalho OkHttp)."""
    url_pub = _url_publica_notificacao()
    acoes = []
    for label, resposta, titulo_conf in (
        ("sim", "sim", "respondido: sim"),
        ("não", "nao", "respondido: não"),
    ):
        selo = _calcula_selo(chave_selo, topico, pedido, resposta, prazo)
        corpo_selo = f"fila-selo:v1 pedido={pedido} resposta={resposta} prazo={prazo} selo={selo}"
        body = json.dumps(
            {"topic": topico, "title": titulo_conf, "message": corpo_selo},
            ensure_ascii=False,
        )
        acoes.append({
            "action": "http",
            "label": label,
            "url": url_pub,
            "method": "POST",
            "headers": {
                "Authorization": f"Bearer {token_botao}",
                "Content-Type": "application/json; charset=utf-8",
            },
            "body": body,
            "clear": True,
        })
    return acoes


def _codigo_curto_base(msgid: str, tentativa: int = 0) -> str:
    """Quatro caracteres sem vogais nem letras ambiguas, derivado deterministicamente do msgid."""
    semente = msgid if tentativa == 0 else f"{msgid}#{tentativa}"
    digest = hashlib.sha256(semente.encode()).digest()
    valor = int.from_bytes(digest[:4], "big")
    base = len(CODIGO_CURTO_ALFABETO)
    chars = []
    for _ in range(CODIGO_CURTO_TAMANHO):
        chars.append(CODIGO_CURTO_ALFABETO[valor % base])
        valor //= base
    return "".join(chars)


def _codigos_pedidos_abertos(abertos: list[dict]) -> dict[str, str]:
    """Mapa msgid -> codigo curto sem colisao entre os pedidos abertos da cadeira."""
    usados: set[str] = set()
    por_msgid: dict[str, str] = {}
    for m in abertos:
        mid = m["msgid"]
        tentativa = 0
        while True:
            cod = _codigo_curto_base(mid, tentativa)
            if cod not in usados:
                usados.add(cod)
                por_msgid[mid] = cod
                break
            tentativa += 1
    return por_msgid


def _texto_cita_codigo(texto: str, codigo: str) -> bool:
    """Casa o codigo curto como palavra inteira, sem caixa, com ou sem # ou colchetes."""
    return bool(re.search(rf"(?<!\w){re.escape(codigo)}(?!\w)", texto, flags=re.IGNORECASE))


def _pedidos_abertos_da_cadeira(rc: object, cadeira: str) -> list[dict]:
    """Pedidos de `cadeira` ao dono ainda sem resposta do dono (indice dedicado + fallback no stream)."""
    respondidos: set[str] = set()
    if hasattr(rc, "smembers"):
        respondidos.update(rc.smembers(f"ntfy:pedidos_respondidos:{cadeira}") or ())
    for m in frias(rc, cadeira):
        de_c = canoniza_persona(m["de"]) or m["de"]
        resp = (m.get("responde") or "").strip()
        if de_c == DONO and resp:
            respondidos.add(resp)
    abertos = []
    vistos: set[str] = set()
    if hasattr(rc, "hgetall"):
        for mid, assunto in (rc.hgetall(f"ntfy:pedidos_abertos:{cadeira}") or {}).items():
            if mid and mid not in respondidos and mid not in vistos:
                abertos.append({"msgid": mid, "assunto": assunto, "de": cadeira, "tipo": "pedido"})
                vistos.add(mid)
    for m in frias(rc, DONO):
        de_c = canoniza_persona(m["de"]) or m["de"]
        tipo_m = (m.get("tipo") or "").strip().lower()
        if de_c == cadeira and tipo_m == "pedido" and m["msgid"] not in respondidos and m["msgid"] not in vistos:
            abertos.append(m)
            vistos.add(m["msgid"])
    abertos.sort(key=lambda item: item.get("msgid", ""))
    return abertos


def _registra_pedido_aberto(rc: object, cadeira: str, msgid: str, assunto: str) -> None:
    if not cadeira or not msgid or not hasattr(rc, "hset"):
        return
    chave = f"ntfy:pedidos_abertos:{cadeira}"
    rc.hset(chave, msgid, assunto or "")
    if hasattr(rc, "expire"):
        rc.expire(chave, RETENCAO_INDICE_SEG)


def _fecha_pedido_aberto(rc: object, cadeira: str, msgid: str) -> None:
    if not cadeira or not msgid:
        return
    if hasattr(rc, "hdel"):
        rc.hdel(f"ntfy:pedidos_abertos:{cadeira}", msgid)
    _registra_conjunto_ntfy(rc, f"ntfy:pedidos_respondidos:{cadeira}", msgid)


def _registra_conjunto_ntfy(rc: object, chave: str, valor: str | None) -> None:
    if not valor or not hasattr(rc, "sadd"):
        return
    rc.sadd(chave, valor)
    if hasattr(rc, "expire"):
        rc.expire(chave, RETENCAO_INDICE_SEG)


def _registra_publicado(rc: object, topico: str, ntfy_id: str | None) -> None:
    _registra_conjunto_ntfy(rc, f"ntfy:publicados:{topico}", ntfy_id)


def _marca_visto(rc: object, topico: str, ntfy_id: str | None) -> None:
    _registra_conjunto_ntfy(rc, f"ntfy:vistos:{topico}", ntfy_id)


def _marca_com_codigo(rc: object, cadeira: str, msgid: str) -> None:
    _registra_conjunto_ntfy(rc, f"ntfy:com_codigo:{cadeira}", msgid)


def _salva_cursor(rc: object, topico: str, ntfy_id: str | None) -> None:
    if not ntfy_id or not hasattr(rc, "set"):
        return
    rc.set(f"ntfy:cursor:{topico}", ntfy_id, ex=RETENCAO_INDICE_SEG)


def _prazo_restante(limite: float, prazo_total: float) -> float:
    restante = limite - time.monotonic()
    if restante <= _MARGEM_PRAZO_S:
        raise _NotificacaoFalhou(f"prazo de {prazo_total:g}s esgotado")
    return restante


def _requisicao_ntfy(pedido: urllib.request.Request, prazo_s: float) -> str:
    """Executa requisicao HTTP ao ntfy sem proxy, sem nova tentativa e dentro do prazo."""
    abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    resultado: dict = {}

    def _vai() -> None:
        try:
            with abridor.open(pedido, timeout=prazo_s) as resp:
                resultado["status"] = resp.status
                resultado["corpo"] = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            resultado["erro"] = f"servidor respondeu {exc.code}"
        except Exception as exc:  # noqa: BLE001 - falha de rede vira aviso, nunca derruba o verbo
            resultado["erro"] = f"{type(exc).__name__}: {getattr(exc, 'reason', exc)}"

    fio = threading.Thread(target=_vai, daemon=True)
    fio.start()
    fio.join(prazo_s)
    if fio.is_alive():
        raise _NotificacaoFalhou(f"servidor nao respondeu em {prazo_s:g}s")
    if "erro" in resultado:
        raise _NotificacaoFalhou(resultado["erro"])
    status = resultado.get("status", 0)
    if not _HTTP_OK_MIN <= status < _HTTP_OK_MAX:
        raise _NotificacaoFalhou(f"servidor respondeu {status}")
    return resultado.get("corpo") or ""


def _publica_notificacao(url: str, token: str, payload: dict, prazo_s: float) -> str | None:
    """POST JSON na raiz do servidor; devolve o id retornado pelo ntfy."""
    corpo = json.dumps(payload, ensure_ascii=False).encode()
    pedido = urllib.request.Request(
        url if url.endswith("/") else url + "/",
        data=corpo,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8", "Authorization": f"Bearer {token}"},
    )
    bruto = _requisicao_ntfy(pedido, prazo_s).strip()
    if not bruto:
        return None
    try:
        dado = json.loads(bruto)
    except json.JSONDecodeError:
        return None
    if isinstance(dado, dict):
        nid = str(dado.get("id") or "").strip()
        return nid or None
    return None


def _busca_mensagens_ntfy(url: str, token: str, topico: str, cursor: str | None, prazo_s: float) -> list[dict]:
    """GET /<topico>/json?poll=1&since=<cursor|all>, devolvendo os eventos NDJSON."""
    since = cursor or "all"
    destino = (
        f"{url.rstrip('/')}/{urllib.parse.quote(topico, safe='')}/json"
        f"?poll=1&since={urllib.parse.quote(since, safe='')}"
    )
    pedido = urllib.request.Request(destino, method="GET", headers={"Authorization": f"Bearer {token}"})
    bruto = _requisicao_ntfy(pedido, prazo_s)
    eventos = []
    for linha in bruto.splitlines():
        texto = linha.strip()
        if not texto:
            continue
        try:
            dado = json.loads(texto)
        except json.JSONDecodeError:
            continue
        if isinstance(dado, dict):
            eventos.append(dado)
    return eventos


def _avisos_da_carta(de: str, tipo: str, assunto: str, destinatarios: list) -> list:
    """(topico, titulo, mensagem) de cada aviso: handoff no topico de cada cadeira que recebe, pedido no de quem pede."""
    mensagem = _enunciado_sem_numero_de_card(assunto)
    if tipo == "handoff":
        recebem = [d for d in destinatarios if d != DONO]
        if not recebem:
            return [(de, f"{de} → {DONO} · handoff", mensagem)]
        return [(d, f"{de} → {d} · handoff", mensagem) for d in recebem]
    return [(de, f"{de} · {tipo}", mensagem)]


def _notifica_pedido(rc: object, de: str, assunto: str, msgid: str, ctx: tuple[str, str, float, float]) -> None:
    """Publica pedido com botoes selados, aplicando codigo curto e republicacao quando ha dois ou mais abertos."""
    url, token, prazo, limite = ctx
    token_botao = _token_botao()
    chave_selo = _chave_selo()
    prazo_selo = int(time.time()) + _prazo_selo_s()
    abertos = _pedidos_abertos_da_cadeira(rc, de)
    codigos = _codigos_pedidos_abertos(abertos) if len(abertos) >= _MIN_PEDIDOS_COM_CODIGO else {}
    if codigos:
        com_codigo = set(rc.smembers(f"ntfy:com_codigo:{de}") or ()) if hasattr(rc, "smembers") else set()
        for ant in abertos:
            ant_mid = ant["msgid"]
            if ant_mid == msgid or ant_mid in com_codigo:
                continue
            payload_ant = {
                "topic": de,
                "title": f"{de} · pedido [{codigos[ant_mid]}]",
                "message": _enunciado_sem_numero_de_card(ant["assunto"]),
                "actions": _acoes_botao_pedido(de, ant_mid, token_botao, chave_selo, prazo_selo),
                "sequence_id": ant_mid,
            }
            nid_ant = _publica_notificacao(url, token, payload_ant, _prazo_restante(limite, prazo))
            _registra_publicado(rc, de, nid_ant)
            _marca_com_codigo(rc, de, ant_mid)
    titulo = f"{de} · pedido [{codigos[msgid]}]" if msgid in codigos else f"{de} · pedido"
    payload: dict = {
        "topic": de,
        "title": titulo,
        "message": _enunciado_sem_numero_de_card(assunto),
        "actions": _acoes_botao_pedido(de, msgid, token_botao, chave_selo, prazo_selo),
    }
    if msgid:
        payload["sequence_id"] = msgid
    nid = _publica_notificacao(url, token, payload, _prazo_restante(limite, prazo))
    _registra_publicado(rc, de, nid)
    if msgid in codigos:
        _marca_com_codigo(rc, de, msgid)


def _notifica(rc: object, de: str, tipo: str, assunto: str, destinatarios: list, *, msgid: str = "") -> None:
    """Publica os avisos da carta dentro de um prazo so; a primeira falha para o resto, sem nova tentativa."""
    url, prazo = _config_notificacao()
    token = _token_notificacao()
    limite = time.monotonic() + prazo
    if tipo == "pedido":
        _notifica_pedido(rc, de, assunto, msgid, (url, token, prazo, limite))
        return
    for topico, titulo, mensagem in _avisos_da_carta(de, tipo, assunto, destinatarios):
        payload = {"topic": topico, "title": titulo, "message": mensagem}
        nid = _publica_notificacao(url, token, payload, _prazo_restante(limite, prazo))
        _registra_publicado(rc, topico, nid)


def _grava_carta_do_dono(rc: object, persona: str, campos: dict[str, str]) -> str:
    """Grava carta remetida pelo dono na caixa da cadeira e atualiza o indice de msgids."""
    existentes = {m["msgid"] for m in frias(rc, persona)}
    msgid = gerar_msgid(DONO, existentes, rc)
    entrada = {"id": msgid, "de": DONO, "ref": "", **campos}
    tecnico = rc.xadd(stream_key(persona), entrada)
    _registra_msgid(
        rc, msgid, persona, tecnico, DONO,
        tipo=campos.get("tipo", ""), assunto=campos.get("assunto", ""),
    )
    if campos.get("responde"):
        _registra_resposta(rc, DONO, msgid, campos["responde"])
        _fecha_pedido_aberto(rc, persona, campos["responde"])
    return msgid


def _processa_toque_botao(rc: object, persona: str, ev: dict, chave_ref: list[str | None]) -> bool:
    """Valida selo HMAC, coerencia do titulo e prazo local; grava uma carta por (pedido, resposta)."""
    titulo = str(ev.get("title") or "").strip()
    mensagem = str(ev.get("message") or "").strip()
    ev_id = str(ev.get("id") or "").strip()
    casou = _RE_SELO_CORPO.match(mensagem)
    if not casou:
        sys.stderr.write("aviso: toque descartado: selo nao confere (formato invalido).\n")
        return True
    pedido, resposta, prazo_txt, selo = casou.groups()
    prazo_ts = int(prazo_txt)
    if titulo.lower() not in _TITULOS_RESPOSTA_BOTAO[resposta]:
        sys.stderr.write("aviso: toque descartado: selo nao confere (titulo diverge da resposta).\n")
        return True
    if chave_ref[0] is None:
        try:
            chave_ref[0] = _chave_selo()
        except _NotificacaoFalhou as exc:
            sys.stderr.write(f"aviso: nao colhi as respostas do dono ({exc}); entregando as cartas ja na caixa.\n")
            return False
    esperado = _calcula_selo(chave_ref[0], persona, pedido, resposta, prazo_ts)
    if not hmac.compare_digest(selo.lower(), esperado):
        sys.stderr.write("aviso: toque descartado: selo nao confere.\n")
        return True
    if time.time() > prazo_ts:
        sys.stderr.write("aviso: toque descartado: prazo do selo venceu.\n")
        return True
    chave_toque = f"ntfy:toque:{pedido}:{resposta}"
    if not hasattr(rc, "set") or rc.set(chave_toque, ev_id, nx=True, ex=RETENCAO_INDICE_SEG):
        eh_sim = resposta == "sim"
        _grava_carta_do_dono(rc, persona, {
            "tipo": "resposta" if eh_sim else "recusa",
            "assunto": "respondido: sim" if eh_sim else "respondido: não",
            "responde": pedido,
            "corpo": "sim" if eh_sim else "não",
        })
    return True


def _processa_texto_do_dono(
    rc: object,
    persona: str,
    ev: dict,
    ctx: tuple[str, str, float, float, set[str]],
) -> bool:
    """Grava texto livre do dono ligado ao pedido aberto (ou pergunta qual quando ambiguo)."""
    url, token, prazo, limite, publicados = ctx
    titulo = str(ev.get("title") or "").strip()
    mensagem = str(ev.get("message") or "").strip()
    if not mensagem and not titulo:
        return True
    corpo_txt = mensagem or titulo
    assunto_txt = titulo or _assunto_do_corpo(corpo_txt)
    texto_busca = f"{titulo}\n{mensagem}" if (titulo and mensagem) else corpo_txt
    abertos = _pedidos_abertos_da_cadeira(rc, persona)
    if not abertos:
        _grava_carta_do_dono(rc, persona, {"tipo": "pedido", "assunto": assunto_txt, "responde": "", "corpo": corpo_txt})
        return True
    if len(abertos) == 1:
        _grava_carta_do_dono(
            rc, persona, {"tipo": "resposta", "assunto": assunto_txt, "responde": abertos[0]["msgid"], "corpo": corpo_txt}
        )
        return True
    codigos = _codigos_pedidos_abertos(abertos)
    casados = [mid for mid, cod in codigos.items() if _texto_cita_codigo(texto_busca, cod)]
    if len(casados) == 1:
        _grava_carta_do_dono(
            rc, persona, {"tipo": "resposta", "assunto": assunto_txt, "responde": casados[0], "corpo": corpo_txt}
        )
        return True
    linhas = [f"[{codigos[item['msgid']]}] {_enunciado_sem_numero_de_card(item['assunto'])}" for item in abertos]
    payload = {
        "topic": persona,
        "title": f"{persona} · qual pedido?",
        "message": "Qual pedido? Responda citando o código curto:\n" + "\n".join(linhas),
    }
    try:
        nid = _publica_notificacao(url, token, payload, _prazo_restante(limite, prazo))
    except _NotificacaoFalhou as exc:
        sys.stderr.write(f"aviso: nao colhi as respostas do dono ({exc}); entregando as cartas ja na caixa.\n")
        return False
    _registra_publicado(rc, persona, nid)
    if nid:
        publicados.add(nid)
    return True


def _colher_respostas_do_dono(rc: object, persona: str) -> None:
    """Colhe toques de botao e textos livres do dono no topico da cadeira antes da leitura quente."""
    url, prazo = _config_notificacao()
    limite = time.monotonic() + prazo
    try:
        token = _token_notificacao()
        cursor = rc.get(f"ntfy:cursor:{persona}") if hasattr(rc, "get") else None
        eventos = _busca_mensagens_ntfy(url, token, persona, cursor, prazo)
    except _NotificacaoFalhou as exc:
        sys.stderr.write(f"aviso: nao colhi as respostas do dono ({exc}); entregando as cartas ja na caixa.\n")
        return

    publicados = set(rc.smembers(f"ntfy:publicados:{persona}") or ()) if hasattr(rc, "smembers") else set()
    vistos = set(rc.smembers(f"ntfy:vistos:{persona}") or ()) if hasattr(rc, "smembers") else set()
    chave_ref: list[str | None] = [None]
    ctx_texto = (url, token, prazo, limite, publicados)

    for ev in eventos:
        if ev.get("event") != "message":
            continue
        ev_id = str(ev.get("id") or "").strip()
        if not ev_id:
            continue
        if ev_id in publicados or ev_id in vistos:
            _salva_cursor(rc, persona, ev_id)
            continue
        titulo = str(ev.get("title") or "").strip()
        mensagem = str(ev.get("message") or "").strip()
        eh_botao = ("fila-selo:" in mensagem) or titulo.lower().startswith("respondido:")
        processado = (
            _processa_toque_botao(rc, persona, ev, chave_ref)
            if eh_botao
            else _processa_texto_do_dono(rc, persona, ev, ctx_texto)
        )
        if not processado:
            return
        _marca_visto(rc, persona, ev_id)
        vistos.add(ev_id)
        _salva_cursor(rc, persona, ev_id)


def _fecha_carta_do_dono(rc: object, carta: dict, destinatarios: list, tecnico: str) -> bool:
    """Entrega a carta na PEL do grupo e a confirma (XACK+XDEL) se nao ha aviso a dar ou se ele saiu; devolve True se removeu da malha."""
    garante_grupo(rc, DONO)
    chave = stream_key(DONO)
    rc.xreadgroup(GRUPO, DONO, {chave: ">"}, count=500)
    if carta["tipo"] == "pedido":
        _registra_pedido_aberto(rc, carta["de"], carta.get("msgid", ""), carta.get("assunto", ""))
    if carta["tipo"] in TIPOS_QUE_NOTIFICAM:
        try:
            _notifica(rc, carta["de"], carta["tipo"], carta["assunto"], destinatarios, msgid=carta.get("msgid", ""))
        except _NotificacaoFalhou as exc:
            sys.stderr.write(f"aviso: a notificacao nao saiu ({exc}); a carta ficou pendurada na caixa do dono (`fila status dono`).\n")
            return False
    rc.xack(chave, GRUPO, tecnico)
    _apaga_carta(
        rc, chave, tecnico,
        de=carta.get("de", ""), msgid=carta.get("msgid", ""),
        tipo=carta.get("tipo", ""), assunto=carta.get("assunto", ""),
    )
    return True


def _assunto_do_corpo(corpo: str, limite: int = 120) -> str:
    """Primeira linha não vazia do corpo, normalizada e truncada ao limite."""
    for linha in corpo.splitlines():
        texto = " ".join(linha.split())
        if texto:
            return texto if len(texto) <= limite else texto[:limite - 3].rstrip() + "..."
    return ""


def _separa_destinatarios_e_corpo_pos(destinatarios: list, corpo_inicial: str = None):
    """Suporta `fila enviar <dest> "<msg>"`: quando nenhum `--corpo` foi
    passado e o ultimo argumento posicional nao e uma persona valida (mas os
    anteriores sao), separa-o como candidato a corpo posicional sem tocar stdin
    antes de validar os destinatarios."""
    if (
        not (corpo_inicial or "").strip()
        and len(destinatarios) >= 2
        and personas_validas() is not None
        and all(canoniza_persona(d) for d in destinatarios[:-1])
        and not canoniza_persona(destinatarios[-1])
        and not destinatarios[-1].startswith(("bot:", PREFIXO_ROTINA))
    ):
        return destinatarios[:-1], destinatarios[-1]
    return destinatarios, None


def _resolve_corpo_enviar(corpo_opt: str = None, corpo_pos: str = None) -> str:
    if (corpo_opt or "").strip():
        return corpo_opt
    corpo_stdin = ""
    try:
        if not sys.stdin.isatty():
            corpo_stdin = sys.stdin.read()
    except OSError:
        corpo_stdin = ""
    if corpo_stdin.strip():
        if corpo_pos is not None:
            valida_persona(corpo_pos)
        return corpo_stdin
    if corpo_pos is not None:
        return corpo_pos
    return corpo_stdin


def _valida_responde(rc, responde: str, eu: str = None):
    """Recusa `--responde` cujo msgid nao existe na malha."""
    if hasattr(rc, "get") and rc.get(f"msgid:{responde}") is not None:
        return
    caixas = []
    if eu:
        caixas.append(eu)
    for p in sorted(personas_validas() or set()):
        if p not in caixas:
            caixas.append(p)
    if _achar_na_malha(rc, responde, caixas):
        return
    _sair_recusa(1, "carta-inexistente", "fila enviar", responde, ato="enviar", fatos={"msgid": responde})


def _imprimir_enviados(
    enviados: list[tuple[str, str]],
    *,
    copia_dono_automatica: bool,
    dono_apagada: bool,
) -> None:
    for dest, msgid in enviados:
        if dest == DONO and dono_apagada:
            if not copia_dono_automatica:
                print(f"{msgid} (notificada ao dono; confirmada na entrega)")
            continue
        if dest == DONO and copia_dono_automatica:
            print(f"{msgid} (cópia pendurada na caixa do dono)")
            continue
        print(msgid)


def cmd_enviar(rc, eu: str, args):
    de = args.de or eu
    if de != eu:
        _sair_recusa(2, "remetente-divergente", "fila enviar", de, ato="enviar", fatos={"remetente": de})
    tipo = args.tipo or "pedido"
    if tipo not in TIPOS_VALIDOS:
        _sair_recusa(2, "tipo-invalido", "fila enviar", tipo, ato="enviar", fatos={"tipo": tipo})
    contestacao = tipo == TIPO_CONTESTACAO
    if contestacao and not args.ref:
        _sair_recusa(2, "ref-ausente", "fila enviar", "--tipo contestacao", ato="enviar")
    destinatarios = list(getattr(args, "destinatarios", None) or [args.destinatario])
    corpo_opt = getattr(args, "corpo_opt", None)
    destinatarios, corpo_pos = _separa_destinatarios_e_corpo_pos(destinatarios, corpo_opt)
    for dest in destinatarios:
        valida_persona(dest)
    valida_persona(de)
    # Grava sempre o nome canonico: a caixa e uma so, qualquer que seja a caixa
    # alta que o chamador digitou.
    destinatarios = list(dict.fromkeys(canoniza_persona(d) for d in destinatarios))
    de = canoniza_persona(de)
    # Todo handoff leva o dono, em copia unica, mesmo quando quem envia nao o nomeia (4521.r1).
    copia_dono_automatica = tipo == "handoff" and DONO not in destinatarios
    if copia_dono_automatica:
        destinatarios.append(DONO)
    if args.responde:
        _valida_responde(rc, args.responde, eu)

    corpo = _resolve_corpo_enviar(corpo_opt, corpo_pos)
    if not corpo.strip():
        sys.stderr.write("erro: fundamento vazio (corpo em stdin)\n" if contestacao else "erro: corpo vazio\n")
        sys.exit(1)
    assunto = (args.assunto or "").strip() or _assunto_do_corpo(corpo)

    tecnico_do_dono = None
    msgid_do_dono = ""
    enviados: list[tuple[str, str]] = []
    for dest in destinatarios:
        stream = stream_key(dest)
        existentes = {m["msgid"] for m in frias(rc, dest)}
        msgid = gerar_msgid(de, existentes, rc)
        tecnico = rc.xadd(stream, {
            "id": msgid, "de": de, "tipo": tipo, "assunto": assunto,
            "ref": args.ref or "", "responde": args.responde or "", "corpo": corpo,
        })
        _registra_msgid(rc, msgid, dest, tecnico, de, tipo=tipo, assunto=assunto)
        if args.responde:
            _registra_resposta(rc, de, msgid, args.responde)
        if dest == DONO:
            tecnico_do_dono = tecnico
            msgid_do_dono = msgid
        enviados.append((dest, msgid))

    # A notificacao roda depois de gravar nas caixas (4521.r5): falha dela nao falha o envio.
    dono_apagada = False
    if tecnico_do_dono is not None:
        dono_apagada = _fecha_carta_do_dono(
            rc,
            {"de": de, "tipo": tipo, "assunto": assunto, "msgid": msgid_do_dono},
            destinatarios,
            tecnico_do_dono,
        )

    _imprimir_enviados(enviados, copia_dono_automatica=copia_dono_automatica, dono_apagada=dono_apagada)

    # responder uma carta da propria caixa ja a da por tratada (at-least-once: ack apos XADD).
    if args.responde:
        for mid, res in tratar(rc, eu, [args.responde]):
            if res == "tratada":
                sys.stderr.write(f"responde: {mid} tratada\n")
            elif res.startswith("ja tratada"):
                sys.stderr.write(f"responde: {mid} ja estava tratada\n")
            elif res == "nao existe":
                for dest in destinatarios:
                    achou = _achar_na_malha(rc, mid, [dest])
                    if achou and (canoniza_persona(achou[2].get("de", "")) or achou[2].get("de", "")) == eu:
                        tratar(rc, dest, [mid])


# ---------- micropublicacao no servico de eventos (#4463) ----------
DESTINO_EVENTOS = "componente:eventos"
EVENTOS_MAX_TENTATIVAS = 3
EVENTOS_RETRY_ESPERA_S = 0.2
_MAPA_TIPO_EVENTOS: dict[str, str] = {
    "resposta": "afirmacao",
    "minuta": "afirmacao",
    "demanda": "pedido",
}


def _eh_chave_ficha(valor: str) -> bool:
    from descanso.publicar import RE_CHAVE_DE_FICHA

    if RE_CHAVE_DE_FICHA.fullmatch(valor):
        return True
    validas = personas_validas() or set()
    return valor in validas


def _dedup_lista_eventos(itens: list[str], flag: str, limite: int) -> list[str]:
    vistos: set[str] = set()
    saida: list[str] = []
    for bruto in itens:
        if not isinstance(bruto, str) or not bruto.strip():
            sys.stderr.write(f"erro: {flag} não aceita item vazio\n")
            sys.exit(2)
        item = bruto.strip()
        if len(item) > limite:
            sys.stderr.write(f"erro: item de {flag} passa do limite de {limite} caracteres ({len(item)})\n")
            sys.exit(2)
        if item not in vistos:
            vistos.add(item)
            saida.append(item)
    return saida


def _resolve_quem_eventos(args) -> str:
    de_arg = (getattr(args, "de", None) or "").strip()
    if de_arg.startswith(("bot:", PREFIXO_ROTINA)):
        sys.stderr.write(f'erro: --de "{de_arg}" não pode enviar para {DESTINO_EVENTOS}\n')
        sys.exit(2)
    pf_cadeira = os.environ.get("PF_CADEIRA", "").strip()
    if not pf_cadeira:
        sid = (
            getattr(args, "sessao_id", None)
            or os.environ.get("PF_SESSAO", "")
            or os.environ.get("PLATAFIRMA_SESSAO_ID", "")
            or os.environ.get("PF_SESSAO_ID", "")
        ).strip()
        if sid and sid != "-":
            msg = (
                f"PF_CADEIRA ausente na sessão {sid}: "
                "reabra com monta_sessao(cadeira=<slug>)"
            )
        else:
            msg = "sem cadeira na sessão (PF_CADEIRA ausente): reabra com monta_sessao(cadeira=<slug>)"
        sys.stderr.write(f"erro: {msg}\n")
        sys.exit(3)
    validas = personas_validas()
    if validas is None:
        sys.stderr.write(
            f"erro: nao consegui ler as personas da casa nova ({ABERTURA}) — "
            "sem elas nao ha remetente valido. Aponte PF_CASA_RAIZ.\n"
        )
        sys.exit(2)
    quem = canoniza_persona(pf_cadeira)
    if not quem:
        sys.stderr.write(f"erro: PF_CADEIRA fora do roster: {pf_cadeira}\n")
        sys.exit(2)
    for flag, valor in (("--eu", getattr(args, "eu", None)), ("--de", getattr(args, "de", None))):
        if valor and valor.strip():
            v_canon = canoniza_persona(valor.strip()) or valor.strip()
            if v_canon != quem:
                sys.stderr.write(f'erro: {flag} "{valor}" diverge de PF_CADEIRA ({quem})\n')
                sys.exit(2)
    return quem


def _separa_eventos_e_corpo_pos(destinatarios: list[str], corpo_opt: str | None) -> str | None:
    if destinatarios[0] != DESTINO_EVENTOS or len(destinatarios) > 2:
        sys.stderr.write(f"erro: {DESTINO_EVENTOS} não pode ser misturado com outros destinatários\n")
        sys.exit(2)
    if len(destinatarios) == 1:
        return None
    segundo = destinatarios[1]
    if (
        (corpo_opt or "").strip()
        or segundo == DESTINO_EVENTOS
        or canoniza_persona(segundo)
        or segundo.startswith(("bot:", PREFIXO_ROTINA))
    ):
        sys.stderr.write(f"erro: {DESTINO_EVENTOS} não pode ser misturado com outros destinatários\n")
        sys.exit(2)
    return segundo


def _resolve_corpo_eventos(corpo_opt: str | None, corpo_pos: str | None) -> str:
    if (corpo_opt or "").strip():
        return corpo_opt
    corpo_stdin = ""
    try:
        if not sys.stdin.isatty():
            corpo_stdin = sys.stdin.read()
    except OSError:
        corpo_stdin = ""
    if corpo_stdin.strip():
        return corpo_stdin
    if corpo_pos is not None:
        return corpo_pos
    return corpo_stdin


def _resolve_atribuicao_eventos(
    args: argparse.Namespace, cadeira: str, cita: str | None, apoios: list[str], limite: int
) -> str:
    quem_raw = getattr(args, "quem", None)
    if quem_raw is None:
        return cadeira
    quem_limpo = quem_raw.strip()
    if not quem_limpo:
        sys.stderr.write("erro: --quem não aceita valor vazio\n")
        sys.exit(2)
    if len(quem_limpo) > limite:
        sys.stderr.write(f"erro: --quem passa do limite de {limite} caracteres ({len(quem_limpo)})\n")
        sys.exit(2)
    if quem_limpo == cadeira or canoniza_persona(quem_limpo) == cadeira or quem_limpo == f"persona:{cadeira}":
        return cadeira
    if quem_limpo == "porta":
        if not apoios:
            sys.stderr.write(f"erro: --quem porta para {DESTINO_EVENTOS} exige ao menos um --apoio\n")
            sys.exit(2)
        return "porta"
    if not cita:
        sys.stderr.write(f'erro: --quem "{quem_limpo}" diverge de PF_CADEIRA ({cadeira}) e exige --cita\n')
        sys.exit(2)
    return quem_limpo


def _resolve_destinatarios_eventos(args: argparse.Namespace, limite: int) -> list[str]:
    brutos = list(getattr(args, "destinatario_evento", None) or [])
    if not brutos:
        return [DESTINO_EVENTOS]
    limpos = _dedup_lista_eventos(brutos, "--destinatario", limite)
    for item in limpos:
        if not _eh_chave_ficha(item):
            sys.stderr.write(f'erro: --destinatario "{item}" não é chave de ficha (<classe>:<slug> ou persona)\n')
            sys.exit(2)
    return limpos


def _entregar_ou_guardar(gravador, msg, origem: str, payload: dict | None) -> None:
    """Publica a mensagem e, se o banco seguir mudo depois das tentativas, guarda o evento para o sinal entregar.

    Levanta `Recusada` ou `SemDestino` quando repetir não adianta, e `BancoMudo` quando nem o disco aceitou o evento.
    """
    from descanso.guardados import EventosGuardados
    from descanso.publicar import PRODUTOR_DA_FILA, BancoMudo

    for tentativa in range(1, EVENTOS_MAX_TENTATIVAS + 1):
        try:
            gravador.gravar(msg, produtor=PRODUTOR_DA_FILA, origem=origem, payload=payload)
            return
        except BancoMudo as erro:
            mudo = erro
        if tentativa < EVENTOS_MAX_TENTATIVAS:
            time.sleep(EVENTOS_RETRY_ESPERA_S * tentativa)
    try:
        EventosGuardados().guardar(
            gravador.evento_de(msg, produtor=PRODUTOR_DA_FILA, origem=origem, payload=payload))
    except OSError as erro:
        raise BancoMudo(f"{mudo}; o evento também não pôde ser guardado: {erro}") from erro
    sys.stderr.write(f"aviso: {mudo}; o evento ficou guardado e será entregue quando o banco responder\n")


def cmd_enviar_eventos(args):
    from descanso.publicar import (
        ENUNCIADO_MAXIMO,
        RELACOES,
        TEXTO_MAXIMO,
        TIPOS,
        GravadorEventos,
        Mensagem,
        Recusada,
        SemDestino,
        nova_origem_da_fila,
        resolver_eventos_api,
    )

    destinatarios = list(getattr(args, "destinatarios", None) or [args.destinatario])
    corpo_opt = getattr(args, "corpo_opt", None)
    corpo_pos = _separa_eventos_e_corpo_pos(destinatarios, corpo_opt)
    cadeira = _resolve_quem_eventos(args)

    tipo_raw = (args.tipo or "").strip()
    if not tipo_raw:
        tipo = "afirmacao"
    elif tipo_raw in TIPOS:
        tipo = tipo_raw
    elif tipo_raw in _MAPA_TIPO_EVENTOS:
        tipo = _MAPA_TIPO_EVENTOS[tipo_raw]
    else:
        validos = ", ".join(sorted(set(TIPOS) | set(_MAPA_TIPO_EVENTOS)))
        sys.stderr.write(f"erro: tipo invalido para {DESTINO_EVENTOS}: {tipo_raw}\n  validos: {validos}\n")
        sys.exit(2)

    responde_a = (args.responde or "").strip() or None
    ref_val = (args.ref or "").strip() or None
    relacao = (getattr(args, "relacao", None) or "").strip() or None
    cita = (getattr(args, "cita", None) or "").strip() or None

    if tipo == "contestacao" and not responde_a and not ref_val:
        sys.stderr.write("erro: --tipo contestacao para componente:eventos exige --responde ou --ref\n")
        sys.exit(2)
    if relacao is not None:
        if relacao not in RELACOES:
            sys.stderr.write(f"erro: --relacao fora de {', '.join(RELACOES)}: {relacao}\n")
            sys.exit(2)
        if not responde_a:
            sys.stderr.write("erro: --relacao exige --responde\n")
            sys.exit(2)

    corpo = _resolve_corpo_eventos(corpo_opt, corpo_pos).strip()
    if not corpo:
        sys.stderr.write("erro: corpo vazio\n")
        sys.exit(2)
    assunto = (args.assunto or "").strip()
    enunciado = f"{assunto}\n\n{corpo}" if assunto else corpo
    if len(enunciado) > ENUNCIADO_MAXIMO:
        sys.stderr.write(f"erro: enunciado passa do limite de {ENUNCIADO_MAXIMO} caracteres ({len(enunciado)})\n")
        sys.exit(2)

    etiquetas = _dedup_lista_eventos(list(getattr(args, "etiqueta", None) or []), "--etiqueta", TEXTO_MAXIMO)
    apoios = _dedup_lista_eventos(list(getattr(args, "apoio", None) or []), "--apoio", TEXTO_MAXIMO)
    quem = _resolve_atribuicao_eventos(args, cadeira, cita, apoios, TEXTO_MAXIMO)
    destinatarios_msg = _resolve_destinatarios_eventos(args, TEXTO_MAXIMO)

    if ref_val:
        if _eh_chave_ficha(ref_val):
            sobre, payload = ref_val, None
        else:
            sobre, payload = destinatarios_msg[0], {"ref": ref_val}
    else:
        sobre, payload = destinatarios_msg[0], None

    for nome, valor in (("sobre", sobre), ("--cita", cita), ("--responde", responde_a)):
        if valor is not None and len(valor) > TEXTO_MAXIMO:
            sys.stderr.write(f"erro: {nome} passa do limite de {TEXTO_MAXIMO} caracteres ({len(valor)})\n")
            sys.exit(2)

    agora = datetime.now(timezone.utc).replace(microsecond=0)
    ts_iso = agora.isoformat(timespec="seconds").replace("+00:00", "Z")
    origem = nova_origem_da_fila(cadeira, agora)
    correlacao = (os.environ.get("PF_SESSAO") or "").strip() or None
    if correlacao == "-":
        correlacao = None

    dado: dict = {
        "enunciado": enunciado,
        "quem": quem,
        "destinatario": destinatarios_msg,
        "tipo-de-mensagem": tipo,
        "ocorrido_em": ts_iso,
        "sobre": sobre,
        "etiqueta": etiquetas,
        "apoio": apoios,
    }
    if cita is not None:
        dado["cita"] = cita
    if responde_a is not None:
        dado["responde-a"] = responde_a
    if relacao is not None:
        dado["relacao-com-a-anterior"] = relacao

    try:
        msg = Mensagem.de_dict(dado, sessao=correlacao)
    except Recusada as erro:
        sys.stderr.write(f"erro: {erro}\n")
        sys.exit(2)

    try:
        url, token = resolver_eventos_api()
    except SemDestino as erro:
        sys.stderr.write(f"erro: {erro}\n")
        sys.exit(3)

    try:
        _entregar_ou_guardar(GravadorEventos(url=url, token=token), msg, origem, payload)
    except Recusada as erro:
        sys.stderr.write(f"erro: {erro}\n")
        sys.exit(2)
    except SemDestino as erro:
        sys.stderr.write(f"erro: {erro} (origem={origem})\n")
        sys.exit(3)
    print(origem)


# ---------- carta de rotina (#3884) ----------
# A rotina e ficha da raiz de classe rotina: nao tem sessao, nao tem
# caixa e nao e persona. Assina como `rotina:<slug>`, o mesmo ator que a rotina grava nos eventos, e
# so de dentro do proprio `ops despachar rotina <slug>`, que poe o slug em PF_ROTINA_SLUGS no ambiente do
# filho: o remetente segue sem se forjar, porque a porta nao deixa sessao definir PF_*. Resposta
# a rotina nao existe: quem responde e a cadeira dona, e a carta diz qual.
PREFIXO_ROTINA = "rotina:"
# cartas ja gravadas na malha com o nome antigo: so leitura, para nao tratar o remetente como persona
PREFIXO_ROTINA_ANTIGO = "automacao:"


def remetente_rotina(de: str):
    """O slug da rotina que assina, se `de` e `rotina:<slug>` e o processo roda dentro dela; senao sai 1."""
    slug = de[len(PREFIXO_ROTINA):]
    cadeia = [s for s in os.environ.get("PF_ROTINA_SLUGS", "").split(",") if s]
    if not slug or slug not in cadeia:
        sys.stderr.write(f'erro: --de "{de}" so vale dentro de `ops despachar rotina {slug or "<slug>"}` '
                         "— remetente nao se forja.\n")
        sys.exit(1)
    return slug


def cmd_enviar_rotina(rc, args):
    de = PREFIXO_ROTINA + remetente_rotina(args.de)
    tipo = args.tipo or "pedido"
    destinatarios = list(getattr(args, "destinatarios", None) or [args.destinatario])
    corpo_opt = getattr(args, "corpo_opt", None)
    destinatarios, corpo_pos = _separa_destinatarios_e_corpo_pos(destinatarios, corpo_opt)
    for dest in destinatarios:
        valida_persona(dest)
    destinatarios = [canoniza_persona(d) for d in destinatarios]
    corpo = _resolve_corpo_enviar(corpo_opt, corpo_pos)
    if not corpo.strip():
        sys.stderr.write("erro: corpo vazio\n")
        sys.exit(1)
    assunto = (args.assunto or "").strip() or _assunto_do_corpo(corpo)
    if args.responde:
        _valida_responde(rc, args.responde)
    for dest in destinatarios:
        existentes = {m["msgid"] for m in frias(rc, dest)}
        msgid = gerar_msgid(de.replace(":", "-"), existentes, rc)
        tecnico = rc.xadd(stream_key(dest), {
            "id": msgid, "de": de, "tipo": tipo, "assunto": assunto,
            "ref": args.ref or "", "responde": args.responde or "", "corpo": corpo,
        })
        _registra_msgid(rc, msgid, dest, tecnico, de, tipo=tipo, assunto=assunto)
        if args.responde:
            _registra_resposta(rc, de, msgid, args.responde)
        print(msgid)


# ---------- contestar ----------
# Quem manda a contestacao pela face e o dono: a porta abre a chamada da face sem cadeira e com o `sub` dele em
# PF_SUJEITO, e entrega o fundamento em PF_FUNDAMENTO (R22). Chamada por cadeira, o remetente e a cadeira e o
# fundamento vem no stdin, como no `enviar`. O destinatario e a cadeira que configurou o indicador (R24).
REMETENTE_DA_FACE = "dono"


def cmd_contestar(rc, args):
    cadeira = os.environ.get("PF_CADEIRA", "").strip()
    if cadeira:
        valida_persona(cadeira)
        de = canoniza_persona(cadeira)
    elif os.environ.get("PF_SUJEITO", "").strip():
        de = REMETENTE_DA_FACE
    else:
        _sair_recusa(4, "nao-autorizado", "fila contestar", "(ausente)", ato="contestar")
    indicador = (args.indicador or "").strip()
    if not indicador:
        _sair_recusa(2, "argumento-ausente", "fila contestar", "(ausente)", ato="contestar", fatos={"argumento": "--indicador"})
    valida_persona(args.destinatario)
    para = canoniza_persona(args.destinatario)
    fundamento = (os.environ.get("PF_FUNDAMENTO") or "").strip()
    if not fundamento and not sys.stdin.isatty():
        fundamento = sys.stdin.read().strip()
    if not fundamento:
        _sair_recusa(2, "corpo-vazio", "fila contestar", "(ausente)", ato="contestar")
    existentes = {m["msgid"] for m in frias(rc, para)}
    msgid = gerar_msgid(de, existentes, rc)
    assunto_cont = f"contestacao do indicador: {indicador}"
    tecnico = rc.xadd(stream_key(para), {
        "id": msgid, "de": de, "tipo": TIPO_CONTESTACAO, "assunto": assunto_cont,
        "ref": indicador, "responde": "", "corpo": fundamento,
    })
    _registra_msgid(rc, msgid, para, tecnico, de, tipo=TIPO_CONTESTACAO, assunto=assunto_cont)
    print(json.dumps({"msgid": msgid, "de": de, "para": para, "tipo": TIPO_CONTESTACAO, "indicador": indicador},
                     ensure_ascii=False))


class _ErroParseFila(Exception):
    """Erro de sintaxe de argparse capturado sem despejar manual em inglês."""


class _ParserFila(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _ErroParseFila(message)


ATOS_FILA = (
    "status",
    "ler",
    "listar",
    "tratar",
    "enviar",
    "trocar",
    "tipos",
    "contestar",
)
_FORMAS_CLASSE_BALDE = frozenset({"listar", "trocar"})
_FORMAS_RETIRADAS_LOUSA = frozenset({"criar", "apagar", "ver", "item", "corpo", "fez"})
_CLASSES_LOUSA = frozenset({"lousa"})
_FORMAS_BALDE = frozenset({"listar", "ler", "enviar", "trocar", "tratar"})


def _carregar_modulo_lousa():
    pasta_fila = os.path.dirname(os.path.realpath(__file__))
    if pasta_fila not in sys.path:
        sys.path.insert(0, pasta_fila)
    import lousa as modulo_lousa

    return modulo_lousa


def _carregar_modulo_baldes():
    pasta_fila = os.path.dirname(os.path.realpath(__file__))
    if pasta_fila not in sys.path:
        sys.path.insert(0, pasta_fila)
    import baldes as modulo_baldes

    return modulo_baldes


def _separar_ato_e_prefixo(argv: list[str]) -> tuple[str | None, list[str], list[str], str | None]:
    prefixo: list[str] = []
    primeira_flag_desconhecida: str | None = None
    idx = 0
    while idx < len(argv):
        tok = argv[idx]
        if tok in ("--eu", "--sessao-id"):
            prefixo.extend(argv[idx : idx + 2])
            idx += 2
            continue
        if tok.startswith(("--eu=", "--sessao-id=")):
            prefixo.append(tok)
            idx += 1
            continue
        if tok.startswith("-"):
            if primeira_flag_desconhecida is None:
                primeira_flag_desconhecida = tok
            idx += 1
            continue
        return tok, argv[idx + 1 :], prefixo, primeira_flag_desconhecida
    return None, [], prefixo, primeira_flag_desconhecida


def _despachar_lousa_ou_variante(ato: str, resto: list[str], prefixo: list[str]) -> int | None:
    if ato == "listar":
        if not resto or resto[0].startswith("-"):
            return _carregar_modulo_baldes().executar_forma_balde("listar", [*prefixo, *resto])
        if resto[0] in ("balde", "baldes"):
            return _carregar_modulo_baldes().executar_forma_balde("listar", [*prefixo, *resto[1:]])
    if ato in _FORMAS_BALDE and resto and resto[0] == "balde":
        return _carregar_modulo_baldes().executar_forma_balde(ato, [*prefixo, *resto[1:]])
    if ato in _FORMAS_RETIRADAS_LOUSA:
        return _carregar_modulo_lousa().executar_forma_lousa(ato, resto)
    if ato in _FORMAS_CLASSE_BALDE:
        return _carregar_modulo_lousa().executar_forma_lousa(ato, resto)
    if ato == "ler" and resto and resto[0] in _CLASSES_LOUSA:
        return _carregar_modulo_lousa().executar_forma_lousa("ler", resto)
    return None


def build_parser():
    ap = _ParserFila(prog="fila", add_help=False)
    ap.add_argument("--eu", default=None)
    ap.add_argument("--sessao-id", dest="sessao_id", default=None)
    sub = ap.add_subparsers(dest="verbo", parser_class=_ParserFila)

    p_status = sub.add_parser("status", add_help=False)
    p_status.add_argument("persona", nargs="?", default=None)
    p_status.add_argument("--todas", action="store_true")
    p_status.add_argument("--json", action="store_true")
    p_status.add_argument("--eu", default=None)
    p_status.add_argument("--sessao-id", dest="sessao_id", default=None)

    p_ler = sub.add_parser("ler", add_help=False)
    p_ler.add_argument("persona", nargs="?", default=None)
    p_ler.add_argument("remetente", nargs="?", default=None)
    p_ler.add_argument("--tudo", nargs="?", const=True, default=False)
    p_ler.add_argument("--desde", default=None)
    p_ler.add_argument("--remetente", "--de", dest="remetente_opt", default=None)
    p_ler.add_argument("--para", dest="para_opt", default=None)
    p_ler.add_argument("--todas", action="store_true")
    p_ler.add_argument("--penduradas", action="store_true")
    p_ler.add_argument("--enviadas", action="store_true")
    p_ler.add_argument("--id", dest="msgid", default=None)
    p_ler.add_argument("--ids", action="store_true")
    p_ler.add_argument("--json", action="store_true")
    p_ler.add_argument("--eu", default=None)
    p_ler.add_argument("--sessao-id", dest="sessao_id", default=None)

    p_tratar = sub.add_parser("tratar", add_help=False)
    p_tratar.add_argument("msgids", nargs="*")
    p_tratar.add_argument("--caixa", dest="persona", default=None)
    p_tratar.add_argument("--de", "--remetente", dest="de", default=None)
    p_tratar.add_argument("--tipo", default=None)
    p_tratar.add_argument("--assunto", default=None)
    p_tratar.add_argument("--ate", default=None)
    p_tratar.add_argument("--eu", default=None)
    p_tratar.add_argument("--sessao-id", dest="sessao_id", default=None)

    p_tipos = sub.add_parser("tipos", add_help=False)
    p_tipos.add_argument("--eu", default=None)

    p_enviar = sub.add_parser("enviar", add_help=False)
    p_enviar.add_argument("destinatarios", nargs="+", metavar="destinatario")
    p_enviar.add_argument("--de", default=None)
    p_enviar.add_argument("--quem", default=None)
    p_enviar.add_argument("--destinatario", dest="destinatario_evento", action="append", default=[])
    p_enviar.add_argument("--tipo", default=None)
    p_enviar.add_argument("--assunto", default=None)
    p_enviar.add_argument("--corpo", "-m", dest="corpo_opt", default=None)
    p_enviar.add_argument("--stdin", action="store_true", default=False)
    p_enviar.add_argument("--ref", default=None)
    p_enviar.add_argument("--responde", default=None)
    p_enviar.add_argument("--etiqueta", action="append", default=[])
    p_enviar.add_argument("--apoio", action="append", default=[])
    p_enviar.add_argument("--cita", default=None)
    p_enviar.add_argument("--relacao", default=None)
    p_enviar.add_argument("--eu", default=None)
    p_enviar.add_argument("--sessao-id", dest="sessao_id", default=None)

    p_contestar = sub.add_parser("contestar", add_help=False)
    p_contestar.add_argument("destinatario")
    p_contestar.add_argument("--indicador", default=None)

    return ap


def _extrair_ato_candidato_fila(argv: list[str]) -> tuple[str | None, str | None]:
    idx = 0
    primeira_flag_desconhecida: str | None = None
    while idx < len(argv):
        tok = argv[idx]
        if tok in ("--eu", "--sessao-id"):
            idx += 2
            continue
        if tok.startswith(("--eu=", "--sessao-id=")):
            idx += 1
            continue
        if tok.startswith("-"):
            if primeira_flag_desconhecida is None:
                primeira_flag_desconhecida = tok
            idx += 1
            continue
        return tok, primeira_flag_desconhecida
    return None, primeira_flag_desconhecida


def uso(codigo: int = 2, ato: str | None = None):
    _lib_ajuda = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "lib")
    if _lib_ajuda not in sys.path:
        sys.path.insert(0, _lib_ajuda)
    from ajuda.servir import atender_ajuda_se_pedida, recusar_uso  # noqa: PLC0415

    if codigo == 0:
        rc = atender_ajuda_se_pedida("fila", [ato, "--help"] if ato else ["--help"])
        sys.exit(0 if rc is None else rc)
    sys.exit(recusar_uso("fila", ato or "status"))


def main():
    _lib_ajuda = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "lib")
    if _lib_ajuda not in sys.path:
        sys.path.insert(0, _lib_ajuda)
    from ajuda.servir import (  # noqa: PLC0415
        DetalheRecusaUso,
        atender_ajuda_se_pedida,
        recusar_ato,
        recusar_flag,
        recusar_uso,
    )

    argv = sys.argv[1:]
    rc_ajuda = atender_ajuda_se_pedida("fila", argv)
    if rc_ajuda is not None:
        sys.exit(rc_ajuda)

    ato_cand, resto_ato, prefixo_global, flag_antes = _separar_ato_e_prefixo(argv)
    if ato_cand is None:
        if flag_antes is not None:
            sys.exit(recusar_flag("fila", None, flag_antes))
        sys.exit(recusar_uso("fila", "status"))
    if flag_antes is not None:
        sys.exit(recusar_flag("fila", ato_cand if ato_cand in ATOS_FILA else None, flag_antes))
    rc_lousa = _despachar_lousa_ou_variante(ato_cand, resto_ato, prefixo_global)
    if rc_lousa is not None:
        sys.exit(rc_lousa)
    if ato_cand not in ATOS_FILA:
        sys.exit(recusar_ato("fila", ato_cand))

    ap = build_parser()
    try:
        args, _resto = ap.parse_known_args(argv)
    except _ErroParseFila as exc:
        msg_exc = str(exc)
        prefixo_req = "the following arguments are required: "
        if msg_exc.startswith(prefixo_req):
            falt = msg_exc[len(prefixo_req):].strip()
            _sair_recusa(2, "argumento-ausente", f"fila {ato_cand}", " ".join(argv[1:]), ato=ato_cand, fatos={"argumento": falt})
        if "expected one argument" in msg_exc:
            m_opt = re.search(r"argument ([^:]+): expected one argument", msg_exc)
            _sair_recusa(2, "argumento-ausente", f"fila {ato_cand}", " ".join(argv[1:]), ato=ato_cand, fatos={"argumento": m_opt.group(1).strip() if m_opt else "<valor>"})
        sys.exit(recusar_uso("fila", ato_cand, DetalheRecusaUso(recebido=" ".join(argv[1:]) or None, regra=msg_exc)))
    if _resto:
        resto_limpo = []
        idx = 0
        while idx < len(_resto):
            tok = _resto[idx]
            if tok == "--eu" and idx + 1 < len(_resto):
                if not getattr(args, "eu", None):
                    args.eu = _resto[idx + 1]
                idx += 2
                continue
            if tok.startswith("--eu="):
                if not getattr(args, "eu", None):
                    args.eu = tok.split("=", 1)[1]
                idx += 1
                continue
            if tok == "--sessao-id" and idx + 1 < len(_resto):
                if not getattr(args, "sessao_id", None):
                    args.sessao_id = _resto[idx + 1]
                idx += 2
                continue
            if tok.startswith("--sessao-id="):
                if not getattr(args, "sessao_id", None):
                    args.sessao_id = tok.split("=", 1)[1]
                idx += 1
                continue
            if tok.startswith("-"):
                sys.exit(recusar_flag("fila", ato_cand, tok))
            resto_limpo.append(tok)
            idx += 1
        _resto = resto_limpo
    if not args.verbo:
        sys.exit(recusar_uso("fila", ato_cand))
    if args.verbo == "ler":
        if getattr(args, "remetente_opt", None):
            args.remetente = args.remetente_opt
        elif isinstance(args.tudo, str):
            if not args.remetente:
                args.remetente = args.tudo
            args.tudo = True
        elif not args.remetente and _resto:
            args.remetente = _resto[0]
        elif (
            args.desde
            and args.persona
            and not args.remetente
            and "--desde" in argv
        ):
            # `fila ler --desde <data> <remetente>` sem `<persona>` antes de `--desde`:
            # o unico posicional depois de `--desde <data>` e o filtro de remetente.
            idx_desde = argv.index("--desde")
            pos_antes = [
                t for t in argv[1:idx_desde]
                if not t.startswith("-")
            ]
            if not pos_antes and argv[idx_desde + 2:] and argv[idx_desde + 2] == args.persona:
                args.remetente = args.persona
                args.persona = None
    # `tipos` responde ANTES de tocar a malha: e info estatica e deve funcionar offline.
    if args.verbo == "tipos":
        sys.stdout.write("\n".join(sorted(TIPOS_VALIDOS)) + "\n")
        sys.exit(0)
    if args.verbo == "enviar":
        destinatarios = list(getattr(args, "destinatarios", None) or [args.destinatario])
        tem_flag_micropub = bool(
            getattr(args, "etiqueta", None)
            or getattr(args, "apoio", None)
            or getattr(args, "cita", None)
            or getattr(args, "relacao", None)
            or getattr(args, "quem", None) is not None
            or getattr(args, "destinatario_evento", None)
        )
        if DESTINO_EVENTOS in destinatarios:
            cmd_enviar_eventos(args)
            return
        if tem_flag_micropub:
            _sair_recusa(
                2,
                "combinacao-invalida",
                "fila enviar",
                destinatarios[0],
                ato="enviar",
                fatos={
                    "opcoes": ["--etiqueta/--apoio/--cita/--relacao/--quem/--destinatario", destinatarios[0]],
                    "motivo_conflito": f"só valem com destinatário {DESTINO_EVENTOS}",
                },
            )
        if args.tipo and args.tipo not in TIPOS_VALIDOS:
            _sair_recusa(2, "tipo-invalido", "fila enviar", args.tipo, ato="enviar", fatos={"tipo": args.tipo})
        for dest in destinatarios:
            if dest.startswith(PREFIXO_ROTINA):
                _sair_recusa(1, "destinatario-inexistente", "fila enviar", dest, ato="enviar", fatos={"destinatario": dest})
        if (args.de or "").startswith(PREFIXO_ROTINA):
            # a rotina chega sem cadeira: o remetente se resolve no ato, e nao por resolve_eu
            rc = r_conn()
            try:
                rc.ping()
            except redis.exceptions.RedisError:
                _sair_recusa(
                    3,
                    "malha-indisponivel",
                    "fila enviar",
                    f"{REDIS_HOST}:{REDIS_PORT}",
                    ato="enviar",
                    falha_crua={"origem": "rede", "parte": "valkey"},
                )
            cmd_enviar_rotina(rc, args)
            return
    if args.verbo == "tratar":
        filtros_t = {k: getattr(args, k, None) for k in ("de", "tipo", "assunto", "ate")}
        if not args.msgids and not any(filtros_t.values()):
            sys.exit(recusar_uso(
                "fila",
                "tratar",
                DetalheRecusaUso(
                    codigo="argumento-ausente",
                    onde="fila tratar",
                    recebido="(ausente)",
                    regra="fila tratar exige ao menos um msgid ou um seletor (--de, --tipo, --assunto, --ate)",
                    cura="Passe ao menos um msgid (de `fila ler`) ou o seletor --de/--tipo/--assunto/--ate.",
                ),
            ))
    if args.verbo == "contestar":
        # a face chega sem cadeira: o remetente se resolve dentro do ato, e nao por resolve_eu
        rc = r_conn()
        try:
            rc.ping()
        except redis.exceptions.RedisError:
            _sair_recusa(
                3,
                "malha-indisponivel",
                "fila contestar",
                f"{REDIS_HOST}:{REDIS_PORT}",
                ato="contestar",
                falha_crua={"origem": "rede", "parte": "valkey"},
            )
        cmd_contestar(rc, args)
        return
    if args.verbo == "status":
        eu = _resolver_identidade_status(args)
    elif args.verbo == "ler":
        eu = _resolver_identidade_ler(args)
    else:
        eu = resolve_eu(args)
    rc = r_conn()
    try:
        rc.ping()
    except redis.exceptions.RedisError:
        _sair_recusa(
            3,
            "malha-indisponivel",
            f"fila {args.verbo}",
            f"{REDIS_HOST}:{REDIS_PORT}",
            ato=args.verbo,
            falha_crua={"origem": "rede", "parte": "valkey"},
        )

    so_leitura(eu, args)

    if args.verbo == "status":
        cmd_status(rc, eu, args)
    elif args.verbo == "ler":
        cmd_ler(rc, eu, args)
    elif args.verbo == "tratar":
        cmd_tratar(rc, eu, args)
    elif args.verbo == "enviar":
        cmd_enviar(rc, eu, args)
    else:
        uso(2)


if __name__ == "__main__":
    main()
