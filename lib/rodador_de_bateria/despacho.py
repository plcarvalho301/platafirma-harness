"""Despacho de casos de bateria por `ops despachar delegacao` e recolhimento de > 45 s."""
from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from typing import Any

from . import (
    INTERVALO_POLL_S,
    CasoBateria,
    ErroDependencia,
    ErroEntrada,
    FonteCaso,
    RegistroExecucao,
)
from .armazenamento import agora_utc_iso
from .fontes import ler_fonte, rodar_verbo

_MODELO_POR_LEITOR: Mapping[str, str] = {
    "haiku": "claude-haiku",
    "helium": "gemini-helium",
    "direta": "gemini",
}
_CODIGOS_DEPENDENCIA = frozenset(
    {
        "credito-esgotado",
        "agy-ausente",
        "dependencia-sem-resposta",
        "porta-indisponivel",
        "portinha-indisponivel",
        "claude-ausente",
        "ollama-indisponivel",
    }
)
_SUFIXOS_RACIOCINIO = ("xhigh", "high", "medium", "low")
_TIMEOUT_DESPACHO_S = 120
_TIMEOUT_POLL_CHAMADA_S = 30
_JANELA_RELEITURA_S = 180
# O Antigravity devolve à cadeira só 9.814 bytes de cada retorno de ferramenta e tira o meio do que passa disso.
_FATIA_DIRETA_BYTES = 9_500
_INSTRUCAO_LEITOR_CHAVE = "instrucao:ler-em-volume-e-devolver-recortes"
_RE_EXEC_ID = re.compile(r"\b(exec-[0-9a-f]+-[0-9a-f]+)\b")


def extrair_nivel_raciocinio(modelo_execucao: str) -> str:
    """Infere o nível de raciocínio do sufixo do modelo de execução quando presente."""
    limpo = (modelo_execucao or "").strip().lower()
    for sufixo in _SUFIXOS_RACIOCINIO:
        if limpo.endswith(f"-{sufixo}"):
            return sufixo
    return "padrao"


def _parsear_json_flexivel(texto: str) -> dict[str, Any] | None:
    bruto = (texto or "").strip()
    if not bruto:
        return None
    try:
        obj = json.loads(bruto)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    for linha in reversed(bruto.splitlines()):
        linha = linha.strip()
        if not linha.startswith("{"):
            continue
        try:
            obj = json.loads(linha)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    return None


def _extrair_execucao_id(dados: Mapping[str, Any] | None, bruto: str) -> str:
    if dados and isinstance(dados.get("execucao_id"), str) and dados["execucao_id"].strip():
        return dados["execucao_id"].strip()
    m = _RE_EXEC_ID.search(bruto or "")
    return m.group(1) if m else ""


def _eh_falha_dependencia(returncode: int, dados: Mapping[str, Any] | None, texto_erro: str) -> bool:
    if returncode == 3:
        return True
    codigo = str((dados or {}).get("codigo") or "").strip().lower()
    if codigo in _CODIGOS_DEPENDENCIA:
        return True
    if dados and dados.get("exit_code") == 3:
        return True
    baixo = (texto_erro or "").lower()
    return any(
        marca in baixo
        for marca in (
            "credito-esgotado",
            "quota exceeded",
            "resource_exhausted",
            "agy-ausente",
            "dependencia-sem-resposta",
            "connection refused",
        )
    )


def _montar_alvo_caso(caso: CasoBateria) -> str:
    return "; ".join(f.descrever_alvo() for f in caso.fontes)


def _faixas_de_linhas(texto: str) -> list[tuple[int, int]]:
    """Parte o texto em faixas de linhas seguidas, cada uma até `_FATIA_DIRETA_BYTES`.

    A linha pesa o que ocupa no retorno da porta: numerada e escapada em JSON.
    """
    faixas: list[tuple[int, int]] = []
    inicio = 1
    tamanho = 0
    linhas = texto.splitlines()
    for num, linha in enumerate(linhas, start=1):
        peso = len(json.dumps(f"{num}: {linha}\n", ensure_ascii=False).encode("utf-8")) - 2
        if tamanho and tamanho + peso > _FATIA_DIRETA_BYTES:
            faixas.append((inicio, num - 1))
            inicio, tamanho = num, 0
        tamanho += peso
    if linhas:
        faixas.append((inicio, len(linhas)))
    return faixas


def _chamadas_de_leitura(fonte: FonteCaso, texto: str) -> list[str]:
    """As chamadas que, juntas, abrem a fonte inteira uma vez só."""
    if fonte.tipo == "codigo":
        base = (
            f"dev ler repositorio:{fonte.repositorio} {fonte.caminho} "
            f"--versao {fonte.revisao} --numerar"
        )
    elif fonte.tipo == "casa":
        base = f"busca ler {fonte.chave}"
    elif fonte.tipo == "card":
        base = f"tarefas ler {fonte.chave}"
    else:
        chave = fonte.chave if fonte.chave.startswith("secao:") else f"secao:{fonte.chave}"
        return [f"busca ler {chave} --inteiro"]
    return [f"{base} --linhas {ini}-{fim}" for ini, fim in _faixas_de_linhas(texto)]


def _montar_entrada_leitura_direta(caso: CasoBateria, *, cache_fontes: dict[str, str]) -> str:
    """O que entra na instrução de leitura quando a cadeira lê a fonte inteira ela mesma.

    A fonte vai por chamada, e não colada na mensagem, porque o Antigravity corta a mensagem longa.
    """
    chamadas = [
        f"- `{chamada}`"
        for fonte in caso.fontes
        for chamada in _chamadas_de_leitura(fonte, ler_fonte(fonte, cache_fontes))
    ]
    chamadas_txt = "\n".join(chamadas)
    return (
        "Leia você mesma a fonte inteira pelas chamadas da lista de leitura, todas elas e uma vez "
        "cada, e só depois responda à pergunta cumprindo exatamente a instrução. Não procure "
        "por termo, não delegue e não abra outra fonte. Faça cada chamada da lista sozinha, sem lote: "
        "a superfície corta o meio do retorno que passa de 9,8 KB, e o lote junta as fatias num só. "
        "Pode disparar várias no mesmo turno.\n\n"
        f"## Alvo\n\n{_montar_alvo_caso(caso)}\n\n"
        f"## Pergunta\n\n{caso.pergunta}\n\n"
        f"## Lista de leitura\n\n{chamadas_txt}\n"
    )


def _normalizar_modelo(dados: Mapping[str, Any], leitor: str) -> tuple[str, str, str]:
    modelo_bruto = dados.get("modelo")
    if isinstance(modelo_bruto, Mapping):
        slug = str(modelo_bruto.get("slug") or _MODELO_POR_LEITOR.get(leitor, ""))
        exec_nome = str(modelo_bruto.get("modelo_execucao") or "")
        executor = str(modelo_bruto.get("executor") or "")
        return slug, exec_nome, executor
    if isinstance(modelo_bruto, str) and "/" in modelo_bruto:
        slug, exec_nome = modelo_bruto.split("/", 1)
        return slug.strip(), exec_nome.strip(), ""
    return (
        str(modelo_bruto or _MODELO_POR_LEITOR.get(leitor, "")),
        "",
        "",
    )


def _extrair_conta_pagadora(dados: Mapping[str, Any]) -> str:
    conta = dados.get("conta_pagadora")
    if isinstance(conta, Mapping):
        return str(conta.get("id") or "")
    return str(conta or "")


def _material(dados: Mapping[str, Any]) -> Mapping[str, Any]:
    """O material do laudo da delegação; vazio no retorno de erro ou em andamento."""
    material = dados.get("material")
    return material if isinstance(material, Mapping) else {}


def _extrair_tokens_e_custo(dados: Mapping[str, Any]) -> tuple[dict[str, Any], float | None]:
    # Sem laudo (erro, ou execução anterior a ele), o gasto vem no topo do retorno.
    candidatos = (_material(dados).get("gasto"), dados.get("uso"), dados.get("gasto"))
    bloco = next((c for c in candidatos if isinstance(c, Mapping)), None)
    if bloco is None:
        return {}, None
    tokens: dict[str, Any] = {}
    for chave in (
        "entrada",
        "saida",
        "entrada_nova",
        "cache_leitura",
        "cache_criacao",
        "pensamento",
        "turnos",
    ):
        if chave in bloco and bloco[chave] is not None:
            tokens[chave] = bloco[chave]
    custo = bloco.get("custo_usd")
    return tokens, (float(custo) if custo is not None else None)


def _extrair_harness_sha(dados: Mapping[str, Any]) -> str:
    fases = dados.get("fases")
    if isinstance(fases, list):
        for fase in fases:
            if isinstance(fase, Mapping) and fase.get("harness_sha"):
                return str(fase["harness_sha"])
    return ""


def construir_registro_de_payload(
    *,
    caso_id: str,
    repeticao: int,
    leitor: str,
    dados: Mapping[str, Any],
    estado_forcado: str | None = None,
) -> RegistroExecucao:
    """Converte o JSON devolvido por `ops despachar` ou `ops ler execucao` em RegistroExecucao."""
    execucao_id = str(dados.get("execucao_id") or "")
    material = _material(dados)
    desfecho = str(material.get("desfecho") or dados.get("desfecho") or "")
    estado_bruto = str(dados.get("estado") or "")
    if estado_forcado:
        estado = estado_forcado
    elif dados.get("em_andamento") is True or estado_bruto == "em_andamento":
        estado = "em_andamento"
    elif desfecho == "concluiu" and int(dados.get("exit_code") or 0) == 0:
        estado = "concluida"
    else:
        estado = "erro_delegado"

    slug, exec_nome, executor = _normalizar_modelo(dados, leitor)
    tokens, custo_usd = _extrair_tokens_e_custo(dados)
    return RegistroExecucao(
        caso_id=caso_id,
        repeticao=repeticao,
        leitor=leitor,
        execucao_id=execucao_id,
        estado=estado,
        desfecho=desfecho or ("em_andamento" if estado == "em_andamento" else "erro"),
        modelo_slug=slug,
        modelo_execucao=exec_nome,
        nivel_raciocinio=extrair_nivel_raciocinio(exec_nome),
        executor=executor,
        conta_pagadora=_extrair_conta_pagadora(dados),
        harness_sha=_extrair_harness_sha(dados),
        tokens=tokens,
        custo_usd=custo_usd,
        dur_ms=int(dados.get("dur_ms") or 0),
        entrega=str(material.get("entrega") or ""),
        erro=str(
            dados.get("erro") or material.get("motivo_parada") or dados.get("motivo_parada") or ""
        ),
        registrada_em=agora_utc_iso(),
    )


def consultar_execucao(execucao_id: str) -> dict[str, Any]:
    """Lê o estado atual de uma execução assíncrona via `ops ler execucao <id> --json`."""
    proc = rodar_verbo(
        "ops",
        ["ler", "execucao", execucao_id, "--json"],
        timeout_s=_TIMEOUT_POLL_CHAMADA_S,
    )
    dados = _parsear_json_flexivel(proc.stdout)
    if proc.returncode != 0 or dados is None:
        detalhe = (proc.stderr or proc.stdout).strip()[:240]
        raise ErroDependencia(
            "execucao-indisponivel",
            f"ops ler execucao {execucao_id} falhou ({proc.returncode}): {detalhe}",
        )
    return dados


def aguardar_execucao(
    *,
    caso_id: str,
    repeticao: int,
    leitor: str,
    execucao_id: str,
    prazo_abs: float,
    intervalo_s: float = INTERVALO_POLL_S,
) -> RegistroExecucao:
    """Aguarda conclusão de execução em andamento até o prazo da chamada (540 s)."""
    while True:
        dados = consultar_execucao(execucao_id)
        estado = str(dados.get("estado") or "")
        if estado != "em_andamento":
            if _eh_falha_dependencia(int(dados.get("exit_code") or 0), dados, str(dados.get("erro") or "")):
                raise ErroDependencia(
                    str(dados.get("codigo") or "despacho-indisponivel"),
                    f"execução {execucao_id} falhou por dependência: {dados.get('erro') or estado}",
                )
            return construir_registro_de_payload(
                caso_id=caso_id,
                repeticao=repeticao,
                leitor=leitor,
                dados=dados,
            )
        restante = prazo_abs - time.monotonic()
        if restante <= intervalo_s:
            return construir_registro_de_payload(
                caso_id=caso_id,
                repeticao=repeticao,
                leitor=leitor,
                dados=dados,
                estado_forcado="em_andamento",
            )
        time.sleep(min(intervalo_s, restante))


def _reler_antes_de_contar_erro(registro: RegistroExecucao, *, prazo_abs: float) -> RegistroExecucao:
    """Relê pela chave a execução que o despacho devolveu como erro sem entrega.

    O registro da execução decide o desfecho. Se ele não puder ser lido na janela, a falha sobe
    como dependência e a repetição não conta como erro do leitor.
    """
    if (
        registro.estado != "erro_delegado"
        or registro.desfecho != "erro"
        or registro.entrega
        or not registro.execucao_id
    ):
        return registro
    limite = min(prazo_abs, time.monotonic() + _JANELA_RELEITURA_S)
    while True:
        try:
            return aguardar_execucao(
                caso_id=registro.caso_id,
                repeticao=registro.repeticao,
                leitor=registro.leitor,
                execucao_id=registro.execucao_id,
                prazo_abs=prazo_abs,
            )
        except ErroDependencia as exc:
            if exc.codigo != "execucao-indisponivel" or time.monotonic() + INTERVALO_POLL_S >= limite:
                raise
        time.sleep(INTERVALO_POLL_S)


def despachar_caso(
    caso: CasoBateria,
    *,
    repeticao: int,
    leitor: str,
    prazo_abs: float,
    cache_fontes: dict[str, str],
) -> RegistroExecucao:
    """Dispara uma repetição de um caso para o leitor escolhido e recolhe o resultado."""
    modelo_slug = _MODELO_POR_LEITOR.get(leitor)
    if not modelo_slug:
        raise ErroEntrada("leitor-invalido", f"leitor não suportado: {leitor!r}")

    if leitor in ("haiku", "helium"):
        args = [
            "despachar",
            "delegacao",
            "leitor",
            "--param",
            f"modelo={modelo_slug}",
            "--param",
            f"alvo={_montar_alvo_caso(caso)}",
            "--param",
            f"pergunta={caso.pergunta}",
            "--json",
        ]
        entrada = None
    else:
        args = ["despachar", "delegacao", "senior", "--json"]
        entrada = json.dumps(
            {
                "cadeira": "ia",
                "modelo": modelo_slug,
                "instrucao": _INSTRUCAO_LEITOR_CHAVE,
                "entrada": _montar_entrada_leitura_direta(caso, cache_fontes=cache_fontes),
            },
            ensure_ascii=False,
        )

    proc = rodar_verbo("ops", args, entrada=entrada, timeout_s=_TIMEOUT_DESPACHO_S)
    dados = _parsear_json_flexivel(proc.stdout) or _parsear_json_flexivel(proc.stderr)
    texto_bruto = (proc.stdout or "") + "\n" + (proc.stderr or "")

    if _eh_falha_dependencia(proc.returncode, dados, texto_bruto):
        detalhe = (
            str((dados or {}).get("erro") or "")
            or (proc.stderr or proc.stdout).strip()[:240]
        )
        raise ErroDependencia(
            str((dados or {}).get("codigo") or "despacho-sem-resposta"),
            f"despacho de {caso.id} r{repeticao} ({leitor}) sem resposta: {detalhe}",
        )

    if dados is None:
        exec_id = _extrair_execucao_id(None, texto_bruto)
        if exec_id:
            return aguardar_execucao(
                caso_id=caso.id,
                repeticao=repeticao,
                leitor=leitor,
                execucao_id=exec_id,
                prazo_abs=prazo_abs,
            )
        raise ErroDependencia(
            "retorno-despacho-ilegivel",
            f"despacho de {caso.id} r{repeticao} devolveu saída {proc.returncode} sem JSON: {texto_bruto.strip()[:240]}",
        )

    if dados.get("em_andamento") is True or str(dados.get("estado") or "") == "em_andamento":
        exec_id = _extrair_execucao_id(dados, texto_bruto)
        if not exec_id:
            raise ErroDependencia(
                "execucao-sem-chave",
                f"despacho de {caso.id} r{repeticao} ficou em andamento sem execucao_id",
            )
        return aguardar_execucao(
            caso_id=caso.id,
            repeticao=repeticao,
            leitor=leitor,
            execucao_id=exec_id,
            prazo_abs=prazo_abs,
        )

    registro = construir_registro_de_payload(
        caso_id=caso.id,
        repeticao=repeticao,
        leitor=leitor,
        dados=dados,
    )
    return _reler_antes_de_contar_erro(registro, prazo_abs=prazo_abs)


def medir_abertura_direta(prazo_abs: float) -> dict[str, Any]:
    """Mede o gasto fixo de abertura da leitura direta no Neon, com a instrução dela e sem fonte."""
    args = [
        "despachar",
        "delegacao",
        "senior",
        "--param",
        "cadeira=ia",
        "--param",
        "modelo=gemini",
        "--param",
        f"instrucao={_INSTRUCAO_LEITOR_CHAVE}",
        "--param",
        "entrada=Não há alvo nem pergunta. Responda apenas com a palavra ok, sem chamar ferramentas.",
        "--json",
    ]
    proc = rodar_verbo("ops", args, timeout_s=_TIMEOUT_DESPACHO_S)
    dados = _parsear_json_flexivel(proc.stdout) or _parsear_json_flexivel(proc.stderr)
    texto_bruto = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if _eh_falha_dependencia(proc.returncode, dados, texto_bruto) or dados is None:
        raise ErroDependencia(
            "abertura-direta-indisponivel",
            f"falha ao medir abertura da leitura direta: {texto_bruto.strip()[:240]}",
        )
    if dados.get("em_andamento") is True:
        exec_id = _extrair_execucao_id(dados, texto_bruto)
        if not exec_id:
            raise ErroDependencia("abertura-direta-indisponivel", "abertura direta sem execucao_id")
        reg = aguardar_execucao(
            caso_id="__abertura__",
            repeticao=1,
            leitor="direta",
            execucao_id=exec_id,
            prazo_abs=prazo_abs,
        )
        return {
            "execucao_id": reg.execucao_id,
            "modelo_execucao": reg.modelo_execucao,
            "tokens": reg.tokens,
            "custo_usd": reg.custo_usd,
            "dur_ms": reg.dur_ms,
            "medida_em": reg.registrada_em,
        }
    reg = _reler_antes_de_contar_erro(
        construir_registro_de_payload(
            caso_id="__abertura__",
            repeticao=1,
            leitor="direta",
            dados=dados,
        ),
        prazo_abs=prazo_abs,
    )
    return {
        "execucao_id": reg.execucao_id,
        "modelo_execucao": reg.modelo_execucao,
        "tokens": reg.tokens,
        "custo_usd": reg.custo_usd,
        "dur_ms": reg.dur_ms,
        "medida_em": reg.registrada_em,
    }
