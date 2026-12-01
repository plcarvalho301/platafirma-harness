"""universo.py — avaliação de universo fechado, cobertura integral, digest e certeza no consultar (story #4383).

Contratos:
- platafirma-casa@referencias/instancias/interface-de-verbo/busca.md, «Obrigações» e «O que trava o contrato»;
- política 0009 (sem volta de release nem visões versionadas);
- política 0012 (leitura do banco casa apenas pelo Retrato do leitor único).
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
MODULOS_COBERTURA_INTEGRAL = frozenset({"casa"})
_RE_DIGEST_V1 = re.compile(r"^v1:[0-9a-f]{64}$")


@dataclass(frozen=True)
class UniversoClasse:
    """Declaração de módulo e fechamento de uma classe lida no Retrato."""

    uuid: str
    classe: str
    modulo: str | None
    universo_fechado: bool | None


@dataclass(frozen=True)
class AvaliacaoUniverso:
    """Resultado da avaliação do universo consultado e da decisão de certeza."""

    modulos: tuple[str, ...]
    fechado: bool
    cobertura_integral: bool
    motivo_varredura: str | None = None

    def como_dict(self) -> dict[str, Any]:
        return {
            "modulos": list(self.modulos),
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
    """Lê `modulo` e `universo_fechado` das classes no Retrato e decide cobertura integral."""
    uuids_unicos = list(dict.fromkeys(str(u) for u in classes_uuids if u))
    omitidas = tuple(dict.fromkeys(str(c) for c in classes_omitidas if c))
    if not uuids_unicos:
        return AvaliacaoUniverso(
            modulos=(),
            fechado=False,
            cobertura_integral=False,
            motivo_varredura="nenhuma classe no plano",
        )

    try:
        linhas = sessao.universo_das_classes(uuids_unicos)
    except Recusa:
        raise
    except Exception as exc:  # noqa: BLE001 - falha de banco ao ler universo_fechado sai 3
        prox = f"busca consultar --classe {classe_slug}" if classe_slug else "busca consultar --classe shape"
        raise Recusa(
            3,
            "banco-indisponivel",
            onde="universo_fechado",
            recebido=classe_slug or uuids_unicos[0],
            regra=REGRA_UNIVERSO,
            cura=f"o banco casa não respondeu ao ler universo_fechado ({type(exc).__name__})",
            proximo=prox,
        ) from None

    por_uuid = _indexar_linhas_universo(linhas)
    infos = [por_uuid[u] for u in uuids_unicos if u in por_uuid]
    modulos = tuple(sorted({i.modulo for i in infos if i.modulo}))

    if len(infos) < len(uuids_unicos):
        return AvaliacaoUniverso(
            modulos=modulos,
            fechado=False,
            cobertura_integral=False,
            motivo_varredura="classe do plano sem declaração de módulo no fichário",
        )

    abertos = sorted({i.modulo or "desconhecido" for i in infos if i.universo_fechado is not True})
    parciais = sorted(
        {
            i.modulo
            for i in infos
            if i.universo_fechado is True and i.modulo not in MODULOS_COBERTURA_INTEGRAL and i.modulo
        }
    )
    todos_fechados = not abertos
    cobertura_integral = todos_fechados and not parciais and not omitidas and all(
        i.modulo in MODULOS_COBERTURA_INTEGRAL for i in infos
    )
    if cobertura_integral:
        return AvaliacaoUniverso(modulos=modulos, fechado=True, cobertura_integral=True)

    return AvaliacaoUniverso(
        modulos=modulos,
        fechado=todos_fechados,
        cobertura_integral=False,
        motivo_varredura=_motivo_varredura(modulos, abertos, parciais, omitidas),
    )


def _indexar_linhas_universo(linhas: Sequence[Mapping[str, Any]]) -> dict[str, UniversoClasse]:
    por_uuid: dict[str, UniversoClasse] = {}
    for ln in linhas:
        uid = str(ln.get("uuid") or "")
        if not uid:
            continue
        mod_raw = ln.get("modulo")
        mod = str(mod_raw).strip() if mod_raw is not None and str(mod_raw).strip() else None
        uf_raw = ln.get("universo_fechado")
        uf = bool(uf_raw) if uf_raw is not None else None
        por_uuid[uid] = UniversoClasse(
            uuid=uid,
            classe=str(ln.get("classe") or ""),
            modulo=mod,
            universo_fechado=uf,
        )
    return por_uuid


def _motivo_varredura(
    modulos: Sequence[str],
    abertos: Sequence[str],
    parciais: Sequence[str],
    omitidas: Sequence[str] = (),
) -> str:
    if len(modulos) > 1:
        return f"módulos mistos ({', '.join(modulos)})"
    if abertos:
        return f"módulo aberto ({', '.join(abertos)})"
    if parciais:
        return f"fichas parciais no fichário (módulo {', '.join(parciais)})"
    if omitidas:
        return "cobertura parcial por acesso (classes filhas fora do escopo)"
    return "cobertura parcial no fichário"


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
