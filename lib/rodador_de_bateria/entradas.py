"""Lista, para cada entrada de parte tripla da lista de frases, o que ela casa no balde e na bateria.

Lê as frases admitidas do balde `frases-da-pratica` em modo somente leitura, executa
`biblioteca:meta-motor` com a sintonia desligada sobre cada texto distinto e sobre os casos da
bateria e agrupa os casamentos pelo nome da entrada lido de `material.partes`.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import frases_da_pratica
import meta_motor_loader

from . import CasoTripla, ErroDependencia, ErroEntrada
from .triplas import carregar_bateria_triplas, carregar_projecao_lista

_AMOSTRA_PADRAO = 10
_PRAZO_LEITURA_S = 2.0


@dataclass(slots=True)
class _AcumuladorEntrada:
    nome: str
    onde: str
    tripla: Any
    textos_distintos: int = 0
    amostra: list[str] = field(default_factory=list)
    casos_com_pedido: list[dict[str, str]] = field(default_factory=list)
    casos_sem_pedido: list[dict[str, str]] = field(default_factory=list)

    @property
    def silencio(self) -> bool:
        return self.tripla == "nenhuma"


def _entradas_tripla_da_lista(projecao: Mapping[str, Any]) -> dict[str, _AcumuladorEntrada]:
    acumuladores: dict[str, _AcumuladorEntrada] = {}
    for entrada in projecao.get("entradas") or ():
        if not isinstance(entrada, Mapping) or entrada.get("parte") != "tripla":
            continue
        nome = str(entrada.get("nome") or "").strip()
        if not nome:
            continue
        acumuladores[nome] = _AcumuladorEntrada(
            nome=nome,
            onde=str(entrada.get("onde") or ""),
            tripla=entrada.get("tripla"),
        )
    return acumuladores


def _entradas_casadas_no_laudo(material: Mapping[str, Any]) -> tuple[str, ...]:
    nomes: list[str] = []
    for item in material.get("partes") or ():
        if isinstance(item, Mapping) and item.get("parte") == "tripla":
            _registrar_nome_entrada(item, nomes)
    for rival in material.get("rivais") or ():
        if not isinstance(rival, Mapping) or rival.get("parte") != "tripla":
            continue
        for leitura in rival.get("leituras") or ():
            if isinstance(leitura, Mapping):
                _registrar_nome_entrada(leitura, nomes)
    return tuple(nomes)


def _registrar_nome_entrada(item: Mapping[str, Any], destino: list[str]) -> None:
    casou = item.get("casou")
    if not isinstance(casou, Mapping):
        return
    nome = str(casou.get("entrada") or "").strip()
    if nome and nome not in destino:
        destino.append(nome)


def _ler_entradas_do_texto(
    bib: meta_motor_loader.MetaMotorCarregado,
    texto: str,
    caminho_lista: Path,
) -> tuple[str, ...]:
    try:
        pedido = bib.Pedido(fala=texto, remetente="ente:dono")
    except (TypeError, ValueError):
        return ()
    resultado = bib.ler_fala(
        pedido,
        prazo_s=_PRAZO_LEITURA_S,
        caminho_lista=caminho_lista,
        usar_sintonia=False,
    )
    if not resultado.ok or resultado.laudo is None:
        if resultado.codigo == "sem-lista":
            raise ErroDependencia("lista-de-frases-indisponivel", str(resultado.causa or resultado.codigo))
        return ()
    dados = resultado.como_dict().get("laudo")
    material = dados.get("material") if isinstance(dados, Mapping) else None
    if not isinstance(material, Mapping):
        return ()
    return _entradas_casadas_no_laudo(material)


def _coletar_textos_distintos() -> tuple[int, list[str]]:
    try:
        eventos = frases_da_pratica.Eventos()
        itens = eventos.itens(frases_da_pratica.ROTA)
    except frases_da_pratica.SemBalde as exc:
        raise ErroDependencia("balde-indisponivel", str(exc)) from exc
    distintos: list[str] = []
    vistos: set[str] = set()
    for item in itens:
        texto = str(item.get("texto") or "").strip()
        if texto and texto not in vistos:
            vistos.add(texto)
            distintos.append(texto)
    return len(itens), distintos


def _contabilizar_balde(
    bib: meta_motor_loader.MetaMotorCarregado,
    textos: Sequence[str],
    caminho_lista: Path,
    acumuladores: Mapping[str, _AcumuladorEntrada],
    limite_amostra: int,
) -> tuple[int, int]:
    if not acumuladores:
        return 0, 0
    com_tripla = 0
    so_silencio = 0
    for texto in textos:
        casadas = [nome for nome in _ler_entradas_do_texto(bib, texto, caminho_lista) if nome in acumuladores]
        if not casadas:
            continue
        teve_tripla = False
        for nome in casadas:
            acc = acumuladores[nome]
            acc.textos_distintos += 1
            if len(acc.amostra) < limite_amostra:
                acc.amostra.append(texto)
            if not acc.silencio:
                teve_tripla = True
        if teve_tripla:
            com_tripla += 1
        else:
            so_silencio += 1
    return com_tripla, so_silencio


def _contabilizar_bateria(
    bib: meta_motor_loader.MetaMotorCarregado,
    casos: Sequence[CasoTripla],
    caminho_lista: Path,
    acumuladores: Mapping[str, _AcumuladorEntrada],
) -> None:
    if not acumuladores:
        return
    for caso in casos:
        casadas = _ler_entradas_do_texto(bib, caso.fala, caminho_lista)
        registro = {"id": caso.id, "fatia": caso.fatia, "bloco": caso.bloco, "fala": caso.fala}
        for nome in casadas:
            acc = acumuladores.get(nome)
            if acc is None:
                continue
            if caso.esperado:
                acc.casos_com_pedido.append(registro)
            else:
                acc.casos_sem_pedido.append(registro)


def _formatar_tripla_entrada(tripla: Any) -> str:
    if tripla == "nenhuma":
        return "nenhuma"
    if not isinstance(tripla, Mapping):
        return str(tripla)
    partes = [
        f"{campo}={tripla[campo]}"
        for campo in ("sujeito", "verbo", "objeto")
        if tripla.get(campo)
    ]
    return "(" + ", ".join(partes) + ")"


def listar_frases_por_entrada(
    fonte: str,
    *,
    amostra: int = _AMOSTRA_PADRAO,
    motor_dir: Path | None = None,
) -> dict[str, Any]:
    """Mede, para cada entrada de parte tripla, quantas frases do balde e casos da bateria ela casa."""
    if amostra < 1:
        raise ErroEntrada("amostra-invalida", "--amostra deve ser um inteiro a partir de 1")
    definicao = carregar_bateria_triplas(fonte)
    try:
        bib = meta_motor_loader.carregar_meta_motor(motor_dir)
    except (FileNotFoundError, RuntimeError, OSError) as exc:
        raise ErroDependencia("meta-motor-indisponivel", str(exc)) from exc
    caminho_lista, projecao = carregar_projecao_lista()
    acumuladores = _entradas_tripla_da_lista(projecao)
    total_itens, textos_distintos = _coletar_textos_distintos()
    com_tripla, so_silencio = _contabilizar_balde(
        bib, textos_distintos, caminho_lista, acumuladores, amostra
    )
    _contabilizar_bateria(bib, definicao.casos, caminho_lista, acumuladores)
    documento = projecao.get("documento")
    lista_versao = str(documento.get("versao") or "") if isinstance(documento, Mapping) else ""
    return {
        "bateria": definicao.slug,
        "lista_versao": lista_versao,
        "itens_balde": total_itens,
        "textos_distintos_lidos": len(textos_distintos),
        "textos_distintos_com_tripla": com_tripla,
        "textos_distintos_silencio": so_silencio,
        "entradas": [
            {
                "nome": acc.nome,
                "onde": acc.onde,
                "tripla": acc.tripla,
                "silencio": acc.silencio,
                "textos_distintos": acc.textos_distintos,
                "amostra": acc.amostra,
                "casos_bateria": acc.casos_com_pedido,
                "casos_bateria_sem_pedido": acc.casos_sem_pedido,
            }
            for acc in acumuladores.values()
        ],
    }


def formatar_frases_por_entrada(dados: Mapping[str, Any]) -> str:
    """Formata o relatório de frases guardadas e casos da bateria por entrada da parte tripla."""
    entradas = dados.get("entradas") or ()
    linhas = [
        (
            f"bateria: {dados['bateria']} · itens_balde={dados['itens_balde']} · "
            f"textos_distintos={dados['textos_distintos_lidos']} · entradas_tripla={len(entradas)}"
        ),
    ]
    if not entradas:
        linhas.append("(nenhuma entrada de parte tripla na lista em vigor)")
    for item in entradas:
        if not isinstance(item, Mapping):
            continue
        linhas.extend(_formatar_bloco_entrada(item))
    linhas.append(
        f"total com tripla: {dados['textos_distintos_com_tripla']}/{dados['textos_distintos_lidos']} "
        f"textos distintos (so silencio: {dados['textos_distintos_silencio']})"
    )
    return "\n".join(linhas)


def _formatar_bloco_entrada(item: Mapping[str, Any]) -> list[str]:
    amostra = item.get("amostra") or ()
    com_pedido = item.get("casos_bateria") or ()
    sem_pedido = item.get("casos_bateria_sem_pedido") or ()
    linhas = [
        (
            f"\n[{item['nome']}] tripla={_formatar_tripla_entrada(item.get('tripla'))} · "
            f"onde={item['onde']} · textos_distintos={item['textos_distintos']}"
        ),
        f"  amostra ({len(amostra)}/{item['textos_distintos']}):",
    ]
    linhas.extend(f"    - {texto}" for texto in amostra)
    linhas.append(f"  bateria com pedido ({len(com_pedido)}):")
    linhas.extend(f"    - {c['id']} ({c['fatia']}/{c['bloco']}): {c['fala']}" for c in com_pedido)
    linhas.append(f"  bateria sem pedido ({len(sem_pedido)}):")
    linhas.extend(f"    - {c['id']} ({c['fatia']}/{c['bloco']}): {c['fala']}" for c in sem_pedido)
    return linhas
