"""Traduções adicionais das exportações (canais, design, Workspace, NotebookLM) e motivos sem interesse."""
from __future__ import annotations

import hashlib
import html
import json
import re
import zipfile
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import IO, Any

from conversas import exportacoes
from conversas.comum import (
    SOBRE_CLAUDE,
    SOBRE_GEMINI,
    SOBRE_POSTO,
    Fala,
    Sinal,
    desdobrar_chamada,
    ler_instante,
    sem_a_fala,
)
from conversas.contar_uma_vez import EnvioGravado, procurar
from conversas.gravacao import Conta, Gravador

_MOTIVO_CLAUDE = "a conversa não chamou a casa"
_MOTIVO_GEMINI = "o Gemini não chama a casa"
_MOTIVO_NOTEBOOKLM = "o NotebookLM não chama a casa; hora aproximada pela data do caderno"
_ARQUIVOS_CONTA = frozenset({"users.json", "login_history.json", "billing.json", "payments.json"})
_RE_MARCA_HTML = re.compile(r"<[^>]+>")
_RE_BLOCO_HTML = re.compile(r"</(?:p|li|h\d|pre|tr|div|hr)>|<br\s*/?>|<hr\s*/?>", re.IGNORECASE)
_RE_FALA_NOTEBOOKLM = re.compile(r"(?:^|\n)\s*(USER|MODEL)\s*:\s*")
_LIMITE_LUGAR = 1000
_PARTES_GEMINI = 2
_PARTES_CADERNO = 3
_PARTES_META_CADERNO = 4
_PARTES_CHAT_CADERNO = 5


def eh_chat_notebooklm(caminho: PurePosixPath) -> bool:
    """Se o caminho interno do pacote é um histórico de conversa de caderno do NotebookLM."""
    partes = caminho.parts
    return (
        len(partes) >= _PARTES_CHAT_CADERNO
        and partes[1] == "NotebookLM"
        and partes[3] == "Chat History"
        and caminho.suffix.lower() == ".html"
    )


def eh_caderno_pendente(caminho: PurePosixPath) -> bool:
    """Arquivos de fontes, notas, artefatos e buscas dos cadernos do NotebookLM aguardam decisão do dono."""
    partes = caminho.parts
    if len(partes) < _PARTES_CADERNO or partes[1] != "NotebookLM":
        return False
    return not eh_chat_notebooklm(caminho)


def motivo_sem_interesse(caminho: PurePosixPath) -> str | None:
    """Motivo de um arquivo não traduzido no pacote, ou `None` quando espera decisão do dono."""
    if eh_caderno_pendente(caminho):
        return None
    partes = caminho.parts
    raiz = partes[0] if partes else ""
    if raiz == "claude_code_cloud":
        return "nuvem-sem-conversa"
    if raiz == "claude_profile" or caminho.name in _ARQUIVOS_CONTA:
        return "conta"
    if raiz == "artifacts":
        return "artefato"
    if raiz == "memories":
        return "memoria"
    if raiz == "projects":
        return "projeto"
    if len(partes) >= _PARTES_CADERNO and partes[1] == "My Activity" and partes[2] == "Gemini Apps":
        return "anexo"
    if raiz == "Takeout" and (
        caminho.name == "archive_browser.html"
        or (len(partes) >= _PARTES_GEMINI and partes[1] == "Gemini")
    ):
        return "indice"
    return "indice"


def _entrada_dict(bruto: Any) -> dict[str, Any] | None:
    if isinstance(bruto, dict):
        return bruto
    if isinstance(bruto, str):
        try:
            lido = json.loads(bruto)
            return lido if isinstance(lido, dict) else {"raw": bruto}
        except ValueError:
            return {"raw": bruto}
    return None


def _colagens_anexos(anexos: Any) -> tuple[str, ...]:
    if not isinstance(anexos, list):
        return ()
    saida: list[str] = []
    for item in anexos:
        if not isinstance(item, dict):
            continue
        texto = str(item.get("extracted_content") or item.get("content") or "").strip()
        if texto:
            saida.append(texto)
    return tuple(saida)


def traduzir_mensagens_canais(
    fluxo: IO[bytes], lugar: str, release: str, primeira_posicao: int
) -> tuple[list[Sinal], int, int, list[tuple[datetime, str]]]:
    """Traduz `claude_code_cloud/channels/messages.json` e devolve também as falas da conta para deduplicar transcrição."""
    conv = exportacoes._Conversa("anthropic", lugar, release, primeira_posicao)
    envios_canal: list[tuple[datetime, str]] = []
    for item in exportacoes.itens_da_lista(fluxo):
        conv.lidas += 1
        ts = ler_instante(item.get("created_at"))
        if ts is None or ts < exportacoes.PRIMEIRO_MES:
            continue
        if item.get("author_routine_id") or item.get("body_format") == "notice" or item.get("notice") is not None:
            continue
        canal = str(item.get("channel_id") or "sem-canal")
        msg_id = str(item.get("message_id") or conv.lidas)
        chave = f"{canal}:{msg_id}"
        texto = str(item.get("text") or "").strip()
        if item.get("author_account_uuid"):
            colagens = _colagens_anexos(item.get("attachments"))
            if not texto and not colagens and not item.get("attachments"):
                continue
            conteudo = texto or "[anexo]"
            fala = Fala(
                cliente="claude-code", conversa=canal, envio=msg_id, texto=conteudo,
                colagens=colagens, lugar=f"{lugar}@{chave}", motivo_da_falta=_MOTIVO_CLAUDE,
            )
            conv._somar("envio", ts, chave, SOBRE_POSTO, {}, conversa=canal, fala=fala)
            envios_canal.append((ts, conteudo))
        elif item.get("author_agent_id"):
            orig = conv._original(ts, json.dumps(item, ensure_ascii=False))
            conv._somar(
                "inferencia", ts, chave, SOBRE_CLAUDE,
                {"resposta": texto or None, "fechou_o_turno": True},
                conversa=canal, etapa=chave, originais=(orig,),
            )
    return conv.sinais, conv.lidas, conv.posicao, envios_canal


def _indexar_retornos(registros: list[dict[str, Any]]) -> dict[str, tuple[int, datetime, dict[str, Any]]]:
    retornos: dict[str, tuple[int, datetime, dict[str, Any]]] = {}
    for idx, reg in enumerate(registros):
        ts = ler_instante(reg.get("created_at"))
        if ts is None:
            continue
        for bloco in reg.get("content") or []:
            if isinstance(bloco, dict) and bloco.get("type") == "tool_result" and bloco.get("tool_use_id"):
                retornos[str(bloco["tool_use_id"])] = (idx, ts, bloco)
    return retornos


def _repete_mensagem_canal(ts: datetime, texto: str, envios_canal: list[tuple[datetime, str]]) -> bool:
    if not envios_canal or not texto:
        return False
    gravados = [
        EnvioGravado("canal", None, None, None, t, str(i), str(i))
        for i, (t, _) in enumerate(envios_canal)
    ]
    textos = {str(i): txt for i, (_, txt) in enumerate(envios_canal)}
    par = procurar(ts, texto, None, gravados, textos.get)
    return par.envio is not None


def _somar_chamada_transcricao(
    conv: exportacoes._Conversa,
    bloco: dict[str, Any],
    retorno: tuple[int, datetime, dict[str, Any]] | None,
    meta: tuple[datetime, str, str, int],
) -> None:
    ts, chave, sessao_nuvem, idx = meta
    nome = str(bloco.get("name") or "")
    entrada = _entrada_dict(bloco.get("input"))
    ferramenta, itens = desdobrar_chamada(nome, entrada)
    texto_orig = sem_a_fala(json.dumps(bloco, ensure_ascii=False), nome, entrada)
    originais = [conv._original(ts, texto_orig)]
    linhas_chamada = [idx]
    if retorno is not None:
        idx_ret, ts_ret, bloco_ret = retorno
        originais.append(conv._original(ts_ret, json.dumps(bloco_ret, ensure_ascii=False), "retorno"))
        linhas_chamada.append(idx_ret)
    for item in itens:
        conv.sinais.append(
            Sinal(
                instrumento="instrumento:exportacao-anthropic-chamada",
                tipo="chamada",
                ts=ts,
                origem=chave + item.sufixo,
                sobre=item.sobre,
                payload={
                    "release": conv._release,
                    "ato": item.ato,
                    "argumento": item.argumento,
                    "ferramenta": ferramenta,
                    "lote_id": chave if item.lote_n is not None else None,
                    "lote_n": item.lote_n,
                },
                conversa=sessao_nuvem,
                linhas=tuple(linhas_chamada),
                originais=tuple(originais),
                sessao=item.sessao,
                etapa=chave,
            )
        )


def traduzir_transcricao_canais(
    fluxo: IO[bytes],
    lugar: str,
    release: str,
    primeira_posicao: int,
    envios_canal: list[tuple[datetime, str]],
) -> tuple[list[Sinal], int, int, set[int]]:
    """Traduz `claude_code_cloud/channel_session_transcripts.json` (chamadas com retorno e inferências)."""
    registros = list(exportacoes.itens_da_lista(fluxo))
    conv = exportacoes._Conversa("anthropic", lugar, release, primeira_posicao)
    retornos = _indexar_retornos(registros)
    linhas_repetidas: set[int] = set()
    chaves_vistas: set[str] = set()

    for idx, reg in enumerate(registros):
        conv.lidas += 1
        ts = ler_instante(reg.get("created_at"))
        if ts is None or ts < exportacoes.PRIMEIRO_MES:
            continue
        sessao_nuvem = str(reg.get("session_id") or "sem-sessao")
        parte = reg.get("part") or 1
        base = f"{sessao_nuvem}:{reg.get('created_at')}:{parte}"
        blocos = [b for b in reg.get("content") or [] if isinstance(b, dict)]
        papel = str(reg.get("role") or "")
        if papel == "user":
            textos = [str(b.get("text") or "").strip() for b in blocos if b.get("type") == "text"]
            texto_user = "\n".join(t for t in textos if t)
            if texto_user and _repete_mensagem_canal(ts, texto_user, envios_canal):
                linhas_repetidas.add(idx)
            continue
        if papel != "assistant":
            continue
        textos_a = [str(b.get("text") or "").strip() for b in blocos if b.get("type") == "text"]
        if any(textos_a):
            chave_r = f"{base}:resp" if f"{base}:resp" not in chaves_vistas else f"{base}:resp:{idx}"
            chaves_vistas.add(chave_r)
            orig = conv._original(ts, json.dumps(reg, ensure_ascii=False))
            conv._somar(
                "inferencia", ts, chave_r, SOBRE_CLAUDE,
                {"resposta": "\n".join(t for t in textos_a if t), "fechou_o_turno": True},
                conversa=sessao_nuvem, etapa=chave_r, originais=(orig,),
            )
        for ordem, bloco in enumerate(blocos):
            if bloco.get("type") != "tool_use":
                continue
            chave_c = base if len(blocos) == 1 else f"{base}:{ordem}"
            if chave_c in chaves_vistas:
                chave_c = f"{chave_c}:{idx}"
            chaves_vistas.add(chave_c)
            tid = str(bloco.get("tool_use_id") or bloco.get("id") or "")
            _somar_chamada_transcricao(conv, bloco, retornos.get(tid), (ts, chave_c, sessao_nuvem, idx))

    return conv.sinais, conv.lidas, conv.posicao, linhas_repetidas


def traduzir_design_chat(
    fluxo: IO[bytes], stem: str, lugar: str, release: str, primeira_posicao: int
) -> tuple[list[Sinal], int, int]:
    """Traduz um arquivo `design_chats/<id>.json` (envios e inferências com `turnInputTokens`)."""
    dados = json.load(fluxo)
    if not isinstance(dados, dict):
        return [], 0, primeira_posicao
    conv = exportacoes._Conversa("anthropic", lugar, release, primeira_posicao)
    conversa = str(dados.get("uuid") or stem)
    metadados = {
        k: dados.get(k) for k in ("title", "project", "created_at", "updated_at") if dados.get(k) is not None
    }
    turno = 0
    primeira_resp = True
    for msg in dados.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        conv.lidas += 1
        corpo = msg.get("content") if isinstance(msg.get("content"), dict) else {}
        ts = ler_instante(msg.get("created_at") or corpo.get("timestamp"))
        if ts is None or ts < exportacoes.PRIMEIRO_MES:
            continue
        do_dono = msg.get("role") == "user"
        turno += do_dono
        msg_id = str(msg.get("uuid") or conv.lidas)
        chave = f"{conversa}:{msg_id}"
        texto = str(corpo.get("content") or "").strip()
        campos = {"conversa": conversa, "turno": f"T{turno}" if turno else None}
        if do_dono:
            fala = Fala(
                cliente="claude-ai", conversa=conversa, envio=msg_id, texto=texto or "[anexo]",
                colagens=_colagens_anexos(corpo.get("attachments")),
                lugar=f"{lugar}@{chave}", motivo_da_falta=_MOTIVO_CLAUDE,
            )
            conv._somar("envio", ts, chave, SOBRE_POSTO, {}, fala=fala, **campos)
        else:
            payload: dict[str, Any] = {"resposta": texto or None, "fechou_o_turno": True}
            if isinstance(corpo.get("turnInputTokens"), int):
                payload["tokens_entrada"] = corpo["turnInputTokens"]
            orig_obj = {**msg, "conversa": metadados} if primeira_resp and metadados else msg
            primeira_resp = False
            orig = conv._original(ts, json.dumps(orig_obj, ensure_ascii=False))
            conv._somar("inferencia", ts, chave, SOBRE_CLAUDE, payload, etapa=chave, originais=(orig,), **campos)
    return conv.sinais, conv.lidas, conv.posicao


def traduzir_gemini_workspace(
    fluxo: IO[bytes], stem: str, lugar: str, release: str, primeira_posicao: int
) -> tuple[list[Sinal], int, int]:
    """Traduz um arquivo `Gemini in Workspace/Conversation History/conversation_<n>.txt`."""
    dados = json.load(fluxo)
    if not isinstance(dados, dict):
        return [], 0, primeira_posicao
    conv = exportacoes._Conversa("google", lugar, release, primeira_posicao)
    for item in dados.get("conversation_turns") or []:
        if not isinstance(item, dict):
            continue
        conv.lidas += 1
        if isinstance(item.get("user_turn"), dict):
            u = item["user_turn"]
            ts = ler_instante(u.get("turn_last_modified"))
            if ts is None or ts < exportacoes.PRIMEIRO_MES:
                continue
            idx = int(u.get("turn_index") or 0)
            chave = f"{stem}:{idx}:user"
            prompt = str(u.get("prompt") or "").strip()
            fala = Fala(
                cliente="gemini", conversa=stem, envio=f"T{idx}", texto=prompt or "[anexo]",
                colagens=(), lugar=f"{lugar}@{stem}:{idx}", motivo_da_falta=_MOTIVO_GEMINI,
            )
            conv._somar("envio", ts, chave, SOBRE_POSTO, {}, conversa=stem, turno=f"T{idx + 1}", fala=fala)
        elif isinstance(item.get("system_turn"), dict):
            s = item["system_turn"]
            ts = ler_instante(s.get("turn_last_modified"))
            if ts is None or ts < exportacoes.PRIMEIRO_MES:
                continue
            idx = int(s.get("turn_index") or 0)
            chave = f"{stem}:{idx}:system"
            partes = [str(t.get("data") or t.get("content") or "") for t in s.get("text") or [] if isinstance(t, dict)]
            resposta = "\n".join(p for p in partes if p.strip()).strip()
            orig = conv._original(ts, json.dumps(s, ensure_ascii=False))
            conv._somar(
                "inferencia", ts, chave, SOBRE_GEMINI,
                {"resposta": resposta or None, "fechou_o_turno": True},
                conversa=stem, turno=f"T{idx + 1}", etapa=chave, originais=(orig,),
            )
    return conv.sinais, conv.lidas, conv.posicao


def metadados_cadernos(pacote: zipfile.ZipFile) -> dict[str, tuple[str, datetime]]:
    """Mapa de nome do caderno para `(id_do_caderno, data_do_caderno)` lido dos `metadata.json` de topo."""
    resultado: dict[str, tuple[str, datetime]] = {}
    for info in pacote.infolist():
        if info.is_dir():
            continue
        p = PurePosixPath(info.filename)
        if len(p.parts) == _PARTES_META_CADERNO and p.parts[1] == "NotebookLM" and p.name.endswith(" metadata.json"):
            caderno = p.parts[2]
            try:
                dados = json.loads(pacote.read(info))
            except ValueError:
                continue
            if not isinstance(dados, dict):
                continue
            meta = dados.get("metadata") if isinstance(dados.get("metadata"), dict) else {}
            ts = ler_instante(meta.get("lastViewed") or meta.get("createTime")) or datetime(*info.date_time, tzinfo=UTC)
            cid = str(dados.get("id") or hashlib.sha256(caderno.encode()).hexdigest()[:16])
            resultado[caderno] = (cid, ts)
    return resultado


def traduzir_notebooklm_chat(
    bruto: bytes,
    caminho: PurePosixPath,
    info_caderno: tuple[str, datetime],
    origem_leitura: tuple[str, str, int],
) -> tuple[list[Sinal], int, int]:
    """Traduz `Takeout/NotebookLM/<caderno>/Chat History/Chat Session - <id>.html`."""
    lugar, release, primeira_posicao = origem_leitura
    caderno = caminho.parts[2]
    caderno_id, ts = info_caderno
    sessao_id = caminho.stem.removeprefix("Chat Session - ").strip() or caminho.stem
    conversa = f"notebooklm:{caderno_id}:{sessao_id}"
    texto_limpo = html.unescape(_RE_MARCA_HTML.sub("", _RE_BLOCO_HTML.sub("\n", bruto.decode("utf-8", errors="replace"))))
    partes = _RE_FALA_NOTEBOOKLM.split(texto_limpo)
    conv = exportacoes._Conversa("google", lugar, release, primeira_posicao)
    turno = 0
    ordem = 0
    for i in range(1, len(partes) - 1, 2):
        papel, corpo = partes[i], partes[i + 1].strip()
        ordem += 1
        conv.lidas += 1
        if not corpo or ts < exportacoes.PRIMEIRO_MES:
            continue
        chave = f"notebooklm:{caderno_id}:{sessao_id}:{ordem}"
        lugar_fala = f"{lugar}@{caderno}/{sessao_id}#{ordem}"[:_LIMITE_LUGAR]
        if papel == "USER":
            turno += 1
            fala = Fala(
                cliente="outro", conversa=conversa, envio=str(ordem), texto=corpo,
                colagens=(), lugar=lugar_fala, motivo_da_falta=_MOTIVO_NOTEBOOKLM,
            )
            conv._somar("envio", ts, chave, SOBRE_POSTO, {}, conversa=conversa, turno=f"T{turno}", fala=fala)
        else:
            orig = conv._original(
                ts, json.dumps({"caderno": caderno, "sessao": sessao_id, "ordem": ordem, "texto": corpo}, ensure_ascii=False)
            )
            conv._somar(
                "inferencia", ts, chave, SOBRE_GEMINI,
                {"resposta": corpo, "fechou_o_turno": True},
                conversa=conversa, turno=f"T{turno}" if turno else None, etapa=chave, originais=(orig,),
            )
    return conv.sinais, conv.lidas, conv.posicao


def fechar_sem_interesse(
    gravador: Gravador, base_endereco: str, por_motivo: dict[str, list[str]]
) -> int:
    """Abre e fecha uma fonte `sem-interesse/<motivo>` por motivo com uma linha por arquivo."""
    total_arquivos = 0
    for motivo, arquivos in sorted(por_motivo.items()):
        if not arquivos:
            continue
        nomes = sorted(arquivos)
        sha256 = hashlib.sha256("\n".join(nomes).encode("utf-8")).hexdigest()
        fonte_id = gravador.abrir_fonte(f"{base_endereco}/sem-interesse/{motivo}", sha256)
        gravador.fechar_conta(fonte_id, Conta(lidas=len(nomes), sem_interesse=len(nomes)))
        total_arquivos += len(nomes)
    return total_arquivos


def agrupar_sem_interesse(membros: list[PurePosixPath], lidos: set[str]) -> dict[str, list[str]]:
    """Classifica todos os arquivos não traduzidos de um pacote nos motivos da conta."""
    por_motivo: dict[str, list[str]] = defaultdict(list)
    for caminho in membros:
        nome = caminho.as_posix()
        if nome in lidos:
            continue
        motivo = motivo_sem_interesse(caminho)
        if motivo is not None:
            por_motivo[motivo].append(nome)
    return dict(por_motivo)
