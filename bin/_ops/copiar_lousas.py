"""Cópia conferida das lousas antigas da sessão (6380) para o armazém da cadeira (6379)."""
from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from cliente_io.lousa import CHAVE_RASCUNHOS_TRABALHOS, Fora, Lousa, LousaCadeira
from cliente_io.recusa import Recusa, escrever_lista

_SAIDA_OK = 0
_SAIDA_DIVERGENTE = 1
_SAIDA_ERRO = 2
_SAIDA_FORA = 3

_PREFIXO_TRABALHO = "lousa:trabalho:"
_PREFIXO_RASCUNHO = "lousa:rascunho:"
_PADROES_SCAN = (f"{_PREFIXO_TRABALHO}*", f"{_PREFIXO_RASCUNHO}*", CHAVE_RASCUNHOS_TRABALHOS)
_VERDADEIROS = frozenset({"true", "1", "sim", "yes"})
_FALSOS = frozenset({"false", "0", "nao", "não", "no", ""})
_PARAMS_ACEITOS = frozenset({"conferir"})


@dataclass(slots=True)
class ContagemLousa:
    """Contadores de itens copiados, já existentes e totais de uma partição."""

    copiados: int = 0
    ja_feitos: int = 0
    total_origem: int = 0

    def somar(self, copiados: int, ja_feitos: int, total_origem: int) -> None:
        """Acumula contagens da chave processada."""
        self.copiados += copiados
        self.ja_feitos += ja_feitos
        self.total_origem += total_origem

    def como_dict(self) -> dict[str, int]:
        """Serializa os contadores em dicionário JSON."""
        return {
            "copiados": self.copiados,
            "ja_feitos": self.ja_feitos,
            "total_origem": self.total_origem,
        }


@dataclass(frozen=True, slots=True)
class DivergenciaCopia:
    """Primeira divergência encontrada durante a cópia ou conferência."""

    chave: str
    campo: str | None
    motivo: str
    detalhe: str = ""

    def alvo_texto(self) -> str:
        """Formata chave e campo para exibição legível."""
        return f"{self.chave} [{self.campo}]" if self.campo else self.chave

    def como_dict(self) -> dict[str, Any]:
        """Serializa a divergência em dicionário JSON."""
        return {
            "chave": self.chave,
            "campo": self.campo,
            "motivo": self.motivo,
            "detalhe": self.detalhe,
        }


@dataclass(slots=True)
class ResultadoCopiaLousas:
    """Resultado completo da cópia conferida das lousas entre 6380 e 6379."""

    origem: str
    destino: str
    somente_conferir: bool
    por_cadeira: dict[str, ContagemLousa] = field(default_factory=dict)
    rascunhos: ContagemLousa = field(default_factory=ContagemLousa)
    indice_rascunhos: ContagemLousa = field(default_factory=ContagemLousa)
    chaves_origem: int = 0
    divergencia: DivergenciaCopia | None = None

    @property
    def conferido(self) -> bool:
        """Indica se a cópia concluiu sem divergência."""
        return self.divergencia is None

    def totais_itens(self) -> ContagemLousa:
        """Soma copiados, já feitos e total de origem em todas as cadeiras."""
        total = ContagemLousa()
        for contagem in self.por_cadeira.values():
            total.somar(contagem.copiados, contagem.ja_feitos, contagem.total_origem)
        return total

    def como_dict(self) -> dict[str, Any]:
        """Serializa o resultado estruturado para saída JSON."""
        totais = self.totais_itens()
        return {
            "conferido": self.conferido,
            "somente_conferir": self.somente_conferir,
            "origem": self.origem,
            "destino": self.destino,
            "chaves_origem": self.chaves_origem,
            "copiados": totais.copiados,
            "ja_feitos": totais.ja_feitos,
            "total_origem": totais.total_origem,
            "por_cadeira": {k: v.como_dict() for k, v in sorted(self.por_cadeira.items())},
            "rascunhos": self.rascunhos.como_dict(),
            "indice_rascunhos": self.indice_rascunhos.como_dict(),
            "divergencia": self.divergencia.como_dict() if self.divergencia else None,
        }


def _sha256(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def _cadeira_da_chave(chave_alvo: str) -> str | None:
    if not chave_alvo.startswith(_PREFIXO_TRABALHO):
        return None
    bruto = chave_alvo[len(_PREFIXO_TRABALHO) :]
    if bruto.startswith("{") and bruto.endswith("}"):
        bruto = bruto[1:-1]
    return bruto.strip() or None


def _chave_elegivel(chave_alvo: str) -> bool:
    return (
        chave_alvo == CHAVE_RASCUNHOS_TRABALHOS
        or chave_alvo.startswith(_PREFIXO_TRABALHO)
        or chave_alvo.startswith(_PREFIXO_RASCUNHO)
    )


def _recusar_copia(
    saida: int,
    codigo: str,
    recebido: str,
    regra: str,
    cura: str,
) -> int:
    escrever_lista(
        [
            Recusa(
                codigo=codigo,
                onde="ops despachar pipeline copiar-lousas",
                recebido=recebido,
                regra=regra,
                cura=cura,
                proximo="ops despachar --help",
                saida=saida,
            )
        ],
        verbo="ops",
        ato="despachar",
    )
    return saida


def _interpretar_params(params: Mapping[str, Any]) -> tuple[bool, int | None]:
    desconhecidos = sorted(k for k in params if k not in _PARAMS_ACEITOS)
    if desconhecidos:
        return False, _recusar_copia(
            _SAIDA_ERRO,
            "parametro-invalido",
            desconhecidos[0],
            "copiar-lousas aceita apenas --param conferir=true|false",
            "remova o parâmetro desconhecido ou use --param conferir=true",
        )
    bruto = params.get("conferir", False)
    if isinstance(bruto, bool):
        return bruto, None
    texto = str(bruto).strip().lower()
    if texto in _VERDADEIROS:
        return True, None
    if texto in _FALSOS:
        return False, None
    return False, _recusar_copia(
        _SAIDA_ERRO,
        "parametro-invalido",
        f"conferir={bruto}",
        "--param conferir exige true ou false",
        "informe --param conferir=true ou omita o parâmetro",
    )


def _balde_da_chave(res: ResultadoCopiaLousas, chave_alvo: str) -> ContagemLousa:
    if chave_alvo == CHAVE_RASCUNHOS_TRABALHOS:
        return res.indice_rascunhos
    cadeira = _cadeira_da_chave(chave_alvo)
    if cadeira is not None:
        return res.por_cadeira.setdefault(cadeira, ContagemLousa())
    return res.rascunhos


def _copiar_hash_conferido(
    origem: Lousa,
    destino: LousaCadeira,
    chave_alvo: str,
    tipo_dest: str,
    *,
    somente_conferir: bool,
) -> tuple[int, int, int, DivergenciaCopia | None]:
    orig_map = origem._ler_hash_bruto(chave_alvo)
    dest_antes = destino._ler_hash_bruto(chave_alvo) if tipo_dest == "hash" else {}
    ja_existiam = [campo for campo in sorted(orig_map) if campo in dest_antes]
    faltantes = [campo for campo in sorted(orig_map) if campo not in dest_antes]

    if somente_conferir:
        if faltantes:
            div = DivergenciaCopia(
                chave=chave_alvo,
                campo=faltantes[0],
                motivo="campo-ausente-no-destino",
                detalhe="item presente na sessão e ainda ausente no armazém da cadeira",
            )
            return 0, len(ja_existiam), len(orig_map), div
        return 0, len(ja_existiam), len(orig_map), None

    ja_feitos = len(ja_existiam)
    copiados = 0
    if not faltantes:
        return copiados, ja_feitos, len(orig_map), None

    respostas = destino._manda([("HSETNX", chave_alvo, campo, orig_map[campo]) for campo in faltantes])
    dest_depois = destino._ler_hash_bruto(chave_alvo)
    for campo, gravou in zip(faltantes, respostas, strict=True):
        if campo not in dest_depois:
            div = DivergenciaCopia(
                chave=chave_alvo,
                campo=campo,
                motivo="campo-ausente-no-destino",
                detalhe="item ausente no armazém da cadeira logo após a cópia",
            )
            return copiados, ja_feitos, len(orig_map), div
        if not gravou:
            ja_feitos += 1
            continue
        if dest_depois[campo] != orig_map[campo]:
            detalhe = f"sha256 origem={_sha256(orig_map[campo])} destino={_sha256(dest_depois[campo])}"
            div = DivergenciaCopia(
                chave=chave_alvo,
                campo=campo,
                motivo="valor-divergente",
                detalhe=detalhe,
            )
            return copiados, ja_feitos, len(orig_map), div
        copiados += 1
    return copiados, ja_feitos, len(orig_map), None


def _copiar_set_conferido(
    origem: Lousa,
    destino: LousaCadeira,
    chave_alvo: str,
    tipo_dest: str,
    *,
    somente_conferir: bool,
) -> tuple[int, int, int, DivergenciaCopia | None]:
    orig_set = origem._ler_set_bruto(chave_alvo)
    dest_antes = destino._ler_set_bruto(chave_alvo) if tipo_dest == "set" else set()
    ja_feitos = len(orig_set & dest_antes)
    faltantes = sorted(orig_set - dest_antes)
    if not faltantes:
        return 0, ja_feitos, len(orig_set), None
    if somente_conferir:
        div = DivergenciaCopia(
            chave=chave_alvo,
            campo=faltantes[0],
            motivo="membro-ausente-no-destino",
            detalhe="índice de rascunho presente na sessão e ausente no armazém da cadeira",
        )
        return 0, ja_feitos, len(orig_set), div
    adicionados = int(destino._manda([("SADD", chave_alvo, *faltantes)])[0] or 0)
    dest_depois = destino._ler_set_bruto(chave_alvo)
    ausentes = sorted(set(faltantes) - dest_depois)
    if ausentes:
        div = DivergenciaCopia(
            chave=chave_alvo,
            campo=ausentes[0],
            motivo="membro-ausente-no-destino",
            detalhe="membro ausente no índice de rascunhos logo após SADD",
        )
        return adicionados, ja_feitos, len(orig_set), div
    ja_feitos_extra = max(0, len(faltantes) - adicionados)
    return adicionados, ja_feitos + ja_feitos_extra, len(orig_set), None


def _processar_chave(
    origem: Lousa,
    destino: LousaCadeira,
    chave_alvo: str,
    *,
    somente_conferir: bool,
) -> tuple[int, int, int, DivergenciaCopia | None]:
    tipo_esperado = "set" if chave_alvo == CHAVE_RASCUNHOS_TRABALHOS else "hash"
    tipo_orig = origem._tipo_chave(chave_alvo)
    if tipo_orig == "none":
        return 0, 0, 0, None
    if tipo_orig != tipo_esperado:
        div = DivergenciaCopia(
            chave=chave_alvo,
            campo=None,
            motivo="tipo-incompativel-origem",
            detalhe=f"tipo na origem={tipo_orig}, esperado={tipo_esperado}",
        )
        return 0, 0, 0, div
    tipo_dest = destino._tipo_chave(chave_alvo)
    if tipo_dest != "none" and tipo_dest != tipo_esperado:
        div = DivergenciaCopia(
            chave=chave_alvo,
            campo=None,
            motivo="tipo-divergente",
            detalhe=f"tipo no destino={tipo_dest}, esperado={tipo_esperado}",
        )
        return 0, 0, 0, div
    if tipo_esperado == "hash":
        return _copiar_hash_conferido(
            origem,
            destino,
            chave_alvo,
            tipo_dest,
            somente_conferir=somente_conferir,
        )
    return _copiar_set_conferido(
        origem,
        destino,
        chave_alvo,
        tipo_dest,
        somente_conferir=somente_conferir,
    )


def copiar_lousas_conferidas(
    origem: Lousa | None = None,
    destino: LousaCadeira | None = None,
    *,
    somente_conferir: bool = False,
) -> ResultadoCopiaLousas:
    """Copia aditivamente lousas de 6380 para 6379, preservando existentes e parando em divergência."""
    cli_origem = origem if origem is not None else Lousa()
    cli_destino = destino if destino is not None else LousaCadeira()
    cli_origem.ping()
    cli_destino.ping()

    chaves_set: set[str] = set()
    for padrao in _PADROES_SCAN:
        for ch in cli_origem._scan_chaves(padrao):
            if _chave_elegivel(ch):
                chaves_set.add(ch)
    chaves = sorted(chaves_set)

    res = ResultadoCopiaLousas(
        origem=f"{cli_origem.host}:{cli_origem.porta}",
        destino=f"{cli_destino.host}:{cli_destino.porta}",
        somente_conferir=somente_conferir,
        chaves_origem=len(chaves),
    )
    for chave_alvo in chaves:
        copiados, ja_feitos, total, div = _processar_chave(
            cli_origem,
            cli_destino,
            chave_alvo,
            somente_conferir=somente_conferir,
        )
        _balde_da_chave(res, chave_alvo).somar(copiados, ja_feitos, total)
        if div is not None:
            res.divergencia = div
            break
    return res


def _escrever_saida(res: ResultadoCopiaLousas, *, como_json: bool) -> None:
    if como_json:
        sys.stdout.write(json.dumps(res.como_dict(), ensure_ascii=False) + "\n")
        return
    totais = res.totais_itens()
    if res.divergencia is not None:
        sys.stdout.write(
            f"copiar-lousas: divergente · {res.origem} → {res.destino} · "
            f"chave {res.divergencia.alvo_texto()} ({res.divergencia.motivo})\n"
        )
        if res.divergencia.detalhe:
            sys.stdout.write(f"  detalhe: {res.divergencia.detalhe}\n")
        return
    modo = "conferido (somente leitura)" if res.somente_conferir else "conferido"
    sys.stdout.write(
        f"copiar-lousas: {modo} · {res.origem} → {res.destino} · "
        f"{totais.copiados} copiado(s) · {totais.ja_feitos} já feito(s)\n"
    )
    for cadeira in sorted(res.por_cadeira):
        c = res.por_cadeira[cadeira]
        sys.stdout.write(f"  {cadeira}: {c.copiados} copiado(s), {c.ja_feitos} já feito(s)\n")
    if res.rascunhos.total_origem:
        sys.stdout.write(
            f"  rascunhos: {res.rascunhos.copiados} copiado(s), {res.rascunhos.ja_feitos} já feito(s)\n"
        )
    if not res.por_cadeira and not res.rascunhos.total_origem:
        sys.stdout.write("  nenhum item na origem\n")


def executar(params: Mapping[str, Any], *, como_json: bool = False) -> int:
    """Executa o fluxo operacional `ops despachar pipeline copiar-lousas`."""
    somente_conferir, err = _interpretar_params(params)
    if err is not None:
        return err
    try:
        res = copiar_lousas_conferidas(somente_conferir=somente_conferir)
    except Fora as erro:
        return _recusar_copia(
            _SAIDA_FORA,
            "dependencia-sem-resposta",
            "motor-msg-mem/motor-msg",
            f"não olhou: armazém indisponível ({erro}); nenhum item copiado",
            "confira a saúde de motor-msg-mem (6380) e motor-msg (6379) em ops listar instancia",
        )
    _escrever_saida(res, como_json=como_json)
    if res.divergencia is not None:
        return _recusar_copia(
            _SAIDA_DIVERGENTE,
            "copia-divergente",
            res.divergencia.alvo_texto(),
            f"cópia parada por divergência ({res.divergencia.motivo}) na chave {res.divergencia.alvo_texto()}",
            "inspecione a chave divergente nos dois armazéns antes de repetir a cópia",
        )
    return _SAIDA_OK
