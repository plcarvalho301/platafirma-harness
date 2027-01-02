"""Verificação em produção do contrato de respostas de `/api/rastreador/*` na `stack:taipa`.

Extrai `/app` do contêiner ativo `taipa-servidor-das-telas`, confere a declaração explícita de
`CONTRATO_RESPOSTAS_RASTREADOR` em `app/rastreador/rotas.py` e exercita as rotas de leitura JSON
em memória via protocolo ASGI 3.0 com porta das telas simulada no envelope dos verbos `tarefas` e
`fila`, barrando perda de campos obrigatórios como `classe` em `rota_chave`.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import secrets
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..coleta_visual import pasta_importavel
from ..emissao import resolver_versao_servico_real
from ..tipos import Apontamento, Recusa, VereditoItem
from .producao_operacao import item_veredito

_ALVO_CONTRATO = "servico:taipa:servidor-das-telas:contrato-rastreador"
_NOME_CONTEINER_SRV = "taipa-servidor-das-telas"
_HTTP_OK = 200
_PORTA_LOCAL_SIMULADA = 8000
_INDICE_SLUG_BALDE = 1
_INDICE_CHAVE_BALDE = 2
_BYTES_IDENTIDADE_SONDA = 12

# Piso mínimo exigido por `tela:rastreador` para cada rota de leitura JSON sob `/api/rastreador/*`.
_PISO_CONTRATO_RASTREADOR: Mapping[str, tuple[str, ...]] = {
    "GET /api/rastreador/itens": ("itens", "total", "proximo"),
    "GET /api/rastreador/itens/{ref}": ("chave", "titulo", "nivel", "fluxo", "estado"),
    "GET /api/rastreador/itens/{ref}/tarefas": ("itens", "total", "proximo"),
    "GET /api/rastreador/itens/{ref}/tarefas/{numero}": ("chave", "numero", "titulo", "estado"),
    "GET /api/rastreador/itens/{ref}/insumos": ("itens", "total", "proximo"),
    "GET /api/rastreador/itens/{ref}/insumos/{numero}": ("chave", "numero", "estado"),
    "GET /api/rastreador/itens/{ref}/comentarios": ("itens", "total", "proximo"),
    "GET /api/rastreador/itens/{ref}/transicoes": ("itens", "total", "proximo"),
    "GET /api/rastreador/chaves/{chave}": ("chave", "classe"),
    "GET /api/rastreador/fluxos": ("itens", "total", "proximo"),
    "GET /api/rastreador/compromisso": ("fluxo", "saidas_dono"),
    "GET /api/rastreador/registro": ("cadeiras", "capacidades", "produtos", "classes_de_alvo"),
    "GET /api/rastreador/carimbo": ("mudado_em", "total"),
    "GET /api/rastreador/espera-dono": ("itens", "total", "orfaos", "proximo"),
    "GET /api/rastreador/baldes/esquemas": ("total", "baldes"),
    "GET /api/rastreador/baldes/{slug}": ("balde", "itens", "total", "abertas", "saidas"),
    "GET /api/rastreador/baldes/{slug}/{chave}": ("balde", "chave", "estado"),
}

_CASOS_ROTA: tuple[tuple[str, str], ...] = (
    ("GET /api/rastreador/itens", "/api/rastreador/itens"),
    ("GET /api/rastreador/itens/{ref}", "/api/rastreador/itens/2026.5283"),
    ("GET /api/rastreador/itens/{ref}/tarefas", "/api/rastreador/itens/2026.5283/tarefas"),
    ("GET /api/rastreador/itens/{ref}/tarefas/{numero}", "/api/rastreador/itens/2026.5283/tarefas/1"),
    ("GET /api/rastreador/itens/{ref}/insumos", "/api/rastreador/itens/2026.5283/insumos"),
    ("GET /api/rastreador/itens/{ref}/insumos/{numero}", "/api/rastreador/itens/2026.5283/insumos/1"),
    ("GET /api/rastreador/itens/{ref}/comentarios", "/api/rastreador/itens/2026.5283/comentarios"),
    ("GET /api/rastreador/itens/{ref}/transicoes", "/api/rastreador/itens/2026.5283/transicoes"),
    ("GET /api/rastreador/chaves/{chave}", "/api/rastreador/chaves/2026.5283"),
    ("GET /api/rastreador/fluxos", "/api/rastreador/fluxos"),
    ("GET /api/rastreador/compromisso", "/api/rastreador/compromisso"),
    ("GET /api/rastreador/registro", "/api/rastreador/registro"),
    ("GET /api/rastreador/carimbo", "/api/rastreador/carimbo"),
    ("GET /api/rastreador/espera-dono", "/api/rastreador/espera-dono"),
    ("GET /api/rastreador/baldes/esquemas", "/api/rastreador/baldes/esquemas"),
    ("GET /api/rastreador/baldes/{slug}", "/api/rastreador/baldes/debito-tecnico"),
    ("GET /api/rastreador/baldes/{slug}/{chave}", "/api/rastreador/baldes/debito-tecnico/2026.0001.dt"),
)

_FIXTURES_TAREFAS_LER: Mapping[str, dict[str, Any]] = {
    "compromisso": {
        "chave": "compromisso",
        "classe": "compromisso",
        "dado": {"fluxo": {"fluxo": "entregar-valor"}, "saidas_dono": []},
    },
    "registro": {
        "chave": "registro",
        "classe": "registro",
        "dado": {
            "cadeiras": ["design"],
            "capacidades": [],
            "produtos": [],
            "classes_de_alvo": ["servico"],
        },
    },
    "carimbo": {
        "chave": "carimbo",
        "classe": "carimbo",
        "dado": {"mudado_em": "2027-01-02T00:00:00+00:00", "total": 1},
    },
}


def _envelope_stdout(dado: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
    return _HTTP_OK, {
        "exit_code": 0,
        "stdout": {"texto": json.dumps(dado, ensure_ascii=False)},
    }


def _responder_tarefas(ato: str, args: list[str]) -> tuple[int, dict[str, Any]]:
    if ato == "listar":
        if "espera-dono" in args:
            return _envelope_stdout({"itens": [], "total": 0, "orfaos": 0, "cursor": None})
        return _envelope_stdout({"itens": [], "total": 0, "cursor": None})
    alvo = args[0] if args else ""
    if "--campos" in args:
        return _envelope_stdout({"chave": alvo, "classe": "card", "dado": {"chave": alvo}})
    if alvo in _FIXTURES_TAREFAS_LER:
        return _envelope_stdout(_FIXTURES_TAREFAS_LER[alvo])
    if alvo.startswith("insumo:"):
        return _envelope_stdout(
            {"chave": alvo, "classe": "insumo", "dado": {"chave": alvo, "numero": 1, "estado": "em-escrita"}}
        )
    if ".t" in alvo:
        return _envelope_stdout(
            {
                "chave": alvo,
                "classe": "tarefa",
                "dado": {"chave": alvo, "numero": 1, "titulo": "Tarefa", "estado": "aberta"},
            }
        )
    return _envelope_stdout(
        {
            "chave": alvo,
            "classe": "card",
            "dado": {
                "chave": alvo,
                "titulo": "Card",
                "nivel": "story",
                "fluxo": "entregar-valor",
                "estado": "capturando",
            },
        }
    )


def _responder_fila(ato: str, args: list[str]) -> tuple[int, dict[str, Any]]:
    if ato == "listar" and "--esquemas" in args:
        return _envelope_stdout({"total": 1, "baldes": [{"balde": "debito-tecnico", "nome": "Débito técnico"}]})
    slug = args[_INDICE_SLUG_BALDE] if len(args) > _INDICE_SLUG_BALDE else "debito-tecnico"
    if ato == "listar":
        return _envelope_stdout({"balde": slug, "itens": [], "total": 0, "abertas": 0, "saidas": 0})
    chave = args[_INDICE_CHAVE_BALDE] if len(args) > _INDICE_CHAVE_BALDE else "2026.0001.dt"
    return _envelope_stdout({"balde": slug, "chave": chave, "estado": "aberta"})


async def _enviar_porta_simulada(_identidade: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    verbo = str(payload.get("verbo") or "")
    ato = str(payload.get("ato") or "")
    args = [str(a) for a in (payload.get("args") or [])]
    if verbo == "tarefas":
        return _responder_tarefas(ato, args)
    if verbo == "fila":
        return _responder_fila(ato, args)
    return _envelope_stdout({})


def _localizar_conteiner_servidor(ctx: Any) -> Mapping[str, Any] | None:
    for cont in ctx.retrato_host.get("conteineres") or []:
        if not isinstance(cont, Mapping):
            continue
        nome = str(cont.get("nome") or "")
        svc = str(cont.get("servico_compose") or "")
        if nome == _NOME_CONTEINER_SRV or svc == "servidor-das-telas":
            return cont
    return None


def _carregar_modulo(caminho: Path, prefixo: str, dir_base: Path) -> tuple[str, Any]:
    nome_mod = f"_{prefixo}_{hashlib.sha256(str(caminho).encode()).hexdigest()[:10]}"
    spec = importlib.util.spec_from_file_location(nome_mod, str(caminho))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"não foi possível preparar a carga de {caminho.name}")
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[nome_mod] = modulo
    with pasta_importavel(dir_base):
        spec.loader.exec_module(modulo)
    return nome_mod, modulo


def _checar_contrato_declarado(
    mod_rotas: Any,
) -> tuple[dict[str, tuple[str, ...]], list[str]]:
    declarado = getattr(mod_rotas, "CONTRATO_RESPOSTAS_RASTREADOR", None)
    erros: list[str] = []
    efetivo: dict[str, tuple[str, ...]] = {k: tuple(v) for k, v in _PISO_CONTRATO_RASTREADOR.items()}
    if not isinstance(declarado, Mapping) or not declarado:
        erros.append("CONTRATO_RESPOSTAS_RASTREADOR ausente ou vazio em app/rastreador/rotas.py")
        return efetivo, erros

    for rota, piso in _PISO_CONTRATO_RASTREADOR.items():
        chaves_decl = declarado.get(rota)
        if not isinstance(chaves_decl, (tuple, list, set, frozenset)):
            erros.append(f"rota '{rota}' ausente em CONTRATO_RESPOSTAS_RASTREADOR")
            continue
        conjunto_decl = {str(c) for c in chaves_decl}
        faltando = [c for c in piso if c not in conjunto_decl]
        if faltando:
            erros.append(
                f"CONTRATO_RESPOSTAS_RASTREADOR omite chave(s) {', '.join(faltando)} em '{rota}'"
            )
        efetivo[rota] = tuple(dict.fromkeys((*piso, *sorted(conjunto_decl))))
    return efetivo, erros


async def _chamar_get_asgi(app: Any, caminho: str, cabecalho_identidade: bytes) -> tuple[int, bytes]:
    status_resp = 0
    partes: list[bytes] = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": caminho,
        "raw_path": caminho.encode("ascii"),
        "query_string": b"",
        "headers": [(b"x-forwarded-access-token", cabecalho_identidade)],
        "client": ("127.0.0.1", 0),
        "server": ("127.0.0.1", _PORTA_LOCAL_SIMULADA),
    }

    async def _receber() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _enviar(mensagem: Mapping[str, Any]) -> None:
        nonlocal status_resp
        tipo = mensagem.get("type")
        if tipo == "http.response.start":
            status_resp = int(mensagem.get("status") or 0)
        elif tipo == "http.response.body":
            corpo = mensagem.get("body")
            if corpo:
                partes.append(bytes(corpo))

    await app(scope, _receber, _enviar)
    return status_resp, b"".join(partes)


async def _exercitar_rotas(
    app: Any,
    contrato_efetivo: Mapping[str, tuple[str, ...]],
    validar_fn: Any,
) -> tuple[list[str], int]:
    erros: list[str] = []
    cab_identidade = secrets.token_hex(_BYTES_IDENTIDADE_SONDA).encode("ascii")
    for rota_chave, caminho_http in _CASOS_ROTA:
        status, bruto = await _chamar_get_asgi(app, caminho_http, cab_identidade)
        if status != _HTTP_OK:
            erros.append(f"{rota_chave} respondeu HTTP {status} (esperado 200)")
            continue
        try:
            corpo = json.loads(bruto.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            erros.append(f"{rota_chave} devolveu corpo fora de JSON")
            continue
        if not isinstance(corpo, Mapping):
            erros.append(f"{rota_chave} devolveu JSON sem objeto raiz")
            continue
        obrigatorias = contrato_efetivo.get(rota_chave, ())
        ausentes = [c for c in obrigatorias if c not in corpo]
        if callable(validar_fn):
            for c in validar_fn(rota_chave, corpo):
                if c not in ausentes:
                    ausentes.append(c)
        if ausentes:
            erros.append(f"{rota_chave} omitiu chave(s) obrigatória(s): {', '.join(ausentes)}")
    return erros, len(_CASOS_ROTA)


def _avaliar_pasta_servidor(dir_srv: Path) -> tuple[list[str], int]:
    arq_app = dir_srv / "app.py"
    arq_rotas = dir_srv / "app" / "rastreador" / "rotas.py"
    if not arq_app.is_file() or not arq_rotas.is_file():
        return [f"arquivos do controlador ausentes em {dir_srv}"], 0

    modulos_antes = set(sys.modules)
    try:
        _, mod_rotas = _carregar_modulo(arq_rotas, "pf_taipa_rotas", dir_srv)
        contrato_efetivo, erros_decl = _checar_contrato_declarado(mod_rotas)
        validar_fn = getattr(mod_rotas, "validar_forma_resposta", None)
        _, mod_app = _carregar_modulo(arq_app, "pf_taipa_app", dir_srv)
        criar_app = getattr(mod_app, "criar_app", None)
        if not callable(criar_app):
            return [*erros_decl, "app.py carregado sem função criar_app"], 0
        app = criar_app(
            app_dir=dir_srv / "app",
            erro_dir=dir_srv / "erro",
            ativos_dir=dir_srv / "ativos",
            enviar_porta=_enviar_porta_simulada,
        )
        erros_exec, total = asyncio.run(_exercitar_rotas(app, contrato_efetivo, validar_fn))
        return [*erros_decl, *erros_exec], total
    finally:
        for nome in list(sys.modules):
            if nome not in modulos_antes and nome.startswith(("_pf_taipa_", "pf_tela_")):
                sys.modules.pop(nome, None)


def verificar_contrato_servidor_telas(ctx: Any) -> tuple[list[VereditoItem], bool]:
    """Confere o contrato de respostas de `/api/rastreador/*` no contêiner `taipa-servidor-das-telas`."""
    cont = _localizar_conteiner_servidor(ctx)
    if cont is None or not cont.get("ativo"):
        return [], False
    if not hasattr(ctx.adaptador, "extrair_arquivo_conteiner"):
        return [], False

    motor = ctx.regua.servico
    id_cont = str(cont.get("id") or cont.get("nome") or _NOME_CONTEINER_SRV)
    prazo_ms = int(max(1000.0, (ctx.limite_mono - time.monotonic()) * 1000.0))

    try:
        with tempfile.TemporaryDirectory(prefix="pf-taipa-contrato-") as tmp:
            dir_srv = ctx.adaptador.extrair_arquivo_conteiner(
                id_cont,
                "/app",
                Path(tmp) / "servidor-das-telas",
                prazo_ms,
            )
            erros, total = _avaliar_pasta_servidor(dir_srv)
    except (Recusa, RuntimeError, OSError, ValueError) as exc:
        ap = (
            "PR0",
            _NOME_CONTEINER_SRV,
            f"não foi possível conferir o contrato das rotas /api/rastreador/*: {exc}",
            "inspecione taipa-servidor-das-telas e repita a verificação de stack:taipa",
        )
        return [item_veredito(_ALVO_CONTRATO, "nao-sei", motor, apontamento=ap)], True

    if erros:
        apontamentos = tuple(
            Apontamento(
                item="PR14",
                alvo=_ALVO_CONTRATO,
                lugar="platafirma-ui@app/rastreador/rotas.py",
                exigencia=msg,
                severidade="bloqueante",
                cura="alinhe CONTRATO_RESPOSTAS_RASTREADOR e as respostas das rotas /api/rastreador/* em app/rastreador/rotas.py",
            )
            for msg in erros
        )
        return [
            VereditoItem(
                alvo=_ALVO_CONTRATO,
                resultado="nao",
                constatacao="divergente",
                apontamentos=apontamentos,
                motor=motor,
                versao_servico=resolver_versao_servico_real(),
                servido={"conteiner": _NOME_CONTEINER_SRV, "rotas_verificadas": total, "divergencias": len(erros)},
            )
        ], False

    return [
        item_veredito(
            _ALVO_CONTRATO,
            "sim",
            motor,
            servido={"conteiner": _NOME_CONTEINER_SRV, "rotas_verificadas": total},
        )
    ], False
