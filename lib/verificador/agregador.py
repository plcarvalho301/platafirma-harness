"""agregador — fecho de compatibilidade, chave canônica única e serialização (card #4941).

Elimina o fallback `"desenvolvimento"` e o separador divergente `host:stack`, delegando
a validação da revisão real do serviço e a publicação degradável na fila a `emissao.py`.
Mantém o teto de 64 KB (`TETO_SAIDA_BYTES`) só no JSON de uma linha; o texto sai inteiro e a
paginação única da porta o corta em páginas (card #5224). No modo padrão, o texto oculta os
avisos de ligação opcional ausente (9.11) numa linha de resumo; `--verboso` os lista.
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from .emissao import (
    compor_retrato_colhido,
    exigir_versao_servico,
    montar_chave_canonica,
    publicar_evento_veredito,
    resolver_versao_servico_real,
)
from .tipos import (
    VERSAO_CONTRATO,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    MarcaCatraca,
    NaoJulgado,
    ReguaCasada,
    VereditoEmitido,
    VereditoItem,
)

TETO_SAIDA_BYTES = 64 * 1024
_SEPARADOR_JSON_BYTES = 2
_TETO_CAMPO_APONTAMENTO = 2048
_TETO_CHAVE_RESUMIDA = 512
_DIVISOR_ORCAMENTO_ITENS = 3
CODIGO_LIGACAO_OPCIONAL_AUSENTE = "ficha-sem-ligacao-declarada"
_MARCA_LIGACOES = "/ligacoes/"


def eh_aviso_ligacao_opcional_ausente(codigo: str, severidade: str = "aviso") -> bool:
    """Diz se o apontamento é o aviso 9.11 de ligação de mínimo zero ausente em ficha.

    Pelo gabarito da ontologia, o 9.11 só avisa a ligação acima do mínimo; a que fica abaixo
    do mínimo é barrada no 9.7. Aceita o código puro ou prefixado pelo quesito («9.11 …»).
    """
    if severidade != "aviso":
        return False
    partes = codigo.strip().split()
    return bool(partes) and partes[-1] == CODIGO_LIGACAO_OPCIONAL_AUSENTE


def ficha_do_lugar(lugar: str, padrao: str = "") -> str:
    """Ficha dona do aviso a partir do lugar `<ficha>/ligacoes/<tipo>` que o motor devolve."""
    ficha, achou, _ = lugar.partition(_MARCA_LIGACOES)
    return ficha if achou and ficha else (padrao or lugar)


def linha_resumo_ligacao_opcional(avisos: int, fichas: int) -> str:
    """Linha que conta os avisos 9.11 ocultados no modo padrão, sem promover as fichas a limpas."""
    return (
        f"avisos de ligação opcional ausente ocultados: {avisos} em {fichas} ficha(s) "
        f"(9.11 {CODIGO_LIGACAO_OPCIONAL_AUSENTE}; as fichas continuam com aviso; "
        "use --verboso para listá-los)"
    )


def _bytes_utf8(texto: str) -> int:
    return len(texto.encode("utf-8"))


def _recortar_utf8(texto: str, limite: int) -> str:
    if limite <= 0:
        return ""
    bruto = texto.encode("utf-8")
    if len(bruto) <= limite:
        return texto
    return bruto[:limite].decode("utf-8", errors="ignore")


def _ordenar_apontamentos(apontamentos: Sequence[Apontamento]) -> list[Apontamento]:
    bloqueantes = [a for a in apontamentos if a.severidade != "aviso"]
    avisos = [a for a in apontamentos if a.severidade == "aviso"]
    return bloqueantes + avisos


def _apontamento_compacto(ap: Apontamento) -> dict[str, str]:
    return Apontamento(
        item=_recortar_utf8(ap.item, _TETO_CAMPO_APONTAMENTO),
        alvo=_recortar_utf8(ap.alvo, _TETO_CAMPO_APONTAMENTO),
        lugar=_recortar_utf8(ap.lugar, _TETO_CAMPO_APONTAMENTO),
        exigencia=_recortar_utf8(ap.exigencia, _TETO_CAMPO_APONTAMENTO),
        severidade=ap.severidade,
        cura=_recortar_utf8(ap.cura, _TETO_CAMPO_APONTAMENTO),
        bloco=ap.bloco,
    ).como_dict()


def _resumir_item_dict(item: VereditoItem) -> dict[str, Any]:
    dados: dict[str, Any] = {
        "alvo": item.alvo,
        "resultado": item.resultado,
        "constatacao": item.constatacao,
        "apontamentos": [],
    }
    if item.lado:
        dados["lado"] = item.lado
    if item.apontamentos:
        dados["apontamentos_total"] = len(item.apontamentos)
    if item.chave:
        dados["chave"] = _recortar_utf8(item.chave, _TETO_CHAVE_RESUMIDA)
    if item.retrato_colhido:
        dados["retrato_colhido"] = _recortar_utf8(item.retrato_colhido, _TETO_CHAVE_RESUMIDA)
    if item.marca_catraca is not None:
        dados["marca_catraca"] = item.marca_catraca.como_dict()
    if item.metodo:
        dados["metodo"] = item.metodo
    if item.reutilizavel is not None:
        dados["reutilizavel"] = item.reutilizavel
    if item.motivo_sem_reuso:
        dados["motivo_sem_reuso"] = _recortar_utf8(item.motivo_sem_reuso, _TETO_CHAVE_RESUMIDA)
    return dados


def _ajustar_lista_json(
    itens_dict: Sequence[dict[str, Any]],
    orcamento: int,
) -> list[dict[str, Any]]:
    if orcamento <= 0:
        return []
    mantidos: list[dict[str, Any]] = []
    usado = 0
    for item in itens_dict:
        custo = _bytes_utf8(json.dumps(item, ensure_ascii=False))
        sep = _SEPARADOR_JSON_BYTES if mantidos else 0
        if usado + sep + custo > orcamento:
            break
        mantidos.append(item)
        usado += sep + custo
    return mantidos


def _enxugar_esqueleto_json(base: dict[str, Any], teto_bytes: int) -> None:
    if _bytes_utf8(json.dumps(base, ensure_ascii=False)) <= teto_bytes:
        return
    if "nao_julgados" in base:
        nj = base.pop("nao_julgados")
        base["nao_julgados_omitidos"] = len(nj)
    if _bytes_utf8(json.dumps(base, ensure_ascii=False)) <= teto_bytes:
        return
    veredito_obj = base.get("veredito")
    if isinstance(veredito_obj, dict) and isinstance(veredito_obj.get("chave"), str):
        veredito_obj["chave"] = _recortar_utf8(veredito_obj["chave"], _TETO_CHAVE_RESUMIDA)
        if _bytes_utf8(json.dumps(base, ensure_ascii=False)) > teto_bytes:
            veredito_obj["chave"] = ""


def _preencher_itens_no_teto(
    base: dict[str, Any],
    itens: Sequence[VereditoItem],
    teto_bytes: int,
    *,
    tem_apontamentos: bool,
) -> None:
    ordenados = [i for i in itens if i.resultado != "sim"] + [i for i in itens if i.resultado == "sim"]
    resumos = [_resumir_item_dict(i) for i in ordenados]
    livre = teto_bytes - _bytes_utf8(json.dumps(base, ensure_ascii=False))
    orc_itens = min(livre, teto_bytes // _DIVISOR_ORCAMENTO_ITENS) if tem_apontamentos else livre
    mantidos = _ajustar_lista_json(resumos, orc_itens)
    if len(mantidos) < len(resumos):
        base["itens_total"] = len(resumos)
        base["itens_omitidos"] = len(resumos)
        livre = teto_bytes - _bytes_utf8(json.dumps(base, ensure_ascii=False))
        orc_itens = min(livre, teto_bytes // _DIVISOR_ORCAMENTO_ITENS) if tem_apontamentos else livre
        mantidos = _ajustar_lista_json(resumos, orc_itens)
        base["itens_omitidos"] = len(resumos) - len(mantidos)
    base["itens"] = mantidos


def _formatar_json_no_teto(
    veredito: VereditoEmitido,
    dados: dict[str, Any],
    bytes_originais: int,
    teto_bytes: int,
) -> str:
    base: dict[str, Any] = {
        "versao_contrato": veredito.versao_contrato,
        "veredito": dict(dados["veredito"]),
        "itens": [],
        "apontamentos": [],
        "truncado": True,
        "teto_bytes": teto_bytes,
        "bytes_originais": bytes_originais,
        "apontamentos_total": len(veredito.apontamentos),
        "apontamentos_omitidos": len(veredito.apontamentos),
    }
    if veredito.nao_julgados:
        base["nao_julgados"] = list(dados.get("nao_julgados") or [])
    _enxugar_esqueleto_json(base, teto_bytes)
    _preencher_itens_no_teto(
        base, veredito.itens, teto_bytes, tem_apontamentos=bool(veredito.apontamentos)
    )
    ap_dicts = [_apontamento_compacto(a) for a in _ordenar_apontamentos(veredito.apontamentos)]
    orc_ap = teto_bytes - _bytes_utf8(json.dumps(base, ensure_ascii=False))
    mantidos = _ajustar_lista_json(ap_dicts, orc_ap)
    base["apontamentos"] = mantidos
    base["apontamentos_omitidos"] = len(veredito.apontamentos) - len(mantidos)
    saida = json.dumps(base, ensure_ascii=False)
    while _bytes_utf8(saida) > teto_bytes and base["apontamentos"]:
        base["apontamentos"].pop()
        base["apontamentos_omitidos"] = len(veredito.apontamentos) - len(base["apontamentos"])
        saida = json.dumps(base, ensure_ascii=False)
    while _bytes_utf8(saida) > teto_bytes and base["itens"]:
        base["itens"].pop()
        base["itens_total"] = len(veredito.itens)
        base["itens_omitidos"] = len(veredito.itens) - len(base["itens"])
        saida = json.dumps(base, ensure_ascii=False)
    return saida


def _linhas_itens_texto(
    itens: Sequence[VereditoItem],
    *,
    verboso: bool = True,
) -> list[str]:
    """Linhas de cada item; fora do modo detalhado, troca os avisos 9.11 por uma linha de resumo."""
    linhas: list[str] = []
    ocultos = 0
    fichas_ocultas: set[str] = set()
    for item in itens:
        nome = f"{item.alvo} · {item.lado}" if item.lado else item.alvo
        linhas.append(f"  - {nome}: {item.resultado} ({item.constatacao})")
        for ap in item.apontamentos:
            if not verboso and eh_aviso_ligacao_opcional_ausente(ap.item, ap.severidade):
                ocultos += 1
                fichas_ocultas.add(ficha_do_lugar(ap.lugar, ap.alvo))
                continue
            linhas.append(
                f"      [{ap.severidade}] {ap.item} ({ap.lugar}): {ap.exigencia} — cura: {ap.cura}"
            )
    if ocultos:
        linhas.append(f"  {linha_resumo_ligacao_opcional(ocultos, len(fichas_ocultas))}")
    return linhas


def montar_chave_veredito(
    alvo_ref: str,
    servico_ref: str,
    regua_ref: str,
    ambiente: AmbienteVerificacao,
) -> str:
    """Identidade canônica do veredito: alvo@retrato | serviço@sha | quesito@v | host/stack."""
    return f"{alvo_ref}|{servico_ref}|{regua_ref}|{ambiente.ambiente_chave}"


def _coletar_agregados_itens(
    itens: Sequence[VereditoItem],
) -> tuple[
    list[Apontamento],
    list[str | NaoJulgado],
    list[MarcaCatraca],
    list[str],
    int,
    str,
    bool,
]:
    apontamentos: list[Apontamento] = []
    nao_julgados: list[str | NaoJulgado] = []
    vistos_nj: set[str] = set()
    marcas: list[MarcaCatraca] = []
    gabaritos_exec: list[str] = []
    avisos_antigos_fora = 0
    aviso_recorte = ""
    formato_blocos = False
    for item in itens:
        apontamentos.extend(item.apontamentos)
        for nj in item.nao_julgados:
            chave_nj = nj.item if isinstance(nj, NaoJulgado) else str(nj)
            if chave_nj not in vistos_nj:
                vistos_nj.add(chave_nj)
                nao_julgados.append(nj)
        if item.marca_catraca is not None:
            marcas.append(item.marca_catraca)
        for gab in item.gabaritos_executados:
            if gab not in gabaritos_exec:
                gabaritos_exec.append(gab)
        avisos_antigos_fora += item.avisos_antigos_fora
        if item.aviso_recorte and not aviso_recorte:
            aviso_recorte = item.aviso_recorte
        if item.formato_blocos:
            formato_blocos = True
    return (
        apontamentos,
        nao_julgados,
        marcas,
        gabaritos_exec,
        avisos_antigos_fora,
        aviso_recorte,
        formato_blocos,
    )


def _combinar_constatacoes(itens: Sequence[VereditoItem]) -> tuple[str, str]:
    if not itens:
        return "nao-sei", "inconclusivo"
    if any(i.constatacao == "divergente" or i.resultado == "nao" for i in itens):
        return "nao", "divergente"
    if any(i.constatacao == "inconclusivo" or i.resultado == "nao-sei" for i in itens):
        return "nao-sei", "inconclusivo"
    return "sim", "conforme"


def agregar_vereditos(
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    itens: Sequence[VereditoItem],
    ambiente: AmbienteVerificacao,
    *,
    pedido_id: str = "",
) -> VereditoEmitido:
    """Agrega vereditos individuais de uma verificação num `VereditoEmitido` conforme ato:verificar."""
    resultado, constatacao = _combinar_constatacoes(itens)
    motor = itens[0].motor if itens and itens[0].motor else regua_casada.servico
    versao_informada = itens[0].versao_servico if itens and itens[0].versao_servico else ""
    versao_serv = exigir_versao_servico(
        resolver_versao_servico_real(versao_informada),
        servico=motor,
    )
    versao_regua = "+".join(f"{r.chave}@{r.versao}" for r in regua_casada.reguas)
    versao_quesito = regua_casada.reguas[0].versao if regua_casada.reguas else "1"
    def _retrato_do_alvo(alvo: AlvoVerificado) -> str:
        if alvo.pacote_visual is not None:
            return alvo.pacote_visual.retrato_com_recorte(alvo.recorte)
        base_a = alvo.sha or alvo.versao or "vigente"
        return compor_retrato_colhido(base_a, alvo.recorte) if alvo.recorte is not None else base_a

    recorte_unico = alvos[0].recorte if len(alvos) == 1 else None
    retrato_bruto = (
        itens[0].retrato_colhido
        if itens and itens[0].retrato_colhido
        else (",".join(_retrato_do_alvo(a) for a in alvos if a.versao or a.pacote_visual is not None) or "vigente")
    )
    retrato_colhido = (
        compor_retrato_colhido(retrato_bruto, recorte_unico)
        if recorte_unico is not None
        else retrato_bruto
    )
    alvo_chave = alvos[0].chave if len(alvos) == 1 else ",".join(a.chave for a in alvos)
    quesito_chave = (
        regua_casada.chaves[0] if len(regua_casada.chaves) == 1 else "+".join(regua_casada.chaves)
    )

    if len(regua_casada.reguas) == 1 and len(alvos) == 1:
        chave_agregada = montar_chave_canonica(
            alvo=alvo_chave,
            retrato_colhido=retrato_colhido,
            servico=motor,
            versao_servico=versao_serv,
            quesito=quesito_chave,
            versao_quesito=versao_quesito,
            ambiente=ambiente.ambiente_chave,
        )
    else:
        alvo_ref = ",".join(f"{a.chave}@{_retrato_do_alvo(a)}" for a in alvos)
        chave_agregada = montar_chave_veredito(
            alvo_ref,
            f"{motor}@{versao_serv}",
            versao_regua,
            ambiente,
        )

    (
        apontamentos,
        nao_julgados,
        marcas,
        gabaritos_exec,
        avisos_antigos_fora,
        aviso_recorte,
        formato_blocos,
    ) = _coletar_agregados_itens(itens)

    marca_agregada: MarcaCatraca | None = None
    if resultado == "nao-sei" and marcas:
        itens_marca = tuple(dict.fromkeys(it for m in marcas for it in m.itens))
        data_fim = min(m.data_fim for m in marcas)
        marca_agregada = MarcaCatraca(itens=itens_marca, data_fim=data_fim)

    quesito: str | tuple[str, ...] = (
        regua_casada.chaves[0] if len(regua_casada.chaves) == 1 else regua_casada.chaves
    )
    hora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    pid = pedido_id or uuid.uuid4().hex
    modo = itens[0].modo if itens and itens[0].modo in ("enquadrou", "ponderou") else "enquadrou"
    metodo = (
        itens[0].metodo
        if itens and itens[0].metodo in ("deterministico", "probabilistico")
        else "deterministico"
    )
    evento_publicado, motivo_nao_pub = publicar_evento_veredito(
        {
            "tipo": "veredito",
            "chave": chave_agregada,
            "pedido_id": pid,
            "sessao_id": ambiente.sessao,
            "sujeito": ambiente.sujeito or "",
            "alvo": alvo_chave,
            "retrato_colhido": retrato_colhido,
            "quesito": quesito_chave,
            "versao_quesito": versao_quesito,
            "servico": motor,
            "versao_servico": versao_serv,
            "resultado": resultado,
            "constatacao": constatacao,
            "modo": modo,
            "metodo": metodo,
            "hora": hora,
        },
        publicador=ambiente.publicador_fila,
    )
    return VereditoEmitido(
        versao_contrato=VERSAO_CONTRATO,
        resultado=resultado,
        constatacao=constatacao,
        modo=modo,
        quesito=quesito,
        chave=chave_agregada,
        motor=motor,
        itens=tuple(itens),
        apontamentos=tuple(apontamentos),
        nao_julgados=tuple(nao_julgados),
        marca_catraca=marca_agregada,
        metodo=metodo,
        versao_quesito=versao_quesito,
        servico=motor,
        versao_servico=versao_serv,
        alvo=alvo_chave,
        retrato_colhido=retrato_colhido,
        hora=hora,
        evento_publicado=evento_publicado,
        motivo_nao_publicacao=motivo_nao_pub,
        pedido_id=pid,
        sessao_id=ambiente.sessao,
        gabaritos_executados=tuple(gabaritos_exec),
        avisos_antigos_fora=avisos_antigos_fora,
        aviso_recorte=aviso_recorte,
        formato_blocos=formato_blocos,
    )


def formatar_json(
    veredito: VereditoEmitido,
    *,
    teto_bytes: int = TETO_SAIDA_BYTES,
) -> str:
    """Serializa o `VereditoEmitido` no objeto contratual JSON de uma linha até `teto_bytes`."""
    dados = veredito.como_dict()
    bruto = json.dumps(dados, ensure_ascii=False)
    bytes_originais = _bytes_utf8(bruto)
    if teto_bytes <= 0 or bytes_originais <= teto_bytes:
        return bruto
    return _formatar_json_no_teto(veredito, dados, bytes_originais, teto_bytes)


def _formatar_nao_julgados_texto(nao_julgados: Sequence[str | NaoJulgado]) -> str:
    itens = [nj.item if isinstance(nj, NaoJulgado) else str(nj) for nj in nao_julgados]
    return ", ".join(itens)


def _agrupar_nao_julgados_por_motivo(
    nao_julgados: Sequence[str | NaoJulgado],
) -> list[tuple[str, list[str]]]:
    ordem_motivos: list[str] = []
    por_motivo: dict[str, list[str]] = {}
    vistos: set[str] = set()
    for nj in nao_julgados:
        if isinstance(nj, NaoJulgado):
            item = nj.item.strip()
            motivo = nj.motivo.strip() or "fora do alcance do julgador deterministico"
        else:
            item = str(nj).strip()
            motivo = "fora do alcance do julgador deterministico"
        if not item or item in vistos:
            continue
        vistos.add(item)
        if motivo not in por_motivo:
            por_motivo[motivo] = []
            ordem_motivos.append(motivo)
        por_motivo[motivo].append(item)
    return [(m, por_motivo[m]) for m in ordem_motivos]


def _linhas_rodape_blocos(veredito: VereditoEmitido) -> list[str]:
    linhas = ["", "## Rodapé"]
    gabaritos = (
        veredito.gabaritos_executados
        or (veredito.quesito if isinstance(veredito.quesito, tuple) else (veredito.quesito,))
    )
    linhas.append(f"- gabaritos: {', '.join(gabaritos)}")
    if veredito.aviso_recorte:
        linhas.append(
            f"- recorte: {veredito.aviso_recorte} (avisos antigos fora: {veredito.avisos_antigos_fora})"
        )
    else:
        linhas.append(f"- avisos antigos fora: {veredito.avisos_antigos_fora}")
    grupos_nc = _agrupar_nao_julgados_por_motivo(veredito.nao_julgados)
    if not grupos_nc:
        linhas.append("- não conferidos: (nenhum)")
        return linhas
    linhas.append("- não conferidos:")
    linhas.extend(f"  - {motivo}: {', '.join(ids)}" for motivo, ids in grupos_nc)
    return linhas


def _formatar_texto_blocos(veredito: VereditoEmitido) -> str:
    quesito_txt = (
        ", ".join(veredito.quesito)
        if isinstance(veredito.quesito, tuple)
        else veredito.quesito
    )
    constatacao_txt = veredito.constatacao if veredito.constatacao is not None else "regra-direta"
    linhas = [
        f"veredito: {veredito.resultado} ({constatacao_txt}) · motor: {veredito.motor} · quesito: {quesito_txt}",
        f"chave: {veredito.chave}",
    ]
    if not veredito.evento_publicado and veredito.motivo_nao_publicacao:
        linhas.append(f"evento-nao-publicado: {veredito.motivo_nao_publicacao}")

    por_bloco: dict[str, list[Apontamento]] = {"corrija": [], "leia": [], "refinamento": []}
    for ap in veredito.apontamentos:
        destino = ap.bloco if ap.bloco in por_bloco else "corrija"
        por_bloco[destino].append(ap)

    for chave_b, titulo in (
        ("corrija", "Corrija"),
        ("leia", "Leia"),
        ("refinamento", "Volte ao refinamento"),
    ):
        grupo = _ordenar_apontamentos(por_bloco[chave_b])
        linhas.extend(["", f"## {titulo}"])
        if not grupo:
            linhas.append("- (nenhum)")
            continue
        linhas.extend(
            f"- [{ap.severidade}] {ap.item} ({ap.lugar}): {ap.exigencia} — cura: {ap.cura}"
            for ap in grupo
        )

    linhas.extend(_linhas_rodape_blocos(veredito))
    return "\n".join(linhas)


def formatar_texto(
    veredito: VereditoEmitido,
    *,
    verboso: bool = False,
) -> str:
    """Renderiza o `VereditoEmitido` em texto inteiro; a paginação fica com a porta."""
    if veredito.formato_blocos:
        return _formatar_texto_blocos(veredito)
    quesito_txt = (
        ", ".join(veredito.quesito)
        if isinstance(veredito.quesito, tuple)
        else veredito.quesito
    )
    constatacao_txt = veredito.constatacao if veredito.constatacao is not None else "regra-direta"
    cabecalho = [
        f"veredito: {veredito.resultado} ({constatacao_txt}) · motor: {veredito.motor} · quesito: {quesito_txt}",
        f"chave: {veredito.chave}",
    ]
    if not veredito.evento_publicado and veredito.motivo_nao_publicacao:
        cabecalho.append(f"evento-nao-publicado: {veredito.motivo_nao_publicacao}")
    corpo = _linhas_itens_texto(veredito.itens, verboso=verboso)
    if veredito.nao_julgados:
        corpo.append(f"nao-julgados: {_formatar_nao_julgados_texto(veredito.nao_julgados)}")
    return "\n".join([*cabecalho, *corpo])


def formatar_parciais_json(
    itens: Sequence[VereditoItem],
    *,
    teto_bytes: int = TETO_SAIDA_BYTES,
) -> str:
    """Serializa apenas os vereditos individuais já olhados na saída 5 até `teto_bytes`."""
    bruto = json.dumps(
        {
            "versao_contrato": VERSAO_CONTRATO,
            "itens": [i.como_dict() for i in itens],
        },
        ensure_ascii=False,
    )
    bytes_originais = _bytes_utf8(bruto)
    if teto_bytes <= 0 or bytes_originais <= teto_bytes:
        return bruto
    base: dict[str, Any] = {
        "versao_contrato": VERSAO_CONTRATO,
        "itens": [],
        "truncado": True,
        "teto_bytes": teto_bytes,
        "bytes_originais": bytes_originais,
    }
    _preencher_itens_no_teto(base, itens, teto_bytes, tem_apontamentos=False)
    saida = json.dumps(base, ensure_ascii=False)
    while _bytes_utf8(saida) > teto_bytes and base["itens"]:
        base["itens"].pop()
        base["itens_total"] = len(itens)
        base["itens_omitidos"] = len(itens) - len(base["itens"])
        saida = json.dumps(base, ensure_ascii=False)
    return saida


def formatar_parciais_texto(
    itens: Sequence[VereditoItem],
    *,
    verboso: bool = False,
) -> str:
    """Renderiza inteiros os vereditos individuais já olhados na saída 5; a porta pagina."""
    return "\n".join(_linhas_itens_texto(itens, verboso=verboso))
