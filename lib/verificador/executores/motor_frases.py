"""Transporte e formatação do pedido de laudo (`casa verificar ... --laudo`) ao motor de frases.

O cliente chama `POST /laudo` no loopback do serviço `servico:olaria:motor-frases`
(`http://127.0.0.1:8104` por padrão, sobrescritível por `MOTOR_FRASES_URL`), sem enviar
`OLARIA_CHAVE` nem credenciais de banco (trava de isolamento da story #5208).
O juiz por modelo fica desligado por padrão (`com_juiz=False`) e só é acionado quando
pedido explicitamente (`--juiz`).
"""
from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cliente_io.leitor import sanitizar_recebido
from cliente_io.recusa import Recusa

from ..agregador import TETO_SAIDA_BYTES
from ..tipos import AmbienteVerificacao, PedidoVerificacao

URL_PADRAO = "http://127.0.0.1:8104"
TETO_MOTOR_S = 45.0
_FOLGA_PORTA_S = 4.0
_REGRA_LAUDO = "verbo:casa#o-que-trava"
_TAM_PAR_RESPOSTA = 2
_HTTP_OK = 200
_HTTP_BAD_REQUEST = 400
_HTTP_UNPROCESSABLE = 422
_HTTP_SERVER_ERROR = 500
_HTTP_UNAVAILABLE = 503
_TETO_ERRO_BRUTO = 300
_MIN_PRAZO_S = 1.0
_FOLGA_TIMEOUT_S = 5.0


class MotorFrasesSemResposta(Exception):
    """O motor de frases não pôde ser chamado: conexão recusada, prazo estourado ou falha HTTP."""


@dataclass(frozen=True, slots=True)
class TransporteMotorFrases:
    """Endereço e sujeito de um pedido de laudo ao motor de frases (sem chave da Olaria)."""

    url: str
    sujeito: str = ""

    @classmethod
    def do_ambiente(cls, env: Mapping[str, str] | None = None) -> TransporteMotorFrases:
        fonte = os.environ if env is None else env
        url = (fonte.get("MOTOR_FRASES_URL") or URL_PADRAO).strip() or URL_PADRAO
        return cls(url=url.rstrip("/"), sujeito=(fonte.get("PF_SUJEITO") or "").strip())

    def pedir_laudo(
        self,
        alvos: Sequence[str],
        *,
        prazo_s: float,
        pedido: str | None = None,
        com_juiz: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        """Envia `POST /laudo` sem chave de serviço da Olaria e devolve `(status, corpo)`."""
        prazo_pedido = max(_MIN_PRAZO_S, min(float(prazo_s), TETO_MOTOR_S - _FOLGA_PORTA_S))
        corpo_req: dict[str, Any] = {
            "alvos": list(alvos),
            "prazo_s": prazo_pedido,
            "com_juiz": bool(com_juiz),
        }
        if pedido:
            corpo_req["pedido"] = pedido
        dados = json.dumps(corpo_req, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.url + "/laudo", data=dados, method="POST")
        req.add_header("Content-Type", "application/json; charset=utf-8")
        req.add_header("User-Agent", "casa-verificar")
        if self.sujeito:
            req.add_header("X-Motor-Sujeito", self.sujeito)
        timeout = max(_FOLGA_TIMEOUT_S, prazo_pedido + _FOLGA_TIMEOUT_S)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                bruto, status = resp.read(), resp.status
        except urllib.error.HTTPError as erro:
            bruto, status = erro.read(), erro.code
        except urllib.error.URLError as erro:
            raise MotorFrasesSemResposta(f"sem conexão: {erro.reason}") from erro
        except (TimeoutError, http.client.HTTPException, OSError) as erro:
            detalhe = f"{type(erro).__name__}: {erro}".rstrip(": ")
            raise MotorFrasesSemResposta(f"sem resposta: {detalhe}") from erro
        return status, _decodificar_corpo(bruto)


def _decodificar_corpo(bruto: bytes) -> dict[str, Any]:
    try:
        corpo = json.loads(bruto or b"{}")
    except ValueError:
        return {"erro": bruto[:_TETO_ERRO_BRUTO].decode("utf-8", "replace")}
    return corpo if isinstance(corpo, dict) else {"erro": str(corpo)[:_TETO_ERRO_BRUTO]}


def _invocar_executor_injetado(
    executor: Any,
    alvos: tuple[str, ...],
    *,
    prazo_s: float,
    pedido: str | None,
    com_juiz: bool,
) -> Any:
    kwargs: dict[str, Any] = {"prazo_s": prazo_s}
    if pedido is not None:
        kwargs["pedido"] = pedido
    if com_juiz:
        kwargs["com_juiz"] = True
    try:
        return executor(alvos, **kwargs)
    except TypeError:
        if "com_juiz" in kwargs:
            kwargs.pop("com_juiz")
            try:
                return executor(alvos, **kwargs)
            except TypeError:
                pass
        if "pedido" in kwargs:
            kwargs.pop("pedido")
            return executor(alvos, **kwargs)
        raise


def _consultar_motor(
    alvos: Sequence[str],
    ambiente: AmbienteVerificacao,
    *,
    prazo_s: float,
    pedido: str | None = None,
    com_juiz: bool = False,
    env: Mapping[str, str] | None = None,
) -> tuple[int, Mapping[str, Any]]:
    if prazo_s <= 0:
        raise Recusa(
            5,
            "tempo-esgotado",
            onde="motor-frases",
            recebido=sanitizar_recebido(", ".join(alvos)),
            regra=_REGRA_LAUDO,
            cura="prazo esgotado antes de chamar o motor de frases",
            proximo="ops ler instancia stack:olaria",
        )
    if ambiente.executor_motor_frases is not None:
        try:
            bruto = _invocar_executor_injetado(
                ambiente.executor_motor_frases,
                tuple(alvos),
                prazo_s=prazo_s,
                pedido=pedido,
                com_juiz=com_juiz,
            )
        except Recusa:
            raise
        except MotorFrasesSemResposta as exc:
            raise _recusa_motor_indisponivel(alvos, str(exc)) from exc
        except (OSError, TimeoutError) as exc:
            raise _recusa_motor_indisponivel(alvos, str(exc)) from exc
        if isinstance(bruto, tuple) and len(bruto) == _TAM_PAR_RESPOSTA:
            status, corpo = bruto
            return int(status), corpo if isinstance(corpo, Mapping) else {}
        status = int(getattr(bruto, "status", _HTTP_UNAVAILABLE))
        corpo = getattr(bruto, "corpo", {})
        return status, corpo if isinstance(corpo, Mapping) else {}

    transporte = TransporteMotorFrases.do_ambiente(env)
    try:
        status, corpo = transporte.pedir_laudo(alvos, prazo_s=prazo_s, pedido=pedido, com_juiz=com_juiz)
    except MotorFrasesSemResposta as exc:
        raise _recusa_motor_indisponivel(alvos, str(exc)) from exc
    return int(status), corpo


def _recusa_motor_indisponivel(
    alvos: Sequence[str],
    detalhe: str,
    *,
    codigo: str = "dependencia-sem-resposta",
    onde: str = "motor-frases",
) -> Recusa:
    return Recusa(
        3,
        codigo or "dependencia-sem-resposta",
        onde=onde or "motor-frases",
        recebido=sanitizar_recebido(", ".join(alvos)),
        regra=_REGRA_LAUDO,
        cura=f"sem laudo: {detalhe}",
        proximo="ops ler instancia stack:olaria",
    )


def executar_laudo_motor_frases(
    pedido: PedidoVerificacao,
    ambiente: AmbienteVerificacao,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Solicita o laudo ao motor de frases e traduz recusas para o contrato de saídas do verbo."""
    alvos = pedido.alvos or ((pedido.alvo,) if pedido.alvo else ())
    status, corpo = _consultar_motor(
        alvos,
        ambiente,
        prazo_s=pedido.prazo_s,
        pedido=pedido.pedido_laudo,
        com_juiz=pedido.com_juiz,
        env=env,
    )
    estado = str(corpo.get("estado") or "").strip()

    if status == _HTTP_BAD_REQUEST:
        erro_msg = str(corpo.get("erro") or "pedido inválido no motor de frases").strip()
        raise Recusa(
            2,
            "forma-invalida",
            onde="motor-frases",
            recebido=sanitizar_recebido(", ".join(alvos)),
            regra=_REGRA_LAUDO,
            cura=erro_msg,
            proximo="casa verificar capacidade:ontologia --laudo",
        )

    if status == _HTTP_UNPROCESSABLE or estado == "alvo-invalido":
        if str(corpo.get("codigo") or "").strip() == "pedido-com-conteudo-diferente":
            raise Recusa(
                2,
                "forma-invalida",
                onde="pedido",
                recebido=sanitizar_recebido(pedido.pedido_laudo or ""),
                regra=_REGRA_LAUDO,
                cura=str(corpo.get("erro") or "o identificador de --pedido já foi usado com outros alvos").strip(),
                proximo="casa verificar capacidade:ontologia --laudo",
            )
        erros = corpo.get("erros")
        err0 = erros[0] if isinstance(erros, list) and erros and isinstance(erros[0], Mapping) else {}
        cod = str(err0.get("codigo") or "alvo-inexistente").strip()
        receb = str(err0.get("recebido") or ", ".join(alvos)).strip()
        prox = str(err0.get("proximo") or "busca listar shape").strip()
        cura = str(
            err0.get("cura")
            or err0.get("regra")
            or f"o alvo '{receb}' não existe no fichário ({cod})"
        ).strip()
        raise Recusa(
            1,
            "alvo-inexistente",
            onde="alvo",
            recebido=sanitizar_recebido(receb),
            regra=_REGRA_LAUDO,
            cura=cura,
            proximo=prox,
        )

    if status == _HTTP_UNAVAILABLE or status >= _HTTP_SERVER_ERROR or estado == "sem-laudo":
        causa = str(corpo.get("causa") or corpo.get("erro") or f"HTTP {status}").strip()
        onde = str(corpo.get("onde") or "motor-frases").strip()
        codigo = str(corpo.get("codigo") or "dependencia-sem-resposta").strip()
        raise _recusa_motor_indisponivel(alvos, causa, codigo=codigo, onde=onde)

    if status != _HTTP_OK:
        raise _recusa_motor_indisponivel(alvos, f"resposta inesperada do motor de frases (HTTP {status})")

    return dict(corpo)


def _bytes_utf8(texto: str) -> int:
    return len(texto.encode("utf-8"))


def _recortar_utf8(texto: str, limite: int) -> str:
    if limite <= 0:
        return ""
    bruto = texto.encode("utf-8")
    if len(bruto) <= limite:
        return texto
    return bruto[:limite].decode("utf-8", errors="ignore")


def _lista_str(valor: object) -> list[str]:
    if not isinstance(valor, list):
        return []
    return [str(x) for x in valor if str(x)]


_LIMITE_CHAVES_INLINE = 40


def _formatar_chaves_inline(itens: Sequence[str], *, limite: int = _LIMITE_CHAVES_INLINE) -> str:
    if not itens:
        return "(nenhuma)"
    if len(itens) <= limite:
        return ", ".join(itens)
    faltam = len(itens) - limite
    return f"{', '.join(itens[:limite])}, ... (+{faltam} chave(s))"


def _formatar_lista_chaves(rotulo: str, itens: Sequence[str], *, indent: str = "  ") -> list[str]:
    if not itens:
        return []
    return [f"{indent}{rotulo} ({len(itens)}): {_formatar_chaves_inline(itens)}"]


def _formatar_bloco_maquina(laudo: Mapping[str, Any]) -> list[str]:
    maq = laudo.get("conferido_pela_maquina")
    maq_map = maq if isinstance(maq, Mapping) else {}
    quesitos = _lista_str(maq_map.get("quesitos"))
    pecas = _lista_str(maq_map.get("pecas"))
    classes = _lista_str(maq_map.get("classes"))
    dics = _lista_str(maq_map.get("dicionarios"))
    tls = _lista_str(maq_map.get("tipos_de_ligacao"))
    fichas = _lista_str(maq_map.get("fichas"))

    q_txt = ", ".join(quesitos) if quesitos else "nenhum"
    linhas = [f"Conferido pela máquina ({len(pecas)} peças; quesitos: {q_txt}):"]
    linhas.extend(_formatar_lista_chaves("classes", classes))
    linhas.extend(_formatar_lista_chaves("dicionários", dics))
    linhas.extend(_formatar_lista_chaves("tipos de ligação", tls))
    linhas.extend(_formatar_lista_chaves("fichas", fichas))
    if not (classes or dics or tls or fichas):
        linhas.append("  (nenhuma peça)")
    return linhas


def _formatar_bloco_juiz(laudo: Mapping[str, Any]) -> list[str]:
    juiz = laudo.get("julgado_pelo_juiz")
    juiz_map = juiz if isinstance(juiz, Mapping) else {}
    pecas = _lista_str(juiz_map.get("pecas"))
    causa = str(juiz_map.get("causa") or "").strip()
    if juiz_map.get("acionado") is False:
        detalhe = causa or "juiz não acionado (padrão; use --juiz para acionar)"
        return ["Julgado pelo juiz (não acionado):", f"  {detalhe}"]
    julgamentos = juiz_map.get("julgamentos")
    linhas = [f"Julgado pelo juiz ({len(pecas)} peças):"]
    if not pecas:
        motivo = f" — causa: {causa}" if causa else ""
        linhas.append(f"  nenhuma peça julgada{motivo}")
        return linhas
    if isinstance(julgamentos, list) and julgamentos:
        for jg in julgamentos:
            if isinstance(jg, Mapping):
                nome = str(jg.get("julgamento") or jg.get("nome") or "julgamento")
                chaves = _lista_str(jg.get("pecas") or jg.get("chaves"))
                linhas.append(f"  {nome} ({len(chaves)}): {', '.join(chaves)}")
    else:
        linhas.append(f"  peças: {', '.join(pecas)}")
    return linhas


def _formatar_bloco_raciocinador(laudo: Mapping[str, Any]) -> list[str]:
    rac = laudo.get("raciocinador")
    rac_map = rac if isinstance(rac, Mapping) else {}
    veredito = str(rac_map.get("veredito") or "nao-sei")
    dur = rac_map.get("duracao_s")
    dur_txt = f" ({dur}s)" if dur is not None else ""
    linhas = [
        f"Raciocinador (quesito 1.3 — toda classe do catálogo ainda pode ter instância?): {veredito}{dur_txt}"
    ]
    insat = _lista_str(rac_map.get("insatisfaziveis"))
    if insat:
        linhas.append(f"  classes insatisfazíveis ({len(insat)}): {', '.join(insat)}")
    motivo = str(rac_map.get("motivo") or "").strip()
    if motivo and veredito != "sim":
        linhas.append(f"  motivo: {motivo}")
    return linhas


def _formatar_pontos_em_aberto(laudo: Mapping[str, Any]) -> list[str]:
    brutos = laudo.get("pontos_em_aberto")
    if not isinstance(brutos, list):
        return []
    if not brutos:
        return ["Pontos em aberto para julgamento à mão (0): (nenhum)"]
    linhas = [f"Pontos em aberto para julgamento à mão ({len(brutos)} bloco(s)):"]
    for bloco in brutos:
        if not isinstance(bloco, Mapping):
            continue
        nome = str(bloco.get("julgamento") or "quesitos em aberto").strip()
        motivo = str(bloco.get("motivo") or "").strip()
        pecas = _lista_str(bloco.get("pecas"))
        total_pecas = int(bloco.get("total_pecas", len(pecas)))
        mot_txt = f" — {motivo}" if motivo else ""
        linhas.append(f"  - {nome} ({total_pecas} peça(s)){mot_txt}: {_formatar_chaves_inline(pecas)}")
        quesitos = bloco.get("quesitos")
        if isinstance(quesitos, list):
            for q in quesitos:
                if isinstance(q, Mapping):
                    cod = str(q.get("codigo") or "").strip()
                    perg = str(q.get("pergunta") or "").strip()
                    if cod and perg:
                        linhas.append(f"      * {cod}: {perg}")
                    elif perg or cod:
                        linhas.append(f"      * {perg or cod}")
    return linhas


def _formatar_defeitos_forma(forma_map: Mapping[str, Any]) -> list[str]:
    erros = forma_map.get("erros") if isinstance(forma_map.get("erros"), list) else []
    avisos = forma_map.get("avisos") if isinstance(forma_map.get("avisos"), list) else []
    linhas = [f"Defeito de forma ({len(erros)} erro(s), {len(avisos)} aviso(s)):"]
    linhas.append(f"  Erros de regra dura ({len(erros)}):")
    if not erros:
        linhas.append("    (nenhum)")
    else:
        for item in erros:
            if not isinstance(item, Mapping):
                continue
            cod = str(item.get("codigo") or "erro")
            peca = str(item.get("peca") or item.get("onde") or "")
            onde = str(item.get("onde") or "")
            regra = str(item.get("regra") or "").strip()
            cura = str(item.get("cura") or "").strip()
            rec = str(item.get("recebido") or "").strip()
            det = f"{regra} (recebido: {rec})" if rec and regra else (regra or rec)
            suf_cura = f" — cura: {cura}" if cura else ""
            linhas.append(f"    - [erro] {cod} · {peca} ({onde}): {det}{suf_cura}")

    linhas.append(f"  Avisos ({len(avisos)}):")
    if not avisos:
        linhas.append("    (nenhum)")
    else:
        for item in avisos:
            if not isinstance(item, Mapping):
                continue
            quesito = str(item.get("quesito") or "").strip()
            cod = str(item.get("codigo") or "aviso")
            etq = f"{quesito} {cod}".strip()
            peca = str(item.get("peca") or "")
            onde = str(item.get("onde") or peca)
            regra = str(item.get("regra") or "").strip()
            cura = str(item.get("cura") or "").strip()
            rec = str(item.get("recebido") or "").strip()
            det = f"{regra} (recebido: {rec})" if rec and regra else (regra or rec)
            suf_cura = f" — cura: {cura}" if cura else ""
            linhas.append(f"    - [aviso] {etq} · {peca} ({onde}): {det}{suf_cura}")
    return linhas


def _formatar_grupo_simples(titulo: str, itens: object) -> list[str]:
    lista = itens if isinstance(itens, list) else []
    if not lista:
        return [f"{titulo} (0): (nenhum)"]
    linhas = [f"{titulo} ({len(lista)}):"]
    for item in lista:
        if isinstance(item, Mapping):
            linhas.append(f"  - {json.dumps(dict(item), ensure_ascii=False)}")
        else:
            linhas.append(f"  - {item}")
    return linhas


def _formatar_passou_limpo(limpo_map: Mapping[str, Any]) -> list[str]:
    so_maq = limpo_map.get("so_na_maquina")
    so_maq_map = so_maq if isinstance(so_maq, Mapping) else {}
    chaves_maq = _lista_str(so_maq_map.get("chaves"))
    total_maq = int(so_maq_map.get("total", len(chaves_maq)))

    ambos = limpo_map.get("na_maquina_e_no_juiz")
    ambos_map = ambos if isinstance(ambos, Mapping) else {}
    chaves_ambos = _lista_str(ambos_map.get("chaves"))
    total_ambos = int(ambos_map.get("total", len(chaves_ambos)))

    txt_maq = _formatar_chaves_inline(chaves_maq)
    txt_ambos = _formatar_chaves_inline(chaves_ambos)
    return [
        "Passou limpo:",
        f"  Só na máquina ({total_maq}): {txt_maq}",
        f"  Na máquina e no juiz ({total_ambos}): {txt_ambos}",
    ]


def _aplicar_teto_texto(cabecalho: Sequence[str], corpo: Sequence[str], teto_bytes: int) -> str:
    completo = "\n".join([*cabecalho, *corpo])
    bytes_orig = _bytes_utf8(completo)
    if bytes_orig <= teto_bytes:
        return completo
    rodape_max = (
        f"[corte no teto: {bytes_orig} bytes no total; "
        f"teto {teto_bytes} bytes; {len(corpo)} linhas omitidas]"
    )
    prefixo = list(cabecalho)
    usado = _bytes_utf8("\n".join(prefixo)) if prefixo else 0
    reserva = _bytes_utf8(rodape_max) + (1 if prefixo else 0)
    mantidas: list[str] = []
    for linha in corpo:
        custo = _bytes_utf8(linha) + (1 if (prefixo or mantidas) else 0)
        if usado + custo + reserva > teto_bytes:
            break
        mantidas.append(linha)
        usado += custo
    omitidas = len(corpo) - len(mantidas)
    rodape = (
        f"[corte no teto: {bytes_orig} bytes no total; "
        f"teto {teto_bytes} bytes; {omitidas} linhas omitidas]"
    )
    saida = "\n".join([*prefixo, *mantidas, rodape])
    return _recortar_utf8(saida, teto_bytes) if _bytes_utf8(saida) > teto_bytes else saida


def formatar_laudo_texto(
    laudo: Mapping[str, Any],
    *,
    teto_bytes: int | None = TETO_SAIDA_BYTES - 1,
) -> str:
    """Formata o laudo do motor de frases em texto legível para conversa."""
    estado = str(laudo.get("estado") or "").strip()
    alvos = ", ".join(_lista_str(laudo.get("alvos"))) or "-"
    if estado == "em-andamento":
        andamento = str(laudo.get("andamento") or "em-andamento").strip()
        chave = str(laudo.get("chave") or "").strip()
        comando = str(laudo.get("comando_leitura") or (f"busca ler {chave}" if chave else "")).strip()
        linhas_em = [
            f"laudo: em-andamento ({andamento}) · recorte: {alvos}",
            f"chave: {chave}",
            f"ler: {comando}",
        ]
        if laudo.get("pedido"):
            linhas_em.append(f"pedido: {laudo['pedido']}")
        if laudo.get("repetido"):
            linhas_em.append("nota: pedido repetido — mesma chave mantida sem abrir outro laudo")
        return "\n".join(linhas_em)

    veredito = str(laudo.get("veredito") or "nao-sei")
    versao = str(laudo.get("versao_catalogo") or laudo.get("versao") or "-")
    fechamento = str(laudo.get("motivo_fechamento") or "-")
    duracao = laudo.get("duracao_s")
    dur_txt = f" · duração: {duracao}s" if duracao is not None else ""

    cabecalho = [
        f"laudo: {veredito} · recorte: {alvos} · versão: {versao} · fechamento: {fechamento}{dur_txt}",
    ]
    if laudo.get("chave"):
        cabecalho.append(f"chave: {laudo['chave']}")

    grupos = laudo.get("grupos")
    grupos_map = grupos if isinstance(grupos, Mapping) else {}
    forma = grupos_map.get("defeito_de_forma")
    forma_map = forma if isinstance(forma, Mapping) else {}
    limpo = grupos_map.get("passou_limpo")
    limpo_map = limpo if isinstance(limpo, Mapping) else {}

    corpo: list[str] = [
        *_formatar_bloco_maquina(laudo),
        *_formatar_bloco_juiz(laudo),
        *_formatar_bloco_raciocinador(laudo),
        *_formatar_pontos_em_aberto(laudo),
        *_formatar_defeitos_forma(forma_map),
        *_formatar_grupo_simples("Sentido suspeito", grupos_map.get("sentido_suspeito")),
        *_formatar_grupo_simples("Declaração divergente", grupos_map.get("declaracao_divergente")),
        *_formatar_grupo_simples("Dúvida do juiz", grupos_map.get("duvida_do_juiz")),
        *_formatar_grupo_simples("Candidatos", grupos_map.get("candidatos")),
        *_formatar_passou_limpo(limpo_map),
    ]
    if teto_bytes is None:
        return "\n".join([*cabecalho, *corpo])
    return _aplicar_teto_texto(cabecalho, corpo, teto_bytes)


def formatar_laudo_json(
    laudo: Mapping[str, Any],
    *,
    teto_bytes: int = TETO_SAIDA_BYTES - 1,
) -> str:
    """Serializa o laudo em JSON respeitando o teto de saída."""
    texto = json.dumps(dict(laudo), ensure_ascii=False)
    if _bytes_utf8(texto) <= teto_bytes:
        return texto
    copia = json.loads(texto)
    copia["cortado_no_teto"] = True
    copia["bytes_originais"] = _bytes_utf8(texto)
    for caminho in (
        ("conferido_pela_maquina", "pecas"),
        ("conferido_pela_maquina", "fichas"),
        ("grupos", "passou_limpo", "so_na_maquina", "chaves"),
    ):
        alvo_obj = copia
        for passo in caminho[:-1]:
            alvo_obj = alvo_obj.get(passo) if isinstance(alvo_obj, dict) else None
        if isinstance(alvo_obj, dict) and isinstance(alvo_obj.get(caminho[-1]), list):
            lista = alvo_obj[caminho[-1]]
            alvo_obj[caminho[-1] + "_omitidos"] = len(lista)
            alvo_obj[caminho[-1]] = []
            cand = json.dumps(copia, ensure_ascii=False)
            if _bytes_utf8(cand) <= teto_bytes:
                return cand
    for campo in ("avisos", "erros"):
        forma = copia.get("grupos", {}).get("defeito_de_forma")
        if isinstance(forma, dict) and isinstance(forma.get(campo), list):
            while forma[campo] and _bytes_utf8(json.dumps(copia, ensure_ascii=False)) > teto_bytes:
                forma[campo].pop()
                forma[campo + "_omitidos"] = int(forma.get(campo + "_omitidos") or 0) + 1
    return json.dumps(copia, ensure_ascii=False)
