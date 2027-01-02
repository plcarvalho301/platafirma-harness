"""Operações de baldes declarados e roteamento no verbo `fila` (#4898, #4944).

Implementa `listar`, `ler`, `enviar` (admitir), `trocar` (remedir) e `tratar` (encerrar)
sobre baldes declarados por schema, resolvendo destino físico e credencial exclusivamente
pelas fichas de `destino.substrato` e `destino.servico` via leitor único (políticas 0007 e 0012).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_REPO_REAL = Path(__file__).resolve().parents[2]
_LIB_DIR = str(_REPO_REAL / "lib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

import fichas_operacionais as fo  # noqa: E402
from ajuda.servir import construir_recusa_flag  # noqa: E402
from balde_guarda import (  # noqa: E402
    BALDES_COM_GUARDA_DE_TESTE,
    CURA_PROIBICAO_TESTE_BALDE,
    detectar_mencao_teste_valor,
)
from cliente_io.recusa import Recusa, cortar, escrever_lista  # noqa: E402

EVENTOS_API_PADRAO = "http://127.0.0.1:8111"
SERVICO_EVENTOS_CANONICO = "servico:eventos:eventos-api"
TOKEN_NEGOCIO_NOME = "EVENTOS_NEGOCIO_TOKEN"
TIPO_TRANSICAO_BALDE = "mensageria.transicao.servico:eventos:eventos-api"
TIPO_PONTUAL_BALDE = "mensageria.pontual.servico:eventos:eventos-api"
FORMAS_BALDE = ("listar", "ler", "enviar", "trocar", "tratar")
SITUACOES_BALDE = ("abertas", "saidas", "todas")
JEITOS_ENCERRAMENTO_MANUAL = ("resolvida", "englobada", "cancelada")
HTTP_TIMEOUT_PADRAO_S = 15.0
_EPOCA = datetime(1970, 1, 1, tzinfo=timezone.utc)
_RE_SLUG_BALDE = re.compile(r"^[a-z][a-z0-9-]{1,47}$")
_RE_DATA_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RE_CHAVE_FICHA = re.compile(r"^[a-z0-9][a-z0-9_.:/-]{0,255}$")


class _ErroParseBalde(Exception):
    """Erro de sintaxe de argparse capturado sem imprimir uso em inglês."""


class _ParserBalde(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _ErroParseBalde(message)


class _ErroBalde(Exception):
    """Recusa estruturada devolvida ao chamador com código e saída definidos."""

    def __init__(
        self,
        *,
        saida: int,
        codigo: str,
        onde: str,
        recebido: str,
        regra: str = "",
        cura: str = "",
        proximo: str = "",
        fatos: Mapping[str, Any] | None = None,
        efeito: str = "nenhum",
        falha_crua: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(cura or codigo)
        self.saida = saida
        self.codigo = codigo
        self.onde = onde
        self.recebido = recebido
        self.regra = regra
        self.cura = cura
        self.proximo = proximo
        self.fatos = dict(fatos) if fatos else {}
        self.efeito = efeito
        self.falha_crua = dict(falha_crua) if falha_crua else None


class _RedirecionamentoBloqueado(urllib.error.URLError):
    """Redirecionamento HTTP 3xx para outro host recusado antes de enviar credenciais."""

    def __init__(self, destino: str) -> None:
        super().__init__(f"redirecionamento HTTP 3xx bloqueado para {destino}")
        self.destino = destino


@dataclass(frozen=True, slots=True)
class DestinoResolvido:
    """Destino físico validado contra as fichas do fichário pelo leitor único."""

    substrato: str
    servico: str
    endereco_http: str
    rota_escrita: str
    rota_leitura: str
    token_em: tuple[str, ...]


def _escrever(texto: str) -> None:
    sys.stdout.write(texto + "\n")


def _escrever_json(dado: object) -> None:
    sys.stdout.write(json.dumps(dado, ensure_ascii=False) + "\n")


def _recusar(erro: _ErroBalde, *, ato: str = "") -> int:
    fatos = dict(erro.fatos)
    if erro.codigo == "campo-fora-do-schema":
        # O desfecho só leva à fita o que chega como fato: a cura calculada aqui diz campo e valores aceitos.
        fatos.setdefault("recebido", cortar(erro.recebido))
        fatos.setdefault("detalhe", erro.cura)
    return escrever_lista(
        [
            Recusa(
                saida=erro.saida,
                codigo=erro.codigo,
                onde=erro.onde,
                recebido=erro.recebido,
                regra=erro.regra,
                cura=erro.cura,
                proximo=erro.proximo,
                fatos=fatos,
                efeito=erro.efeito,
                falha_crua=erro.falha_crua,
            )
        ],
        verbo="fila",
        ato=ato,
    )


def _flag_desconhecida(parser: argparse.ArgumentParser, tokens: list[str]) -> str | None:
    pos = 0
    total = len(tokens)
    while pos < total:
        atual = tokens[pos]
        if atual == "--":
            return None
        if atual.startswith("-") and atual != "-":
            nome_opt = atual.partition("=")[0]
            acao = parser._option_string_actions.get(nome_opt)
            if acao is None:
                return atual
            if "=" not in atual and acao.nargs != 0:
                pos += 1 + (acao.nargs if isinstance(acao.nargs, int) else 1)
                continue
        pos += 1
    return None


def _primeiro_posicional_balde(argv: list[str]) -> str:
    for tok in argv:
        if tok == "--":
            break
        if not tok.startswith("-"):
            return tok
    return ""


def _erro_parse_para_balde(forma: str, argv: list[str], msg: str) -> _ErroBalde:
    onde = f"fila {forma} balde"
    prox = f"{onde} --help"
    prefixo_req = "the following arguments are required: "
    if msg.startswith(prefixo_req):
        faltam = [p.strip() for p in msg[len(prefixo_req) :].split(",") if p.strip()]
        lista = ", ".join(faltam)
        return _ErroBalde(
            saida=2,
            codigo="argumento-ausente",
            onde=onde,
            recebido=" ".join(argv) or "(ausente)",
            fatos={"argumento": lista or "<argumento>"},
            proximo=prox,
        )
    if "expected one argument" in msg:
        casou_opt = re.search(r"argument ([^:]+): expected one argument", msg)
        arg_opt = casou_opt.group(1).strip() if casou_opt else "<valor>"
        return _ErroBalde(
            saida=2,
            codigo="argumento-ausente",
            onde=onde,
            recebido=" ".join(argv) or "(ausente)",
            fatos={"argumento": arg_opt},
            proximo=prox,
        )
    if "invalid choice:" in msg:
        casou_ch = re.search(r"argument ([^:]+): invalid choice: '([^']*)' \(choose from ([^)]+)\)", msg)
        if casou_ch:
            campo = casou_ch.group(1).strip()
            valor = casou_ch.group(2)
            validos = [v.strip().strip("'\"") for v in casou_ch.group(3).split(",") if v.strip()]
            return _ErroBalde(
                saida=2,
                codigo="valor-fora-da-lista",
                onde=onde,
                recebido=valor,
                fatos={"campo": campo, "valor": valor, "validos": validos},
                proximo=prox,
            )
        return _ErroBalde(
            saida=2,
            codigo="forma-invalida",
            onde=onde,
            recebido=" ".join(argv) or "(ausente)",
            proximo=prox,
        )
    return _ErroBalde(
        saida=2,
        codigo="forma-invalida",
        onde=onde,
        recebido=" ".join(argv) or "(ausente)",
        proximo=prox,
    )


def _parsear(parser: argparse.ArgumentParser, forma: str, argv: list[str]) -> argparse.Namespace:
    onde = f"fila {forma} balde"
    prox = f"{onde} --help"
    flag_desc = _flag_desconhecida(parser, argv)
    if flag_desc is not None:
        rec = construir_recusa_flag("fila", forma, flag_desc, subcomando="balde")
        raise _ErroBalde(
            saida=rec.saida,
            codigo=rec.codigo,
            onde=rec.onde,
            recebido=rec.recebido,
            regra=rec.regra,
            cura=rec.cura,
            proximo=rec.proximo,
            fatos=rec.fatos,
        )
    try:
        args, sobra = parser.parse_known_args(argv)
    except _ErroParseBalde as exc:
        raise _erro_parse_para_balde(forma, argv, str(exc)) from None
    if sobra:
        if sobra[0].startswith("-"):
            rec = construir_recusa_flag("fila", forma, sobra[0], subcomando="balde")
            raise _ErroBalde(
                saida=rec.saida,
                codigo=rec.codigo,
                onde=rec.onde,
                recebido=rec.recebido,
                regra=rec.regra,
                cura=rec.cura,
                proximo=rec.proximo,
                fatos=rec.fatos,
            )
        raise _ErroBalde(
            saida=2,
            codigo="argumento-excedente",
            onde=onde,
            recebido=sobra[0],
            fatos={"excedente": sobra[0]},
            proximo=prox,
        )
    return args


def _url_catalogo_eventos() -> str:
    return (os.environ.get("EVENTOS_API_URL") or EVENTOS_API_PADRAO).strip().rstrip("/")


def _autoridade(url: str) -> tuple[str, str, int]:
    p = urllib.parse.urlsplit(url)
    esquema = (p.scheme or "").lower()
    host = (p.hostname or "").lower()
    porta = p.port if p.port is not None else (443 if esquema == "https" else 80)
    return esquema, host, porta


class _HandlerSemRedirectExterno(urllib.request.HTTPRedirectHandler):
    """Bloqueia qualquer redirecionamento HTTP 3xx para host/porta/esquema distinto."""

    def __init__(self, origem_url: str) -> None:
        super().__init__()
        self._origem = _autoridade(origem_url)

    def redirect_request(  # noqa: PLR0913 - assinatura fixa da stdlib
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> urllib.request.Request | None:
        alvo = urllib.parse.urljoin(req.full_url, newurl)
        if _autoridade(alvo) != self._origem:
            raise _RedirecionamentoBloqueado(alvo)
        raise _RedirecionamentoBloqueado(alvo)


def _validar_rota_relativa(rota: Any, campo: str, onde: str) -> str:
    if not isinstance(rota, str) or not rota.strip():
        raise _ErroBalde(
            saida=3,
            codigo="destino-invalido",
            onde=onde,
            recebido=str(rota or "(ausente)"),
            regra=f"2026.4898.r2 · {campo} deve ser caminho relativo iniciado por /",
            cura=f"Declare {campo} como caminho relativo começando por / sem esquema, host ou '..'.",
            proximo="fila listar balde",
        )
    texto = rota.strip()
    if any(ch in texto for ch in ("\r", "\n", "\t", " ")):
        raise _ErroBalde(
            saida=3,
            codigo="destino-invalido",
            onde=onde,
            recebido=texto,
            regra=f"2026.4898.r2 · {campo} não pode conter espaços nem quebras de linha",
            cura=f"Corrija {campo} no schema do balde.",
            proximo="fila listar balde",
        )
    parsed = urllib.parse.urlsplit(texto)
    if not texto.startswith("/") or texto.startswith("//") or parsed.scheme or parsed.netloc or "://" in texto:
        raise _ErroBalde(
            saida=3,
            codigo="destino-invalido",
            onde=onde,
            recebido=texto,
            regra=f"2026.4898.r2 · {campo} aceita apenas caminho relativo iniciado por /, sem esquema ou host",
            cura=f"Remova esquema/host de {campo} no schema do balde.",
            proximo="fila listar balde",
        )
    decod = urllib.parse.unquote(parsed.path)
    segmentos = [seg for seg in decod.split("/") if seg]
    if ".." in segmentos or "\\" in decod:
        raise _ErroBalde(
            saida=3,
            codigo="destino-invalido",
            onde=onde,
            recebido=texto,
            regra=f"2026.4898.r2 · {campo} não aceita travessia '..'",
            cura=f"Remova '..' de {campo} no schema do balde.",
            proximo="fila listar balde",
        )
    return texto.rstrip("/") or "/"


def _lista_texto(valor: Any) -> list[str]:
    if valor is None:
        return []
    if isinstance(valor, str):
        s = valor.strip()
        return [s] if s else []
    if isinstance(valor, (list, tuple)):
        return [str(v).strip() for v in valor if str(v).strip()]
    s = str(valor).strip()
    return [s] if s else []


def _campo_dados(ficha: Mapping[str, Any], nome: str) -> list[str]:
    dados = ficha.get("dados")
    if not isinstance(dados, Mapping):
        return []
    return _lista_texto(dados.get(nome))


def _ligacoes_saida(ficha: Mapping[str, Any], nome: str) -> list[str]:
    ligs = ficha.get("ligacoes")
    saida = ligs.get("saida") if isinstance(ligs, Mapping) else None
    if not isinstance(saida, Mapping):
        return []
    return _lista_texto(saida.get(nome))


def resolver_destino(schema: Mapping[str, Any], *, onde: str, leitor: Any = None) -> DestinoResolvido:
    """Resolve e valida o bloco `destino` do schema pelas fichas do leitor único (políticas 0007 e 0012)."""
    destino = schema.get("destino")
    if not isinstance(destino, Mapping):
        raise _ErroBalde(
            saida=3,
            codigo="destino-invalido",
            onde=onde,
            recebido="(ausente)",
            regra="2026.4898.r2 · schema do balde exige bloco destino com substrato, servico e rotas",
            cura="Declare o bloco destino no schema do balde.",
            proximo="fila listar balde",
        )
    substrato = str(destino.get("substrato") or "").strip()
    servico = str(destino.get("servico") or "").strip()
    rota_escrita = _validar_rota_relativa(destino.get("rota_escrita"), "destino.rota_escrita", onde)
    rota_leitura = _validar_rota_relativa(destino.get("rota_leitura"), "destino.rota_leitura", onde)

    if not substrato or not servico:
        raise _ErroBalde(
            saida=3,
            codigo="destino-invalido",
            onde=onde,
            recebido=f"substrato={substrato!r} servico={servico!r}",
            regra="2026.4898.r2 · destino exige substrato e servico fichados",
            cura="Declare destino.substrato e destino.servico no schema do balde.",
            proximo="fila listar balde",
        )

    try:
        ficha_sub = fo.ler_ficha(substrato, leitor=leitor)
        ficha_srv = fo.ler_ficha(servico, leitor=leitor)
    except fo.LeitorIndisponivel as exc:
        raise _ErroBalde(
            saida=3,
            codigo="leitor-indisponivel",
            onde=onde,
            recebido=f"{substrato} / {servico}",
            regra="politica:0012 · destino de balde é validado exclusivamente pelo leitor único",
            cura=str(exc),
            proximo="ops listar instancia",
        ) from None

    if ficha_sub is None:
        raise _ErroBalde(
            saida=3,
            codigo="destino-fora-do-perimetro",
            onde=onde,
            recebido=substrato,
            regra="2026.4898.r2 · destino.substrato exige ficha existente no fichário",
            cura=f"Substrato {substrato!r} não possui ficha no fichário da casa.",
            proximo=f"busca ler {substrato}",
        )
    perimetros = [p.lower() for p in _campo_dados(ficha_sub, "perimetro")]
    if perimetros != ["interno"]:
        raise _ErroBalde(
            saida=3,
            codigo="destino-fora-do-perimetro",
            onde=onde,
            recebido=f"{substrato} (perimetro={perimetros or 'ausente'})",
            regra="2026.4898.r2 · destino.substrato exige perimetro igual a interno",
            cura=f"Substrato {substrato!r} está fora do perímetro interno fichado.",
            proximo=f"busca ler {substrato}",
        )

    if ficha_srv is None:
        raise _ErroBalde(
            saida=3,
            codigo="destino-fora-do-perimetro",
            onde=onde,
            recebido=servico,
            regra="2026.4898.r2 · destino.servico exige ficha existente no fichário",
            cura=f"Serviço {servico!r} não possui ficha no fichário da casa.",
            proximo=f"busca ler {servico}",
        )
    operados = _ligacoes_saida(ficha_srv, "opera")
    if substrato not in operados:
        raise _ErroBalde(
            saida=3,
            codigo="destino-fora-do-perimetro",
            onde=onde,
            recebido=f"{servico} -/-> {substrato}",
            regra="2026.4898.r2 · destino.servico deve ligar por 'opera' a destino.substrato",
            cura=f"Serviço {servico!r} não declara ligação 'opera' para {substrato!r}.",
            proximo=f"busca ler {servico}",
        )

    enderecos = _campo_dados(ficha_srv, "endereco-http")
    endereco = enderecos[0].rstrip("/") if enderecos else ""
    parsed_end = urllib.parse.urlsplit(endereco)
    if parsed_end.scheme not in ("http", "https") or not parsed_end.hostname:
        raise _ErroBalde(
            saida=3,
            codigo="destino-invalido",
            onde=onde,
            recebido=endereco or "(ausente)",
            regra="2026.4898.r2 · ficha de destino.servico exige endereco-http http(s) válido",
            cura=f"Serviço {servico!r} não declara endereco-http válido na ficha.",
            proximo=f"busca ler {servico}",
        )

    token_em = tuple(_campo_dados(ficha_srv, "token-em"))
    return DestinoResolvido(
        substrato=substrato,
        servico=servico,
        endereco_http=endereco,
        rota_escrita=rota_escrita,
        rota_leitura=rota_leitura,
        token_em=token_em,
    )


def _caminho_segredo_resolvido(caminho_str: str) -> Path:
    p = Path(caminho_str)
    if p.is_absolute():
        return p
    inst = Path(os.environ.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa")
    return inst / p


def _eh_token_negocio(caminho: str) -> bool:
    return Path(caminho).name == TOKEN_NEGOCIO_NOME


def resolver_token_escrita(destino: DestinoResolvido, *, onde: str) -> str | None:
    """Vincula a credencial ao serviço resolvido sem vazar EVENTOS_NEGOCIO_TOKEN a terceiros."""
    declara_negocio = [c for c in destino.token_em if _eh_token_negocio(c)]
    if destino.servico == SERVICO_EVENTOS_CANONICO:
        token_env = (os.environ.get(TOKEN_NEGOCIO_NOME) or "").strip()
        if token_env:
            return token_env
        caminhos = list(declara_negocio)
        caminho_padrao = str(_caminho_segredo_resolvido(f"segredos/eventos/{TOKEN_NEGOCIO_NOME}"))
        if caminho_padrao not in caminhos:
            caminhos.append(caminho_padrao)
        for caminho in caminhos:
            try:
                val = _caminho_segredo_resolvido(caminho).read_text(encoding="utf-8").strip()
            except OSError:
                val = ""
            if val:
                return val
        raise _ErroBalde(
            saida=3,
            codigo="credencial-indisponivel",
            onde=onde,
            recebido=caminhos[0],
            regra="verbo:fila · escrita de balde em eventos-api exige EVENTOS_NEGOCIO_TOKEN legível",
            cura=f"Não foi possível ler {TOKEN_NEGOCIO_NOME} em {caminhos[0]}.",
            proximo="ops listar instancia",
        )

    if declara_negocio:
        raise _ErroBalde(
            saida=3,
            codigo="credencial-invalida",
            onde=onde,
            recebido=destino.servico,
            regra="2026.4898.r2 · EVENTOS_NEGOCIO_TOKEN nunca pode ser enviado a serviço terceiro",
            cura=f"Serviço {destino.servico!r} não pode declarar {TOKEN_NEGOCIO_NOME} em token-em.",
            proximo=f"busca ler {destino.servico}",
        )

    if not destino.token_em:
        return None
    for caminho in destino.token_em:
        nome_env = Path(caminho).name
        if nome_env and nome_env != TOKEN_NEGOCIO_NOME:
            val_env = (os.environ.get(nome_env) or "").strip()
            if val_env:
                return val_env
        try:
            val = _caminho_segredo_resolvido(caminho).read_text(encoding="utf-8").strip()
        except OSError:
            val = ""
        if val:
            return val
    raise _ErroBalde(
        saida=3,
        codigo="credencial-indisponivel",
        onde=onde,
        recebido=destino.token_em[0],
        regra="2026.4898.r2 · token declarado na ficha do serviço de destino está ilegível",
        cura=f"Não foi possível ler o token declarado em {destino.token_em[0]} para {destino.servico}.",
        proximo=f"busca ler {destino.servico}",
    )


def _formatar_recusados_api(detalhe: Mapping[str, Any]) -> str:
    recusados = detalhe.get("recusados")
    if not isinstance(recusados, list) or not recusados:
        return ""
    partes: list[str] = []
    for item in recusados:
        if not isinstance(item, Mapping):
            partes.append(str(item))
            continue
        motivo = str(item.get("motivo") or "").strip()
        campo = str(item.get("campo") or "").strip()
        det = str(item.get("detalhe") or "").strip()
        cab = f"{motivo} ({campo})" if (motivo and campo) else (motivo or campo)
        if cab and det:
            partes.append(f"{cab}: {det}")
        elif cab or det:
            partes.append(cab or det)
    return "; ".join(partes)


def _erro_http_para_balde(
    exc: urllib.error.HTTPError, *, onde: str, alvo: str
) -> _ErroBalde:
    try:
        bruto = exc.read().decode("utf-8", errors="replace")
        detalhe = json.loads(bruto) if bruto.strip() else {}
    except (OSError, ValueError):
        detalhe = {}
    if not isinstance(detalhe, Mapping):
        detalhe = {}
    tipo = str(detalhe.get("tipo") or f"HTTP {exc.code}").strip()
    msg = str(detalhe.get("detalhe") or str(exc)).strip()
    rec_txt = _formatar_recusados_api(detalhe)
    if rec_txt:
        msg = f"{msg} — {rec_txt}"

    if exc.code == 404:
        cod = "balde-inexistente" if tipo == "BaldeDesconhecido" else "item-inexistente"
        return _ErroBalde(
            saida=1,
            codigo=cod,
            onde=onde,
            recebido=alvo,
            regra=f"eventos-api · {tipo}",
            cura=msg,
            proximo="fila listar balde",
        )
    if exc.code == 409:
        estado_atual = detalhe.get("estado_atual")
        if tipo == "ConflitoDeEstado" or estado_atual is not None:
            suf = f" (estado atual: {estado_atual})" if estado_atual else ""
            if estado_atual == "aposentado":
                regra = "2026.4975.r6 · balde aposentado não aceita novas admissões nem alocação de chave"
                prox = "fila listar balde"
            elif onde == "fila enviar balde":
                regra = "2026.4975.r6 · chave já existente no balde não aceita nova admissão"
                prox = f"fila ler balde {alvo}"
            else:
                regra = "eventos-api · item inexistente no balde não tem o que encerrar"
                prox = f"fila ler balde {alvo}"
            return _ErroBalde(
                saida=1,
                codigo="conflito-de-estado",
                onde=onde,
                recebido=alvo,
                regra=regra,
                cura=f"{msg}{suf}",
                proximo=prox,
            )
        return _ErroBalde(
            saida=1,
            codigo="evento-divergente",
            onde=onde,
            recebido=alvo,
            regra="2026.4898.r3 · chave do fato já gravada com forma diferente",
            cura=msg,
            proximo=f"fila ler balde {alvo}",
        )
    if exc.code in (400, 413, 422):
        return _ErroBalde(
            saida=2,
            codigo="schema-recusado",
            onde=onde,
            recebido=alvo,
            regra=f"eventos-api · {tipo}",
            cura=msg,
            proximo=f"{onde} --help",
        )
    if exc.code == 401:
        return _ErroBalde(
            saida=3,
            codigo="credencial-recusada",
            onde=onde,
            recebido=alvo,
            regra=f"eventos-api · {tipo}",
            cura=msg,
            proximo="ops listar instancia",
        )
    if exc.code == 403 and tipo == "TesteProibidoNoBalde":
        return _ErroBalde(
            saida=4,
            codigo="teste-proibido-no-balde",
            onde=onde,
            recebido=alvo,
            regra=f"eventos-api · {tipo}",
            cura=msg,
            proximo="fila listar balde",
        )
    if exc.code == 403:
        return _ErroBalde(
            saida=4,
            codigo="nao-autorizado",
            onde=onde,
            recebido=alvo,
            regra=f"eventos-api · {tipo}",
            cura=msg,
            proximo="",
        )
    return _ErroBalde(
        saida=3,
        codigo="servico-indisponivel",
        onde=onde,
        recebido=alvo,
        regra=f"eventos-api respondeu {exc.code} ({tipo})",
        cura=msg,
        proximo="ops listar instancia",
        falha_crua={"origem": "http", "sinal": f"http-{exc.code}", "parte": "eventos-api"},
    )


def _exigir_campos_balde_sem_teste(slug: str, campos: Mapping[str, Any], *, onde: str) -> None:
    if slug not in BALDES_COM_GUARDA_DE_TESTE:
        return
    achado = detectar_mencao_teste_valor(campos, "")
    if achado is not None:
        campo, termo = achado
        raise _ErroBalde(
            saida=4,
            codigo="teste-proibido-no-balde",
            onde=onde,
            recebido=f"{slug} ({campo}: {termo})",
            regra="ordem-do-dono · coleta de débito sobre testes proibida",
            cura=f"{CURA_PROIBICAO_TESTE_BALDE} (campo {campo}, trecho {termo!r}).",
            proximo="fila listar balde",
        )


def _requisicao_json(
    metodo: str,
    url: str,
    *,
    onde: str,
    alvo: str,
    corpo: Mapping[str, Any] | None = None,
    token: str | None = None,
    timeout: float = HTTP_TIMEOUT_PADRAO_S,
) -> dict[str, Any]:
    headers: dict[str, str] = {"Accept": "application/json"}
    data: bytes | None = None
    if corpo is not None:
        data = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=metodo)
    abridor = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _HandlerSemRedirectExterno(url),
    )
    try:
        with abridor.open(req, timeout=timeout) as resp:
            bruto = resp.read().decode("utf-8")
    except _RedirecionamentoBloqueado as exc:
        raise _ErroBalde(
            saida=3,
            codigo="redirecionamento-recusado",
            onde=onde,
            recebido=exc.destino,
            regra="2026.4898.r2 · redirecionamento HTTP 3xx é bloqueado para proteger credenciais",
            cura=f"O serviço de destino tentou redirecionar para {exc.destino}; operação interrompida.",
            proximo="ops listar instancia",
        ) from None
    except urllib.error.HTTPError as exc:
        raise _erro_http_para_balde(exc, onde=onde, alvo=alvo) from None
    except TimeoutError as exc:
        raise _ErroBalde(
            saida=3,
            codigo="servico-indisponivel",
            onde=onde,
            recebido=url,
            regra="verbo:fila · serviço de eventos ou destino de balde excedeu o prazo",
            cura=f"Prazo esgotado ao chamar {url}: {exc}",
            proximo="ops listar instancia",
            efeito="nenhum" if metodo.upper() == "GET" else "desconhecido",
            falha_crua={"origem": "prazo", "parte": "eventos-api"},
        ) from None
    except (urllib.error.URLError, OSError) as exc:
        raise _ErroBalde(
            saida=3,
            codigo="servico-indisponivel",
            onde=onde,
            recebido=url,
            regra="verbo:fila · serviço de eventos ou destino de balde não respondeu",
            cura=f"Falha de rede ao chamar {url}: {exc}",
            proximo="ops listar instancia",
            efeito="nenhum" if metodo.upper() == "GET" else "desconhecido",
            falha_crua={"origem": "http", "parte": "eventos-api"},
        ) from None
    try:
        dado = json.loads(bruto)
    except ValueError as exc:
        raise _ErroBalde(
            saida=3,
            codigo="resposta-invalida",
            onde=onde,
            recebido=url,
            regra="verbo:fila · serviço de destino devolveu JSON ilegível",
            cura=f"Resposta ilegível de {url}: {exc}",
            proximo="ops listar instancia",
        ) from None
    if not isinstance(dado, dict):
        raise _ErroBalde(
            saida=3,
            codigo="resposta-invalida",
            onde=onde,
            recebido=url,
            regra="verbo:fila · esperava objeto JSON do serviço de destino",
            cura=f"Resposta inesperada de {url}.",
            proximo="ops listar instancia",
        )
    return dado


def _validar_slug(slug: str, onde: str) -> str:
    s = (slug or "").strip()
    if not _RE_SLUG_BALDE.fullmatch(s):
        raise _ErroBalde(
            saida=2,
            codigo="slug-invalido",
            onde=onde,
            recebido=s or "(ausente)",
            regra="molde de balde · slug deve seguir ^[a-z][a-z0-9-]{1,47}$",
            cura=f"Slug de balde inválido: {s!r}.",
            proximo="fila listar balde",
        )
    return s


def _buscar_schemas_baldes(onde: str) -> list[dict[str, Any]]:
    url = f"{_url_catalogo_eventos()}/schemas/baldes"
    dado = _requisicao_json("GET", url, onde=onde, alvo="baldes")
    baldes = dado.get("baldes")
    return [b for b in baldes if isinstance(b, dict)] if isinstance(baldes, list) else []


def _buscar_schema_balde(slug: str, onde: str) -> dict[str, Any]:
    s = _validar_slug(slug, onde)
    url = f"{_url_catalogo_eventos()}/schemas/baldes/{urllib.parse.quote(s, safe='')}"
    return _requisicao_json("GET", url, onde=onde, alvo=s)


def _resolver_autoria_sessao(args: argparse.Namespace, onde: str) -> tuple[str, str, str | None]:
    del onde
    quem = (
        (os.environ.get("PF_SUJEITO") or "").strip()
        or (getattr(args, "eu", None) or "").strip()
        or (os.environ.get("PF_CADEIRA") or "").strip()
        or (os.environ.get("USER") or "").strip()
        or "desconhecido"
    )
    correlacao = (
        (os.environ.get("PF_SESSAO") or "").strip()
        or (os.environ.get("PF_SESSAO_ID") or "").strip()
        or (getattr(args, "sessao_id", None) or "").strip()
        or (os.environ.get("PF_ORDEM_ID") or "").strip()
        or f"fila:{quem}"
    )
    if correlacao == "-":
        correlacao = f"fila:{quem}"
    superficie = (os.environ.get("PF_SUPERFICIE") or "").strip() or None
    return quem, correlacao, superficie


def _ts_e_uuid_v7(instante: datetime) -> tuple[str, str]:
    ms = (instante - _EPOCA) // timedelta(milliseconds=1)
    ts_iso = instante.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"
    rand_a = secrets.randbits(12)
    rand_b = secrets.randbits(62)
    u_int = ((ms & 0xFFFFFFFFFFFF) << 80) | (0x7 << 76) | (rand_a << 64) | (0x2 << 62) | rand_b
    return ts_iso, str(uuid.UUID(int=u_int))


def _parsear_pares_dado(itens: list[str], onde: str) -> dict[str, list[str]]:
    dados: dict[str, list[str]] = {}
    for bruto in itens:
        if "=" not in bruto:
            raise _ErroBalde(
                saida=2,
                codigo="forma-invalida",
                onde=onde,
                recebido=bruto,
                regra="opção --dado exige o formato chave=valor",
                cura=f"Informe --dado chave=valor (recebido {bruto!r}).",
                proximo=f"{onde} --help",
            )
        chave, valor = bruto.split("=", 1)
        k = chave.strip()
        v = valor.strip()
        if not k:
            raise _ErroBalde(
                saida=2,
                codigo="forma-invalida",
                onde=onde,
                recebido=bruto,
                regra="opção --dado exige chave não vazia",
                cura=f"Preencha a chave em --dado ({bruto!r}).",
                proximo=f"{onde} --help",
            )
        dados.setdefault(k, []).append(v)
    return dados


def _validar_campo_lista_texto(
    campo: str, bruto: Any, spec: Mapping[str, Any], *, onde: str
) -> list[str]:
    if isinstance(bruto, str):
        itens_brutos = [bruto]
    elif isinstance(bruto, (list, tuple)):
        itens_brutos = list(bruto)
    else:
        raise _ErroBalde(
            saida=2,
            codigo="campo-fora-do-schema",
            onde=onde,
            recebido=f"{campo}={bruto!r}",
            regra=f"campo {campo!r} exige lista de textos",
            cura=f"Informe um item por opção --dado {campo}=<valor>.",
            proximo=f"{onde} --help",
        )
    min_itens = int(spec.get("min_itens", 0))
    max_itens = int(spec.get("max_itens", 64))
    item_max = int(spec.get("item_max", 1000))
    padrao = spec.get("padrao")
    deduplicar = bool(spec.get("deduplicar", True))
    itens_norm: list[str] = []
    vistos: set[str] = set()
    if len(itens_brutos) == 1 and not str(itens_brutos[0]).strip():
        if min_itens == 0:
            return []
        raise _ErroBalde(
            saida=2,
            codigo="campo-fora-do-schema",
            onde=onde,
            recebido=f"{campo}=",
            regra=f"campo {campo!r} exige ao menos {min_itens} item(ns) e não aceita lista vazia",
            cura=f"Informe ao menos {min_itens} item(ns) em --dado {campo}=<valor> ou use --limpar {campo} para remover.",
            proximo=f"{onde} --help",
        )
    for item in itens_brutos:
        txt = str(item).strip()
        if not txt:
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=f"{campo}=(vazio)",
                regra=f"campo {campo!r} não aceita item vazio",
                cura=f"Informe itens não vazios em --dado {campo}=<valor>.",
                proximo=f"{onde} --help",
            )
        if len(txt) > item_max:
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=f"{campo}={txt[:60]}",
                regra=f"cada item de {campo!r} aceita no máximo {item_max} caracteres",
                cura=f"Reduza o tamanho do item em --dado {campo}=<valor> para até {item_max} caracteres.",
                proximo=f"{onde} --help",
            )
        if padrao is not None and not re.fullmatch(str(padrao), txt):
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=f"{campo}={txt}",
                regra=f"item de {campo!r} deve seguir o padrão {padrao!r}",
                cura=f"Corrija o item em --dado {campo}=<valor> para o padrão {padrao}.",
                proximo=f"{onde} --help",
            )
        if deduplicar:
            if txt in vistos:
                continue
            vistos.add(txt)
        itens_norm.append(txt)
    if len(itens_norm) < min_itens:
        raise _ErroBalde(
            saida=2,
            codigo="campo-fora-do-schema",
            onde=onde,
            recebido=f"{campo} ({len(itens_norm)} item(ns))",
            regra=f"campo {campo!r} exige ao menos {min_itens} item(ns)",
            cura=f"Informe ao menos {min_itens} item(ns) com --dado {campo}=<valor>.",
            proximo=f"{onde} --help",
        )
    if len(itens_norm) > max_itens:
        raise _ErroBalde(
            saida=2,
            codigo="campo-fora-do-schema",
            onde=onde,
            recebido=f"{campo} ({len(itens_norm)} item(ns))",
            regra=f"campo {campo!r} aceita no máximo {max_itens} item(ns)",
            cura=f"Reduza a quantidade de itens em --dado {campo}=<valor> para até {max_itens}.",
            proximo=f"{onde} --help",
        )
    return itens_norm


def _validar_campo_lista_chave_ficha(
    campo: str, bruto: Any, spec: Mapping[str, Any], *, onde: str
) -> list[str]:
    if isinstance(bruto, str):
        itens_brutos = [bruto]
    elif isinstance(bruto, (list, tuple)):
        itens_brutos = list(bruto)
    else:
        raise _ErroBalde(
            saida=2,
            codigo="campo-fora-do-schema",
            onde=onde,
            recebido=f"{campo}={bruto!r}",
            regra=f"campo {campo!r} exige lista de chaves de ficha",
            cura=f"Informe uma chave por opção --dado {campo}=<chave>.",
            proximo=f"{onde} --help",
        )
    min_itens = int(spec.get("min_itens", 0))
    max_itens = int(spec.get("max_itens", 64))
    padrao = spec.get("padrao")
    deduplicar = bool(spec.get("deduplicar", True))
    if len(itens_brutos) == 1 and not str(itens_brutos[0]).strip():
        if min_itens == 0:
            return []
        raise _ErroBalde(
            saida=2,
            codigo="campo-fora-do-schema",
            onde=onde,
            recebido=f"{campo}=",
            regra=f"campo {campo!r} exige ao menos {min_itens} item(ns) e não aceita lista vazia",
            cura=f"Informe ao menos {min_itens} chave(s) em --dado {campo}=<chave> ou use --limpar {campo} para remover.",
            proximo=f"{onde} --help",
        )
    itens_norm: list[str] = []
    vistos: set[str] = set()
    for item in itens_brutos:
        txt = str(item).strip()
        if not txt:
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=f"{campo}=(vazio)",
                regra=f"campo {campo!r} não aceita item vazio",
                cura=f"Informe chaves não vazias em --dado {campo}=<chave>.",
                proximo=f"{onde} --help",
            )
        if not _RE_CHAVE_FICHA.fullmatch(txt):
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=f"{campo}={txt}",
                regra=f"chave de ficha fora da sintaxe canônica em {campo!r}",
                cura=f"Corrija a chave em --dado {campo}=<chave>: ela aceita só minúsculas sem acento, dígitos e os sinais _ . : / -.",
                proximo=f"{onde} --help",
            )
        if padrao is not None and not re.fullmatch(str(padrao), txt):
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=f"{campo}={txt}",
                regra=f"item de {campo!r} deve seguir o padrão {padrao!r}",
                cura=f"Corrija a chave em --dado {campo}=<chave> para o padrão {padrao}.",
                proximo=f"{onde} --help",
            )
        if deduplicar:
            if txt in vistos:
                continue
            vistos.add(txt)
        itens_norm.append(txt)
    if len(itens_norm) < min_itens:
        raise _ErroBalde(
            saida=2,
            codigo="campo-fora-do-schema",
            onde=onde,
            recebido=f"{campo} ({len(itens_norm)} item(ns))",
            regra=f"campo {campo!r} exige ao menos {min_itens} item(ns)",
            cura=f"Informe ao menos {min_itens} chave(s) com --dado {campo}=<chave>.",
            proximo=f"{onde} --help",
        )
    if len(itens_norm) > max_itens:
        raise _ErroBalde(
            saida=2,
            codigo="campo-fora-do-schema",
            onde=onde,
            recebido=f"{campo} ({len(itens_norm)} item(ns))",
            regra=f"campo {campo!r} aceita no máximo {max_itens} item(ns)",
            cura=f"Reduza a quantidade de chaves em --dado {campo}=<chave> para até {max_itens}.",
            proximo=f"{onde} --help",
        )
    return itens_norm


def _validar_campo_escalar(
    campo: str, bruto: Any, spec: Mapping[str, Any], *, onde: str
) -> str:
    if isinstance(bruto, (list, tuple)):
        if len(bruto) > 1:
            raise _ErroBalde(
                saida=2,
                codigo="forma-invalida",
                onde=onde,
                recebido=f"{campo} ({len(bruto)} valores)",
                regra=f"campo {campo!r} não é lista de textos e aceita apenas um valor",
                cura=f"Informe --dado {campo}=<valor> uma única vez.",
                proximo=f"{onde} --help",
            )
        valor = str(bruto[0]) if bruto else ""
    else:
        valor = str(bruto)
    if not valor.strip():
        raise _ErroBalde(
            saida=2,
            codigo="campo-fora-do-schema",
            onde=onde,
            recebido=f"{campo}=",
            regra=f"campo {campo!r} não aceita valor vazio",
            cura=f"Informe um valor não vazio em --dado {campo}=<valor> ou use --limpar {campo} para remover campo opcional.",
            proximo=f"{onde} --help",
        )
    tipo = spec.get("tipo")
    if tipo == "enum":
        valores = spec.get("valores") or []
        if valor not in valores:
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=f"{campo}={valor}",
                regra=f"campo {campo!r} aceita apenas {valores}",
                cura=f"Corrija o campo {campo!r} para um de: {', '.join(str(v) for v in valores)}.",
                proximo=f"{onde} --help",
            )
    elif tipo == "data" and not _RE_DATA_ISO.fullmatch(valor):
        raise _ErroBalde(
            saida=2,
            codigo="campo-fora-do-schema",
            onde=onde,
            recebido=f"{campo}={valor}",
            regra=f"campo {campo!r} exige data no formato AAAA-MM-DD",
            cura=f"Informe {campo!r} no formato AAAA-MM-DD.",
            proximo=f"{onde} --help",
        )
    elif tipo == "texto":
        max_len = spec.get("max")
        if max_len is not None and len(valor) > int(max_len):
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=f"{campo}={valor[:60]}",
                regra=f"campo {campo!r} aceita no máximo {int(max_len)} caracteres",
                cura=f"Reduza o valor de --dado {campo}=<valor> para até {int(max_len)} caracteres.",
                proximo=f"{onde} --help",
            )
        padrao = spec.get("padrao")
        if padrao is not None and not re.fullmatch(str(padrao), valor):
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=f"{campo}={valor}",
                regra=f"campo {campo!r} deve seguir o padrão {padrao!r}",
                cura=f"Corrija --dado {campo}=<valor> para o padrão {padrao}.",
                proximo=f"{onde} --help",
            )
    elif tipo == "chave_ficha":
        if not _RE_CHAVE_FICHA.fullmatch(valor):
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=f"{campo}={valor}",
                regra=f"chave de ficha fora da sintaxe canônica em {campo!r}",
                cura=f"Corrija a chave em --dado {campo}=<chave>: ela aceita só minúsculas sem acento, dígitos e os sinais _ . : / -.",
                proximo=f"{onde} --help",
            )
        padrao = spec.get("padrao")
        if padrao is not None and not re.fullmatch(str(padrao), valor):
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=f"{campo}={valor}",
                regra=f"campo {campo!r} deve seguir o padrão {padrao!r}",
                cura=f"Corrija --dado {campo}=<chave> para o padrão {padrao}.",
                proximo=f"{onde} --help",
            )
    return valor


def _validar_dados_contra_schema(
    dados: Mapping[str, Any],
    schema: Mapping[str, Any],
    *,
    parcial: bool,
    onde: str,
) -> dict[str, Any]:
    bloco = schema.get("dados") if isinstance(schema.get("dados"), Mapping) else {}
    obrig = bloco.get("obrigatorios") if isinstance(bloco.get("obrigatorios"), Mapping) else {}
    opc = bloco.get("opcionais") if isinstance(bloco.get("opcionais"), Mapping) else {}
    aceitos = set(obrig) | set(opc)
    for campo in dados:
        if campo not in aceitos:
            esperados = ", ".join(sorted(aceitos)) or "(nenhum)"
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=campo,
                regra=f"2026.4898.r5 · campo {campo!r} não pertence ao schema do balde {schema.get('balde')!r}",
                cura=f"Remova o campo divergente {campo!r}; campos aceitos: {esperados}.",
                proximo=f"fila listar balde {schema.get('balde')}",
            )
    if not parcial:
        faltantes = [c for c in obrig if c not in dados]
        if faltantes:
            raise _ErroBalde(
                saida=2,
                codigo="campo-obrigatorio-ausente",
                onde=onde,
                recebido=", ".join(faltantes),
                regra=f"2026.4898.r5 · campos obrigatórios ausentes no balde {schema.get('balde')!r}: {', '.join(faltantes)}",
                cura=f"Informe --dado {faltantes[0]}=<valor> para os campos obrigatórios: {', '.join(faltantes)}.",
                proximo=f"{onde} --help",
                fatos={"faltam": faltantes},
            )
    saida: dict[str, Any] = {}
    for campo, valor in dados.items():
        spec = obrig.get(campo) or opc.get(campo) or {}
        if isinstance(spec, Mapping) and spec.get("tipo") == "lista_texto":
            saida[campo] = _validar_campo_lista_texto(campo, valor, spec, onde=onde)
        elif isinstance(spec, Mapping) and spec.get("tipo") == "lista_chave_ficha":
            saida[campo] = _validar_campo_lista_chave_ficha(campo, valor, spec, onde=onde)
        elif isinstance(spec, Mapping):
            saida[campo] = _validar_campo_escalar(campo, valor, spec, onde=onde)
        else:
            saida[campo] = _validar_campo_escalar(campo, valor, {}, onde=onde)
    return saida


def _validar_data_medido(valor: str | None, onde: str) -> str:
    s = (valor or "").strip()
    if not s or not _RE_DATA_ISO.fullmatch(s):
        raise _ErroBalde(
            saida=2,
            codigo="forma-invalida",
            onde=onde,
            recebido=s or "(ausente)",
            regra="--medido-em exige data no formato AAAA-MM-DD",
            cura="Informe --medido-em AAAA-MM-DD (ex.: 2026-12-10).",
            proximo=f"{onde} --help",
        )
    return s


def _gerar_chave_item(
    schema: Mapping[str, Any], destino: DestinoResolvido, *, token: str | None, onde: str
) -> str:
    slug = str(schema.get("balde") or "").strip()
    url = f"{destino.endereco_http}{destino.rota_escrita}/proxima-chave"
    resp = _requisicao_json("POST", url, onde=onde, alvo=slug, token=token)
    chave = str(resp.get("chave") or "").strip()
    if not chave:
        raise _ErroBalde(
            saida=3,
            codigo="resposta-invalida",
            onde=onde,
            recebido=url,
            regra="2026.4975.r6 · rota proxima-chave deve devolver o campo chave preenchido",
            cura=f"Resposta sem campo chave ao alocar chave em {url}.",
            proximo="ops listar instancia",
        )
    return chave


def _instante_do_evento(schema: Mapping[str, Any], payload: Mapping[str, Any]) -> datetime:
    """Na admissão, a data em que o fato aconteceu, quando o contrato a declara e o item a traz; senão, agora."""
    campo = schema.get("instante_do_fato")
    valor = (payload.get("dados") or {}).get(campo) if campo and payload["ato"] == "admitir" else None
    if not valor:
        return datetime.now(timezone.utc)
    try:
        instante = datetime.fromisoformat(valor)
        if instante.tzinfo is not None:
            return instante.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    onde = "fila enviar balde"
    raise _ErroBalde(
        saida=2,
        codigo="campo-fora-do-schema",
        onde=onde,
        recebido=f"{campo}={valor}",
        regra=f"campo {campo!r} traz o instante do fato, com data que existe e fuso",
        cura=f"Corrija --dado {campo}=<valor> para uma data e hora válidas com fuso (ex.: 2025-07-14T09:30:00-03:00).",
        proximo=f"{onde} --help",
    )


def _montar_envelope(
    *,
    schema: Mapping[str, Any],
    tipo: str,
    classe: str,
    item_chave: str,
    ato: str,
    quem: str,
    correlacao: str,
    superficie: str | None,
    payload: dict[str, Any],
    etiquetas: list[str],
    apoios: list[str],
    causa: str | None,
) -> dict[str, Any]:
    ts_iso, evento_id = _ts_e_uuid_v7(_instante_do_evento(schema, payload))
    slug = str(schema["balde"])
    molde_sobre = str((schema.get("identidade_item") or {}).get("chave_sobre") or f"balde:{slug}:{{chave}}")
    sobre = molde_sobre.format(chave=item_chave)
    evento: dict[str, Any] = {
        "evento_id": evento_id,
        "ts": ts_iso,
        "tipo": tipo,
        "classe": classe,
        "schema_v": int(schema.get("schema_v") or 1),
        "origem": f"balde:{slug}:{ato}:{item_chave}:{evento_id}",
        "quem": quem,
        "sobre": sobre,
        "correlacao": correlacao,
        "payload": payload,
        "etiquetas": list(dict.fromkeys(e.strip() for e in etiquetas if e.strip())),
        "apoios": list(dict.fromkeys(a.strip() for a in apoios if a.strip())),
    }
    if superficie:
        evento["superficie"] = superficie
    if causa:
        evento["causa"] = causa.strip()
    return evento


def _validar_causa_uuid(causa: str | None, onde: str) -> str | None:
    if causa is None or not causa.strip():
        return None
    bruto = causa.strip()
    try:
        return str(uuid.UUID(bruto))
    except ValueError:
        raise _ErroBalde(
            saida=2,
            codigo="forma-invalida",
            onde=onde,
            recebido=f"--causa {bruto}",
            regra="--causa recebe o identificador UUID do evento que causou a operação",
            cura="Informe um UUID válido de evento em --causa ou omita a opção.",
            proximo=f"{onde} --help",
        ) from None


def _extrair_eixos_schema(schema: Mapping[str, Any]) -> list[str]:
    dados = schema.get("dados") if isinstance(schema.get("dados"), Mapping) else {}
    campos: dict[str, Any] = {
        **(dados.get("obrigatorios") if isinstance(dados.get("obrigatorios"), Mapping) else {}),
        **(dados.get("opcionais") if isinstance(dados.get("opcionais"), Mapping) else {}),
    }
    return [
        nome
        for nome, spec in campos.items()
        if isinstance(spec, Mapping) and bool(spec.get("eixo"))
    ]


def _balde_listar_esquemas(args: argparse.Namespace, onde: str) -> int:
    if args.slug or args.filtros:
        raise _ErroBalde(
            saida=2,
            codigo="combinacao-invalida",
            onde=onde,
            recebido=args.slug or ", ".join(args.filtros),
            regra="opção --esquemas lista todos os schemas declarados sem slug nem filtro",
            cura="Chame fila listar balde --esquemas [--json] sem informar slug nem --filtro.",
            proximo=f"{onde} --help",
        )
    schemas = _buscar_schemas_baldes(onde)
    if args.como_json:
        _escrever_json({"total": len(schemas), "baldes": schemas})
    elif not schemas:
        _escrever("nenhum balde declarado")
    else:
        for sc in schemas:
            eixos = _extrair_eixos_schema(sc)
            eixos_txt = ", ".join(eixos) if eixos else "sem eixos"
            _escrever(
                f"{sc.get('balde') or ''} · {sc.get('nome') or ''} · "
                f"[{sc.get('status') or 'ativo'}] · eixos: {eixos_txt}"
            )
    return 0


def _balde_listar(argv: list[str]) -> int:
    parser = _ParserBalde(prog="fila listar balde", add_help=False)
    parser.add_argument("slug", nargs="?")
    parser.add_argument("--situacao", choices=list(SITUACOES_BALDE), default="abertas")
    parser.add_argument("--filtro", dest="filtros", action="append", default=[])
    parser.add_argument("--esquemas", action="store_true")
    parser.add_argument("--json", dest="como_json", action="store_true")
    parser.add_argument("--eu", dest="eu")
    parser.add_argument("--sessao-id", dest="sessao_id")
    args = _parsear(parser, "listar", argv)
    onde = "fila listar balde"

    if args.esquemas:
        return _balde_listar_esquemas(args, onde)

    if not args.slug:
        if args.filtros:
            raise _ErroBalde(
                saida=2,
                codigo="argumento-ausente",
                onde=onde,
                recebido=", ".join(args.filtros),
                regra="opção --filtro exige informar o slug do balde",
                cura="Informe o balde antes dos filtros: fila listar balde <slug> --filtro campo=valor.",
                proximo=f"{onde} --help",
            )
        schemas = _buscar_schemas_baldes(onde)
        resumo: list[dict[str, Any]] = []
        for sc in schemas:
            slug = str(sc.get("balde") or "")
            dest = resolver_destino(sc, onde=onde)
            url_l = f"{dest.endereco_http}{dest.rota_leitura}?situacao=abertas"
            leitura = _requisicao_json("GET", url_l, onde=onde, alvo=slug)
            resumo.append(
                {
                    "balde": slug,
                    "nome": sc.get("nome") or slug,
                    "status": sc.get("status") or "ativo",
                    "schema_v": sc.get("schema_v") or 1,
                    "abertas": int(leitura.get("abertas") or 0),
                    "saidas": int(leitura.get("saidas") or 0),
                    "total": int(leitura.get("total") or 0),
                    "substrato": dest.substrato,
                    "servico": dest.servico,
                }
            )
        if args.como_json:
            _escrever_json({"total": len(resumo), "baldes": resumo})
        elif not resumo:
            _escrever("nenhum balde declarado")
        else:
            for r in resumo:
                _escrever(
                    f"{r['balde']} · {r['nome']} · {r['abertas']} aberta(s) · {r['saidas']} saída(s) · "
                    f"[{r['status']}] ({r['substrato']})"
                )
        return 0

    schema = _buscar_schema_balde(args.slug, onde)
    dest = resolver_destino(schema, onde=onde)
    bloco_dados = schema.get("dados") if isinstance(schema.get("dados"), Mapping) else {}
    campos_schema = {
        **(bloco_dados.get("obrigatorios") if isinstance(bloco_dados.get("obrigatorios"), Mapping) else {}),
        **(bloco_dados.get("opcionais") if isinstance(bloco_dados.get("opcionais"), Mapping) else {}),
    }
    pares_qs: list[tuple[str, str]] = [("situacao", args.situacao)]
    for bruto in list(args.filtros or []):
        if "=" not in bruto:
            raise _ErroBalde(
                saida=2,
                codigo="forma-invalida",
                onde=onde,
                recebido=bruto,
                regra="opção --filtro exige o formato campo=valor",
                cura=f"Informe --filtro campo=valor (recebido {bruto!r}).",
                proximo=f"{onde} --help",
            )
        chave, valor = bruto.split("=", 1)
        campo = chave.strip()
        val = valor.strip()
        if not campo:
            raise _ErroBalde(
                saida=2,
                codigo="forma-invalida",
                onde=onde,
                recebido=bruto,
                regra="opção --filtro exige nome de campo não vazio",
                cura=f"Informe --filtro campo=valor (recebido {bruto!r}).",
                proximo=f"{onde} --help",
            )
        if campo not in campos_schema:
            aceitos_f = ", ".join(sorted(campos_schema)) or "(nenhum)"
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=bruto,
                regra=f"campo {campo!r} não pertence ao schema do balde {schema.get('balde')!r}",
                cura=f"Filtre por um dos campos aceitos: {aceitos_f}.",
                proximo=f"fila listar balde {schema.get('balde')}",
            )
        if not val:
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=bruto,
                regra=f"filtro para {campo!r} não aceita valor vazio",
                cura=f"Informe --filtro {campo}=<valor> com valor não vazio.",
                proximo=f"{onde} --help",
            )
        spec_f = campos_schema[campo]
        if isinstance(spec_f, Mapping) and spec_f.get("tipo") == "enum":
            valores_f = spec_f.get("valores") or []
            if val not in valores_f:
                raise _ErroBalde(
                    saida=2,
                    codigo="campo-fora-do-schema",
                    onde=onde,
                    recebido=bruto,
                    regra=f"campo {campo!r} aceita apenas {valores_f}",
                    cura=f"Corrija --filtro {campo}=<valor> para um de: {', '.join(str(v) for v in valores_f)}.",
                    proximo=f"{onde} --help",
                )
        pares_qs.append((campo, val))
    qs = urllib.parse.urlencode(pares_qs)
    url_l = f"{dest.endereco_http}{dest.rota_leitura}?{qs}"
    leitura = _requisicao_json("GET", url_l, onde=onde, alvo=args.slug)
    if args.como_json:
        _escrever_json(leitura)
        return 0
    itens = leitura.get("itens") or []
    _escrever(
        f"balde {leitura.get('balde', args.slug)} · {leitura.get('abertas', 0)} aberta(s) · "
        f"{leitura.get('saidas', 0)} saída(s) · recorte: {args.situacao}"
    )
    if not itens:
        _escrever("(nenhum item)")
        return 0
    for it in itens:
        ch = it.get("chave") or it.get("sobre") or "-"
        est = it.get("estado") or "-"
        med = it.get("medido_em") or "-"
        txt = str(it.get("texto") or "").replace("\n", " ").strip()
        if len(txt) > 100:
            txt = txt[:97].rstrip() + "..."
        _escrever(f"  {ch} [{est}] ({med}) · {txt}")
    return 0


def _chave_inteira(dest: DestinoResolvido, slug: str, escrita: str, onde: str) -> str:
    """A chave inteira do item que o número curto aponta. Quem resolve é o serviço de eventos."""
    ch_q = urllib.parse.quote(escrita.strip(), safe="")
    item = _requisicao_json(
        "GET", f"{dest.endereco_http}{dest.rota_leitura}/{ch_q}", onde=onde, alvo=f"{slug} {escrita}"
    )
    return str(item.get("chave") or escrita.strip())


def _balde_ler(argv: list[str]) -> int:
    parser = _ParserBalde(prog="fila ler balde", add_help=False)
    parser.add_argument("slug")
    parser.add_argument("chave", nargs="?")
    parser.add_argument("--historico", action="store_true")
    parser.add_argument("--json", dest="como_json", action="store_true")
    parser.add_argument("--eu", dest="eu")
    parser.add_argument("--sessao-id", dest="sessao_id")
    args = _parsear(parser, "ler", argv)
    onde = "fila ler balde"
    if not (args.chave or "").strip():
        raise _ErroBalde(
            saida=2,
            codigo="argumento-ausente",
            onde=onde,
            recebido=args.slug,
            regra="fila ler balde exige <slug> e <chave> do item",
            cura=(
                f"Falta a chave do item em fila ler balde {args.slug} <chave>. "
                f"Para listar os itens abertos deste balde, use fila listar balde {args.slug}."
            ),
            proximo=f"fila listar balde {args.slug}",
        )

    schema = _buscar_schema_balde(args.slug, onde)
    dest = resolver_destino(schema, onde=onde)
    ch_q = urllib.parse.quote(args.chave.strip(), safe="")
    qs = "?historico=true" if args.historico else ""
    url = f"{dest.endereco_http}{dest.rota_leitura}/{ch_q}{qs}"
    item = _requisicao_json("GET", url, onde=onde, alvo=f"{args.slug} {args.chave}")
    if args.como_json:
        _escrever_json(item)
        return 0
    _escrever(f"{item.get('chave')} · balde {item.get('balde')} · estado: {item.get('estado')}")
    for rotulo, campo in (
        ("quem", "quem"),
        ("medido_em", "medido_em"),
        ("texto", "texto"),
        ("onde", "onde"),
        ("esperado", "esperado"),
        ("ancora", "ancora"),
    ):
        val = item.get(campo)
        if val:
            _escrever(f"  {rotulo}: {val}")
    dados = item.get("dados")
    if isinstance(dados, Mapping) and dados:
        _escrever("  dados:")
        for k, v in sorted(dados.items()):
            if isinstance(v, list):
                if not v:
                    _escrever(f"    {k}: (vazio)")
                elif len(v) == 1:
                    _escrever(f"    {k}: {v[0]}")
                else:
                    _escrever(f"    {k}:")
                    for elem in v:
                        _escrever(f"      - {elem}")
            else:
                _escrever(f"    {k}: {v}")
    if args.historico and isinstance(item.get("historico"), list):
        _escrever(f"  histórico ({len(item['historico'])} evento(s)):")
        for ev in item["historico"]:
            p = ev.get("payload") if isinstance(ev.get("payload"), Mapping) else {}
            ato_ev = p.get("ato") or ev.get("relacao") or ev.get("classe")
            vig = "vigente" if ev.get("vigente") else "revisto"
            _escrever(f"    - {ev.get('ts')} · {ato_ev} · {ev.get('quem')} · {ev.get('evento_id')} [{vig}]")
    return 0


def _balde_enviar(argv: list[str]) -> int:
    parser = _ParserBalde(prog="fila enviar balde", add_help=False)
    parser.add_argument("slug")
    parser.add_argument("texto_pos", nargs="?")
    parser.add_argument("--texto", dest="texto")
    parser.add_argument("--medido-em", dest="medido_em")
    parser.add_argument("--onde", dest="onde_fato")
    parser.add_argument("--esperado", dest="esperado")
    parser.add_argument("--chave", dest="chave")
    parser.add_argument("--dado", dest="dados", action="append", default=[])
    parser.add_argument("--etiqueta", dest="etiquetas", action="append", default=[])
    parser.add_argument("--apoio", dest="apoios", action="append", default=[])
    parser.add_argument("--causa", dest="causa")
    parser.add_argument("--json", dest="como_json", action="store_true")
    parser.add_argument("--eu", dest="eu")
    parser.add_argument("--sessao-id", dest="sessao_id")
    args = _parsear(parser, "enviar", argv)
    onde = "fila enviar balde"

    quem, correlacao, superficie = _resolver_autoria_sessao(args, onde)
    texto = (args.texto or args.texto_pos or "").strip()
    medido_bruto = (args.medido_em or "").strip()
    onde_fato = (args.onde_fato or "").strip()
    esperado = (args.esperado or "").strip()
    faltantes = [
        opt
        for opt, val in (
            ("--texto", texto),
            ("--medido-em", medido_bruto),
            ("--onde", onde_fato),
            ("--esperado", esperado),
        )
        if not val
    ]
    if faltantes:
        lista_falt = ", ".join(faltantes)
        raise _ErroBalde(
            saida=2,
            codigo="argumento-ausente",
            onde=onde,
            recebido=f"{args.slug} (faltam: {lista_falt})",
            regra=f"fila enviar balde exige {lista_falt}",
            cura=(
                f"Faltam opções obrigatórias em fila enviar balde {args.slug}: {lista_falt}. "
                f"Forma mínima: fila enviar balde {args.slug} \"<texto>\" "
                "--medido-em AAAA-MM-DD --onde \"<evidência>\" --esperado \"<esperado>\" "
                "(campos próprios do balde entram em --dado chave=valor)."
            ),
            proximo=f"{onde} --help",
        )
    medido_em = _validar_data_medido(medido_bruto, onde)
    causa_uuid = _validar_causa_uuid(args.causa, onde)
    slug_valido = _validar_slug(args.slug, onde)
    dados_brutos = _parsear_pares_dado(list(args.dados or []), onde)
    _exigir_campos_balde_sem_teste(
        slug_valido,
        {
            "texto": texto,
            "onde": onde_fato,
            "esperado": esperado,
            "dados": dados_brutos,
            "etiquetas": list(args.etiquetas or []),
            "apoios": list(args.apoios or []),
        },
        onde=onde,
    )

    schema = _buscar_schema_balde(slug_valido, onde)
    dest = resolver_destino(schema, onde=onde)
    token = resolver_token_escrita(dest, onde=onde)
    dados_validos = _validar_dados_contra_schema(dados_brutos, schema, parcial=False, onde=onde)

    item_chave = (args.chave or "").strip() or _gerar_chave_item(schema, dest, token=token, onde=onde)
    payload = {
        "ato": "admitir",
        "balde": schema["balde"],
        "chave": item_chave,
        "de": None,
        "para": "aberta",
        "texto": texto,
        "medido_em": medido_em,
        "onde": onde_fato,
        "esperado": esperado,
        "dados": dados_validos,
    }
    evento = _montar_envelope(
        schema=schema,
        tipo=TIPO_TRANSICAO_BALDE,
        classe="transicao",
        item_chave=item_chave,
        ato="admitir",
        quem=quem,
        correlacao=correlacao,
        superficie=superficie,
        payload=payload,
        etiquetas=list(args.etiquetas or []),
        apoios=list(args.apoios or []),
        causa=causa_uuid,
    )
    url = f"{dest.endereco_http}{dest.rota_escrita}"
    resp = _requisicao_json(
        "POST", url, onde=onde, alvo=f"{args.slug} {item_chave}", corpo={"eventos": [evento]}, token=token
    )
    # Na repetição, o recibo da admissão traz a chave e o evento do item que já existia.
    recibo = next((r for r in resp.get("itens") or [] if r.get("ato") == "admitir"), {})
    chave = recibo.get("chave") or item_chave
    if args.como_json:
        evento_id = recibo.get("evento_id") or evento["evento_id"]
        _escrever_json({"balde": schema["balde"], "chave": chave, "evento_id": evento_id, "resultado": resp})
    else:
        _escrever(chave)
    return 0


def _balde_trocar(argv: list[str]) -> int:
    parser = _ParserBalde(prog="fila trocar balde", add_help=False)
    parser.add_argument("slug")
    parser.add_argument("chave")
    parser.add_argument("--medido-em", dest="medido_em")
    parser.add_argument("--onde", dest="onde_fato")
    parser.add_argument("--dado", dest="dados", action="append", default=[])
    parser.add_argument("--limpar", dest="limpar", action="append", default=[])
    parser.add_argument("--etiqueta", dest="etiquetas", action="append", default=[])
    parser.add_argument("--apoio", dest="apoios", action="append", default=[])
    parser.add_argument("--causa", dest="causa")
    parser.add_argument("--json", dest="como_json", action="store_true")
    parser.add_argument("--eu", dest="eu")
    parser.add_argument("--sessao-id", dest="sessao_id")
    args = _parsear(parser, "trocar", argv)
    onde = "fila trocar balde"

    quem, correlacao, superficie = _resolver_autoria_sessao(args, onde)
    causa_uuid = _validar_causa_uuid(args.causa, onde)
    medido_bruto = (args.medido_em or "").strip()
    onde_fato = (args.onde_fato or "").strip()
    tem_medido = bool(medido_bruto)
    tem_onde = bool(onde_fato)
    if tem_medido != tem_onde:
        faltante = "--medido-em" if not tem_medido else "--onde"
        raise _ErroBalde(
            saida=2,
            codigo="argumento-ausente",
            onde=onde,
            recebido=f"{faltante} (ausente)",
            regra="fila trocar balde exige --medido-em e --onde juntos quando informa nova medição",
            cura="Informe --medido-em AAAA-MM-DD e --onde \"<evidência>\" juntos, ou omita ambos ao atualizar apenas --dado ou --limpar.",
            proximo=f"{onde} --help",
        )
    medido_em: str | None = _validar_data_medido(medido_bruto, onde) if tem_medido else None
    slug_valido = _validar_slug(args.slug, onde)
    dados_brutos = _parsear_pares_dado(list(args.dados or []), onde)
    limpar_campos: list[str] = []
    for item_limpar in list(args.limpar or []):
        c = item_limpar.strip()
        if not c:
            raise _ErroBalde(
                saida=2,
                codigo="forma-invalida",
                onde=onde,
                recebido="--limpar (vazio)",
                regra="opção --limpar exige nome de campo opcional não vazio",
                cura="Informe --limpar <campo> com o nome de um campo opcional do schema.",
                proximo=f"{onde} --help",
            )
        if c not in limpar_campos:
            limpar_campos.append(c)
    if not tem_medido and not dados_brutos and not limpar_campos:
        raise _ErroBalde(
            saida=2,
            codigo="argumento-ausente",
            onde=onde,
            recebido=f"{args.slug} {args.chave}",
            regra="fila trocar balde exige --medido-em e --onde, ou ao menos um --dado ou --limpar",
            cura="Informe nova medição (--medido-em e --onde) ou atualize campos com --dado chave=valor ou --limpar campo.",
            proximo=f"{onde} --help",
        )
    conflitos = sorted(set(dados_brutos) & set(limpar_campos))
    if conflitos:
        raise _ErroBalde(
            saida=2,
            codigo="combinacao-invalida",
            onde=onde,
            recebido=", ".join(conflitos),
            regra=f"não é permitido combinar --dado e --limpar para o mesmo campo: {', '.join(conflitos)}",
            cura=f"Use apenas --dado {conflitos[0]}=<valor> para substituir ou apenas --limpar {conflitos[0]} para remover.",
            proximo=f"{onde} --help",
        )
    campos_guarda: dict[str, Any] = {
        "dados": dados_brutos,
        "etiquetas": list(args.etiquetas or []),
        "apoios": list(args.apoios or []),
    }
    if onde_fato:
        campos_guarda["onde"] = onde_fato
    _exigir_campos_balde_sem_teste(slug_valido, campos_guarda, onde=onde)

    schema = _buscar_schema_balde(slug_valido, onde)
    dest = resolver_destino(schema, onde=onde)
    token = resolver_token_escrita(dest, onde=onde)
    bloco_dados = schema.get("dados") if isinstance(schema.get("dados"), Mapping) else {}
    obrig_schema = bloco_dados.get("obrigatorios") if isinstance(bloco_dados.get("obrigatorios"), Mapping) else {}
    opc_schema = bloco_dados.get("opcionais") if isinstance(bloco_dados.get("opcionais"), Mapping) else {}
    for campo in limpar_campos:
        if campo in obrig_schema:
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=f"--limpar {campo}",
                regra=f"campo obrigatório {campo!r} não pode ser limpo",
                cura=f"O campo {campo!r} é obrigatório no balde {schema.get('balde')!r}; atualize-o com --dado {campo}=<valor>.",
                proximo=f"fila listar balde {schema.get('balde')}",
            )
        if campo not in opc_schema:
            aceitos_opc = ", ".join(sorted(opc_schema)) or "(nenhum)"
            raise _ErroBalde(
                saida=2,
                codigo="campo-fora-do-schema",
                onde=onde,
                recebido=f"--limpar {campo}",
                regra=f"campo {campo!r} não pertence aos opcionais do balde {schema.get('balde')!r}",
                cura=f"Use --limpar apenas em campos opcionais aceitos: {aceitos_opc}.",
                proximo=f"fila listar balde {schema.get('balde')}",
            )
    dados_patch = _validar_dados_contra_schema(dados_brutos, schema, parcial=True, onde=onde)
    for campo in limpar_campos:
        dados_patch[campo] = None
    item_chave = _chave_inteira(dest, args.slug, args.chave, onde)
    payload: dict[str, Any] = {
        "ato": "remedir",
        "balde": schema["balde"],
        "chave": item_chave,
        "dados_patch": dados_patch,
    }
    if medido_em is not None:
        payload["medido_em"] = medido_em
        payload["onde"] = onde_fato
    evento = _montar_envelope(
        schema=schema,
        tipo=TIPO_PONTUAL_BALDE,
        classe="pontual",
        item_chave=item_chave,
        ato="remedir",
        quem=quem,
        correlacao=correlacao,
        superficie=superficie,
        payload=payload,
        etiquetas=list(args.etiquetas or []),
        apoios=list(args.apoios or []),
        causa=causa_uuid,
    )
    url = f"{dest.endereco_http}{dest.rota_escrita}"
    resp = _requisicao_json(
        "POST", url, onde=onde, alvo=f"{args.slug} {item_chave}", corpo={"eventos": [evento]}, token=token
    )
    if args.como_json:
        _escrever_json({"balde": schema["balde"], "chave": item_chave, "evento_id": evento["evento_id"], "resultado": resp})
    elif medido_em is not None:
        _escrever(f"{item_chave}: remedido ({medido_em})")
    else:
        campos_atu = ", ".join(sorted(dados_patch))
        _escrever(f"{item_chave}: atualizado ({campos_atu})")
    return 0


def _balde_tratar(argv: list[str]) -> int:
    parser = _ParserBalde(prog="fila tratar balde", add_help=False)
    parser.add_argument("slug")
    parser.add_argument("chave")
    parser.add_argument("--como", dest="como")
    parser.add_argument("--ancora", dest="ancora")
    parser.add_argument("--etiqueta", dest="etiquetas", action="append", default=[])
    parser.add_argument("--apoio", dest="apoios", action="append", default=[])
    parser.add_argument("--causa", dest="causa")
    parser.add_argument("--json", dest="como_json", action="store_true")
    parser.add_argument("--eu", dest="eu")
    parser.add_argument("--sessao-id", dest="sessao_id")
    args = _parsear(parser, "tratar", argv)
    onde = "fila tratar balde"

    quem, correlacao, superficie = _resolver_autoria_sessao(args, onde)
    como = (args.como or "").strip()
    ancora = (args.ancora or "").strip()
    if not como or not ancora:
        faltam = [c for c, v in (("--como", como), ("--ancora", ancora)) if not v]
        raise _ErroBalde(
            saida=2,
            codigo="argumento-ausente",
            onde=onde,
            recebido=", ".join(faltam),
            regra=f"fila tratar balde exige {', '.join(faltam)}",
            cura="Informe --como resolvida|englobada|cancelada e --ancora \"<âncora>\".",
            proximo=f"{onde} --help",
        )

    if como == "despachada":
        raise _ErroBalde(
            saida=2,
            codigo="campo-fora-do-schema",
            onde=onde,
            recebido=como,
            regra="2026.4975.r1 · fila tratar balde não aceita despachada no encerramento manual",
            cura="Use --como resolvida, englobada ou cancelada; despachar exige criar card de lote pela API do rastreador.",
            proximo=f"{onde} --help",
        )
    if como not in JEITOS_ENCERRAMENTO_MANUAL:
        aceitos_man = ", ".join(JEITOS_ENCERRAMENTO_MANUAL)
        raise _ErroBalde(
            saida=2,
            codigo="campo-fora-do-schema",
            onde=onde,
            recebido=como,
            regra=f"2026.4975.r1 · fila tratar balde aceita apenas os jeitos de saída manuais: {aceitos_man}",
            cura=f"Use --como com um dos jeitos aceitos: {aceitos_man}.",
            proximo=f"{onde} --help",
        )

    schema = _buscar_schema_balde(args.slug, onde)
    jeitos = ((schema.get("ciclo") or {}).get("jeitos_de_saida")) or {}
    if isinstance(jeitos, Mapping) and como not in jeitos:
        aceitos = ", ".join(sorted(j for j in jeitos if j in JEITOS_ENCERRAMENTO_MANUAL))
        raise _ErroBalde(
            saida=2,
            codigo="campo-fora-do-schema",
            onde=onde,
            recebido=como,
            regra=f"jeito de saída {como!r} não declarado no ciclo do balde {schema.get('balde')!r}",
            cura=f"Use um jeito de saída manual aceito pelo schema: {aceitos}.",
            proximo=f"{onde} --help",
        )
    dest = resolver_destino(schema, onde=onde)
    token = resolver_token_escrita(dest, onde=onde)
    item_chave = args.chave.strip()
    # #5069: item já encerrado (inclusive despachado) aceita nova saída; `de` declara o estado vigente.
    ch_q = urllib.parse.quote(item_chave, safe="")
    vigente = _requisicao_json(
        "GET", f"{dest.endereco_http}{dest.rota_leitura}/{ch_q}", onde=onde, alvo=f"{args.slug} {item_chave}"
    )
    de_estado = (vigente.get("estado") if isinstance(vigente, Mapping) else None) or "aberta"
    item_chave = str(vigente.get("chave") or item_chave) if isinstance(vigente, Mapping) else item_chave
    payload = {
        "ato": "encerrar",
        "balde": schema["balde"],
        "chave": item_chave,
        "de": de_estado,
        "para": como,
        "ancora": ancora,
    }
    evento = _montar_envelope(
        schema=schema,
        tipo=TIPO_TRANSICAO_BALDE,
        classe="transicao",
        item_chave=item_chave,
        ato="encerrar",
        quem=quem,
        correlacao=correlacao,
        superficie=superficie,
        payload=payload,
        etiquetas=list(args.etiquetas or []),
        apoios=list(args.apoios or []),
        causa=_validar_causa_uuid(args.causa, onde),
    )
    url = f"{dest.endereco_http}{dest.rota_escrita}"
    resp = _requisicao_json(
        "POST", url, onde=onde, alvo=f"{args.slug} {item_chave}", corpo={"eventos": [evento]}, token=token
    )
    if args.como_json:
        _escrever_json(
            {"balde": schema["balde"], "chave": item_chave, "desfecho": como, "ancora": ancora, "evento_id": evento["evento_id"], "resultado": resp}
        )
    else:
        _escrever(f"{item_chave}: {como} ({ancora})")
    return 0


_DESPACHO_BALDE = {
    "listar": _balde_listar,
    "ler": _balde_ler,
    "enviar": _balde_enviar,
    "trocar": _balde_trocar,
    "tratar": _balde_tratar,
}


def executar_forma_balde(forma: str, argv: list[str]) -> int:
    """Despacha `listar`, `ler`, `enviar`, `trocar` e `tratar` sobre a classe `balde`."""
    tratador = _DESPACHO_BALDE.get(forma)
    if tratador is None:
        return _recusar(
            _ErroBalde(
                saida=2,
                codigo="valor-fora-da-lista",
                onde=f"fila {forma} balde",
                recebido=forma,
                fatos={"campo": "ato", "valor": forma, "validos": list(FORMAS_BALDE)},
                proximo="fila listar balde --help",
            ),
            ato=forma,
        )
    try:
        return tratador(argv)
    except _ErroBalde as exc:
        return _recusar(exc, ato=forma)
