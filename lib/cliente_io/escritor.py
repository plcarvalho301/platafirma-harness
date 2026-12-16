"""escritor.py — protocolo TransporteEscritor, ClienteEscritor e CLI leve (stdlib pura)."""
from __future__ import annotations

import base64
import json
import os
import re
import shlex
import socket
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Protocol, TextIO, runtime_checkable

from .escritor_borda import (
    carregar_politica,
    desligar_core_dump,
    gerar_uuidv7,
    ler_stdin_limitado,
    ler_token_descritor,
    parsear_pedido,
    verbo_ligado,
)
from .escritor_borda import (
    verbo_esta_ligado as verbo_esta_ligado,  # noqa: PLC0414 -- reexport explícito para chamadores legados
)
from .escritor_tipos import (
    ContextoEscrita,
    ErroEscrita,
    PedidoEscrita,
    PoliticaEscrita,
    RecusaEscrita,
    ResultadoEscrita,
    emitir_recusa,
    proximo_repeticao_pedido,
)
from .quadro import (
    MAX_QUADRO_RESPOSTA,
    VERSAO_PROTOCOLO,
    enviar_quadro_json,
    receber_quadro_json,
)

SOCKET_ESCRITOR_PADRAO = Path("/run/platafirma/escritor.sock")
_PRAZO_MAX_PADRAO_S = 30
_FOLGA_PADRAO_S = 2.0
_TIMEOUT_MIN_S = 0.05
_TIMEOUT_SAUDE_PADRAO_S = 2.0
_TETO_RESPOSTA_BYTES = MAX_QUADRO_RESPOSTA
_MIN_ARGS_CLI = 2
_FORMAS_SOMENTE_LEITURA = frozenset({"ensaiar", "gerar"})
_FORMAS_CLI_SEM_STDIN = frozenset(
    {"retirar", "restaurar", "renomear", "apagar", "transitar", "gerar"}
)
_RE_NUMERO_POSITIVO = re.compile(r"^\d+(?:\.\d+)?$")


@runtime_checkable
class TransporteEscritor(Protocol):
    """Protocolo do transporte de escrita via soquete AF_UNIX."""

    def enviar_escrita(
        self,
        pedido: PedidoEscrita,
        argv: Sequence[str],
        stdin_bytes: bytes | None,
    ) -> ResultadoEscrita: ...

    def consultar_saude(self, timeout_s: float = _TIMEOUT_SAUDE_PADRAO_S) -> dict[str, Any]: ...


@dataclass(frozen=True)
class ConfigCliente:
    """Parâmetros de transporte do cliente do escritor único."""

    politica: PoliticaEscrita
    socket_path: Path | None = None
    folga_s: float = _FOLGA_PADRAO_S


@dataclass(frozen=True)
class OpcoesExecucao:
    """Opções de despacho do ato escrever pelo cliente leve."""

    contexto: ContextoEscrita | None = None
    politica: PoliticaEscrita | None = None
    socket_path: Path | None = None
    folga_s: float = _FOLGA_PADRAO_S
    fallback_desligado: Callable[[PedidoEscrita], ResultadoEscrita] | None = None


@dataclass(frozen=True)
class OpcoesRepasse:
    """Opções de transporte do repasse puro ao escritor único."""

    socket_path: Path | str | None = None
    prazo_max_s: int = _PRAZO_MAX_PADRAO_S
    folga_s: float = _FOLGA_PADRAO_S
    transporte: Callable[[Mapping[str, Any], float, float], Mapping[str, Any]] | None = None


def socket_padrao() -> Path:
    """Resolve o caminho do soquete do escritor único."""
    env = (os.environ.get("PF_ESCRITOR_SOCKET") or "").strip()
    return Path(env) if env else SOCKET_ESCRITOR_PADRAO


def _erro_conexao_antes_envio(caminho: Path, exc: OSError) -> RecusaEscrita:
    if isinstance(exc, PermissionError):
        return RecusaEscrita(
            ErroEscrita(
                saida=4,
                codigo="acesso-negado",
                onde="soquete",
                recebido=str(caminho),
                regra="processo chamador não tem permissão para conectar ao soquete do escritor",
                cura="verifique a filiação ao grupo platafirma-escrita e reinicie a porta",
                proximo="",
            )
        )
    return RecusaEscrita(
        ErroEscrita(
            saida=3,
            codigo="escritor-indisponivel",
            onde="soquete",
            recebido=f"{caminho}: {exc}",
            regra="escritor único indisponível antes do envio da chamada sai 3",
            cura="verifique o estado da unidade escritor.socket e escritor.service",
            proximo="",
        )
    )


def _recusa_indeterminavel(codigo: str, detalhe: str, proximo: str) -> RecusaEscrita:
    return RecusaEscrita(
        ErroEscrita(
            saida=5,
            codigo=codigo,
            onde="soquete",
            recebido=detalhe,
            regra="falha após o envio da escrita torna o desfecho indeterminável",
            cura="repita a chamada com o mesmo --pedido para dedup seguro",
            proximo=proximo,
        )
    )


def _erro_apos_envio(pedido: PedidoEscrita, codigo: str, detalhe: str) -> RecusaEscrita:
    if pedido.forma in _FORMAS_SOMENTE_LEITURA:
        return RecusaEscrita(
            ErroEscrita(
                saida=3,
                codigo="morada-sem-resposta",
                onde="soquete",
                recebido=detalhe,
                regra=f"{pedido.forma} interrompido não altera estado e sai 3",
                cura=f"repita {pedido.forma} quando o escritor responder",
                proximo="",
            )
        )
    classe = pedido.classe or pedido.contexto.classe_unica or "componente"
    return _recusa_indeterminavel(codigo, detalhe, proximo_repeticao_pedido(pedido, classe))


def _reconstruir_recusa(resp: Mapping[str, Any], saida_padrao: int) -> RecusaEscrita:
    saida_efetiva = saida_padrao if saida_padrao in (1, 2, 3, 4, 5) else 3
    payload = resp.get("payload") if isinstance(resp.get("payload"), Mapping) else {}
    erros_raw = payload.get("erros")
    itens_candidatos: list[Mapping[str, Any]] = []
    if isinstance(erros_raw, list):
        itens_candidatos.extend(it for it in erros_raw if isinstance(it, Mapping))
    elif isinstance(payload.get("erro"), Mapping):
        itens_candidatos.append(payload["erro"])
    elif isinstance(resp.get("recusa"), Mapping):
        itens_candidatos.append(resp["recusa"])

    erros: list[ErroEscrita] = []
    for item in itens_candidatos:
        codigo = str(item.get("codigo") or "escritor-indisponivel")
        erros.append(
            ErroEscrita(
                saida=saida_efetiva,
                codigo=codigo,
                onde=str(item.get("onde") or ""),
                recebido=str(item.get("recebido") or ""),
                regra=str(item.get("regra") or ""),
                cura=str(item.get("cura") or ""),
                proximo=str(item.get("proximo") or ""),
                validar_catalogo=False,
            )
        )
    if erros:
        return RecusaEscrita(erros)
    return RecusaEscrita(
        ErroEscrita(
            saida=3,
            codigo="escritor-indisponivel",
            onde="soquete",
            recebido="payload de recusa vazio",
            regra="resposta de erro do escritor deve trazer ao menos um erro estruturado",
            cura="verifique os logs do escritor único",
            proximo="",
        )
    )


def _reconstruir_resultado(dados: Mapping[str, Any]) -> ResultadoEscrita:
    """Reconstrói ResultadoEscrita ignorando chaves opcionais desconhecidas do servidor."""
    detalhe_raw = dados.get("detalhe")
    detalhe = dict(detalhe_raw) if isinstance(detalhe_raw, Mapping) else None
    modelo_raw = dados.get("modelo")
    modelo = str(modelo_raw) if isinstance(modelo_raw, str) else None
    return ResultadoEscrita(
        chave=str(dados["chave"]),
        classe=str(dados["classe"]),
        forma=str(dados["forma"]),
        morada=str(dados["morada"]),
        release=str(dados.get("release") or ""),
        pedido=str(dados["pedido"]),
        alterou=bool(dados["alterou"]),
        ja_gravado=bool(dados["ja_gravado"]),
        substituiu=bool(dados["substituiu"]),
        bytes=int(dados["bytes"]),
        versao=dados.get("versao"),
        versao_completa=dados.get("versao_completa"),
        versao_anterior=dados.get("versao_anterior"),
        ocorrencias=dados.get("ocorrencias"),
        hunks_aplicados=dados.get("hunks_aplicados"),
        desfazer=dados.get("desfazer"),
        ensaiado=bool(dados.get("ensaiado", False)),
        mudaria=dados.get("mudaria"),
        fornada=dados.get("fornada"),
        modelo=modelo,
        detalhe=detalhe,
    )


def _garantir_pedido_em_argv(argv: Sequence[str], pedido_id: str) -> list[str]:
    lista = list(argv)
    if "--pedido" in lista:
        return lista
    return [*lista, "--pedido", pedido_id]


def _prazo_restante_s(contexto: ContextoEscrita, prazo_max_s: int) -> float:
    if contexto.prazo_ns <= 0:
        return float(prazo_max_s)
    restante_ns = contexto.prazo_ns - time.monotonic_ns()
    if restante_ns <= 0:
        raise RecusaEscrita(
            ErroEscrita(
                saida=3,
                codigo="escritor-indisponivel",
                onde="prazo",
                recebido="prazo esgotado antes de conectar ao escritor",
                regra="chamada expirada antes do ponto de não volta sai 3",
                cura="repita a chamada com prazo suficiente",
                proximo="",
            )
        )
    return min(restante_ns / 1_000_000_000.0, float(prazo_max_s))


def _montar_quadro_escrita(
    verbo: str,
    argv: list[str],
    stdin_bytes: bytes | None,
    prazo_s: float,
    contexto: ContextoEscrita,
) -> dict[str, Any]:
    stdin_b64 = base64.b64encode(stdin_bytes).decode("ascii") if stdin_bytes is not None else None
    return {
        "versao": VERSAO_PROTOCOLO,
        "tipo": "escrever",
        "verbo": verbo,
        "argv": argv,
        "stdin_b64": stdin_b64,
        "prazo_restante_s": prazo_s,
        "contexto": {
            "cadeira": contexto.cadeira,
            "sujeito": contexto.sujeito,
            "sessao_id": contexto.sessao_id,
            "ordem_id": contexto.ordem_id,
            "card": contexto.card,
            "token": contexto.token,
            "classe_unica": contexto.classe_unica,
            "exige_objeto_casa": contexto.exige_objeto_casa,
        },
    }


def _preparar_argv_repasse(argv: Sequence[str]) -> list[str]:
    lista = list(argv)
    forma = lista[0] if lista else ""
    if not forma or forma in _FORMAS_SOMENTE_LEITURA:
        return lista
    if any(arg == "--pedido" or arg.startswith("--pedido=") for arg in lista):
        return lista
    return [*lista, "--pedido", gerar_uuidv7()]


def _erro_apos_envio_repasse(
    verbo: str,
    argv_envio: Sequence[str],
    codigo: str,
    detalhe: str,
) -> RecusaEscrita:
    forma = argv_envio[0] if argv_envio else ""
    if forma in _FORMAS_SOMENTE_LEITURA:
        return RecusaEscrita(
            ErroEscrita(
                saida=3,
                codigo="morada-sem-resposta",
                onde="soquete",
                recebido=detalhe,
                regra="chamada somente leitura interrompida não altera estado e sai 3",
                cura="repita a chamada quando o escritor responder",
                proximo="",
            )
        )
    proximo = shlex.join([verbo, *argv_envio]) if argv_envio else verbo
    return _recusa_indeterminavel(codigo, detalhe, proximo)


def _enviar_quadro_af_unix(
    caminho: Path,
    quadro: Mapping[str, Any],
    prazo_s: float,
    folga_s: float,
) -> dict[str, Any]:
    verbo = str(quadro["verbo"])
    argv_envio = quadro["argv"]
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(max(_TIMEOUT_MIN_S, prazo_s))
        try:
            sock.connect(str(caminho))
        except OSError as exc:
            raise _erro_conexao_antes_envio(caminho, exc) from exc
        try:
            enviar_quadro_json(sock, quadro, max_bytes=MAX_QUADRO_RESPOSTA)
        except OSError as exc:
            raise _erro_apos_envio_repasse(verbo, argv_envio, "resposta-perdida", str(exc)) from exc
        sock.settimeout(max(_TIMEOUT_MIN_S, prazo_s + max(0.0, folga_s)))
        try:
            return receber_quadro_json(sock, max_bytes=MAX_QUADRO_RESPOSTA)
        except TimeoutError as exc:
            raise _erro_apos_envio_repasse(verbo, argv_envio, "tempo-esgotado", str(exc)) from exc
        except (OSError, ValueError, TypeError, EOFError) as exc:
            raise _erro_apos_envio_repasse(verbo, argv_envio, "resposta-perdida", str(exc)) from exc
    finally:
        sock.close()


class ClienteEscritor:
    """Cliente leve AF_UNIX do escritor único no protocolo `versao=1`."""

    def __init__(
        self,
        socket_path: Path | str | None = None,
        *,
        politica: PoliticaEscrita | None = None,
        prazo_max_s: int = 30,
        folga_s: float = _FOLGA_PADRAO_S,
    ) -> None:
        self._socket_path = socket_padrao() if socket_path is None else Path(socket_path)
        self._politica = politica
        self._prazo_max_s = politica.prazo_max_s if politica is not None else prazo_max_s
        self._folga_s = folga_s

    @property
    def socket_path(self) -> Path:
        return self._socket_path

    def consultar_saude(self, timeout_s: float = _TIMEOUT_SAUDE_PADRAO_S) -> dict[str, Any]:
        """Envia quadro `saude` (`versao=1`) ao soquete do escritor único."""
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(max(0.05, timeout_s))
        try:
            try:
                sock.connect(str(self._socket_path))
            except OSError as exc:
                raise _erro_conexao_antes_envio(self._socket_path, exc) from exc
            try:
                enviar_quadro_json(sock, {"versao": VERSAO_PROTOCOLO, "tipo": "saude"})
                resp = receber_quadro_json(sock, max_bytes=_TETO_RESPOSTA_BYTES)
            except (OSError, ValueError, TypeError, EOFError) as exc:
                raise RecusaEscrita(
                    ErroEscrita(
                        saida=3,
                        codigo="escritor-indisponivel",
                        onde="soquete",
                        recebido=str(exc),
                        regra="escritor não respondeu ao quadro de saúde",
                        cura="verifique o estado da unidade escritor.service",
                        proximo="",
                    )
                ) from exc
            if not resp.get("ok"):
                raise _reconstruir_recusa(resp, int(resp.get("exit_code") or 3))
            return resp
        finally:
            sock.close()

    def enviar_escrita(
        self,
        pedido: PedidoEscrita,
        argv: Sequence[str],
        stdin_bytes: bytes | None,
    ) -> ResultadoEscrita:
        """Envia um pedido validado na borda ao daemon do escritor único."""
        prazo_s = _prazo_restante_s(pedido.contexto, self._prazo_max_s)
        argv_envio = (
            list(argv)
            if pedido.forma == "gerar"
            else _garantir_pedido_em_argv(argv, pedido.pedido)
        )
        quadro = _montar_quadro_escrita(
            pedido.verbo,
            argv_envio,
            stdin_bytes,
            prazo_s,
            pedido.contexto,
        )
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(max(_TIMEOUT_MIN_S, prazo_s))
            try:
                sock.connect(str(self._socket_path))
            except OSError as exc:
                raise _erro_conexao_antes_envio(self._socket_path, exc) from exc

            try:
                enviar_quadro_json(sock, quadro)
            except OSError as exc:
                raise _erro_apos_envio(pedido, "resposta-perdida", str(exc)) from exc

            sock.settimeout(max(_TIMEOUT_MIN_S, prazo_s + max(0.0, self._folga_s)))
            try:
                resp = receber_quadro_json(sock, max_bytes=_TETO_RESPOSTA_BYTES)
            except TimeoutError as exc:
                raise _erro_apos_envio(pedido, "tempo-esgotado", str(exc)) from exc
            except (OSError, ValueError, TypeError, EOFError) as exc:
                raise _erro_apos_envio(pedido, "resposta-perdida", str(exc)) from exc
        finally:
            sock.close()

        if not resp.get("ok"):
            raise _reconstruir_recusa(resp, int(resp.get("exit_code") or 3))
        return _reconstruir_resultado(resp["resultado"])


def consultar_saude(
    socket_path: Path | str | None = None,
    *,
    timeout_s: float = _TIMEOUT_SAUDE_PADRAO_S,
) -> dict[str, Any]:
    """Função de conveniência para consulta de saúde do escritor único."""
    return ClienteEscritor(socket_path=socket_path).consultar_saude(timeout_s=timeout_s)


def enviar_escrita(
    pedido: PedidoEscrita,
    argv: Sequence[str],
    stdin_bytes: bytes | None,
    config: ConfigCliente,
) -> ResultadoEscrita:
    """Função de conveniência compatível com `ConfigCliente`."""
    cliente = ClienteEscritor(
        socket_path=config.socket_path,
        politica=config.politica,
        folga_s=config.folga_s,
    )
    return cliente.enviar_escrita(pedido, argv, stdin_bytes)


def repassar_escrita(
    verbo: str,
    argv: Sequence[str],
    stdin_bytes: bytes | None,
    *,
    contexto: ContextoEscrita | None = None,
    opcoes: OpcoesRepasse | None = None,
) -> ResultadoEscrita:
    """Repassa uma chamada de escrita ao escritor único sem leitura de política nem revalidação."""
    opt = OpcoesRepasse() if opcoes is None else opcoes
    ctx = ContextoEscrita(verbo=verbo) if contexto is None else contexto
    prazo_s = _prazo_restante_s(ctx, opt.prazo_max_s)
    argv_envio = _preparar_argv_repasse(argv)
    quadro = _montar_quadro_escrita(verbo, argv_envio, stdin_bytes, prazo_s, ctx)
    if opt.transporte is not None:
        resp = opt.transporte(quadro, prazo_s, opt.folga_s)
    else:
        caminho = socket_padrao() if opt.socket_path is None else Path(opt.socket_path)
        resp = _enviar_quadro_af_unix(caminho, quadro, prazo_s, opt.folga_s)
    if not resp.get("ok"):
        raise _reconstruir_recusa(resp, int(resp.get("exit_code") or 3))
    return _reconstruir_resultado(resp["resultado"])


def executar_ato_escrever(
    verbo: str,
    argv: Sequence[str],
    stdin_bytes: bytes | None,
    *,
    opcoes: OpcoesExecucao | None = None,
    transporte: TransporteEscritor | None = None,
) -> ResultadoEscrita:
    """Valida na borda e delega ao escritor único pelo transporte AF_UNIX."""
    opt = OpcoesExecucao() if opcoes is None else opcoes
    pol = carregar_politica() if opt.politica is None else opt.politica
    ctx = ContextoEscrita(verbo=verbo) if opt.contexto is None else opt.contexto
    pedido = parsear_pedido(verbo, argv, stdin_bytes, politica=pol, contexto=ctx)
    if not verbo_ligado(pol, verbo):
        if opt.fallback_desligado is not None:
            return opt.fallback_desligado(pedido)
        raise RecusaEscrita(
            ErroEscrita(
                saida=3,
                codigo="escritor-indisponivel",
                onde="verbos_ligados",
                recebido=verbo,
                regra=f"verbo {verbo} ainda não está ligado ao escritor em registro/escrita.yaml",
                cura="use o caminho legado do verbo ou ative o verbo em registro/escrita.yaml",
                proximo="",
            )
        )
    cli = transporte or ClienteEscritor(
        socket_path=opt.socket_path,
        politica=pol,
        folga_s=opt.folga_s,
    )
    return cli.enviar_escrita(pedido, argv, stdin_bytes)


def _prazo_ns_do_ambiente() -> int:
    bruto = (os.environ.get("PF_PRAZO_S") or "").strip()
    if not bruto or not _RE_NUMERO_POSITIVO.match(bruto):
        return 0
    valor = float(bruto)
    return time.monotonic_ns() + int(valor * 1_000_000_000) if valor > 0 else 0


def _ler_stdin_para_ato(forma: str, fluxo: BinaryIO | None, teto_bytes: int) -> bytes | None:
    if forma in _FORMAS_CLI_SEM_STDIN:
        return None
    if fluxo is None:
        return b""
    if forma == "nomes" and callable(getattr(fluxo, "isatty", None)) and fluxo.isatty():
        return b""
    return ler_stdin_limitado(fluxo, teto_bytes)


def executar_cli(
    argv: Sequence[str],
    *,
    stdin: BinaryIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    socket_path: Path | None = None,
) -> int:
    """Executa a CLI leve das formas do ato escrever (`python -m cliente_io.escritor ...`)."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    desligar_core_dump()
    if len(argv) < _MIN_ARGS_CLI:
        return emitir_recusa(
            RecusaEscrita(
                ErroEscrita(
                    saida=2,
                    codigo="ato-nao-aceito",
                    onde="argv",
                    recebido=" ".join(argv),
                    regra="uso: cliente_io.escritor <verbo> <forma> [<classe>] <chave> [<versao>] [flags]",
                    cura="informe o verbo e uma forma fechada do ato escrever",
                    proximo="",
                )
            ),
            fluxo=err,
        )
    verbo = argv[0]
    resto = list(argv[1:])
    try:
        politica = carregar_politica()
        token = ler_token_descritor()
        stdin_bytes = _ler_stdin_para_ato(resto[0], stdin, politica.entrada_max_bytes)
        ctx = ContextoEscrita(
            verbo=verbo,
            cadeira=os.environ.get("PF_CADEIRA") or "",
            sujeito=os.environ.get("PF_SUJEITO") or "",
            sessao_id=os.environ.get("PF_SESSAO") or "",
            ordem_id=os.environ.get("PF_ORDEM_ID") or os.environ.get("PF_SESSAO") or "",
            card=os.environ.get("PF_CARD") or "",
            prazo_ns=_prazo_ns_do_ambiente(),
            token=token,
        )
        res = executar_ato_escrever(
            verbo,
            resto,
            stdin_bytes,
            opcoes=OpcoesExecucao(contexto=ctx, politica=politica, socket_path=socket_path),
        )
    except RecusaEscrita as exc:
        return emitir_recusa(exc, fluxo=err)

    if "--json" in resto:
        out.write(json.dumps(res.como_dict(), ensure_ascii=False) + "\n")
    else:
        out.write(res.primeira_linha() + "\n")
        # Os avisos da Olaria (como o que um trocar sem _remendo apaga da ficha) vão logo abaixo da
        # primeira linha, no formato `aviso:` dos outros verbos (2026.0039.iface).
        for aviso in (res.detalhe or {}).get("avisos") or ():
            out.write(f"aviso: {aviso}\n")
    out.flush()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada CLI `python -m cliente_io.escritor <verbo> <forma> ...`."""
    args = list(sys.argv[1:] if argv is None else argv)
    return executar_cli(args, stdin=sys.stdin.buffer)


if __name__ == "__main__":
    raise SystemExit(main())
