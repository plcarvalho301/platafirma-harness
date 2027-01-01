"""Rodador de bateria para o motor da fala contra embedders, em sombra.

Lê uma bateria declarada na casa (`bateria:<slug>`) ou em arquivo YAML, limpa cada fala
conforme as regras do motor da fala, calibra limiar e margem exclusivamente na fatia
`ajuste`, avalia na fatia `avaliacao` (linha de base 1+2, degrau 3 isolado e três degraus)
e fecha cada critério pelo `fechar_bateria`.

O degrau 3 compara fala com frase, dois textos do mesmo tipo. Por isso os dois lados levam
sempre o mesmo prefixo, o da pergunta ou nenhum, e nunca o de passagem.

Uma unidade da fala (oração ou fala inteira) só vira pedido quando vence o limiar e vence,
pela margem, o negativo mais parecido. Os negativos são os casos sem pedido da fatia
`ajuste`; na calibração, cada caso é comparado só com os negativos dos outros.

`--embedder <modelo>` roda um contêiner descartável da imagem da `stack:sintonia`
(`python -m sintonia.vetorizador`), sem rede, na placa de vídeo e com o volume
`sintonia_pesos` montado só para leitura, usando o mesmo código e os mesmos pesos
do serviço e da montagem de índice.
"""
from __future__ import annotations

import json
import math
import re
import statistics
import subprocess
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

import raizes
from verificador.emissao import fechar_bateria
from verificador.tipos import QuesitoResolvido, ResultadoJulgamento

from . import CorteCriterio, ErroDependencia, ErroEntrada
from .armazenamento import _validar_id_rodada, raiz_bateria
from .fontes import ler_documento_casa

_SERVICO_MOTOR = "motor:harness:rodador-de-bateria"
_CLASSES_PEDIDO: tuple[str, ...] = ("pesquisa", "conferencia")
_FATIAS_VALIDAS = frozenset({"ajuste", "avaliacao"})
_BLOCOS_VALIDOS = frozenset({"pesquisa", "conferencia", "operacional", "conversa", "enganoso"})
_ESPERADOS_VALIDOS = frozenset({"pesquisa", "conferencia", "nenhuma"})
_RE_BLOCO_YAML = re.compile(r"```(?:yaml|yml|json)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_RE_PREFIXO_CADEIRA = re.compile(r"^\s*\([^)\n]{1,60}\)\s*")
_RE_COLAGEM = re.compile(r"\[Pasted text[^\]]*\]", re.IGNORECASE)
_RE_CERCA_CODIGO = re.compile(r"```.*?```", re.DOTALL)
_RE_ASPAS = re.compile(r'"[^"\n]{1,300}"|«[^»\n]{1,300}»|“[^”\n]{1,300}”')
_RE_COMANDO_CLI = re.compile(r"(?:^|\s)/[a-zA-Z0-9_-]+")
_RE_SEPARADOR_ORACAO = re.compile(r"(?:[.!?;|\n]+|\s+-\s+|\s+—\s+)")
_RE_NEGACAO = re.compile(
    r"\b(?:"
    r"n[aã]o\s+(?:precisa|preciso|quero|mandei|mandou|[eé]\s+pra|vamos|vou|vai|faz|fa[cç]a|fa[cç]o|tem|h[aá]|existe|serve|adianta|cabe|pede)"
    r"|sem\s+(?:mudar|abrir|mexer|checar|conferir|pesquisar|auditar|inventar|fazer|pedir|buscar)"
    r"|quem\s+mandou"
    r"|nem\s+(?:mexe|brincar|precisa|to\s+lendo|lendo)"
    r"|esquece|deixa\s+fora|nunca"
    r")\b",
    re.IGNORECASE,
)
# «isso não tem nada a ver com X»: a oração inteira afasta o assunto.
_RE_NADA_A_VER = re.compile(r"\bnada\s+a\s+ver\b", re.IGNORECASE)
# «é da bateria, não do gabarito»: só o trecho negado sai, porque o resto pode ser pedido
# («busca na literatura, não na web»).
_RE_NEGACAO_NOMINAL = re.compile(
    r"(?:^|[,(]|\b(?:e|mas)\b)\s*n[aã]o\s+(?:d[aeo]s?|n[ao]s?|pel[ao]s?|[ao]s?|com|para?|pr[ao])\s+[^,;()]*",
    re.IGNORECASE,
)
# «eu mandei você fazer X?»: pergunta que recusa. A cobrança («eu pedi X, cadê?») fica.
_RE_RECUSA_RETORICA = re.compile(
    r"(?:(?<=[.!?;\n])|^)(?![^.!?;\n]*\b(?:cad[eê]|onde|fez|saiu|ficou|n[aã]o)\b)"
    r"(?:[^.!?;\n]*,)?\s*(?:(?:cara|mano|porra|mas|e|por\s+acaso)\s+)*"
    r"eu\s+(?:te\s+)?(?:mandei|pedi)\b[^.!?;\n]*\?",
    re.IGNORECASE,
)
_PASSOS_LIMIAR = tuple(round(p * 0.005, 3) for p in range(30, 191))
_PASSOS_MARGEM = tuple(round(p * 0.01, 2) for p in range(0, 21))
_SEM_NEGATIVO = -1.0
_RE_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_CONTEINER_SINTONIA = "sintonia"
_VOLUME_PESOS = "sintonia_pesos"
_VOLUME_CACHE = "sintonia_cache"
_MOUNT_TMPFS_CONTEINER = "type=tmpfs,destination=/tmp,tmpfs-size=536870912"
_MEDIR_LATENCIA_N = 30


@dataclass(frozen=True, slots=True)
class CasoFala:
    id: str
    linha: int
    fatia: str
    bloco: str
    esperado: str
    fala: str
    hibrido: bool = False
    negacao: bool = False
    motivo: str = ""


@dataclass(frozen=True, slots=True)
class UnidadePontuada:
    classe: str
    score: float
    exemplo: str
    score_negativo: float
    negativo: str


@dataclass(frozen=True, slots=True)
class DefinicaoBateriaFala:
    slug: str
    origem: str
    cortes: dict[str, CorteCriterio]
    frases_literais: dict[str, tuple[str, ...]]
    moldes: dict[str, tuple[str, ...]]
    exemplos_sentido: dict[str, tuple[str, ...]]
    casos: tuple[CasoFala, ...]


def normalizar_fala(texto: str) -> str:
    """Normaliza minúsculas, acentos e espaços para comparação lexical de orações."""
    sem_acento = "".join(
        ch for ch in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(ch) != "Mn"
    )
    return re.sub(r"\s+", " ", sem_acento).strip()


def _normalizar(texto: str) -> str:
    return normalizar_fala(texto)


def limpar_fala(texto: str) -> str:
    """Remove prefixo de cadeira, colagens, código, trechos entre aspas e comandos CLI."""
    limpo = _RE_PREFIXO_CADEIRA.sub("", texto or "")
    limpo = _RE_CERCA_CODIGO.sub(" ", limpo)
    limpo = _RE_COLAGEM.sub(" ", limpo)
    limpo = _RE_ASPAS.sub(" ", limpo)
    limpo = _RE_COMANDO_CLI.sub(" ", limpo)
    return re.sub(r"\s+", " ", limpo).strip()


def dividir_oracoes_ativas(texto_limpo: str, *, ampliada: bool = True) -> tuple[list[str], int]:
    """Separa orações e tira o que a fala nega.

    `ampliada=False` aplica só a negação verbal («não precisa», «sem conferir»), para medir
    quais casos dependem da negação nominal, do «nada a ver» e da recusa retórica.
    """
    if not texto_limpo:
        return [], 0
    retoricas = 0
    if ampliada:
        texto_limpo, retoricas = _RE_RECUSA_RETORICA.subn(" ", texto_limpo)
    partes = [p.strip(" ,:-") for p in _RE_SEPARADOR_ORACAO.split(texto_limpo)]
    ativas: list[str] = []
    negadas = retoricas
    for parte in partes:
        if len(parte) < 4:
            continue
        if _RE_NEGACAO.search(parte) or (ampliada and _RE_NADA_A_VER.search(parte)):
            negadas += 1
            continue
        if ampliada:
            parte, cortes = _RE_NEGACAO_NOMINAL.subn(" ", parte)
            if cortes:
                negadas += cortes
                parte = re.sub(r"\s+", " ", parte).strip(" ,:-")
                if len(parte) < 4:
                    continue
        ativas.append(parte)
    return ativas, negadas


def _parsear_amostra_minima_fala(raw: Any) -> int:
    if raw is None:
        return 1
    if isinstance(raw, int) and not isinstance(raw, bool):
        if raw < 1:
            raise ErroEntrada("amostra-minima-invalida", f"amostra_minima deve ser >= 1 ({raw})")
        return raw
    match = re.match(r"^(\d+)", str(raw).strip())
    if not match or int(match.group(1)) < 1:
        raise ErroEntrada("amostra-minima-invalida", f"amostra_minima inválida: {raw!r}")
    return int(match.group(1))


def _parsear_cortes(raw: Any, *, amostra_padrao: int = 1) -> dict[str, CorteCriterio]:
    padrao = {
        nome: CorteCriterio(nome, taxa_corte=None, margem=None, amostra_minima=amostra_padrao)
        for nome in ("criterio_1", "criterio_2", "criterio_3")
    }
    if not isinstance(raw, Mapping):
        return padrao
    cortes: dict[str, CorteCriterio] = dict(padrao)
    for nome, cfg in raw.items():
        if not isinstance(cfg, Mapping):
            raise ErroEntrada("corte-mal-formado", f"corte {nome!r} deve ser objeto")
        taxa_raw = cfg.get("taxa_corte")
        margem_raw = cfg.get("margem")
        taxa = None if taxa_raw is None else float(taxa_raw)
        margem = None if margem_raw is None else float(margem_raw)
        amostra = _parsear_amostra_minima_fala(cfg.get("amostra_minima", amostra_padrao))
        if taxa is not None and not (0.0 <= taxa <= 1.0):
            raise ErroEntrada("corte-mal-formado", f"taxa_corte fora de faixa no corte {nome!r}")
        if margem is not None and margem < 0.0:
            raise ErroEntrada("corte-mal-formado", f"margem negativa no corte {nome!r}")
        cortes[str(nome)] = CorteCriterio(
            nome=str(nome),
            taxa_corte=taxa,
            margem=margem,
            amostra_minima=amostra,
        )
    return cortes


def _parsear_mapa_lista(raw: Any, campo: str) -> dict[str, tuple[str, ...]]:
    if not isinstance(raw, Mapping):
        raise ErroEntrada(f"{campo}-ausente", f"bloco {campo!r} deve ser um mapa por classe")
    saida: dict[str, tuple[str, ...]] = {}
    for classe in _CLASSES_PEDIDO:
        itens = raw.get(classe) or []
        if not isinstance(itens, list):
            raise ErroEntrada(f"{campo}-invalido", f"{campo}.{classe} deve ser lista")
        saida[classe] = tuple(str(x).strip() for x in itens if str(x).strip())
    return saida


def carregar_bateria_fala(fonte: str) -> DefinicaoBateriaFala:
    """Lê a bateria de fala a partir de `bateria:<slug>` ou arquivo local YAML/Markdown."""
    fonte = (fonte or "").strip()
    if not fonte:
        raise ErroEntrada("fonte-ausente", "informe --fonte bateria:<slug> ou caminho de arquivo")
    if fonte.startswith("bateria:"):
        texto = ler_documento_casa(fonte)
    else:
        arq = Path(fonte)
        if not arq.is_file():
            raise ErroEntrada("arquivo-inexistente", f"arquivo de bateria não encontrado: {fonte}")
        texto = arq.read_text(encoding="utf-8")

    blocos = _RE_BLOCO_YAML.findall(texto)
    corpo_yaml = blocos[-1] if blocos else texto
    try:
        dados = yaml.safe_load(corpo_yaml)
    except yaml.YAMLError as exc:
        raise ErroEntrada("yaml-invalido", f"YAML da bateria inválido: {exc}") from exc
    if not isinstance(dados, Mapping):
        raise ErroEntrada("bateria-invalida", "bloco da bateria deve ser um mapa YAML")

    slug = str(dados.get("bateria") or fonte.split(":")[-1]).strip()
    amostra_padrao = _parsear_amostra_minima_fala(dados.get("amostra_minima", dados.get("amostra-minima")))
    cortes = _parsear_cortes(dados.get("cortes"), amostra_padrao=amostra_padrao)
    frases_literais = _parsear_mapa_lista(dados.get("frases_literais") or {}, "frases_literais")
    moldes = _parsear_mapa_lista(dados.get("moldes") or {}, "moldes")
    exemplos_sentido = _parsear_mapa_lista(dados.get("exemplos_sentido"), "exemplos_sentido")
    if not any(exemplos_sentido.values()):
        raise ErroEntrada("exemplos-vazios", "exemplos_sentido precisa ter frases de exemplo")

    casos_raw = dados.get("casos")
    if not isinstance(casos_raw, list) or not casos_raw:
        raise ErroEntrada("casos-ausentes", "bateria sem lista de casos")

    vistos: set[str] = set()
    casos: list[CasoFala] = []
    for idx, item in enumerate(casos_raw, start=1):
        if not isinstance(item, Mapping):
            raise ErroEntrada("caso-invalido", f"caso #{idx} deve ser objeto")
        cid = str(item.get("id") or "").strip()
        if not cid or cid in vistos:
            raise ErroEntrada("caso-id-invalido", f"caso #{idx} com id ausente ou duplicado: {cid!r}")
        vistos.add(cid)
        fatia = str(item.get("fatia") or "").strip().lower()
        bloco = str(item.get("bloco") or "").strip().lower()
        esperado = str(item.get("esperado") or "").strip().lower()
        fala = str(item.get("fala") or "").strip()
        if fatia not in _FATIAS_VALIDAS:
            raise ErroEntrada("fatia-invalida", f"caso {cid}: fatia inválida {fatia!r}")
        if bloco not in _BLOCOS_VALIDOS:
            raise ErroEntrada("bloco-invalido", f"caso {cid}: bloco inválido {bloco!r}")
        if esperado not in _ESPERADOS_VALIDOS:
            raise ErroEntrada("esperado-invalido", f"caso {cid}: esperado inválido {esperado!r}")
        if not fala:
            raise ErroEntrada("fala-vazia", f"caso {cid}: fala vazia")
        casos.append(
            CasoFala(
                id=cid,
                linha=int(item.get("linha") or 0),
                fatia=fatia,
                bloco=bloco,
                esperado=esperado,
                fala=fala,
                hibrido=bool(item.get("hibrido", False)),
                negacao=bool(item.get("negacao", False)),
                motivo=str(item.get("motivo") or ""),
            )
        )

    return DefinicaoBateriaFala(
        slug=slug,
        origem=fonte,
        cortes=cortes,
        frases_literais=frases_literais,
        moldes=moldes,
        exemplos_sentido=exemplos_sentido,
        casos=tuple(casos),
    )


def _casar_degraus_1_2(
    oracoes: Sequence[str],
    frases_literais: Mapping[str, Sequence[str]],
    moldes: Mapping[str, Sequence[str]],
) -> tuple[str, str, str]:
    """Devolve (classe, degrau, trecho) pelos degraus 1 (literal) e 2 (molde)."""
    norm_oracoes = [_normalizar(o) for o in oracoes]
    achados_1: list[tuple[int, str, str]] = []
    for classe in _CLASSES_PEDIDO:
        for frase in frases_literais.get(classe) or ():
            fn = _normalizar(frase)
            if not fn:
                continue
            for o in norm_oracoes:
                if fn in o:
                    achados_1.append((len(fn), classe, frase))
    if achados_1:
        achados_1.sort(key=lambda x: x[0], reverse=True)
        classes_top = {c for tam, c, _ in achados_1 if tam == achados_1[0][0]}
        if len(classes_top) == 1:
            return achados_1[0][1], "literal", achados_1[0][2]
        return "empate", "literal", achados_1[0][2]

    achados_2: list[tuple[int, str, str]] = []
    for classe in _CLASSES_PEDIDO:
        for padrao in moldes.get(classe) or ():
            rx = re.compile(padrao, re.IGNORECASE)
            for o in norm_oracoes:
                m = rx.search(o)
                if m:
                    achados_2.append((len(m.group(0)), classe, m.group(0)))
    if achados_2:
        achados_2.sort(key=lambda x: x[0], reverse=True)
        classes_top = {c for tam, c, _ in achados_2 if tam == achados_2[0][0]}
        if len(classes_top) == 1:
            return achados_2[0][1], "molde", achados_2[0][2]
        return "empate", "molde", achados_2[0][2]

    return "nenhuma", "nenhum", ""


def _imagem_sintonia() -> str:
    inspecao = subprocess.run(
        [
            "docker",
            "inspect",
            "--format",
            "{{.State.Running}}|{{.Config.Image}}",
            _CONTEINER_SINTONIA,
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if inspecao.returncode == 0 and "|" in inspecao.stdout:
        rodando, imagem = inspecao.stdout.strip().split("|", 1)
        if rodando == "true" and imagem.strip():
            return imagem.strip()
    motor_atual = raizes.release() / "motor"
    if not motor_atual.exists():
        raise ErroDependencia(
            "sintonia-imagem-ausente",
            f"árvore da release do motor ausente em {motor_atual}",
        )
    sha = motor_atual.resolve().name
    if not _RE_SHA40.fullmatch(sha):
        raise ErroDependencia(
            "sintonia-imagem-ausente",
            f"sha inesperado resolvido em {motor_atual}: {sha!r}",
        )
    return f"platafirma/sintonia:{sha}"


def _causa_linha_json(linha: str) -> str | None:
    try:
        dados = json.loads(linha)
    except ValueError:
        return None
    if isinstance(dados, dict) and dados.get("causa"):
        return str(dados["causa"])
    return None


def _causa_falha_conteiner(stderr_texto: str, stdout_texto: str, codigo: int) -> str:
    linhas = [ln.strip() for ln in stderr_texto.splitlines() if ln.strip()]
    for linha in reversed(linhas):
        causa = _causa_linha_json(linha)
        if causa is not None:
            return causa
    uteis = [ln for ln in linhas if not ln.startswith("Run 'docker ")]
    if uteis:
        return " | ".join(uteis[-3:])
    bruto = (stdout_texto or "").strip()
    return bruto[-400:] if bruto else f"contêiner sintonia saiu {codigo}"


def _calcular_similaridades(
    vet_textos: Sequence[Sequence[float]],
    vet_exemplos: Sequence[Sequence[float]],
) -> list[list[float]]:
    if not vet_textos or not vet_exemplos:
        return [[] for _ in vet_textos]
    return [
        [round(sum(a * b for a, b in zip(vt, ve, strict=True)), 5) for ve in vet_exemplos]
        for vt in vet_textos
    ]


def _vetorizar_sombra(
    modelo: str,
    exemplos: list[str],
    textos: list[str],
    *,
    variante: str = "",
) -> dict[str, Any]:
    imagem = _imagem_sintonia()
    unicos: list[str] = []
    indice_unico: dict[str, int] = {}
    for texto in (*exemplos, *textos):
        if texto not in indice_unico:
            indice_unico[texto] = len(unicos)
            unicos.append(texto)
    payload = {
        "embedder": modelo,
        "textos": unicos,
        "lado": "pergunta",
        "incluir_vetores": True,
    }
    cmd = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--init",
        "--network",
        "none",
        "--device",
        "nvidia.com/gpu=all",
        "--read-only",
        "--mount",
        _MOUNT_TMPFS_CONTEINER,
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--pids-limit",
        "256",
        "--memory",
        "6g",
        "--memory-swap",
        "6g",
        "-e",
        "HF_HUB_OFFLINE=1",
        "-e",
        "HF_HOME=/models",
        "-v",
        f"{_VOLUME_PESOS}:/models:ro",
        "-v",
        f"{_VOLUME_CACHE}:/var/cache/sintonia",
        imagem,
        "python",
        "-m",
        "sintonia.vetorizador",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=540,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ErroDependencia(
            "sombra-tempo-esgotado",
            "vetorização da bateria na imagem sintonia estourou o prazo de 540 s",
        ) from exc
    if proc.returncode != 0:
        causa = _causa_falha_conteiner(proc.stderr, proc.stdout, proc.returncode)
        raise ErroDependencia("sombra-falhou", causa)
    linhas = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if not linhas:
        raise ErroDependencia("sombra-vazia", f"vetorizador em {imagem} devolveu saída vazia")
    try:
        saida = json.loads(linhas[-1])
    except ValueError as exc:
        raise ErroDependencia("sombra-json-invalido", f"saída inválida do vetorizador: {exc}") from exc

    itens = saida.get("itens") or []
    if len(itens) != len(unicos):
        raise ErroDependencia(
            "sombra-incompleta",
            f"vetorizador devolveu {len(itens)} itens para {len(unicos)} textos",
        )
    vet_exemplos = [itens[indice_unico[ex]]["vetor"] for ex in exemplos]
    vet_textos = [itens[indice_unico[tx]]["vetor"] for tx in textos]
    dimensao = len(vet_exemplos[0]) if vet_exemplos else (len(vet_textos[0]) if vet_textos else 0)
    sims = _calcular_similaridades(vet_textos, vet_exemplos)
    nome_var = variante or "simetrico_limpo"
    latencias = [
        round(float(itens[indice_unico[tx]].get("latencia_ms", 0.0)), 2)
        for tx in textos[:_MEDIR_LATENCIA_N]
    ]
    vetores_sha256 = [
        {
            "texto": tx,
            "sha256": str(itens[indice_unico[tx]]["sha256"]),
            "cortado": bool(itens[indice_unico[tx]].get("cortado", False)),
        }
        for tx in textos
    ]
    return {
        "modelo": saida["modelo"],
        "rotulo": saida["rotulo"],
        "revisao": saida.get("digest") or "",
        "device": saida.get("device") or "cuda",
        "dtype": saida.get("precisao") or "",
        "carga_ms": saida.get("carga_ms"),
        "latencias_ms": latencias,
        "variantes": {
            nome_var: {
                "prefixo_fala": "",
                "prefixo_exemplo": "",
                "dimensao": dimensao,
                "similaridades": sims,
            }
        },
        "vetores_sha256": vetores_sha256,
    }


vetorizar_textos_sombra = _vetorizar_sombra


def _pontuar_texto_por_classe(
    sims_texto: Sequence[float],
    indices_por_classe: Mapping[str, list[int]],
    exemplos_flat: Sequence[str],
    agregador: str,
) -> dict[str, tuple[float, str]]:
    saida: dict[str, tuple[float, str]] = {}
    for classe, idxs in indices_por_classe.items():
        pares = sorted(((sims_texto[i], exemplos_flat[i]) for i in idxs), key=lambda x: x[0], reverse=True)
        if not pares:
            saida[classe] = (-1.0, "")
            continue
        if agregador == "top2" and len(pares) >= 2:
            score = (pares[0][0] + pares[1][0]) / 2.0
        else:
            score = pares[0][0]
        saida[classe] = (score, pares[0][1])
    return saida


def _unidades_pontuadas(
    casos: Sequence[CasoFala],
    mapa_unidades: Mapping[str, list[int]],
    sims_matriz: Sequence[Sequence[float]],
    indices_por_classe: Mapping[str, list[int]],
    negativos: Sequence[tuple[int, str]],
    textos_flat: Sequence[str],
    agregador: str,
) -> dict[str, list[UnidadePontuada]]:
    """Pontua cada unidade de cada caso contra as classes e contra o negativo mais parecido.

    `negativos` traz (coluna, id do caso de origem). O negativo tirado do próprio caso não
    conta, porque o caso venceria a si mesmo na calibração.
    """
    saida: dict[str, list[UnidadePontuada]] = {}
    for caso in casos:
        colunas = [(col, origem) for col, origem in negativos if origem != caso.id]
        unidades: list[UnidadePontuada] = []
        for ui in mapa_unidades[caso.id]:
            linha = sims_matriz[ui]
            sc = _pontuar_texto_por_classe(linha, indices_por_classe, textos_flat, agregador)
            classe = "pesquisa" if sc["pesquisa"][0] >= sc["conferencia"][0] else "conferencia"
            sc_neg, col_neg = max(((linha[col], col) for col, _ in colunas), default=(_SEM_NEGATIVO, -1))
            unidades.append(
                UnidadePontuada(
                    classe=classe,
                    score=sc[classe][0],
                    exemplo=sc[classe][1],
                    score_negativo=sc_neg,
                    negativo=textos_flat[col_neg] if col_neg >= 0 else "",
                )
            )
        saida[caso.id] = unidades
    return saida


def _prever_degrau3(
    unidades: Sequence[UnidadePontuada], limiar: float, margem: float | None
) -> tuple[str, float, str]:
    """Escolhe a unidade de maior score entre as que vencem o limiar e, com margem, o negativo."""
    aceitas = [
        u for u in unidades
        if u.score >= limiar and (margem is None or u.score - u.score_negativo >= margem)
    ]
    if aceitas:
        melhor = max(aceitas, key=lambda u: u.score)
        return melhor.classe, melhor.score, melhor.exemplo
    if not unidades:
        return "nenhuma", -1.0, ""
    melhor = max(unidades, key=lambda u: u.score)
    return "nenhuma", melhor.score, melhor.exemplo


def _calibrar_braco(
    ajuste: Sequence[CasoFala],
    unidades: Mapping[str, list[UnidadePontuada]],
    deg12: Mapping[str, tuple[str, str, str]],
    margens: Sequence[float | None],
    piso_inventou: float,
) -> dict[str, Any] | None:
    """Acha limiar e margem de maior cobertura entre os que respeitam o piso de inventou.

    A cobertura é a do degrau 3 sozinho, porque os degraus 1 e 2 já acertam quase todo o
    ajuste e deixariam cinco pedidos para calibrar. O piso é o do motor completo, porque é
    o que o dono recebe. Entre pontos empatados, vale o do meio do platô, e não a borda.
    """
    pedidos = [c for c in ajuste if c.esperado in _CLASSES_PEDIDO]
    negativos = [c for c in ajuste if c.esperado == "nenhuma"]
    melhor_chave: tuple[int, int, int] | None = None
    plato: list[tuple[float, float | None]] = []
    for margem in margens:
        for limiar in _PASSOS_LIMIAR:
            ouvidos = 0
            ouvidos_motor = 0
            for c in pedidos:
                acertou = _prever_degrau3(unidades[c.id], limiar, margem)[0] == c.esperado
                ouvidos += acertou
                classe12 = deg12[c.id][0]
                ouvidos_motor += (classe12 == c.esperado) if classe12 != "nenhuma" else acertou
            quietos = sum(
                1 for c in negativos
                if deg12[c.id][0] == "nenhuma"
                and _prever_degrau3(unidades[c.id], limiar, margem)[0] == "nenhuma"
            )
            if quietos / len(negativos) < piso_inventou:
                continue
            chave = (ouvidos, ouvidos_motor, quietos)
            if melhor_chave is None or chave > melhor_chave:
                melhor_chave, plato = chave, [(limiar, margem)]
            elif chave == melhor_chave:
                plato.append((limiar, margem))
    if melhor_chave is None:
        return None
    centro_l = statistics.mean(limiar for limiar, _ in plato)
    centro_m = statistics.mean(margem or 0.0 for _, margem in plato)
    limiar, margem = min(
        plato, key=lambda p: (abs(p[0] - centro_l) + abs((p[1] or 0.0) - centro_m), -p[0])
    )
    return {
        "limiar": limiar,
        "margem": margem,
        "contraste": margem is not None,
        "pontos_no_plato": len(plato),
        "ouvidos_degrau3": melhor_chave[0],
        "ouvidos_motor": melhor_chave[1],
        "n_pedidos": len(pedidos),
        "quietos_motor": melhor_chave[2],
        "n_negativos": len(negativos),
    }


def _metricas_predicoes(
    casos: Sequence[CasoFala],
    predicoes: Mapping[str, tuple[str, str, float, str]],
) -> dict[str, Any]:
    """Calcula acertos, erros e quebras por bloco sobre um conjunto de casos."""
    pedidos = [c for c in casos if c.esperado in _CLASSES_PEDIDO]
    negativos = [c for c in casos if c.esperado == "nenhuma"]

    c1_acertos = 0
    c3_sem_troca = 0
    for c in pedidos:
        pred, _deg, _sc, _ex = predicoes[c.id]
        if pred == c.esperado:
            c1_acertos += 1
            c3_sem_troca += 1
        elif pred == "nenhuma":
            c3_sem_troca += 1

    c2_acertos = sum(1 for c in negativos if predicoes[c.id][0] == "nenhuma")

    por_bloco: dict[str, dict[str, int]] = {}
    for c in casos:
        b = por_bloco.setdefault(c.bloco, {"acertos": 0, "total": 0})
        b["total"] += 1
        if predicoes[c.id][0] == c.esperado:
            b["acertos"] += 1

    neg_sub = [c for c in casos if c.negacao]
    neg_acertos = sum(1 for c in neg_sub if predicoes[c.id][0] == c.esperado)

    erros: list[dict[str, Any]] = []
    for c in casos:
        pred, deg, sc, ex = predicoes[c.id]
        if pred != c.esperado:
            if c.esperado in _CLASSES_PEDIDO and pred == "nenhuma":
                tipo_erro = "nao-ouviu"
            elif c.esperado == "nenhuma" and pred != "nenhuma":
                tipo_erro = "inventou"
            else:
                tipo_erro = "trocou"
            erros.append({
                "id": c.id,
                "bloco": c.bloco,
                "esperado": c.esperado,
                "previsto": pred,
                "tipo_erro": tipo_erro,
                "degrau": deg,
                "score": round(sc, 4),
                "exemplo_mais_proximo": ex,
                "fala": c.fala[:160],
            })

    return {
        "n_pedidos": len(pedidos),
        "n_negativos": len(negativos),
        "c1_acertos": c1_acertos,
        "c1_erros": len(pedidos) - c1_acertos,
        "c2_acertos": c2_acertos,
        "c2_erros": len(negativos) - c2_acertos,
        "c3_acertos": c3_sem_troca,
        "c3_erros": len(pedidos) - c3_sem_troca,
        "por_bloco": por_bloco,
        "negacoes": {"acertos": neg_acertos, "total": len(neg_sub)},
        "erros": erros,
    }


def _auc_roc(positivos: Sequence[float], negativos: Sequence[float]) -> float | None:
    if not positivos or not negativos:
        return None
    ganhos = 0.0
    total = len(positivos) * len(negativos)
    for p in positivos:
        for n in negativos:
            if p > n:
                ganhos += 1.0
            elif p == n:
                ganhos += 0.5
    return round(ganhos / total, 4)


def _fechar_criterios(
    slug: str,
    cortes: Mapping[str, CorteCriterio],
    metricas: Mapping[str, Any],
    versao_servico: str,
) -> dict[str, dict[str, Any]]:
    mapa = {
        "criterio_1": (metricas["c1_acertos"], metricas["c1_erros"]),
        "criterio_2": (metricas["c2_acertos"], metricas["c2_erros"]),
        "criterio_3": (metricas["c3_acertos"], metricas["c3_erros"]),
    }
    saida: dict[str, dict[str, Any]] = {}
    for nome, (acertos, erros) in mapa.items():
        corte = cortes[nome]
        total = acertos + erros
        quesito = QuesitoResolvido(
            chave=f"bateria:{slug}:{nome}",
            versao="1",
            forma="bateria",
            taxa_corte=corte.taxa_corte,
            margem=corte.margem,
            amostra_minima=corte.amostra_minima,
        )
        res_julg = ResultadoJulgamento(
            servico=_SERVICO_MOTOR,
            versao_servico=versao_servico,
            casos_total=total,
            casos_passaram=acertos,
            casos_falharam=erros,
        )
        veredito, constatacao, causa = fechar_bateria(quesito, res_julg)
        saida[nome] = {
            "acertos": acertos,
            "erros": erros,
            "medidos": total,
            "taxa": round(acertos / total, 4) if total else None,
            "taxa_corte": corte.taxa_corte,
            "margem": corte.margem,
            "amostra_minima": corte.amostra_minima,
            "resultado": veredito,
            "constatacao": constatacao,
            "causa": causa,
        }
    return saida


def _percentil(valores: Sequence[float], q: float) -> float | None:
    if not valores:
        return None
    ord_v = sorted(valores)
    pos = (len(ord_v) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return round(ord_v[lo], 2)
    return round(ord_v[lo] + (ord_v[hi] - ord_v[lo]) * (pos - lo), 2)


def _dir_fala(bateria_slug: str, base_dir: Path | None = None) -> Path:
    d = raiz_bateria(base_dir) / "fala" / bateria_slug
    d.mkdir(parents=True, exist_ok=True)
    return d


def executar_bateria_fala(
    *,
    fonte: str,
    embedder: str,
    rodada_id: str | None = None,
    variante: str = "",
    piso_inventou: float | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    definicao = carregar_bateria_fala(fonte)
    ajuste = [c for c in definicao.casos if c.fatia == "ajuste"]
    avaliacao = [c for c in definicao.casos if c.fatia == "avaliacao"]
    if not ajuste or not avaliacao:
        raise ErroEntrada("fatias-incompletas", "a bateria precisa de casos nas fatias 'ajuste' e 'avaliacao'")

    exemplos_flat: list[str] = []
    indices_por_classe: dict[str, list[int]] = {c: [] for c in _CLASSES_PEDIDO}
    for classe in _CLASSES_PEDIDO:
        for ex in definicao.exemplos_sentido[classe]:
            indices_por_classe[classe].append(len(exemplos_flat))
            exemplos_flat.append(ex)

    textos_unicos: list[str] = []
    indice_texto: dict[str, int] = {}

    def _registrar_texto(t: str) -> int:
        if t not in indice_texto:
            indice_texto[t] = len(textos_unicos)
            textos_unicos.append(t)
        return indice_texto[t]

    mapa_inteira: dict[str, list[int]] = {}
    mudados_pela_negacao: list[str] = []
    mapa_oracoes: dict[str, list[int]] = {}
    deg12_por_caso: dict[str, tuple[str, str, str]] = {}

    for caso in definicao.casos:
        limpo = limpar_fala(caso.fala)
        oracoes, _neg = dividir_oracoes_ativas(limpo)
        if oracoes != dividir_oracoes_ativas(limpo, ampliada=False)[0]:
            mudados_pela_negacao.append(caso.id)
        deg12_por_caso[caso.id] = _casar_degraus_1_2(oracoes, definicao.frases_literais, definicao.moldes)
        mapa_inteira[caso.id] = [_registrar_texto(limpo)] if limpo else []
        mapa_oracoes[caso.id] = [_registrar_texto(o) for o in oracoes]

    # Os negativos entram como colunas a mais da mesma matriz, depois dos exemplos de sentido.
    negativos_por_unidade: dict[str, list[tuple[int, str]]] = {"oracoes": [], "fala_inteira": []}
    for unidade, mapa_u in (("oracoes", mapa_oracoes), ("fala_inteira", mapa_inteira)):
        for caso in ajuste:
            if caso.esperado != "nenhuma":
                continue
            for ui in mapa_u[caso.id]:
                negativos_por_unidade[unidade].append((len(exemplos_flat), caso.id))
                exemplos_flat.append(textos_unicos[ui])

    bruto = _vetorizar_sombra(
        embedder,
        exemplos_flat,
        textos_unicos,
        variante=variante,
    )

    corte_inventou = definicao.cortes["criterio_2"]
    if piso_inventou is not None:
        piso_inventou_ef = round(float(piso_inventou), 4)
    elif corte_inventou.taxa_corte is not None:
        piso_inventou_ef = round(corte_inventou.taxa_corte + (corte_inventou.margem or 0.0), 4)
    else:
        piso_inventou_ef = 0.85
    piso_inventou = piso_inventou_ef
    bracos: list[dict[str, Any]] = []
    for nome_var, dados_var in bruto["variantes"].items():
        for unidade, mapa_u in (("oracoes", mapa_oracoes), ("fala_inteira", mapa_inteira)):
            for agregador in ("max", "top2"):
                unid_ajuste = _unidades_pontuadas(
                    ajuste, mapa_u, dados_var["similaridades"], indices_por_classe,
                    negativos_por_unidade[unidade], exemplos_flat, agregador,
                )
                for margens in (_PASSOS_MARGEM, (None,)):
                    braco = _calibrar_braco(ajuste, unid_ajuste, deg12_por_caso, margens, piso_inventou)
                    if braco is None:
                        continue
                    bracos.append({
                        "variante": nome_var,
                        "prefixo_fala": dados_var["prefixo_fala"],
                        "prefixo_exemplo": dados_var["prefixo_exemplo"],
                        "dimensao": dados_var["dimensao"],
                        "unidade": unidade,
                        "agregador": agregador,
                        **braco,
                    })
    if not bracos:
        raise ErroEntrada(
            "piso-inalcancavel",
            f"nenhum limiar no ajuste segura inventou em {piso_inventou}; os degraus 1 e 2 já passam do piso",
        )
    melhor_cfg = max(
        bracos,
        key=lambda b: (
            b["ouvidos_degrau3"], b["ouvidos_motor"], b["quietos_motor"], b["contraste"], b["pontos_no_plato"],
        ),
    )
    melhor_cfg = {**melhor_cfg, "piso_inventou": piso_inventou}

    mapa_sel = mapa_oracoes if melhor_cfg["unidade"] == "oracoes" else mapa_inteira
    unid_sel = _unidades_pontuadas(
        definicao.casos, mapa_sel, bruto["variantes"][melhor_cfg["variante"]]["similaridades"],
        indices_por_classe, negativos_por_unidade[melhor_cfg["unidade"]], exemplos_flat, melhor_cfg["agregador"],
    )

    preds_12: dict[str, tuple[str, str, float, str]] = {}
    preds_d3: dict[str, tuple[str, str, float, str]] = {}
    preds_3d: dict[str, tuple[str, str, float, str]] = {}
    for c in definicao.casos:
        c12, d12, tr12 = deg12_por_caso[c.id]
        pred, sc, ex = _prever_degrau3(unid_sel[c.id], melhor_cfg["limiar"], melhor_cfg["margem"])
        preds_12[c.id] = (c12, d12, 1.0 if c12 != "nenhuma" else 0.0, tr12)
        preds_d3[c.id] = (pred, "sentido", sc, ex)
        preds_3d[c.id] = (
            preds_12[c.id] if c12 != "nenhuma"
            else (pred, "sentido" if pred != "nenhuma" else "nenhum", sc, ex)
        )
    met_12 = _metricas_predicoes(avaliacao, preds_12)
    met_d3 = _metricas_predicoes(avaliacao, preds_d3)
    met_3d = _metricas_predicoes(avaliacao, preds_3d)
    melhor_cfg["erros_do_motor_no_ajuste"] = _metricas_predicoes(ajuste, preds_3d)["erros"]

    def _melhor(caso_id: str, com_contraste: bool) -> float:
        return max(
            (u.score - u.score_negativo if com_contraste else u.score for u in unid_sel[caso_id]),
            default=-1.0,
        )

    pedidos_av = [c.id for c in avaliacao if c.esperado in _CLASSES_PEDIDO]
    quietos_av = [c.id for c in avaliacao if c.esperado == "nenhuma"]
    enganosos_av = [c.id for c in avaliacao if c.bloco == "enganoso"]
    pos_scores = [_melhor(i, False) for i in pedidos_av]
    neg_scores = [_melhor(i, False) for i in quietos_av]
    eng_scores = [_melhor(i, False) for i in enganosos_av]
    pos_contraste = [_melhor(i, True) for i in pedidos_av]
    auc_geral = _auc_roc(pos_scores, neg_scores)
    auc_contra_enganoso = _auc_roc(pos_scores, eng_scores)

    versao_svc = f"{bruto['rotulo']}@{bruto.get('revisao') or 'sombra'}"
    criterios_12 = _fechar_criterios(definicao.slug, definicao.cortes, met_12, "degraus-1-2")
    criterios_d3 = _fechar_criterios(definicao.slug, definicao.cortes, met_d3, versao_svc)
    criterios_3d = _fechar_criterios(definicao.slug, definicao.cortes, met_3d, versao_svc)

    latencias = bruto.get("latencias_ms") or []
    ts_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    slug_mod = re.sub(r"[^a-zA-Z0-9._-]+", "-", bruto["rotulo"]).strip("-").lower()[:40] or "embedder"
    rid = _validar_id_rodada(rodada_id) if rodada_id else f"{ts_id}-{slug_mod}"

    relatorio: dict[str, Any] = {
        "bateria": definicao.slug,
        "rodada_id": rid,
        "executada_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "modo": "sombra",
        "embedder": {
            "modelo": bruto["modelo"],
            "rotulo": bruto["rotulo"],
            "revisao": bruto.get("revisao") or "",
            "device": bruto.get("device") or "",
            "dtype": bruto.get("dtype") or "",
            "dimensao": melhor_cfg["dimensao"],
            "carga_ms": bruto.get("carga_ms"),
            "latencia_p50_ms": _percentil(latencias, 0.50),
            "latencia_p95_ms": _percentil(latencias, 0.95),
            "latencia_media_ms": round(statistics.mean(latencias), 2) if latencias else None,
        },
        "vetores_sha256": bruto.get("vetores_sha256") or [],
        "calibracao_ajuste": melhor_cfg,
        "bracos_no_ajuste": bracos,
        "casos_mudados_pela_negacao_ampliada": mudados_pela_negacao,
        "diagnostico_separacao": {
            "auc_pedidos_vs_todos_negativos": auc_geral,
            "auc_pedidos_vs_enganosos": auc_contra_enganoso,
            "auc_contraste_vs_todos_negativos": _auc_roc(pos_contraste, [_melhor(i, True) for i in quietos_av]),
            "auc_contraste_vs_enganosos": _auc_roc(pos_contraste, [_melhor(i, True) for i in enganosos_av]),
            "score_medio_pedidos": round(statistics.mean(pos_scores), 4) if pos_scores else None,
            "score_medio_negativos": round(statistics.mean(neg_scores), 4) if neg_scores else None,
            "score_medio_enganosos": round(statistics.mean(eng_scores), 4) if eng_scores else None,
        },
        "avaliacao": {
            "degraus_1_2": {"criterios": criterios_12, "por_bloco": met_12["por_bloco"], "negacoes": met_12["negacoes"]},
            "degrau3_isolado": {
                "criterios": criterios_d3,
                "por_bloco": met_d3["por_bloco"],
                "negacoes": met_d3["negacoes"],
                "erros": met_d3["erros"],
            },
            "tres_degraus": {
                "criterios": criterios_3d,
                "por_bloco": met_3d["por_bloco"],
                "negacoes": met_3d["negacoes"],
                "erros": met_3d["erros"],
            },
        },
    }

    destino = _dir_fala(definicao.slug, base_dir) / f"{rid}.json"
    destino.write_text(json.dumps(relatorio, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    relatorio["arquivo"] = str(destino)
    return relatorio


def listar_placar_fala(*, fonte: str, base_dir: Path | None = None) -> dict[str, Any]:
    slug = fonte.split(":")[-1].strip() if ":" in fonte else Path(fonte).stem
    pasta = _dir_fala(slug, base_dir)
    rodadas: list[dict[str, Any]] = []
    for arq in sorted(pasta.glob("*.json")):
        try:
            rodadas.append(json.loads(arq.read_text(encoding="utf-8")))
        except ValueError:
            continue
    return {"bateria": slug, "rodadas": rodadas}


def formatar_relatorio_fala(rel: Mapping[str, Any]) -> str:
    emb = rel["embedder"]
    cal = rel["calibracao_ajuste"]
    sep = rel["diagnostico_separacao"]
    av = rel["avaliacao"]
    linhas = [
        f"bateria: {rel['bateria']} · rodada: {rel['rodada_id']} · modo: {rel['modo']}",
        f"embedder: {emb['modelo']} ({emb['rotulo']}) · device={emb['device']} · dtype={emb['dtype']} · dim={emb['dimensao']}",
        f"latencia por fala: p50={emb['latencia_p50_ms']} ms · p95={emb['latencia_p95_ms']} ms · media={emb['latencia_media_ms']} ms · carga={emb['carga_ms']} ms",
        f"calibracao (ajuste): variante={cal['variante']} · unidade={cal['unidade']} · agregador={cal['agregador']} · limiar={cal['limiar']} · margem={cal['margem']} · piso de inventou={cal['piso_inventou']}",
        f"  no ajuste: degrau 3 ouviu {cal['ouvidos_degrau3']}/{cal['n_pedidos']} · motor ouviu {cal['ouvidos_motor']}/{cal['n_pedidos']} · motor quieto {cal['quietos_motor']}/{cal['n_negativos']} · pontos no platô={cal['pontos_no_plato']}",
        f"separacao (avaliacao): AUC geral={sep['auc_pedidos_vs_todos_negativos']} · AUC vs enganosos={sep['auc_pedidos_vs_enganosos']} · media pos={sep['score_medio_pedidos']} · neg={sep['score_medio_negativos']} · eng={sep['score_medio_enganosos']}",
        f"separacao com contraste: AUC geral={sep['auc_contraste_vs_todos_negativos']} · AUC vs enganosos={sep['auc_contraste_vs_enganosos']}",
        "casos mudados pela negacao ampliada: " + (", ".join(rel["casos_mudados_pela_negacao_ampliada"]) or "nenhum"),
        "bracos no ajuste (variante/unidade/agregador · limiar · margem · ouviu no degrau 3 · ouviu no motor · quieto no motor):",
    ]
    for b in rel["bracos_no_ajuste"]:
        linhas.append(
            f"  {b['variante']}/{b['unidade']}/{b['agregador']} · {b['limiar']} · {b['margem']} · "
            f"{b['ouvidos_degrau3']}/{b['n_pedidos']} · {b['ouvidos_motor']}/{b['n_pedidos']} · {b['quietos_motor']}/{b['n_negativos']}"
        )
    linhas.append(f"erros do motor no ajuste ({len(cal['erros_do_motor_no_ajuste'])}):")
    for e in cal["erros_do_motor_no_ajuste"]:
        linhas.append(f"  - [{e['tipo_erro']}] {e['id']} (esp={e['esperado']}, prev={e['previsto']}, degrau={e['degrau']}, sc={e['score']})")
    for nome_modo, rot in (
        ("degraus_1_2", "linha de base (degraus 1+2, sem embedder)"),
        ("degrau3_isolado", "degrau 3 isolado (embedder puro)"),
        ("tres_degraus", "motor completo (degraus 1+2+3)"),
    ):
        bl = av[nome_modo]
        linhas.append(f"\n[{rot}]")
        for cn in ("criterio_1", "criterio_2", "criterio_3"):
            c = bl["criterios"][cn]
            linhas.append(
                f"  {cn}: {c['acertos']}/{c['medidos']} (taxa {c['taxa']}) -> {c['resultado']} ({c['constatacao']}) · {c['causa']}"
            )
        blocos_txt = " · ".join(f"{k}={v['acertos']}/{v['total']}" for k, v in sorted(bl["por_bloco"].items()))
        neg = bl["negacoes"]
        linhas.append(f"  por bloco: {blocos_txt} · negacoes={neg['acertos']}/{neg['total']}")
        erros = bl.get("erros") or []
        if erros:
            linhas.append(f"  erros ({len(erros)}, primeiros 12):")
            for e in erros[:12]:
                linhas.append(
                    f"    - [{e['tipo_erro']}] {e['id']} (esp={e['esperado']}, prev={e['previsto']}, sc={e['score']}, ex={e['exemplo_mais_proximo']!r}): {e['fala']}"
                )
    return "\n".join(linhas)


def formatar_comparativo_fala(dados: Mapping[str, Any]) -> str:
    rodadas = dados.get("rodadas") or []
    if not rodadas:
        return f"bateria: {dados['bateria']} · nenhuma rodada gravada"
    linhas = [
        f"bateria: {dados['bateria']} · {len(rodadas)} rodada(s)",
        "RODADA\tEMBEDDER\tMODO\tVARIANTE\tLIMIAR\tMARGEM\tP50_MS\tAUC_ENG\tD3_C1\tD3_C2\tD3_C3\t3D_C1\t3D_C2\t3D_C3",
    ]
    for r in rodadas:
        emb = r["embedder"]
        cal = r["calibracao_ajuste"]
        sep = r["diagnostico_separacao"]
        d3 = r["avaliacao"]["degrau3_isolado"]["criterios"]
        t3 = r["avaliacao"]["tres_degraus"]["criterios"]
        linhas.append(
            "\t".join([
                str(r["rodada_id"]),
                str(emb["rotulo"]),
                str(r["modo"]),
                str(cal["variante"]),
                str(cal["limiar"]),
                str(cal.get("margem", "-")),
                str(emb["latencia_p50_ms"]),
                str(sep["auc_pedidos_vs_enganosos"]),
                f"{d3['criterio_1']['acertos']}/{d3['criterio_1']['medidos']}({d3['criterio_1']['resultado']})",
                f"{d3['criterio_2']['acertos']}/{d3['criterio_2']['medidos']}({d3['criterio_2']['resultado']})",
                f"{d3['criterio_3']['acertos']}/{d3['criterio_3']['medidos']}({d3['criterio_3']['resultado']})",
                f"{t3['criterio_1']['acertos']}/{t3['criterio_1']['medidos']}({t3['criterio_1']['resultado']})",
                f"{t3['criterio_2']['acertos']}/{t3['criterio_2']['medidos']}({t3['criterio_2']['resultado']})",
                f"{t3['criterio_3']['acertos']}/{t3['criterio_3']['medidos']}({t3['criterio_3']['resultado']})",
            ])
        )
    return "\n".join(linhas)
