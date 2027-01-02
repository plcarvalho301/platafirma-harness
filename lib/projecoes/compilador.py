"""Compilador único de projeções da casa (política 0012).

Compila as projeções operacionais diretamente das fichas lidas pelo leitor único
(soquete UNIX ou modo biblioteca em processo, sem chamadas HTTP à Olaria), grava
em diretório imutável por digest (`$PROD_RAIZ/projecoes/<digest>/`), troca os
ponteiros `current` e `anterior` de forma atômica, reaproveita quando a fornada
e as fontes do harness não mudaram e herda `current` com aviso quando o banco ou
o leitor único estiverem fora do ar.

Códigos de saída da CLI:
- 0: compilado, reaproveitado, herdado, ativado ou revertido com sucesso
- 2: erro de uso / argumentos
- 3: leitor/banco indisponível e nenhuma projeção `current` válida para herdar
- 4: erro de compilação ou projeção ausente/corrompida
- 5: versão de formato da projeção desconhecida
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from stack_declara import stack_por_servico, stacks_por_componente, stacks_por_servico

if TYPE_CHECKING:
    from .vistas_de_dados import LugarDosRegistros

VERSAO_FORMATO: int = 1
TETO_GATILHO_CHARS: int = 1024
COMPOSICAO_DAS_STACKS = "registro/composicao-das-stacks.yaml"
VERBOS_COM_GATILHO: frozenset[str] = frozenset(
    {"acervo", "busca", "casa", "dados", "dev", "expediente", "fila", "ops", "seg", "tarefas"}
)

SAIDA_OK = 0
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
SAIDA_COMPILACAO = 4
SAIDA_VERSAO = 5

_MODO_DIR_PUBLICO = (
    stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH
)
_VIAS_GATILHO: frozenset[str] = frozenset({"tool-na-porta", "skill-no-harness"})
_PREFIXO_FAMILIA = "platafirma-"
_CLASSES_BASE = (
    "shape",
    "stack",
    "repositorio",
    "servico",
    "substrato",
    "componente",
    "dependencia-externa",
    "tela",
    "gatilho",
    "recepcao",
    "capacidade",
)
_CLASSES_COMPOSTAS = (
    "pipeline",
    "configuracao",
    "verbo",
    "ato",
    "parada",
    "perfil",
    "delegacao",
    "cadeirinha",
    "llm",
    "instrucao",
    "situacao",
    "vista",
    "distribuicao",
    "conjunto-de-dados",
    "indice",
    "procedimento",
    "exploracao",
    "missao",
    "habilidade",
    "cadeira",
    "produto",
    "alavanca",
    "politica",
    "bateria",
    "gabarito",
    "biblioteca",
    "tipo-de-ligacao",
)
_CODIGOS_INDISPONIVEL = frozenset(
    {
        "morada-sem-resposta",
        "tempo-esgotado",
        "dependencia-indisponivel",
        "leitor-ocupado",
        "casa-em-carga",
    }
)
_CODIGOS_TRANSITORIOS_LEITOR = frozenset(
    {
        "tempo-esgotado",
        "leitor-ocupado",
        "casa-em-carga",
    }
)
# 3 esperas progressivas (4 tentativas) cobrem o pico medido de trava (~3,1 s) sem saturar o pool do leitor.
_ESPERAS_RETENTATIVA_LEITOR_S: tuple[float, ...] = (0.5, 1.5, 3.0)


class ErroProjecao(RuntimeError):
    """Erro base do compilador e leitor de projeções."""


class ErroVersaoProjecao(ErroProjecao):
    """Projeção gravada com `versao_formato` desconhecida ou ausente."""


class ErroLeitorIndisponivel(ErroProjecao):
    """Leitor único (ou banco por trás dele) indisponível e sem projeção para herdar."""


class ErroCompilacaoProjecao(ErroProjecao):
    """Falha de validação ou materialização das projeções."""


@dataclass(frozen=True, slots=True)
class ResultadoCompilacao:
    """Resumo imutável de uma execução do compilador único de projeções."""

    fornada: str
    digest: str
    revisao: str
    compilado_em: str
    caminho: Path
    compilada: bool
    reaproveitada: bool = False
    herdada: bool = False
    ativada: bool = False
    aviso: str = ""
    projecoes: tuple[str, ...] = ()
    fluxos_alterados: bool = False


def raiz_projecoes(
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve o diretório raiz das projeções (`$PROD_RAIZ/projecoes`)."""
    if raiz is not None:
        return Path(raiz)
    amb = os.environ if env is None else env
    override = (amb.get("PF_PROJECOES_DIR") or "").strip()
    if override:
        return Path(override)
    return _raiz_producao(amb) / "projecoes"


def _raiz_producao(amb: Mapping[str, str]) -> Path:
    return Path(
        (
            amb.get("PROD_RAIZ")
            or amb.get("PF_RELEASE_RAIZ")
            or amb.get("PLATAFIRMA_RELEASE_RAIZ")
            or "/opt/platafirma"
        ).strip()
    )


def _pasta_dos_baldes(arvore_core: Path | str | None, env: Mapping[str, str] | None) -> Path | None:
    """Registro dos baldes na árvore pedida ou, sem ela, na release corrente de platafirma-core."""
    if arvore_core is not None:
        arvore = Path(arvore_core)
    else:
        arvore = _raiz_producao(os.environ if env is None else env) / "platafirma-core" / "current"
    pasta = arvore.resolve() / "registros" / "baldes"
    return pasta if pasta.is_dir() else None


def _documento_das_frases(arvore_casa: Path | str | None, env: Mapping[str, str] | None) -> Path | None:
    """Documento da lista de frases na árvore pedida ou, sem ela, na release corrente de platafirma-casa."""
    from .frases_da_fala import CAMINHO_DO_DOCUMENTO

    if arvore_casa is not None:
        arvore = Path(arvore_casa)
    else:
        arvore = _raiz_producao(os.environ if env is None else env) / "platafirma-casa" / "current"
    documento = arvore.resolve() / CAMINHO_DO_DOCUMENTO
    return documento if documento.is_file() else None


def _arvore_da_casa(arvore_casa: Path | str | None, env: Mapping[str, str] | None) -> Path | None:
    """Árvore da casa pedida ou, sem ela, a release corrente de platafirma-casa."""
    if arvore_casa is not None:
        return Path(arvore_casa)
    candidata = _raiz_producao(os.environ if env is None else env) / "platafirma-casa" / "current"
    resolvida = candidata.resolve()
    return resolvida if resolvida.is_dir() else None


def _arvore_do_motor(arvore_motor: Path | str | None, env: Mapping[str, str] | None) -> Path | None:
    """Árvore do motor pedida ou, sem ela, a release corrente de platafirma-motor com biblioteca:sintonia."""
    if arvore_motor is not None:
        return Path(arvore_motor)
    candidata = _raiz_producao(os.environ if env is None else env) / "platafirma-motor" / "current"
    resolvida = candidata.resolve()
    return resolvida if (resolvida / "sintonia" / "__init__.py").is_file() else None


def _lugar_dos_registros(
    arvore_harness: Path | None,
    arvore_core: Path | str | None,
    arvore_casa: Path | str | None,
    arvore_motor: Path | str | None,
    env: Mapping[str, str] | None,
) -> LugarDosRegistros:
    """Árvores dos registros de vista: as pedidas e, para os outros repositórios, a release corrente."""
    from .vistas_de_dados import LugarDosRegistros

    pedidas = {
        "platafirma-harness": arvore_harness,
        "platafirma-core": arvore_core,
        "platafirma-casa": arvore_casa,
        "platafirma-motor": arvore_motor,
    }
    return LugarDosRegistros(
        raiz_producao=_raiz_producao(os.environ if env is None else env),
        arvores={repo: Path(arvore) for repo, arvore in pedidas.items() if arvore is not None},
    )


def dir_current(
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Devolve o ponteiro `projecoes/current`."""
    return raiz_projecoes(raiz, env) / "current"


def dir_anterior(
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Devolve o ponteiro `projecoes/anterior`."""
    return raiz_projecoes(raiz, env) / "anterior"


def caminho_projecao(
    nome: str,
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Devolve o caminho de um artefato dentro de `projecoes/current`."""
    return dir_current(raiz, env) / nome


def _digest_canonico(dados: Any) -> str:
    serializado = json.dumps(dados, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serializado.encode("utf-8")).hexdigest()


def _agora_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validar_versao_formato(dados: Mapping[str, Any], origem: str = "") -> int:
    """Confere `versao_formato == VERSAO_FORMATO` e recusa versão desconhecida."""
    versao = dados.get("versao_formato")
    if versao is None and isinstance(dados.get("procedencia"), Mapping):
        versao = dados["procedencia"].get("versao_formato")
    if isinstance(versao, bool) or not isinstance(versao, int) or versao != VERSAO_FORMATO:
        detalhe = f" em {origem}" if origem else ""
        raise ErroVersaoProjecao(
            f"versao_formato={versao!r} desconhecida{detalhe}; esperado {VERSAO_FORMATO}"
        )
    return versao


def ler_manifesto(
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Lê e valida `projecoes/current/manifesto.json`."""
    arq = caminho_projecao("manifesto.json", raiz, env)
    if not arq.is_file():
        raise ErroCompilacaoProjecao(f"manifesto de projeções ausente em {arq}")
    try:
        dados = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ErroCompilacaoProjecao(f"manifesto de projeções ilegível em {arq}: {exc}") from exc
    if not isinstance(dados, dict):
        raise ErroCompilacaoProjecao(f"manifesto de projeções inválido em {arq}")
    validar_versao_formato(dados, str(arq))
    return dados


def ler_projecao_json(
    nome: str,
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    *,
    caminho_explicito: Path | str | None = None,
) -> dict[str, Any]:
    """Lê uma projeção JSON e recusa formato desconhecido."""
    arq = Path(caminho_explicito) if caminho_explicito is not None else caminho_projecao(nome, raiz, env)
    if not arq.is_file():
        raise ErroCompilacaoProjecao(f"projeção ausente em {arq}")
    try:
        dados = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ErroCompilacaoProjecao(f"projeção ilegível em {arq}: {exc}") from exc
    if not isinstance(dados, dict):
        raise ErroCompilacaoProjecao(f"projeção inválida em {arq}")
    if "procedencia" in dados or "versao_formato" in dados:
        validar_versao_formato(dados, str(arq))
    return dados


def _carregar_yaml(texto: str) -> Any:
    if not texto or not texto.strip():
        return []
    try:
        import yaml  # type: ignore[import-untyped]
    except ModuleNotFoundError as exc:
        raise ErroCompilacaoProjecao(
            "PyYAML é obrigatório para compilar projeções a partir do YAML do leitor único"
        ) from exc
    return yaml.safe_load(texto)


def _extrair_lista_fichas(texto_yaml: str) -> list[dict[str, Any]]:
    carregado = _carregar_yaml(texto_yaml)
    if isinstance(carregado, list):
        return [dict(item) for item in carregado if isinstance(item, Mapping)]
    if isinstance(carregado, Mapping):
        # O lote de `shape` vem em `classes`, `tipo-de-ligacao` em `tipos_de_ligacao` e o resto em `fichas`.
        for chave_lista in ("fichas", "classes", "tipos_de_ligacao"):
            bruto = carregado.get(chave_lista)
            if isinstance(bruto, list):
                return [dict(item) for item in bruto if isinstance(item, Mapping)]
    return []


def _slug_da_ficha(ficha: Mapping[str, Any], prefixo: str) -> str:
    slug = str(ficha.get("slug") or "").strip()
    if slug:
        return slug.removeprefix(f"{prefixo}:")
    chave = str(ficha.get("chave") or "").strip()
    if chave:
        return chave.removeprefix(f"{prefixo}:")
    return ""


def _primeiro_campo(ficha: Mapping[str, Any], *nomes: str, padrao: Any = None) -> Any:
    fontes: list[Mapping[str, Any]] = [ficha]
    for sub in ("dados", "propriedades"):
        bloco = ficha.get(sub)
        if isinstance(bloco, Mapping):
            fontes.append(bloco)
    for fonte in fontes:
        for nome in nomes:
            if nome in fonte and fonte[nome] is not None:
                return fonte[nome]
    return padrao


def _escalar(valor: Any, padrao: Any = "") -> Any:
    """Desembrulha valor único quando a ficha da Olaria entrega lista de 1 elemento."""
    if isinstance(valor, list):
        return valor[0] if valor else padrao
    return padrao if valor is None else valor


def _lista_texto(valor: Any) -> list[str]:
    if valor is None:
        return []
    if isinstance(valor, str):
        limpo = valor.strip()
        return [limpo] if limpo else []
    if isinstance(valor, Sequence) and not isinstance(valor, (str, bytes)):
        return [str(v).strip() for v in valor if str(v).strip()]
    return []


def _alvos_ligacao(ficha: Mapping[str, Any], nome_ligacao: str) -> list[str]:
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return []
    bruto = ligs.get(nome_ligacao)
    if bruto is None and isinstance(ligs.get("saida"), Mapping):
        bruto = ligs["saida"].get(nome_ligacao)
    if bruto is None:
        return []
    lista = bruto if isinstance(bruto, list) else [bruto]
    alvos: list[str] = []
    for item in lista:
        if isinstance(item, str) and item.strip():
            alvos.append(item.strip())
        elif isinstance(item, Mapping):
            alvo = str(item.get("alvo") or item.get("chave") or "").strip()
            if alvo:
                alvos.append(alvo)
    return alvos


def _ordem_compose(caminho: str) -> tuple[int, str]:
    """Base canônica primeiro (0), overlays nomeados como `.gpu.yml` depois (1) e `override` por último (2)."""
    nome = Path(caminho).name.lower()
    if nome in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
        return (0, caminho)
    if "override" in nome:
        return (2, caminho)
    return (1, caminho)


def _normalizar_compose(valor: Any) -> Any:
    if isinstance(valor, list):
        itens = [str(c).strip() for c in valor if str(c).strip()]
        if len(itens) == 1:
            return itens[0]
        return sorted(itens, key=_ordem_compose)
    return str(valor or "").strip()


def _repo_de_compose(compose_val: Any) -> str:
    """Extrai o repositório a partir de caminhos sob `/current/<familia>/...` no campo `compose`."""
    caminhos = compose_val if isinstance(compose_val, list) else ([compose_val] if compose_val else [])
    for bruto in caminhos:
        texto = str(bruto or "").strip()
        if "/current/" not in texto:
            continue
        resto = texto.split("/current/", 1)[1]
        curta = resto.split("/", 1)[0].strip()
        if curta:
            return curta if curta.startswith(_PREFIXO_FAMILIA) else f"{_PREFIXO_FAMILIA}{curta}"
    return ""


def carregar_composicao_das_stacks(arvore: Path | None = None) -> dict[str, dict[str, Any]]:
    """Lê `registro/composicao-das-stacks.yaml` da árvore do harness, por slug de stack."""
    arquivo = (arvore or Path(__file__).resolve().parents[2]) / COMPOSICAO_DAS_STACKS
    try:
        documento = _carregar_yaml(arquivo.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ErroCompilacaoProjecao(f"composição das stacks ilegível em {arquivo}: {exc}") from exc
    stacks = documento.get("stacks") if isinstance(documento, Mapping) else None
    if not isinstance(stacks, Mapping):
        raise ErroCompilacaoProjecao(f"{arquivo}: falta o mapa `stacks`")
    return {str(slug): dict(item) for slug, item in stacks.items() if isinstance(item, Mapping)}


def _contar_repos_por_stack(
    fichas_stack: Sequence[Mapping[str, Any]],
    fichas_componente: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, int]]:
    """Conta, por stack, quantos componentes que ela alcança moram em cada repositório.

    A stack alcança o componente que compõe um serviço dela e o que ela declara direto.
    """
    por_servico = stacks_por_servico(fichas_stack)
    por_componente = stacks_por_componente(fichas_stack)

    contagem: dict[str, dict[str, int]] = {}
    for ficha_comp in fichas_componente:
        repos = [
            alvo.removeprefix("repositorio:").strip()
            for alvo in _alvos_ligacao(ficha_comp, "versiona-se-em")
            if alvo.removeprefix("repositorio:").strip()
        ]
        if not repos:
            continue
        repo = repos[0]
        alcancadas = [st for srv in _alvos_ligacao(ficha_comp, "compoe") for st in por_servico.get(srv, ())]
        chave_comp = f"componente:{_slug_da_ficha(ficha_comp, 'componente')}"
        alcancadas += [st for st in por_componente.get(chave_comp, ()) if st not in alcancadas]
        for chave_stack in alcancadas:
            mapa = contagem.setdefault(chave_stack.removeprefix("stack:"), {})
            mapa[repo] = mapa.get(repo, 0) + 1
    return contagem


def _indexar_repos_por_stack(contagem: Mapping[str, Mapping[str, int]]) -> dict[str, str]:
    """Escolhe o repositório que guarda a maioria dos componentes; o empate fica sem repositório."""
    resolvidos: dict[str, str] = {}
    for stack_slug, mapa in contagem.items():
        ordenados = sorted(mapa.items(), key=lambda par: (-par[1], par[0]))
        if len(ordenados) == 1 or ordenados[0][1] > ordenados[1][1]:
            resolvidos[stack_slug] = ordenados[0][0]
    return resolvidos


def _resolver_repo_stack(slug: str, compose_val: Any, repo_por_stack: Mapping[str, str]) -> str:
    return _repo_de_compose(compose_val) or repo_por_stack.get(slug, "")


def _hosts_da_stack(ficha: Mapping[str, Any]) -> list[str]:
    alvos = [a for a in _alvos_ligacao(ficha, "roda-em") if a.startswith("host:")]
    return sorted({a.removeprefix("host:").strip() for a in alvos if a.removeprefix("host:").strip()})


def _bibliotecas_da_stack(ficha: Mapping[str, Any]) -> list[str]:
    alvos = [a for a in _alvos_ligacao(ficha, "importa") if a.startswith("biblioteca:")]
    return sorted({a.removeprefix("biblioteca:").strip() for a in alvos if a.removeprefix("biblioteca:").strip()})


def _compilar_uma_stack(
    ficha: Mapping[str, Any],
    slug: str,
    repo_por_stack: Mapping[str, str],
    outras_fontes: Collection[str],
) -> dict[str, Any]:
    compose_val = _normalizar_compose(_primeiro_campo(ficha, "compose", padrao=""))
    repo = _resolver_repo_stack(slug, compose_val, repo_por_stack)
    rotas_bruto = _primeiro_campo(ficha, "rotas", padrao=None)
    rotas = (
        _escalar(rotas_bruto, None)
        if isinstance(rotas_bruto, list) and len(rotas_bruto) == 1
        else rotas_bruto
    )
    return {
        "slug": slug,
        "forma": str(_escalar(_primeiro_campo(ficha, "forma", padrao="conteiner"))).strip() or "conteiner",
        "repo": repo,
        "fontes": [r for r in (repo, *sorted(set(outras_fontes) - {repo})) if r],
        "hosts": _hosts_da_stack(ficha),
        "bibliotecas": _bibliotecas_da_stack(ficha),
        "papel": str(_escalar(_primeiro_campo(ficha, "papel", "resumo", padrao=""))).strip(),
        "critico": bool(_escalar(_primeiro_campo(ficha, "critico", padrao=False), False)),
        "projeto": str(_escalar(_primeiro_campo(ficha, "projeto", padrao="")) or "").strip(),
        "compose": compose_val,
        "profiles": _lista_texto(_primeiro_campo(ficha, "profiles", "perfis")),
        "via_atualizacao": str(
            _escalar(_primeiro_campo(ficha, "via", "via-de-atualizacao", "via_atualizacao", padrao="")) or ""
        ).strip(),
        "pre_build": str(_escalar(_primeiro_campo(ficha, "pre-build", "pre_build", padrao="")) or "").strip(),
        "pre_requisitos": _lista_texto(_primeiro_campo(ficha, "pre-requisitos", "pre_requisitos")),
        "depois": _lista_texto(_primeiro_campo(ficha, "depois")),
        "rotas": rotas if rotas is not None else [],
        "segredos": _lista_texto(_primeiro_campo(ficha, "segredos", padrao=[])),
        "reversao": _escalar(_primeiro_campo(ficha, "volta", "reversao", padrao=None), None),
        "gate": _escalar(_primeiro_campo(ficha, "gate", padrao=None), None),
        "nota": str(_escalar(_primeiro_campo(ficha, "nota", padrao="")) or "").strip(),
    }


def compilar_stacks(
    fichas_stack: Sequence[Mapping[str, Any]],
    fichas_componente: Sequence[Mapping[str, Any]] = (),
    composicao: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Compila a projeção operacional de stacks a partir das fichas de `stack`.

    `repo` é o repositório em que a stack mora; `fontes` são todos de que ela é feita.
    """
    contagem = _contar_repos_por_stack(fichas_stack, fichas_componente)
    repo_por_stack = _indexar_repos_por_stack(contagem)
    itens: list[dict[str, Any]] = []
    for ficha in fichas_stack:
        slug = _slug_da_ficha(ficha, "stack")
        if not slug:
            continue
        declaradas = _lista_texto((composicao or {}).get(slug, {}).get("fontes"))
        outras_fontes = {*contagem.get(slug, {}), *declaradas}
        itens.append(_compilar_uma_stack(ficha, slug, repo_por_stack, outras_fontes))
    itens.sort(key=lambda item: item["slug"])
    return itens


def compilar_familias(fichas_repo: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Compila o mapa `familia -> url` a partir das fichas de `repositorio`."""
    familias: dict[str, str] = {}
    for ficha in fichas_repo:
        slug = _slug_da_ficha(ficha, "repositorio")
        if not slug:
            continue
        url = str(
            _escalar(
                _primeiro_campo(
                    ficha,
                    "endereco-clone",
                    "endereco_clone",
                    "url",
                    "url-forge",
                    "url_forge",
                    "forge",
                    "remoto",
                    padrao="",
                )
            )
            or ""
        ).strip()
        if url:
            familias[slug] = url
    return dict(sorted(familias.items()))


def _eh_leitura_reservada(ficha: Mapping[str, Any]) -> bool:
    val = _escalar(_primeiro_campo(ficha, "leitura-reservada", "leitura_reservada", padrao=False), False)
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("true", "sim", "1")


def _compilar_bancos_filtrado(
    fichas_substrato: Sequence[Mapping[str, Any]],
    *,
    reservados: bool,
) -> dict[str, dict[str, Any]]:
    bancos: dict[str, dict[str, Any]] = {}
    for ficha in fichas_substrato:
        if _eh_leitura_reservada(ficha) is not reservados:
            continue
        conteiner = str(_escalar(_primeiro_campo(ficha, "conteiner", "container", padrao="")) or "").strip()
        base = str(_escalar(_primeiro_campo(ficha, "base", "banco-base", "banco_base", padrao="")) or "").strip()
        dono = str(_escalar(_primeiro_campo(ficha, "dono-banco", "dono_banco", "dono", padrao="")) or "").strip()
        slug_banco = str(
            _escalar(_primeiro_campo(ficha, "banco-slug", "banco_slug", "banco", padrao="")) or ""
        ).strip()
        if not (slug_banco and conteiner and base and dono):
            continue
        entrada: dict[str, Any] = {
            "conteiner": conteiner,
            "base": base,
            "dono": dono,
        }
        slug_ficha = _slug_da_ficha(ficha, "substrato")
        if slug_ficha:
            entrada["substrato"] = slug_ficha
        porta = _escalar(_primeiro_campo(ficha, "porta", "porta-banco", "porta_banco"), None)
        if isinstance(porta, int) and not isinstance(porta, bool):
            entrada["porta"] = porta
        elif isinstance(porta, str) and porta.strip().isdigit():
            entrada["porta"] = int(porta.strip())
        ddl = str(_escalar(_primeiro_campo(ficha, "ddl", "caminho-ddl", "caminho_ddl", padrao="")) or "").strip()
        if ddl:
            entrada["ddl"] = ddl
        guarda = str(
            _escalar(_primeiro_campo(ficha, "o-que-guarda", "o_que_guarda", "resumo", padrao="")) or ""
        ).strip()
        if guarda:
            entrada["o_que_guarda"] = guarda
        bancos[slug_banco] = entrada
    return dict(sorted(bancos.items()))


def compilar_bancos(fichas_substrato: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Compila o inventário de bancos abertos da casa a partir das fichas de `substrato`."""
    return _compilar_bancos_filtrado(fichas_substrato, reservados=False)


def compilar_bancos_reservados(fichas_substrato: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Compila o inventário de bancos com `leitura-reservada` a partir das fichas de `substrato`."""
    return _compilar_bancos_filtrado(fichas_substrato, reservados=True)


_CANAL_HUB_DA_CASA = "canal:hub-da-casa"


def compilar_telas(
    fichas_tela: Sequence[Mapping[str, Any]],
    fichas_stack: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Compila a lista ordenada de telas do menu do hub a partir das fichas de `tela`.

    A stack de cada tela é a que declara o serviço que a implementa.
    """
    stack_do_servico = stack_por_servico(fichas_stack)
    telas: list[dict[str, Any]] = []
    for ficha in fichas_tela:
        slug = _slug_da_ficha(ficha, "tela")
        if not slug:
            continue
        if _CANAL_HUB_DA_CASA not in _alvos_ligacao(ficha, "faz-parte-de"):
            continue
        pos_bruta = _escalar(_primeiro_campo(ficha, "posicao", padrao=None), None)
        if pos_bruta is None or isinstance(pos_bruta, bool):
            continue
        try:
            posicao = int(pos_bruta)
        except (TypeError, ValueError):
            continue
        origem = str(_escalar(_primeiro_campo(ficha, "origem", padrao="")) or "").strip()
        href = str(_escalar(_primeiro_campo(ficha, "href", padrao="")) or "").strip()
        if not origem or not href:
            continue
        rotulo = str(_escalar(_primeiro_campo(ficha, "rotulo", "nome", padrao=slug)) or slug).strip()
        face = _escalar(_primeiro_campo(ficha, "face", padrao=None), None)
        if face is not None:
            face = str(face).strip() or None
        familia = str(
            _escalar(_primeiro_campo(ficha, "familia-de-release", "familia_de_release", "familia", padrao="")) or ""
        ).strip()
        stack = next(
            (stack_do_servico[srv] for srv in _alvos_ligacao(ficha, "implementado-por") if srv in stack_do_servico),
            "",
        ).removeprefix("stack:")
        telas.append(
            {
                "id": slug,
                "rotulo": rotulo,
                "origem": origem,
                "href": href,
                "posicao": posicao,
                "face": face,
                "familia": familia,
                "stack": stack,
            }
        )
    telas.sort(key=lambda item: (item["posicao"], item["id"]))
    return telas


def compilar_capacidades(
    fichas_capacidade: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Compila a lista ordenada de capacidades vivas a partir das fichas de `capacidade`."""
    itens: list[dict[str, Any]] = []
    for ficha in fichas_capacidade:
        slug = _slug_da_ficha(ficha, "capacidade")
        if not slug:
            continue
        rotulo = (
            str(_escalar(_primeiro_campo(ficha, "rotulo", padrao=slug)) or "").strip() or slug
        )
        diferenciacao = str(
            _escalar(_primeiro_campo(ficha, "diferenciacao", padrao="")) or ""
        ).strip()
        alvos_autoridade = _alvos_ligacao(ficha, "esta-sob-autoridade-de")
        autoridade = (
            alvos_autoridade[0].removeprefix("cadeira:").strip() if alvos_autoridade else ""
        )
        alvos_pai = _alvos_ligacao(ficha, "faz-parte-de")
        pai = alvos_pai[0].removeprefix("capacidade:").strip() or None if alvos_pai else None
        alvos_cuida = _alvos_ligacao(ficha, "cuida-de")
        cuida_de = alvos_cuida[0].removeprefix("shape:").strip() or None if alvos_cuida else None
        itens.append(
            {
                "slug": slug,
                "rotulo": rotulo,
                "diferenciacao": diferenciacao,
                "autoridade": autoridade,
                "pai": pai,
                "cuida_de": cuida_de,
            }
        )
    itens.sort(key=lambda item: item["slug"])
    return itens


def compilar_terceiros(
    fichas_stack: Sequence[Mapping[str, Any]],
    fichas_dependencia: Sequence[Mapping[str, Any]],
    composicao: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Compila os arquivos de terceiro que a promoção baixa para a árvore.

    A stack aponta a dependência por `depende-de`, a ficha da dependência dá o endereço e o
    hash, e a composição das stacks dá o destino, na forma `<repositório>@<caminho>`. Quando o
    arquivo baixado é um pacote, o destino é um mapa com `lugar`, `membro` e `executavel`.
    """
    por_chave = {
        f"dependencia-externa:{_slug_da_ficha(f, 'dependencia-externa')}": f for f in fichas_dependencia
    }
    itens: list[dict[str, Any]] = []
    for ficha in fichas_stack:
        slug = _slug_da_ficha(ficha, "stack")
        destinos = composicao.get(slug, {}).get("terceiros")
        if not isinstance(destinos, Mapping):
            continue
        apontadas = set(_alvos_ligacao(ficha, "depende-de"))
        for chave, valor in destinos.items():
            forma = valor if isinstance(valor, Mapping) else {"lugar": valor}
            dependencia = por_chave.get(chave, {}) if chave in apontadas else {}
            pino = str(_escalar(_primeiro_campo(dependencia, "pino"))).strip()
            endereco = str(_escalar(_primeiro_campo(dependencia, "endereco"))).strip()
            familia, _, destino = str(forma.get("lugar") or "").strip().partition("@")
            if not (pino and endereco and familia and destino):
                sys.stderr.write(
                    f"terceiros: aviso [stack:{slug}] {chave} sem ligação, endereço, hash ou destino; "
                    "o arquivo não será baixado\n"
                )
                continue
            item: dict[str, Any] = {
                "nome": chave.rsplit(":", 1)[-1],
                "familia": familia,
                "destino": destino,
                "sha256": pino.removeprefix("sha256:"),
                "url": endereco,
            }
            if forma.get("membro"):
                item["membro"] = str(forma["membro"]).strip()
            if forma.get("executavel") is True:
                item["executavel"] = True
            itens.append(item)
    itens.sort(key=lambda item: (item["familia"], item["destino"], item["nome"]))
    return itens


def _extrair_campos_gatilho(ficha: Mapping[str, Any], chave_ficha: str) -> tuple[str, str, bool]:
    texto_bruto = _escalar(_primeiro_campo(ficha, "texto", padrao=None), None)
    if not isinstance(texto_bruto, str) or not texto_bruto.strip():
        raise ErroCompilacaoProjecao(f"{chave_ficha}: campo canônico `texto` ausente ou vazio")
    chars = len(texto_bruto)
    if chars > TETO_GATILHO_CHARS:
        raise ErroCompilacaoProjecao(
            f"{chave_ficha}: texto excede o teto de {TETO_GATILHO_CHARS} caracteres ({chars} caracteres)"
        )
    via_bruto = _escalar(_primeiro_campo(ficha, "via", padrao=None), None)
    via = via_bruto.strip() if isinstance(via_bruto, str) else ""
    if via not in _VIAS_GATILHO:
        raise ErroCompilacaoProjecao(
            f"{chave_ficha}: via inválida {via_bruto!r}; esperado uma de {sorted(_VIAS_GATILHO)}"
        )
    perm_bruto = _escalar(_primeiro_campo(ficha, "permanente", padrao=False), False)
    if not isinstance(perm_bruto, bool):
        raise ErroCompilacaoProjecao(
            f"{chave_ficha}: campo `permanente` deve ser booleano (recebido {perm_bruto!r})"
        )
    return texto_bruto, via, perm_bruto


def mapear_verbos_por_gatilho(fichas_recepcao: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Liga cada `gatilho:<slug>` ao verbo exposto pela mesma ficha `recepcao:*`.

    A recepção que expõe vários liga o gatilho ao verbo de mesmo nome. Duas recepções podem expor o mesmo
    gatilho só se o ligarem ao mesmo verbo, como na troca das recepções por verbo pela única (#5325).
    """
    verbo_por_gatilho: dict[str, str] = {}
    for ficha in fichas_recepcao:
        chave = str(ficha.get("chave") or f"recepcao:{_slug_da_ficha(ficha, 'recepcao')}").strip()
        expostos = _alvos_ligacao(ficha, "expoe")
        gatilhos = [alvo for alvo in expostos if alvo.startswith("gatilho:")]
        verbos = [alvo.removeprefix("verbo:").strip() for alvo in expostos if alvo.startswith("verbo:")]
        if len(gatilhos) == 1 and len(verbos) == 1:
            pares = {gatilhos[0]: verbos[0]}
        else:
            pares = {g: g.removeprefix("gatilho:").strip() for g in gatilhos}
        if not pares or set(pares.values()) != set(verbos):
            raise ErroCompilacaoProjecao(
                f"{chave}: a recepção precisa expor, para cada gatilho, o verbo de mesmo nome (recebido {expostos!r})"
            )
        for gatilho, verbo in pares.items():
            if verbo_por_gatilho.setdefault(gatilho, verbo) != verbo:
                raise ErroCompilacaoProjecao(f"{chave}: {gatilho} já está exposto por outra recepção")
    return verbo_por_gatilho


def _validar_destino_porta_gatilho(
    chave_ficha: str,
    verbo_por_gatilho: Mapping[str, str],
    verbos_porta_set: set[str] | None,
) -> str:
    verbo_slug = verbo_por_gatilho.get(chave_ficha)
    if verbo_slug is None:
        raise ErroCompilacaoProjecao(
            f"{chave_ficha}: nenhuma ficha recepcao:* expõe este gatilho tool-na-porta com um verbo"
        )
    if verbo_slug not in VERBOS_COM_GATILHO:
        raise ErroCompilacaoProjecao(
            f"{chave_ficha}: destino de porta inválido {verbo_slug!r}; "
            f"permitidos: {sorted(VERBOS_COM_GATILHO)}"
        )
    if verbos_porta_set is not None and verbo_slug not in verbos_porta_set:
        raise ErroCompilacaoProjecao(
            f"{chave_ficha}: destino de porta {verbo_slug!r} ausente em registro/porta.yaml"
        )
    return verbo_slug


def compilar_gatilhos(
    fichas_gatilho: Sequence[Mapping[str, Any]],
    fichas_recepcao: Sequence[Mapping[str, Any]],
    verbos_porta: Collection[str] | None = None,
) -> dict[str, Any]:
    """Compila as fichas `gatilho:*` em verbos da porta e skills do harness.

    O verbo de cada ferramenta vem da `recepcao:*` que expõe o gatilho; o `dispara` do gatilho
    não entra na conta e pode apontar a instrução.
    """
    verbos_porta_set = set(verbos_porta) if verbos_porta is not None else None
    verbo_por_gatilho = mapear_verbos_por_gatilho(fichas_recepcao)
    verbos: dict[str, dict[str, Any]] = {}
    skills: dict[str, dict[str, Any]] = {}
    permanentes: set[str] = set()

    for ficha in fichas_gatilho:
        slug = _slug_da_ficha(ficha, "gatilho")
        if not slug:
            continue
        chave_ficha = str(ficha.get("chave") or f"gatilho:{slug}").strip()
        texto, via, permanente = _extrair_campos_gatilho(ficha, chave_ficha)
        chars = len(texto)
        if via == "tool-na-porta":
            verbo_slug = _validar_destino_porta_gatilho(chave_ficha, verbo_por_gatilho, verbos_porta_set)
            if verbo_slug in verbos:
                raise ErroCompilacaoProjecao(
                    f"{chave_ficha}: destino de porta duplicado {verbo_slug!r}"
                )
            verbos[verbo_slug] = {
                "ficha": chave_ficha,
                "verbo": verbo_slug,
                "texto": texto,
                "permanente": permanente,
                "via": via,
                "chars": chars,
            }
            if permanente:
                permanentes.add(verbo_slug)
        else:
            if slug in skills:
                raise ErroCompilacaoProjecao(f"{chave_ficha}: skill duplicada {slug!r}")
            skills[slug] = {
                "ficha": chave_ficha,
                "skill": slug,
                "texto": texto,
                "permanente": permanente,
                "via": via,
                "chars": chars,
            }
            if permanente:
                permanentes.add(slug)

    return {
        "teto_chars": TETO_GATILHO_CHARS,
        "permanentes": sorted(permanentes),
        "verbos": dict(sorted(verbos.items())),
        "skills": dict(sorted(skills.items())),
    }


def _carregar_porta_base(porta: Path | str | Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(porta, Mapping):
        doc: Any = porta
    else:
        caminho = Path(porta)
        try:
            doc = _carregar_yaml(caminho.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ErroCompilacaoProjecao(f"registro da porta ilegível em {caminho}: {exc}") from exc
    if not isinstance(doc, Mapping) or not isinstance(doc.get("verbos"), Mapping):
        raise ErroCompilacaoProjecao("registro da porta inválido: mapa `verbos` ausente")
    return doc


def _normalizar_transporte_manifesto(bruto: Any) -> dict[str, dict[str, Any]]:
    if isinstance(bruto, Mapping):
        saida: dict[str, dict[str, Any]] = {}
        for nome, atr_raw in bruto.items():
            atr = atr_raw if isinstance(atr_raw, Mapping) else {}
            entrada: dict[str, Any] = {
                "modelo": bool(atr.get("modelo", True)),
                "sempre_carregada": bool(atr.get("sempre_carregada", False)),
            }
            if isinstance(atr.get("descricao"), str):
                entrada["descricao"] = atr["descricao"]
            saida[str(nome)] = entrada
        return saida
    if isinstance(bruto, Sequence) and not isinstance(bruto, (str, bytes)):
        return {
            str(nome): {"modelo": True, "sempre_carregada": False}
            for nome in bruto
            if str(nome).strip()
        }
    return {}


def _normalizar_verbo_manifesto(atr_raw: Any) -> dict[str, Any]:
    atr = atr_raw if isinstance(atr_raw, Mapping) else {}
    faces_raw = atr.get("faces")
    entrada: dict[str, Any] = {
        "modelo": bool(atr.get("modelo", True)),
        "retido": bool(atr.get("retido", False)),
        "sempre_carregada": bool(atr.get("sempre_carregada", False)),
        "faces": dict(faces_raw) if isinstance(faces_raw, Mapping) else {},
    }
    if isinstance(atr.get("nome"), str) and atr["nome"]:
        entrada["nome"] = atr["nome"]
    if isinstance(atr.get("env"), list):
        entrada["env"] = [str(v) for v in atr["env"]]
    if isinstance(atr.get("descricao"), str):
        entrada["descricao"] = atr["descricao"]
    return entrada


def _validar_cobertura_manifesto(
    verbos_brutos: Mapping[str, Any],
    gatilhos_verbos: Mapping[str, Any],
) -> None:
    for slug in sorted(VERBOS_COM_GATILHO):
        if slug not in gatilhos_verbos:
            raise ErroCompilacaoProjecao(
                f"verbo com gatilho obrigatório ausente em gatilhos.json: {slug!r}"
            )
        if slug not in verbos_brutos:
            raise ErroCompilacaoProjecao(
                f"verbo com gatilho obrigatório ausente em registro/porta.yaml: {slug!r}"
            )
    for slug in sorted(gatilhos_verbos):
        if slug not in VERBOS_COM_GATILHO:
            raise ErroCompilacaoProjecao(
                f"gatilho de porta fora dos dez verbos permitidos: {slug!r}"
            )
        if slug not in verbos_brutos:
            raise ErroCompilacaoProjecao(
                f"gatilho de porta aponta verbo ausente em registro/porta.yaml: {slug!r}"
            )


def _aplicar_gatilho_verbo_manifesto(
    slug: str,
    entrada: dict[str, Any],
    gatilhos_verbos: Mapping[str, Any],
) -> dict[str, Any]:
    if slug in VERBOS_COM_GATILHO:
        info = gatilhos_verbos[slug]
        texto = info.get("texto") if isinstance(info, Mapping) else None
        if not isinstance(texto, str) or not texto.strip():
            raise ErroCompilacaoProjecao(f"gatilho:{slug}: texto ausente na projeção de gatilhos")
        if len(texto) > TETO_GATILHO_CHARS:
            raise ErroCompilacaoProjecao(
                f"gatilho:{slug}: texto excede o teto de {TETO_GATILHO_CHARS} caracteres ({len(texto)} caracteres)"
            )
        entrada["descricao"] = texto
        entrada["sempre_carregada"] = bool(info.get("permanente", False))
    return entrada


def _validar_visiveis_manifesto(
    verbos_out: Mapping[str, Mapping[str, Any]],
    transporte_out: Mapping[str, Mapping[str, Any]],
) -> None:
    verbos_fora = sorted(
        slug
        for slug, entrada in verbos_out.items()
        if entrada.get("modelo") and slug not in VERBOS_COM_GATILHO
    )
    transporte_visivel = sorted(
        nome for nome, entrada in transporte_out.items() if entrada.get("modelo")
    )
    partes: list[str] = []
    if verbos_fora:
        partes.append(
            f"verbo(s) com modelo=true fora dos dez permitidos: {', '.join(verbos_fora)}"
        )
    if transporte_visivel:
        partes.append(
            f"transporte com modelo=true proibido: {', '.join(transporte_visivel)}"
        )
    if partes:
        raise ErroCompilacaoProjecao("; ".join(partes))


def _ler_yaml_verbo(arq: Path) -> Any:
    try:
        import yaml  # type: ignore[import-untyped]
    except ModuleNotFoundError as exc:
        raise ErroCompilacaoProjecao(
            "PyYAML é obrigatório para compilar projeções a partir do YAML do leitor único"
        ) from exc
    try:
        return yaml.safe_load(arq.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        sys.stderr.write(
            f"porta: aviso [{arq.stem}] registro ilegível ({exc}); campo atos omitido\n"
        )
        return None


def _extrair_atos_registro_verbo(slug: str, verbos_dir: Path) -> list[str] | None:
    arq = verbos_dir / f"{slug}.yaml"
    if not arq.is_file():
        sys.stderr.write(
            f"porta: aviso [{slug}] registro/verbos/{slug}.yaml ausente; campo atos omitido\n"
        )
        return None
    doc = _ler_yaml_verbo(arq)
    operacoes = doc.get("operacoes") if isinstance(doc, Mapping) else None
    if not isinstance(operacoes, Sequence) or isinstance(operacoes, (str, bytes)):
        sys.stderr.write(
            f"porta: aviso [{slug}] registro/verbos/{slug}.yaml sem operacoes; campo atos omitido\n"
        )
        return None
    atos: set[str] = set()
    for op in operacoes:
        if not isinstance(op, Mapping):
            continue
        nome = str(op.get("nome") or "").strip()
        if nome:
            atos.add(nome)
        aliases = op.get("aliases")
        if isinstance(aliases, Sequence) and not isinstance(aliases, (str, bytes)):
            for alias_raw in aliases:
                alias = str(alias_raw or "").strip()
                if alias:
                    atos.add(alias)
    if not atos:
        sys.stderr.write(
            f"porta: aviso [{slug}] registro/verbos/{slug}.yaml sem operacoes; campo atos omitido\n"
        )
        return None
    return sorted(atos)


def _extrair_alvos_registro_verbo(slug: str, verbos_dir: Path) -> dict[str, dict[str, Any]]:
    """Formas de alvo por ato, para a portinha conferir a escrita da cadeirinha."""
    from .formas_de_alvo import ErroFormaDeAlvo, formas_por_ato

    try:
        return formas_por_ato(slug, _ler_yaml_verbo(verbos_dir / f"{slug}.yaml"))
    except ErroFormaDeAlvo as exc:
        raise ErroCompilacaoProjecao(str(exc)) from exc


def _extrair_detalhes_registro_verbo(slug: str, verbos_dir: Path) -> dict[str, dict[str, Any]]:
    """Resumo e uso de entrada padrão por ato, para a descrição curta da portinha."""
    from .ferramentas_curtas import detalhes_por_ato

    arq = verbos_dir / f"{slug}.yaml"
    if not arq.is_file():
        return {}
    return detalhes_por_ato(_ler_yaml_verbo(arq))


def compilar_manifesto_porta(
    porta: Path | str | Mapping[str, Any],
    gatilhos: Mapping[str, Any],
    verbos_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Compila `porta.json` cruzando `registro/porta.yaml` com o resultado de `compilar_gatilhos`."""
    doc_porta = _carregar_porta_base(porta)
    verbos_brutos: Mapping[str, Any] = doc_porta["verbos"]
    bloco_gat = gatilhos.get("gatilhos") if isinstance(gatilhos.get("gatilhos"), Mapping) else gatilhos
    gatilhos_verbos = bloco_gat.get("verbos") if isinstance(bloco_gat, Mapping) else None
    if not isinstance(gatilhos_verbos, Mapping):
        raise ErroCompilacaoProjecao("projeção de gatilhos inválida: mapa `verbos` ausente")

    _validar_cobertura_manifesto(verbos_brutos, gatilhos_verbos)

    verbos_out: dict[str, dict[str, Any]] = {
        str(slug): _aplicar_gatilho_verbo_manifesto(
            str(slug), _normalizar_verbo_manifesto(atr_raw), gatilhos_verbos
        )
        for slug, atr_raw in verbos_brutos.items()
    }

    transporte_out = _normalizar_transporte_manifesto(doc_porta.get("transporte"))
    _validar_visiveis_manifesto(verbos_out, transporte_out)

    if verbos_dir is not None:
        pasta_verbos = Path(verbos_dir)
        for slug in sorted(VERBOS_COM_GATILHO):
            atos = _extrair_atos_registro_verbo(slug, pasta_verbos)
            if atos is not None:
                verbos_out[slug]["atos"] = atos
                if alvos := _extrair_alvos_registro_verbo(slug, pasta_verbos):
                    verbos_out[slug]["alvos"] = alvos
                if detalhes := _extrair_detalhes_registro_verbo(slug, pasta_verbos):
                    verbos_out[slug]["atos_detalhe"] = detalhes

    retirados_bruto = doc_porta.get("retirados")
    retirados_out = (
        {str(k): str(v) for k, v in retirados_bruto.items()}
        if isinstance(retirados_bruto, Mapping)
        else {}
    )
    return {
        "teto_chars": TETO_GATILHO_CHARS,
        "permanentes": sorted(
            slug for slug, v in verbos_out.items() if v.get("sempre_carregada")
        ),
        "verbos": verbos_out,
        "transporte": transporte_out,
        "retirados": retirados_out,
    }


def _digest_fontes_harness(arvore_harness: Path | None) -> str:
    """Digest determinístico das fontes e geradores do harness que entram nos compostos."""
    if arvore_harness is None or not arvore_harness.is_dir():
        return ""
    h = hashlib.sha256()
    candidatos: list[Path] = []
    for rel in (
        "registro/vista-alcance.yaml",
        "registro/porta.yaml",
        "registro/atos.yaml",
        COMPOSICAO_DAS_STACKS,
        "registro/esquemas/atos.schema.json",
        "registro/esquemas/desfechante/molde/v1.schema.json",
        "registro/esquemas/projecao-desfechos.schema.json",
        "registro/esquemas/delegacao.schema.json",
        "registro/esquemas/pipeline.schema.json",
        "registro/esquemas/atendente.schema.json",
        "registro/esquemas/verbo.schema.json",
        "registro/esquemas/fluxos-rastreador.schema.json",
        "registro/esquemas/projecao-processos.schema.json",
        "lib/tokenizador.py",
        "lib/stack_declara.py",
    ):
        arq = arvore_harness / rel
        if arq.is_file():
            candidatos.append(arq)
    for sub in (
        "registro/verbos",
        "registro/pipelines/fontes",
        "registro/delegacoes/fontes",
        "registro/fluxos",
    ):
        pasta = arvore_harness / sub
        if pasta.is_dir():
            candidatos.extend(sorted(pasta.glob("*.yaml")))
    for pkg in (
        "lib/projecoes",
        "lib/vista_alcance",
        "lib/pipelines",
        "lib/ajuda",
        "lib/delegacao",
        "lib/comparador_de_frases",
    ):
        pasta = arvore_harness / pkg
        if pasta.is_dir():
            candidatos.extend(sorted(p for p in pasta.rglob("*.py") if "__pycache__" not in p.parts))
    for arq in candidatos:
        rel_str = arq.relative_to(arvore_harness).as_posix()
        h.update(rel_str.encode("utf-8"))
        h.update(b"\0")
        h.update(arq.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def _digest_fluxos_rastreador(arvore_harness: Path | None) -> str:
    """Digest determinístico do esquema e dos arquivos YAML de fluxos do rastreador."""
    if arvore_harness is None or not arvore_harness.is_dir():
        return ""
    candidatos: list[Path] = []
    esquema = arvore_harness / "registro" / "esquemas" / "fluxos-rastreador.schema.json"
    if esquema.is_file():
        candidatos.append(esquema)
    pasta_fluxos = arvore_harness / "registro" / "fluxos"
    if pasta_fluxos.is_dir():
        candidatos.extend(sorted(pasta_fluxos.glob("*.yaml")))
    if not candidatos:
        return ""
    h = hashlib.sha256()
    for arq in candidatos:
        rel_str = arq.relative_to(arvore_harness).as_posix()
        h.update(rel_str.encode("utf-8"))
        h.update(b"\0")
        h.update(arq.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def _construir_procedencia(
    *,
    fichas: Sequence[str],
    fornada: str,
    revisao: str,
    compilado_em: str,
    conteudo: Any,
) -> dict[str, Any]:
    return {
        "versao_formato": VERSAO_FORMATO,
        "ficha": list(fichas),
        "fornada": fornada,
        "revisao": revisao,
        "digest": _digest_canonico(conteudo),
        "compilado_em": compilado_em,
    }


def _gravar_json_canonico(destino: Path, payload: Mapping[str, Any]) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    texto = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    destino.write_text(texto, encoding="utf-8")


def _trocar_symlink_atomico(link: Path, alvo: str) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp_nome = f".{link.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
    tmp_link = link.parent / tmp_nome
    try:
        os.symlink(alvo, tmp_link)
        os.replace(tmp_link, link)
    except BaseException:
        tmp_link.unlink(missing_ok=True)
        raise


def _abrir_cliente_leitor() -> Any:
    from cliente_io.leitor import ClienteLeitor

    return ClienteLeitor()


def _contexto_compilador() -> Any:
    from cliente_io.leitor import ContextoChamada

    return ContextoChamada(
        sujeito=os.environ.get("PF_CADEIRA") or "ti",
        verbo="busca",
        origem_autenticada="compilador-projecoes",
        origem_declarada="compilador-projecoes",
        prazo_ms=30_000,
    )


def _excecoes_transporte_leitor() -> tuple[type[BaseException], ...]:
    """Tupla concreta de exceções de transporte/banco que autorizam herdar `current`."""
    from cliente_io.leitor import ErroClienteLeitor

    tipos: list[type[BaseException]] = [ErroClienteLeitor, OSError, TimeoutError]
    for mod_nome, attr in (
        ("leitura.cliente", "ErroClienteLeitor"),
        ("leitura.moradas", "ErroMorada"),
        ("psycopg", "Error"),
        ("psycopg2", "Error"),
    ):
        mod = sys.modules.get(mod_nome)
        if mod is not None:
            cls = getattr(mod, attr, None)
            if isinstance(cls, type) and issubclass(cls, BaseException):
                tipos.append(cls)
    return tuple(tipos)


def _codigo_transitorio_excecao(exc: BaseException) -> str | None:
    if isinstance(exc, TimeoutError):
        return "tempo-esgotado"
    recusa = getattr(exc, "recusa", None)
    codigo = getattr(recusa, "codigo", None) if recusa is not None else getattr(exc, "codigo", None)
    if isinstance(recusa, Mapping):
        codigo = recusa.get("codigo")
    cod_txt = str(codigo or "").strip()
    if cod_txt in _CODIGOS_TRANSITORIOS_LEITOR:
        return cod_txt
    causa = exc.__cause__
    if causa is not None and causa is not exc:
        return _codigo_transitorio_excecao(causa)
    return None


def _codigo_transitorio_delegacao(exc: BaseException, detalhe: str) -> str | None:
    cod = _codigo_transitorio_excecao(exc)
    if cod is not None:
        return cod
    if exc.__cause__ is not None:
        return None
    for candidato in _CODIGOS_TRANSITORIOS_LEITOR:
        if candidato in detalhe:
            return candidato
    baixo = detalhe.lower()
    if "morada-sem-resposta" in baixo:
        return None
    if any(p in baixo for p in ("tempo", "prazo", "timeout", "ocupad", "carga", "esgotad")):
        return "tempo-esgotado"
    return None


def _chamar_leitor_classe(leitor: Any, ctx: Any, classe: str) -> Any:
    if hasattr(leitor, "ler_fichas_da_classe"):
        return leitor.ler_fichas_da_classe(ctx, classe)
    return leitor.enviar_pedido(ctx, "ler_fichas_da_classe", {"classe": classe})


def _tentar_ler_classe(
    leitor: Any,
    ctx: Any,
    classe: str,
) -> tuple[str | None, tuple[str, list[dict[str, Any]]] | None, str]:
    try:
        resp = _chamar_leitor_classe(leitor, ctx, classe)
    except ErroProjecao:
        raise
    except _excecoes_transporte_leitor() as exc:
        cod_trans = _codigo_transitorio_excecao(exc)
        if cod_trans is not None:
            return cod_trans, None, str(exc)
        raise ErroLeitorIndisponivel(f"falha de transporte/banco ao ler classe {classe!r}: {exc}") from exc

    if not isinstance(resp, Mapping):
        raise ErroLeitorIndisponivel(f"resposta inválida do leitor para classe {classe!r}")
    if resp.get("ok") is False:
        rec = resp.get("recusa")
        codigo = str(rec.get("codigo") or "") if isinstance(rec, Mapping) else ""
        if codigo == "classe-inexistente":
            return None, (str(resp.get("versao") or ""), []), ""
        detalhe = str(rec.get("cura") or codigo) if isinstance(rec, Mapping) else str(resp)
        if codigo in _CODIGOS_TRANSITORIOS_LEITOR:
            return codigo, None, detalhe
        if codigo in _CODIGOS_INDISPONIVEL:
            raise ErroLeitorIndisponivel(f"leitor indisponível ao ler classe {classe!r} ({codigo}): {detalhe}")
        raise ErroCompilacaoProjecao(
            f"leitor recusou classe {classe!r} por contrato ({codigo or 'recusa'}): {detalhe}"
        )
    corpo = resp.get("resultado") if isinstance(resp.get("resultado"), Mapping) else resp
    versao = str(corpo.get("versao") or corpo.get("fornada") or "").strip()
    yaml_txt = str(corpo.get("yaml") or "")
    return None, (versao, _extrair_lista_fichas(yaml_txt)), ""


def _ler_classe_pelo_leitor(leitor: Any, ctx: Any, classe: str) -> tuple[str, list[dict[str, Any]]]:
    max_tentativas = len(_ESPERAS_RETENTATIVA_LEITOR_S) + 1
    ultimo_codigo = ""
    ultimo_detalhe = ""
    for tentativa in range(1, max_tentativas + 1):
        cod_trans, resultado, detalhe = _tentar_ler_classe(leitor, ctx, classe)
        if resultado is not None:
            return resultado
        ultimo_codigo = cod_trans or "tempo-esgotado"
        ultimo_detalhe = detalhe
        if tentativa < max_tentativas:
            time.sleep(_ESPERAS_RETENTATIVA_LEITOR_S[tentativa - 1])
    raise ErroLeitorIndisponivel(
        f"leitor indisponível ao ler classe {classe!r} "
        f"({ultimo_codigo} após {max_tentativas} tentativas): {ultimo_detalhe}"
    )


def _coletar_classes_pelo_leitor(
    leitor: Any,
    classes: Sequence[str],
) -> tuple[str, dict[str, list[dict[str, Any]]]]:
    ctx = _contexto_compilador()
    fornada = ""
    por_classe: dict[str, list[dict[str, Any]]] = {}
    for classe in classes:
        versao, fichas = _ler_classe_pelo_leitor(leitor, ctx, classe)
        if versao and (not fornada or versao > fornada):
            fornada = versao
        por_classe[classe] = fichas
    return fornada or "desconhecida", por_classe


def _tentar_ler_texto_instrucao(chave: str) -> tuple[str | None, str | dict[str, Any] | None, str]:
    from delegacao import ErroDelegacao
    from delegacao.montador import ler_ficha_pelo_leitor

    try:
        return None, ler_ficha_pelo_leitor(chave), ""
    except ErroDelegacao as exc:
        cod_trans = _codigo_transitorio_delegacao(exc, exc.detalhe)
        if cod_trans is not None:
            return cod_trans, None, exc.detalhe
        raise ErroLeitorIndisponivel(exc.detalhe) from exc


def _ler_texto_instrucao_com_retentativa(slug: str) -> str | dict[str, Any] | None:
    chave = f"instrucao:{slug}"
    max_tentativas = len(_ESPERAS_RETENTATIVA_LEITOR_S) + 1
    ultimo_codigo = ""
    ultimo_detalhe = ""
    for tentativa in range(1, max_tentativas + 1):
        cod_trans, lido, detalhe = _tentar_ler_texto_instrucao(chave)
        if cod_trans is None:
            return lido
        ultimo_codigo = cod_trans
        ultimo_detalhe = detalhe
        if tentativa < max_tentativas:
            time.sleep(_ESPERAS_RETENTATIVA_LEITOR_S[tentativa - 1])
    raise ErroLeitorIndisponivel(
        f"leitor indisponível ao ler {chave!r} "
        f"({ultimo_codigo} após {max_tentativas} tentativas): {ultimo_detalhe}"
    )


def _anexar_textos_instrucao(por_classe: dict[str, list[dict[str, Any]]]) -> str:
    """Põe em `texto` o corpo de cada instrução que as cadeirinhas levam, e devolve o digest deles.

    O corpo mora no arquivo da casa, e a mudança dele não troca a fornada das fichas: sem este
    digest, a projeção seria reaproveitada com o texto antigo.
    """
    from .delegacoes import instrucoes_em_uso

    textos: dict[str, str] = {}
    for slug in instrucoes_em_uso(por_classe.get("cadeirinha", ())):
        lido = _ler_texto_instrucao_com_retentativa(slug)
        if isinstance(lido, str):
            textos[slug] = lido
    for ficha in por_classe.get("instrucao", ()):
        slug = _slug_da_ficha(ficha, "instrucao")
        if slug in textos:
            ficha["texto"] = textos[slug]
    return _digest_canonico(textos)


def _digest_dos_baldes(pasta: Path | None) -> str:
    """Digest do registro dos baldes, que muda sem trocar a fornada nem as fontes do harness."""
    if pasta is None:
        return ""
    from ajuda.baldes import digest_dos_baldes

    return digest_dos_baldes(pasta)


def _digest_do_documento(documento: Path | None) -> str:
    """Digest da lista de frases, que muda na promoção da casa sem trocar a fornada nem as fontes do harness."""
    return "" if documento is None else hashlib.sha256(documento.read_bytes()).hexdigest()


def _indexar_por_slug(classe: str, fichas: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    indice: dict[str, dict[str, Any]] = {}
    for item in fichas:
        slug = _slug_da_ficha(item, classe)
        if slug:
            indice[slug] = dict(item)
    return indice


@dataclass(frozen=True, slots=True)
class _ContextoCompostos:
    arvore_harness: Path
    estagio: Path
    fornada: str
    revisao: str
    compilado_em: str
    base_projecoes: Path | None = None
    pasta_baldes: Path | None = None
    documento_frases: Path | None = None
    lugar_registros: LugarDosRegistros | None = None
    arvore_motor: Path | None = None
    conteudo_sintonias: Mapping[str, Any] | None = None


def _compilar_artefatos_compostos(
    ctx: _ContextoCompostos,
    por_classe: Mapping[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    """Compila vista-alcance, pipelines e ajuda dentro do diretório de estágio."""
    extras: dict[str, dict[str, Any]] = {}

    base_vista = ctx.arvore_harness / "registro" / "vista-alcance.yaml"
    if base_vista.is_file() and por_classe.get("shape"):
        from vista_alcance import gerar as gerar_vista

        dados_shapes = gerar_vista.DadosCatalogoShapes(
            fornada=ctx.fornada,
            shapes=tuple(por_classe["shape"]),
        )
        dados_permitido = gerar_vista.DadosPermitido(
            verbos=tuple(por_classe.get("verbo", ())),
            substratos=tuple(por_classe.get("substrato", ())),
        )
        try:
            res_vista = gerar_vista.compilar_vista_alcance(
                arvore=ctx.arvore_harness,
                sha=ctx.revisao,
                opcoes=gerar_vista.OpcoesCompilacaoVista(
                    saida=ctx.estagio / "vista-alcance.yaml",
                    consultar_shapes=lambda: dados_shapes,
                    consultar_permitido=lambda: dados_permitido,
                    compilado_em=ctx.compilado_em,
                ),
            )
        except gerar_vista.ErroCompilacaoVista as exc:
            raise ErroCompilacaoProjecao(str(exc)) from exc
        extras["vista_alcance"] = {
            "arquivo": "vista-alcance.yaml",
            "ficha": ["classe:shape", "classe:verbo", "classe:substrato"],
            "digest": res_vista.digest,
        }

    esquema_pip = ctx.arvore_harness / "registro" / "esquemas" / "pipeline.schema.json"
    if esquema_pip.is_file() and (por_classe.get("pipeline") or por_classe.get("configuracao")):
        from pipelines import gerar as gerar_pip

        pips = _indexar_por_slug("pipeline", por_classe.get("pipeline", ()))
        cfgs = _indexar_por_slug("configuracao", por_classe.get("configuracao", ()))
        fornadas_pip = {slug: ctx.fornada for slug in pips}
        dir_pip = ctx.estagio / "pipelines"
        dir_pip.mkdir(parents=True, exist_ok=True)
        try:
            res_pip = gerar_pip.compilar_pipelines(
                arvore=ctx.arvore_harness,
                sha=ctx.revisao,
                saida_dir=dir_pip,
                consultar_fichario=lambda: (fornadas_pip, pips, cfgs),
            )
        except gerar_pip.ErroCompilacaoPipeline as exc:
            raise ErroCompilacaoProjecao(str(exc)) from exc
        extras["pipelines"] = {
            "arquivo": "pipelines",
            "ficha": ["classe:pipeline", "classe:configuracao"],
            "digest": _digest_canonico({a.slug: a.digest for a in res_pip}),
        }

    extras.update(_compilar_ajuda_composto(ctx, por_classe))
    extras.update(_compilar_delegacoes_composto(ctx, por_classe))
    extras.update(_compilar_desfechos_composto(ctx, por_classe))
    extras.update(_compilar_porta_composto(ctx, por_classe))
    extras.update(_compilar_vistas_canal_composto(ctx, por_classe))
    extras.update(_compilar_rastreador_composto(ctx, por_classe))
    extras.update(_compilar_processos_composto(ctx, por_classe))
    extras.update(_compilar_frases_da_fala_composto(ctx))
    extras.update(_compilar_vistas_de_dados_composto(ctx, por_classe))
    extras.update(_compilar_sintonias_composto(ctx, por_classe))
    return extras


def _compilar_ajuda_composto(
    ctx: _ContextoCompostos,
    por_classe: Mapping[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    dir_verbos = ctx.arvore_harness / "registro" / "verbos"
    if not dir_verbos.is_dir() or not por_classe.get("verbo"):
        return {}
    from ajuda import gerar as gerar_ajuda

    verbos = _indexar_por_slug("verbo", por_classe.get("verbo", ()))
    atos = _indexar_por_slug("ato", por_classe.get("ato", ()))
    gatilhos = _indexar_por_slug("gatilho", por_classe.get("gatilho", ()))
    dados_ajuda = gerar_ajuda.DadosFicharioAjuda(
        fornada=ctx.fornada,
        verbos=verbos,
        atos=atos,
        gatilhos=gatilhos,
    )
    dir_ajuda = ctx.estagio / "ajuda"
    dir_ajuda.mkdir(parents=True, exist_ok=True)
    try:
        gerar_ajuda.compilar_ajuda(
            arvore=ctx.arvore_harness,
            sha=ctx.revisao,
            saida_dir=dir_ajuda,
            consultar_fichario=lambda: dados_ajuda,
            pasta_baldes=ctx.pasta_baldes,
        )
    except gerar_ajuda.FalhaCompilacaoAjuda as exc:
        raise ErroCompilacaoProjecao(str(exc)) from exc
    digests_ajuda: dict[str, str] = {}
    for arq_yaml in sorted(dir_ajuda.glob("*.yaml")):
        doc_y = _carregar_yaml(arq_yaml.read_text(encoding="utf-8"))
        proc_y = doc_y.get("procedencia") if isinstance(doc_y, Mapping) else None
        dig_y = str(proc_y.get("digest") or "") if isinstance(proc_y, Mapping) else ""
        digests_ajuda[arq_yaml.stem] = dig_y
    return {
        "ajuda": {
            "arquivo": "ajuda",
            "ficha": ["classe:verbo", "classe:ato", "classe:gatilho"],
            "digest": _digest_canonico(digests_ajuda),
        }
    }


def _compilar_delegacoes_composto(
    ctx: _ContextoCompostos,
    por_classe: Mapping[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    esquema_del = ctx.arvore_harness / "registro" / "esquemas" / "delegacao.schema.json"
    dir_fontes = ctx.arvore_harness / "registro" / "delegacoes" / "fontes"
    if not (esquema_del.is_file() or dir_fontes.is_dir()) or not por_classe.get("cadeirinha"):
        return {}
    from .delegacoes import (
        ErroCompilacaoDelegacao,
        PedidoCompilacaoDelegacoes,
        compilar_delegacoes,
    )

    dir_del = ctx.estagio / "delegacoes"
    dir_del.mkdir(parents=True, exist_ok=True)
    try:
        res = compilar_delegacoes(
            PedidoCompilacaoDelegacoes(
                arvore_harness=ctx.arvore_harness,
                saida_dir=dir_del,
                por_classe=por_classe,
                fornada=ctx.fornada,
                revisao=ctx.revisao,
                compilado_em=ctx.compilado_em,
            )
        )
    except ErroCompilacaoDelegacao as exc:
        raise ErroCompilacaoProjecao(str(exc)) from exc
    return {
        "delegacoes": {
            "arquivo": "delegacoes",
            "ficha": [
                "classe:delegacao",
                "classe:perfil",
                "classe:cadeirinha",
                "classe:llm",
                "classe:instrucao",
            ],
            "digest": res.digest,
        }
    }


def _ler_desfechos_anterior(base: Path | None) -> dict[str, Any] | None:
    if base is None:
        return None
    arq = base / "current" / "desfechos.json"
    if not arq.is_file():
        return None
    return ler_projecao_json("desfechos.json", base)


def _compilar_desfechos_composto(
    ctx: _ContextoCompostos,
    por_classe: Mapping[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    if not (ctx.arvore_harness / "registro" / "atos.yaml").is_file():
        return {}
    from .desfechos import ErroCompilacaoDesfechos, compilar_desfechos, conferir_documento

    retrato_ant = _ler_desfechos_anterior(ctx.base_projecoes)
    verbos_desfechos = (
        VERBOS_COM_GATILHO | frozenset({"canal"})
        if (ctx.arvore_harness / "registro" / "verbos" / "canal.yaml").is_file()
        else VERBOS_COM_GATILHO
    )
    try:
        conteudo = compilar_desfechos(
            ctx.arvore_harness,
            verbos_compilados=verbos_desfechos,
            fichas_situacao=por_classe.get("situacao", ()),
            fichas_parada=por_classe.get("parada", ()),
            retrato_anterior=retrato_ant,
        )
    except ErroCompilacaoDesfechos as exc:
        raise ErroCompilacaoProjecao(str(exc)) from exc

    for aviso in conteudo.get("avisos") or ():
        if isinstance(aviso, Mapping):
            sys.stderr.write(
                f"desfechos: aviso [{aviso.get('verbo')}/{aviso.get('codigo')}] "
                f"{aviso.get('lugar')}: {aviso.get('detalhe')}\n"
            )

    fichas_proc = [
        "shape:situacao",
        "shape:parada",
        "declaracao:catalogo-de-atos",
        "declaracao:registro-de-verbos",
    ]
    proc = _construir_procedencia(
        fichas=fichas_proc,
        fornada=ctx.fornada,
        revisao=ctx.revisao,
        compilado_em=ctx.compilado_em,
        conteudo=conteudo,
    )
    payload = {
        "versao_formato": VERSAO_FORMATO,
        "procedencia": proc,
        **conteudo,
    }
    try:
        conferir_documento(ctx.arvore_harness, payload)
    except ErroCompilacaoDesfechos as exc:
        raise ErroCompilacaoProjecao(str(exc)) from exc
    _gravar_json_canonico(ctx.estagio / "desfechos.json", payload)
    return {
        "desfechos": {
            "arquivo": "desfechos.json",
            "ficha": fichas_proc,
            "digest": proc["digest"],
        }
    }


def _compilar_porta_composto(
    ctx: _ContextoCompostos,
    por_classe: Mapping[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    base_porta = ctx.arvore_harness / "registro" / "porta.yaml"
    fichas_gatilho = por_classe.get("gatilho", ())
    if not base_porta.is_file() or not fichas_gatilho:
        return {}
    doc_porta = _carregar_porta_base(base_porta)
    gatilhos_comp = compilar_gatilhos(
        fichas_gatilho,
        por_classe.get("recepcao", ()),
        verbos_porta=doc_porta["verbos"].keys(),
    )
    manifesto_porta = compilar_manifesto_porta(
        doc_porta,
        gatilhos_comp,
        verbos_dir=ctx.arvore_harness / "registro" / "verbos",
    )
    proc_porta = _construir_procedencia(
        fichas=["classe:gatilho", "classe:recepcao"],
        fornada=ctx.fornada,
        revisao=ctx.revisao,
        compilado_em=ctx.compilado_em,
        conteudo=manifesto_porta,
    )
    payload_porta = {
        "versao_formato": VERSAO_FORMATO,
        "procedencia": proc_porta,
        **manifesto_porta,
    }
    _gravar_json_canonico(ctx.estagio / "porta.json", payload_porta)
    return {
        "porta": {
            "arquivo": "porta.json",
            "ficha": ["classe:gatilho", "classe:recepcao"],
            "digest": proc_porta["digest"],
        }
    }


def _compilar_vistas_canal_composto(
    ctx: _ContextoCompostos,
    por_classe: Mapping[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    if not (ctx.arvore_harness / "registro" / "porta.yaml").is_file():
        return {}
    from .vistas_canal import ErroCompilacaoVistasCanal, compilar_vistas_canal

    try:
        conteudo = compilar_vistas_canal(
            por_classe.get("tela", ()),
            arvore_harness=ctx.arvore_harness,
        )
    except ErroCompilacaoVistasCanal as exc:
        raise ErroCompilacaoProjecao(str(exc)) from exc

    fichas_proc = ["classe:tela"]
    proc = _construir_procedencia(
        fichas=fichas_proc,
        fornada=ctx.fornada,
        revisao=ctx.revisao,
        compilado_em=ctx.compilado_em,
        conteudo=conteudo,
    )
    payload = {
        "versao_formato": VERSAO_FORMATO,
        "procedencia": proc,
        **conteudo,
    }
    _gravar_json_canonico(ctx.estagio / "vistas-canal.json", payload)
    return {
        "vistas_canal": {
            "arquivo": "vistas-canal.json",
            "ficha": fichas_proc,
            "digest": proc["digest"],
        }
    }


def _compilar_rastreador_composto(
    ctx: _ContextoCompostos,
    por_classe: Mapping[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    esquema_fluxos = ctx.arvore_harness / "registro" / "esquemas" / "fluxos-rastreador.schema.json"
    pasta_fluxos = ctx.arvore_harness / "registro" / "fluxos"
    if not (esquema_fluxos.is_file() or pasta_fluxos.is_dir()):
        return {}
    from .rastreador import ErroCompilacaoRastreador, compilar_rastreador

    try:
        conteudo_rast = compilar_rastreador(ctx.arvore_harness, por_classe.get("shape", ()))
    except ErroCompilacaoRastreador as exc:
        raise ErroCompilacaoProjecao(str(exc)) from exc

    fichas_rast = ["classe:shape", "configuracao:fluxos-do-rastreador"]
    proc_rast = _construir_procedencia(
        fichas=fichas_rast,
        fornada=ctx.fornada,
        revisao=ctx.revisao,
        compilado_em=ctx.compilado_em,
        conteudo=conteudo_rast,
    )
    _gravar_json_canonico(
        ctx.estagio / "rastreador.json",
        {"versao_formato": VERSAO_FORMATO, "procedencia": proc_rast, **conteudo_rast},
    )

    return {
        "rastreador": {
            "arquivo": "rastreador.json",
            "ficha": fichas_rast,
            "digest": proc_rast["digest"],
        },
    }


def _compilar_processos_composto(
    ctx: _ContextoCompostos,
    por_classe: Mapping[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    esquema_proc = ctx.arvore_harness / "registro" / "esquemas" / "projecao-processos.schema.json"
    if not esquema_proc.is_file():
        return {}
    if not any(por_classe.get(c) for c in ("missao", "procedimento", "instrucao", "exploracao", "parada")):
        return {}
    from .processos import (
        ErroCompilacaoProcessos,
        compilar_processos,
        validar_retrato_processos,
    )

    conteudo_rast: Mapping[str, Any] | None = None
    arq_rast = ctx.estagio / "rastreador.json"
    try:
        conteudo_rast = json.loads(arq_rast.read_text(encoding="utf-8"))
    except FileNotFoundError:
        conteudo_rast = None
    except (OSError, json.JSONDecodeError) as exc:
        raise ErroCompilacaoProjecao(f"rastreador.json ilegível ao compilar processos: {exc}") from exc

    try:
        conteudo = compilar_processos(ctx.arvore_harness, por_classe, conteudo_rast)
    except ErroCompilacaoProcessos as exc:
        raise ErroCompilacaoProjecao(str(exc)) from exc

    fichas_proc = [
        "classe:missao",
        "classe:procedimento",
        "classe:instrucao",
        "classe:exploracao",
        "classe:habilidade",
        "classe:parada",
        "configuracao:fluxos-do-rastreador",
    ]
    proc = _construir_procedencia(
        fichas=fichas_proc,
        fornada=ctx.fornada,
        revisao=ctx.revisao,
        compilado_em=ctx.compilado_em,
        conteudo=conteudo,
    )
    payload = {"versao_formato": VERSAO_FORMATO, "procedencia": proc, **conteudo}
    try:
        validar_retrato_processos(ctx.arvore_harness, payload)
    except ErroCompilacaoProcessos as exc:
        raise ErroCompilacaoProjecao(str(exc)) from exc
    _gravar_json_canonico(ctx.estagio / "processos.json", payload)
    return {
        "processos": {
            "arquivo": "processos.json",
            "ficha": fichas_proc,
            "digest": proc["digest"],
        },
    }


def _compilar_frases_da_fala_composto(ctx: _ContextoCompostos) -> dict[str, dict[str, Any]]:
    if ctx.documento_frases is None:
        return {}
    from .frases_da_fala import FICHA_DA_LISTA, ErroCompilacaoFrases, compilar_frases_da_fala

    try:
        conteudo = compilar_frases_da_fala(ctx.documento_frases)
    except ErroCompilacaoFrases as exc:
        raise ErroCompilacaoProjecao(str(exc)) from exc

    proc = _construir_procedencia(
        fichas=[FICHA_DA_LISTA],
        fornada=ctx.fornada,
        revisao=ctx.revisao,
        compilado_em=ctx.compilado_em,
        conteudo=conteudo,
    )
    _gravar_json_canonico(
        ctx.estagio / "frases-da-fala.json",
        {"versao_formato": VERSAO_FORMATO, "procedencia": proc, **conteudo},
    )
    return {
        "frases_da_fala": {
            "arquivo": "frases-da-fala.json",
            "ficha": [FICHA_DA_LISTA],
            "digest": proc["digest"],
        }
    }


def _compilar_vistas_de_dados_composto(
    ctx: _ContextoCompostos,
    por_classe: Mapping[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    """Grava a cópia das fichas de vista e escreve no erro padrão cada aviso, sem barrar."""
    if ctx.lugar_registros is None:
        return {}
    from .vistas_de_dados import (
        FICHAS_DA_PROJECAO,
        REGISTRO_DAS_RECEITAS,
        compilar_vistas_de_dados,
    )

    conteudo = compilar_vistas_de_dados(por_classe, ctx.lugar_registros)
    for aviso in conteudo["avisos"]:
        sys.stderr.write(f"vistas-de-dados: aviso [{aviso['vista'] or REGISTRO_DAS_RECEITAS}] {aviso['aviso']}\n")

    return _gravar_artefato_composto(
        ctx, "vistas_de_dados", "vistas-de-dados.json", list(FICHAS_DA_PROJECAO), conteudo
    )


def _gravar_artefato_composto(
    ctx: _ContextoCompostos,
    nome: str,
    arquivo: str,
    fichas_proc: list[str],
    conteudo: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    proc = _construir_procedencia(
        fichas=fichas_proc,
        fornada=ctx.fornada,
        revisao=ctx.revisao,
        compilado_em=ctx.compilado_em,
        conteudo=conteudo,
    )
    _gravar_json_canonico(
        ctx.estagio / arquivo,
        {"versao_formato": VERSAO_FORMATO, "procedencia": proc, **conteudo},
    )
    return {nome: {"arquivo": arquivo, "ficha": fichas_proc, "digest": proc["digest"]}}


def _preparar_sintonias(
    por_classe: Mapping[str, list[dict[str, Any]]],
    pasta_motor: Path | None,
    arvore_path: Path | None,
    env: Mapping[str, str] | None,
    pasta_casa: Path | None = None,
) -> tuple[dict[str, Any] | None, str, str]:
    if pasta_motor is None or arvore_path is None:
        return None, "", ""
    from .sintonias import compilar_sintonias, digest_das_receitas

    conteudo = compilar_sintonias(
        por_classe, arvore_motor=pasta_motor, arvore_casa=pasta_casa, env=env
    )
    return conteudo, digest_das_receitas(pasta_motor), _digest_canonico(conteudo)


def _compilar_sintonias_composto(
    ctx: _ContextoCompostos,
    por_classe: Mapping[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    from .sintonias import FICHAS_DA_PROJECAO, compilar_sintonias

    if ctx.conteudo_sintonias is not None:
        conteudo = dict(ctx.conteudo_sintonias)
    elif ctx.arvore_motor is not None:
        conteudo = compilar_sintonias(por_classe, arvore_motor=ctx.arvore_motor)
    else:
        return {}
    return _gravar_artefato_composto(
        ctx, "sintonias", "sintonias.json", list(FICHAS_DA_PROJECAO), conteudo
    )


def _validar_artefatos_do_manifesto(alvo_dir: Path, manifesto: Mapping[str, Any]) -> None:
    projecoes = manifesto.get("projecoes")
    if not isinstance(projecoes, Mapping):
        return
    faltando: list[str] = []
    for nome, meta in sorted(projecoes.items()):
        if not isinstance(meta, Mapping):
            continue
        rel = str(meta.get("arquivo") or "").strip()
        if rel and not (alvo_dir / rel).exists():
            faltando.append(f"{nome} ({rel})")
    if faltando:
        raise ErroCompilacaoProjecao(
            f"projeção incompleta em {alvo_dir}: ausente {', '.join(faltando)}"
        )


def ativar_projecao(
    digest: str,
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Troca atomicamente `current` (e `anterior`) para `<digest>`."""
    base = raiz_projecoes(raiz, env)
    alvo_dir = base / digest
    manifesto_arq = alvo_dir / "manifesto.json"
    if not manifesto_arq.is_file():
        raise ErroCompilacaoProjecao(f"digest de projeção inexistente em {alvo_dir}")
    manifesto = json.loads(manifesto_arq.read_text(encoding="utf-8"))
    validar_versao_formato(manifesto, str(manifesto_arq))
    _validar_artefatos_do_manifesto(alvo_dir, manifesto)

    link_cur = base / "current"
    link_ant = base / "anterior"
    atual_alvo = os.readlink(link_cur) if link_cur.is_symlink() else None
    if atual_alvo and atual_alvo != digest:
        _trocar_symlink_atomico(link_ant, atual_alvo)
    _trocar_symlink_atomico(link_cur, digest)
    return link_cur


def reverter_projecao(
    raiz: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """Troca `current` por `anterior` de forma atômica e independente da release."""
    base = raiz_projecoes(raiz, env)
    link_cur = base / "current"
    link_ant = base / "anterior"
    if not link_ant.is_symlink():
        raise ErroCompilacaoProjecao(f"não há projeção anterior em {link_ant}")
    alvo_ant = os.readlink(link_ant)
    manifesto_ant = base / alvo_ant / "manifesto.json"
    if not manifesto_ant.is_file():
        raise ErroCompilacaoProjecao(f"projeção anterior inválida em {manifesto_ant}")
    validar_versao_formato(json.loads(manifesto_ant.read_text(encoding="utf-8")), str(manifesto_ant))

    alvo_cur = os.readlink(link_cur) if link_cur.is_symlink() else ""
    _trocar_symlink_atomico(link_cur, alvo_ant)
    if alvo_cur and alvo_cur != alvo_ant:
        _trocar_symlink_atomico(link_ant, alvo_cur)
    return alvo_cur, alvo_ant


def _herdar_current_ou_falhar(
    base: Path,
    exc_leitor: Exception,
    *,
    digest_fluxos_atual: str = "",
) -> ResultadoCompilacao:
    try:
        manifesto = ler_manifesto(base)
    except ErroProjecao:
        raise ErroLeitorIndisponivel(
            f"leitor/banco indisponível ({exc_leitor}) e sem projeção current em {base}"
        ) from exc_leitor
    fornada = str(manifesto.get("fornada") or "desconhecida")
    compilado_em = str(manifesto.get("compilado_em") or "desconhecida")
    digest_fluxos_ativo = str(manifesto.get("digest_fluxos_rastreador") or "")
    fluxos_alterados = bool(digest_fluxos_atual and digest_fluxos_atual != digest_fluxos_ativo)
    aviso = (
        f"aviso: leitor/banco indisponível ({exc_leitor}); "
        f"herdando projeção current (fornada={fornada}, compilado_em={compilado_em})"
    )
    if fluxos_alterados:
        aviso += " — o fluxo novo não entrou porque há alteração em registro/fluxos sem acesso ao catálogo"
    return ResultadoCompilacao(
        fornada=fornada,
        digest=str(manifesto.get("digest") or ""),
        revisao=str(manifesto.get("revisao") or ""),
        compilado_em=compilado_em,
        caminho=base / "current",
        compilada=False,
        reaproveitada=False,
        herdada=True,
        ativada=False,
        aviso=aviso,
        projecoes=tuple(sorted((manifesto.get("projecoes") or {}).keys())),
        fluxos_alterados=fluxos_alterados,
    )


def _montar_pacotes_json(
    por_classe: Mapping[str, list[dict[str, Any]]],
    *,
    composicao: Mapping[str, Mapping[str, Any]],
    fornada: str,
    revisao: str,
    ts: str,
) -> dict[str, tuple[str, list[str], dict[str, Any]]]:
    specs = (
        (
            "stacks",
            "stacks.json",
            ["classe:stack", "classe:componente"],
            compilar_stacks(
                por_classe.get("stack", ()),
                por_classe.get("componente", ()),
                composicao,
            ),
        ),
        ("familias", "familias.json", ["classe:repositorio"], compilar_familias(por_classe.get("repositorio", ()))),
        ("bancos", "bancos.json", ["classe:substrato"], compilar_bancos(por_classe.get("substrato", ()))),
        (
            "telas",
            "telas.json",
            ["classe:tela", "classe:stack"],
            compilar_telas(por_classe.get("tela", ()), por_classe.get("stack", ())),
        ),
        (
            "terceiros",
            "terceiros.json",
            ["classe:stack", "classe:dependencia-externa"],
            compilar_terceiros(
                por_classe.get("stack", ()),
                por_classe.get("dependencia-externa", ()),
                composicao,
            ),
        ),
        (
            "gatilhos",
            "gatilhos.json",
            ["classe:gatilho", "classe:recepcao"],
            compilar_gatilhos(por_classe.get("gatilho", ()), por_classe.get("recepcao", ())),
        ),
        (
            "capacidades",
            "capacidades.json",
            ["classe:capacidade"],
            compilar_capacidades(por_classe.get("capacidade", ())),
        ),
    )
    pacotes: dict[str, tuple[str, list[str], dict[str, Any]]] = {}
    for nome, arq, fichas, conteudo in specs:
        pacotes[nome] = (
            arq,
            fichas,
            {
                "procedencia": _construir_procedencia(
                    fichas=fichas,
                    fornada=fornada,
                    revisao=revisao,
                    compilado_em=ts,
                    conteudo=conteudo,
                ),
                nome: conteudo,
            },
        )
    bancos_reservados = compilar_bancos_reservados(por_classe.get("substrato", ()))
    pacotes["bancos_reservados"] = (
        "bancos-reservados.json",
        ["classe:substrato"],
        {
            "procedencia": _construir_procedencia(
                fichas=["classe:substrato"],
                fornada=fornada,
                revisao=revisao,
                compilado_em=ts,
                conteudo=bancos_reservados,
            ),
            "bancos": bancos_reservados,
        },
    )
    return pacotes


def _calcular_digest_global(
    fornada: str,
    digest_fontes: str,
    indice_projecoes: Mapping[str, Any],
) -> str:
    return _digest_canonico(
        {
            "versao_formato": VERSAO_FORMATO,
            "fornada": fornada,
            "digest_fontes_harness": digest_fontes,
            "projecoes": indice_projecoes,
        }
    )


@dataclass(frozen=True, slots=True)
class _PedidoEstagio:
    base: Path
    pacotes_json: Mapping[str, tuple[str, list[str], dict[str, Any]]]
    indice_projecoes: dict[str, dict[str, Any]]
    ctx_compostos: _ContextoCompostos | None
    por_classe: Mapping[str, list[dict[str, Any]]]
    digest_fontes: str
    digest_fluxos_rastreador: str = ""
    ensaio: bool = False


def _materializar_estagio(ped: _PedidoEstagio) -> str:
    if ped.ensaio:
        with tempfile.TemporaryDirectory(prefix="projecoes-ensaio-") as tmp_dir:
            estagio_ensaio = Path(tmp_dir)
            if ped.ctx_compostos is not None:
                ctx_tmp = replace(ped.ctx_compostos, estagio=estagio_ensaio, base_projecoes=ped.base)
                ped.indice_projecoes.update(_compilar_artefatos_compostos(ctx_tmp, ped.por_classe))
            fornada = next(iter(ped.pacotes_json.values()))[2]["procedencia"]["fornada"]
            return _calcular_digest_global(fornada, ped.digest_fontes, ped.indice_projecoes)

    ped.base.mkdir(parents=True, exist_ok=True)
    estagio = Path(tempfile.mkdtemp(prefix=".projecoes-estagio-", dir=str(ped.base)))
    try:
        os.chmod(estagio, _MODO_DIR_PUBLICO)
        for arq, _fichas, payload in ped.pacotes_json.values():
            _gravar_json_canonico(estagio / arq, payload)

        if ped.ctx_compostos is not None:
            ctx_com_estagio = replace(ped.ctx_compostos, estagio=estagio, base_projecoes=ped.base)
            ped.indice_projecoes.update(_compilar_artefatos_compostos(ctx_com_estagio, ped.por_classe))

        proc0 = next(iter(ped.pacotes_json.values()))[2]["procedencia"]
        fornada = proc0["fornada"]
        revisao = proc0["revisao"]
        ts = proc0["compilado_em"]
        digest_global = _calcular_digest_global(fornada, ped.digest_fontes, ped.indice_projecoes)
        manifesto = {
            "versao_formato": VERSAO_FORMATO,
            "ficha": sorted({f for meta in ped.indice_projecoes.values() for f in meta["ficha"]}),
            "fornada": fornada,
            "digest_fontes_harness": ped.digest_fontes,
            "digest_fluxos_rastreador": ped.digest_fluxos_rastreador,
            "revisao": revisao,
            "digest": digest_global,
            "compilado_em": ts,
            "projecoes": ped.indice_projecoes,
        }
        _gravar_json_canonico(estagio / "manifesto.json", manifesto)

        destino_final = ped.base / digest_global
        if destino_final.exists():
            shutil.rmtree(estagio, ignore_errors=True)
        else:
            os.replace(estagio, destino_final)
        return digest_global
    except BaseException:
        shutil.rmtree(estagio, ignore_errors=True)
        raise


def _digests_base_iguais(
    atual: Mapping[str, Any],
    indice_projecoes: Mapping[str, Mapping[str, Any]],
) -> bool:
    atuais = atual.get("projecoes")
    if not isinstance(atuais, Mapping):
        return False
    return all(
        isinstance(atuais.get(nome), Mapping) and atuais[nome].get("digest") == meta.get("digest")
        for nome, meta in indice_projecoes.items()
    )


def _reaproveitar_se_mesma_fornada(
    base: Path,
    fornada: str,
    digest_fontes: str,
    indice_projecoes: Mapping[str, Mapping[str, Any]],
) -> ResultadoCompilacao | None:
    arq = caminho_projecao("manifesto.json", base)
    if not arq.is_file():
        return None
    atual = ler_manifesto(base)
    if str(atual.get("fornada") or "") != fornada:
        return None
    if digest_fontes and str(atual.get("digest_fontes_harness") or "") != digest_fontes:
        return None
    if not _digests_base_iguais(atual, indice_projecoes):
        return None
    return ResultadoCompilacao(
        fornada=fornada,
        digest=str(atual.get("digest") or ""),
        revisao=str(atual.get("revisao") or ""),
        compilado_em=str(atual.get("compilado_em") or ""),
        caminho=base / "current",
        compilada=False,
        reaproveitada=True,
        herdada=False,
        ativada=False,
        projecoes=tuple(sorted((atual.get("projecoes") or {}).keys())),
    )


def compilar_projecoes(  # noqa: PLR0913 -- pontos de injeção explícitos para promoção e testes
    *,
    raiz: Path | str | None = None,
    arvore_harness: Path | str | None = None,
    arvore_core: Path | str | None = None,
    arvore_casa: Path | str | None = None,
    arvore_motor: Path | str | None = None,
    revisao: str = "local",
    leitor: Any = None,
    ativar: bool = False,
    ensaio: bool = False,
    forcar: bool = False,
    incluir_compostos: bool = True,
    compilado_em: str | None = None,
    env: Mapping[str, str] | None = None,
) -> ResultadoCompilacao:
    """Compila todas as projeções operacionais num diretório imutável por digest."""
    base = raiz_projecoes(raiz, env)
    ts = compilado_em or _agora_utc()
    arvore_path = Path(arvore_harness) if arvore_harness is not None else None
    digest_fontes = _digest_fontes_harness(arvore_path) if incluir_compostos else ""
    digest_fluxos = _digest_fluxos_rastreador(arvore_path) if incluir_compostos else ""
    pasta_baldes = _pasta_dos_baldes(arvore_core, env)
    documento_frases = _documento_das_frases(arvore_casa, env) if incluir_compostos else None
    pasta_casa = _arvore_da_casa(arvore_casa, env) if incluir_compostos else None
    pasta_motor = _arvore_do_motor(arvore_motor, env) if incluir_compostos else None
    lugar_registros = _lugar_dos_registros(arvore_path, arvore_core, arvore_casa, arvore_motor, env)
    classes = (*_CLASSES_BASE, *_CLASSES_COMPOSTAS) if incluir_compostos else _CLASSES_BASE

    try:
        cliente = leitor if leitor is not None else _abrir_cliente_leitor()
        fornada, por_classe = _coletar_classes_pelo_leitor(cliente, classes)
        conteudo_sintonias, digest_receitas, digest_sintonias = _preparar_sintonias(
            por_classe, pasta_motor, arvore_path, env, pasta_casa
        )
        if digest_fontes:
            from .vistas_de_dados import digest_dos_registros

            digest_textos = _anexar_textos_instrucao(por_classe)
            digest_fontes = _digest_canonico(
                [
                    digest_fontes,
                    digest_textos,
                    _digest_dos_baldes(pasta_baldes),
                    _digest_do_documento(documento_frases),
                    digest_dos_registros(por_classe.get("vista", ()), lugar_registros),
                    digest_receitas,
                    digest_sintonias,
                ]
            )
    except ErroLeitorIndisponivel as exc:
        return _herdar_current_ou_falhar(base, exc, digest_fluxos_atual=digest_fluxos)

    pacotes_json = _montar_pacotes_json(
        por_classe,
        composicao=carregar_composicao_das_stacks(arvore_path),
        fornada=fornada,
        revisao=revisao,
        ts=ts,
    )
    indice_projecoes: dict[str, dict[str, Any]] = {
        nome: {
            "arquivo": arq,
            "ficha": fichas,
            "digest": payload["procedencia"]["digest"],
        }
        for nome, (arq, fichas, payload) in pacotes_json.items()
    }

    if not forcar and not ensaio:
        reap = _reaproveitar_se_mesma_fornada(base, fornada, digest_fontes, indice_projecoes)
        if reap is not None:
            return reap

    ctx_compostos = (
        _ContextoCompostos(
            arvore_harness=arvore_path,
            estagio=base,
            fornada=fornada,
            revisao=revisao,
            compilado_em=ts,
            pasta_baldes=pasta_baldes,
            documento_frases=documento_frases,
            lugar_registros=lugar_registros,
            arvore_motor=pasta_motor,
            conteudo_sintonias=conteudo_sintonias,
        )
        if incluir_compostos and arvore_path is not None
        else None
    )
    digest_global = _materializar_estagio(
        _PedidoEstagio(
            base=base,
            pacotes_json=pacotes_json,
            indice_projecoes=indice_projecoes,
            ctx_compostos=ctx_compostos,
            por_classe=por_classe,
            digest_fontes=digest_fontes,
            digest_fluxos_rastreador=digest_fluxos,
            ensaio=ensaio,
        )
    )
    if ativar and not ensaio:
        ativar_projecao(digest_global, base)

    return ResultadoCompilacao(
        fornada=fornada,
        digest=digest_global,
        revisao=revisao,
        compilado_em=ts,
        caminho=base / digest_global,
        compilada=True,
        ativada=bool(ativar and not ensaio),
        projecoes=tuple(sorted(indice_projecoes.keys())),
    )


def _cmd_compilar(ns: argparse.Namespace) -> int:
    try:
        res = compilar_projecoes(
            raiz=ns.raiz,
            arvore_harness=ns.arvore,
            arvore_core=ns.arvore_core,
            arvore_casa=ns.arvore_casa,
            arvore_motor=ns.arvore_motor,
            revisao=ns.revisao,
            ativar=ns.ativar,
            ensaio=ns.ensaio,
            forcar=ns.forcar,
            incluir_compostos=not ns.sem_compostos,
        )
    except ErroLeitorIndisponivel as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_DEPENDENCIA
    except ErroVersaoProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_VERSAO
    except ErroProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_COMPILACAO

    if res.aviso:
        sys.stderr.write(f"{res.aviso}\n")
    if ns.json:
        sys.stdout.write(
            json.dumps(
                {
                    "fornada": res.fornada,
                    "digest": res.digest,
                    "revisao": res.revisao,
                    "compilado_em": res.compilado_em,
                    "caminho": str(res.caminho),
                    "compilada": res.compilada,
                    "reaproveitada": res.reaproveitada,
                    "herdada": res.herdada,
                    "ativada": res.ativada,
                    "aviso": res.aviso,
                    "fluxos_alterados": res.fluxos_alterados,
                    "projecoes": list(res.projecoes),
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    else:
        estado = "herdada" if res.herdada else ("reaproveitada" if res.reaproveitada else "compilada")
        sys.stdout.write(f"projecoes: {estado} digest={res.digest[:12]} fornada={res.fornada}\n")
    return SAIDA_OK


def _cmd_ativar(ns: argparse.Namespace) -> int:
    try:
        ativar_projecao(ns.digest, raiz=ns.raiz)
    except ErroVersaoProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_VERSAO
    except ErroProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_COMPILACAO
    sys.stdout.write(f"projecoes: current → {ns.digest[:12]}\n")
    return SAIDA_OK


def _cmd_reverter(ns: argparse.Namespace) -> int:
    try:
        antes, depois = reverter_projecao(raiz=ns.raiz)
    except ErroVersaoProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_VERSAO
    except ErroProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_COMPILACAO
    if getattr(ns, "json", False):
        sys.stdout.write(
            json.dumps(
                {
                    "antes": antes,
                    "depois": depois,
                    "digest": depois,
                    "revertida": True,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    else:
        sys.stdout.write(f"projecoes: revertido {antes[:12] if antes else '(nenhum)'} → {depois[:12]}\n")
    return SAIDA_OK


def _cmd_ler(ns: argparse.Namespace) -> int:
    nome = ns.nome if ns.nome.endswith(".json") else f"{ns.nome}.json"
    try:
        dados = ler_projecao_json(nome, raiz=ns.raiz)
    except ErroVersaoProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_VERSAO
    except ErroProjecao as exc:
        sys.stderr.write(f"projecoes: {exc}\n")
        return SAIDA_COMPILACAO
    sys.stdout.write(json.dumps(dados, ensure_ascii=False) + "\n")
    return SAIDA_OK


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="projecoes.compilador")
    sub = parser.add_subparsers(dest="comando", required=True)

    p_comp = sub.add_parser("compilar")
    p_comp.add_argument("--raiz", default=None)
    p_comp.add_argument("--arvore", default=None)
    p_comp.add_argument("--arvore-core", default=None)
    p_comp.add_argument("--arvore-casa", default=None)
    p_comp.add_argument("--arvore-motor", default=None)
    p_comp.add_argument("--revisao", default="local")
    p_comp.add_argument("--ativar", action="store_true")
    p_comp.add_argument("--ensaio", action="store_true")
    p_comp.add_argument("--forcar", action="store_true")
    p_comp.add_argument("--sem-compostos", action="store_true")
    p_comp.add_argument("--json", action="store_true")

    p_ativ = sub.add_parser("ativar")
    p_ativ.add_argument("digest")
    p_ativ.add_argument("--raiz", default=None)

    p_rev = sub.add_parser("reverter")
    p_rev.add_argument("--raiz", default=None)
    p_rev.add_argument("--json", action="store_true")

    p_ler = sub.add_parser("ler")
    p_ler.add_argument("nome")
    p_ler.add_argument("--raiz", default=None)

    ns = parser.parse_args(list(argv) if argv is not None else None)
    if ns.comando == "compilar":
        return _cmd_compilar(ns)
    if ns.comando == "ativar":
        return _cmd_ativar(ns)
    if ns.comando == "reverter":
        return _cmd_reverter(ns)
    if ns.comando == "ler":
        return _cmd_ler(ns)
    return SAIDA_USO


if __name__ == "__main__":
    raise SystemExit(main())
