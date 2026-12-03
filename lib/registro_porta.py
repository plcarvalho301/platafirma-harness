"""O leitor único do registro da porta (registro/porta.yaml).

O registro diz quais verbos a porta executa e quais o modelo vê na lista de tools. Quem precisa dele importa
este módulo: a porta (`core/porta`), `acervo listar casa ferramental` e `acervo registrar --todos`.
A borda das telas lê só as faces, em borda/borda.py, porque a imagem dela leva só a biblioteca padrão e o
pyyaml. O bloco cercado de abertura/oficio-ferramental.md, que tinha três leitores à mão, saiu.

Forma: chaves `verbos` (slug -> atributos), `transporte` (nome da tool -> atributos opcionais) e,
opcionalmente, `retirados` (nome retirado -> sucessor). Atributos de verbo, todos opcionais: `nome` (slug
opcional: nome exibido na lista de tools), `modelo` (booleano, padrão true), `retido` (booleano, padrão
false: só serve com PF_TOOLS_LEVA2=1), `sempre_carregada` (booleano, padrão false), `descricao` (texto) e
`faces` (face -> {instancia, sem_instancia}). Chave fora desta lista é erro, e o registro inteiro passa a
ilegível: a porta falha fechada, sobe só com as tools de transporte e diz o motivo no journal.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

SLUG = re.compile(r"^[a-z][a-z0-9_-]*$")
ATRIBUTOS = frozenset({"modelo", "retido", "faces", "nome", "descricao", "sempre_carregada"})
ATRIBUTOS_DA_FACE = frozenset({"instancia", "sem_instancia"})
ATRIBUTOS_TRANSPORTE = frozenset({"descricao", "modelo", "sempre_carregada"})
CHAVES_TOPO_OBRIGATORIAS = frozenset({"verbos", "transporte"})
CHAVES_TOPO_PERMITIDAS = frozenset({"verbos", "transporte", "retirados"})
VERBOS_COM_GATILHO = frozenset(
    {"acervo", "busca", "casa", "dev", "expediente", "fila", "ops", "seg", "tarefas"}
)


class RegistroIlegivel(Exception):
    """O arquivo não existe, não é YAML ou não tem a forma do registro."""


def caminho_do(harness: str | Path) -> Path:
    """O registro dentro de uma raiz de harness (a release no ar, ou a bancada)."""
    return Path(harness) / "registro" / "porta.yaml"


def _carregar_projecao_gatilhos(
    projecao_gatilhos: Mapping[str, Any] | str | Path,
    arquivo: Path,
) -> Mapping[str, Any]:
    if isinstance(projecao_gatilhos, Mapping):
        dados: Any = projecao_gatilhos
    else:
        caminho = Path(projecao_gatilhos)
        try:
            dados = json.loads(caminho.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise RegistroIlegivel(f"{arquivo}: projeção de gatilhos ilegível em {caminho}: {e}") from e
    if not isinstance(dados, Mapping):
        raise RegistroIlegivel(f"{arquivo}: projeção de gatilhos tem de ser um mapa")
    bloco = dados.get("gatilhos") if isinstance(dados.get("gatilhos"), Mapping) else dados
    verbos_gat = bloco.get("verbos") if isinstance(bloco, Mapping) else None
    if not isinstance(verbos_gat, Mapping):
        raise RegistroIlegivel(f"{arquivo}: projeção de gatilhos sem mapa `verbos`")
    return verbos_gat


def _aplicar_gatilhos(
    verbos: dict[str, dict[str, Any]],
    projecao_gatilhos: Mapping[str, Any] | str | Path,
    arquivo: Path,
) -> None:
    gat_verbos = _carregar_projecao_gatilhos(projecao_gatilhos, arquivo)
    for slug, info in gat_verbos.items():
        if slug not in VERBOS_COM_GATILHO:
            raise RegistroIlegivel(
                f"{arquivo}: gatilho de porta fora dos nove verbos com gatilho: {slug!r}"
            )
        if slug not in verbos:
            raise RegistroIlegivel(
                f"{arquivo}: gatilho de porta aponta verbo ausente no registro: {slug!r}"
            )
        if not isinstance(info, Mapping):
            raise RegistroIlegivel(f"{arquivo}: entrada de gatilho inválida para {slug!r}")
        texto = info.get("texto")
        if not isinstance(texto, str) or not texto.strip():
            raise RegistroIlegivel(f"{arquivo}: gatilho {slug!r} sem texto válido")
        perm = info.get("permanente", False)
        if not isinstance(perm, bool):
            raise RegistroIlegivel(f"{arquivo}: gatilho {slug!r} com `permanente` não booleano")
        verbos[slug]["descricao"] = texto
        verbos[slug]["sempre_carregada"] = perm


def _ler_retirados(bruto: Any, arquivo: Path) -> dict[str, str]:
    if bruto is None:
        return {}
    if not isinstance(bruto, dict):
        raise RegistroIlegivel(f"{arquivo}: `retirados` tem de ser um mapa texto -> texto")
    saida: dict[str, str] = {}
    for origem, sucessor in bruto.items():
        if not isinstance(origem, str) or not origem.strip() or not isinstance(sucessor, str) or not sucessor.strip():
            raise RegistroIlegivel(
                f"{arquivo}: `retirados` exige pares texto não vazio -> texto não vazio ({origem!r}: {sucessor!r})"
            )
        saida[origem] = sucessor
    return saida


def _ler_transporte(bruto: Any, arquivo: Path) -> list[str]:
    transporte: list[str] = []
    for nome, atr_t in _mapa(bruto, arquivo, "transporte").items():
        atr_t = {} if atr_t is None else atr_t
        if not isinstance(atr_t, dict) or set(atr_t) - ATRIBUTOS_TRANSPORTE:
            raise RegistroIlegivel(
                f"{arquivo}: `transporte.{nome}` com atributo fora de {sorted(ATRIBUTOS_TRANSPORTE)}"
            )
        if "descricao" in atr_t and not isinstance(atr_t["descricao"], str):
            raise RegistroIlegivel(f"{arquivo}: `transporte.{nome}.descricao` tem de ser texto")
        for chave in ("modelo", "sempre_carregada"):
            if chave in atr_t and not isinstance(atr_t[chave], bool):
                raise RegistroIlegivel(f"{arquivo}: `transporte.{nome}.{chave}` tem de ser booleano")
        transporte.append(_slug(nome, arquivo))
    return transporte


def _validar_nomes_verbos(
    verbos: Mapping[str, Mapping[str, Any]],
    transporte: list[str],
    arquivo: Path,
) -> None:
    transporte_set = set(transporte)
    nomes_vistos: dict[str, str] = {}
    for slug, v in verbos.items():
        if "nome" in v:
            n = v["nome"]
            if n in transporte_set:
                raise RegistroIlegivel(f"{arquivo}: `verbos.{slug}.nome` ({n!r}) repete tool de transporte")
            if n in verbos and n != slug:
                raise RegistroIlegivel(f"{arquivo}: `verbos.{slug}.nome` ({n!r}) repete slug de outro verbo")
            if n in nomes_vistos:
                raise RegistroIlegivel(
                    f"{arquivo}: `verbos.{slug}.nome` ({n!r}) repete nome de outro verbo (`verbos.{nomes_vistos[n]}`)"
                )
            nomes_vistos[n] = slug


def carrega(
    arquivo: str | Path,
    projecao_gatilhos: Mapping[str, Any] | str | Path | None = None,
) -> dict:
    """Carrega `registro/porta.yaml` com padrões preenchidos e aplica `projecao_gatilhos` quando fornecida.

    Devolve `{"verbos": ..., "transporte": [nome, ...], "retirados": {slug: sucessor}}` na ordem do arquivo.
    Levanta `RegistroIlegivel` com o motivo em qualquer desvio de formato ou destino de gatilho inválido.
    """
    arquivo = Path(arquivo)
    try:
        texto = arquivo.read_text(encoding="utf-8")
    except OSError as e:
        raise RegistroIlegivel(f"{arquivo}: {e.strerror or type(e).__name__}") from e
    try:
        doc = yaml.safe_load(texto)
    except yaml.YAMLError as e:
        raise RegistroIlegivel(f"{arquivo}: não é YAML ({type(e).__name__})") from e
    if (
        not isinstance(doc, dict)
        or not CHAVES_TOPO_OBRIGATORIAS.issubset(doc)
        or set(doc) - CHAVES_TOPO_PERMITIDAS
    ):
        raise RegistroIlegivel(
            f"{arquivo}: esperadas as chaves `verbos`, `transporte` e opcionalmente `retirados`"
        )

    verbos = {
        _slug(slug, arquivo): _verbo(slug, atr, arquivo)
        for slug, atr in _mapa(doc["verbos"], arquivo, "verbos").items()
    }
    transporte = _ler_transporte(doc["transporte"], arquivo)
    retirados = _ler_retirados(doc.get("retirados"), arquivo)
    _validar_nomes_verbos(verbos, transporte, arquivo)

    if projecao_gatilhos is not None:
        _aplicar_gatilhos(verbos, projecao_gatilhos, arquivo)

    return {"verbos": verbos, "transporte": transporte, "retirados": retirados}


def visiveis(registro: dict) -> list[str]:
    """Os verbos que o modelo vê na lista de tools: `modelo` verdadeiro (os retidos entram: quem os segura é a
    porta, por PF_TOOLS_LEVA2)."""
    return [slug for slug, v in registro["verbos"].items() if v["modelo"]]


def retidos(registro: dict) -> set[str]:
    return {slug for slug, v in registro["verbos"].items() if v["retido"]}


def sempre_carregadas(registro: Mapping[str, Any]) -> set[str]:
    """Devolve os slugs marcados com `sempre_carregada: true` no registro carregado."""
    marcadas = {
        slug
        for slug, v in registro.get("verbos", {}).items()
        if isinstance(v, Mapping) and v.get("sempre_carregada") is True
    }
    transp = registro.get("transporte")
    if isinstance(transp, Mapping):
        marcadas.update(
            nome
            for nome, cfg in transp.items()
            if isinstance(cfg, Mapping) and cfg.get("sempre_carregada") is True
        )
    return marcadas


def exibido(registro: dict, slug: str) -> str:
    """O nome exibido da tool: o atributo `nome`, se declarado no verbo; senão, o próprio `slug`."""
    v = registro.get("verbos", {}).get(slug)
    if v and "nome" in v:
        return v["nome"]
    return slug


def _mapa(valor: object, arquivo: Path, onde: str) -> dict:
    if not isinstance(valor, dict) or not valor:
        raise RegistroIlegivel(f"{arquivo}: `{onde}` tem de ser um mapa com pelo menos um item")
    return valor


def _slug(slug: object, arquivo: Path) -> str:
    if not isinstance(slug, str) or not SLUG.match(slug):
        raise RegistroIlegivel(f"{arquivo}: nome fora da forma de slug: {slug!r}")
    return slug


def _verbo(slug: str, atr: object, arquivo: Path) -> dict:
    atr = {} if atr is None else atr
    if not isinstance(atr, dict) or set(atr) - ATRIBUTOS:
        raise RegistroIlegivel(f"{arquivo}: `verbos.{slug}` com atributo fora de {sorted(ATRIBUTOS)}")
    for chave in ("modelo", "retido", "sempre_carregada"):
        if chave in atr and not isinstance(atr[chave], bool):
            raise RegistroIlegivel(f"{arquivo}: `verbos.{slug}.{chave}` tem de ser booleano")
    faces = {}
    for face, cfg in (atr.get("faces") or {}).items():
        cfg = {} if cfg is None else cfg
        if not isinstance(cfg, dict) or set(cfg) - ATRIBUTOS_DA_FACE:
            raise RegistroIlegivel(
                f"{arquivo}: `verbos.{slug}.faces.{face}` com atributo fora de {sorted(ATRIBUTOS_DA_FACE)}"
            )
        sem = cfg.get("sem_instancia") or []
        if not isinstance(sem, list) or not all(isinstance(a, str) for a in sem):
            raise RegistroIlegivel(f"{arquivo}: `verbos.{slug}.faces.{face}.sem_instancia` tem de ser lista de atos")
        if "instancia" in cfg and not isinstance(cfg["instancia"], str):
            raise RegistroIlegivel(f"{arquivo}: `verbos.{slug}.faces.{face}.instancia` tem de ser texto")
        faces[_slug(face, arquivo)] = {k: cfg[k] for k in ("instancia", "sem_instancia") if k in cfg}
    res = {
        "modelo": atr.get("modelo", True),
        "retido": atr.get("retido", False),
        "sempre_carregada": atr.get("sempre_carregada", False),
        "faces": faces,
    }
    if "nome" in atr:
        nome = atr["nome"]
        if not isinstance(nome, str) or not SLUG.match(nome):
            raise RegistroIlegivel(f"{arquivo}: `verbos.{slug}.nome` fora da forma de slug: {nome!r}")
        res["nome"] = nome
    if "descricao" in atr:
        desc = atr["descricao"]
        if not isinstance(desc, str):
            raise RegistroIlegivel(f"{arquivo}: `verbos.{slug}.descricao` tem de ser texto")
        res["descricao"] = desc
    return res
