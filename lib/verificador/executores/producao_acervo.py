"""producao_acervo — verificadores de produção do acervo e de cópias via `api:acervo`.

Consulta exclusivamente `ClienteAcervo` (`saude`, `listar_conferencias`) e o contrato
OpenAPI publicado em `platafirma-conhecimento/ofertas/api/acervo.yaml`, sem abrir banco
antigo nem rotas legadas. Indisponibilidade da API ou do contrato devolve saída 5
(`indeterminavel`), nunca `conforme`.
"""
from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from acervo.cliente import ClienteAcervo, ErroAPI
from cliente_io.recusa import Recusa
from raizes import release, release_raiz

from ..agregador import agregar_vereditos
from ..emissao import resolver_versao_servico_real
from ..tipos import (
    SERVICO_ACERVO,
    AlvoColhido,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    NaoJulgado,
    PedidoVerificacao,
    QuesitoResolvido,
    ReguaCasada,
    ReguaFicha,
    ResultadoJulgamento,
    VereditoEmitido,
    VereditoItem,
)

_REGRA_ACERVO = "ato:verificar §Como o veredito se forma?"
_SAIDA_INDETERMINAVEL = 5
_SAIDA_FORMA = 2
_SUBSTRATOS_COPIA = ("banco", "indice", "balde")
ROTAS_CONTRATO_ACERVO = (
    "/health",
    "/api/obras",
    "/api/arquivos",
    "/api/tesauro/conceitos",
    "/api/tesauro/conferencias",
    "/api/tesauro/mudancas",
)


def _recusa_indisponivel(onde: str, recebido: str, detalhe: str, proximo: str) -> Recusa:
    return Recusa(
        _SAIDA_INDETERMINAVEL,
        "indeterminavel",
        onde=onde,
        recebido=recebido,
        regra=_REGRA_ACERVO,
        cura=f"dependência indisponível durante a verificação: {detalhe}",
        proximo=proximo,
    )


def caminho_contrato_acervo(raiz_release: Path | None = None) -> Path | None:
    """Localiza `ofertas/api/acervo.yaml` na release vigente de `platafirma-conhecimento`."""
    override = (os.environ.get("PF_CONTRATO_ACERVO") or "").strip()
    if override:
        p = Path(override)
        return p if p.is_file() else None
    base = raiz_release or release()
    for cand in (
        base / "conhecimento" / "ofertas" / "api" / "acervo.yaml",
        base / "platafirma-conhecimento" / "ofertas" / "api" / "acervo.yaml",
        release_raiz() / "platafirma-conhecimento" / "current" / "ofertas" / "api" / "acervo.yaml",
    ):
        if cand.is_file():
            return cand
    return None


def ler_contrato_acervo(raiz_release: Path | None = None) -> dict[str, Any]:
    """Lê e valida a estrutura básica do contrato OpenAPI em `ofertas/api/acervo.yaml`."""
    arq = caminho_contrato_acervo(raiz_release)
    if arq is None:
        raise OSError("contrato ofertas/api/acervo.yaml ausente na release")
    import yaml

    doc = yaml.safe_load(arq.read_text(encoding="utf-8"))
    if not isinstance(doc, Mapping) or not isinstance(doc.get("paths"), Mapping):
        raise ValueError(f"contrato {arq} sem seção paths")
    return dict(doc)


def _carregar_contrato(onde: str, alvo: str, proximo: str) -> Mapping[str, Any]:
    try:
        return ler_contrato_acervo()
    except Exception as exc:
        raise _recusa_indisponivel(onde, alvo, f"contrato api:acervo ilegível: {exc}", proximo) from exc


def _montar_item_acervo(
    alvo_chave: str,
    apontamentos: Sequence[Apontamento],
    regua_casada: ReguaCasada,
) -> VereditoItem:
    tem_bloq = any(a.severidade == "bloqueante" for a in apontamentos)
    return VereditoItem(
        alvo=alvo_chave,
        resultado="nao" if tem_bloq else "sim",
        constatacao="divergente" if tem_bloq else "conforme",
        apontamentos=tuple(apontamentos),
        modo="enquadrou",
        quesito=", ".join(regua_casada.chaves),
        motor=SERVICO_ACERVO,
        versao_servico=resolver_versao_servico_real(),
        versao_regua="+".join(f"{r.chave}@{r.versao}" for r in regua_casada.reguas),
    )


def _extrair_saude(cli: ClienteAcervo, onde: str, alvo: str, proximo: str) -> Mapping[str, Any]:
    try:
        dados = cli.saude().dados
    except ErroAPI as exc:
        raise _recusa_indisponivel(onde, alvo, f"api:acervo não respondeu em /health: {exc}", proximo) from exc
    if not isinstance(dados, Mapping):
        raise _recusa_indisponivel(onde, alvo, "resposta inválida em /health de api:acervo", proximo)
    return dados


def _saude_guarda_ok(saude: Mapping[str, Any]) -> bool:
    if "guarda_ok" in saude:
        return bool(saude["guarda_ok"])
    guarda = saude.get("guarda")
    return bool(guarda.get("ok")) if isinstance(guarda, Mapping) else False


def _verificar_acervo(
    regua_casada: ReguaCasada,
    cli: ClienteAcervo,
) -> list[VereditoItem]:
    contrato = _carregar_contrato("acervo", "acervo:*", "acervo verificar acervo")
    saude = _extrair_saude(cli, "acervo", "acervo:*", "acervo verificar acervo")
    try:
        confs_raw = cli.listar_conferencias().dados
    except ErroAPI as exc:
        raise _recusa_indisponivel(
            "acervo", "acervo:*", f"falha ao ler /api/tesauro/conferencias: {exc}", "acervo verificar acervo"
        ) from exc

    apontamentos: list[Apontamento] = []
    versao_esquema = str(saude.get("versao_esquema") or "").strip()
    guarda_ok = _saude_guarda_ok(saude)
    if not (bool(saude.get("ok")) and guarda_ok and versao_esquema):
        motivo = str(saude.get("motivo") or f"ok={saude.get('ok')}, guarda_ok={guarda_ok}, esquema={versao_esquema or 'ausente'}")
        apontamentos.append(
            Apontamento(
                item="AC1",
                alvo="acervo:*",
                lugar="api:acervo/health",
                exigencia=f"serviço do acervo fora de saúde: {motivo}",
                severidade="bloqueante",
                cura="verifique stack:acervo com ops verificar instancia stack:acervo --regua declarado",
            )
        )

    paths = contrato.get("paths") if isinstance(contrato.get("paths"), Mapping) else {}
    faltando = [r for r in ROTAS_CONTRATO_ACERVO if r not in paths]
    if faltando:
        apontamentos.append(
            Apontamento(
                item="AC2",
                alvo="acervo:*",
                lugar="ofertas/api/acervo.yaml",
                exigencia=f"contrato publicado sem rotas obrigatórias: {', '.join(faltando)}",
                severidade="bloqueante",
                cura="atualize ofertas/api/acervo.yaml na release de platafirma-conhecimento",
            )
        )

    confs = confs_raw.get("itens") if isinstance(confs_raw, Mapping) else (confs_raw if isinstance(confs_raw, list) else [])
    for conf in confs or ():
        if not isinstance(conf, Mapping):
            continue
        total = int(conf.get("total") or 0)
        if total <= 0:
            continue
        bloq = bool(conf.get("bloqueante"))
        regra = str(conf.get("regra") or conf.get("slug") or "tesauro")
        if bloq:
            apontamentos.append(
                Apontamento(
                    item=regra,
                    alvo="acervo:*",
                    lugar=f"api:acervo/tesauro/conferencias/{conf.get('slug') or regra}",
                    exigencia=f"conferência bloqueante {regra} acusou {total} achado(s)",
                    severidade="bloqueante",
                    cura=f"leia acervo ler conferencia:{conf.get('slug') or regra} e corrija os achados",
                )
            )

    return [_montar_item_acervo("acervo:*", apontamentos, regua_casada)]


def _substratos_pedidos_copia(alvos: Sequence[str]) -> list[str]:
    pedidos: list[str] = []
    for chave in alvos:
        sub = chave.split(":", 1)[1] if ":" in chave else "*"
        if sub == "*":
            for s in _SUBSTRATOS_COPIA:
                if s not in pedidos:
                    pedidos.append(s)
        elif sub not in pedidos:
            pedidos.append(sub)
    return pedidos


def _verificar_copia(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    cli: ClienteAcervo,
) -> list[VereditoItem]:
    pedidos = _substratos_pedidos_copia(pedido.alvos)
    contrato = _carregar_contrato("copia", pedido.alvos[0], "acervo verificar copia")
    saude = _extrair_saude(cli, "copia", pedido.alvos[0], "acervo verificar copia")
    versao_esquema = str(saude.get("versao_esquema") or "").strip()
    guarda_ok = _saude_guarda_ok(saude)
    ok_geral = bool(saude.get("ok"))
    paths = contrato.get("paths") if isinstance(contrato.get("paths"), Mapping) else {}

    itens: list[VereditoItem] = []
    for sub in pedidos:
        alvo_chave = f"copia:{sub}"
        apontamentos: list[Apontamento] = []
        if sub == "banco" and not (ok_geral and versao_esquema):
            apontamentos.append(
                Apontamento(
                    item="COP1",
                    alvo=alvo_chave,
                    lugar="api:acervo/health",
                    exigencia=f"banco do acervo fora de saúde (ok={ok_geral}, esquema={versao_esquema or 'ausente'})",
                    severidade="bloqueante",
                    cura="verifique stack:acervo e banco:acervo",
                )
            )
        elif sub == "balde" and not (guarda_ok and "/api/arquivos" in paths):
            apontamentos.append(
                Apontamento(
                    item="COP2",
                    alvo=alvo_chave,
                    lugar="api:acervo/health",
                    exigencia=f"guarda do acervo fora de saúde (guarda_ok={guarda_ok})",
                    severidade="bloqueante",
                    cura="verifique stack:acervo e o serviço acervo-balde",
                )
            )
        itens.append(_montar_item_acervo(alvo_chave, apontamentos, regua_casada))
    return itens


def executar_producao_acervo(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    regua_casada: ReguaCasada,
    *,
    ambiente: AmbienteVerificacao,
) -> VereditoEmitido:
    """Executa verificações de produção de `acervo` e `copia` exclusivamente via `api:acervo`."""
    try:
        cli = ClienteAcervo(prazo_s=max(1.0, float(ambiente.prazo_s)))
    except ErroAPI as exc:
        raise _recusa_indisponivel(
            classe_alvo, pedido.alvos[0], str(exc), f"acervo verificar {classe_alvo}"
        ) from exc

    if classe_alvo == "acervo":
        itens = _verificar_acervo(regua_casada, cli)
    elif classe_alvo == "copia":
        itens = _verificar_copia(pedido, regua_casada, cli)
    else:
        raise Recusa(
            _SAIDA_FORMA,
            "regua-incompativel",
            onde="alvo",
            recebido=classe_alvo,
            regra=_REGRA_ACERVO,
            cura=f"executor de produção do acervo não suporta a classe '{classe_alvo}'",
        )

    alvos_verif = tuple(
        AlvoVerificado(
            chave=chave,
            classe=classe_alvo,
            slug=chave.split(":", 1)[1] if ":" in chave else chave,
            versao="producao",
        )
        for chave in pedido.alvos
    )
    return agregar_vereditos(regua_casada, alvos_verif, tuple(itens), ambiente)


class JulgadorProducaoAcervo:
    """Adaptador `JulgadorProtocol` para verificações de produção de acervo e cópia."""

    def __init__(self, ambiente: AmbienteVerificacao) -> None:
        self._ambiente = ambiente

    def julgar(self, quesito: QuesitoResolvido, alvo: AlvoColhido) -> ResultadoJulgamento:
        regua = ReguaFicha(
            chave=quesito.chave,
            forma=quesito.forma,
            sobre=quesito.trata_de,
            contra_o_que=quesito.contra_o_que,
            garantido_por=quesito.apoia_se_em or SERVICO_ACERVO,
            versao=quesito.versao,
            itens=quesito.itens,
        )
        rc = ReguaCasada(
            forma=quesito.forma,
            servico=quesito.apoia_se_em or SERVICO_ACERVO,
            reguas=(regua,),
            contra_o_que=quesito.contra_o_que,
        )
        pedido = PedidoVerificacao(alvos=(alvo.chave_canonica,), reguas=(quesito.chave,))
        emitido = executar_producao_acervo(pedido, alvo.classe, rc, ambiente=self._ambiente)
        abst = ("inconclusivo",) if emitido.resultado == "nao-sei" else ()
        return ResultadoJulgamento(
            servico=emitido.motor or SERVICO_ACERVO,
            versao_servico=resolver_versao_servico_real(),
            apontamentos=emitido.apontamentos,
            nao_julgados=tuple(NaoJulgado(item=nj) for nj in emitido.nao_julgados),
            abstencoes_bloqueantes=abst,
            modo="enquadrou",
            metodo="deterministico",
        )
