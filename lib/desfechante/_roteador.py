"""Decide código, saída, situação e parada, e reparte o resultado entre fita e sessão."""

from dataclasses import dataclass

from ._moldes import (
    _RE_NOME,
    _em_uma_linha,
    _gatilho,
    _ja_dito,
    _montar_textos,
    _Textos,
    _valores_do_caso,
)
from ._reserva import _CLASSES_SAIDA, _CODIGO_RESERVA, _ENTRADA_RESERVA, _nome_do_resultado
from ._tabela import _VAZIO

_PRECEDENCIA = (4, 3, 5, 2, 1, 0)
_SAIDAS_PROMOVIDAS = (1, 2, 3)
_SAIDAS_COM_PARADA = (3, 4)
# saída do recuo -> (situação, código comum mostrado na fita)
_RECUOS = {
    2: ("nao-cumpre-a-regra", "nao-declarado"),
    3: ("parte-da-casa-falhou", "nao-declarado"),
    5: ("resultado-incerto", "indeterminavel"),
}
_MOTIVOS_COM_CODIGO = ("teto-atingido", "janela-cheia")


@dataclass(frozen=True, slots=True)
class _Ocorrencia:
    """Uma falha do caso já resolvida."""

    codigo: str
    codigo_original: str | None
    escopo: str
    situacao: str
    saida: int
    dispara: str | None
    frase: str
    onde: str
    textos: _Textos
    desvio: str | None
    fatos: object
    falha_crua: object
    recebido: str


def _procurar_codigo(tabela, verbo, ato, codigo):
    for escopo in (verbo, "comum"):
        entrada = tabela.escopos.get(escopo, _VAZIO).get(codigo)
        if entrada is not None:
            return {**entrada, **(entrada.get("por_ato") or _VAZIO).get(ato, _VAZIO)}
    return None


def _traduzir_falha(tabela, verbo, ato, falha):
    """Código que declara a falha crua; a tradução que nomeia a parte vence a geral."""
    geral = None
    for escopo in (verbo, "comum"):
        for codigo in tabela.escopos.get(escopo, _VAZIO):
            entrada = _procurar_codigo(tabela, verbo, ato, codigo)
            for sinal in entrada.get("traduz") or ():
                if sinal.get("origem") != falha.get("origem") or str(sinal.get("sinal")) != str(falha.get("sinal")):
                    continue
                if not sinal.get("parte"):
                    geral = geral or entrada
                elif sinal["parte"] == falha.get("parte"):
                    return entrada
    return geral


def _desvio_da_falha(falha):
    origem, sinal = falha.get("origem"), str(falha.get("sinal") or "")
    if origem == "arquivo":
        return "arquivo-ilegivel"
    if origem == "prazo" or (origem == "processo" and sinal.startswith("sinal-")):
        return "processo-interrompido"
    if origem == "processo" and sinal.startswith("exit-"):
        return "saida-sem-desfecho"
    return "falha-sem-traducao"


def _onde(caso, item, textos):
    if textos.onde or item["onde"]:
        return textos.onde or item["onde"]
    # O ato que não tem forma de nome é texto da entrada, e a fita não o repete.
    return f"{caso.verbo} {caso.ato}" if _RE_NOME.fullmatch(caso.ato) else caso.verbo


def _resolver_ocorrencia(caso, item, tabela):
    codigo, falha = item["codigo"], item["falha_crua"]
    if tabela is None:
        entrada, desvio = _ENTRADA_RESERVA, _CODIGO_RESERVA
        textos, saida = _Textos(cura=entrada["cura"]), entrada["saida"]
        return _ocorrencia(caso, item, entrada, saida, textos, desvio)

    entrada, desvio = None, None
    if codigo:
        entrada = _procurar_codigo(tabela, caso.verbo, caso.ato, codigo)
        desvio, saida = "codigo-fora-da-tabela", 2
    else:
        entrada = _traduzir_falha(tabela, caso.verbo, caso.ato, falha) if falha else None
        desvio, saida = _desvio_da_falha(falha or _VAZIO), 3
    if entrada is not None:
        desvio, saida = None, entrada["saida"]

    if caso.efeito != "nenhum" and saida in _SAIDAS_PROMOVIDAS:
        desvio, saida = desvio or "promovido-por-efeito", 5

    valores = _valores_do_caso(caso.verbo, caso.ato, item["fatos"], tabela)
    if desvio is None:
        textos = _montar_textos(entrada, caso, valores, tabela.verbos_da_porta)
        return _ocorrencia(caso, item, entrada, saida, textos, textos.desvio)

    slug, codigo_do_recuo = _RECUOS[saida]
    situacao = tabela.situacoes[slug]
    recuo = {
        "codigo": codigo_do_recuo,
        "escopo": "comum",
        "situacao": slug,
        "dispara": None,
        "frase": situacao["frase"],
    }
    textos = _Textos(cura=_gatilho(situacao.get("gatilho_de_retorno") or "", valores))
    if not codigo and entrada is not None:
        item = {**item, "codigo": entrada["codigo"]}
    return _ocorrencia(caso, item, recuo, saida, textos, desvio)


def _ocorrencia(caso, item, entrada, saida, textos, desvio):
    return _Ocorrencia(
        codigo=entrada["codigo"],
        codigo_original=item["codigo"] or None,
        escopo=entrada["escopo"],
        situacao=entrada["situacao"],
        saida=saida,
        dispara=entrada.get("dispara") if saida in _SAIDAS_COM_PARADA else None,
        frase=entrada["frase"],
        onde=_onde(caso, item, textos),
        textos=textos,
        desvio=desvio,
        fatos=item["fatos"],
        falha_crua=item["falha_crua"],
        recebido=item["recebido"],
    )


def _itens_do_caso(caso):
    """A falha dita no topo de Fatos e as da lista, na mesma forma."""
    itens = []
    if caso.codigo or caso.falha_crua or not caso.ocorrencias:
        itens.append(
            {
                "codigo": caso.codigo,
                "falha_crua": caso.falha_crua,
                "onde": caso.onde,
                "recebido": caso.recebido,
                "fatos": caso.fatos,
            }
        )
    itens.extend(
        {
            "codigo": oc.get("codigo"),
            "falha_crua": oc.get("falha_crua"),
            "onde": oc.get("onde") or caso.onde,
            "recebido": oc.get("recebido") or "",
            "fatos": {**caso.fatos, **(oc.get("fatos") or _VAZIO)},
        }
        for oc in caso.ocorrencias
    )
    return itens


def _orientacao(oc):
    """Cura e próxima chamada sem repetição entre si nem com a frase."""
    cura = "" if oc.textos.cura == oc.frase else oc.textos.cura
    proximo = "" if _ja_dito(oc.textos.proximo, cura) else oc.textos.proximo
    return cura, proximo


def _outras(principal, demais):
    """Ocorrências distintas da principal, cada uma só com o que ainda não foi dito."""
    cura, proximo = _orientacao(principal)
    vistas = {(principal.codigo, principal.onde, cura, proximo)}
    ditos = {principal.onde, cura, proximo}
    saida = []
    for oc in demais:
        cura, proximo = _orientacao(oc)
        if oc.saida == 0 or (oc.codigo, oc.onde, cura, proximo) in vistas:
            continue
        vistas.add((oc.codigo, oc.onde, cura, proximo))
        campos = {"onde": oc.onde, "cura": cura, "proximo": proximo}
        novos = {nome: texto for nome, texto in campos.items() if texto and texto not in ditos}
        ditos.update(novos.values())
        if novos or oc.codigo != principal.codigo:
            saida.append({"codigo": oc.codigo, **novos})
    return saida


def _montar_fita(principal, demais):
    fita = {"resultado": _nome_do_resultado(principal.saida)}
    if principal.saida == 0 and principal.codigo == "ok":
        return fita
    fita["codigo"] = principal.codigo
    cura, proximo = _orientacao(principal)
    if principal.saida == 0:
        fita["aviso"] = _em_uma_linha(principal.frase, cura, proximo)
        return fita
    falha = {
        "frase": principal.frase,
        "onde": principal.onde,
        "regra": principal.textos.regra,
        "cura": cura,
        "proximo": proximo,
        "dispara": principal.dispara,
        "outras": _outras(principal, demais),
    }
    fita["falha"] = {nome: valor for nome, valor in falha.items() if valor}
    return fita


def _diagnostico(tabela, recusa, **campos):
    bloco = {"tabela_digest": tabela.digest if tabela else None, **campos}
    if recusa and tabela is not None:
        bloco["recarga_recusada"] = recusa
    return bloco


def _montar_sessao(principal, ocorrencias, tabela, recusa):
    chamada = principal.textos.chamada
    sessao = {
        "desfecho": {
            "saida": principal.saida,
            "classe_saida": _CLASSES_SAIDA[principal.saida],
            "escopo": principal.escopo,
            "codigo": principal.codigo,
            "dispara": principal.dispara,
            "fatos": principal.fatos,
        },
        "marca_erro": principal.saida >= 2,
        "desfechante": _diagnostico(
            tabela,
            recusa,
            situacao=principal.situacao,
            codigo_original=principal.codigo_original,
            molde=principal.textos.molde,
            desvio=principal.desvio,
            faltaram=principal.textos.faltaram,
            falha=principal.falha_crua,
            recebido=principal.recebido,
            proximo_verbo=(chamada or _VAZIO).get("verbo"),
            proximo_ato=(chamada or _VAZIO).get("ato"),
            ocorrencias=[
                {
                    "codigo": oc.codigo,
                    "codigo_original": oc.codigo_original,
                    "saida": oc.saida,
                    "onde": oc.onde,
                    "desvio": oc.desvio,
                    "faltaram": oc.textos.faltaram,
                    "recebido": oc.recebido,
                }
                for oc in ocorrencias
                if len(ocorrencias) > 1
            ],
        ),
    }
    if chamada:
        sessao["proxima_chamada"] = chamada
    return sessao


def _resolver_lote(caso, tabela, recusa):
    """Item de lote que não rodou: só o estado e a frase compilada, sem gatilho nem parada."""
    fita = {caso.lote_estado: True}
    if tabela is not None and (caso.lote_estado == "nao_rodou" or caso.motivo_lote):
        entrada = None
        if caso.motivo_lote in _MOTIVOS_COM_CODIGO:
            entrada = tabela.escopos["comum"].get(caso.motivo_lote)
        fita["motivo"] = (entrada or tabela.situacoes["nao-rodou"])["frase"]
    desvio = _CODIGO_RESERVA if tabela is None else None
    sessao = {
        "marca_erro": False,
        "desfechante": _diagnostico(
            tabela, recusa, situacao="nao-rodou", desvio=desvio, motivo_lote=caso.motivo_lote
        ),
    }
    return {
        "saida": None,
        "resultado": None,
        "codigo": "",
        "situacao": "nao-rodou",
        "dispara": None,
        "fita": fita,
        "sessao": sessao,
    }


def _resolver_caso(caso, tabela, recusa):
    """Resolve os fatos contra a tabela, ou contra a reserva quando não há tabela."""
    if caso.lote_estado:
        return _resolver_lote(caso, tabela, recusa)
    ocorrencias = [_resolver_ocorrencia(caso, item, tabela) for item in _itens_do_caso(caso)]
    principal = min(ocorrencias, key=lambda oc: _PRECEDENCIA.index(oc.saida))
    demais = [oc for oc in ocorrencias if oc is not principal]
    return {
        "saida": principal.saida,
        "resultado": _nome_do_resultado(principal.saida),
        "codigo": principal.codigo,
        "situacao": principal.situacao,
        "dispara": principal.dispara,
        "fita": _montar_fita(principal, demais),
        "sessao": _montar_sessao(principal, ocorrencias, tabela, recusa),
    }
