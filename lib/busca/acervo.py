"""Leitura de obras, seções e conceitos da busca direto na API do acervo (`api:acervo`).

Encapsula as chamadas a `ClienteAcervo` e devolve respostas na mesma forma do leitor
único, para a borda de `bin/busca` combinar obras, seções, conceitos, cards e fichas da
casa na mesma chamada sem abrir banco do acervo nem cliente HTTP paralelo.
"""
from __future__ import annotations

import json
import re
import shlex
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from acervo.cliente import ClienteAcervo, ErroAPI, RespostaAPI
from cliente_io.fatiar import ORCAMENTO_MAX, le_memoria
from cliente_io.recusa import Recusa

from .secao import dobrar_texto

REGRA_LER = "interface-de-verbo:busca#leitura-pela-chave"
CLASSES_DO_ACERVO = frozenset({"obra", "secao", "conceito"})
_RE_CODIGO_CONCEITO = re.compile(r"^c\d+$", re.IGNORECASE)
_STATUS_AUSENTE = frozenset({404, 410})
_LIMITE_BUSCA_CONCEITO = 100


def _normalizar_nome(texto: str) -> str:
    decomp = unicodedata.normalize("NFD", texto or "")
    sem_marcas = "".join(ch for ch in decomp if not (0x0300 <= ord(ch) <= 0x036F))
    return re.sub(r"[^a-z0-9]+", " ", sem_marcas.lower()).strip()


def chave_do_acervo(chave: str, classe: str | None = None) -> tuple[str, str] | None:
    """Retorna `(classe, referencia)` quando a chave pertence ao acervo; `None` caso contrário."""
    texto = chave.strip()
    if classe:
        cls, ref = classe, texto
    elif ":" in texto and "/" not in texto.split(":", 1)[0]:
        cls, ref = texto.split(":", 1)
    else:
        return None
    cls, ref = cls.strip().lower(), ref.strip()
    return (cls, ref) if cls in CLASSES_DO_ACERVO and ref else None


def _recusa_da_api(exc: ErroAPI, *, chave: str, classe: str) -> Recusa:
    proximo = f"acervo listar {'conceito' if classe == 'conceito' else 'obra'}"
    if exc.saida == 3:
        return Recusa(
            3,
            "dependencia-indisponivel",
            onde="acervo",
            recebido=chave,
            regra=REGRA_LER,
            cura=f"a API do acervo não respondeu ({exc})",
            proximo="ops listar instancia",
        )
    if exc.saida == 4:
        return Recusa(
            4,
            "acesso-negado",
            onde="acervo",
            recebido=chave,
            regra=REGRA_LER,
            cura=str(exc),
            proximo="",
        )
    if exc.status in _STATUS_AUSENTE:
        return Recusa(
            1,
            "chave-inexistente",
            onde="acervo",
            recebido=chave,
            regra=REGRA_LER,
            cura=str(exc),
            proximo=proximo,
            fatos={"chave": chave},
        )
    if exc.saida == 1:
        return Recusa(
            1,
            exc.codigo or "chave-inexistente",
            onde="acervo",
            recebido=chave,
            regra=REGRA_LER,
            cura=str(exc),
            proximo=proximo,
            fatos=dict(exc.fatos),
        )
    if exc.saida == 2:
        return Recusa(
            2,
            exc.codigo or "chave-mal-formada",
            onde="chave",
            recebido=chave,
            regra=REGRA_LER,
            cura=str(exc),
            proximo=proximo,
            fatos=dict(exc.fatos),
        )
    return Recusa(
        5,
        "falha-interna",
        onde="acervo",
        recebido=chave,
        regra=REGRA_LER,
        cura=str(exc),
        proximo="ops listar instancia",
    )


def _linhas_do_termo(texto: str, termo: str) -> tuple[str, int]:
    alvo = dobrar_texto(termo)
    achadas = [f"L{n}: {ln}" for n, ln in enumerate(texto.splitlines(), 1) if alvo in dobrar_texto(ln)]
    return "".join(f"{ln}\n" for ln in achadas), len(achadas)


def _parte(fatia: Mapping[str, Any]) -> str:
    sufixo = " (parcial)" if fatia.get("parcial") else ""
    if fatia.get("linhas"):
        ini, fim = fatia["linhas"]
        return f"linhas {ini}-{fim} de {fatia['linhas_total']}{sufixo}"
    ini, fim = fatia["bytes"]
    return f"bytes {ini}-{fim} de {fatia['bytes_total']}{sufixo}"


def _faixa(seletor: Any) -> str | None:
    if seletor.cauda_linhas is not None:
        return f"-{seletor.cauda_linhas}"
    if seletor.linhas is None:
        return None
    ini, fim = seletor.linhas
    return f"{ini}-{'' if fim is None else fim}"


def _proximo(fatia: Mapping[str, Any]) -> str | None:
    if not fatia.get("parcial"):
        return None
    linhas, fim_bytes = fatia.get("linhas"), fatia["bytes"][1]
    if not linhas or not str(fatia["conteudo"]).endswith("\n"):
        return f"--offset {fim_bytes}"
    return f"--linhas {linhas[1] + 1}-"


def _montar_leitura(
    chave: str,
    classe: str,
    chave_canonica: str,
    versao: str,
    objeto: Mapping[str, Any],
    seletor: Any,
) -> dict[str, Any]:
    if seletor.modo != "texto":
        raise Recusa(
            2,
            "flag-invalida",
            onde="--modo",
            recebido=str(seletor.modo),
            regra=REGRA_LER,
            cura="obra, seção e conceito do acervo se leem em --modo texto",
            proximo=f"busca ler {shlex.quote(chave)}",
        )
    if seletor.versao_pedida and seletor.versao_pedida != versao:
        raise Recusa(
            2,
            "versao-divergente",
            onde="--versao",
            recebido=seletor.versao_pedida,
            regra=REGRA_LER,
            cura=f"a versão atual no acervo é {versao}",
            proximo=f"busca ler {shlex.quote(chave)}",
        )
    texto = json.dumps(objeto, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    rotulo_do_termo = ""
    if seletor.termo:
        texto, achadas = _linhas_do_termo(texto, seletor.termo)
        rotulo_do_termo = f"termo '{seletor.termo}' ({achadas} ocorrência(s))"
    teto = None if seletor.inteiro else min(int(seletor.max_bytes), ORCAMENTO_MAX)
    fatia = le_memoria(
        texto.encode("utf-8"),
        linhas=_faixa(seletor),
        offset=seletor.offset,
        max_bytes=teto,
        inteiro=seletor.inteiro,
    )
    if "conteudo" not in fatia:
        raise Recusa(
            2,
            "flag-invalida",
            onde="--linhas" if seletor.offset is None else "--offset",
            recebido=str(_faixa(seletor) if seletor.offset is None else seletor.offset),
            regra=REGRA_LER,
            cura=str(fatia.get("erro") or "faixa além do fim"),
            proximo=f"busca ler {shlex.quote(chave)}",
        )
    parte = " · ".join(p for p in (rotulo_do_termo, _parte(fatia) if fatia.get("parcial") else "") if p) or _parte(fatia)
    return {
        "cabecalho": f"{chave} · versão {versao} · {parte}",
        "chave": chave,
        "chave_canonica": chave_canonica,
        "classe": classe,
        "morada": "acervo",
        "versao": versao,
        "parte": parte,
        "parcial": bool(fatia.get("parcial")),
        "avisos": [],
        "conteudo": fatia["conteudo"],
        "bytes": fatia["bytes"],
        "total_bytes": fatia["bytes_total"],
        "linhas": fatia.get("linhas"),
        "linhas_total": fatia.get("linhas_total"),
        "proximo": _proximo(fatia),
        "exit_code": 0,
    }


def _extrair_ligacoes_casa(item_casa: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    if not isinstance(item_casa, Mapping) or int(item_casa.get("exit_code") or 0) != 0:
        return None
    bruto = item_casa.get("conteudo")
    if not isinstance(bruto, str) or not bruto.strip():
        return None
    try:
        doc = json.loads(bruto)
    except ValueError:
        return None
    ligs = doc.get("ligacoes") if isinstance(doc, Mapping) else None
    return ligs if isinstance(ligs, Mapping) else None


def _buscar_codigo_conceito_por_nome(cliente: ClienteAcervo, ref: str) -> str | None:
    norm = _normalizar_nome(ref)
    if not norm:
        return None
    dados = cliente.listar_conceitos({"termo": ref, "limite": _LIMITE_BUSCA_CONCEITO, "campos": "codigo,ficha,nomes"}).dados
    itens = dados.get("itens") if isinstance(dados, Mapping) else None
    if not isinstance(itens, list):
        return None
    casados: list[str] = []
    for it in itens:
        if not isinstance(it, Mapping):
            continue
        cod = str(it.get("codigo") or "").strip()
        ficha = it.get("ficha") if isinstance(it.get("ficha"), Mapping) else {}
        candidatos = [cod, str(ficha.get("nome_preferido") or "")]
        for nome in it.get("nomes") or ():
            if isinstance(nome, Mapping) and nome.get("forma"):
                candidatos.append(str(nome["forma"]))
        if any(_normalizar_nome(c) == norm for c in candidatos if c):
            casados.append(cod)
    return casados[0] if len(casados) == 1 else None


def _ler_secao(cliente: ClienteAcervo, chave: str, ref: str, seletor: Any) -> dict[str, Any]:
    obra_ref, sep, ancora = ref.partition("#")
    if not sep or not obra_ref.strip() or not ancora.strip():
        raise Recusa(
            2,
            "chave-mal-formada",
            onde="chave",
            recebido=chave,
            regra=REGRA_LER,
            cura="endereço de seção exige <obra>#<âncora>",
            proximo="acervo listar obra",
        )
    resp: RespostaAPI = cliente.ler_secao(obra_ref.strip(), ancora.strip())
    dados = resp.dados if isinstance(resp.dados, Mapping) else {}
    ref_obj = dados.get("referencia") if isinstance(dados.get("referencia"), Mapping) else {}
    obra_canon = str(ref_obj.get("obra") or obra_ref.strip())
    versao = resp.etag or str(ref_obj.get("impressao") or "")
    return _montar_leitura(chave, "secao", f"secao:{obra_canon}#{ancora.strip()}", versao, dados, seletor)


def _ler_obra(cliente: ClienteAcervo, chave: str, ref: str, seletor: Any) -> dict[str, Any]:
    if "#" in ref:
        return _ler_secao(cliente, chave, ref, seletor)
    resp = cliente.ler_obra(ref)
    dados = resp.dados if isinstance(resp.dados, Mapping) else {}
    codigo = str(dados.get("codigo") or ref)
    versao = str(dados.get("versao") or resp.etag or "")
    return _montar_leitura(chave, "obra", f"obra:{codigo}", versao, dados, seletor)


def _ler_conceito(
    cliente: ClienteAcervo,
    chave: str,
    ref: str,
    seletor: Any,
    buscar_ficha_casa: Callable[[str], Mapping[str, Any] | None] | None,
) -> dict[str, Any]:
    codigo = ref.lower() if _RE_CODIGO_CONCEITO.fullmatch(ref) else _buscar_codigo_conceito_por_nome(cliente, ref)
    if codigo is None:
        item_casa = buscar_ficha_casa(chave) if buscar_ficha_casa is not None else None
        if isinstance(item_casa, Mapping) and int(item_casa.get("exit_code") or 0) == 0:
            return dict(item_casa)
        raise Recusa(
            1,
            "chave-inexistente",
            onde="acervo",
            recebido=chave,
            regra=REGRA_LER,
            cura=f"Conceito '{ref}' não encontrado no tesauro.",
            proximo="acervo listar conceito",
            fatos={"chave": chave},
        )
    resp = cliente.ler_conceito(codigo)
    dados = dict(resp.dados) if isinstance(resp.dados, Mapping) else {}
    cod_real = str(dados.get("codigo") or codigo)
    if buscar_ficha_casa is not None:
        ligacoes = _extrair_ligacoes_casa(buscar_ficha_casa(f"conceito:{cod_real}"))
        if ligacoes is not None:
            dados["ligacoes"] = ligacoes
    versao = str(dados.get("versao") or resp.etag or "")
    return _montar_leitura(chave, "conceito", f"conceito:{cod_real}", versao, dados, seletor)


def _ler_um(
    cliente: ClienteAcervo,
    classe: str,
    ref: str,
    seletor: Any,
    buscar_ficha_casa: Callable[[str], Mapping[str, Any] | None] | None,
) -> dict[str, Any]:
    chave = f"{classe}:{ref}"
    try:
        try:
            if classe == "obra":
                return _ler_obra(cliente, chave, ref, seletor)
            if classe == "secao":
                return _ler_secao(cliente, chave, ref, seletor)
            return _ler_conceito(cliente, chave, ref, seletor, buscar_ficha_casa)
        except ErroAPI as exc:
            raise _recusa_da_api(exc, chave=chave, classe=classe) from exc
    except Recusa as rec:
        return {"chave": chave, "exit_code": rec.saida, "recusa": {**rec.campos(), "fatos": dict(rec.fatos)}}


def ler(
    cliente: ClienteAcervo,
    alvos: Sequence[tuple[str, str]],
    seletor: Any,
    *,
    buscar_ficha_casa: Callable[[str], Mapping[str, Any] | None] | None = None,
) -> list[dict[str, Any]]:
    """Lê cada obra, seção ou conceito na API do acervo e devolve um item de lote por alvo."""
    return [_ler_um(cliente, classe, ref, seletor, buscar_ficha_casa) for classe, ref in alvos]
