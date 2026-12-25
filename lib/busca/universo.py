"""universo.py — avaliação de universo fechado, cobertura integral, digest e certeza no consultar (story #4383).

Contratos:
- platafirma-casa@referencias/instancias/interface-de-verbo/busca.md, «Obrigações» e «O que trava o contrato»;
- política 0009 (sem volta de release nem visões versionadas);
- política 0012 (leitura do banco casa apenas pelo Retrato do leitor único);
- padrao-de-interface:soquete-do-leitor, operação alcance: quem diz onde a classe mora é o leitor.
"""
from __future__ import annotations

import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cliente_io.recusa import Recusa

from . import catalogo_db as casa_db
from .pedido import Pedido

REGRA_UNIVERSO = "interface-de-verbo:busca §Obrigações"
_RE_DIGEST_V1 = re.compile(r"^v1:[0-9a-f]{64}$")


@dataclass(frozen=True)
class UniversoClasse:
    """Onde uma classe mora e o que a falta de ficha dela prova, pelo que o leitor único respondeu."""

    uuid: str
    classe: str
    morada: str
    universo_fechado: bool
    fichario_inteiro: bool


@dataclass(frozen=True)
class AvaliacaoUniverso:
    """Resultado da avaliação do universo consultado e da decisão de certeza."""

    moradas: tuple[str, ...]
    fechado: bool
    cobertura_integral: bool
    motivo_varredura: str | None = None

    def como_dict(self) -> dict[str, Any]:
        return {
            "moradas": list(self.moradas),
            "fechado": self.fechado,
            "cobertura_integral": self.cobertura_integral,
        }


def validar_digest_legivel(
    digest: str | None,
    *,
    classe: str | None = None,
    termo: str | None = None,
) -> str:
    """Confere se o digest do universo está presente e legível (`v1:<sha256>`).

    Sem digest legível, recusa com saída 5 (indeterminável), nunca vazio nem afirmativa.
    """
    bruto = "" if digest is None else str(digest).strip()
    if not bruto or not _RE_DIGEST_V1.match(bruto):
        if classe:
            prox = f"busca consultar --classe {classe}"
        elif termo:
            prox = f"busca consultar {shlex.quote(termo)}"
        else:
            prox = "busca consultar --classe shape"
        raise Recusa(
            5,
            "digest-ilegivel",
            onde="digest",
            recebido=bruto or "<ausente>",
            regra=REGRA_UNIVERSO,
            cura="o digest do universo está ausente ou ilegível; confira o banco casa antes de confiar na consulta",
            proximo=prox,
        )
    return bruto


def descrever_condicao_pedido(ped: Pedido, *, condicao_nome: Mapping[str, Any] | None = None) -> str:
    """Monta descrição legível e determinística da condição consultada."""
    if condicao_nome is not None:
        chaves = ", ".join(str(c) for c in (condicao_nome.get("chaves") or ()))
        return f"ligada a {chaves}" if chaves else str(condicao_nome.get("qualificador") or "condição")

    partes: list[str] = []
    for p in ped.propriedades:
        partes.append(f"{p.propriedade}={p.valor}")
    for sp in ped.faltas_propriedade:
        if sp.valor is not None:
            partes.append(f"sem {sp.propriedade}={sp.valor}")
        else:
            partes.append(f"sem {sp.propriedade}")
    for g in ped.ligacoes:
        pref = "chegada:" if g.sentido == "chegada" else ""
        suf = f"/{g.passos}" if g.passos > 1 else ""
        partes.append(f"ligação {pref}{g.propriedade}{suf}={g.alvo}")
    for sg in ped.faltas_ligacao:
        pref = "chegada:" if sg.sentido == "chegada" else ""
        alvo_s = f"={sg.alvo}" if sg.alvo is not None else ""
        partes.append(f"sem ligação {pref}{sg.propriedade}{alvo_s}")
    if ped.estado is not None:
        partes.append(f"estado={ped.estado}")
    if ped.filhas:
        partes.append("com filhas")
    return " e ".join(partes) if partes else "sem filtros"


def avaliar_universo(
    sessao: casa_db.SessaoLeitura,
    classes_uuids: Sequence[str],
    *,
    classe_slug: str | None = None,
    classes_omitidas: Sequence[str] = (),
) -> AvaliacaoUniverso:
    """Pergunta ao leitor onde moram as classes e decide se a falta de ficha prova a inexistência."""
    uuids_unicos = list(dict.fromkeys(str(u) for u in classes_uuids if u))
    omitidas = tuple(dict.fromkeys(str(c) for c in classes_omitidas if c))
    if not uuids_unicos:
        return AvaliacaoUniverso(
            moradas=(),
            fechado=False,
            cobertura_integral=False,
            motivo_varredura="nenhuma classe no plano",
        )

    try:
        linhas = sessao.universo_das_classes(uuids_unicos)
    except Recusa:
        raise
    except Exception as exc:  # noqa: BLE001 - falha ao perguntar onde a classe mora sai 3
        prox = f"busca consultar --classe {classe_slug}" if classe_slug else "busca consultar --classe shape"
        raise Recusa(
            3,
            "banco-indisponivel",
            onde="alcance",
            recebido=classe_slug or uuids_unicos[0],
            regra=REGRA_UNIVERSO,
            cura=f"o leitor único não disse onde a classe mora ({type(exc).__name__})",
            proximo=prox,
        ) from None

    por_uuid = _indexar_linhas_universo(linhas)
    infos = [por_uuid[u] for u in uuids_unicos if u in por_uuid]
    moradas = tuple(sorted({i.morada for i in infos}))

    if len(infos) < len(uuids_unicos):
        return AvaliacaoUniverso(
            moradas=moradas,
            fechado=False,
            cobertura_integral=False,
            motivo_varredura="o leitor não disse onde mora alguma classe do plano",
        )

    parciais = [i.classe for i in infos if not i.fichario_inteiro]
    motivo: str | None = None
    if parciais:
        motivo = f"o fichário não guarda todas as instâncias de {', '.join(sorted(parciais))}"
    elif omitidas:
        motivo = "cobertura parcial por acesso (classes filhas fora do escopo)"
    return AvaliacaoUniverso(
        moradas=moradas,
        fechado=all(i.universo_fechado for i in infos),
        cobertura_integral=motivo is None,
        motivo_varredura=motivo,
    )


def _indexar_linhas_universo(linhas: Sequence[Mapping[str, Any]]) -> dict[str, UniversoClasse]:
    por_uuid: dict[str, UniversoClasse] = {}
    for ln in linhas:
        uid = str(ln.get("uuid") or "")
        if not uid:
            continue
        por_uuid[uid] = UniversoClasse(
            uuid=uid,
            classe=str(ln.get("classe") or ""),
            morada=str(ln.get("morada") or ""),
            universo_fechado=ln.get("universo_fechado") is True,
            fichario_inteiro=ln.get("fichario_inteiro") is True,
        )
    return por_uuid


def montar_certeza(
    avaliacao: AvaliacaoUniverso,
    *,
    total: int,
    classe: str,
    condicao: str,
    digest: str,
) -> dict[str, Any] | None:
    """Decide entre afirmativa de inexistência e negativa com varredura quando `total == 0`."""
    if total != 0:
        return None
    digest_ok = validar_digest_legivel(digest, classe=classe)
    if avaliacao.fechado and avaliacao.cobertura_integral:
        return {
            "tipo": "afirmativa-de-inexistencia",
            "classe": classe,
            "condicao": condicao,
            "digest": digest_ok,
            "varredura": None,
            "mensagem": (
                f"afirmativa de inexistência: nenhuma ficha em {classe} cumpre {condicao} · digest {digest_ok}"
            ),
        }
    varredura = avaliacao.motivo_varredura or "cobertura parcial no fichário"
    return {
        "tipo": "negativa-com-varredura",
        "classe": classe,
        "condicao": condicao,
        "digest": digest_ok,
        "varredura": varredura,
        "mensagem": f"negativa com varredura: 0 fichas em {classe} ({varredura}) · digest {digest_ok}",
    }
