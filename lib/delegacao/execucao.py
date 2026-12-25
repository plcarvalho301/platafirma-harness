"""Ponto de entrada por processo da execução delegada (`python -m delegacao.execucao`).

Acionado pela unidade transiente lançada por `platafirma-porta` mantendo a fronteira
estritamente por processo entre porta e harness. Monta o contexto enxuto, constrói o
ambiente limpo por lista branca, configura o MCP `0600` no formato do executor com o
token lido de arquivo restrito, despacha para o adaptador do executor declarado e
devolve uma linha JSON estruturada em stdout com o desfecho canônico (`concluiu`,
`parou-no-teto` ou `faltou-informacao`).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import (
    DESFECHO_CONCLUIU,
    DESFECHO_SEM_DECLARACAO,
    SAIDA_DEPENDENCIA,
    SAIDA_OK,
    SAIDA_USO,
    SENIORIDADE_SENIOR,
    ErroDelegacao,
    ResultadoExecucaoDelegacao,
    normalizar_uso,
)
from .adaptador_agy import ConfigAdaptadorAgy, PedidoAgy, executar_agy
from .adaptador_claude import ConfigAdaptadorClaude, PedidoClaude, executar_claude
from .adaptador_ollama import ConfigAdaptadorOllama, PedidoOllama, executar_ollama
from .ambiente import (
    URL_PORTA_DELEGACAO_PADRAO,
    PastaIsolada,
    gravar_mcp_config,
    ler_token_de_arquivo,
    limpar_pasta_isolada,
    mascarar_segredos,
    preparar_pasta_isolada,
)
from .montador import OpcoesMontador, montar_contexto


@dataclass(frozen=True, slots=True)
class _ContextoExecucao:
    executor: str
    ctx: Any
    tarefa: str
    pasta: PastaIsolada
    url_porta: str
    token_arq_raw: str


@dataclass(frozen=True, slots=True)
class _ConfigsAdaptadores:
    claude: ConfigAdaptadorClaude | None = None
    ollama: ConfigAdaptadorOllama | None = None
    agy: ConfigAdaptadorAgy | None = None


def _extrair_tarefa(pedido: Mapping[str, Any], parametros: Mapping[str, Any]) -> str:
    for fonte in (
        pedido.get("tarefa"),
        pedido.get("prompt"),
        parametros.get("tarefa"),
        parametros.get("prompt"),
        parametros.get("entrada"),
    ):
        if isinstance(fonte, str) and fonte.strip():
            return fonte.strip()
    if parametros:
        return json.dumps(dict(parametros), ensure_ascii=False, indent=2)
    raise ErroDelegacao(
        SAIDA_USO,
        "tarefa-ausente",
        "informe os parâmetros da delegação em --param ou no JSON de entrada",
    )


def _tarefa_da_cadeirinha(projecao: Mapping[str, Any], tarefa: str) -> str:
    """Tira da tarefa os parâmetros que a instrução montada já traz, para não irem duas vezes."""
    obrigatorios = set(projecao.get("parametros_obrigatorios") or ())
    if projecao.get("senioridade") == SENIORIDADE_SENIOR or not obrigatorios:
        return tarefa
    try:
        dados = json.loads(tarefa)
    except ValueError:
        return tarefa
    if not isinstance(dados, dict):
        return tarefa
    extras = {k: v for k, v in dados.items() if k not in obrigatorios}
    if extras:
        return json.dumps(extras, ensure_ascii=False, indent=2)
    return "Faça o trabalho da instrução com os parâmetros recebidos nela."


def _ler_superficie_e_token(ctx: Any, token_arq_raw: str) -> tuple[tuple[str, ...], str]:
    superficie = (
        ctx.projecao.get("superficie")
        if isinstance(ctx.projecao.get("superficie"), Mapping)
        else {}
    )
    verbos = tuple(str(v) for v in (superficie.get("verbos") or ()))
    token_bearer = ""
    if verbos:
        if not token_arq_raw:
            raise ErroDelegacao(
                SAIDA_DEPENDENCIA,
                "token-subsessao-ausente",
                "delegação com ferramentas exige token_arquivo 0600 da subsessão",
            )
        token_bearer = ler_token_de_arquivo(Path(token_arq_raw))
    return verbos, token_bearer


def _despachar_executor(
    dados: _ContextoExecucao,
    configs: _ConfigsAdaptadores,
) -> ResultadoExecucaoDelegacao:
    if dados.executor == "claude-cli":
        verbos, token_bearer = _ler_superficie_e_token(dados.ctx, dados.token_arq_raw)
        mcp_config = gravar_mcp_config(
            dados.pasta.home,
            url_porta=dados.url_porta,
            token_bearer=token_bearer,
            verbos=verbos,
        )
        return executar_claude(
            PedidoClaude(
                projecao=dados.ctx.projecao,
                sistema=dados.ctx.sistema,
                tarefa=dados.tarefa,
                pasta=dados.pasta,
                mcp_config=mcp_config,
            ),
            config=configs.claude,
        )
    if dados.executor == "agy":
        verbos, token_bearer = _ler_superficie_e_token(dados.ctx, dados.token_arq_raw)
        return executar_agy(
            PedidoAgy(
                projecao=dados.ctx.projecao,
                sistema=dados.ctx.sistema,
                tarefa=dados.tarefa,
                pasta=dados.pasta,
                url_porta=dados.url_porta,
                token_bearer=token_bearer,
                verbos=verbos,
            ),
            config=configs.agy,
        )
    if dados.executor == "ollama":
        verbos, token_bearer = _ler_superficie_e_token(dados.ctx, dados.token_arq_raw)
        return executar_ollama(
            PedidoOllama(
                projecao=dados.ctx.projecao,
                sistema=dados.ctx.sistema,
                tarefa=dados.tarefa,
                url_porta=dados.url_porta,
                token_bearer=token_bearer,
                verbos=verbos,
            ),
            config=configs.ollama,
        )
    raise ErroDelegacao(
        SAIDA_DEPENDENCIA,
        "executor-nao-disponivel",
        f"executor {dados.executor!r} ainda não está habilitado nesta entrega",
    )


def executar_pedido_delegacao(
    pedido: Mapping[str, Any],
    *,
    opcoes_montador: OpcoesMontador | None = None,
    config_claude: ConfigAdaptadorClaude | None = None,
    config_ollama: ConfigAdaptadorOllama | None = None,
    config_agy: ConfigAdaptadorAgy | None = None,
) -> tuple[int, dict[str, Any]]:
    """Executa um pedido de delegação completo e devolve `(exit_code, envelope_json)`."""
    inicio = time.monotonic()
    execucao_id = str(pedido.get("execucao_id") or "").strip()
    delegacao_slug = str(pedido.get("delegacao") or "").strip()
    parametros = pedido.get("parametros") if isinstance(pedido.get("parametros"), Mapping) else {}
    url_porta = str(pedido.get("url_porta") or URL_PORTA_DELEGACAO_PADRAO).strip()
    home_raw = str(pedido.get("home_isolado") or "").strip()
    token_arq_raw = str(pedido.get("token_arquivo") or "").strip()

    criou_pasta = not bool(home_raw)
    pasta_raiz_limpar: Path | None = None

    abertura_delegada = (
        pedido.get("abertura_delegada")
        if isinstance(pedido.get("abertura_delegada"), Mapping)
        else None
    )

    try:
        tarefa = _extrair_tarefa(pedido, parametros)
        ctx = montar_contexto(
            delegacao_slug,
            parametros,
            opcoes=opcoes_montador,
            abertura_delegada=abertura_delegada,
        )
        tarefa = ctx.instrucao or _tarefa_da_cadeirinha(ctx.projecao, tarefa)
        pasta = preparar_pasta_isolada(
            execucao_id,
            raiz_existente=Path(home_raw) if home_raw else None,
        )
        if criou_pasta:
            pasta_raiz_limpar = pasta.raiz

        modelo_info = ctx.projecao.get("modelo") if isinstance(ctx.projecao.get("modelo"), Mapping) else {}
        executor = str(modelo_info.get("executor") or "")
        resultado = _despachar_executor(
            _ContextoExecucao(
                executor=executor,
                ctx=ctx,
                tarefa=tarefa,
                pasta=pasta,
                url_porta=url_porta,
                token_arq_raw=token_arq_raw,
            ),
            _ConfigsAdaptadores(
                claude=config_claude,
                ollama=config_ollama,
                agy=config_agy,
            ),
        )
        desfecho = resultado.desfecho
        if desfecho == DESFECHO_SEM_DECLARACAO and ctx.projecao.get("senioridade") == SENIORIDADE_SENIOR:
            # A sessão da cadeira não escreve linha de fecho: terminar é concluir.
            desfecho = DESFECHO_CONCLUIU

        dur_ms = int((time.monotonic() - inicio) * 1000)
        envelope: dict[str, Any] = {
            "execucao_id": execucao_id,
            "delegacao": ctx.delegacao,
            "ator": ctx.ator_resolvido,
            "perfil": (ctx.projecao.get("perfil") or {}).get("slug"),
            "modelo": {
                "slug": modelo_info.get("slug"),
                "executor": executor,
                "modelo_execucao": modelo_info.get("modelo_execucao"),
            },
            "conta_pagadora": ctx.projecao.get("conta_pagadora"),
            "desfecho": desfecho,
            "conteudo": resultado.conteudo,
            "uso": normalizar_uso(resultado.uso),
            "credencial": resultado.credencial,
            "dur_ms": dur_ms,
            "exit_code": resultado.exit_code,
        }
        if resultado.motivo_parada:
            envelope["motivo_parada"] = resultado.motivo_parada
        if resultado.aviso:
            envelope["aviso"] = resultado.aviso
        return resultado.exit_code, envelope
    except ErroDelegacao as exc:
        dur_ms = int((time.monotonic() - inicio) * 1000)
        erro_limpo = mascarar_segredos(exc.detalhe)
        envelope_erro: dict[str, Any] = {
            "execucao_id": execucao_id,
            "delegacao": delegacao_slug,
            "desfecho": exc.desfecho or "erro",
            "codigo": exc.codigo,
            "erro": erro_limpo,
            "dur_ms": dur_ms,
            "exit_code": exc.saida,
        }
        if exc.uso:
            envelope_erro["uso"] = normalizar_uso(exc.uso)
        if exc.motivo_parada:
            envelope_erro["motivo_parada"] = exc.motivo_parada
        return exc.saida, envelope_erro
    finally:
        if pasta_raiz_limpar is not None:
            limpar_pasta_isolada(pasta_raiz_limpar)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI `python -m delegacao.execucao --stdin-json | --pedido-arquivo <arq>`."""
    parser = argparse.ArgumentParser(prog="delegacao.execucao")
    parser.add_argument("--stdin-json", action="store_true")
    parser.add_argument("--pedido-arquivo", type=Path, default=None)
    parser.add_argument("--projecoes-dir", type=Path, default=None)
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        if args.pedido_arquivo is not None:
            bruto = args.pedido_arquivo.read_text(encoding="utf-8")
        else:
            bruto = sys.stdin.read()
        pedido = json.loads(bruto) if bruto.strip() else {}
        if not isinstance(pedido, Mapping):
            raise TypeError("pedido deve ser objeto JSON")
    except (OSError, ValueError, TypeError) as exc:
        msg = mascarar_segredos(str(exc))
        sys.stderr.write(json.dumps({"codigo": "entrada-invalida", "erro": msg}, ensure_ascii=False) + "\n")
        return SAIDA_USO

    rc, envelope = executar_pedido_delegacao(
        pedido,
        opcoes_montador=OpcoesMontador(projecoes_dir=args.projecoes_dir),
    )
    linha = json.dumps(envelope, ensure_ascii=False) + "\n"
    if rc == SAIDA_OK:
        sys.stdout.write(linha)
        sys.stdout.flush()
    else:
        sys.stderr.write(linha)
        sys.stderr.flush()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
