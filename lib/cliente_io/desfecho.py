"""Emissor único de desfechos de verbo (stdlib pura no caminho do ar, story #4629).

Recebe código, fatos, verbo e ato (e opcionalmente a saída antiga), resolve classe,
saída numérica, escopo, destino (`dispara`) e deixas a partir do retrato imutável
`projecoes/current/desfechos.json` (carregado uma vez por processo, com compilação
local na bancada quando o retrato ainda não foi promovido), e emite o contrato
aditivo em `--json` (sucesso) e na última linha de `stderr` (falha), sem alterar
a primeira linha de `stdout` em texto e sem frase de controle colada na cura.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

CLASSES_SAIDA: dict[int, str] = {
    0: "fez",
    1: "engano",
    2: "erro",
    3: "quebra",
    4: "bloqueio",
    5: "indeterminavel",
}
MAPA_PADRAO_RESERVA: dict[str, str | None] = {
    "fez": None,
    "engano": None,
    "erro": None,
    "quebra": "parada:anomalia",
    "bloqueio": "parada:negacao-expressa",
    "indeterminavel": None,
}
CAMPOS_ERRO: tuple[str, ...] = ("codigo", "onde", "recebido", "regra", "cura", "proximo")
TETO_RECEBIDO = 200
VERSAO_RETRATO = 1
_RE_MARCADOR = re.compile(r"\{([a-zA-Z0-9_-]+)\}")

@dataclass(frozen=True, slots=True)
class _RetratoCarregado:
    dados: dict[str, Any] | None
    motivo_falha: str = ""


_CACHE_RETRATO: dict[tuple[str, str], _RetratoCarregado] = {}


def limpar_cache_retrato() -> None:
    """Limpa o cache em processo do retrato de desfechos."""
    _CACHE_RETRATO.clear()


def cortar_valor(valor: object, teto: int = TETO_RECEBIDO) -> str:
    """Corta um valor no teto seguro de caracteres."""
    texto = "" if valor is None else str(valor)
    return texto if len(texto) <= teto else texto[: teto - 1] + "…"


@dataclass(frozen=True, slots=True)
class PedidoDesfecho:
    """Entrada estruturada para resolução e emissão de um desfecho."""

    codigo: str
    verbo: str = ""
    ato: str = ""
    fatos: Mapping[str, Any] = field(default_factory=dict)
    saida_antiga: int | None = None
    onde: str = ""
    recebido: str = ""
    regra_reserva: str = ""
    cura_reserva: str = ""
    proximo_reserva: str = ""


@dataclass(frozen=True, slots=True)
class DesfechoResolvido:
    """Desfecho completo com camada de máquina estável e deixas de orientação."""

    saida: int
    classe_saida: str
    escopo: str
    codigo: str
    dispara: str | None
    fatos: dict[str, Any]
    diagnostico: str
    onde: str
    recebido: str
    regra: str
    cura: str
    proximo: str
    codigo_erro: str
    contorno: str | None = None

    def bloco_desfecho(self) -> dict[str, Any]:
        """Devolve o bloco aditivo canônico `desfecho` (camada de máquina)."""
        return {
            "saida": self.saida,
            "classe_saida": self.classe_saida,
            "escopo": self.escopo,
            "codigo": self.codigo,
            "dispara": self.dispara,
            "fatos": dict(self.fatos),
        }

    def campos_erro(self) -> dict[str, str]:
        """Devolve os seis campos de orientação na ordem canônica."""
        valores = (self.codigo_erro, self.onde, self.recebido, self.regra, self.cura, self.proximo)
        return dict(zip(CAMPOS_ERRO, valores, strict=True))

    def envelope_erro(
        self,
        erros_extras: Sequence[Mapping[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Monta o JSON aditivo `{"desfecho": ..., "erro": ..., "erros": [...]}`."""
        prim = self.campos_erro()
        lista = [dict(e) for e in erros_extras] if erros_extras else [prim]
        if not lista:
            lista = [prim]
        return {
            "desfecho": self.bloco_desfecho(),
            "erro": lista[0],
            "erros": lista,
        }

    def linha_legivel(self) -> str:
        """Renderiza uma linha humana de diagnóstico antes do JSON em stderr."""
        if self.diagnostico:
            cab = f"{self.escopo}:{self.codigo}"
            detalhe = f" — {self.cura}" if self.cura else ""
            return f"{cab}: {self.diagnostico}{detalhe}"
        campos = self.campos_erro()
        return " · ".join(f"{c}: {campos[c]}" for c in CAMPOS_ERRO)


def _caminho_retrato_padrao(env: Mapping[str, str] | None = None) -> Path:
    amb = os.environ if env is None else env
    override = (amb.get("PF_PROJECOES_DIR") or "").strip()
    if override:
        return Path(override) / "current" / "desfechos.json"
    prod_raiz = (
        amb.get("PROD_RAIZ")
        or amb.get("PF_RELEASE_RAIZ")
        or amb.get("PLATAFIRMA_RELEASE_RAIZ")
        or "/opt/platafirma"
    ).strip()
    return Path(prod_raiz) / "projecoes" / "current" / "desfechos.json"


def _ler_json_retrato(caminho: Path) -> _RetratoCarregado:
    try:
        bruto = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _RetratoCarregado(None, f"retrato ilegível: {exc}")
    if not isinstance(bruto, dict):
        return _RetratoCarregado(None, "raiz do retrato não é objeto JSON")
    versao = bruto.get("versao_formato")
    if versao is not None and versao != VERSAO_RETRATO:
        return _RetratoCarregado(None, f"versao_formato={versao!r} desconhecida")
    if not isinstance(bruto.get("escopos"), Mapping):
        return _RetratoCarregado(None, "mapa escopos ausente no retrato")
    return _RetratoCarregado(bruto)


def _compilar_local_bancada(arvore: Path) -> _RetratoCarregado:
    if not (arvore / "registro" / "desfechos" / "mapa-padrao-de-destino.yaml").is_file():
        return _RetratoCarregado(None, "mapa padrão de desfechos ausente na árvore local")
    try:
        from projecoes.compilador import VERBOS_COM_GATILHO
        from projecoes.desfechos import ErroCompilacaoDesfechos, compilar_desfechos
    except ImportError as exc:
        return _RetratoCarregado(None, f"compilador local indisponível: {exc}")
    try:
        dados = compilar_desfechos(arvore, verbos_compilados=VERBOS_COM_GATILHO)
    except ErroCompilacaoDesfechos as exc:
        return _RetratoCarregado(None, f"falha ao compilar desfechos locais: {exc}")
    return _RetratoCarregado(dados)


def carregar_retrato(
    *,
    caminho_retrato: Path | str | None = None,
    arvore: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """Lê o retrato compilado uma vez por processo, com reserva local na bancada."""
    caminho = Path(caminho_retrato) if caminho_retrato is not None else _caminho_retrato_padrao(env)
    arvore_eff = Path(arvore) if arvore is not None else Path(__file__).resolve().parents[2]
    chave_cache = (str(caminho), str(arvore_eff))
    if chave_cache in _CACHE_RETRATO:
        return _CACHE_RETRATO[chave_cache].dados

    if caminho.exists():
        res = _ler_json_retrato(caminho)
        _CACHE_RETRATO[chave_cache] = res
        return res.dados

    if caminho_retrato is not None:
        _CACHE_RETRATO[chave_cache] = _RetratoCarregado(None, f"retrato ausente em {caminho}")
        return None

    res_local = _compilar_local_bancada(arvore_eff)
    _CACHE_RETRATO[chave_cache] = res_local
    return res_local.dados


def _interpolar_diagnostico(molde: str, fatos: Mapping[str, Any]) -> str:
    if not molde:
        return ""

    def _trocar(match: re.Match[str]) -> str:
        chave = match.group(1)
        val = fatos.get(chave)
        return str(val) if val is not None and str(val) != "" else match.group(0)

    return _RE_MARCADOR.sub(_trocar, molde)


def _interpolar_proximo(molde: str, fatos: Mapping[str, Any]) -> str:
    if not molde:
        return ""
    faltou = False

    def _trocar(match: re.Match[str]) -> str:
        nonlocal faltou
        chave = match.group(1)
        val = fatos.get(chave)
        if val is None or str(val) == "":
            faltou = True
            return ""
        return str(val)

    resultado = _RE_MARCADOR.sub(_trocar, molde)
    return "" if faltou else resultado


def _montar_fatos(ped: PedidoDesfecho) -> dict[str, Any]:
    fatos = dict(ped.fatos)
    if ped.verbo and "verbo" not in fatos:
        fatos["verbo"] = ped.verbo
    if ped.ato and "ato" not in fatos:
        fatos["ato"] = ped.ato
    return fatos


def _resolver_sem_retrato(ped: PedidoDesfecho, fatos: dict[str, Any]) -> DesfechoResolvido:
    recebido = cortar_valor(ped.recebido)
    if ped.saida_antiga is None:
        fatos_falha = {**fatos, "contorno": "retrato-ausente"}
        if ped.codigo:
            fatos_falha["codigo_original"] = ped.codigo
        return DesfechoResolvido(
            saida=3,
            classe_saida="quebra",
            escopo="comum",
            codigo="morada-sem-resposta",
            dispara="parada:dependencia-externa",
            fatos=fatos_falha,
            diagnostico="O retrato compilado de desfechos está ausente ou ilegível.",
            onde=ped.onde or "projecoes/current/desfechos.json",
            recebido=recebido,
            regra="configuracao:mapa-padrao-de-destino#leitores-e-comportamento-na-falha",
            cura="Recompile ou promova as projeções antes de repetir a chamada.",
            proximo="ops listar arvore-da-release release",
            codigo_erro="morada-sem-resposta",
            contorno="retrato-ausente",
        )

    saida = ped.saida_antiga if ped.saida_antiga in CLASSES_SAIDA else 5
    classe = CLASSES_SAIDA[saida]
    fatos_cont = {**fatos, "contorno": "retrato-ausente"}
    if ped.codigo:
        fatos_cont["codigo_original"] = ped.codigo
    return DesfechoResolvido(
        saida=saida,
        classe_saida=classe,
        escopo="comum",
        codigo="nao-declarado",
        dispara=MAPA_PADRAO_RESERVA[classe],
        fatos=fatos_cont,
        diagnostico=ped.cura_reserva or f"Desfecho {ped.codigo or 'nao-declarado'} emitido sem retrato compilado.",
        onde=ped.onde,
        recebido=recebido,
        regra=ped.regra_reserva,
        cura=ped.cura_reserva,
        proximo=ped.proximo_reserva,
        codigo_erro=ped.codigo or "nao-declarado",
        contorno="retrato-ausente",
    )


def _localizar_entrada_retrato(
    retrato: Mapping[str, Any],
    verbo: str,
    ato: str,
    codigo: str,
) -> tuple[str, Mapping[str, Any]] | None:
    escopos = retrato.get("escopos")
    if not isinstance(escopos, Mapping):
        return None
    verbos_comp = set(retrato.get("verbos_compilados") or ())
    if verbo and verbo in verbos_comp:
        tabela_verbo = escopos.get(verbo)
        if isinstance(tabela_verbo, Mapping) and codigo in tabela_verbo:
            ent = tabela_verbo[codigo]
            por_ato = ent.get("por_ato") if isinstance(ent, Mapping) else None
            if ato and isinstance(por_ato, Mapping) and ato in por_ato:
                combinada = {**ent, **por_ato[ato]}
                return str(ent.get("escopo") or verbo), combinada
            return str(ent.get("escopo") or verbo), ent
    tabela_comum = escopos.get("comum")
    if isinstance(tabela_comum, Mapping) and codigo in tabela_comum:
        return "comum", tabela_comum[codigo]
    return None


def _resolver_nao_declarado(
    ped: PedidoDesfecho,
    retrato: Mapping[str, Any],
    fatos: dict[str, Any],
) -> DesfechoResolvido:
    mapa_padrao = retrato.get("mapa_padrao") if isinstance(retrato.get("mapa_padrao"), Mapping) else MAPA_PADRAO_RESERVA
    escopos = retrato.get("escopos") if isinstance(retrato.get("escopos"), Mapping) else {}
    comuns = escopos.get("comum") if isinstance(escopos.get("comum"), Mapping) else {}
    base_nd = comuns.get("nao-declarado") if isinstance(comuns.get("nao-declarado"), Mapping) else {}

    if ped.saida_antiga is None:
        saida = int(base_nd.get("saida", 2))
    else:
        saida = ped.saida_antiga if ped.saida_antiga in CLASSES_SAIDA else 5
    classe = CLASSES_SAIDA[saida]
    dispara = mapa_padrao.get(classe, MAPA_PADRAO_RESERVA[classe])

    fatos_nd = {**fatos, "contorno": "nao-declarado"}
    if ped.codigo:
        fatos_nd["codigo_original"] = ped.codigo
    diag = _interpolar_diagnostico(str(base_nd.get("diagnostico") or ""), fatos_nd)
    regra = ped.regra_reserva or str(base_nd.get("regra") or "")
    cura = ped.cura_reserva or str(base_nd.get("cura") or "")
    proximo = ped.proximo_reserva or _interpolar_proximo(str(base_nd.get("proximo") or ""), fatos_nd)

    return DesfechoResolvido(
        saida=saida,
        classe_saida=classe,
        escopo="comum",
        codigo="nao-declarado",
        dispara=dispara,
        fatos=fatos_nd,
        diagnostico=diag,
        onde=ped.onde,
        recebido=cortar_valor(ped.recebido),
        regra=regra,
        cura=cura,
        proximo=proximo,
        codigo_erro=ped.codigo or "nao-declarado",
        contorno="nao-declarado",
    )


def resolver_desfecho(
    pedido: PedidoDesfecho,
    *,
    caminho_retrato: Path | str | None = None,
    arvore: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> DesfechoResolvido:
    """Resolve um `PedidoDesfecho` contra o retrato compilado ou em contorno controlado."""
    fatos = _montar_fatos(pedido)
    retrato = carregar_retrato(caminho_retrato=caminho_retrato, arvore=arvore, env=env)
    if retrato is None:
        return _resolver_sem_retrato(pedido, fatos)

    achado = _localizar_entrada_retrato(retrato, pedido.verbo, pedido.ato, pedido.codigo)
    if achado is None:
        return _resolver_nao_declarado(pedido, retrato, fatos)

    escopo, ent = achado
    saida = int(ent["saida"])
    classe = str(ent["classe_saida"])
    dispara = ent.get("dispara")
    diag = _interpolar_diagnostico(str(ent.get("diagnostico") or ""), fatos)
    proximo_interp = _interpolar_proximo(str(ent.get("proximo") or ""), fatos)
    proximo = proximo_interp or pedido.proximo_reserva
    regra = pedido.regra_reserva or str(ent.get("regra") or "")
    cura = pedido.cura_reserva or str(ent.get("cura") or "")

    return DesfechoResolvido(
        saida=saida,
        classe_saida=classe,
        escopo=escopo,
        codigo=str(ent.get("codigo") or pedido.codigo),
        dispara=str(dispara) if isinstance(dispara, str) else None,
        fatos=fatos,
        diagnostico=diag,
        onde=pedido.onde,
        recebido=cortar_valor(pedido.recebido),
        regra=regra,
        cura=cura,
        proximo=proximo,
        codigo_erro=str(ent.get("codigo") or pedido.codigo),
        contorno=None,
    )


def anexar_desfecho_sucesso(
    dados: Mapping[str, Any],
    *,
    codigo: str = "ok",
    verbo: str = "",
    ato: str = "",
    fatos: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Acrescenta o bloco `desfecho` ao objeto `--json` de sucesso sem tocar stdout texto."""
    resolvido = resolver_desfecho(
        PedidoDesfecho(codigo=codigo, verbo=verbo, ato=ato, fatos=fatos or {}, saida_antiga=0)
    )
    return {"desfecho": resolvido.bloco_desfecho(), **dict(dados)}


def emitir_falha(
    resolvido: DesfechoResolvido,
    *,
    fluxo: TextIO | None = None,
    erros_extras: Sequence[Mapping[str, str]] | None = None,
    incluir_linha_legivel: bool = True,
) -> int:
    """Escreve linha legível opcional e por último JSON com `desfecho`, `erro` e `erros` em stderr."""
    destino = sys.stderr if fluxo is None else fluxo
    if incluir_linha_legivel:
        destino.write(resolvido.linha_legivel() + "\n")
    envelope = resolvido.envelope_erro(erros_extras=erros_extras)
    destino.write(json.dumps(envelope, ensure_ascii=False) + "\n")
    destino.flush()
    return resolvido.saida


def _parsear_fatos_cli(pares: Sequence[str]) -> dict[str, str]:
    fatos: dict[str, str] = {}
    for par in pares:
        chave, sep, valor = par.partition("=")
        chave_limpa = chave.strip()
        if sep and chave_limpa:
            fatos[chave_limpa] = valor
    return fatos


def main(argv: Sequence[str] | None = None) -> int:
    """Casca CLI do emissor único para verbos em shell (`python -m cliente_io.desfecho`)."""
    parser = argparse.ArgumentParser(prog="cliente_io.desfecho")
    parser.add_argument("--verbo", default="")
    parser.add_argument("--ato", default="")
    parser.add_argument("--codigo", required=True)
    parser.add_argument("--saida", type=int, default=None)
    parser.add_argument("--fato", action="append", default=[])
    parser.add_argument("--onde", default="")
    parser.add_argument("--recebido", default="")
    parser.add_argument("--regra", default="")
    parser.add_argument("--cura", default="")
    parser.add_argument("--proximo", default="")
    parser.add_argument("--arvore", default=None)
    parser.add_argument("--retrato", default=None)
    parser.add_argument("--somente-json", action="store_true")
    ns = parser.parse_args(list(argv) if argv is not None else None)

    ped = PedidoDesfecho(
        codigo=ns.codigo,
        verbo=ns.verbo,
        ato=ns.ato,
        fatos=_parsear_fatos_cli(ns.fato),
        saida_antiga=ns.saida,
        onde=ns.onde,
        recebido=ns.recebido,
        regra_reserva=ns.regra,
        cura_reserva=ns.cura,
        proximo_reserva=ns.proximo,
    )
    resolvido = resolver_desfecho(ped, caminho_retrato=ns.retrato, arvore=ns.arvore)
    if resolvido.saida == 0:
        sys.stdout.write(json.dumps({"desfecho": resolvido.bloco_desfecho()}, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return 0
    return emitir_falha(resolvido, incluir_linha_legivel=not ns.somente_json)


if __name__ == "__main__":
    raise SystemExit(main())
