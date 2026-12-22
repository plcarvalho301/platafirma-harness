"""portoes — conferência de `aceita` e `alcanca` na vista de alcance compilada (card #4941)."""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

import yaml
from cliente_io.leitor import sanitizar_recebido
from cliente_io.recusa import Recusa

from .casamento import eh_chave_regua_prosa
from .tipos import (
    CHAVE_FIGURA_INLINE,
    CLASSE_PROSA_INLINE,
    CLASSES_SEM_DOCUMENTO_DA_CASA,
    PedidoVerificacao,
    VistaVerificar,
)

_REGRA_PORTOES = "ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?"


def _caminho_vista_padrao() -> Path:
    override = (os.environ.get("PF_PROJECOES_DIR") or "").strip()
    if override:
        proj = Path(override) / "current" / "vista-alcance.yaml"
    else:
        prod_raiz = (
            os.environ.get("PROD_RAIZ")
            or os.environ.get("PF_RELEASE_RAIZ")
            or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
            or "/opt/platafirma"
        ).strip()
        proj = Path(prod_raiz) / "projecoes" / "current" / "vista-alcance.yaml"
    if proj.is_file():
        return proj
    return Path(__file__).resolve().parents[2] / "registro" / "vista-alcance.yaml"


def _registrar_classes_dono(
    donos: dict[str, str],
    classes: object,
    verbo: str,
) -> None:
    if not isinstance(classes, list):
        return
    for item in classes:
        classe = str(item).strip()
        if classe and classe != "*":
            donos.setdefault(classe, verbo)


def _coletar_donos_outros_verbos(donos: dict[str, str], outros: object) -> None:
    if not isinstance(outros, Mapping):
        return
    for nome_verbo, cfg in outros.items():
        if not isinstance(cfg, Mapping):
            continue
        verbo = str(nome_verbo).strip().lower()
        if not verbo:
            continue
        _registrar_classes_dono(donos, cfg.get("classes"), verbo)
        moradas = cfg.get("moradas")
        if isinstance(moradas, list):
            for morada in moradas:
                if isinstance(morada, Mapping):
                    _registrar_classes_dono(donos, morada.get("classes"), verbo)


def _coletar_donos_casa(donos: dict[str, str], bloco_casa: object) -> None:
    if not isinstance(bloco_casa, Mapping):
        return
    verbo_casa = str(bloco_casa.get("verbo_dono") or "casa").strip().lower() or "casa"
    caps = bloco_casa.get("capacidades")
    if isinstance(caps, Mapping):
        for lista_classes in caps.values():
            _registrar_classes_dono(donos, lista_classes, verbo_casa)
    _registrar_classes_dono(donos, bloco_casa.get("classes_legadas_escrita"), verbo_casa)


def _coletar_donos_da_vista(
    bruto: Mapping[object, object],
    verbos_aceitam: set[str],
    alcance_por_verbo: Mapping[str, frozenset[str]],
) -> dict[str, str]:
    donos: dict[str, str] = {}
    for verbo in sorted(verbos_aceitam):
        for classe in sorted(alcance_por_verbo.get(verbo, frozenset())):
            if classe != "*":
                donos.setdefault(classe, verbo)
    _coletar_donos_outros_verbos(donos, bruto.get("outros_verbos"))
    _coletar_donos_casa(donos, bruto.get("casa"))
    return donos


def carregar_vista_verificar(caminho: Path | None = None) -> VistaVerificar:
    """Lê o bloco `verificar` e o mapa de verbos donos da vista de alcance."""
    arq = caminho or _caminho_vista_padrao()
    try:
        bruto = yaml.safe_load(arq.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="vista-alcance",
            recebido=sanitizar_recebido(arq),
            regra=_REGRA_PORTOES,
            cura=f"não foi possível ler a vista de alcance ({exc})",
        ) from exc

    if not isinstance(bruto, Mapping) or not isinstance(bruto.get("verificar"), Mapping):
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="vista-alcance",
            recebido=sanitizar_recebido(arq),
            regra=_REGRA_PORTOES,
            cura="bloco `verificar` ausente ou mal formado em registro/vista-alcance.yaml",
        )

    bloco = bruto["verificar"]
    verbos_aceitam: set[str] = set()
    alcance_por_verbo: dict[str, frozenset[str]] = {}

    for nome_verbo, cfg in bloco.items():
        if not isinstance(cfg, Mapping):
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="vista-alcance",
                recebido=sanitizar_recebido(nome_verbo),
                regra=_REGRA_PORTOES,
                cura="entrada mal formada no bloco `verificar` de registro/vista-alcance.yaml",
            )
        verbo = str(nome_verbo).strip().lower()
        if cfg.get("aceita"):
            verbos_aceitam.add(verbo)
        classes = cfg.get("alcanca") or []
        if not isinstance(classes, list):
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="vista-alcance",
                recebido=sanitizar_recebido(verbo),
                regra=_REGRA_PORTOES,
                cura="campo `alcanca` deve ser lista no bloco `verificar`",
            )
        alcance_por_verbo[verbo] = frozenset(str(c).strip() for c in classes if str(c).strip())

    donos_por_classe = _coletar_donos_da_vista(bruto, verbos_aceitam, alcance_por_verbo)

    return VistaVerificar(
        verbos_aceitam=frozenset(verbos_aceitam),
        alcance_por_verbo=alcance_por_verbo,
        donos_por_classe=donos_por_classe,
    )


def classe_da_chave(chave: str) -> str:
    """Extrai a classe de uma chave canônica `<classe>:<slug>`."""
    return chave.split(":", 1)[0].strip()


def _localizar_verbo_dono(
    classe: str,
    verbo_atual: str,
    vista: VistaVerificar,
) -> str | None:
    for verbo in sorted(vista.verbos_aceitam):
        if verbo == verbo_atual:
            continue
        if classe in vista.alcance_por_verbo.get(verbo, frozenset()):
            return verbo
    dono = vista.donos_por_classe.get(classe)
    if dono and dono != verbo_atual:
        return dono
    return None


def _confere_documento_da_casa(pedido: PedidoVerificacao, alvo: str, classe: str) -> bool:
    """Régua de prosa sobre documento fichado é de `casa`, mesmo na classe que outro verbo confere no servido."""
    return (
        pedido.verbo == "casa"
        and bool(pedido.reguas)
        and all(eh_chave_regua_prosa(r) for r in pedido.reguas)
        and classe not in CLASSES_SEM_DOCUMENTO_DA_CASA
        and not alvo.endswith(":*")
    )


def conferir_portoes(pedido: PedidoVerificacao, vista: VistaVerificar) -> str:
    """Confere `aceita` e `alcanca` do verbo para os alvos do pedido e devolve a classe única."""
    if pedido.verbo not in vista.verbos_aceitam:
        raise Recusa(
            2,
            "ato-nao-aceito",
            onde="verbo",
            recebido=sanitizar_recebido(pedido.verbo),
            regra=_REGRA_PORTOES,
            cura=f"o verbo '{pedido.verbo}' não declara ligação aceita para ato:verificar",
            proximo="casa verificar <alvo> --regua <regua>",
        )

    alcance = vista.alcance_por_verbo.get(pedido.verbo, frozenset())
    alvos_checar = pedido.alvos or ((pedido.alvo,) if pedido.alvo else ())
    classes: list[str] = []
    for alvo in alvos_checar:
        classe = classe_da_chave(alvo)
        if (
            "*" not in alcance
            and classe not in alcance
            and not (
                pedido.verbo == "casa"
                and (classe == CLASSE_PROSA_INLINE or alvo == CHAVE_FIGURA_INLINE)
            )
            and not (pedido.substrato and alvo == f"{pedido.substrato}:*")
            and not _confere_documento_da_casa(pedido, alvo, classe)
        ):
            dono = _localizar_verbo_dono(classe, pedido.verbo, vista)
            if dono:
                cura = (
                    f"o verbo '{pedido.verbo}' não alcança a classe '{classe}'; "
                    f"o verbo dono dessa classe é '{dono}'"
                )
                proximo = f"{dono} verificar {alvo}"
            else:
                cura = f"o verbo '{pedido.verbo}' não alcança a classe '{classe}'"
                proximo = f"{pedido.verbo} verificar <alvo-alcançado>"
            raise Recusa(
                1,
                "classe-fora-do-verbo",
                onde="alvo",
                recebido=sanitizar_recebido(alvo),
                regra=_REGRA_PORTOES,
                cura=cura,
                proximo=proximo,
            )
        if classe not in classes:
            classes.append(classe)

    if len(classes) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="alvo",
            recebido=sanitizar_recebido(", ".join(alvos_checar)),
            regra=_REGRA_PORTOES,
            cura="múltiplos alvos na mesma chamada devem pertencer à mesma classe",
            proximo=f"{pedido.verbo} verificar <alvo> --regua <regua>",
        )

    return classes[0]
