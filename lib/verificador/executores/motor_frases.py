"""Transporte e formatação do pedido de laudo (`casa verificar ... --laudo`) ao motor de frases.

O cliente chama `POST /laudo` no loopback do motor `motor:olaria:frases-da-ontologia`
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
from cliente_io.voltas_do_motor import separar_voltas

from ..agregador import (
    TETO_SAIDA_BYTES,
    eh_aviso_ligacao_opcional_ausente,
    linha_resumo_ligacao_opcional,
)
from ..tipos import AmbienteVerificacao, PedidoVerificacao

URL_PADRAO = "http://127.0.0.1:8104"
TETO_MOTOR_S = 45.0
_FOLGA_PORTA_S = 8.0
_REGRA_LAUDO = "verbo:casa#o-que-trava"
_CODIGOS_INDISPONIVEL_CASA = frozenset({"dependencia-sem-resposta", "raciocinador-fora", "falha-interna"})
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
        gabarito: str | None = None,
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
        if gabarito:
            corpo_req["gabarito"] = gabarito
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
    gabarito: str | None = None,
) -> Any:
    kwargs: dict[str, Any] = {"prazo_s": prazo_s}
    if gabarito is not None:
        kwargs["gabarito"] = gabarito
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
    gabarito: str | None = None,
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
                gabarito=gabarito,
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
    prazo_porta = max(_MIN_PRAZO_S, _teto_porta_s(env) - _FOLGA_PORTA_S)
    try:
        status, corpo = transporte.pedir_laudo(
            alvos,
            prazo_s=min(float(prazo_s), prazo_porta),
            pedido=pedido,
            com_juiz=com_juiz,
            gabarito=gabarito,
        )
    except MotorFrasesSemResposta as exc:
        raise _recusa_motor_indisponivel(alvos, str(exc)) from exc
    return int(status), corpo


def _teto_porta_s(env: Mapping[str, str] | None) -> float:
    fonte = os.environ if env is None else env
    bruto = (fonte.get("PF_PRAZO_S") or "").strip()
    if not bruto:
        return TETO_MOTOR_S
    try:
        valor = float(bruto)
    except ValueError:
        return TETO_MOTOR_S
    return valor if valor > _MIN_PRAZO_S else TETO_MOTOR_S


def _recusa_motor_indisponivel(
    alvos: Sequence[str],
    detalhe: str,
    *,
    codigo: str = "dependencia-sem-resposta",
    onde: str = "motor-frases",
) -> Recusa:
    codigo_efetivo = codigo if codigo in _CODIGOS_INDISPONIVEL_CASA else "dependencia-sem-resposta"
    causa_limpa = sanitizar_recebido(detalhe)
    return Recusa(
        3,
        codigo_efetivo,
        onde=onde or "motor-frases",
        recebido=sanitizar_recebido(", ".join(alvos)),
        regra=_REGRA_LAUDO,
        cura=f"sem laudo: {detalhe}",
        proximo="ops ler instancia stack:olaria",
        fatos={"causa": causa_limpa} if causa_limpa else {},
    )


def executar_laudo_motor_frases(
    pedido: PedidoVerificacao,
    ambiente: AmbienteVerificacao,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Solicita o laudo ao motor de frases e traduz recusas para o contrato de saídas do verbo."""
    alvos = pedido.alvos or ((pedido.alvo,) if pedido.alvo else ())
    gabarito = ",".join(pedido.reguas) or None
    status, corpo = _consultar_motor(
        alvos,
        ambiente,
        prazo_s=pedido.prazo_s,
        pedido=pedido.pedido_laudo,
        com_juiz=pedido.com_juiz,
        gabarito=gabarito,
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
                cura=str(corpo.get("erro") or "o identificador de --pedido já foi usado com outros alvos ou outro gabarito").strip(),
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
        alvo_limpo = sanitizar_recebido(receb)
        raise Recusa(
            1,
            "alvo-inexistente",
            onde="alvo",
            recebido=alvo_limpo,
            regra=_REGRA_LAUDO,
            cura=cura,
            proximo=prox,
            fatos={"alvo": alvo_limpo} if alvo_limpo else {},
        )

    if status == _HTTP_UNAVAILABLE or status >= _HTTP_SERVER_ERROR or estado == "sem-laudo":
        causa = str(corpo.get("causa") or corpo.get("erro") or f"HTTP {status}").strip()
        onde = str(corpo.get("onde") or "motor-frases").strip()
        codigo = str(corpo.get("codigo") or "dependencia-sem-resposta").strip()
        raise _recusa_motor_indisponivel(alvos, causa, codigo=codigo, onde=onde)

    if status != _HTTP_OK:
        raise _recusa_motor_indisponivel(alvos, f"resposta inesperada do motor de frases (HTTP {status})")

    # o motor que não conhece o gabarito devolveria o laudo da ontologia no lugar do pedido
    if gabarito is not None and _gabaritos_do_retorno(corpo) != set(gabarito.split(",")):
        raise _recusa_motor_indisponivel(alvos, f"o motor de frases não disse que usou o {gabarito}")

    return separar_voltas(corpo)


def _gabaritos_do_retorno(corpo: Mapping[str, Any]) -> set[str]:
    """Os gabaritos dos vereditos; o retorno em andamento, que ainda não os tem, diz o pedido em `gabarito`."""
    julgados = {str(v.get("quesito")) for campo in ("vereditos", "nao_julgados") for v in _mapas(corpo.get(campo))}
    return julgados or {g.strip() for g in str(corpo.get("gabarito") or "").split(",")}


def _dono_do_detalhe(laudo: dict[str, Any], campo: str) -> dict[str, Any]:
    """Onde o detalhe mora: no material do laudo comum ou, no laudo guardado antes dele, no topo."""
    material = laudo.get("material")
    return material if isinstance(material, dict) and campo in material else laudo


def _com_o_detalhe(laudo: Mapping[str, Any]) -> dict[str, Any]:
    """O laudo com os campos do material no topo, para a leitura não depender de onde o detalhe mora."""
    material = laudo.get("material")
    return {**laudo, **material} if isinstance(material, Mapping) else dict(laudo)


def _bytes_utf8(texto: str) -> int:
    return len(texto.encode("utf-8"))


def _lista_str(valor: object) -> list[str]:
    if not isinstance(valor, list):
        return []
    return [str(x) for x in valor if str(x)]


_LIMITE_CHAVES_INLINE = 40
_GRUPOS_DO_JUIZ = (
    ("sentido_suspeito", "Sentido suspeito"),
    ("declaracao_divergente", "Declaração divergente"),
    ("duvida_do_juiz", "Dúvida do juiz"),
    ("candidatos", "Candidatos"),
)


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
        linhas.extend(_formatar_linhas_reunidas(bloco))
    return linhas


def _mapas(valor: object) -> list[Mapping[str, Any]]:
    return [i for i in valor if isinstance(i, Mapping)] if isinstance(valor, list) else []


def _formatar_linhas_reunidas(bloco: Mapping[str, Any]) -> list[str]:
    linhas: list[str] = []
    for grupo in _mapas(bloco.get("linhas_reunidas")):
        usos = _mapas(grupo.get("linhas"))
        if grupo.get("por") == "processo":
            citadas = "; ".join(f"{u.get('trecho')} (linha {u.get('linha')})" for u in usos)
            linhas.append(f"      {grupo.get('valor')} chama: {citadas or '(nenhuma chave)'}")
            continue
        linhas.append(f"      {grupo.get('por')} {grupo.get('valor')}:")
        linhas.extend(f"        {u.get('texto')}, linha {u.get('linha')}: {u.get('trecho')}" for u in usos)
    return linhas


def _formatar_nao_lidos(textos: Mapping[str, Any]) -> list[str]:
    nao_lidos = _mapas(textos.get("nao_lidos"))
    if not nao_lidos:
        return ["  não lidos (0): (nenhum)"]
    linhas = [f"  não lidos ({len(nao_lidos)}), que não contam como limpos:"]
    linhas.extend(f"    - {i.get('chave')}: {i.get('motivo')}" for i in nao_lidos)
    return linhas


def _formatar_textos_do_estrato(laudo: Mapping[str, Any]) -> list[str]:
    textos = laudo.get("textos")
    if not isinstance(textos, Mapping):
        return []
    lidos = _lista_str(textos.get("lidos"))
    linhas = [f"Textos do estrato ({len(lidos)} lido(s)): {_formatar_chaves_inline(lidos)}"]
    linhas.extend(_formatar_nao_lidos(textos))
    aviso = str(textos.get("aviso") or "").strip()
    if aviso:
        linhas.append(f"  aviso: {aviso}")
    return linhas


def _formatar_comandos_repetidos(itens: object) -> list[str]:
    comandos = _mapas(itens)
    escrevem = sum(1 for c in comandos if c.get("escreve"))
    linhas = [f"Comandos em mais de um texto ({len(comandos)}; {escrevem} escrevem e vêm primeiro):"]
    if not comandos:
        linhas.append("  (nenhum)")
    for item in comandos:
        tipo = "escreve" if item.get("escreve") else "só lê"
        linhas.append(f"  - [{tipo}] {item.get('comando')} — em {item.get('total_textos')} textos")
        formas: dict[str, None] = {}
        onde: dict[str, list[str]] = {}
        for uso in _mapas(item.get("usos")):
            formas.setdefault(str(uso.get("literal")))
            onde.setdefault(str(uso.get("texto")), []).append(str(uso.get("linha")))
        lugares = [t + " (linha " + ", ".join(ns) + ")" for t, ns in onde.items()]
        linhas.append(f"      formas: {' | '.join(formas)}")
        linhas.append(f"      onde: {'; '.join(lugares)}")
    return linhas


def _formatar_ligacoes_em_falta(valor: object) -> list[str]:
    ligacoes = valor if isinstance(valor, Mapping) else {}
    na_ficha = _mapas(ligacoes.get("falta_na_ficha"))
    no_texto = _mapas(ligacoes.get("falta_no_texto"))
    sem_ficha = _mapas(ligacoes.get("chave_sem_ficha"))
    linhas = [f"Diferenças entre texto e ficha ({len(na_ficha) + len(no_texto) + len(sem_ficha)}):"]
    for titulo, itens in (
        ("Falta na ficha: o texto chama e a ficha não liga", na_ficha),
        ("Chave que o texto chama e que não existe no fichário", sem_ficha),
    ):
        linhas.append(f"  {titulo} ({len(itens)}):")
        for item in itens:
            nota = "" if item.get("classe_declara_chamada", True) else " [a classe não tem onde declarar chamada]"
            linhas.append(f"    - {item.get('texto')} → {item.get('chave')}{nota}")
            linhas.extend(f"        linha {u.get('linha')}: {u.get('trecho')}" for u in _mapas(item.get("linhas")))
    linhas.append(f"  Falta no texto: a ficha liga e o texto não chama pela chave ({len(no_texto)}):")
    for item in no_texto:
        nota = " [o texto cita pelo nome, sem a chave]" if item.get("citada_pelo_nome") else ""
        linhas.append(f"    - {item.get('texto')} → {item.get('chave')} (ligação {item.get('ligacao')}){nota}")
    return linhas


def _formatar_laudo_dos_processos(laudo: Mapping[str, Any]) -> list[str]:
    textos_raw = laudo.get("textos")
    textos = textos_raw if isinstance(textos_raw, Mapping) else {}
    grupos_raw = laudo.get("grupos")
    grupos = grupos_raw if isinstance(grupos_raw, Mapping) else {}
    recorte = _lista_str(textos.get("recorte"))
    linhas = [f"Textos: {len(recorte)} no recorte, comparados com {textos.get('comparados')} lidos"]
    linhas.extend(_formatar_nao_lidos(textos))
    linhas.extend(_formatar_bloco_juiz(laudo))
    linhas.append("Perguntas do gabarito:")
    linhas.extend(
        f"  {p.get('codigo')}. {p.get('pergunta')} — {p.get('resposta')}" for p in _mapas(laudo.get("perguntas"))
    )
    copias = _mapas(grupos.get("copias"))
    linhas.append(f"Cópias inteiras ({len(copias)}):")
    for item in copias:
        estado = "igual ao original" if item.get("igual") else "já diferente do original"
        linhas.append(f"  - {item.get('texto')}, linha {item.get('linha')}: cópia de {item.get('copiada')}, {estado}")
    linhas.extend(_formatar_comandos_repetidos(grupos.get("comandos_repetidos")))
    linhas.extend(_formatar_ligacoes_em_falta(grupos.get("ligacoes")))
    limpos = grupos.get("sem_apontamento")
    chaves_limpas = _lista_str(limpos.get("chaves")) if isinstance(limpos, Mapping) else []
    linhas.append(f"Sem apontamento da máquina ({len(chaves_limpas)}): {_formatar_chaves_inline(chaves_limpas)}")
    linhas.extend(_formatar_pontos_em_aberto(laudo))
    return linhas


def _formatar_defeitos_forma(forma_map: Mapping[str, Any], *, verboso: bool = False) -> list[str]:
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
    ocultos = 0
    fichas_ocultas: set[str] = set()
    if not avisos:
        linhas.append("    (nenhum)")
    else:
        for item in avisos:
            if not isinstance(item, Mapping):
                continue
            if not verboso and eh_aviso_ligacao_opcional_ausente(str(item.get("codigo") or "")):
                ocultos += 1
                fichas_ocultas.add(str(item.get("peca") or item.get("onde") or ""))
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
    if ocultos:
        linhas.append(f"    {linha_resumo_ligacao_opcional(ocultos, len(fichas_ocultas))}")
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


def _formatar_lado(nome: str, lado: Mapping[str, Any], *, verboso: bool) -> list[str]:
    resultado = str(lado.get("resultado") or "nao-sei")
    if resultado == "nao-se-aplica":
        return [f"  {nome}: não se aplica (o recorte não tem peça deste lado)"]
    conferido_bruto = lado.get("conferido")
    conferido = conferido_bruto if isinstance(conferido_bruto, Mapping) else {}
    quesitos = ", ".join(_lista_str(conferido.get("quesitos"))) or "nenhum"
    pecas = _lista_str(conferido.get("pecas"))
    corpo = [f"Conferido pela máquina ({len(pecas)} peça(s); quesitos: {quesitos}): {_formatar_chaves_inline(pecas)}"]
    so_na_gravacao = _lista_str(conferido.get("so_na_gravacao"))
    if so_na_gravacao:
        corpo.append(f"Conferido só na gravação: {', '.join(so_na_gravacao)}")
    corpo.extend(_formatar_defeitos_forma(lado, verboso=verboso))
    achados_brutos = lado.get("achados_do_juiz")
    achados = achados_brutos if isinstance(achados_brutos, Mapping) else {}
    for grupo, titulo in _GRUPOS_DO_JUIZ:
        if achados.get(grupo):
            corpo.extend(_formatar_grupo_simples(titulo, achados[grupo]))
    corpo.extend(_formatar_pontos_em_aberto(lado))
    return [f"  {nome}: {resultado}", *(f"    {linha}" for linha in corpo)]


def _formatar_nivel(nivel: Mapping[str, Any], *, verboso: bool) -> list[str]:
    linhas = [f"Nível {nivel.get('nivel')} · {nivel.get('gabarito')} · versão {nivel.get('versao_do_gabarito')}"]
    passos = _formatar_bloco_juiz(nivel)
    if isinstance(nivel.get("raciocinador"), Mapping):
        passos.extend(_formatar_bloco_raciocinador(nivel))
    linhas.extend(f"  {linha}" for linha in passos)
    lados = nivel.get("lados")
    if isinstance(lados, Mapping):
        # O laudo guardado volta do banco com as chaves em outra ordem; a classe vem sempre antes da ficha.
        for nome in sorted(lados, key=str):
            lado = lados[nome]
            if isinstance(lado, Mapping):
                linhas.extend(_formatar_lado(str(nome), lado, verboso=verboso))
    return linhas


_RESPOSTA_POR_EXTENSO = {
    "sim": "sim",
    "nao": "não",
    "nao-sei": "não sei",
    "nao-se-aplica": "não se aplica",
}
_PREFIXO_DO_NIVEL = "gabarito:ontologia-"


def _por_extenso(resposta: object) -> str:
    return _RESPOSTA_POR_EXTENSO.get(str(resposta), str(resposta))


def _formatar_vereditos(laudo: Mapping[str, Any]) -> list[str]:
    """O resultado geral com o motivo do fecho e uma linha por nível e lado; vazio sem o laudo comum."""
    comum = laudo.get("laudo")
    if not isinstance(comum, Mapping):
        return []
    linhas = [f"laudo: {_por_extenso(comum.get('resultado'))} · fechou por: {comum.get('fechou_por')}"]
    respostas = [(v, v.get("resultado")) for v in _mapas(laudo.get("vereditos"))]
    respostas += [(n, n.get("motivo")) for n in _mapas(laudo.get("nao_julgados"))]
    for item, resposta in respostas:
        onde = str(item.get("quesito") or "").removeprefix(_PREFIXO_DO_NIVEL)
        if item.get("lado"):
            onde += f", {item['lado']}"
        apontamentos = " ".join(_lista_str(item.get("apontamentos")))
        linhas.append(f"  {onde}: {_por_extenso(resposta)}" + (f" · {apontamentos}" if apontamentos else ""))
    return linhas


def formatar_laudo_texto(
    laudo: Mapping[str, Any],
    *,
    verboso: bool = False,
) -> str:
    """Formata o laudo inteiro em texto legível; o corte em páginas fica com a porta.

    No modo padrão, os avisos de ligação opcional ausente (9.11) saem numa linha de resumo;
    com `verboso`, saem um a um. O laudo gravado no banco não muda em nenhum dos dois modos.
    """
    estado = str(laudo.get("estado") or "").strip()
    alvos = ", ".join(_lista_str(laudo.get("alvos"))) or "-"
    if estado == "em-andamento":
        andamento = str(laudo.get("andamento") or "em-andamento").strip()
        chave = str(laudo.get("chave") or "").strip()
        comando = str(laudo.get("comando_leitura") or (f"busca ler {chave}" if chave else "")).strip()
        rotulo = (
            f"laudo: concluído · recorte: {alvos}"
            if andamento == "concluido"
            else f"laudo: em-andamento ({andamento}) · recorte: {alvos}"
        )
        linhas_em = [rotulo, f"chave: {chave}", f"ler: {comando}"]
        if laudo.get("gabarito"):
            linhas_em.append(f"gabarito: {laudo['gabarito']}")
        if andamento == "concluido":
            linhas_em.append("nota: o laudo terminou e passou do tamanho de uma resposta; leia-o pela chave")
        if laudo.get("pedido"):
            linhas_em.append(f"pedido: {laudo['pedido']}")
        if laudo.get("repetido"):
            linhas_em.append("nota: pedido repetido — mesma chave mantida sem abrir outro laudo")
        return "\n".join(linhas_em)

    cabecalho_comum = _formatar_vereditos(laudo)
    laudo = _com_o_detalhe(laudo)
    niveis = _mapas(laudo.get("niveis"))
    versao = str(laudo.get("versao_catalogo") or laudo.get("versao") or "-")
    fechamento = str(laudo.get("motivo_fechamento") or "-")
    duracao = laudo.get("duracao_s")
    dur_txt = f" · duração: {duracao}s" if duracao is not None else ""
    if cabecalho_comum:
        primeira, *vereditos = cabecalho_comum
        cabecalho = [f"{primeira} · recorte: {alvos} · versão: {versao}{dur_txt}", *vereditos]
    else:
        # O laudo por nível guardado antes do laudo comum não tem resultado geral.
        veredito = "concluído" if niveis else str(laudo.get("veredito") or "nao-sei")
        cabecalho = [f"laudo: {veredito} · recorte: {alvos} · versão: {versao} · fechamento: {fechamento}{dur_txt}"]
    if laudo.get("chave"):
        cabecalho.append(f"chave: {laudo['chave']}")
    if niveis:
        blocos = [linha for nivel in niveis for linha in _formatar_nivel(nivel, verboso=verboso)]
        return "\n".join([*cabecalho, *blocos, *_formatar_textos_do_estrato(laudo)])
    if cabecalho_comum:
        return "\n".join([*cabecalho, *_formatar_laudo_dos_processos(laudo)])
    if laudo.get("gabarito"):
        cabecalho.append(f"gabarito: {laudo['gabarito']}")
        return "\n".join([*cabecalho, *_formatar_laudo_dos_processos(laudo)])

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
        *_formatar_defeitos_forma(forma_map, verboso=verboso),
        *_formatar_grupo_simples("Sentido suspeito", grupos_map.get("sentido_suspeito")),
        *_formatar_grupo_simples("Declaração divergente", grupos_map.get("declaracao_divergente")),
        *_formatar_grupo_simples("Dúvida do juiz", grupos_map.get("duvida_do_juiz")),
        *_formatar_grupo_simples("Candidatos", grupos_map.get("candidatos")),
        *_formatar_passou_limpo(limpo_map),
        *_formatar_textos_do_estrato(laudo),
    ]
    return "\n".join([*cabecalho, *corpo])


def _enxugar_niveis(copia: dict[str, Any], teto_bytes: int) -> None:
    """Tira do laudo por nível as listas mais longas primeiro, dizendo quantos itens saíram de cada uma."""
    niveis = _dono_do_detalhe(copia, "niveis").get("niveis") or []
    lados = [lado for nivel in niveis for lado in nivel["lados"].values()]
    listas = [(lado["conferido"], "pecas") for lado in lados]
    listas += [(ponto, "pecas") for lado in lados for ponto in lado["pontos_em_aberto"]]
    listas += [(lado, campo) for campo in ("avisos", "erros") for lado in lados]
    for dono, campo in listas:
        if _bytes_utf8(json.dumps(copia, ensure_ascii=False)) <= teto_bytes:
            return
        dono[campo + "_omitidos"] = len(dono.get(campo) or [])
        dono[campo] = []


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
    if _dono_do_detalhe(copia, "niveis").get("niveis"):
        _enxugar_niveis(copia, teto_bytes)
        return json.dumps(copia, ensure_ascii=False)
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
