"""eixos — o que os quatro atos `infra medir <eixo>` têm em comum.

Módulo de apoio de bin/infra, fora do PATH e do golden record (como os sub-atos de bin/_infra/); quem o
usa é o ato de cada eixo (medir-rede, e os de RAM, VRAM e processamento que vêm depois), nunca o dono
direto. Três coisas moram aqui, porque servem a mais de um eixo:

  - o JSON do eixo: os campos de topo, o `schema_v` e a validação (R2). O ato monta o dicionário por
    `montar()`, que recusa o que a ficha da família `eixo_host` recusaria;
  - a frase, gerada do JSON por uma função só, `frase()` (R2): nenhum ato escreve a frase à mão;
  - a chave de serviço `<stack>/<serviço>` (R4), resolvida por dois caminhos: o contêiner pelo projeto do
    compose contra o compose registrado na stack, e a unit pelo registro unit→stack (`acervo stack
    resolver`). O que não resolve não tem chave e sai como desvio, nunca omitido:
    `fora_de_compose_e_unit` ou `unit_sem_stack`. Label, nome da unit, pid e linha de comando vão ao lado.

O teto se lê da máquina no instante da leitura e declara a fonte (R5); nenhum teto vem fixo no código.
Medida não reprova (R2): o valor nunca muda o código de saída. Só a fonte que não respondeu sai 5.

Contêiner → stack repete a regra de `stack_do_container` do conferir (bin/_release/conferir/conferir.py):
o conferir é um módulo de 3.400 linhas que mede o servido e não se importa daqui. A duplicação está
declarada no balde de débito técnico, e a cura é extrair a regra para uma lib.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
import fichas_operacionais  # noqa: E402
import topologia  # noqa: E402
from projecoes import ErroProjecao  # noqa: E402

SCHEMA_V = 1
EIXOS = ("rede", "ram", "vram", "cpu")
ESTADOS = ("lida", "nao_consegui_olhar")
UNIDADES = ("bytes", "ms", "contagem", "fracao", "threads")
DESVIOS = ("fora_de_compose_e_unit", "unit_sem_stack")
TUNEIS = ("ops", "recuperacao", "wiki")
FONTES_DE_MORTE = ("docker_events", "journal")

SAIDA_OK = 0
SAIDA_NAO_CONSEGUI_OLHAR = 5

PREFIXO_DA_FAMILIA = "platafirma-"
TIMEOUT_DO_REGISTRO_S = 20
TIMEOUT_DO_DRIVER_S = 15
TIMEOUT_DO_DOCKER_S = 15
SHA_DE_GIT_TAMANHO = 40
KIB = 1 << 10

_RE_CAUSA = re.compile(r"^[a-z][a-z0-9_]*$")
_RE_CARIMBO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
_RE_CHAVE = re.compile(r"^[^/\s]+/[^/\s]+$")
_RE_SHA = re.compile(rf"^[0-9a-f]{{{SHA_DE_GIT_TAMANHO}}}$")
_RE_CGROUP_CONTEINER = re.compile(r"docker-([0-9a-f]{64})\.scope")
_RE_CGROUP_UNIT = re.compile(r"([^/]+\.service)")
_RE_SEGREDO_NO_NOME = re.compile(
    r"secret|token|passw|senha|credential|api[-_]?key|private[-_]?key|authorization", re.IGNORECASE)
LIMITE_DA_LINHA_DE_COMANDO = 240
MASCARA = "***"

ACERVO = Path(__file__).resolve().parents[1] / "acervo"


class ErroDeLeitura(Exception):
    """A fonte não respondeu: vira `nao_consegui_olhar`, com a causa (slug) e a fonte, nunca zero."""

    def __init__(self, causa: str, fonte: str) -> None:
        super().__init__(f"{fonte}: {causa}")
        self.causa = causa
        self.fonte = fonte


# --- o JSON -----------------------------------------------------------------------------------

def carimbo(agora: datetime | None = None) -> str:
    """UTC com milissegundo, a forma de `ts` do evento de plataforma."""
    t = (agora or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def _e_numero(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _validar_topo(j: dict) -> list[str]:
    erros = []
    if j.get("schema_v") != SCHEMA_V:
        erros.append(f"schema_v deve ser {SCHEMA_V}")
    if j.get("eixo") not in EIXOS:
        erros.append(f"eixo fora de {EIXOS}")
    if not isinstance(j.get("instrumento"), str) or not j.get("instrumento"):
        erros.append("instrumento ausente")
    if not _RE_CARIMBO.match(str(j.get("carimbo", ""))):
        erros.append("carimbo fora de AAAA-MM-DDTHH:MM:SS.mmmZ")
    return erros


def _validar_estado(j: dict) -> list[str]:
    estado = j.get("estado_leitura")
    if estado not in ESTADOS:
        return [f"estado_leitura fora de {ESTADOS}"]
    erros = []
    if estado == "lida":
        if j.get("causa") is not None or j.get("fonte") is not None:
            erros.append("leitura lida não leva causa nem fonte")
        if j.get("valor") is None and j.get("eixo") != "rede":
            erros.append("leitura lida sem valor (só a rede guarda o número nos túneis)")
        return erros
    if not _RE_CAUSA.match(str(j.get("causa") or "")):
        erros.append("nao_consegui_olhar exige causa em slug")
    if not j.get("fonte"):
        erros.append("nao_consegui_olhar exige a fonte que não respondeu")
    if j.get("valor") is not None:
        erros.append("nao_consegui_olhar não leva valor: nunca zero")
    return erros


def _validar_numeros(j: dict) -> list[str]:
    erros = []
    valor, unidade = j.get("valor"), j.get("unidade")
    if (valor is None) != (unidade is None):
        erros.append("valor e unidade vão juntos")
    if valor is not None and not _e_numero(valor):
        erros.append("valor deve ser número")
    if unidade is not None and unidade not in UNIDADES:
        erros.append(f"unidade fora de {UNIDADES}")
    if (j.get("teto") is None) != (j.get("teto_fonte") is None):
        erros.append("teto e teto_fonte vão juntos")
    if j.get("teto") is not None and not _e_numero(j["teto"]):
        erros.append("teto deve ser número")
    if (j.get("limiar") is None) != (j.get("limiar_por") is None):
        erros.append("limiar e limiar_por vão juntos")
    if not _e_numero(j.get("janela")) or j["janela"] < 0:
        erros.append("janela deve ser número maior ou igual a zero (segundos)")
    return erros


def _validar_chaves(lista: object, campo: str) -> list[str]:
    """Cada item de `campo` (consumidores, mortes) é um serviço <stack>/<serviço> ou um desvio, nunca os dois."""
    if not isinstance(lista, list):
        return [f"{campo} deve ser lista"]
    erros = []
    for i, c in enumerate(lista):
        tem_servico, tem_desvio = c.get("servico") is not None, c.get("desvio") is not None
        if tem_servico == tem_desvio:
            erros.append(f"{campo}[{i}]: servico ou desvio, um dos dois e nunca os dois")
        elif tem_servico and not _RE_CHAVE.match(str(c["servico"])):
            erros.append(f"{campo}[{i}]: servico fora da forma <stack>/<serviço>")
        elif tem_desvio and c["desvio"] not in DESVIOS:
            erros.append(f"{campo}[{i}]: desvio fora de {DESVIOS}")
    return erros


def _validar_consumidores(j: dict) -> list[str]:
    return _validar_chaves(j.get("consumidores"), "consumidores")


def _validar_tuneis(j: dict) -> list[str]:
    tuneis = j.get("tuneis")
    if not isinstance(tuneis, list) or not tuneis:
        return ["rede exige tuneis"]
    erros = []
    for t in tuneis:
        nome = t.get("tunel")
        if nome not in TUNEIS:
            erros.append(f"tuneis: tunel {nome!r} fora de {TUNEIS}")
        if t.get("estado_leitura") not in ESTADOS:
            erros.append(f"tuneis[{nome}]: estado_leitura fora de {ESTADOS}")
        elif t["estado_leitura"] == "lida":
            if t.get("causa") is not None:
                erros.append(f"tuneis[{nome}]: túnel lido não leva causa")
        elif not _RE_CAUSA.match(str(t.get("causa") or "")):
            erros.append(f"tuneis[{nome}]: túnel não lido exige causa em slug")
    return erros


def _validar_ram(j: dict) -> list[str]:
    """R9: uso real (`valor`), cache que o kernel devolve e total da máquina em campos distintos, a pressão do
    kernel e as mortes por limite da janela, cada uma com a chave de serviço. Leitura que não leu não tem nada
    disso: os campos de número não existem, nunca valem zero."""
    if j.get("estado_leitura") != "lida":
        return []
    erros = []
    if j.get("unidade") != "bytes":
        erros.append("ram mede em bytes")
    if not _e_numero(j.get("cache_bytes")) or j["cache_bytes"] < 0:
        erros.append("ram exige cache_bytes, o cache que o kernel devolve, à parte do uso")
    if not _e_numero(j.get("total_bytes")) or j["total_bytes"] <= 0:
        erros.append("ram exige total_bytes, o total da máquina, à parte do uso")
    for campo in ("pressao_avg10", "pressao_avg60", "pressao_avg300"):
        if not _e_numero(j.get(campo)):
            erros.append(f"ram exige {campo}")
    erros += _validar_chaves(j.get("mortes"), "mortes")
    for i, m in enumerate(j.get("mortes") if isinstance(j.get("mortes"), list) else []):
        if not _RE_CARIMBO.match(str(m.get("ts", ""))):
            erros.append(f"mortes[{i}]: ts fora de AAAA-MM-DDTHH:MM:SS.mmmZ")
        if m.get("fonte") not in FONTES_DE_MORTE:
            erros.append(f"mortes[{i}]: fonte fora de {FONTES_DE_MORTE}")
    return erros


def _validar_vram(j: dict) -> list[str]:
    """R10: o total da placa é o `valor` em bytes, e o reservado e o SM de cada processo ficam em campos próprios; a
    soma dos processos nunca vai rotulada como total."""
    erros = [f"{k}: a soma dos processos não se rotula como total da placa (R10)"
             for k in j if k.startswith(("soma", "total"))]
    if j.get("estado_leitura") == "lida" and j.get("unidade") != "bytes":
        erros.append("vram lida mede em bytes")
    if j.get("estado_leitura") != "lida":
        return erros
    for i, c in enumerate(j.get("consumidores") or []):
        if not _e_numero(c.get("reservado_bytes")) or c["reservado_bytes"] < 0:
            erros.append(f"consumidores[{i}]: reservado_bytes deve ser número maior ou igual a zero")
        sm = c.get("sm_fracao", "ausente")
        if sm == "ausente" or (sm is not None and (not _e_numero(sm) or not 0 <= sm <= 1)):
            erros.append(f"consumidores[{i}]: sm_fracao deve ser número de 0 a 1, ou nulo sem amostra (nunca zero)")
    return erros


def _validar_cpu(j: dict) -> list[str]:
    """R11: a carga é em threads contra as threads da máquina, e cada consumidor traz as dele."""
    if j.get("estado_leitura") != "lida":
        return []
    erros = [] if j.get("unidade") == "threads" else ["cpu lida mede em threads"]
    if j.get("teto") is None:
        erros.append("cpu lida declara o teto (as threads da máquina)")
    for i, c in enumerate(j.get("consumidores") or []):
        if not _e_numero(c.get("valor")) or c["valor"] < 0 or c.get("unidade") != "threads":
            erros.append(f"consumidores[{i}]: valor deve ser número de threads maior ou igual a zero")
    return erros


def validar(j: dict) -> list[str]:
    """Os motivos pelos quais `j` não cumpre o schema da versão corrente; lista vazia quando cumpre."""
    erros = [*_validar_topo(j), *_validar_estado(j), *_validar_numeros(j), *_validar_consumidores(j)]
    if j.get("eixo") == "rede":
        erros += _validar_tuneis(j)
    elif j.get("eixo") == "ram":
        erros += _validar_ram(j)
    elif j.get("eixo") == "vram":
        erros += _validar_vram(j)
    elif j.get("eixo") == "cpu":
        erros += _validar_cpu(j)
    return erros


def montar(  # noqa: PLR0913 — são os campos de topo do JSON do eixo (R2); por nome, nunca por posição
    eixo: str, instrumento: str, *, agora: datetime | None = None, estado: str = "lida",
    causa: str | None = None, fonte: str | None = None, valor: float | None = None,
    unidade: str | None = None, teto: float | None = None, teto_fonte: str | None = None,
    janela: float = 0, consumidores: list[dict] | None = None, **extras: object,
) -> dict:
    """O JSON do eixo com os campos de topo comuns (R2). `limiar` e `limiar_por` saem vazios até a rotina
    de pactuar; `janela` zero é a leitura instantânea. Levanta ValueError se o resultado não cumpre o schema."""
    j = {
        "schema_v": SCHEMA_V, "eixo": eixo, "carimbo": carimbo(agora), "instrumento": instrumento,
        "estado_leitura": estado, "causa": causa, "fonte": fonte, "valor": valor, "unidade": unidade,
        "teto": teto, "teto_fonte": teto_fonte, "janela": janela,
        "consumidores": list(consumidores or []), "limiar": None, "limiar_por": None,
    }
    j.update(extras)
    erros = validar(j)
    if erros:
        raise ValueError("JSON do eixo fora do schema: " + "; ".join(erros))
    return j


def codigo_de_saida(j: dict) -> int:
    """5 só quando a fonte não respondeu; o valor lido, por alto que seja, sai 0 (R2, R3)."""
    return SAIDA_OK if j.get("estado_leitura") == "lida" else SAIDA_NAO_CONSEGUI_OLHAR


# --- a frase ----------------------------------------------------------------------------------

_NOME_DO_EIXO = {"rede": "Rede", "ram": "Memória", "vram": "VRAM", "cpu": "Processamento"}


def _num(v: float, casas: int = 1) -> str:
    texto = f"{v:.{casas}f}".rstrip("0").rstrip(".") if casas else f"{v:.0f}"
    return (texto or "0").replace(".", ",")


def _bytes(v: float) -> str:
    for limite, sufixo in ((1 << 30, "GiB"), (1 << 20, "MiB"), (KIB, "KiB")):
        if abs(v) >= limite:
            return f"{_num(v / limite)} {sufixo}"
    return f"{_num(v, 0)} B"


def formatar(valor: float | None, unidade: str | None) -> str:
    if valor is None:
        return "sem número"
    if unidade == "bytes":
        return _bytes(valor)
    if unidade == "ms":
        return f"{_num(valor)} ms"
    if unidade == "fracao":
        return f"{_num(valor * 100)}%"
    if unidade == "threads":
        return f"{_num(valor, 1)} thread{'' if valor == 1 else 's'}"
    return _num(valor)


def _hora(j: dict) -> str:
    return str(j.get("carimbo", ""))[11:19] + " UTC"


def _plural(n: float, singular: str, plural: str) -> str:
    return f"{_num(n, 0)} {singular if n == 1 else plural}"


def _medidas_do_consumidor(c: dict) -> str:
    """O que a frase diz de um consumidor além do nome: o reservado e o SM da VRAM, cada um por si, ou as threads do
    processamento. Sem soma: juntar os números é da camada analítica (R10)."""
    partes = []
    if c.get("reservado_bytes") is not None:
        partes.append(f"{_bytes(c['reservado_bytes'])} reservados")
    if "sm_fracao" in c:
        partes.append(f"SM {formatar(c['sm_fracao'], 'fracao')}" if c["sm_fracao"] is not None else "SM sem amostra")
    if c.get("unidade") == "threads" and c.get("valor") is not None:
        partes.append(f"{_num(c['valor'], 2)} threads")
    return f" ({', '.join(partes)})" if partes else ""


def _quem(c: dict) -> str:
    """Como a frase chama um consumidor: a chave, ou o desvio com o que o identifica, e as medidas dele."""
    return _nome_do_consumidor(c) + _medidas_do_consumidor(c)


def _nome_do_consumidor(c: dict) -> str:
    if c.get("servico"):
        return c["servico"]
    onde = c.get("unit") or c.get("conteiner") or c.get("executavel") or "processo"
    resto = f", pid {c['pid']}" if c.get("pid") else ""
    if c.get("processos", 1) > 1:
        resto += f", {c['processos']} processos no mesmo cgroup"
    comando = f", {c['linha_de_comando'][:80]}" if c.get("linha_de_comando") else ""
    return f"sem dono ({c['desvio']}: {onde}{resto}{comando})"


def _frase_do_tunel(t: dict) -> str:
    nome = t["tunel"]
    if t["estado_leitura"] != "lida":
        return f"{nome} não consegui olhar ({t['causa']})"
    partes = [f"{nome} com {_plural(t['conexoes_borda'], 'conexão', 'conexões')} na borda"
              if t.get("conexoes_borda") is not None else f"{nome} sem contagem de conexões"]
    if t.get("reconexoes_acumuladas") is not None:
        partes.append(f"{_plural(t['reconexoes_acumuladas'], 'reconexão', 'reconexões')} desde a partida")
    if t.get("latencia_externa_ms") is not None:
        porta = f"a porta leva {_num(t['latencia_externa_ms'])} ms por fora"
        if t.get("dur_ms_porta") is not None:
            porta += f" contra {_num(t['dur_ms_porta'])} ms que ela mesma registrou"
        partes.append(porta)
    if t.get("erros_transporte"):
        partes.append(f"{_plural(t['erros_transporte'], 'erro', 'erros')} de transporte")
    if t.get("erro_verbo"):
        partes.append(f"erro de verbo ({t['erro_verbo']})")
    if t.get("porta_nao_lida"):
        partes.append(f"porta não medida ({t['porta_nao_lida']})")
    return ", ".join(partes)


def _frase_do_valor(j: dict) -> str:
    texto = formatar(j.get("valor"), j.get("unidade"))
    if j.get("teto") is not None:
        texto += f" de {formatar(j['teto'], j.get('unidade'))} ({j['teto_fonte']})"
    if j.get("pressao_avg10") is not None:
        texto += (f"; pressão do kernel {_num(j['pressao_avg10'])}/{_num(j['pressao_avg60'])}/"
                  f"{_num(j['pressao_avg300'])}% em 10, 60 e 300 s")
    if j.get("sm_placa_fracao") is not None:
        texto += f"; SM da placa {formatar(j['sm_placa_fracao'], 'fracao')}"
    if j.get("carga_media_1") is not None:
        texto += (f"; carga média {_num(j['carga_media_1'], 2)}/{_num(j['carga_media_5'], 2)}/"
                  f"{_num(j['carga_media_15'], 2)} em 1, 5 e 15 min")
    return texto


def _duracao(segundos: float) -> str:
    if segundos and segundos % 3600 == 0:
        return f"{_num(segundos / 3600, 0)} h"
    if segundos and segundos % 60 == 0:
        return f"{_num(segundos / 60, 0)} min"
    return f"{_num(segundos, 0)} s"


def _frase_das_mortes(j: dict) -> str:
    """As mortes por limite da janela, cada uma com a chave de serviço e a hora; nenhuma é resposta, não ausência."""
    mortes = j.get("mortes") or []
    janela = _duracao(j.get("janela") or 0)
    if not mortes:
        texto = f"nenhuma morte por limite em {janela}"
    else:
        quem = ", ".join(f"{_quem(m)} às {str(m.get('ts', ''))[11:19]} UTC" for m in mortes)
        texto = f"{_plural(len(mortes), 'morte', 'mortes')} por limite em {janela}: {quem}"
    if j.get("oom_kill_slice") is not None:
        texto += f"; o slice da conta conta {_num(j['oom_kill_slice'], 0)} oom_kill desde a partida"
    return texto


def _frase_da_ram(j: dict) -> str:
    """R9: uso real, cache e total ditos à parte; o cache nunca entra na conta do uso."""
    texto = f"uso real {formatar(j.get('valor'), 'bytes')} de {formatar(j.get('total_bytes'), 'bytes')} ({j.get('teto_fonte')})"
    texto += f"; cache que o kernel devolve {_bytes(j['cache_bytes'])}, à parte"
    texto += (f"; pressão do kernel {_num(j['pressao_avg10'])}/{_num(j['pressao_avg60'])}/"
              f"{_num(j['pressao_avg300'])}% em 10, 60 e 300 s")
    return texto + "; " + _frase_das_mortes(j)


def frase(j: dict) -> str:
    """A frase do eixo, gerada do JSON. É a única: `infra medir <eixo>` imprime exatamente isto."""
    nome = _NOME_DO_EIXO.get(j.get("eixo"), str(j.get("eixo")))
    hora = _hora(j)
    tuneis = j.get("tuneis") or []
    if j.get("estado_leitura") != "lida":
        texto = f"{nome} às {hora}: não consegui olhar {j.get('fonte')} ({j.get('causa')})"
        if tuneis:
            texto += "; o que se leu: " + "; ".join(_frase_do_tunel(t) for t in tuneis)
        return texto + "."
    if j.get("eixo") == "rede":
        texto = f"{nome} às {hora}: " + "; ".join(_frase_do_tunel(t) for t in tuneis)
    elif j.get("eixo") == "ram":
        texto = f"{nome} às {hora}: {_frase_da_ram(j)}"
    else:
        texto = f"{nome} às {hora}: {_frase_do_valor(j)}"
    consumidores = j.get("consumidores") or []
    if consumidores:
        texto += "; consumidores: " + ", ".join(_quem(c) for c in consumidores)
    return texto + "."


# --- o teto, lido da máquina (R5) ---------------------------------------------------------------

def teto_ram(meminfo: str = "/proc/meminfo") -> tuple[int, str]:
    """(bytes, fonte) da memória total da máquina."""
    try:
        for linha in Path(meminfo).read_text(encoding="utf-8").splitlines():
            if linha.startswith("MemTotal:"):
                return int(linha.split()[1]) * KIB, f"{meminfo}:MemTotal"
    except (OSError, ValueError, IndexError):
        raise ErroDeLeitura("ilegivel", meminfo) from None
    raise ErroDeLeitura("memtotal_ausente", meminfo)


def teto_threads(cpuinfo: str = "/proc/cpuinfo") -> tuple[int, str]:
    """(threads, fonte) do processamento: uma linha `processor` por thread lógica."""
    try:
        n = sum(1 for linha in Path(cpuinfo).read_text(encoding="utf-8").splitlines() if linha.startswith("processor"))
    except OSError:
        raise ErroDeLeitura("ilegivel", cpuinfo) from None
    if n == 0:
        raise ErroDeLeitura("sem_processador", cpuinfo)
    return n, f"{cpuinfo}:processor"


def teto_vram(nvidia_smi: str = "nvidia-smi") -> tuple[int, str]:
    """(bytes, fonte) da memória da placa, pelo driver."""
    fonte = f"{nvidia_smi} --query-gpu=memory.total"
    try:
        p = subprocess.run([nvidia_smi, "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=TIMEOUT_DO_DRIVER_S, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ErroDeLeitura("driver_fora", fonte) from None
    if p.returncode != 0 or not p.stdout.strip():
        raise ErroDeLeitura("driver_fora", fonte)
    try:
        return int(float(p.stdout.splitlines()[0].strip())) * (1 << 20), fonte
    except ValueError:
        raise ErroDeLeitura("saida_ilegivel", fonte) from None


def pressao(arquivo: str = "/proc/pressure/cpu") -> dict:
    """A pressão do kernel (PSI) de um recurso: a linha `some`, médias de 10, 60 e 300 s, em percentual. Kernel sem
    PSI não tem o arquivo, e isso é fonte que não respondeu, nunca pressão zero."""
    try:
        linhas = Path(arquivo).read_text(encoding="utf-8").splitlines()
    except OSError:
        raise ErroDeLeitura("psi_ausente", arquivo) from None
    for linha in linhas:
        campos = linha.split()
        if not campos or campos[0] != "some":
            continue
        medias = dict(c.split("=", 1) for c in campos[1:] if "=" in c)
        try:
            return {f"pressao_avg{s}": float(medias[f"avg{s}"]) for s in (10, 60, 300)}
        except (KeyError, ValueError):
            break
    raise ErroDeLeitura("psi_ilegivel", arquivo)


# --- a chave de serviço (R4) ---------------------------------------------------------------------

_PESO_UNIT_EXATA = 3
_PESO_UNIT_PREFIXO = 2
_PESO_UNIT_INSTANCIA = 1


def _eh_acervo_customizado(acervo: str | Path | None) -> bool:
    return acervo is not None and Path(acervo).resolve() != ACERVO.resolve()


def _lista_texto(valor: Any) -> list[str]:
    if valor is None:
        return []
    if isinstance(valor, str):
        limpo = valor.strip()
        return [limpo] if limpo else []
    if isinstance(valor, list):
        return [str(item).strip() for item in valor if str(item).strip()]
    return []


def _extrair_stack_ficha(ficha: Mapping[str, Any], chave: str) -> str:
    ligs = ficha.get("ligacoes")
    if isinstance(ligs, Mapping):
        for bloco in (ligs.get("saida"), ligs):
            if not isinstance(bloco, Mapping):
                continue
            alvos = _lista_texto(bloco.get("faz-parte-de"))
            if alvos:
                return alvos[0].removeprefix("stack:")
    sem_prefixo = chave.removeprefix("servico:")
    if ":" in sem_prefixo:
        return sem_prefixo.split(":", 1)[0]
    if "/" in sem_prefixo:
        return sem_prefixo.split("/", 1)[0]
    return ""


def _extrair_units_ficha(ficha: Mapping[str, Any]) -> list[str]:
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
    for campo in ("unidade", "unidades", "unit", "units"):
        valores = _lista_texto(dados.get(campo))
        if valores:
            return sorted(set(valores))
        valores = _lista_texto(ficha.get(campo))
        if valores:
            return sorted(set(valores))
    return []


def _casa_unit(padrao: str, unit: str) -> tuple[int, int] | None:
    if padrao == unit:
        return (_PESO_UNIT_EXATA, len(padrao))
    if padrao.endswith("*") and unit.startswith(padrao[:-1]):
        return (_PESO_UNIT_PREFIXO, len(padrao) - 1)
    if "@." in padrao:
        prefixo, sufixo = padrao.split("@.", 1)
        if unit.startswith(f"{prefixo}@") and unit.endswith(f".{sufixo}"):
            return (_PESO_UNIT_INSTANCIA, len(prefixo))
    return None


def _carregar_regras_de_units() -> list[tuple[str, str]]:
    try:
        fichas = fichas_operacionais.fichas_do_lote(fichas_operacionais.CLASSE_SERVICO)
    except fichas_operacionais.LeitorIndisponivel:
        raise ErroDeLeitura("registro_de_stack_indisponivel", "leitor unico (servico)") from None
    regras: list[tuple[str, str]] = []
    for ficha in fichas:
        if not isinstance(ficha, Mapping):
            continue
        chave = str(ficha.get("chave") or ficha.get("slug") or "").strip()
        if not chave:
            continue
        stack_slug = _extrair_stack_ficha(ficha, chave)
        sem_prefixo = chave.removeprefix("servico:")
        servico_slug = sem_prefixo.split(":")[-1].split("/")[-1]
        chave_curta = f"{stack_slug}/{servico_slug}" if stack_slug else servico_slug
        if not _RE_CHAVE.match(chave_curta):
            continue
        for padrao in _extrair_units_ficha(ficha):
            regras.append((padrao, chave_curta))
    return regras


def carregar_topologia(acervo: str | Path | None = None, timeout: int = TIMEOUT_DO_REGISTRO_S) -> list[dict]:
    """A topologia de stacks: projeção `stacks.json` (política 0012), ou `acervo` quando injetado em teste."""
    if not _eh_acervo_customizado(acervo):
        try:
            return topologia.carregar_topologia_projecao()
        except (ErroProjecao, OSError):
            raise ErroDeLeitura("registro_de_stack_indisponivel", "projecao stacks.json") from None
    fonte = "acervo stack ver"
    try:
        p = subprocess.run([str(acervo or ACERVO), "stack", "ver", "--json"], capture_output=True, text=True,
                           timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ErroDeLeitura("registro_de_stack_indisponivel", fonte) from None
    if p.returncode != 0:
        raise ErroDeLeitura("registro_de_stack_indisponivel", fonte)
    try:
        topologia_lida = json.loads(p.stdout)
    except ValueError:
        raise ErroDeLeitura("registro_de_stack_ilegivel", fonte) from None
    if not isinstance(topologia_lida, list):
        raise ErroDeLeitura("registro_de_stack_ilegivel", fonte) from None
    return topologia_lida


_composes = topologia.composes_da_stack
stack_do_conteiner = topologia.stack_do_container


def chave_de_conteiner(nome: str, labels: dict, topologia: list[dict]) -> dict:
    """{"conteiner", "servico"} quando o projeto do compose do contêiner é de uma stack do registro; senão
    {"conteiner", "desvio": "fora_de_compose_e_unit"}. Compose que o registro não conhece conta como fora."""
    base = {"conteiner": nome}
    servico = labels.get("com.docker.compose.service")
    if not labels.get("com.docker.compose.project") or not servico:
        return {**base, "desvio": "fora_de_compose_e_unit"}
    stack = stack_do_conteiner(labels, topologia)
    if not stack:
        return {**base, "desvio": "fora_de_compose_e_unit"}
    return {**base, "servico": f"{stack}/{servico}"}


def inspecionar_conteiner(identificador: str, timeout: int = TIMEOUT_DO_DOCKER_S) -> tuple[str, dict]:
    """(nome, labels) do contêiner que o cgroup de um processo nomeou pelo id (`docker inspect`)."""
    fonte = f"docker inspect {identificador[:12]}"
    try:
        p = subprocess.run(["docker", "inspect", "--format", "{{.Name}}\t{{json .Config.Labels}}", identificador],
                           capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ErroDeLeitura("docker_fora", fonte) from None
    if p.returncode != 0:
        raise ErroDeLeitura("conteiner_fora", fonte)
    nome, _, bruto = p.stdout.strip().partition("\t")
    try:
        labels = json.loads(bruto or "{}")
    except ValueError:
        raise ErroDeLeitura("labels_ilegiveis", fonte) from None
    return nome.lstrip("/"), labels if isinstance(labels, dict) else {}


def resolvedor_do_registro(
    acervo: str | Path | None = None, timeout: int = TIMEOUT_DO_REGISTRO_S,
) -> Callable[[str], str | None]:
    """Função unit → chave (ou None, quando a unit não está no registro), via leitor único ou `acervo` injetado."""
    if not _eh_acervo_customizado(acervo):
        regras = _carregar_regras_de_units()

        def resolver_ficha(unit: str) -> str | None:
            melhor: tuple[tuple[int, int], str] | None = None
            for padrao, servico in regras:
                score = _casa_unit(padrao, unit)
                if score is not None and (melhor is None or score > melhor[0]):
                    melhor = (score, servico)
            return melhor[1] if melhor is not None else None

        return resolver_ficha

    fonte = "acervo stack resolver"

    def resolver(unit: str) -> str | None:
        try:
            p = subprocess.run([str(acervo or ACERVO), "stack", "resolver", unit], capture_output=True, text=True,
                               timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise ErroDeLeitura("registro_de_stack_indisponivel", fonte) from None
        if p.returncode == 0 and _RE_CHAVE.match(p.stdout.strip()):
            return p.stdout.strip()
        if p.returncode == 1 and "unit_sem_stack" in p.stderr:
            return None
        raise ErroDeLeitura("registro_de_stack_indisponivel", fonte)

    return resolver


def chave_de_unit(unit: str, resolver: Callable[[str], str | None]) -> dict:
    """{"unit", "servico"} pelo registro unit→stack; unit que ele não conhece sai {"unit", "desvio": "unit_sem_stack"}."""
    chave = resolver(unit)
    if chave:
        return {"unit": unit, "servico": chave}
    return {"unit": unit, "desvio": "unit_sem_stack"}


def linha_sem_segredo(linha: str, limite: int = LIMITE_DA_LINHA_DE_COMANDO) -> str:
    """A linha de comando que vai ao JSON e à frase: o valor de todo argumento cujo nome diz segredo sai mascarado
    (`--x-secret=v`, `--x-secret v`, `X_TOKEN=v`) e o texto é cortado em `limite` caracteres. É defesa de leitura, não
    garantia: argumento é conteúdo, e por isso a linha nunca vai a evento."""
    saida, mascarar_o_proximo = [], False
    for token in linha.split(" "):
        if mascarar_o_proximo and token and not token.startswith("-"):
            saida.append(MASCARA)
            mascarar_o_proximo = False
            continue
        mascarar_o_proximo = False
        nome, igual, _ = token.partition("=")
        if _RE_SEGREDO_NO_NOME.search(nome) and (igual or nome.startswith("-")):
            saida.append(f"{nome}={MASCARA}" if igual else nome)
            mascarar_o_proximo = not igual
        else:
            saida.append(token)
    texto = " ".join(saida)
    return texto if len(texto) <= limite else texto[:limite] + "…"


def resolver_pid(
    pid: int, *, proc: str | Path = "/proc", inspecionar: Callable[[str], tuple[str, dict]],
    resolver_unit: Callable[[str], str | None], topologia: list[dict],
) -> dict:
    """A chave de um processo pelo cgroup dele: contêiner de compose pelo projeto, unit pelo registro, ou o
    desvio `fora_de_compose_e_unit` quando não está em nenhum dos dois. `inspecionar(id)` devolve
    (nome, labels) do contêiner. Pid, executável e linha de comando vão ao lado, como forma de entrada."""
    raiz = Path(proc) / str(pid)
    lado = {"pid": pid}
    try:
        cgroup = (raiz / "cgroup").read_text(encoding="utf-8")
    except OSError:
        return {**lado, "desvio": "fora_de_compose_e_unit", "detalhe": "cgroup_ilegivel"}
    try:
        lado["executavel"] = (raiz / "comm").read_text(encoding="utf-8").strip()
        lado["linha_de_comando"] = linha_sem_segredo(
            (raiz / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip())
    except OSError:
        pass
    achado = _RE_CGROUP_CONTEINER.search(cgroup)
    if achado:
        try:
            nome, labels = inspecionar(achado.group(1))
        except ErroDeLeitura as e:
            if e.causa != "conteiner_fora":
                raise
            # o contêiner saiu entre o driver ou a amostra listarem o processo e a inspeção: o processo é que sumiu
            return {**lado, "desvio": "fora_de_compose_e_unit", "detalhe": "conteiner_sumiu"}
        return {**lado, **chave_de_conteiner(nome, labels, topologia)}
    units = [u for u in _RE_CGROUP_UNIT.findall(cgroup) if not u.startswith("user@")]
    if units:
        return {**lado, **chave_de_unit(units[-1], resolver_unit)}
    return {**lado, "desvio": "fora_de_compose_e_unit"}


def resolvedor_de_pid(proc: str | Path = "/proc", acervo: str | Path | None = None) -> Callable[[int], dict]:
    """Função pid → chave de serviço (ou desvio) para um ato que resolve vários processos numa leitura: o registro de
    stacks é lido uma vez e cada contêiner é inspecionado uma vez só, por mais processos que ele tenha."""
    topologia = carregar_topologia(acervo)
    resolver_unit = resolvedor_do_registro(acervo)
    conteineres: dict[str, tuple[str, dict]] = {}

    def inspecionar(identificador: str) -> tuple[str, dict]:
        if identificador not in conteineres:
            conteineres[identificador] = inspecionar_conteiner(identificador)
        return conteineres[identificador]

    def resolver(pid: int) -> dict:
        return resolver_pid(pid, proc=proc, inspecionar=inspecionar, resolver_unit=resolver_unit, topologia=topologia)

    return resolver


def imprimir_saida(j: dict, *, como_json: bool) -> int:
    """O que o ato escreve em stdout (o JSON, ou a frase gerada dele) e o código de saída (R2, R3)."""
    print(json.dumps(j, ensure_ascii=False, indent=2) if como_json else frase(j))
    return codigo_de_saida(j)
