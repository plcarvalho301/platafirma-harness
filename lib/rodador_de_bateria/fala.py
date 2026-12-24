"""Rodador de bateria para o motor da fala contra embedders (servido e em sombra).

Lê uma bateria declarada na casa (`bateria:<slug>`) ou em arquivo YAML, limpa cada fala
conforme as regras do motor da fala, calibra o limiar exclusivamente na fatia `ajuste`,
avalia na fatia `avaliacao` (linha de base 1+2, degrau 3 isolado e três degraus) e fecha
cada critério pelo `fechar_bateria`.

Suporta qualquer embedder:
- `--embedder servido`: chama POST /motor/embeds/textos do motor de busca servido;
- `--embedder <modelo>`: executa em sombra dentro do contêiner `motor-busca` usando o
  contrato em `motor_acervo.config.embedders` (ou defaults para candidatos novos), sem
  tocar no serviço nem no índice em produção.
"""
from __future__ import annotations

import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

import acervo_token
import fichas_operacionais
import motor_enderecos
import raizes
from verificador.emissao import fechar_bateria
from verificador.tipos import QuesitoResolvido, ResultadoJulgamento

from . import CorteCriterio, ErroDependencia, ErroEntrada
from .armazenamento import raiz_bateria, validar_id_rodada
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

# Script executado dentro do contêiner motor-busca para vetorização em sombra.
_SCRIPT_SOMBRA_EMBED = r"""
import json, math, sys, time
import torch
import torch.nn.functional as F
from sentence_transformers import SentenceTransformer
import transformers

payload = json.loads(sys.stdin.read())
modelo = payload["modelo"]
exemplos = payload["exemplos"]       # list[str]
textos = payload["textos"]           # list[str]
variante_forcada = payload.get("variante") or ""
medir_latencia_n = int(payload.get("medir_latencia_n") or 30)

cfg = None
try:
    from motor_acervo.config import embedders as reg_emb
    decl = reg_emb.declarados()
    if modelo in decl:
        cfg = decl[modelo]
    else:
        for nome, c in decl.items():
            if (c.get("rotulo") or "").lower() == modelo.lower() or nome.lower() == modelo.lower():
                modelo = nome
                cfg = c
                break
except Exception:
    cfg = None

if cfg is None:
    cfg = {
        "modelo": modelo,
        "rotulo": modelo.split("/")[-1],
        "revisao": "",
        "dtype": payload.get("dtype") or "bfloat16",
        "attn_implementation": "",
        "trust_remote_code": bool(payload.get("trust_remote_code", False)),
        "max_seq_length": 512,
        "instrucao_da_pergunta": payload.get("instrucao") or "",
        "prefixo_da_pergunta": payload.get("prefixo_fala") or "",
        "prefixo_do_trecho": payload.get("prefixo_exemplo") or "",
    }

dev = "cpu"
if torch.cuda.is_available():
    try:
        livre, _total = torch.cuda.mem_get_info()
        if livre >= 3_200_000_000:
            dev = "cuda"
    except Exception:
        dev = "cuda"

dt_nome = cfg.get("dtype") or "bfloat16"
dt = getattr(torch, dt_nome, torch.bfloat16) if dev == "cuda" else torch.float32
chave_dt = "dtype" if int(transformers.__version__.split(".")[0]) >= 5 else "torch_dtype"
kw = {chave_dt: dt}
if cfg.get("attn_implementation") and dev == "cuda":
    kw["attn_implementation"] = cfg["attn_implementation"]

t0 = time.perf_counter()
m = SentenceTransformer(
    modelo,
    device=dev,
    trust_remote_code=bool(cfg.get("trust_remote_code", False)),
    model_kwargs=kw,
)
m.max_seq_length = int(cfg.get("max_seq_length") or 512)
carga_ms = round((time.perf_counter() - t0) * 1000.0, 1)

instr = cfg.get("instrucao_da_pergunta") or ""
pref_q = f"Instruct: {instr}\nQuery: " if instr else (cfg.get("prefixo_da_pergunta") or "")
pref_p = cfg.get("prefixo_do_trecho") or ""

candidatas = [
    ("simetrico_limpo", "", ""),
]
if pref_p:
    candidatas.append(("simetrico_passagem", pref_p, pref_p))
if pref_q != pref_p:
    candidatas.append(("assimetrico_query_passagem", pref_q, pref_p))
if pref_q and pref_q != pref_p:
    candidatas.append(("simetrico_query", pref_q, pref_q))

# Deduplica variantes com o mesmo par (prefixo_fala, prefixo_exemplo)
vistas = set()
variantes = []
for nome_v, pf, pe in candidatas:
    if variante_forcada and nome_v != variante_forcada:
        continue
    if (pf, pe) in vistas:
        continue
    vistas.add((pf, pe))
    variantes.append((nome_v, pf, pe))
if not variantes:
    variantes = [("simetrico_limpo", "", "")]

def enc(lista, pref):
    return m.encode(
        [pref + t for t in lista],
        batch_size=32,
        prompt="",
        convert_to_tensor=True,
        normalize_embeddings=True,
        show_progress_bar=False,
    )

# Warmup e medição de latência por fala isolada (1 texto por chamada, como na abertura de turno)
_ = enc(exemplos[:4] or ["aquecimento"], variantes[0][1])
if dev == "cuda":
    torch.cuda.synchronize()
tempos = []
for t in textos[:medir_latencia_n]:
    ts = time.perf_counter()
    _ = enc([t], variantes[0][1])
    if dev == "cuda":
        torch.cuda.synchronize()
    tempos.append((time.perf_counter() - ts) * 1000.0)

resultados_var = {}
for nome_v, pf, pe in variantes:
    E = enc(exemplos, pe).float()
    T = enc(textos, pf).float()
    sims = (T @ E.T).cpu().tolist()
    resultados_var[nome_v] = {
        "prefixo_fala": pf,
        "prefixo_exemplo": pe,
        "dimensao": int(E.shape[1]),
        "similaridades": [[round(float(v), 5) for v in linha] for linha in sims],
    }

print(json.dumps({
    "modelo": modelo,
    "rotulo": cfg.get("rotulo") or modelo,
    "revisao": cfg.get("revisao") or "",
    "device": dev,
    "dtype": dt_nome if dev == "cuda" else "float32",
    "carga_ms": carga_ms,
    "latencias_ms": [round(x, 2) for x in tempos],
    "variantes": resultados_var,
}, ensure_ascii=False))
"""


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
class DefinicaoBateriaFala:
    slug: str
    origem: str
    cortes: dict[str, CorteCriterio]
    frases_literais: dict[str, tuple[str, ...]]
    moldes: dict[str, tuple[str, ...]]
    exemplos_sentido: dict[str, tuple[str, ...]]
    casos: tuple[CasoFala, ...]


def _normalizar(texto: str) -> str:
    sem_acento = "".join(
        ch for ch in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(ch) != "Mn"
    )
    return re.sub(r"\s+", " ", sem_acento).strip()


def limpar_fala(texto: str) -> str:
    """Remove prefixo de cadeira, colagens, código, trechos entre aspas e comandos CLI."""
    limpo = _RE_PREFIXO_CADEIRA.sub("", texto or "")
    limpo = _RE_CERCA_CODIGO.sub(" ", limpo)
    limpo = _RE_COLAGEM.sub(" ", limpo)
    limpo = _RE_ASPAS.sub(" ", limpo)
    limpo = _RE_COMANDO_CLI.sub(" ", limpo)
    return re.sub(r"\s+", " ", limpo).strip()


def dividir_oracoes_ativas(texto_limpo: str) -> tuple[list[str], int]:
    """Separa orações e descarta as que trazem negação explícita."""
    if not texto_limpo:
        return [], 0
    partes = [p.strip(" ,:-") for p in _RE_SEPARADOR_ORACAO.split(texto_limpo)]
    ativas: list[str] = []
    negadas = 0
    for parte in partes:
        if len(parte) < 4:
            continue
        if _RE_NEGACAO.search(parte):
            negadas += 1
            continue
        ativas.append(parte)
    return ativas, negadas


def _parsear_cortes(raw: Any) -> dict[str, CorteCriterio]:
    padrao = {
        "criterio_1": CorteCriterio("criterio_1", taxa_corte=0.840, margem=0.054, amostra_minima=47),
        "criterio_2": CorteCriterio("criterio_2", taxa_corte=0.783, margem=0.066, amostra_minima=53),
        "criterio_3": CorteCriterio("criterio_3", taxa_corte=0.915, margem=0.043, amostra_minima=47),
    }
    if not isinstance(raw, Mapping):
        return padrao
    cortes: dict[str, CorteCriterio] = {}
    for nome, cfg in raw.items():
        if not isinstance(cfg, Mapping):
            raise ErroEntrada("corte-mal-formado", f"corte {nome!r} deve ser objeto")
        cortes[str(nome)] = CorteCriterio(
            nome=str(nome),
            taxa_corte=float(cfg["taxa_corte"]),
            margem=float(cfg.get("margem") or 0.0),
            amostra_minima=int(cfg["amostra_minima"]),
        )
    return cortes or padrao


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
    cortes = _parsear_cortes(dados.get("cortes"))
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
    # Degrau 1: frase literal (a mais longa vence)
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

    # Degrau 2: moldes regex (o trecho casado mais longo vence)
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


def _post_embeds_servido(base_url: str, token: str, textos: list[str]) -> list[list[float]]:
    url = f"{base_url.rstrip('/')}/motor/embeds/textos"
    corpo = json.dumps({"textos": textos}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=corpo,
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detalhe = exc.read(400).decode("utf-8", "replace")
        raise ErroDependencia("embedder-http", f"POST {url} devolveu HTTP {exc.code}: {detalhe}") from None
    except urllib.error.URLError as exc:
        raise ErroDependencia("embedder-fora", f"POST {url} indisponível: {exc.reason}") from None
    vetores = dados.get("vetores")
    if not isinstance(vetores, list) or len(vetores) != len(textos):
        raise ErroDependencia("embedder-retorno", f"retorno inesperado de {url}")
    return vetores


def _cosseno_lote(vetores_a: list[list[float]], vetores_b: list[list[float]]) -> list[list[float]]:
    def _norm(v: list[float]) -> list[float]:
        n = math.sqrt(sum(x * x for x in v))
        return [x / n for x in v] if n > 0 else v

    na = [_norm(v) for v in vetores_a]
    nb = [_norm(v) for v in vetores_b]
    matriz: list[list[float]] = []
    for va in na:
        matriz.append([round(sum(x * y for x, y in zip(va, vb)), 5) for vb in nb])
    return matriz


def _vetorizar_servido(exemplos: list[str], textos: list[str], medir_latencia_n: int = 30) -> dict[str, Any]:
    base_url = os.environ.get("MOTOR_ACERVO_URL") or motor_enderecos.busca()
    tok = acervo_token.token()
    if not tok:
        raise ErroDependencia("token-ausente", "token do motor de busca não encontrado no armário")

    t_ini = time.perf_counter()
    vecs_ex = _post_embeds_servido(base_url, tok, exemplos)
    # Mede latência por turno individual nos primeiros N textos
    latencias: list[float] = []
    vecs_txt: list[list[float]] = []
    for idx, texto in enumerate(textos):
        if idx < medir_latencia_n:
            t0 = time.perf_counter()
            v = _post_embeds_servido(base_url, tok, [texto])[0]
            latencias.append(round((time.perf_counter() - t0) * 1000.0, 2))
            vecs_txt.append(v)
        else:
            break
    # O restante vai em lotes de 32 para rapidez
    resto = textos[len(vecs_txt):]
    for i in range(0, len(resto), 32):
        vecs_txt.extend(_post_embeds_servido(base_url, tok, resto[i:i + 32]))

    sims = _cosseno_lote(vecs_txt, vecs_ex)
    return {
        "modelo": "servido (motor-busca /motor/embeds/textos)",
        "rotulo": "servido",
        "revisao": "",
        "device": "servido",
        "dtype": "servido",
        "carga_ms": round((time.perf_counter() - t_ini) * 1000.0, 1),
        "latencias_ms": latencias,
        "variantes": {
            "servido_passagem": {
                "prefixo_fala": "(servido embed_passages)",
                "prefixo_exemplo": "(servido embed_passages)",
                "dimensao": len(vecs_ex[0]) if vecs_ex else 0,
                "similaridades": sims,
            }
        },
    }


def _conteiner_motor() -> str:
    try:
        ficha = fichas_operacionais.ler_ficha("motor:rag")
        if ficha:
            inst = fichas_operacionais.instancia_do_motor(ficha)
            c = str(inst.get("container") or "").strip()
            if c:
                return c
    except Exception:
        pass
    return "motor-busca"


def _vetorizar_sombra(
    modelo: str,
    exemplos: list[str],
    textos: list[str],
    *,
    variante: str = "",
    dtype: str = "",
    trust_remote_code: bool = False,
) -> dict[str, Any]:
    conteiner = _conteiner_motor()
    payload = {
        "modelo": modelo,
        "exemplos": exemplos,
        "textos": textos,
        "variante": variante,
        "dtype": dtype,
        "trust_remote_code": trust_remote_code,
        "medir_latencia_n": 30,
    }
    proc = subprocess.run(
        ["docker", "exec", "-i", "-e", "PYTHONPATH=/app", conteiner, "python", "-c", _SCRIPT_SOMBRA_EMBED],
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        timeout=540,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()[-500:]
        raise ErroDependencia(
            "sombra-falhou",
            f"vetorização em sombra em {conteiner} saiu {proc.returncode}: {err}",
        )
    linhas = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if not linhas:
        raise ErroDependencia("sombra-vazia", f"vetorização em sombra em {conteiner} devolveu saída vazia")
    try:
        return json.loads(linhas[-1])
    except ValueError as exc:
        raise ErroDependencia("sombra-json-invalido", f"saída inválida da sombra: {exc}") from exc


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


def _scores_por_caso(
    casos: Sequence[CasoFala],
    mapa_unidades: Mapping[str, list[int]],
    sims_matriz: Sequence[Sequence[float]],
    indices_por_classe: Mapping[str, list[int]],
    exemplos_flat: Sequence[str],
    agregador: str,
) -> dict[str, dict[str, tuple[float, str]]]:
    """Para cada caso, toma o melhor score de cada classe entre as unidades (fala inteira ou orações)."""
    saida: dict[str, dict[str, tuple[float, str]]] = {}
    for caso in casos:
        idxs_u = mapa_unidades[caso.id]
        if not idxs_u:
            saida[caso.id] = {c: (-1.0, "") for c in _CLASSES_PEDIDO}
            continue
        melhor: dict[str, tuple[float, str]] = {c: (-1.0, "") for c in _CLASSES_PEDIDO}
        for ui in idxs_u:
            sc = _pontuar_texto_por_classe(sims_matriz[ui], indices_por_classe, exemplos_flat, agregador)
            for c in _CLASSES_PEDIDO:
                if sc[c][0] > melhor[c][0]:
                    melhor[c] = sc[c]
        saida[caso.id] = melhor
    return saida


def _prever_degrau3(scores_caso: Mapping[str, tuple[float, str]], limiar: float) -> tuple[str, float, str]:
    p_sc, p_ex = scores_caso["pesquisa"]
    c_sc, c_ex = scores_caso["conferencia"]
    if p_sc >= c_sc:
        classe_top, sc_top, ex_top = "pesquisa", p_sc, p_ex
    else:
        classe_top, sc_top, ex_top = "conferencia", c_sc, c_ex
    if sc_top >= limiar:
        return classe_top, sc_top, ex_top
    return "nenhuma", sc_top, ex_top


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
            # Não ouviu, mas não trocou para a classe errada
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


def _fbeta_custo(m: Mapping[str, Any], beta: float = 2.0) -> tuple[float, float, float]:
    """Calcula F-beta (beta=2 dá peso maior a não deixar passar pedido) penalizando trocas."""
    tp = m["c1_acertos"]
    fn = m["c1_erros"]
    fp = m["c2_erros"]
    trocas = m["c3_erros"]
    b2 = beta * beta
    denom = (1.0 + b2) * tp + b2 * fn + fp + 2.0 * trocas
    fbeta = ((1.0 + b2) * tp / denom) if denom > 0 else 0.0
    rec = tp / m["n_pedidos"] if m["n_pedidos"] else 0.0
    esp = m["c2_acertos"] / m["n_negativos"] if m["n_negativos"] else 0.0
    return fbeta, rec, esp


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
    modo: str = "",
    rodada_id: str | None = None,
    variante: str = "",
    dtype: str = "",
    trust_remote_code: bool = False,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    definicao = carregar_bateria_fala(fonte)
    ajuste = [c for c in definicao.casos if c.fatia == "ajuste"]
    avaliacao = [c for c in definicao.casos if c.fatia == "avaliacao"]
    if not ajuste or not avaliacao:
        raise ErroEntrada("fatias-incompletas", "a bateria precisa de casos nas fatias 'ajuste' e 'avaliacao'")

    modo_efetivo = (modo or ("servido" if embedder.strip().lower() == "servido" else "sombra")).strip().lower()
    if modo_efetivo not in ("servido", "sombra"):
        raise ErroEntrada("modo-invalido", f"modo inválido {modo_efetivo!r} (use servido ou sombra)")

    # Monta a lista plana de exemplos de sentido e o índice por classe
    exemplos_flat: list[str] = []
    indices_por_classe: dict[str, list[int]] = {c: [] for c in _CLASSES_PEDIDO}
    for classe in _CLASSES_PEDIDO:
        for ex in definicao.exemplos_sentido[classe]:
            indices_por_classe[classe].append(len(exemplos_flat))
            exemplos_flat.append(ex)

    # Prepara textos limpos (fala inteira + orações ativas) e resultado dos degraus 1+2
    textos_unicos: list[str] = []
    indice_texto: dict[str, int] = {}

    def _registrar_texto(t: str) -> int:
        if t not in indice_texto:
            indice_texto[t] = len(textos_unicos)
            textos_unicos.append(t)
        return indice_texto[t]

    mapa_inteira: dict[str, list[int]] = {}
    mapa_oracoes: dict[str, list[int]] = {}
    deg12_por_caso: dict[str, tuple[str, str, str]] = {}

    for caso in definicao.casos:
        limpo = limpar_fala(caso.fala)
        oracoes, _neg = dividir_oracoes_ativas(limpo)
        deg12_por_caso[caso.id] = _casar_degraus_1_2(oracoes, definicao.frases_literais, definicao.moldes)
        mapa_inteira[caso.id] = [_registrar_texto(limpo)] if limpo else []
        mapa_oracoes[caso.id] = [_registrar_texto(o) for o in oracoes]

    # Vetoriza via servido ou sombra
    if modo_efetivo == "servido":
        bruto = _vetorizar_servido(exemplos_flat, textos_unicos)
    else:
        bruto = _vetorizar_sombra(
            embedder,
            exemplos_flat,
            textos_unicos,
            variante=variante,
            dtype=dtype,
            trust_remote_code=trust_remote_code,
        )

    # Calibração estritamente na fatia ajuste (varrendo variante, unidade, agregador e limiar)
    melhor_cfg: dict[str, Any] | None = None
    melhor_chave: tuple[float, float, float] = (-1.0, -1.0, -1.0)
    resumo_variantes_ajuste: list[dict[str, Any]] = []

    for nome_var, dados_var in bruto["variantes"].items():
        sims = dados_var["similaridades"]
        melhor_var_f2 = -1.0
        melhor_var_info: dict[str, Any] = {}
        for unidade, mapa_u in (("oracoes", mapa_oracoes), ("fala_inteira", mapa_inteira)):
            for agregador in ("max", "top2"):
                sc_ajuste = _scores_por_caso(ajuste, mapa_u, sims, indices_por_classe, exemplos_flat, agregador)
                for passo in range(30, 191):  # 0.150 a 0.950 passo 0.005
                    limiar = round(passo * 0.005, 3)
                    preds = {}
                    for c in ajuste:
                        pred, sc, ex = _prever_degrau3(sc_ajuste[c.id], limiar)
                        preds[c.id] = (pred, "sentido", sc, ex)
                    met = _metricas_predicoes(ajuste, preds)
                    f2, rec, esp = _fbeta_custo(met, beta=2.0)
                    chave = (round(f2, 6), round(rec, 6), round(esp, 6))
                    if f2 > melhor_var_f2:
                        melhor_var_f2 = f2
                        melhor_var_info = {
                            "variante": nome_var,
                            "unidade": unidade,
                            "agregador": agregador,
                            "limiar": limiar,
                            "f2_ajuste": round(f2, 4),
                            "recall_ajuste": round(rec, 4),
                            "especificidade_ajuste": round(esp, 4),
                        }
                    if chave > melhor_chave:
                        melhor_chave = chave
                        melhor_cfg = {
                            "variante": nome_var,
                            "prefixo_fala": dados_var["prefixo_fala"],
                            "prefixo_exemplo": dados_var["prefixo_exemplo"],
                            "dimensao": dados_var["dimensao"],
                            "unidade": unidade,
                            "agregador": agregador,
                            "limiar": limiar,
                            "f2_ajuste": round(f2, 4),
                            "metricas_ajuste": {
                                "c1_acertos": met["c1_acertos"],
                                "n_pedidos": met["n_pedidos"],
                                "c2_acertos": met["c2_acertos"],
                                "n_negativos": met["n_negativos"],
                                "c3_erros": met["c3_erros"],
                            },
                        }
        resumo_variantes_ajuste.append(melhor_var_info)

    assert melhor_cfg is not None
    sims_sel = bruto["variantes"][melhor_cfg["variante"]]["similaridades"]
    mapa_sel = mapa_oracoes if melhor_cfg["unidade"] == "oracoes" else mapa_inteira
    sc_eval = _scores_por_caso(
        avaliacao, mapa_sel, sims_sel, indices_por_classe, exemplos_flat, melhor_cfg["agregador"]
    )
    limiar_sel = melhor_cfg["limiar"]

    # 1) Linha de base: apenas degraus 1 + 2 (sem embedder)
    preds_12 = {
        c.id: (deg12_por_caso[c.id][0], deg12_por_caso[c.id][1], 1.0 if deg12_por_caso[c.id][0] != "nenhuma" else 0.0, deg12_por_caso[c.id][2])
        for c in avaliacao
    }
    met_12 = _metricas_predicoes(avaliacao, preds_12)

    # 2) Degrau 3 isolado (embedder puro)
    preds_d3 = {}
    for c in avaliacao:
        pred, sc, ex = _prever_degrau3(sc_eval[c.id], limiar_sel)
        preds_d3[c.id] = (pred, "sentido", sc, ex)
    met_d3 = _metricas_predicoes(avaliacao, preds_d3)

    # 3) Motor completo: degrau 1 -> degrau 2 -> degrau 3 (só quando 1+2 deu nenhuma)
    preds_3d = {}
    for c in avaliacao:
        c12, d12, tr12 = deg12_por_caso[c.id]
        if c12 != "nenhuma":
            preds_3d[c.id] = (c12, d12, 1.0, tr12)
        else:
            pred, sc, ex = _prever_degrau3(sc_eval[c.id], limiar_sel)
            preds_3d[c.id] = (pred, "sentido" if pred != "nenhuma" else "nenhum", sc, ex)
    met_3d = _metricas_predicoes(avaliacao, preds_3d)

    # Diagnóstico de separação na avaliação (sem vazar na decisão): AUC-ROC
    pos_scores = [max(sc_eval[c.id]["pesquisa"][0], sc_eval[c.id]["conferencia"][0]) for c in avaliacao if c.esperado in _CLASSES_PEDIDO]
    neg_scores = [max(sc_eval[c.id]["pesquisa"][0], sc_eval[c.id]["conferencia"][0]) for c in avaliacao if c.esperado == "nenhuma"]
    eng_scores = [max(sc_eval[c.id]["pesquisa"][0], sc_eval[c.id]["conferencia"][0]) for c in avaliacao if c.bloco == "enganoso"]
    auc_geral = _auc_roc(pos_scores, neg_scores)
    auc_contra_enganoso = _auc_roc(pos_scores, eng_scores)

    versao_svc = f"{bruto['rotulo']}@{bruto.get('revisao') or modo_efetivo}"
    criterios_12 = _fechar_criterios(definicao.slug, definicao.cortes, met_12, "degraus-1-2")
    criterios_d3 = _fechar_criterios(definicao.slug, definicao.cortes, met_d3, versao_svc)
    criterios_3d = _fechar_criterios(definicao.slug, definicao.cortes, met_3d, versao_svc)

    latencias = bruto.get("latencias_ms") or []
    ts_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    slug_mod = re.sub(r"[^a-zA-Z0-9._-]+", "-", bruto["rotulo"]).strip("-").lower()[:40] or "embedder"
    rid = validar_id_rodada(rodada_id) if rodada_id else f"{ts_id}-{slug_mod}"

    relatorio: dict[str, Any] = {
        "bateria": definicao.slug,
        "rodada_id": rid,
        "executada_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "modo": modo_efetivo,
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
        "calibracao_ajuste": melhor_cfg,
        "variantes_no_ajuste": resumo_variantes_ajuste,
        "diagnostico_separacao": {
            "auc_pedidos_vs_todos_negativos": auc_geral,
            "auc_pedidos_vs_enganosos": auc_contra_enganoso,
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
        f"calibracao (ajuste): variante={cal['variante']} · unidade={cal['unidade']} · agregador={cal['agregador']} · limiar={cal['limiar']} · F2={cal['f2_ajuste']}",
        f"separacao (avaliacao): AUC geral={sep['auc_pedidos_vs_todos_negativos']} · AUC vs enganosos={sep['auc_pedidos_vs_enganosos']} · media pos={sep['score_medio_pedidos']} · neg={sep['score_medio_negativos']} · eng={sep['score_medio_enganosos']}",
    ]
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
        "RODADA\tEMBEDDER\tMODO\tVARIANTE\tLIMIAR\tP50_MS\tAUC_ENG\tD3_C1\tD3_C2\tD3_C3\t3D_C1\t3D_C2\t3D_C3",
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
