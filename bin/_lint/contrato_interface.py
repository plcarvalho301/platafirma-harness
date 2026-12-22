"""contrato_interface — detectores determinísticos de contrato de interface.

Implementa os dois primeiros detectores do gabarito de contrato de interface:
- `OFERTA_DIVERGENTE_DO_SERVIDO`: compara atos e opções de verbos entre
  `ofertas/verbo/<verbo>.yaml`, `registro/verbos/<verbo>.yaml` e
  `platafirma-porta@ofertas/recepcao/<verbo>.yaml` (com `registro/porta.yaml`).
- `OFERTA_QUEBRA_COMPATIBILIDADE`: compara ofertas e esquemas JSON Schema 2020-12
  alterados contra a revisão na `main` nos sentidos de entrada e saída.

Todos os achados saem com severidade `aviso`.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from . import esteira_ofertas as _esteira_ofertas
from . import front as _front
from .recorte_codigo import DiffCodigo
from .resultado import Apontamento

PREDICADO_OFERTA_SERVIDO = "OFERTA_DIVERGENTE_DO_SERVIDO"
PREDICADO_OFERTA_COMPAT = "OFERTA_QUEBRA_COMPATIBILIDADE"
PREDICADOS_INTERFACE: frozenset[str] = frozenset(
    {PREDICADO_OFERTA_SERVIDO, PREDICADO_OFERTA_COMPAT}
)

_EXTENSOES_OFERTA = frozenset({".yaml", ".yml"})
_FLAGS_IGNORADAS = frozenset({"--help"})
_RE_FLAG_LONGA = re.compile(r"(?<![A-Za-z0-9_-])(--[a-z][a-z0-9-]*)(?![A-Za-z0-9_-])")
_RE_ISO_DURACAO = re.compile(
    r"^P(?:(?P<anos>\d+)Y)?(?:(?P<meses>\d+)M)?(?:(?P<semanas>\d+)W)?(?:(?P<dias>\d+)D)?"
    r"(?:T(?:(?P<horas>\d+)H)?(?:(?P<minutos>\d+)M)?(?:(?P<segundos>\d+)S)?)?$"
)

_ORDEM_REPETICAO: Mapping[str, int] = {
    "so-le": 3,
    "repete-sem-efeito-novo": 2,
    "repete-com-a-mesma-chave": 1,
}
_ANOTACOES_UNIFORMES_PORTA: Mapping[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}
_COMBINADORES_NAO_MONOTONICOS = ("oneOf", "not", "if", "then", "else")
_MAX_SALTOS_VARIANTE = 16
_SEGUNDOS_MINUTO = 60
_SEGUNDOS_HORA = 3600
_SEGUNDOS_DIA = 86400
_SEGUNDOS_SEMANA = 7 * _SEGUNDOS_DIA
_SEGUNDOS_MES = 30 * _SEGUNDOS_DIA
_SEGUNDOS_ANO = 365 * _SEGUNDOS_DIA
_PARTES_MIN_OFERTA = 3
_PARTES_MIN_VERBO = 3


@dataclass(frozen=True, slots=True)
class ResultadoInterface:
    """Resultado agregado dos detectores de contrato de interface."""

    apontamentos: tuple[Apontamento, ...]
    nao_conferidos: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class _ContextoCompat:
    """Metadados fixos do critério de compatibilidade durante a comparação."""

    arquivo: str
    item: Mapping[str, Any]
    tipo_interface: str


def _carregar_yaml(caminho: Path) -> tuple[Mapping[str, Any] | None, str]:
    try:
        bruto = caminho.read_text(encoding="utf-8")
        dado = yaml.safe_load(bruto)
    except (OSError, yaml.YAMLError) as exc:
        return None, str(exc)
    if not isinstance(dado, Mapping):
        return None, "raiz YAML não é mapeamento"
    return dado, ""


def _carregar_yaml_texto(texto: str) -> tuple[Mapping[str, Any] | None, str]:
    try:
        dado = yaml.safe_load(texto)
    except yaml.YAMLError as exc:
        return None, str(exc)
    if not isinstance(dado, Mapping):
        return None, "raiz YAML não é mapeamento"
    return dado, ""


def _carregar_json_texto(texto: str) -> tuple[Mapping[str, Any] | None, str]:
    try:
        dado = json.loads(texto)
    except ValueError as exc:
        return None, str(exc)
    if not isinstance(dado, Mapping):
        return None, "raiz JSON não é objeto"
    return dado, ""


def _apontar_interface(
    arquivo: str,
    item: Mapping[str, Any],
    origem: str,
    detalhe: str,
    *,
    bloco: str = "corrija",
) -> Apontamento:
    cid = str(item.get("id") or "?").strip()
    o_que_fere = str(item.get("o_que_fere") or "").strip()
    cura = str(item.get("cura") or "alinhar o contrato publicado ao servido").strip()
    return Apontamento(
        arquivo=arquivo,
        linha=1,
        o_que_fere=f"{cid} {o_que_fere} [{origem}: {detalhe}]",
        cura=cura,
        severidade="aviso",
        id=cid,
        bloco=bloco,
    )


def _canonizar_nome(nome: str, variantes: Mapping[str, str]) -> str:
    atual = nome.strip()
    vistos: set[str] = set()
    for _ in range(_MAX_SALTOS_VARIANTE):
        if atual in vistos or atual not in variantes:
            break
        vistos.add(atual)
        destino = str(variantes[atual]).strip()
        if not destino:
            break
        atual = destino
    return atual


def _extrair_mapa_str(doc: Mapping[str, Any], chave: str) -> dict[str, str]:
    bruto = doc.get(chave)
    if not isinstance(bruto, Mapping):
        return {}
    return {
        str(k).strip(): str(v).strip()
        for k, v in bruto.items()
        if str(k).strip() and str(v).strip()
    }


def _flags_de_textos(textos: Sequence[Any]) -> set[str]:
    flags: set[str] = set()
    for texto in textos:
        if not isinstance(texto, str):
            continue
        for flag in _RE_FLAG_LONGA.findall(texto):
            if flag not in _FLAGS_IGNORADAS:
                flags.add(flag)
    return flags


def _flags_da_operacao_oferta(
    op: Mapping[str, Any],
    variantes_flag: Mapping[str, str],
) -> set[str]:
    brutas: set[str] = set()
    opcoes = op.get("opcoes")
    if isinstance(opcoes, Sequence) and not isinstance(opcoes, (str, bytes)):
        for entrada in opcoes:
            if isinstance(entrada, Mapping):
                brutas.update(_flags_de_textos([str(entrada.get("opcao") or "")]))
    forma = op.get("forma")
    if isinstance(forma, Sequence) and not isinstance(forma, (str, bytes)):
        brutas.update(_flags_de_textos(forma))
    return {_canonizar_nome(f, variantes_flag) for f in brutas}


def _flags_da_operacao_registro(
    op: Mapping[str, Any],
    variantes_flag: Mapping[str, str],
) -> set[str]:
    brutas: set[str] = set()
    flags_decl = op.get("flags")
    if isinstance(flags_decl, Sequence) and not isinstance(flags_decl, (str, bytes)):
        for entrada in flags_decl:
            if isinstance(entrada, Mapping):
                brutas.update(_flags_de_textos([str(entrada.get("flag") or "")]))
    uso = op.get("uso")
    if isinstance(uso, Sequence) and not isinstance(uso, (str, bytes)):
        brutas.update(_flags_de_textos(uso))
    return {_canonizar_nome(f, variantes_flag) for f in brutas}


def _operacoes_por_nome(
    doc: Mapping[str, Any],
    variantes_ato: Mapping[str, str],
) -> dict[str, Mapping[str, Any]]:
    brutas = doc.get("operacoes")
    if not isinstance(brutas, Sequence) or isinstance(brutas, (str, bytes)):
        return {}
    mapa: dict[str, Mapping[str, Any]] = {}
    for op in brutas:
        if not isinstance(op, Mapping):
            continue
        nome_raw = str(op.get("nome") or "").strip()
        if not nome_raw:
            continue
        canon = _canonizar_nome(nome_raw, variantes_ato)
        mapa.setdefault(canon, op)
    return mapa


def _resolver_raizes_harness_e_porta(
    raiz: Path,
    raiz_porta: Path | None,
) -> tuple[Path, Path | None]:
    eh_porta = (raiz / "ofertas" / "recepcao").is_dir() and not (raiz / "registro" / "verbos").is_dir()
    if eh_porta:
        porta_ef = raiz
        harness_env = (os.environ.get("PF_HARNESS_DIR") or "").strip()
        if harness_env and Path(harness_env).is_dir():
            return Path(harness_env), porta_ef
        raizes = _front.raizes_release_padrao()
        harness_rel = raizes.get("platafirma-harness")
        if harness_rel is not None:
            return harness_rel, porta_ef
        return Path(__file__).resolve().parents[2], porta_ef

    if raiz_porta is not None:
        return raiz, raiz_porta if (raiz_porta / "ofertas" / "recepcao").is_dir() else None

    porta_env = (os.environ.get("PF_PORTA_DIR") or "").strip()
    candidatas: list[Path] = []
    if porta_env:
        candidatas.append(Path(porta_env))
    raizes = _front.raizes_release_padrao()
    if "platafirma-porta" in raizes:
        candidatas.append(raizes["platafirma-porta"])
    candidatas.append(raiz.parent / "platafirma-porta")

    for cand in candidatas:
        if (cand / "ofertas" / "recepcao").is_dir():
            return raiz, cand
    return raiz, None


def _carregar_manifesto_porta(raiz_harness: Path) -> tuple[set[str], set[str], set[str]]:
    """Devolve `(publicos, ocultos_modelo_false, retirados)` de `registro/porta.yaml`."""
    arq = raiz_harness / "registro" / "porta.yaml"
    if not arq.is_file():
        return set(), set(), set()
    doc, erro = _carregar_yaml(arq)
    if erro or doc is None:
        return set(), set(), set()
    verbos = doc.get("verbos")
    publicos: set[str] = set()
    ocultos: set[str] = set()
    if isinstance(verbos, Mapping):
        for slug, cfg in verbos.items():
            nome = str(slug).strip()
            if not nome:
                continue
            cfg_map = cfg if isinstance(cfg, Mapping) else {}
            if cfg_map.get("modelo") is False or cfg_map.get("retido") is True:
                ocultos.add(nome)
            else:
                publicos.add(nome)
    retirados_raw = doc.get("retirados")
    retirados: set[str] = set()
    if isinstance(retirados_raw, Mapping):
        retirados.update(str(k).strip() for k in retirados_raw if str(k).strip())
    elif isinstance(retirados_raw, Sequence) and not isinstance(retirados_raw, (str, bytes)):
        retirados.update(str(k).strip() for k in retirados_raw if str(k).strip())
    return publicos, ocultos, retirados


def _todos_verbos_conhecidos(raiz_harness: Path) -> set[str]:
    nomes: set[str] = set()
    for pasta in (raiz_harness / "ofertas" / "verbo", raiz_harness / "registro" / "verbos"):
        if not pasta.is_dir():
            continue
        for arq in pasta.iterdir():
            if arq.is_file() and arq.suffix.lower() in _EXTENSOES_OFERTA:
                nomes.add(arq.stem)
    return nomes


def _verbo_do_caminho(rel: str, conhecidos: set[str]) -> str | None:
    partes = Path(rel).parts
    if len(partes) >= _PARTES_MIN_VERBO and partes[0] == "ofertas" and partes[1] in ("verbo", "recepcao"):
        stem = Path(partes[2]).stem
        return stem if Path(partes[2]).suffix.lower() in _EXTENSOES_OFERTA else None
    if len(partes) >= _PARTES_MIN_VERBO and partes[0] == "registro" and partes[1] == "verbos":
        stem = Path(partes[2]).stem
        return stem if Path(partes[2]).suffix.lower() in _EXTENSOES_OFERTA else None
    if len(partes) >= 2 and partes[0] == "bin":
        cand = partes[1].lstrip("_")
        if cand in conhecidos:
            return cand
    return None


def _selecionar_verbos_alvo(
    raiz_harness: Path,
    *,
    diff: DiffCodigo | None,
    caminho_alvo: str | None,
) -> list[str]:
    conhecidos = _todos_verbos_conhecidos(raiz_harness)
    if caminho_alvo:
        rel = Path(caminho_alvo).as_posix().strip("/")
        if rel in ("ofertas/verbo", "registro/verbos", "ofertas/recepcao", "registro/porta.yaml"):
            return sorted(conhecidos)
        unico = _verbo_do_caminho(rel, conhecidos)
        return [unico] if unico else []

    if diff is not None and diff.tem_base:
        tocados = list(diff.linhas_por_arquivo.keys())
        if "registro/porta.yaml" in tocados:
            return sorted(conhecidos)
        selecionados: set[str] = set()
        for rel in tocados:
            verbo = _verbo_do_caminho(rel, conhecidos)
            if verbo:
                selecionados.add(verbo)
        return sorted(selecionados)

    return sorted(conhecidos)


def _atos_explicitos_recepcao(
    recepcao: Mapping[str, Any],
    variantes_ato: Mapping[str, str],
) -> set[str] | None:
    obrig = recepcao.get("obrigacao")
    if not isinstance(obrig, Mapping):
        return None
    manda = obrig.get("manda")
    if not isinstance(manda, Sequence) or isinstance(manda, (str, bytes)):
        return None
    for campo in manda:
        if not isinstance(campo, Mapping) or str(campo.get("nome") or "").strip() != "ato":
            continue
        valores = campo.get("valores")
        if isinstance(valores, Sequence) and not isinstance(valores, (str, bytes)) and valores:
            return {
                _canonizar_nome(str(v).strip(), variantes_ato)
                for v in valores
                if str(v).strip()
            }
    return None


def _comparar_recepcao_verbo(
    verbo: str,
    atos_reg: set[str],
    variantes_ato: Mapping[str, str],
    raiz_porta: Path,
    item: Mapping[str, Any],
) -> list[Apontamento]:
    arq_rec = raiz_porta / "ofertas" / "recepcao" / f"{verbo}.yaml"
    rel_rec = f"platafirma-porta@ofertas/recepcao/{verbo}.yaml"
    if not arq_rec.is_file():
        return [
            _apontar_interface(
                "registro/porta.yaml",
                item,
                PREDICADO_OFERTA_SERVIDO,
                f"verbo público '{verbo}' sem oferta de recepção em {rel_rec}",
            )
        ]
    rec, erro = _carregar_yaml(arq_rec)
    if erro or rec is None:
        return [
            _apontar_interface(
                rel_rec,
                item,
                PREDICADO_OFERTA_SERVIDO,
                f"oferta de recepção ilegível ({erro})",
            )
        ]
    achados: list[Apontamento] = []
    atos_rec = _atos_explicitos_recepcao(rec, variantes_ato)
    if atos_rec is not None:
        for ato in sorted(atos_reg - atos_rec):
            achados.append(
                _apontar_interface(
                    rel_rec,
                    item,
                    PREDICADO_OFERTA_SERVIDO,
                    f"ato '{ato}' servido pelo verbo '{verbo}' falta na oferta de recepção",
                )
            )
        for ato in sorted(atos_rec - atos_reg):
            achados.append(
                _apontar_interface(
                    rel_rec,
                    item,
                    PREDICADO_OFERTA_SERVIDO,
                    f"ato '{ato}' declarado na recepção de '{verbo}' não existe no registro do verbo",
                )
            )
    return achados


def _comparar_opcoes_comuns(
    verbo: str,
    ops_of: Mapping[str, Mapping[str, Any]],
    ops_reg: Mapping[str, Mapping[str, Any]],
    variantes_flag: Mapping[str, str],
    item: Mapping[str, Any],
) -> list[Apontamento]:
    achados: list[Apontamento] = []
    rel_of = f"ofertas/verbo/{verbo}.yaml"
    rel_reg = f"registro/verbos/{verbo}.yaml"
    for ato in sorted(set(ops_of) & set(ops_reg)):
        flags_of = _flags_da_operacao_oferta(ops_of[ato], variantes_flag)
        flags_reg = _flags_da_operacao_registro(ops_reg[ato], variantes_flag)
        for flag in sorted(flags_reg - flags_of):
            achados.append(
                _apontar_interface(
                    rel_of,
                    item,
                    PREDICADO_OFERTA_SERVIDO,
                    f"opção '{flag}' do ato '{ato}' de '{verbo}' existe no registro mas falta na oferta",
                )
            )
        for flag in sorted(flags_of - flags_reg):
            achados.append(
                _apontar_interface(
                    rel_reg,
                    item,
                    PREDICADO_OFERTA_SERVIDO,
                    f"opção '{flag}' do ato '{ato}' de '{verbo}' existe na oferta mas falta no registro",
                )
            )
    return achados


def _comparar_um_verbo(
    verbo: str,
    raiz_harness: Path,
    raiz_porta: Path | None,
    publicos_porta: set[str],
    item: Mapping[str, Any],
) -> list[Apontamento]:
    rel_of = f"ofertas/verbo/{verbo}.yaml"
    rel_reg = f"registro/verbos/{verbo}.yaml"
    arq_of = raiz_harness / rel_of
    arq_reg = raiz_harness / rel_reg

    if not arq_of.is_file() and arq_reg.is_file():
        return [
            _apontar_interface(
                rel_reg,
                item,
                PREDICADO_OFERTA_SERVIDO,
                f"verbo '{verbo}' no registro não tem oferta publicada em {rel_of}",
            )
        ]
    if arq_of.is_file() and not arq_reg.is_file():
        return [
            _apontar_interface(
                rel_of,
                item,
                PREDICADO_OFERTA_SERVIDO,
                f"oferta '{verbo}' não tem registro correspondente em {rel_reg}",
            )
        ]

    doc_of, erro_of = _carregar_yaml(arq_of)
    doc_reg, erro_reg = _carregar_yaml(arq_reg)
    achados: list[Apontamento] = []
    if erro_of or doc_of is None:
        achados.append(
            _apontar_interface(rel_of, item, PREDICADO_OFERTA_SERVIDO, f"oferta ilegível ({erro_of})")
        )
    if erro_reg or doc_reg is None:
        achados.append(
            _apontar_interface(rel_reg, item, PREDICADO_OFERTA_SERVIDO, f"registro ilegível ({erro_reg})")
        )
    if doc_of is None or doc_reg is None:
        return achados

    variantes_ato = {**_extrair_mapa_str(doc_reg, "variantes"), **_extrair_mapa_str(doc_of, "variantes")}
    variantes_flag = {
        **_extrair_mapa_str(doc_reg, "variantes_flag"),
        **_extrair_mapa_str(doc_of, "variantes_flag"),
    }
    ops_of = _operacoes_por_nome(doc_of, variantes_ato)
    ops_reg = _operacoes_por_nome(doc_reg, variantes_ato)

    for ato in sorted(set(ops_reg) - set(ops_of)):
        achados.append(
            _apontar_interface(
                rel_of,
                item,
                PREDICADO_OFERTA_SERVIDO,
                f"ato '{ato}' servido em {rel_reg} falta na oferta {rel_of}",
            )
        )
    for ato in sorted(set(ops_of) - set(ops_reg)):
        achados.append(
            _apontar_interface(
                rel_reg,
                item,
                PREDICADO_OFERTA_SERVIDO,
                f"ato '{ato}' declarado em {rel_of} não existe em {rel_reg}",
            )
        )

    achados.extend(_comparar_opcoes_comuns(verbo, ops_of, ops_reg, variantes_flag, item))

    if raiz_porta is not None and verbo in publicos_porta:
        achados.extend(
            _comparar_recepcao_verbo(verbo, set(ops_reg), variantes_ato, raiz_porta, item)
        )
    return achados


def _rodar_oferta_contra_servido(
    raiz: Path,
    item: Mapping[str, Any],
    *,
    diff: DiffCodigo | None,
    caminho_alvo: str | None,
    raiz_porta: Path | None,
) -> tuple[list[Apontamento], list[tuple[str, str]]]:
    raiz_harness, porta_ef = _resolver_raizes_harness_e_porta(raiz, raiz_porta)
    verbos = _selecionar_verbos_alvo(raiz_harness, diff=diff, caminho_alvo=caminho_alvo)
    if not verbos:
        return [], []

    publicos, _ocultos, _retirados = _carregar_manifesto_porta(raiz_harness)
    nao_conferidos: list[tuple[str, str]] = []
    cid = str(item.get("id") or "I1").strip()
    precisa_porta = any(v in publicos for v in verbos)
    if porta_ef is None and precisa_porta:
        nao_conferidos.append(
            (cid, "árvore de platafirma-porta indisponível para conferir recepções na porta")
        )

    # Reaproveita o carregador de esquemas JSON Schema 2020-12 de esteira_ofertas para
    # garantir consistência de leitura das ofertas de verbo quando o diretório existe.
    pastas_esq = _esteira_ofertas._pastas_esquemas(raiz_harness)
    if pastas_esq:
        _esteira_ofertas._carregar_esquemas(pastas_esq)

    achados: list[Apontamento] = []
    for verbo in verbos:
        achados.extend(_comparar_um_verbo(verbo, raiz_harness, porta_ef, publicos, item))
    return achados, nao_conferidos


# ------------------------------------------------------------------ compatibilidade


def _tipo_interface_do_caminho(rel: str) -> str | None:
    partes = Path(rel).parts
    if rel.endswith(".schema.json"):
        return "schema"
    if len(partes) >= _PARTES_MIN_OFERTA and partes[0] == "ofertas":
        if Path(rel).suffix.lower() in _EXTENSOES_OFERTA:
            return partes[1]
    if len(partes) >= _PARTES_MIN_OFERTA and partes[0] == "registro" and partes[1] == "vistas":
        if Path(rel).suffix.lower() in _EXTENSOES_OFERTA:
            return "vista"
    return None


def _esta_depreciado(bloco: Mapping[str, Any]) -> bool:
    return bool(bloco.get("depreciada") or bloco.get("deprecated"))


def _duracao_iso_segundos(texto: Any) -> int | None:
    if not isinstance(texto, str):
        return None
    m = _RE_ISO_DURACAO.fullmatch(texto.strip())
    if not m or texto.strip() in ("P", "PT"):
        return None
    return (
        int(m.group("anos") or 0) * _SEGUNDOS_ANO
        + int(m.group("meses") or 0) * _SEGUNDOS_MES
        + int(m.group("semanas") or 0) * _SEGUNDOS_SEMANA
        + int(m.group("dias") or 0) * _SEGUNDOS_DIA
        + int(m.group("horas") or 0) * _SEGUNDOS_HORA
        + int(m.group("minutos") or 0) * _SEGUNDOS_MINUTO
        + int(m.group("segundos") or 0)
    )


def _comparar_lista_dados(
    ant_lista: Sequence[Any],
    novo_lista: Sequence[Any],
    *,
    sentido: str,
    prefixo: str,
    ctx: _ContextoCompat,
) -> list[Apontamento]:
    ant_map = {
        str(d.get("nome") or "").strip(): d
        for d in ant_lista
        if isinstance(d, Mapping) and str(d.get("nome") or "").strip()
    }
    novo_map = {
        str(d.get("nome") or "").strip(): d
        for d in novo_lista
        if isinstance(d, Mapping) and str(d.get("nome") or "").strip()
    }
    achados: list[Apontamento] = []

    for nome, d_ant in sorted(ant_map.items()):
        if nome not in novo_map:
            if not _esta_depreciado(d_ant):
                achados.append(
                    _apontar_interface(
                        ctx.arquivo,
                        ctx.item,
                        PREDICADO_OFERTA_COMPAT,
                        f"campo '{nome}' removido em {prefixo} ({sentido}) sem depreciação prévia",
                    )
                )
            continue
        d_novo = novo_map[nome]
        if d_ant.get("tipo") != d_novo.get("tipo"):
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"campo '{nome}' mudou tipo de {d_ant.get('tipo')!r} para {d_novo.get('tipo')!r} em {prefixo}",
                )
            )
        if d_ant.get("formato") != d_novo.get("formato") and (
            sentido == "entrada" or d_ant.get("formato") is not None
        ):
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"campo '{nome}' mudou formato em {prefixo} ({sentido})",
                )
            )
        ant_opt = bool(d_ant.get("pode_faltar"))
        novo_opt = bool(d_novo.get("pode_faltar"))
        if sentido == "entrada" and ant_opt and not novo_opt:
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"campo '{nome}' passou de opcional para obrigatório na entrada de {prefixo}",
                )
            )
        if sentido == "saida" and not ant_opt and novo_opt:
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"campo '{nome}' passou de obrigatório para opcional na saída de {prefixo}",
                )
            )
        val_ant = d_ant.get("valores")
        val_novo = d_novo.get("valores")
        if isinstance(val_ant, Sequence) and isinstance(val_novo, Sequence):
            set_ant = {str(v) for v in val_ant}
            set_novo = {str(v) for v in val_novo}
            if sentido == "entrada" and (set_ant - set_novo):
                perdidos = ", ".join(sorted(set_ant - set_novo))
                achados.append(
                    _apontar_interface(
                        ctx.arquivo,
                        ctx.item,
                        PREDICADO_OFERTA_COMPAT,
                        f"campo '{nome}' estreitou valores aceitos na entrada de {prefixo} (removidos: {perdidos})",
                    )
                )
            if sentido == "saida" and (set_novo - set_ant):
                novos = ", ".join(sorted(set_novo - set_ant))
                achados.append(
                    _apontar_interface(
                        ctx.arquivo,
                        ctx.item,
                        PREDICADO_OFERTA_COMPAT,
                        f"campo '{nome}' alargou valores em enumerado fechado na saída de {prefixo} (novos: {novos})",
                    )
                )

    if sentido == "entrada":
        for nome, d_novo in sorted(novo_map.items()):
            if nome not in ant_map and not bool(d_novo.get("pode_faltar")):
                achados.append(
                    _apontar_interface(
                        ctx.arquivo,
                        ctx.item,
                        PREDICADO_OFERTA_COMPAT,
                        f"novo campo obrigatório '{nome}' acrescentado na entrada de {prefixo}",
                    )
                )
    return achados


def _comparar_operacao(
    nome: str,
    op_ant: Mapping[str, Any],
    op_novo: Mapping[str, Any],
    variantes_flag_novo: Mapping[str, str],
    ctx: _ContextoCompat,
) -> list[Apontamento]:
    achados: list[Apontamento] = []
    eh_escrita = "escrita" in str(op_ant.get("modo") or "").lower()

    flags_ant = _flags_da_operacao_oferta(op_ant, {})
    flags_novo_brutas = _flags_da_operacao_oferta(op_novo, {})
    for flag in sorted(flags_ant - flags_novo_brutas):
        coberta = flag in variantes_flag_novo and _canonizar_nome(flag, variantes_flag_novo) in flags_novo_brutas
        if not coberta:
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"opção '{flag}' retirada da operação '{nome}' sem variante nem depreciação prévia",
                )
            )
        elif ctx.tipo_interface == "verbo" and eh_escrita:
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"opção '{flag}' na operação de escrita '{nome}' virou variante (na escrita recusa com variante-em-escrita)",
                )
            )

    obrig_ant = op_ant.get("obrigacao") if isinstance(op_ant.get("obrigacao"), Mapping) else {}
    obrig_novo = op_novo.get("obrigacao") if isinstance(op_novo.get("obrigacao"), Mapping) else {}
    manda_ant = obrig_ant.get("manda") if isinstance(obrig_ant.get("manda"), Sequence) else ()
    manda_novo = obrig_novo.get("manda") if isinstance(obrig_novo.get("manda"), Sequence) else ()
    achados.extend(
        _comparar_lista_dados(manda_ant, manda_novo, sentido="entrada", prefixo=f"operação '{nome}'", ctx=ctx)
    )

    contra_ant = op_ant.get("contrapartida") if isinstance(op_ant.get("contrapartida"), Mapping) else {}
    contra_novo = op_novo.get("contrapartida") if isinstance(op_novo.get("contrapartida"), Mapping) else {}
    volta_ant = contra_ant.get("volta") if isinstance(contra_ant.get("volta"), Sequence) else ()
    volta_novo = contra_novo.get("volta") if isinstance(contra_novo.get("volta"), Sequence) else ()
    achados.extend(
        _comparar_lista_dados(volta_ant, volta_novo, sentido="saida", prefixo=f"operação '{nome}'", ctx=ctx)
    )

    rep_ant = str(contra_ant.get("repeticao") or "").strip()
    rep_novo = str(contra_novo.get("repeticao") or "").strip()
    if _ORDEM_REPETICAO.get(rep_novo, 0) < _ORDEM_REPETICAO.get(rep_ant, 0):
        achados.append(
            _apontar_interface(
                ctx.arquivo,
                ctx.item,
                PREDICADO_OFERTA_COMPAT,
                f"garantia de repetição enfraquecida em '{nome}' ({rep_ant!r} -> {rep_novo!r})",
            )
        )
    return achados


def _comparar_codigos(
    ant: Mapping[str, Any],
    novo: Mapping[str, Any],
    ctx: _ContextoCompat,
) -> list[Apontamento]:
    ant_raw = ant.get("codigos")
    novo_raw = novo.get("codigos")
    if not isinstance(ant_raw, Sequence) or isinstance(ant_raw, (str, bytes)):
        return []
    novo_map = {
        str(c.get("codigo") or "").strip(): c
        for c in (novo_raw if isinstance(novo_raw, Sequence) else ())
        if isinstance(c, Mapping) and str(c.get("codigo") or "").strip()
    }
    achados: list[Apontamento] = []
    for c_ant in ant_raw:
        if not isinstance(c_ant, Mapping):
            continue
        cod = str(c_ant.get("codigo") or "").strip()
        if not cod:
            continue
        if cod not in novo_map:
            if not _esta_depreciado(c_ant):
                achados.append(
                    _apontar_interface(
                        ctx.arquivo,
                        ctx.item,
                        PREDICADO_OFERTA_COMPAT,
                        f"código de recusa '{cod}' removido sem depreciação prévia",
                    )
                )
            continue
        c_novo = novo_map[cod]
        for campo in ("saida", "classe_saida", "classe", "status_http"):
            if campo in c_ant and c_ant.get(campo) != c_novo.get(campo):
                achados.append(
                    _apontar_interface(
                        ctx.arquivo,
                        ctx.item,
                        PREDICADO_OFERTA_COMPAT,
                        f"código '{cod}' mudou {campo} de {c_ant.get(campo)!r} para {c_novo.get(campo)!r}",
                    )
                )
    return achados


def _comparar_regras_tipo(
    ant: Mapping[str, Any],
    novo: Mapping[str, Any],
    ctx: _ContextoCompat,
) -> list[Apontamento]:
    achados: list[Apontamento] = []
    if ctx.tipo_interface == "api":
        for campo in ("metodo", "caminho", "operation_id", "tipo_midia_entrada", "tipo_midia_saida"):
            if ant.get(campo) != novo.get(campo):
                achados.append(
                    _apontar_interface(
                        ctx.arquivo,
                        ctx.item,
                        PREDICADO_OFERTA_COMPAT,
                        f"API mudou '{campo}' de {ant.get(campo)!r} para {novo.get(campo)!r}",
                    )
                )
        st_ant = set(ant.get("status_sucesso") or ())
        st_novo = set(novo.get("status_sucesso") or ())
        if st_ant != st_novo:
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"API mudou status_sucesso de {sorted(st_ant)} para {sorted(st_novo)}",
                )
            )
    elif ctx.tipo_interface == "recepcao":
        if ant.get("nome") != novo.get("nome"):
            achados.append(
                _apontar_interface(
                    ctx.arquivo, ctx.item, PREDICADO_OFERTA_COMPAT, "recepção mudou nome da tool"
                )
            )
        est_ant = (ant.get("estado") or {}).get("regime") if isinstance(ant.get("estado"), Mapping) else None
        est_novo = (novo.get("estado") or {}).get("regime") if isinstance(novo.get("estado"), Mapping) else None
        if est_ant != "sempre" and est_novo == "sempre":
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    "recepção passou sessao_id de opcional para obrigatório",
                )
            )
        if ant.get("matriz_is_error") != novo.get("matriz_is_error"):
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    "recepção alterou matriz_is_error",
                )
            )
        anot_novo = novo.get("anotacoes")
        if isinstance(anot_novo, Mapping):
            for chave, esperado in _ANOTACOES_UNIFORMES_PORTA.items():
                if chave in anot_novo and anot_novo.get(chave) is not esperado:
                    achados.append(
                        _apontar_interface(
                            ctx.arquivo,
                            ctx.item,
                            PREDICADO_OFERTA_COMPAT,
                            f"recepção afastou anotação '{chave}' do perfil uniforme da porta",
                        )
                    )
    elif ctx.tipo_interface == "biblioteca":
        sim_ant = {
            str(s.get("nome") or "").strip()
            for s in (ant.get("simbolos") or ())
            if isinstance(s, Mapping) and str(s.get("nome") or "").strip()
        }
        sim_novo = {
            str(s.get("nome") or "").strip()
            for s in (novo.get("simbolos") or ())
            if isinstance(s, Mapping) and str(s.get("nome") or "").strip()
        }
        for removido in sorted(sim_ant - sim_novo):
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"símbolo público '{removido}' removido da biblioteca",
                )
            )
    elif ctx.tipo_interface == "vista":
        ret_ant = ant.get("retencao") if isinstance(ant.get("retencao"), Mapping) else {}
        ret_novo = novo.get("retencao") if isinstance(novo.get("retencao"), Mapping) else {}
        seg_ant = _duracao_iso_segundos(ret_ant.get("prazo"))
        seg_novo = _duracao_iso_segundos(ret_novo.get("prazo"))
        if seg_ant is not None and seg_novo is not None and seg_novo < seg_ant:
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"prazo de retenção da vista encurtado ({ret_ant.get('prazo')} -> {ret_novo.get('prazo')})",
                )
            )
    elif ctx.tipo_interface == "verbo":
        if ant.get("leitura_do_que_entra") == "ignora-o-desconhecido" and novo.get(
            "leitura_do_que_entra"
        ) == "recusa-o-desconhecido":
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    "leitura_do_que_entra endurecida para recusa-o-desconhecido",
                )
            )
    return achados


def _comparar_oferta_yaml(
    ant: Mapping[str, Any],
    novo: Mapping[str, Any],
    ctx: _ContextoCompat,
) -> list[Apontamento]:
    achados: list[Apontamento] = []
    variantes_novo = _extrair_mapa_str(novo, "variantes")
    variantes_flag_novo = _extrair_mapa_str(novo, "variantes_flag")

    ops_ant = _operacoes_por_nome(ant, {})
    ops_novo = _operacoes_por_nome(novo, {})

    for nome, op_ant in sorted(ops_ant.items()):
        eh_escrita = "escrita" in str(op_ant.get("modo") or "").lower()
        if nome in ops_novo:
            achados.extend(
                _comparar_operacao(nome, op_ant, ops_novo[nome], variantes_flag_novo, ctx)
            )
            continue
        if _esta_depreciado(op_ant):
            continue
        alvo_var = _canonizar_nome(nome, variantes_novo) if nome in variantes_novo else ""
        if alvo_var and alvo_var in ops_novo:
            if ctx.tipo_interface == "verbo" and eh_escrita:
                achados.append(
                    _apontar_interface(
                        ctx.arquivo,
                        ctx.item,
                        PREDICADO_OFERTA_COMPAT,
                        f"operação de escrita '{nome}' renomeada para '{alvo_var}' via variante (na escrita recusa com variante-em-escrita)",
                    )
                )
            continue
        achados.append(
            _apontar_interface(
                ctx.arquivo,
                ctx.item,
                PREDICADO_OFERTA_COMPAT,
                f"operação '{nome}' retirada sem depreciação prévia",
            )
        )

    # Ofertas de operação única no topo (api, recepcao) também têm obrigacao/contrapartida na raiz.
    if not ops_ant and ("obrigacao" in ant or "contrapartida" in ant):
        achados.extend(_comparar_operacao(str(ant.get("nome") or ctx.tipo_interface), ant, novo, variantes_flag_novo, ctx))

    achados.extend(_comparar_codigos(ant, novo, ctx))
    achados.extend(_comparar_regras_tipo(ant, novo, ctx))
    return achados


def _sentido_schema(rel: str) -> str:
    baixo = rel.lower()
    if any(tok in baixo for tok in ("saida", "output", "desfecho", "retorno")):
        return "saida"
    return "entrada"


def _tipos_schema(no: Mapping[str, Any]) -> set[str]:
    bruto = no.get("type")
    if isinstance(bruto, str):
        return {bruto}
    if isinstance(bruto, Sequence) and not isinstance(bruto, (str, bytes)):
        return {str(t) for t in bruto}
    return set()


def _comparar_json_schema(
    ant: Mapping[str, Any],
    novo: Mapping[str, Any],
    *,
    sentido: str,
    caminho: str,
    ctx: _ContextoCompat,
) -> list[Apontamento]:
    achados: list[Apontamento] = []
    for comb in _COMBINADORES_NAO_MONOTONICOS:
        if ant.get(comb) != novo.get(comb):
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"combinador '{comb}' alterado em '{caminho}' — candidata, confirme lendo",
                    bloco="leia",
                )
            )

    t_ant, t_novo = _tipos_schema(ant), _tipos_schema(novo)
    if t_ant and t_novo and t_ant != t_novo:
        if sentido == "entrada" and (t_ant - t_novo):
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"tipo estreitado em '{caminho}' ({sorted(t_ant)} -> {sorted(t_novo)})",
                )
            )
        elif sentido == "saida" and (t_novo - t_ant):
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"tipo alargado na saída em '{caminho}' ({sorted(t_ant)} -> {sorted(t_novo)})",
                )
            )

    if "enum" in ant and "enum" in novo:
        e_ant = {json.dumps(v, sort_keys=True) for v in (ant.get("enum") or ())}
        e_novo = {json.dumps(v, sort_keys=True) for v in (novo.get("enum") or ())}
        if sentido == "entrada" and (e_ant - e_novo):
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"enum estreitado na entrada em '{caminho}'",
                )
            )
        if sentido == "saida" and (e_novo - e_ant):
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"enum fechado alargado na saída em '{caminho}'",
                )
            )

    if sentido == "saida":
        for fechamento in ("additionalProperties", "unevaluatedProperties"):
            if ant.get(fechamento) is not False and novo.get(fechamento) is False:
                achados.append(
                    _apontar_interface(
                        ctx.arquivo,
                        ctx.item,
                        PREDICADO_OFERTA_COMPAT,
                        f"esquema de saída fechado com '{fechamento}: false' em '{caminho}'",
                    )
                )

    req_ant = {str(r) for r in (ant.get("required") or ())}
    req_novo = {str(r) for r in (novo.get("required") or ())}
    if sentido == "entrada":
        for novo_req in sorted(req_novo - req_ant):
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"campo '{caminho}/{novo_req}' passou a ser obrigatório na entrada",
                )
            )
    else:
        for rem_req in sorted(req_ant - req_novo):
            achados.append(
                _apontar_interface(
                    ctx.arquivo,
                    ctx.item,
                    PREDICADO_OFERTA_COMPAT,
                    f"campo '{caminho}/{rem_req}' deixou de ser obrigatório na saída",
                )
            )

    props_ant = ant.get("properties") if isinstance(ant.get("properties"), Mapping) else {}
    props_novo = novo.get("properties") if isinstance(novo.get("properties"), Mapping) else {}
    for prop, sub_ant in sorted(props_ant.items()):
        if not isinstance(sub_ant, Mapping):
            continue
        if prop not in props_novo:
            if not _esta_depreciado(sub_ant):
                achados.append(
                    _apontar_interface(
                        ctx.arquivo,
                        ctx.item,
                        PREDICADO_OFERTA_COMPAT,
                        f"propriedade '{caminho}/{prop}' removida sem depreciação prévia",
                    )
                )
            continue
        sub_novo = props_novo[prop]
        if isinstance(sub_novo, Mapping):
            achados.extend(
                _comparar_json_schema(
                    sub_ant,
                    sub_novo,
                    sentido=sentido,
                    caminho=f"{caminho}/{prop}",
                    ctx=ctx,
                )
            )
    return achados


def _rodar_compatibilidade(
    raiz: Path,
    item: Mapping[str, Any],
    *,
    diff: DiffCodigo | None,
    git: Any,
    sha_base: str,
) -> tuple[list[Apontamento], list[tuple[str, str]]]:
    cid = str(item.get("id") or "A7").strip()
    if diff is None or not diff.tem_base or git is None or not sha_base:
        return [], [(cid, "sem base git para comparar oferta contra a main")]

    tocados = [
        rel
        for rel in sorted(diff.linhas_por_arquivo)
        if _tipo_interface_do_caminho(rel) is not None and (raiz / rel).is_file()
    ]
    if not tocados:
        return [], []

    achados: list[Apontamento] = []
    nao_conferidos: list[tuple[str, str]] = []
    for rel in tocados:
        tipo = _tipo_interface_do_caminho(rel)
        if tipo is None:
            continue
        conteudo_ant = git.conteudo(sha_base, rel)
        if conteudo_ant is None:
            nao_conferidos.append((f"{cid} ({rel})", "oferta nova sem versão anterior na main"))
            continue
        try:
            conteudo_novo = (raiz / rel).read_text(encoding="utf-8")
        except OSError as exc:
            nao_conferidos.append((f"{cid} ({rel})", f"não foi possível ler a versão nova: {exc}"))
            continue

        ctx = _ContextoCompat(arquivo=rel, item=item, tipo_interface=tipo)
        if tipo == "schema":
            ant_doc, err_a = _carregar_json_texto(conteudo_ant)
            novo_doc, err_n = _carregar_json_texto(conteudo_novo)
            if err_a or err_n or ant_doc is None or novo_doc is None:
                nao_conferidos.append((f"{cid} ({rel})", f"esquema ilegível: {err_a or err_n}"))
                continue
            achados.extend(
                _comparar_json_schema(
                    ant_doc,
                    novo_doc,
                    sentido=_sentido_schema(rel),
                    caminho="#",
                    ctx=ctx,
                )
            )
        else:
            ant_doc, err_a = _carregar_yaml_texto(conteudo_ant)
            novo_doc, err_n = _carregar_yaml_texto(conteudo_novo)
            if err_a or err_n or ant_doc is None or novo_doc is None:
                nao_conferidos.append((f"{cid} ({rel})", f"oferta ilegível: {err_a or err_n}"))
                continue
            achados.extend(_comparar_oferta_yaml(ant_doc, novo_doc, ctx))

    return achados, nao_conferidos


def verificar_contrato_interface(
    raiz: Path,
    *,
    predicados_ativos: Mapping[str, Mapping[str, Any]],
    diff: DiffCodigo | None = None,
    git: Any = None,
    sha_base: str = "",
    caminho_alvo: str | None = None,
    raiz_porta: Path | None = None,
) -> ResultadoInterface:
    """Executa os detectores determinísticos de contrato de interface ativos na régua.

    Compara ofertas contra registros e recepções (`OFERTA_DIVERGENTE_DO_SERVIDO`) e
    ofertas ou esquemas alterados contra a revisão base (`OFERTA_QUEBRA_COMPATIBILIDADE`).
    """
    apontamentos: list[Apontamento] = []
    nao_conferidos: list[tuple[str, str]] = []

    if PREDICADO_OFERTA_SERVIDO in predicados_ativos:
        ach_s, nc_s = _rodar_oferta_contra_servido(
            raiz,
            predicados_ativos[PREDICADO_OFERTA_SERVIDO],
            diff=diff,
            caminho_alvo=caminho_alvo,
            raiz_porta=raiz_porta,
        )
        apontamentos.extend(ach_s)
        nao_conferidos.extend(nc_s)

    if PREDICADO_OFERTA_COMPAT in predicados_ativos:
        ach_c, nc_c = _rodar_compatibilidade(
            raiz,
            predicados_ativos[PREDICADO_OFERTA_COMPAT],
            diff=diff,
            git=git,
            sha_base=sha_base,
        )
        apontamentos.extend(ach_c)
        nao_conferidos.extend(nc_c)

    return ResultadoInterface(
        apontamentos=tuple(apontamentos),
        nao_conferidos=tuple(nao_conferidos),
    )
