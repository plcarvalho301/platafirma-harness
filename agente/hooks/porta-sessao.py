#!/usr/bin/env python3
# porta-sessao — hook base de sessão: porte de sessao_id, contadores em tokens, deltas e remontagem.
# capacidade: porte-de-sessao-no-cliente
# dono: ti
"""Hook base de sessão em biblioteca padrão Python (#4632).

Opera sobre os eventos de ciclo de vida do harness (SessionStart, UserPromptSubmit,
PreToolUse, PostToolUse e PostToolBatch) com falha aberta (500 ms no cabeçalho e na lousa):
  - suporta a transição aditiva entre `expediente` (abrir/chegar) e `monta_sessao`;
  - atualiza em silêncio na seção `sessao` os contadores em tokens, giros e erros seguidos;
  - injeta contexto na fita longa apenas quando há incremento de revisão do roteiro (delta);
  - remonta pós-compactação via `/sessao/remontar` com orçamento em tokens, sem truncar frases;
  - não conta nem bloqueia paciência em PreToolUse (trava #4632 / Premissa 2).
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import error as _url_error
from urllib import request as _url_request

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
CADEIRA = re.compile(r'\\?"cadeira\\?"\s*:\s*\\?"([a-z0-9][a-z0-9-]{0,40})\\?"')
REVISAO_RE = re.compile(r'\\?"(?:revisao_roteiro|revisao)\\?"\s*:\s*(\d+)')
RE_TUPLA_INICIO = re.compile(r"^\s*\(([^()]+)\)")
# A pequena entrega vale pela própria chave (pe-<n>); o número solto só vale depois do nível ou de #.
RE_CARD_FALA = re.compile(
    r"(?:\b(?:card|story|feature|epico|épico|incidente|debito|débito|dt)\s+#?|(?<![\w/])#|(?<![\w/.-])(?=pe-))"
    r"((?:pe-(?:\d{2}\.)?)?\d+)\b",
    re.IGNORECASE,
)

TETO_CARACTERES_HOOK_CODE = 10_000
TETO_TOKENS_HOOK_CODE = 2_125  # int((10_000 / 4.0) * 0.85)
JANELA_DEDUP_S = 30
PRAZO_CABECALHO_S = 0.5
PRAZO_LOUSA_S = 0.5
PRAZO_REMONTAGEM_S = 3.0
PRAZO_ENGATE_S = 3.0
PRAZO_ABERTURA_S = 5.0
_PREFIXOS_MALOTE = ("malote ", "run_command ")
_TAIL_TRANSCRIPT_BYTES = 65_536
_CHAVES_USO_DIRETAS = ("total_tokens", "context_tokens")
_CHAVES_USO_COMPONENTES = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)
_TOOLS_RECONHECIDAS = (
    "malote",
    "run_command",
    "read_file",
    "ler_arquivo",
    "write_file",
    "mesa",
    "fila",
    "tarefas",
    "busca",
    "descansar",
    "monta_sessao",
    "expediente",
)


def _registrar_falha_aberta(onde: str, erro: BaseException) -> None:
    if os.environ.get("PF_HOOK_DEBUG"):
        print(f"[porta-sessao] {onde}: {erro!r}", file=sys.stderr)


def _dir_estado() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("TMPDIR") or tempfile.gettempdir()
    return Path(base) / "pf-sessao-code"


def _casa_nova() -> Path:
    env_casa = (os.environ.get("PF_CASA_RAIZ") or "").strip()
    if env_casa:
        return Path(env_casa)
    release = Path(os.environ.get("PLATAFIRMA_RELEASE") or "/opt/platafirma/current")
    return release / "casa"


def _carregar_modulos_harness() -> tuple[Any | None, Any | None]:
    """Importa `tokenizador` e `cliente_io.lousa` de forma opcional (stdlib puro fora do host)."""
    candidatos = (
        Path(__file__).resolve().parents[2] / "lib",
        Path(os.environ.get("PLATAFIRMA_RELEASE") or "/opt/platafirma/current") / "harness" / "lib",
    )
    for pasta in candidatos:
        if pasta.is_dir() and str(pasta) not in sys.path:
            sys.path.insert(0, str(pasta))
    mod_tok = None
    mod_lousa = None
    try:
        import tokenizador as _tok

        mod_tok = _tok
    except (ImportError, OSError, SyntaxError) as erro:
        _registrar_falha_aberta("import tokenizador", erro)
    try:
        from cliente_io import lousa as _lousa

        mod_lousa = _lousa
    except (ImportError, OSError, SyntaxError) as erro:
        _registrar_falha_aberta("import lousa", erro)
    return mod_tok, mod_lousa


def _int_nao_negativo(valor: Any) -> int | None:
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 0:
        return None
    return valor


def _extrair_uso_api_stdlib(uso_api: Any) -> int | None:
    if isinstance(uso_api, int) and not isinstance(uso_api, bool) and uso_api >= 0:
        return uso_api
    if not isinstance(uso_api, Mapping):
        return None
    for chave in _CHAVES_USO_DIRETAS:
        if chave in uso_api and uso_api[chave] is not None:
            return _int_nao_negativo(uso_api[chave])
    soma = 0
    achou = False
    for chave in _CHAVES_USO_COMPONENTES:
        if chave in uso_api and uso_api[chave] is not None:
            val = _int_nao_negativo(uso_api[chave])
            if val is None:
                return None
            soma += val
            achou = True
    return soma if achou else None


def _medir_tokens(texto: str, *, uso_api: Any = None) -> tuple[int, str]:
    mod_tok, _ = _carregar_modulos_harness()
    if mod_tok is not None:
        try:
            med = mod_tok.medir_tokens(texto, uso_api=uso_api)
            return int(med.tokens), str(med.origem)
        except (AttributeError, TypeError, ValueError, OSError) as erro:
            _registrar_falha_aberta("medir_tokens", erro)
    tokens_api = _extrair_uso_api_stdlib(uso_api)
    if tokens_api is not None:
        return tokens_api, "api"
    est = (len(texto.encode("utf-8")) + 3) // 4 if texto else 0
    return est, "estimativa_bytes"


def _cabe_no_orcamento(texto: str, teto_tokens: int, teto_caracteres: int) -> bool:
    if len(texto) > teto_caracteres:
        return False
    tokens, _ = _medir_tokens(texto)
    return tokens <= teto_tokens


def _abrir_lousa_curta() -> tuple[Any | None, tuple[type[BaseException], ...]]:
    _, mod_lousa = _carregar_modulos_harness()
    if mod_lousa is None:
        return None, (OSError, ValueError, KeyError, TypeError)
    erros: tuple[type[BaseException], ...] = (
        mod_lousa.Fora,
        mod_lousa.TipoIncompativel,
        OSError,
        ValueError,
        KeyError,
        TypeError,
    )
    try:
        fix = (os.environ.get("PF_VALKEY_FIXTURE") or "").strip()
        cliente = mod_lousa.LousaFixtura(fix) if fix else mod_lousa.Lousa(espera_s=PRAZO_LOUSA_S)
    except erros as erro:
        _registrar_falha_aberta("abrir_lousa", erro)
        return None, erros
    return cliente, erros


def _post_porta(caminho: str, payload: Mapping[str, Any], *, timeout_s: float) -> dict[str, Any] | None:
    """Chama rota leve da porta em stdlib com falha aberta em erro ou timeout."""
    base = (os.environ.get("PF_PORTA_URL") or "").strip().rstrip("/")
    if not base:
        return None
    corpo = json.dumps(dict(payload), ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = (os.environ.get("PF_PORTA_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = _url_request.Request(f"{base}{caminho}", data=corpo, headers=headers, method="POST")
    try:
        with _url_request.urlopen(req, timeout=timeout_s) as resp:
            bruto = resp.read().decode("utf-8", errors="replace").strip()
            dado = json.loads(bruto) if bruto else {}
            return dado if isinstance(dado, dict) else None
    except (_url_error.URLError, TimeoutError, OSError, ValueError) as erro:
        _registrar_falha_aberta(f"post {caminho}", erro)
        return None


def arquivo(sid_code: str, sufixo: str = "sid") -> Path:
    seguro = re.sub(r"[^0-9a-zA-Z_-]", "_", sid_code or "sem")
    return _dir_estado() / f"{seguro}.{sufixo}"


def le(sid_code: str, sufixo: str = "sid") -> str | None:
    try:
        return arquivo(sid_code, sufixo).read_text(encoding="utf-8", errors="replace").strip() or None
    except OSError as erro:
        _registrar_falha_aberta(f"le {sufixo}", erro)
        return None


def grava(sid_code: str, valor: str, sufixo: str = "sid") -> None:
    """Arquivo 0600 numa pasta 0700: estado efêmero do cliente local."""
    try:
        pasta = _dir_estado()
        pasta.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(pasta, 0o700)
        except OSError as erro:
            _registrar_falha_aberta("chmod dir", erro)
        alvo = arquivo(sid_code, sufixo)
        fd = os.open(str(alvo), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(valor)
        os.chmod(alvo, 0o600)
    except OSError as e:
        print(f"[porta-sessao] grava falhou: {e!r}", file=sys.stderr)


def proximo_turno(sid_code: str) -> str:
    m = re.fullmatch(r"T(\d+)", le(sid_code, "turno") or "")
    return f"T{int(m.group(1)) + 1}" if m else "T0"


def _da_casa_nova(*partes: str) -> str | None:
    try:
        return _casa_nova().joinpath(*partes).read_text(encoding="utf-8", errors="replace").strip() or None
    except OSError as erro:
        _registrar_falha_aberta("casa_nova", erro)
        return None


def _do_projeto(*partes: str) -> str | None:
    raiz = os.environ.get("CLAUDE_PROJECT_DIR")
    if not raiz:
        return None
    try:
        return Path(raiz).joinpath(*partes).read_text(encoding="utf-8", errors="replace").strip() or None
    except OSError as erro:
        _registrar_falha_aberta("projeto", erro)
        return None


def persona_publicada(cadeira: str) -> str | None:
    if not SLUG.match(cadeira or ""):
        return None
    return _da_casa_nova("instancias", "persona", f"{cadeira}.md") or _do_projeto("abertura", cadeira, "persona.md")


def conduta_importada() -> bool:
    return (_da_casa_nova("instancias", "cultura", "da-casa.md") or _do_projeto("AGENTS.md")) is not None


def primeiro_a_falar(sid_code: str, origem: str) -> bool:
    try:
        _dir_estado().mkdir(parents=True, exist_ok=True)
        balde = int(time.time() // JANELA_DEDUP_S)
        if arquivo(sid_code, f"{origem}-{balde - 1}.dito").exists():
            return False
        marca = arquivo(sid_code, f"{origem}-{balde}.dito")
        os.close(os.open(str(marca), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except FileExistsError:
        return False
    except OSError as erro:
        _registrar_falha_aberta("primeiro_a_falar", erro)
        return True


def _revisao_local(chave: str) -> int:
    bruto = le(chave, "rev")
    if bruto and bruto.isdigit():
        return int(bruto)
    return 0


def _registrar_revisao_entregue(chave: str, sid: str | None, revisao: int) -> None:
    if revisao > 0:
        grava(chave, str(revisao), "rev")
    if not sid or revisao <= 0:
        return
    lousa, erros = _abrir_lousa_curta()
    if lousa is None:
        return
    try:
        lousa.atualizar_sessao(sid, cursores={"revisao_roteiro_entregue": revisao})
    except erros as erro:
        _registrar_falha_aberta("registrar_revisao_entregue", erro)


def _formatar_delta_roteiro(rot: Any) -> str | None:
    delta = getattr(rot, "ultimo_delta", None)
    if isinstance(delta, Mapping):
        texto_direto = delta.get("conteudo_delta") or delta.get("texto")
        if texto_direto:
            return str(texto_direto).strip() or None
    partes: list[str] = [f"[delta roteiro rev {rot.revisao}]"]
    if isinstance(delta, Mapping):
        for campo in ("postura_suspensa_por", "postura", "cenario"):
            if campo in delta:
                partes.append(f"{campo}: {delta[campo]}")
    return " · ".join(partes) if len(partes) > 1 else None


def _consultar_delta_lousa(chave: str, sid: str, revisao_entregue: int) -> str | None:
    lousa, erros = _abrir_lousa_curta()
    if lousa is None:
        return None
    try:
        rot = lousa.ler_roteiro(sid)
    except erros as erro:
        _registrar_falha_aberta("consultar_delta_lousa", erro)
        return None
    if rot is None or int(rot.revisao) <= revisao_entregue:
        return None
    texto = _formatar_delta_roteiro(rot)
    if texto:
        _registrar_revisao_entregue(chave, sid, int(rot.revisao))
    return texto


def _extrair_delta_resposta_porta(
    resp: Mapping[str, Any], revisao_entregue: int
) -> tuple[str | None, int]:
    rev_resp = _int_nao_negativo(resp.get("revisao_roteiro") or resp.get("revisao")) or 0
    mudou = bool(resp.get("mudou")) or (rev_resp > revisao_entregue)
    if not mudou:
        return None, revisao_entregue
    texto = resp.get("delta")
    if isinstance(texto, str) and texto.strip():
        return texto.strip(), max(rev_resp, revisao_entregue + 1)
    return None, revisao_entregue


def pedir_delta_cabecalho(chave: str, turno: str) -> str | None:
    """Consulta delta de mudança de revisão via `/turno/cabecalho` ou lousa (500 ms, falha aberta)."""
    sid = le(chave)
    if not sid:
        return None
    rev_entregue = _revisao_local(chave)
    try:
        prazo = float(os.environ.get("PF_CABECALHO_PRAZO_S") or PRAZO_CABECALHO_S)
    except ValueError:
        prazo = PRAZO_CABECALHO_S
    resp = _post_porta(
        "/turno/cabecalho",
        {"sessao_id": sid, "turno": turno, "revisao_entregue": rev_entregue},
        timeout_s=prazo,
    )
    if resp and resp.get("ok"):
        texto, nova_rev = _extrair_delta_resposta_porta(resp, rev_entregue)
        if texto:
            _registrar_revisao_entregue(chave, sid, nova_rev)
            return texto
        return None
    return _consultar_delta_lousa(chave, sid, rev_entregue)


def _extrair_uso_de_objeto(obj: Any) -> Mapping[str, Any] | int | None:
    if not isinstance(obj, Mapping):
        return None
    for chave in ("usage", "token_usage"):
        if obj.get(chave) is not None:
            val = obj[chave]
            if isinstance(val, (Mapping, int)) and not isinstance(val, bool):
                return val
    msg = obj.get("message")
    if isinstance(msg, Mapping) and isinstance(msg.get("usage"), Mapping):
        return msg["usage"]
    if any(k in obj for k in (*_CHAVES_USO_DIRETAS, *_CHAVES_USO_COMPONENTES)):
        return obj
    return None


def _ler_uso_do_transcript(caminho: str | None) -> Mapping[str, Any] | int | None:
    if not caminho:
        return None
    arq = Path(caminho)
    if not arq.is_file():
        return None
    try:
        tam = arq.stat().st_size
        with arq.open("rb") as f:
            if tam > _TAIL_TRANSCRIPT_BYTES:
                f.seek(tam - _TAIL_TRANSCRIPT_BYTES)
            linhas = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError as erro:
        _registrar_falha_aberta("ler_transcript", erro)
        return None
    for linha in reversed(linhas):
        s = linha.strip()
        if not s.startswith("{"):
            continue
        try:
            dado = json.loads(s)
        except ValueError:
            continue
        uso = _extrair_uso_de_objeto(dado)
        if uso is not None:
            return uso
    return None


def _resposta_com_erro(resp: Any) -> bool:
    """Reconhece a saída de erro no retorno curto da porta (`resultado`) e no anterior (`exit_code`).

    Forma que não conhece não conta como erro, para não acusar chamada que deu certo.
    """
    if isinstance(resp, str) and resp.lstrip().startswith("{"):
        try:
            resp = json.loads(resp)
        except ValueError:
            return False
    if isinstance(resp, list):
        blocos = [b.get("text") for b in resp if isinstance(b, Mapping)]
        return any(_resposta_com_erro(t) for t in blocos if isinstance(t, str))
    if not isinstance(resp, Mapping):
        return False
    m = re.match(r"([0-5])-", str(resp.get("resultado") or ""))
    if m:
        return m.group(1) != "0"
    ec = resp.get("exit_code")
    return isinstance(ec, int) and ec != 0


def _detectar_erro_tool(ev: Mapping[str, Any]) -> bool:
    if ev.get("is_error") or ev.get("error"):
        return True
    resp = ev.get("tool_response") or ev.get("toolResponse")
    return _resposta_com_erro(resp)


def _atualizar_contadores_sessao(chave: str, ev: Mapping[str, Any]) -> None:
    """Atualiza em silêncio giros, erros_seguidos e tokens_acumulados na seção `sessao`."""
    sid = le(chave)
    if not sid:
        return
    lousa, erros = _abrir_lousa_curta()
    if lousa is None:
        return
    uso_api = _extrair_uso_de_objeto(ev) or _ler_uso_do_transcript(
        ev.get("transcript_path") or ev.get("transcriptPath")
    )
    resp_bruto = ev.get("tool_response") or ev.get("toolResponse") or ""
    texto_resp = resp_bruto if isinstance(resp_bruto, str) else json.dumps(resp_bruto, ensure_ascii=False)
    tokens, origem = _medir_tokens(texto_resp, uso_api=uso_api)
    teve_erro = _detectar_erro_tool(ev)
    try:
        sec = lousa.ler_secao_sessao(sid)
        if sec is None:
            return
        cont = dict(sec.contadores)
        giros = int(cont.get("giros") or 0) + 1
        erros_seg = (int(cont.get("erros_seguidos") or 0) + 1) if teve_erro else 0
        tok_prev = int(cont.get("tokens_acumulados") or 0)
        tok_novo = max(tok_prev, tokens) if origem == "api" else (tok_prev + tokens)
        lousa.atualizar_sessao(
            sid,
            contadores={
                "giros": giros,
                "erros_seguidos": erros_seg,
                "tokens_acumulados": tok_novo,
                "origem_tokens": origem,
            },
        )
    except erros as erro:
        _registrar_falha_aberta("atualizar_contadores", erro)


def _marcar_pos_compactacao(sid: str | None) -> None:
    if not sid:
        return
    lousa, erros = _abrir_lousa_curta()
    if lousa is None:
        return
    try:
        lousa.atualizar_sessao(
            sid,
            cursores={"pos_compactacao_em": datetime.now(timezone.utc).isoformat()},
        )
    except erros as erro:
        _registrar_falha_aberta("marcar_pos_compactacao", erro)


def contexto_de_retomada(sid_code: str, origem: str) -> str | None:
    """Remonta contexto após compactação via `/sessao/remontar` em tokens sem truncar texto no meio."""
    cadeira, sid = le(sid_code, "cadeira"), le(sid_code)
    if not cadeira and not sid:
        return None
    _marcar_pos_compactacao(sid)
    resp = _post_porta(
        "/sessao/remontar",
        {
            "sessao_id": sid or "",
            "cadeira": cadeira or "",
            "teto_tokens": TETO_TOKENS_HOOK_CODE,
            "teto_caracteres": TETO_CARACTERES_HOOK_CODE,
        },
        timeout_s=PRAZO_REMONTAGEM_S,
    )
    if resp and resp.get("ok") and isinstance(resp.get("texto"), str) and resp["texto"].strip():
        rev = _int_nao_negativo(resp.get("revisao_roteiro") or resp.get("revisao")) or 0
        if rev > 0:
            _registrar_revisao_entregue(sid_code, sid, rev)
        return resp["texto"].strip()
    if not cadeira:
        return None
    oque = "compactou" if origem == "compact" else "foi retomada"
    chamada = (
        f'expediente(ato="ler", sessao_id="{sid}")'
        if sid
        else f'expediente(ato="abrir", cadeira="{cadeira}")'
    )
    cab = (
        f"[porta-sessao] A fita {oque}. Retorno antigo de tool pode ter saído da janela. "
        f"Você segue na cadeira `{cadeira}`" + (f", sessão `{sid}`" if sid else "") + ".\n"
        f"Se a remontagem pela porta não chegou, recupere com {chamada}.\n"
    )
    persona = persona_publicada(cadeira)
    if persona:
        candidato = f"{cab}\n{persona}"
        if _cabe_no_orcamento(candidato, TETO_TOKENS_HOOK_CODE, TETO_CARACTERES_HOOK_CODE):
            return candidato
    return cab


def _base(tool: str) -> str:
    return tool.rsplit("__", 1)[-1]


def _eh_abertura_sessao_tool(tool: str, ti: Mapping[str, Any] | None) -> bool:
    base = _base(tool)
    if base == "monta_sessao":
        return True
    if base != "expediente" or not isinstance(ti, Mapping):
        return False
    ato = str(ti.get("ato") or "").strip().lower()
    if ato in ("abrir", "chegar"):
        return True
    args = ti.get("args")
    return not ato and isinstance(args, list) and bool(args) and str(args[0]).strip().lower() in ("abrir", "chegar")


def _tool_da_porta(tool: str) -> bool:
    if "claudinho-mcp" in tool or "platafirma-ops" in tool:
        return True
    return any(tool.endswith(nome) for nome in _TOOLS_RECONHECIDAS)


def _com_origem(args: Any, origem: str) -> list[Any]:
    lista = list(args or [])
    if any(str(a) == "--origem" or str(a).startswith("--origem=") for a in lista):
        return lista
    return [*lista, "--origem", origem]


def _normaliza_texto_malote(texto: str) -> str:
    s = texto.lstrip()
    for pref in _PREFIXOS_MALOTE:
        if s.startswith(pref):
            return s[len(pref) :].lstrip()
    return s


def _eh_abertura_sessao_dict(x: Mapping[str, Any]) -> bool:
    verbo = str(x.get("verbo") or "").strip()
    ato = str(x.get("ato") or "").strip()
    args = x.get("args")
    primeiro_eh_abrir = isinstance(args, list) and bool(args) and str(args[0]) == "abrir"
    if verbo == "sessao":
        return ato == "abrir" or (not ato and primeiro_eh_abrir)
    return verbo in ("malote", "run_command") and ato == "sessao" and primeiro_eh_abrir


def _reescrever_item_malote(x: Any, origem: str) -> Any:
    if isinstance(x, str):
        norm = _normaliza_texto_malote(x)
        if norm.startswith("sessao abrir") and "--origem" not in x:
            return f"{x} --origem {origem}"
        return x
    if isinstance(x, dict) and _eh_abertura_sessao_dict(x):
        return dict(x, args=_com_origem(x.get("args"), origem))
    return x


def liga_origem(tool: str, ti: Mapping[str, Any], origem: str) -> dict[str, Any]:
    """Sub-agente abrindo a própria sessão recebe `--origem <sessao do orquestrador>`."""
    novo = dict(ti)
    base = _base(tool)
    if base == "sessao":
        if novo.get("ato") == "abrir":
            novo["args"] = _com_origem(novo.get("args"), origem)
        if isinstance(novo.get("lote"), list):
            novo["lote"] = [
                dict(i, args=_com_origem(i.get("args"), origem))
                if isinstance(i, dict) and i.get("ato") == "abrir"
                else i
                for i in novo["lote"]
            ]
    elif base in ("malote", "run_command"):
        for chave_lista in ("itens", "commands"):
            if isinstance(novo.get(chave_lista), list):
                novo[chave_lista] = [_reescrever_item_malote(x, origem) for x in novo[chave_lista]]
        if isinstance(novo.get("command"), str):
            novo["command"] = _reescrever_item_malote(novo["command"], origem)
    return novo


def _capturar_abertura(chave: str, ev: Mapping[str, Any]) -> None:
    resp = ev.get("tool_response") or ev.get("toolResponse") or ""
    texto = resp if isinstance(resp, str) else json.dumps(resp, ensure_ascii=False)
    m = re.search(r'"sessao_id"\s*:\s*"(' + UUID.pattern + r')"', texto) or UUID.search(texto)
    if m:
        grava(chave, m.group(1) if m.lastindex else m.group(0))
    c = CADEIRA.search(texto)
    if c:
        grava(chave, c.group(1), "cadeira")
    r = REVISAO_RE.search(texto)
    rev = int(r.group(1)) if r else 1
    grava(chave, str(rev), "rev")


def _tratar_session_start(sid_code: str, ev: Mapping[str, Any]) -> None:
    origem = str(ev.get("source") or "")
    if origem not in ("compact", "resume"):
        return
    ctx = contexto_de_retomada(sid_code, origem)
    if ctx and primeiro_a_falar(sid_code, origem):
        print(
            json.dumps(
                {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}},
                ensure_ascii=False,
            )
        )


def _extrair_tupla_turno(prompt: str) -> tuple[str | None, str | None]:
    primeira = prompt.splitlines()[0].strip() if prompt else ""
    m = RE_TUPLA_INICIO.match(primeira)
    if not m:
        return None, None
    itens = [parte.strip() for parte in m.group(1).split(",") if parte.strip()]
    if not itens:
        return None, None
    cadeira = itens[0]
    chapeu: str | None = None
    for item in itens[1:]:
        if ":" in item:
            cls, val = item.split(":", 1)
            if cls.strip().lower() == "chapeu" and val.strip() and chapeu is None:
                chapeu = val.strip()
        elif chapeu is None:
            chapeu = item
    return cadeira, chapeu


def _detectar_card_fala(prompt: str) -> str | None:
    m = RE_CARD_FALA.search(prompt or "")
    return m.group(1) if m else None


def _extrair_texto_abertura(resp: Mapping[str, Any]) -> str | None:
    sid = str(resp.get("sessao_id") or "").strip()
    cadeira = str(resp.get("cadeira") or "").strip()
    roteiro_raw = resp.get("roteiro")
    roteiro_txt = (
        str(roteiro_raw.get("conteudo") or "").strip()
        if isinstance(roteiro_raw, Mapping)
        else str(roteiro_raw or "").strip()
    )
    pauta_raw = resp.get("pauta")
    pauta_txt = (
        str(pauta_raw.get("conteudo") or "").strip()
        if isinstance(pauta_raw, Mapping)
        else str(pauta_raw or "").strip()
    )
    partes: list[str] = []
    if sid or cadeira:
        itens_cab = [p for p in (f"sessao_id: {sid}" if sid else "", f"cadeira: {cadeira}" if cadeira else "") if p]
        partes.append(" · ".join(itens_cab))
    if roteiro_txt:
        partes.append(roteiro_txt)
    if pauta_txt:
        partes.append(pauta_txt)
    return "\n\n".join(partes) if partes else None


def _abrir_primeiro_turno(sid_code: str, prompt: str, ev: Mapping[str, Any]) -> str | None:
    cadeira, chapeu = _extrair_tupla_turno(prompt)
    if not cadeira:
        cadeira = str(ev.get("cadeira") or os.environ.get("PF_CADEIRA") or "").strip() or None
    if not cadeira:
        return None
    card = _detectar_card_fala(prompt)
    sid_engate: str | None = None
    if card:
        resp_eng = _post_porta(
            "/engate",
            {"cadeira": cadeira, "card": card, "pergunta": prompt},
            timeout_s=PRAZO_ENGATE_S,
        )
        if resp_eng and resp_eng.get("ok") and resp_eng.get("sessao_id"):
            sid_engate = str(resp_eng["sessao_id"]).strip() or None
    corpo_ab: dict[str, Any] = {
        "cadeira": cadeira,
        "pergunta": prompt,
        "superficie": "claude-code",
    }
    if chapeu:
        corpo_ab["chapeu"] = chapeu
    if sid_engate:
        corpo_ab["sessao_id"] = sid_engate
    carimbo = (os.environ.get("PF_CARIMBO") or "").strip()
    if carimbo:
        corpo_ab["carimbo"] = carimbo
    resp_ab = _post_porta("/abertura", corpo_ab, timeout_s=PRAZO_ABERTURA_S)
    if not resp_ab or not resp_ab.get("ok"):
        return None
    sid = str(resp_ab.get("sessao_id") or sid_engate or "").strip()
    cadeira_ef = str(resp_ab.get("cadeira") or cadeira).strip()
    rev = _int_nao_negativo(resp_ab.get("revisao_roteiro") or resp_ab.get("revisao")) or 1
    if sid:
        grava(sid_code, sid)
    if cadeira_ef:
        grava(sid_code, cadeira_ef, "cadeira")
    grava(sid_code, str(rev), "rev")
    return _extrair_texto_abertura(resp_ab)


def _tratar_user_prompt(sid_code: str, agente: Any, ev: Mapping[str, Any]) -> None:
    prompt = ev.get("prompt")
    if agente or not isinstance(prompt, str) or not prompt.strip():
        return
    turno = proximo_turno(sid_code)
    grava(sid_code, turno, "turno")
    contexto = (
        _abrir_primeiro_turno(sid_code, prompt, ev)
        if not le(sid_code)
        else pedir_delta_cabecalho(sid_code, turno)
    )
    if contexto:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "UserPromptSubmit",
                        "additionalContext": contexto,
                    }
                },
                ensure_ascii=False,
            )
        )


def _tratar_post_tool_batch(chave: str, sid_code: str, ev: Mapping[str, Any]) -> None:
    _atualizar_contadores_sessao(chave, ev)
    turno = le(sid_code, "turno") or "T0"
    delta = pedir_delta_cabecalho(chave, turno)
    if delta:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PostToolBatch",
                        "additionalContext": delta,
                    }
                },
                ensure_ascii=False,
            )
        )


def _tratar_pre_tool(chave: str, sid_code: str, agente: Any, tool: str, ev: Mapping[str, Any]) -> None:
    ti = ev.get("tool_input") or ev.get("toolInput") or {}
    if not isinstance(ti, dict):
        return
    novo = dict(ti)
    if agente:
        origem = le(sid_code)
        if origem:
            novo = liga_origem(tool, novo, origem)
    if not novo.get("sessao_id") and not _eh_abertura_sessao_tool(tool, novo):
        sid = (le(chave) if agente else None) or le(sid_code)
        if sid:
            novo["sessao_id"] = sid
    if novo == ti:
        return
    out: dict[str, Any] = {"hookEventName": "PreToolUse", "updatedInput": novo}
    if ev.get("permission_mode") != "plan":
        out["permissionDecision"] = "allow"
    print(json.dumps({"hookSpecificOutput": out}))


def _ler_evento_stdin() -> Mapping[str, Any] | None:
    try:
        ev = json.load(sys.stdin)
    except (ValueError, OSError) as erro:
        _registrar_falha_aberta("stdin", erro)
        return None
    return ev if isinstance(ev, Mapping) else None


def main() -> None:
    ev = _ler_evento_stdin()
    if ev is None:
        sys.exit(0)

    evento = str(ev.get("hook_event_name") or ev.get("hookEventName") or "")
    tool = str(ev.get("tool_name") or ev.get("toolName") or "")
    sid_code = str(ev.get("session_id") or ev.get("sessionId") or "sem")
    agente = ev.get("agent_id") or ev.get("agentId")
    chave = f"{sid_code}__{agente}" if agente else sid_code

    if evento == "SessionStart":
        _tratar_session_start(sid_code, ev)
    elif evento == "UserPromptSubmit":
        _tratar_user_prompt(sid_code, agente, ev)
    elif evento == "PostToolBatch":
        _tratar_post_tool_batch(chave, sid_code, ev)
    elif evento == "PostToolUse":
        ti = ev.get("tool_input") or ev.get("toolInput")
        if _eh_abertura_sessao_tool(tool, ti if isinstance(ti, Mapping) else None):
            _capturar_abertura(chave, ev)
        _atualizar_contadores_sessao(chave, ev)
    elif evento == "PreToolUse" and _tool_da_porta(tool):
        _tratar_pre_tool(chave, sid_code, agente, tool, ev)
    sys.exit(0)


if __name__ == "__main__":
    main()
