# componente: componente:descanso
"""As três coletas que o descanso dispara em segundo plano (regra 30 da F4269, #4490, #4958).

  encerramento  o evento `sessao_encerrada`, desfecho `descanso` (substitui o carimbo mem:<cadeira> da casa velha)
  observacoes   cada observação declarada pela cadeira no encerramento passa pela tabela de triagem por classe
                afetada: desconformidades dos quatro baldes declarados vão para `fila enviar balde <slug>`,
                débitos técnicos e achados vão para `tarefas dt admitir --tipo <tipo>`, e sinais comuns seguem
                via `fila enviar componente:eventos`, descartando negativas puras analíticas; falhas são isoladas
                por item e relatadas em `coleta_observacoes` com `gravadas`, `recusadas`, `descartadas`,
                `por_destino` e `falhas`
  arestas       o que a fita puxou de fora da cadeira: cada tool chamada na sessão cujo `# dono:` no cabeçalho do
                bin é outra cadeira vira uma mensagem da porta (`quem=porta`) à cadeira via `fila enviar
                componente:eventos`, com `sobre=sessao:<id>`, os giros em `apoio` e as pontas com ficha em
                `etiqueta`; emite `coleta_arestas`

A escrita na família `mensagem` passa por `fila enviar componente:eventos` (produtor `harness:fila`), preservando
`quem`, `destinatario`, `cita`, `apoio` e `etiqueta` sem tocar na malha Valkey. Cada coleta roda sozinha: a que
falha emite `coleta_falhou` no oplog com o nome e o erro, e as outras seguem.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

_LIB = Path(__file__).resolve().parents[1]
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

import oplog

from . import eventos
from .publicar import (
    FicharioFixtura,
    ObservacaoBaldeDeclarado,
    ObservacaoRastreador,
    Recusada,
    SemDestino,
    classificar_classe_afetada,
    fichario_do_ambiente,
    normalizar_observacao_balde,
)

NOMES = ("encerramento", "observacoes", "arestas")
DESTINO_EVENTOS = "componente:eventos"
QUEM_DA_PORTA = "porta"
TIPO_DA_COLETA = "afirmacao"
APOIO_MAX = 20
TIMEOUT_FILA_S = 15.0
TIMEOUT_TAREFAS_S = 15.0
EXIT_RECUSADA = 2
EXIT_TAREFAS_RECUSA = frozenset({2, 4})
FALHA_MOTIVO_MAX = 240
JANELA_DIAS_PASSADO = 2
JANELA_DIAS_FUTURO = 1
CABECALHO_MAX_BYTES = 4000
PREFIXOS_APOIO_ANALITICO = ("busca:", "evento:")
_CAMPO = {
    "dono": re.compile(r"^#\s*dono:\s*(\S+)", re.MULTILINE),
    "use_para": re.compile(r"^#\s*use para:\s*(.+)$", re.MULTILINE),
}


def _candidatos_cadeira(slug: str) -> tuple[str, ...]:
    limpa = slug.strip()
    if not limpa:
        return ()
    base = limpa.split(":", 1)[1] if limpa.startswith(("cadeira:", "persona:")) else limpa
    candidatos = (
        (limpa, f"cadeira:{base}", f"persona:{base}", base)
        if ":" in limpa
        else (f"cadeira:{base}", f"persona:{base}", base)
    )
    return tuple(dict.fromkeys(c for c in candidatos if c))


def chave_da_cadeira(cadeira: str, existentes: set[str] | None = None) -> str:
    """Chave humana da cadeira no fichário (`cadeira:<slug>`, `persona:<slug>` ou `<slug>`)."""
    candidatos = _candidatos_cadeira(cadeira)
    if not candidatos:
        return ""
    if existentes is not None:
        for chave in candidatos:
            if chave in existentes:
                return chave
        return ""
    return candidatos[0]


def _bin() -> Path:
    return Path(os.environ.get("PF_BIN") or (_LIB.parent / "bin"))


def _como_lista_texto(valor: Any) -> list[str]:
    if valor is None or valor == "" or isinstance(valor, bool):
        return []
    if isinstance(valor, (str, int, float)):
        texto = str(valor).strip()
        return [texto] if texto else []
    if not isinstance(valor, (list, tuple, set)):
        return []
    saida: list[str] = []
    for item in valor:
        if isinstance(item, (str, int, float)) and not isinstance(item, bool):
            texto = str(item).strip()
            if texto:
                saida.append(texto)
    return saida


def _fichario_existentes(chaves: list[str], ctx: dict[str, Any]) -> set[str]:
    if not chaves:
        return set()
    fichario = ctx.get("fichario")
    if fichario is None:
        env_ctx = ctx.get("env")
        fixtura = str(env_ctx.get("PF_FICHARIO_FIXTURE") or "").strip() if isinstance(env_ctx, dict) else ""
        fichario = FicharioFixtura(fixtura) if fixtura else fichario_do_ambiente()
    try:
        return set(fichario.existentes(chaves))
    except SemDestino:
        return set()


def eh_negativa_analitica_pura(dado: dict[str, Any]) -> bool:
    """Descarta negativa pura analítica sem citação nem apoio de ficha de domínio."""
    tipo = str(dado.get("tipo-de-mensagem") or dado.get("tipo") or "").strip().lower()
    if tipo != "negativa":
        return False
    cita = str(dado.get("cita") or "").strip()
    apoios = _como_lista_texto(dado.get("apoio"))
    tem_apoio_dominio = any(not a.lower().startswith(PREFIXOS_APOIO_ANALITICO) for a in apoios)
    return not cita and not tem_apoio_dominio


def _montar_cmd_fila(dado: dict[str, Any], fila_bin: Path) -> tuple[list[str], str]:
    enunciado = str(dado.get("enunciado") or "").strip()
    tipo = str(dado.get("tipo-de-mensagem") or dado.get("tipo") or TIPO_DA_COLETA).strip()
    cmd = [sys.executable, str(fila_bin), "enviar", DESTINO_EVENTOS, "--tipo", tipo]
    quem = str(dado.get("quem") or "").strip()
    if quem:
        cmd.extend(["--quem", quem])
    for dest in _como_lista_texto(dado.get("destinatario")):
        cmd.extend(["--destinatario", dest])
    sobre = str(dado.get("sobre") or "").strip()
    if sobre:
        cmd.extend(["--ref", sobre])
    for etq in _como_lista_texto(dado.get("etiqueta")):
        cmd.extend(["--etiqueta", etq])
    for ap in _como_lista_texto(dado.get("apoio")):
        cmd.extend(["--apoio", ap])
    cita = str(dado.get("cita") or "").strip()
    if cita:
        cmd.extend(["--cita", cita])
    responde = str(dado.get("responde-a") or dado.get("responde") or "").strip()
    if responde:
        cmd.extend(["--responde", responde])
    relacao = str(dado.get("relacao-com-a-anterior") or dado.get("relacao") or "").strip()
    if relacao:
        cmd.extend(["--relacao", relacao])
    return cmd, enunciado


def _montar_cmd_balde(obs: ObservacaoBaldeDeclarado, fila_bin: Path) -> list[str]:
    # Usa --flag=valor para evitar que textos iniciados por '-' sejam lidos como flags por argparse.
    cmd = [
        sys.executable,
        str(fila_bin),
        "enviar",
        "balde",
        obs.slug,
        f"--texto={obs.texto}",
        f"--medido-em={obs.medido_em}",
        f"--onde={obs.onde}",
        f"--esperado={obs.esperado}",
    ]
    if obs.chave:
        cmd.append(f"--chave={obs.chave}")
    for chave, valor in sorted(obs.dados.items()):
        cmd.append(f"--dado={chave}={valor}")
    for etiqueta in obs.etiquetas:
        cmd.append(f"--etiqueta={etiqueta}")
    for apoio in obs.apoios:
        cmd.append(f"--apoio={apoio}")
    if obs.causa:
        cmd.append(f"--causa={obs.causa}")
    return cmd


def _montar_cmd_dt(obs: ObservacaoRastreador, tarefas_bin: Path) -> list[str]:
    # bin/tarefas é script bash (não recebe sys.executable) e faz parsing por par '--flag valor'.
    cmd = [
        str(tarefas_bin),
        "dt",
        "admitir",
        obs.texto,
        "--medido-em",
        obs.medido_em,
        "--evidencia",
        obs.evidencia,
    ]
    for raio in obs.raios:
        cmd.extend(["--raio", raio])
    cmd.extend(
        [
            "--esperado",
            obs.esperado,
            "--stack",
            obs.stack,
            "--tipo",
            obs.tipo,
        ]
    )
    if obs.verbo:
        cmd.extend(["--verbo", obs.verbo])
    if obs.solucao:
        cmd.extend(["--solucao", obs.solucao])
    return cmd


def _ambiente_fila(ctx: dict[str, Any]) -> dict[str, str]:
    base = dict(ctx["env"]) if isinstance(ctx.get("env"), dict) else dict(os.environ)
    cadeira = str(ctx.get("cadeira") or "").strip()
    sessao = str(ctx.get("sessao_id") or "").strip()
    if cadeira:
        base["PF_CADEIRA"] = cadeira
    if sessao:
        base["PF_SESSAO"] = sessao
    return base


def enviar_via_fila(dado: dict[str, Any], ctx: dict[str, Any]) -> bool:
    """Encadeia `fila enviar componente:eventos` com PF_CADEIRA/PF_SESSAO injetados e timeout de 15 s."""
    enviador = ctx.get("enviador")
    if enviador is not None:
        return bool(enviador(dado, ctx))
    fila_bin = Path(ctx["fila_bin"]) if ctx.get("fila_bin") else (Path(ctx.get("bin") or _bin()) / "fila")
    cmd, enunciado = _montar_cmd_fila(dado, fila_bin)
    timeout = float(ctx.get("timeout_fila", TIMEOUT_FILA_S))
    try:
        res = subprocess.run(
            cmd,
            input=enunciado,
            text=True,
            capture_output=True,
            env=_ambiente_fila(ctx),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as erro:
        raise SemDestino(f"fila enviar componente:eventos excedeu {timeout:g}s: {erro}") from None
    except OSError as erro:
        raise SemDestino(f"falha ao invocar {fila_bin}: {erro}") from None
    if res.returncode == 0:
        return True
    detalhe = (res.stderr or res.stdout or "").strip()
    if res.returncode == EXIT_RECUSADA:
        raise Recusada(detalhe or "mensagem recusada por fila enviar componente:eventos")
    raise SemDestino(f"fila enviar componente:eventos saiu {res.returncode}: {detalhe}")


def enviar_balde_via_fila(obs: ObservacaoBaldeDeclarado, ctx: dict[str, Any]) -> bool:
    """Encadeia `fila enviar balde <slug>` com PF_CADEIRA e PF_SESSAO injetados.

    Respeita o prazo limite de 15 s (ou `ctx["timeout_fila"]`), devolve `True` na
    saída 0, levanta `Recusada` na saída 2 (schema ou forma) e `SemDestino` nas demais
    saídas não zero, em timeout ou em erro ao invocar `bin/fila`.
    """
    enviador = ctx.get("enviador_balde")
    if enviador is not None:
        return bool(enviador(obs, ctx))
    fila_bin = Path(ctx["fila_bin"]) if ctx.get("fila_bin") else (Path(ctx.get("bin") or _bin()) / "fila")
    cmd = _montar_cmd_balde(obs, fila_bin)
    timeout = float(ctx.get("timeout_fila", TIMEOUT_FILA_S))
    try:
        res = subprocess.run(
            cmd,
            text=True,
            capture_output=True,
            env=_ambiente_fila(ctx),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as erro:
        raise SemDestino(f"fila enviar balde {obs.slug} excedeu {timeout:g}s: {erro}") from None
    except OSError as erro:
        raise SemDestino(f"falha ao invocar {fila_bin}: {erro}") from None
    if res.returncode == 0:
        return True
    detalhe = (res.stderr or res.stdout or "").strip()
    if res.returncode == EXIT_RECUSADA:
        raise Recusada(detalhe or f"observação recusada por fila enviar balde {obs.slug}")
    raise SemDestino(f"fila enviar balde {obs.slug} saiu {res.returncode}: {detalhe}")


def admitir_dt_via_tarefas(obs: ObservacaoRastreador, ctx: dict[str, Any]) -> bool:
    """Encadeia `tarefas dt admitir --tipo <tipo>` como executável direto com PF_CADEIRA e PF_SESSAO.

    Respeita o prazo limite de 15 s (ou `ctx["timeout_tarefas"]`), devolve `True` na
    saída 0, levanta `Recusada` nas saídas 2 e 4 (forma ou stack fora do catálogo) e
    `SemDestino` nas demais saídas não zero, em timeout ou em erro ao invocar `bin/tarefas`.
    """
    enviador = ctx.get("enviador_dt")
    if enviador is not None:
        return bool(enviador(obs, ctx))
    tarefas_bin = (
        Path(ctx["tarefas_bin"]) if ctx.get("tarefas_bin") else (Path(ctx.get("bin") or _bin()) / "tarefas")
    )
    cmd = _montar_cmd_dt(obs, tarefas_bin)
    timeout = float(ctx.get("timeout_tarefas", ctx.get("timeout_fila", TIMEOUT_TAREFAS_S)))
    try:
        res = subprocess.run(
            cmd,
            text=True,
            capture_output=True,
            env=_ambiente_fila(ctx),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as erro:
        raise SemDestino(f"tarefas dt admitir ({obs.tipo}) excedeu {timeout:g}s: {erro}") from None
    except OSError as erro:
        raise SemDestino(f"falha ao invocar {tarefas_bin}: {erro}") from None
    if res.returncode == 0:
        return True
    detalhe = (res.stderr or res.stdout or "").strip()
    if res.returncode in EXIT_TAREFAS_RECUSA:
        raise Recusada(detalhe or f"observação recusada por tarefas dt admitir ({obs.tipo})")
    raise SemDestino(f"tarefas dt admitir ({obs.tipo}) saiu {res.returncode}: {detalhe}")


def cabecalho_da_tool(tool: str, bin_dir: Path | None = None) -> dict[str, str]:
    """`dono` e `use_para` do cabeçalho do bin da tool; {} quando não há bin."""
    if not tool or "/" in tool or tool.startswith("."):
        return {}
    alvo = Path(bin_dir or _bin()) / tool
    if not alvo.is_file():
        return {}
    cabeca = alvo.read_text(encoding="utf-8", errors="replace")[:CABECALHO_MAX_BYTES]
    return {c: m.group(1).strip() for c, rx in _CAMPO.items() if (m := rx.search(cabeca))}


def _emitir(ctx: dict[str, Any], evento: str, **campos: Any) -> bool:
    return oplog.emitir(
        {
            "tool": eventos.TOOL,
            "evento": evento,
            "sessao_id": ctx["sessao_id"],
            "cadeira": ctx["cadeira"],
            "sobre": ctx["sessao_id"],
            "correlacao": ctx["sujeito"],
            **campos,
        },
        diretorio_=ctx.get("diretorio"),
    )


def _resumir_motivo(erro: Exception | str) -> str:
    texto = " ".join(str(erro).split()).strip()
    if len(texto) <= FALHA_MOTIVO_MAX:
        return texto or "recusada"
    return texto[: FALHA_MOTIVO_MAX - 1].rstrip() + "…"


def _destino_recusa_normalizacao(dado: dict[str, Any]) -> str:
    classe = dado.get("classe_afetada")
    if classe is None or (isinstance(classe, str) and not classe.strip()):
        classe = dado.get("classe-afetada")
    return classificar_classe_afetada(classe) or DESTINO_EVENTOS


def _despachar_observacao_comum(
    dado: dict[str, Any],
    ctx: dict[str, Any],
    cadeira: str,
    propria: str,
) -> tuple[str, bool, str | None]:
    if eh_negativa_analitica_pura(dado):
        return "descartada", False, None
    if cadeira:
        dado.setdefault("quem", cadeira)
        if propria:
            dado.setdefault("destinatario", [propria])
    if not _como_lista_texto(dado.get("destinatario")):
        return "recusada", False, "destinatario ausente"
    dado.setdefault("tipo-de-mensagem", dado.get("tipo") or TIPO_DA_COLETA)
    dado.setdefault("correlacao", ctx["sessao_id"])
    try:
        gravou = enviar_via_fila(dado, ctx)
    except (Recusada, SemDestino) as erro:
        return "recusada", False, _resumir_motivo(erro)
    return "gravada", gravou, None


def _despachar_uma_observacao(
    obs: Any,
    ctx: dict[str, Any],
    cadeira: str,
    propria: str,
) -> tuple[str, str, bool, str | None]:
    dado = dict(obs) if isinstance(obs, dict) else {"enunciado": str(obs)}
    try:
        preparada = normalizar_observacao_balde(dado)
    except Recusada as erro:
        return "recusada", _destino_recusa_normalizacao(dado), False, _resumir_motivo(erro)

    if isinstance(preparada, ObservacaoBaldeDeclarado):
        try:
            gravou = enviar_balde_via_fila(preparada, ctx)
        except (Recusada, SemDestino) as erro:
            return "recusada", preparada.slug, False, _resumir_motivo(erro)
        return "gravada", preparada.slug, gravou, None

    if isinstance(preparada, ObservacaoRastreador):
        try:
            gravou = admitir_dt_via_tarefas(preparada, ctx)
        except (Recusada, SemDestino) as erro:
            return "recusada", preparada.tipo, False, _resumir_motivo(erro)
        return "gravada", preparada.tipo, gravou, None

    estado, gravou, motivo = _despachar_observacao_comum(dado, ctx, cadeira, propria)
    return estado, DESTINO_EVENTOS, gravou, motivo


def coleta_encerramento(ctx: dict[str, Any]) -> dict[str, str]:
    """Emite o evento `sessao_encerrada` com desfecho `descanso` no oplog."""
    ok = eventos.emitir_encerrada(
        ctx["sessao_id"],
        sujeito=ctx["sujeito"],
        cadeira=ctx["cadeira"],
        desfecho="descanso",
        diretorio_=ctx.get("diretorio"),
    )
    if not ok:
        raise RuntimeError("oplog não gravou a sessao_encerrada")
    return {"desfecho": "descanso"}


def coleta_observacoes(ctx: dict[str, Any]) -> dict[str, Any]:
    """Envia observações do descanso aos seis baldes de triagem ou a `componente:eventos`.

    Isola `Recusada` e `SemDestino` por item para que uma observação inválida ou um
    balde indisponível não derrube o restante da coleta. Emite `coleta_observacoes` no
    oplog com `gravadas`, `recusadas`, `descartadas`, `por_destino` e `falhas` (motivo
    truncado em 240 caracteres).
    """
    gravadas = recusadas = descartadas = 0
    por_destino: dict[str, int] = {}
    falhas: list[dict[str, str]] = []
    cadeira = str(ctx.get("cadeira") or "").strip()
    com_ficha = _fichario_existentes(list(_candidatos_cadeira(cadeira)), ctx) if cadeira else set()
    propria = chave_da_cadeira(cadeira, com_ficha) if cadeira else ""
    for obs in ctx.get("observacoes") or []:
        estado, destino, gravou, motivo = _despachar_uma_observacao(obs, ctx, cadeira, propria)
        if estado == "descartada":
            descartadas += 1
        elif estado == "recusada":
            recusadas += 1
            falhas.append({"destino": destino, "motivo": motivo or "recusada"})
        elif gravou:
            gravadas += 1
            por_destino[destino] = por_destino.get(destino, 0) + 1
    _emitir(
        ctx,
        "coleta_observacoes",
        gravadas=gravadas,
        recusadas=recusadas,
        descartadas=descartadas,
        por_destino=por_destino,
        falhas=falhas,
    )
    return {
        "gravadas": gravadas,
        "recusadas": recusadas,
        "descartadas": descartadas,
        "por_destino": por_destino,
        "falhas": falhas,
    }


def arestas_da_sessao(ctx: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    """(tool, dono) -> {use_para, apoio}: os giros da sessão em tool de outra cadeira, com o evento_id de cada um."""
    h = ctx.get("hoje") or oplog.hoje_local()
    # +1 dia: o arquivo do dia sai no fuso da máquina, e hoje_local é o fuso da porta
    leitura = oplog.ler(
        h - timedelta(days=JANELA_DIAS_PASSADO),
        h + timedelta(days=JANELA_DIAS_FUTURO),
        diretorio_=ctx.get("diretorio"),
        sessao=ctx["sessao_id"],
    )
    arestas: dict[tuple[str, str], dict[str, Any]] = defaultdict(lambda: {"use_para": None, "apoio": []})
    for reg in leitura:
        if reg.get("evento") not in oplog.EVENTOS_DE_GIRO:
            continue
        tool = str(reg.get("tool") or "")
        cab = cabecalho_da_tool(tool, ctx.get("bin"))
        if cab.get("dono") and cab["dono"] != ctx["cadeira"]:
            a = arestas[(tool, cab["dono"])]
            a["use_para"] = cab.get("use_para")
            if reg.get("evento_id"):
                a["apoio"].append(reg["evento_id"])
    return dict(arestas)


def coleta_arestas(ctx: dict[str, Any]) -> dict[str, int]:
    """Envia cada aresta de uso entre cadeiras para `componente:eventos` via `fila`."""
    arestas = arestas_da_sessao(ctx)
    cadeira = str(ctx.get("cadeira") or "").strip()
    candidatos = sorted(
        {k for slug in ({cadeira} | {dono for _, dono in arestas}) if slug for k in _candidatos_cadeira(slug)}
    )
    com_ficha = _fichario_existentes(candidatos, ctx) if arestas else set()
    propria = chave_da_cadeira(cadeira, com_ficha) if cadeira else ""
    sobre_sessao = f"sessao:{ctx['sessao_id']}"
    gravadas = recusadas = 0
    for (tool, dono), a in sorted(arestas.items()):
        if not propria:
            recusadas += 1
            continue
        para_que = f" para {a['use_para']}" if a["use_para"] else ""
        chave_dono = chave_da_cadeira(dono, com_ficha)
        etiquetas = [p for p in dict.fromkeys((propria, chave_dono)) if p and p in com_ficha]
        apoios = a["apoio"][:APOIO_MAX] or [sobre_sessao]
        dado = {
            "enunciado": (
                f"a sessão de {cadeira} chamou {tool}, de {dono},{para_que} ({len(a['apoio'])} vez(es))"
            ),
            "quem": QUEM_DA_PORTA,
            "destinatario": [propria],
            "tipo-de-mensagem": TIPO_DA_COLETA,
            "correlacao": ctx["sessao_id"],
            "sobre": sobre_sessao,
            "apoio": apoios,
            "etiqueta": etiquetas,
        }
        try:
            gravou = enviar_via_fila(dado, ctx)
        except Recusada:
            recusadas += 1
            continue
        gravadas += int(gravou)
    _emitir(ctx, "coleta_arestas", arestas=len(arestas), gravadas=gravadas, recusadas=recusadas)
    return {"arestas": len(arestas), "gravadas": gravadas, "recusadas": recusadas}


COLETAS = {"encerramento": coleta_encerramento, "observacoes": coleta_observacoes, "arestas": coleta_arestas}


def rodar(ctx: dict[str, Any], coletas: dict[str, Any] | None = None) -> dict[str, Any]:
    """Roda cada coleta sozinha. A que levanta vira `coleta_falhou` no oplog, e as outras seguem."""
    saida: dict[str, Any] = {}
    for nome, fn in (coletas or COLETAS).items():
        try:
            saida[nome] = fn(ctx)
        except Exception as erro:  # noqa: BLE001 — isolamento de falha entre coletas do descanso
            saida[nome] = {"erro": repr(erro)}
            _emitir(ctx, "coleta_falhou", coleta=nome, erro=repr(erro))
    return saida


def ler_contexto(caminho: str | Path) -> dict[str, Any]:
    """Lê o contexto JSON gravado pelo processo pai para o filho destacado `_coletar`."""
    return json.loads(Path(caminho).read_text(encoding="utf-8"))


def coletar_arquivo(caminho: str | Path) -> dict[str, Any]:
    """Lê o contexto JSON gravado pelo pai, remove o temporário e roda as coletas."""
    alvo = Path(caminho)
    try:
        ctx = ler_contexto(alvo)
    finally:
        alvo.unlink(missing_ok=True)
    return rodar(ctx)


def despachar_assincrono(
    *,
    sessao_id: str,
    cadeira: str = "",
    observacoes: Sequence[Any] = (),
    sujeito: str | None = None,
) -> int:
    """Grava o contexto em temporário e dispara `python -m descanso _coletar` destacado."""
    ctx = {
        "sessao_id": sessao_id,
        "cadeira": cadeira or None,
        "sujeito": sujeito if sujeito is not None else eventos.sujeito_do_ambiente(cadeira),
        "observacoes": list(observacoes),
    }
    fd, caminho = tempfile.mkstemp(prefix="descanso-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as arq:
        json.dump(ctx, arq, ensure_ascii=False)
    env = dict(os.environ)
    pp_atual = env.get("PYTHONPATH", "")
    lib_str = str(_LIB)
    if lib_str not in pp_atual.split(os.pathsep):
        env["PYTHONPATH"] = f"{lib_str}{os.pathsep}{pp_atual}" if pp_atual else lib_str
    filho = subprocess.Popen(
        [sys.executable, "-m", "descanso", "_coletar", caminho],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
        close_fds=True,
    )
    pidfile = (os.environ.get("PF_DESCANSO_PIDFILE") or "").strip()
    if pidfile:
        Path(pidfile).write_text(str(filho.pid), encoding="utf-8")
    return filho.pid
