# componente: componente:verbo-seg
"""Atos próprios do verbo `seg keycloak` sobre o provedor de identidade.

Implementa `cadastrar-cliente`, `ajustar-fluxo` e `entradas` reutilizando o canal
interno de `bin/seg keycloak --`, que já renova a sessão administrativa do `kcadm`
e oculta qualquer valor de segredo antes de devolver a resposta.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

_LIB_DIR = Path(__file__).resolve().parents[1]
if str(_LIB_DIR) not in sys.path:
    sys.path.insert(0, str(_LIB_DIR))

from cliente_io.recusa import Recusa, escrever
from segredo.ocultar_do_kcadm import ocultar

_BIN_SEG = Path(__file__).resolve().parents[2] / "bin" / "seg"
_REALM = "platafirma"
_PRAZO_KCADM_S = 60
_LIMITE_PADRAO = 50
_LIMITE_MAX = 500
_RE_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EXIGENCIAS_VALIDAS = frozenset({"REQUIRED", "ALTERNATIVE", "CONDITIONAL", "DISABLED"})
_SINAIS_INDISPONIVEL = (
    "connection refused",
    "cannot connect",
    "no such container",
    "is not running",
    "timed out",
    "timeout",
    "name or service not known",
)
_USOS_FLUXO: dict[str, str] = {
    "primeiro-login-externo": "firstBrokerLoginFlow",
    "navegador": "browserFlow",
    "cadastro": "registrationFlow",
    "grant-direto": "directGrantFlow",
    "redefinicao-de-senha": "resetCredentialsFlow",
    "cliente": "clientAuthenticationFlow",
    "docker": "dockerAuthenticationFlow",
    "firstBrokerLoginFlow": "firstBrokerLoginFlow",
    "browserFlow": "browserFlow",
    "registrationFlow": "registrationFlow",
    "directGrantFlow": "directGrantFlow",
    "resetCredentialsFlow": "resetCredentialsFlow",
    "clientAuthenticationFlow": "clientAuthenticationFlow",
    "dockerAuthenticationFlow": "dockerAuthenticationFlow",
}
_CAMPOS_BINDING = (
    "browserFlow",
    "registrationFlow",
    "directGrantFlow",
    "resetCredentialsFlow",
    "clientAuthenticationFlow",
    "dockerAuthenticationFlow",
    "firstBrokerLoginFlow",
)


@dataclass(frozen=True, slots=True)
class PassoFluxo:
    """Um passo ordenado do fluxo de autenticação e sua exigência no Keycloak."""

    passo: str
    exigencia: str


def _resumir_erro(texto: str) -> str:
    linhas = [ln.strip() for ln in ocultar(texto).splitlines() if ln.strip()]
    if not linhas:
        return "o provedor recusou a operação sem detalhe"
    resumo = " | ".join(linhas[:3])
    return resumo[:300]


def _chamar_kcadm(args: Sequence[str], *, entrada: str | None = None, onde: str) -> str:
    env = {k: v for k, v in os.environ.items() if k != "PF_DESFECHO_ARQUIVO"}
    cmd = [str(_BIN_SEG), "keycloak", "--", *args]
    try:
        proc = subprocess.run(
            cmd,
            input=entrada,
            capture_output=True,
            text=True,
            timeout=_PRAZO_KCADM_S,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Recusa(
            3,
            "dependencia-indisponivel",
            onde=onde,
            recebido=" ".join(args[:3]),
            fatos={"dependencia": f"Keycloak ({exc})", "ato": "keycloak"},
        ) from exc
    saida = ocultar((proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else ""))
    if proc.returncode != 0:
        resumo = _resumir_erro(saida)
        baixo = resumo.lower()
        if any(sinal in baixo for sinal in _SINAIS_INDISPONIVEL):
            raise Recusa(
                3,
                "dependencia-indisponivel",
                onde=onde,
                recebido=" ".join(args[:3]),
                fatos={"dependencia": f"Keycloak ({resumo})", "ato": "keycloak"},
            )
        raise Recusa(
            2,
            "recusa-do-provedor",
            onde=onde,
            recebido=" ".join(args[:3]),
            fatos={"causa": resumo},
        )
    return ocultar(proc.stdout or "")


def _json_kcadm(args: Sequence[str], *, onde: str) -> Any:
    bruto = _chamar_kcadm(args, onde=onde).strip()
    if not bruto:
        return []
    try:
        return json.loads(bruto)
    except ValueError as exc:
        raise Recusa(
            3,
            "dependencia-indisponivel",
            onde=onde,
            recebido=" ".join(args[:3]),
            fatos={"dependencia": f"resposta inválida do Keycloak ({exc})", "ato": "keycloak"},
        ) from exc


def _parse_cadastrar_cliente(args: Sequence[str]) -> tuple[str, list[str], bool]:
    onde = "seg keycloak cadastrar-cliente"
    client_id = ""
    redirects: list[str] = []
    como_json = False
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--json":
            como_json = True
            i += 1
        elif tok == "--redirect":
            if i + 1 >= len(args) or not args[i + 1].strip():
                raise Recusa(2, "argumento-ausente", onde=onde, recebido=tok, fatos={"argumento": "--redirect <uri>"})
            redirects.append(args[i + 1].strip())
            i += 2
        elif tok.startswith("--redirect="):
            val = tok.partition("=")[2].strip()
            if not val:
                raise Recusa(2, "argumento-ausente", onde=onde, recebido=tok, fatos={"argumento": "--redirect <uri>"})
            redirects.append(val)
            i += 1
        elif tok.startswith("-"):
            raise Recusa(2, "flag-desconhecida", onde=onde, recebido=tok, fatos={"flag": tok})
        elif not client_id:
            client_id = tok.strip()
            i += 1
        else:
            raise Recusa(2, "argumento-excedente", onde=onde, recebido=tok, fatos={"excedente": tok})
    if not client_id or any(ch.isspace() for ch in client_id):
        raise Recusa(2, "argumento-ausente", onde=onde, recebido=client_id, fatos={"argumento": "<clientId>"})
    if not redirects:
        raise Recusa(2, "argumento-ausente", onde=onde, recebido=client_id, fatos={"argumento": "--redirect <uri>"})
    return client_id, list(dict.fromkeys(redirects)), como_json


def _garantir_mapper_ops_mcp(id_cliente: str, *, onde: str) -> None:
    mappers = _json_kcadm(["get", f"clients/{id_cliente}/protocol-mappers/models", "-r", _REALM], onde=onde)
    ja_tem = any(
        isinstance(m, Mapping)
        and m.get("name") == "aud-ops-mcp"
        and (m.get("config") or {}).get("included.custom.audience") == "ops-mcp"
        for m in (mappers if isinstance(mappers, list) else [])
    )
    if ja_tem:
        return
    corpo_mapper = {
        "name": "aud-ops-mcp",
        "protocol": "openid-connect",
        "protocolMapper": "oidc-audience-mapper",
        "consentRequired": False,
        "config": {
            "id.token.claim": "false",
            "access.token.claim": "true",
            "introspection.token.claim": "true",
            "included.custom.audience": "ops-mcp",
            "userinfo.token.claim": "false",
        },
    }
    _chamar_kcadm(
        ["create", f"clients/{id_cliente}/protocol-mappers/models", "-r", _REALM, "-f", "-"],
        entrada=json.dumps(corpo_mapper, ensure_ascii=False),
        onde=onde,
    )


def _formatar_cliente(cliente: Mapping[str, Any], mappers: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    attrs = cliente.get("attributes") if isinstance(cliente.get("attributes"), Mapping) else {}
    return {
        "id": str(cliente.get("id") or ""),
        "clientId": str(cliente.get("clientId") or ""),
        "enabled": bool(cliente.get("enabled")),
        "publicClient": bool(cliente.get("publicClient")),
        "redirectUris": list(cliente.get("redirectUris") or []),
        "pkce": str(attrs.get("pkce.code.challenge.method") or ""),
        "protocolMappers": [
            {
                "name": str(m.get("name") or ""),
                "audience": str((m.get("config") or {}).get("included.custom.audience") or ""),
            }
            for m in mappers
            if isinstance(m, Mapping)
        ],
    }


def cmd_cadastrar_cliente(args: Sequence[str]) -> int:
    """Cria ou atualiza o retorno de login de um cliente público com PKCE e `ops-mcp`."""
    onde = "seg keycloak cadastrar-cliente"
    client_id, redirects, como_json = _parse_cadastrar_cliente(args)
    achados = _json_kcadm(["get", "clients", "-r", _REALM, "-q", f"clientId={client_id}"], onde=onde)
    existente = next(
        (c for c in (achados if isinstance(achados, list) else []) if isinstance(c, Mapping) and c.get("clientId") == client_id),
        None,
    )
    if existente is None:
        corpo = {
            "clientId": client_id,
            "enabled": True,
            "publicClient": True,
            "standardFlowEnabled": True,
            "implicitFlowEnabled": False,
            "directAccessGrantsEnabled": False,
            "serviceAccountsEnabled": False,
            "protocol": "openid-connect",
            "redirectUris": redirects,
            "webOrigins": [],
            "attributes": {"pkce.code.challenge.method": "S256"},
            "optionalClientScopes": ["offline_access"],
        }
        id_criado = _chamar_kcadm(
            ["create", "clients", "-r", _REALM, "-f", "-", "-i"],
            entrada=json.dumps(corpo, ensure_ascii=False),
            onde=onde,
        ).strip()
        id_cliente = id_criado.splitlines()[-1].strip() if id_criado else ""
        if not id_cliente:
            relidos = _json_kcadm(["get", "clients", "-r", _REALM, "-q", f"clientId={client_id}"], onde=onde)
            ach = next((c for c in relidos if c.get("clientId") == client_id), None)
            id_cliente = str((ach or {}).get("id") or "")
    else:
        id_cliente = str(existente["id"])
        atuais = list(existente.get("redirectUris") or [])
        if sorted(atuais) != sorted(redirects):
            _chamar_kcadm(
                ["update", f"clients/{id_cliente}", "-r", _REALM, "-s", f"redirectUris={json.dumps(redirects)}"],
                onde=onde,
            )

    _garantir_mapper_ops_mcp(id_cliente, onde=onde)
    cliente_final = _json_kcadm(["get", f"clients/{id_cliente}", "-r", _REALM], onde=onde)
    mappers_finais = _json_kcadm(["get", f"clients/{id_cliente}/protocol-mappers/models", "-r", _REALM], onde=onde)
    resumo = _formatar_cliente(cliente_final, mappers_finais if isinstance(mappers_finais, list) else [])
    if como_json:
        sys.stdout.write(json.dumps(resumo, ensure_ascii=False) + "\n")
    else:
        mappers_txt = ", ".join(
            f"{m['name']}({m['audience']})" if m["audience"] else m["name"] for m in resumo["protocolMappers"]
        )
        linhas = [
            f"cliente: {resumo['clientId']} ({resumo['id']})",
            f"ativo: {'sim' if resumo['enabled'] else 'não'} · público: {'sim' if resumo['publicClient'] else 'não'} · pkce: {resumo['pkce'] or '-'}",
            f"redirects: {', '.join(resumo['redirectUris']) or '-'}",
            f"mappers: {mappers_txt or '-'}",
        ]
        sys.stdout.write("\n".join(linhas) + "\n")
    return 0


def _parse_ajustar_fluxo(args: Sequence[str]) -> tuple[str, str | None, str | None, bool]:
    onde = "seg keycloak ajustar-fluxo"
    nome = ""
    uso: str | None = None
    descricao: str | None = None
    como_json = False
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--json":
            como_json = True
            i += 1
        elif tok in ("--uso", "--descricao"):
            if i + 1 >= len(args) or not args[i + 1].strip():
                raise Recusa(2, "argumento-ausente", onde=onde, recebido=tok, fatos={"argumento": f"{tok} <valor>"})
            val = args[i + 1].strip()
            if tok == "--uso":
                uso = val
            else:
                descricao = val
            i += 2
        elif tok.startswith("--uso="):
            uso = tok.partition("=")[2].strip()
            i += 1
        elif tok.startswith("--descricao="):
            descricao = tok.partition("=")[2].strip()
            i += 1
        elif tok.startswith("-"):
            raise Recusa(2, "flag-desconhecida", onde=onde, recebido=tok, fatos={"flag": tok})
        elif not nome:
            nome = tok.strip()
            i += 1
        else:
            raise Recusa(2, "argumento-excedente", onde=onde, recebido=tok, fatos={"excedente": tok})
    if not nome:
        raise Recusa(2, "argumento-ausente", onde=onde, recebido="", fatos={"argumento": "<nome>"})
    campo_uso: str | None = None
    if uso is not None:
        campo_uso = _USOS_FLUXO.get(uso)
        if campo_uso is None:
            raise Recusa(
                2,
                "valor-fora-da-lista",
                onde=onde,
                recebido=uso,
                fatos={"valor": uso, "aceitos": sorted(_USOS_FLUXO)},
            )
    return nome, campo_uso, descricao, como_json


def _ler_passos_stdin(*, onde: str) -> tuple[list[PassoFluxo], str | None]:
    bruto = sys.stdin.read().strip()
    if not bruto:
        raise Recusa(2, "entrada-vazia", onde=onde, recebido="stdin", fatos={"alvo": "passos do fluxo"})
    try:
        dados = yaml.safe_load(bruto)
    except yaml.YAMLError as exc:
        raise Recusa(2, "forma-invalida", onde=onde, recebido=str(exc)[:120]) from exc
    desc_stdin: str | None = None
    if isinstance(dados, Mapping):
        if isinstance(dados.get("descricao"), str):
            desc_stdin = dados["descricao"].strip()
        itens = dados.get("passos")
    elif isinstance(dados, list):
        itens = dados
    else:
        itens = None
    if not isinstance(itens, list) or not itens:
        raise Recusa(2, "forma-invalida", onde=onde, recebido="passos", fatos={"esperado": "lista não vazia de passos"})
    passos: list[PassoFluxo] = []
    for item in itens:
        if not isinstance(item, Mapping):
            raise Recusa(2, "forma-invalida", onde=onde, recebido=str(item)[:80])
        prov = str(item.get("passo") or item.get("provider") or item.get("authenticator") or item.get("providerId") or "").strip()
        exig = str(item.get("exigencia") or item.get("requirement") or "").strip().upper()
        if not prov or exig not in _EXIGENCIAS_VALIDAS:
            raise Recusa(
                2,
                "valor-fora-da-lista",
                onde=onde,
                recebido=f"{prov}:{exig}",
                fatos={"aceitos": sorted(_EXIGENCIAS_VALIDAS)},
            )
        passos.append(PassoFluxo(passo=prov, exigencia=exig))
    return passos, desc_stdin


def _execucoes_ordenadas(execucoes: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return sorted(
        (e for e in execucoes if isinstance(e, Mapping) and int(e.get("level") or 0) == 0),
        key=lambda e: (int(e.get("priority") or 0), int(e.get("index") or 0)),
    )


def _sincronizar_execucoes(nome: str, passos: Sequence[PassoFluxo], *, onde: str) -> list[Mapping[str, Any]]:
    enc = quote(nome, safe="")
    atuais = _execucoes_ordenadas(_json_kcadm(["get", f"authentication/flows/{enc}/executions", "-r", _REALM], onde=onde))
    pares_atuais = [(str(e.get("providerId") or ""), str(e.get("requirement") or "")) for e in atuais]
    pares_pedidos = [(p.passo, p.exigencia) for p in passos]
    if pares_atuais == pares_pedidos:
        return atuais

    provs_atuais = [p for p, _ in pares_atuais]
    provs_pedidos = [p.passo for p in passos]
    for p in passos:
        if p.passo not in provs_atuais:
            _chamar_kcadm(
                ["create", f"authentication/flows/{enc}/executions/execution", "-r", _REALM, "-f", "-"],
                entrada=json.dumps({"provider": p.passo}, ensure_ascii=False),
                onde=onde,
            )
            provs_atuais.append(p.passo)

    atuais = _execucoes_ordenadas(_json_kcadm(["get", f"authentication/flows/{enc}/executions", "-r", _REALM], onde=onde))
    for ex in atuais:
        if str(ex.get("providerId") or "") not in provs_pedidos:
            _chamar_kcadm(["delete", f"authentication/executions/{ex['id']}", "-r", _REALM], onde=onde)

    atuais = _execucoes_ordenadas(_json_kcadm(["get", f"authentication/flows/{enc}/executions", "-r", _REALM], onde=onde))
    for alvo_idx, passo in enumerate(passos):
        while True:
            pos = next((idx for idx, e in enumerate(atuais) if str(e.get("providerId") or "") == passo.passo), None)
            if pos is None or pos <= alvo_idx:
                break
            _chamar_kcadm(["create", f"authentication/executions/{atuais[pos]['id']}/raise-priority", "-r", _REALM], onde=onde)
            atuais = _execucoes_ordenadas(_json_kcadm(["get", f"authentication/flows/{enc}/executions", "-r", _REALM], onde=onde))

    por_prov = {str(e.get("providerId") or ""): e for e in atuais}
    for passo in passos:
        ex = por_prov.get(passo.passo)
        if ex is None:
            raise Recusa(2, "recusa-do-provedor", onde=onde, recebido=passo.passo, fatos={"causa": f"passo '{passo.passo}' ausente após ajuste"})
        if str(ex.get("requirement") or "") != passo.exigencia:
            _chamar_kcadm(
                ["update", f"authentication/flows/{enc}/executions", "-r", _REALM, "-f", "-"],
                entrada=json.dumps({"id": ex["id"], "requirement": passo.exigencia}, ensure_ascii=False),
                onde=onde,
            )

    finais = _execucoes_ordenadas(_json_kcadm(["get", f"authentication/flows/{enc}/executions", "-r", _REALM], onde=onde))
    pares_finais = [(str(e.get("providerId") or ""), str(e.get("requirement") or "")) for e in finais]
    if pares_finais != pares_pedidos:
        raise Recusa(
            2,
            "recusa-do-provedor",
            onde=onde,
            recebido=nome,
            fatos={"causa": "o fluxo no provedor não bateu com os passos pedidos; ele não entrou em uso"},
        )
    return finais


def cmd_ajustar_fluxo(args: Sequence[str]) -> int:
    """Cria ou ajusta um fluxo de login no Keycloak e opcionalmente o liga a um uso do realm."""
    onde = "seg keycloak ajustar-fluxo"
    nome, campo_uso, desc_flag, como_json = _parse_ajustar_fluxo(args)
    passos, desc_stdin = _ler_passos_stdin(onde=onde)
    descricao = desc_flag if desc_flag is not None else (desc_stdin or "")

    fluxos = _json_kcadm(["get", "authentication/flows", "-r", _REALM], onde=onde)
    fluxo = next((f for f in (fluxos if isinstance(fluxos, list) else []) if isinstance(f, Mapping) and f.get("alias") == nome), None)
    if fluxo is None:
        corpo = {
            "alias": nome,
            "description": descricao,
            "providerId": "basic-flow",
            "topLevel": True,
            "builtIn": False,
        }
        _chamar_kcadm(
            ["create", "authentication/flows", "-r", _REALM, "-f", "-"],
            entrada=json.dumps(corpo, ensure_ascii=False),
            onde=onde,
        )

    execucoes = _sincronizar_execucoes(nome, passos, onde=onde)
    if campo_uso is not None:
        _chamar_kcadm(["update", f"realms/{_REALM}", "-s", f"{campo_uso}={nome}"], onde=onde)

    realm_cfg = _json_kcadm(["get", f"realms/{_REALM}", "--fields", ",".join(_CAMPOS_BINDING)], onde=onde)
    usos_ativos = [
        campo for campo in _CAMPOS_BINDING if isinstance(realm_cfg, Mapping) and realm_cfg.get(campo) == nome
    ]
    resumo = {
        "fluxo": nome,
        "passos": [
            {
                "passo": str(e.get("providerId") or ""),
                "exigencia": str(e.get("requirement") or ""),
                "prioridade": int(e.get("priority") or 0),
            }
            for e in execucoes
        ],
        "usos": usos_ativos,
    }
    if como_json:
        sys.stdout.write(json.dumps(resumo, ensure_ascii=False) + "\n")
    else:
        linhas = [
            f"fluxo: {resumo['fluxo']}",
            f"usos: {', '.join(usos_ativos) or '(nenhum)'}",
            *[f"  {idx}. {p['passo']} ({p['exigencia']})" for idx, p in enumerate(resumo["passos"], start=1)],
        ]
        sys.stdout.write("\n".join(linhas) + "\n")
    return 0


def _parse_entradas(args: Sequence[str]) -> tuple[dict[str, Any], bool]:
    onde = "seg keycloak entradas"
    opcoes: dict[str, Any] = {"de": None, "ate": None, "cliente": None, "tipos": [], "limite": _LIMITE_PADRAO}
    como_json = False
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--json":
            como_json = True
            i += 1
        elif tok in ("--de", "--ate", "--cliente", "--tipo", "--limite"):
            if i + 1 >= len(args) or not args[i + 1].strip():
                raise Recusa(2, "argumento-ausente", onde=onde, recebido=tok, fatos={"argumento": f"{tok} <valor>"})
            val = args[i + 1].strip()
            if tok == "--tipo":
                opcoes["tipos"].append(val)
            else:
                opcoes[tok[2:]] = val
            i += 2
        elif tok.startswith("--") and "=" in tok:
            flag, val = tok.split("=", 1)
            if flag not in ("--de", "--ate", "--cliente", "--tipo", "--limite"):
                raise Recusa(2, "flag-desconhecida", onde=onde, recebido=flag, fatos={"flag": flag})
            if flag == "--tipo":
                opcoes["tipos"].append(val.strip())
            else:
                opcoes[flag[2:]] = val.strip()
            i += 1
        elif tok.startswith("-"):
            raise Recusa(2, "flag-desconhecida", onde=onde, recebido=tok, fatos={"flag": tok})
        else:
            raise Recusa(2, "argumento-excedente", onde=onde, recebido=tok, fatos={"excedente": tok})

    if opcoes["de"] is None:
        opcoes["de"] = datetime.now().strftime("%Y-%m-%d")
    for campo in ("de", "ate"):
        if opcoes[campo] is not None and not _RE_DATA.fullmatch(str(opcoes[campo])):
            raise Recusa(2, "forma-invalida", onde=f"--{campo}", recebido=str(opcoes[campo]))
    try:
        lim = int(opcoes["limite"])
    except (TypeError, ValueError) as exc:
        raise Recusa(2, "forma-invalida", onde="--limite", recebido=str(opcoes["limite"])) from exc
    if not 1 <= lim <= _LIMITE_MAX:
        raise Recusa(2, "forma-invalida", onde="--limite", recebido=str(lim))
    opcoes["limite"] = lim
    return opcoes, como_json


def _formatar_evento(ev: Mapping[str, Any]) -> dict[str, Any]:
    ms = ev.get("time")
    instante = (
        datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).astimezone().isoformat(timespec="seconds")
        if isinstance(ms, (int, float))
        else ""
    )
    item: dict[str, Any] = {
        "em": instante,
        "tipo": str(ev.get("type") or ""),
        "cliente": str(ev.get("clientId") or ""),
        "usuario": str(ev.get("userId") or ""),
        "ip": str(ev.get("ipAddress") or ""),
    }
    if ev.get("error"):
        item["erro"] = str(ev["error"])
    return item


def cmd_entradas(args: Sequence[str]) -> int:
    """Lê as entradas recentes de eventos do realm no Keycloak sem expor segredos."""
    onde = "seg keycloak entradas"
    op, como_json = _parse_entradas(args)
    cmd = ["get", "events", "-r", _REALM, "-q", f"dateFrom={op['de']}", "-q", f"max={op['limite']}"]
    if op["ate"]:
        cmd.extend(["-q", f"dateTo={op['ate']}"])
    if op["cliente"]:
        cmd.extend(["-q", f"client={op['cliente']}"])
    for tipo in op["tipos"]:
        cmd.extend(["-q", f"type={tipo}"])
    brutos = _json_kcadm(cmd, onde=onde)
    itens = [_formatar_evento(ev) for ev in (brutos if isinstance(brutos, list) else []) if isinstance(ev, Mapping)]
    if como_json:
        sys.stdout.write(json.dumps({"de": op["de"], "ate": op["ate"], "total": len(itens), "entradas": itens}, ensure_ascii=False) + "\n")
    elif not itens:
        sys.stdout.write(f"nenhuma entrada encontrada desde {op['de']}\n")
    else:
        for it in itens:
            erro = f" · erro={it['erro']}" if it.get("erro") else ""
            sys.stdout.write(f"{it['em']} · {it['tipo']} · cliente={it['cliente'] or '-'} · usuario={it['usuario'] or '-'} · ip={it['ip'] or '-'}{erro}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada dos subcomandos próprios de `seg keycloak`."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return escrever(Recusa(2, "argumento-ausente", onde="seg keycloak", recebido="", fatos={"argumento": "<subcomando>"}), verbo="seg", ato="keycloak")
    sub, resto = args[0], args[1:]
    try:
        if sub == "cadastrar-cliente":
            return cmd_cadastrar_cliente(resto)
        if sub == "ajustar-fluxo":
            return cmd_ajustar_fluxo(resto)
        if sub == "entradas":
            return cmd_entradas(resto)
        raise Recusa(2, "forma-invalida", onde="seg keycloak", recebido=sub)
    except Recusa as rec:
        return escrever(rec, verbo="seg", ato="keycloak")


if __name__ == "__main__":
    raise SystemExit(main())
