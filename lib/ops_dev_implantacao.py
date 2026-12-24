"""Montagem, subida e derrubada da implantação de desenvolvimento de cada stack.

Deriva o projeto `<stack>-dev` a partir do JSON montado pelo Docker Compose sem
gravar segredo interpolado em disco, valida memória disponível e isolamento de
redes/volumes antes da subida, aguarda saúde dos serviços e gerencia a porta de
desenvolvimento em soquete Unix próprio para as famílias de host.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import errno
import fcntl
import hashlib
import importlib
import ipaddress
import json
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ops_dev_sonda_mcp import (
    OIDC_AUDIENCE_DEV,
    OIDC_CLIENTE_DEV,
    OIDC_ISSUER_DEV,
    ensaiar_mcp_porta_dev,
    gerar_credencial_oidc_dev,
    servidor_jwks_dev,
)
from ops_promocao_reservas import ReservaAtiva, abrir_reserva, travar_imagens

SAIDA_OK = 0
SAIDA_USO = 2
SAIDA_INDISPONIVEL = 3
SAIDA_NAO = 4
SAIDA_SEM_VEREDITO = 5

KIB = 1024
HTTP_OK = 200
MIN_PARTES_MEMINFO = 2
MIN_PARTES_BIND = 2
PARTES_BIND_COM_MODO = 3
MIN_PARTES_STATUS_HTTP = 2
TIMEOUT_COMPOSE_S = 180
TIMEOUT_BUILD_DEV_S = 600
TIMEOUT_DOCKER_CURTO_S = 30
TIMEOUT_SAUDE_PADRAO_S = 45.0
TIMEOUT_HOST_PADRAO_S = 25.0
TIMEOUT_IPAM_LOCK_PADRAO_S = 120.0
ESTABILIZACAO_SEM_HEALTH_S = 0.6
LIMITE_UNIX_SOCK = 100

# Faixa das redes da implantação de desenvolvimento. O pool padrão do Docker rootless deste host
# está esgotado pelas stacks de produção (all predefined address pools have been fully subnetted),
# e a casa já contorna isso declarando sub-rede própria (10.203.19.0/28 e 10.203.20.0/28 no core).
# A cópia -dev não pode herdar a sub-rede da produção, que colide, nem pedir ao pool, que não tem:
# cada rede que ela cria ganha um bloco livre desta faixa, conferido contra o que o Docker já usa.
FAIXA_REDES_DEV = ipaddress.ip_network("10.203.128.0/17")
PREFIXO_REDE_DEV = 26

UNIDADES_MEMORIA: dict[str, int] = {
    "": 1,
    "b": 1,
    "k": 1024,
    "kb": 1024,
    "kib": 1024,
    "m": 1024**2,
    "mb": 1024**2,
    "mib": 1024**2,
    "g": 1024**3,
    "gb": 1024**3,
    "gib": 1024**3,
    "t": 1024**4,
    "tb": 1024**4,
    "tib": 1024**4,
}

FAMILIAS_HOST = frozenset(
    {
        "platafirma-harness",
        "platafirma-porta",
        "platafirma-leitor-escritor",
        "platafirma-core",
    }
)
SLUGS_HOST_PARA_FAMILIA: dict[str, str] = {
    "harness": "platafirma-harness",
    "verbos": "platafirma-harness",
    "platafirma-harness": "platafirma-harness",
    "porta": "platafirma-porta",
    "platafirma-porta": "platafirma-porta",
    "leitor-escritor": "platafirma-leitor-escritor",
    "platafirma-leitor-escritor": "platafirma-leitor-escritor",
    "core": "platafirma-core",
    "platafirma-core": "platafirma-core",
}

_RE_MEM_VALOR = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]*)\s*$")
_RE_SEGREDO_LINHA = re.compile(
    r"([A-Za-z0-9_]*(?:SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|PRIVATE_?KEY|_KEY|COOKIE|CHAVE|SENHA|SEGREDO)[A-Za-z0-9_]*\s*[:=]\s*)(\S+)",
    re.IGNORECASE,
)
_PADROES_ENV_ESCRITA_EXTERNA = (
    "_ESCRITA_TOKEN",
    "_WRITE_TOKEN",
    "_WRITE_PASSWORD",
    "CONSOME_FILA",
    "QUEUE_CONSUMER",
)


class ErroImplantacaoDev(RuntimeError):
    """Falha classificada na preparação ou subida da implantação de desenvolvimento."""

    def __init__(self, codigo: str, mensagem: str, saida: int) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem
        self.saida = saida


@dataclass(frozen=True, slots=True)
class DeclaracaoDesenvolvimento:
    """Declaração extraída de `x-platafirma.desenvolvimento` da composição."""

    fora: frozenset[str]
    redes_leitura: frozenset[str]
    redes_fora: frozenset[str]


@dataclass(frozen=True, slots=True)
class ContextoComposeDev:
    """Parâmetros de execução da subida de contêineres em desenvolvimento."""

    stack: str
    sha: str
    instancia_dir: Path
    pontos_dir: Path
    arquivos_compose: tuple[Path, ...] = ()
    perfis_ativos: frozenset[str] = frozenset()
    manter: bool = False
    prazo_s: float | None = None


@dataclass(frozen=True, slots=True)
class ContextoHostDev:
    """Parâmetros de execução da subida de porta de host em desenvolvimento."""

    alvo: str
    sha: str
    release_raiz: Path
    instancia_dir: Path
    pontos_dir: Path
    env_dir: Path
    manter: bool = False
    prazo_s: float | None = None


@dataclass(frozen=True, slots=True)
class _MapaIsolamentoCompose:
    """Conjuntos derivados de redes e volumes para reescrita dos serviços."""

    stack: str
    projeto_orig: str
    instancia_prefixo: str
    decl: DeclaracaoDesenvolvimento
    nomes_mantidos: frozenset[str]
    redes_novas: dict[str, Any]
    redes_removidas: frozenset[str]
    redes_leitura_chaves: frozenset[str]
    redes_externas_proibidas: frozenset[str]
    volumes_externos: frozenset[str]
    imagens_pinadas: bool = False


def _emitir_linha(texto: str, *, erro: bool = False) -> None:
    fluxo = sys.stderr if erro else sys.stdout
    fluxo.write(f"{texto}\n")
    fluxo.flush()


def _dormir_com_recuo(passo_atual: float, teto_s: float = 1.0) -> float:
    jitter = random.SystemRandom().uniform(0.0, 0.05)
    time.sleep(min(passo_atual + jitter, teto_s))
    return min(passo_atual * 1.4, teto_s)


def _obter_modulo_yaml() -> Any:
    try:
        return importlib.import_module("yaml")
    except ModuleNotFoundError as exc:  # pragma: no cover
        py_venv = (
            Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
            / "venv"
            / "harness"
            / "bin"
            / "python"
        )
        with contextlib.suppress(OSError):
            if Path(sys.executable).resolve() != py_venv.resolve():
                os.execv(str(py_venv), [str(py_venv), *sys.argv])
        raise ErroImplantacaoDev(
            "pyyaml-ausente",
            "PyYAML indisponível para ler x-platafirma da composição",
            SAIDA_INDISPONIVEL,
        ) from exc


def mascarar_segredos(texto: str) -> str:
    """Oculta valores de variáveis cujo nome indica segredo antes de registrar log."""
    return _RE_SEGREDO_LINHA.sub(r"\1***", texto)


def parsear_bytes_memoria(valor: Any) -> int:
    """Converte limite de memória do Compose (inteiro ou string com sufixo) em bytes."""
    if valor is None or valor == "":
        return 0
    if isinstance(valor, (int, float)):
        return max(int(valor), 0)
    texto = str(valor).strip()
    if not texto:
        return 0
    casamento = _RE_MEM_VALOR.match(texto)
    if not casamento:
        raise ErroImplantacaoDev(
            "memoria-invalida",
            f"limite de memória inválido na composição: {texto!r}",
            SAIDA_SEM_VEREDITO,
        )
    fator = UNIDADES_MEMORIA.get(casamento.group(2).lower())
    if fator is None:
        raise ErroImplantacaoDev(
            "memoria-invalida",
            f"unidade de memória desconhecida na composição: {texto!r}",
            SAIDA_SEM_VEREDITO,
        )
    return int(float(casamento.group(1)) * fator)


def ler_memoria_disponivel_bytes(caminho_meminfo: Path | None = None) -> int:
    """Lê `MemAvailable` em bytes a partir de `INFRA_MEMINFO` ou `/proc/meminfo`."""
    alvo = caminho_meminfo or Path(os.environ.get("INFRA_MEMINFO", "/proc/meminfo"))
    try:
        linhas = alvo.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ErroImplantacaoDev(
            "meminfo-ilegivel",
            f"não consegui ler memória disponível em {alvo}: {exc}",
            SAIDA_SEM_VEREDITO,
        ) from exc
    for linha in linhas:
        partes = linha.split()
        if len(partes) >= MIN_PARTES_MEMINFO and partes[0] == "MemAvailable:" and partes[1].isdigit():
            return int(partes[1]) * KIB
    raise ErroImplantacaoDev(
        "memavailable-ausente",
        f"MemAvailable ausente em {alvo}",
        SAIDA_SEM_VEREDITO,
    )


def _carregar_yaml_obrigatorio(caminho: Path) -> Mapping[str, Any]:
    mod_yaml = _obter_modulo_yaml()
    try:
        conteudo = caminho.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ErroImplantacaoDev(
            "compose-yaml-invalido",
            f"falha ao abrir {caminho}: {exc}",
            SAIDA_INDISPONIVEL,
        ) from exc
    try:
        bruto = mod_yaml.safe_load(conteudo)
    except Exception as exc:
        raise ErroImplantacaoDev(
            "compose-yaml-invalido",
            f"falha ao interpretar YAML em {caminho}: {exc}",
            SAIDA_INDISPONIVEL,
        ) from exc
    return bruto if isinstance(bruto, Mapping) else {}


def _coletar_itens_lista(bloco: Mapping[str, Any], chaves: Sequence[str]) -> set[str]:
    acumulado: set[str] = set()
    for ch in chaves:
        itens = bloco.get(ch) or ()
        if isinstance(itens, Sequence) and not isinstance(itens, (str, bytes)):
            acumulado.update(str(x).strip() for x in itens if str(x).strip())
    return acumulado


def _acumular_bloco_doc(
    doc: Mapping[str, Any],
    fora: set[str],
    redes_leitura: set[str],
    redes_fora: set[str],
) -> bool:
    x_pf = doc.get("x-platafirma")
    if not isinstance(x_pf, Mapping) or "desenvolvimento" not in x_pf:
        return False
    bloco = x_pf.get("desenvolvimento")
    if bloco is False or bloco is None:
        return False
    if bloco is True:
        return True
    if not isinstance(bloco, Mapping):
        raise ErroImplantacaoDev(
            "declaracao-desenvolvimento-invalida",
            "x-platafirma.desenvolvimento precisa ser objeto ou booleano true",
            SAIDA_SEM_VEREDITO,
        )
    fora.update(_coletar_itens_lista(bloco, ("fora", "servicos_fora")))
    redes_leitura.update(_coletar_itens_lista(bloco, ("redes_leitura",)))
    redes_fora.update(_coletar_itens_lista(bloco, ("redes_fora",)))
    return True


def extrair_declaracao_desenvolvimento(
    compose_json: Mapping[str, Any],
    arquivos_compose: Sequence[Path],
) -> DeclaracaoDesenvolvimento:
    """Extrai `x-platafirma.desenvolvimento` dos arquivos YAML da stack e do JSON montado.

    Levanta `ErroImplantacaoDev` com saída 5 (`sem-declaracao-desenvolvimento`) quando
    nenhum arquivo da composição declara o bloco `x-platafirma.desenvolvimento`.
    """
    encontrado = False
    fora: set[str] = set()
    redes_leitura: set[str] = set()
    redes_fora: set[str] = set()

    for arq in arquivos_compose:
        with contextlib.suppress(FileNotFoundError):
            lido = _carregar_yaml_obrigatorio(arq)
            if _acumular_bloco_doc(lido, fora, redes_leitura, redes_fora):
                encontrado = True
    if isinstance(compose_json.get("x-platafirma"), Mapping) and _acumular_bloco_doc(
        compose_json, fora, redes_leitura, redes_fora
    ):
        encontrado = True

    if not encontrado:
        raise ErroImplantacaoDev(
            "sem-declaracao-desenvolvimento",
            "composição não declara x-platafirma.desenvolvimento; guarda sem veredito",
            SAIDA_SEM_VEREDITO,
        )
    return DeclaracaoDesenvolvimento(
        fora=frozenset(fora),
        redes_leitura=frozenset(redes_leitura),
        redes_fora=frozenset(redes_fora),
    )


def _eh_rede_de_encontro(
    chave: str,
    cfg_rede: Mapping[str, Any],
    decl: DeclaracaoDesenvolvimento,
) -> bool:
    nome_real = str(cfg_rede.get("name") or "").strip()
    if chave in decl.redes_fora or (nome_real and nome_real in decl.redes_fora):
        return True
    if chave == "borda" or chave.startswith(("borda-", "casca-")):
        return True
    return bool(nome_real.startswith("pf-borda"))


def _eh_rede_leitura(
    chave: str,
    cfg_rede: Mapping[str, Any],
    decl: DeclaracaoDesenvolvimento,
) -> bool:
    nome_real = str(cfg_rede.get("name") or "").strip()
    return chave in decl.redes_leitura or bool(nome_real and nome_real in decl.redes_leitura)


def _normalizar_pares_chave_valor(bruto: Any) -> dict[str, str]:
    if isinstance(bruto, Mapping):
        return {str(k): "" if v is None else str(v) for k, v in bruto.items()}
    if isinstance(bruto, Sequence) and not isinstance(bruto, (str, bytes)):
        saida: dict[str, str] = {}
        for item in bruto:
            texto = str(item)
            if "=" in texto:
                k, v = texto.split("=", 1)
                saida[k] = v
        return saida
    return {}


def _papel_leitura_valido(usuario: str) -> bool:
    return (
        "leitor" in usuario
        or "readonly" in usuario
        or "read_only" in usuario
        or usuario.endswith("_ro")
        or usuario == "ro"
    )


def _validar_banco_externo_somente_leitura(
    nome_servico: str,
    env: Mapping[str, str],
    servicos_internos: frozenset[str],
) -> None:
    pares_pg = (
        ("POSTGRES_HOST", "POSTGRES_USER"),
        ("PGHOST", "PGUSER"),
        ("DB_HOST", "DB_USER"),
    )
    hosts_locais = servicos_internos | {"127.0.0.1", "localhost"}
    for ch_host, ch_user in pares_pg:
        host = env.get(ch_host, "").strip()
        usuario = env.get(ch_user, "").strip().lower()
        if host and host not in hosts_locais and usuario and not _papel_leitura_valido(usuario):
            raise ErroImplantacaoDev(
                "escrita-em-outra-stack",
                (
                    f"serviço '{nome_servico}' declara {ch_user}='{usuario}' para banco externo '{host}' "
                    "(sem papel de leitura); troque para usuário leitor/*_ro ou coloque o serviço em "
                    "x-platafirma.desenvolvimento.fora no compose; corrija e rode o mesmo comando de novo"
                ),
                2,
            )


def _validar_servico_outra_stack(
    nome_servico: str,
    servico: Mapping[str, Any],
    *,
    usa_rede_leitura: bool,
    servicos_internos: frozenset[str],
) -> None:
    labels = _normalizar_pares_chave_valor(servico.get("labels"))
    acesso_decl = labels.get("pf.outra_stack", "").strip().lower()
    x_pf = servico.get("x-platafirma")
    papel_ext = str(x_pf.get("outra_stack") or "").strip().lower() if isinstance(x_pf, Mapping) else ""
    for marcador in (acesso_decl, papel_ext):
        if marcador in {"escrita", "fila"}:
            raise ErroImplantacaoDev(
                "escrita-em-outra-stack",
                (
                    f"serviço '{nome_servico}' declara pf.outra_stack='{marcador}' no compose; "
                    "liste o serviço em x-platafirma.desenvolvimento.fora ou remova a chave "
                    "no compose; corrija e rode o mesmo comando de novo"
                ),
                2,
            )

    if not usa_rede_leitura:
        return

    env = _normalizar_pares_chave_valor(servico.get("environment"))
    for chave, valor in env.items():
        if valor.strip() and any(pad in chave.upper() for pad in _PADROES_ENV_ESCRITA_EXTERNA):
            raise ErroImplantacaoDev(
                "escrita-em-outra-stack",
                (
                    f"serviço '{nome_servico}' declara a chave de ambiente '{chave}' (escrita/fila em outra stack); "
                    "remova a chave ou liste o serviço em x-platafirma.desenvolvimento.fora no compose; "
                    "corrija e rode o mesmo comando de novo"
                ),
                2,
            )
    _validar_banco_externo_somente_leitura(nome_servico, env, servicos_internos)


def _reescrever_porta(item: Any) -> dict[str, Any] | str:
    if isinstance(item, Mapping):
        alvo = item.get("target")
        if alvo is None:
            raise ErroImplantacaoDev(
                "porta-sem-alvo",
                f"entrada de porta sem target: {item!r}",
                SAIDA_SEM_VEREDITO,
            )
        nova: dict[str, Any] = {
            "target": int(alvo),
            "host_ip": "127.0.0.1",
            "protocol": str(item.get("protocol") or "tcp"),
        }
        if item.get("mode"):
            nova["mode"] = str(item["mode"])
        return nova
    texto = str(item).strip()
    proto = ""
    if "/" in texto:
        texto, proto = texto.rsplit("/", 1)
    alvo_str = texto.split(":")[-1]
    sufixo = f"/{proto}" if proto else ""
    return f"127.0.0.1::{alvo_str}{sufixo}"


def _servico_ativo_nos_perfis(servico: Mapping[str, Any], perfis_ativos: frozenset[str]) -> bool:
    perfis_srv = servico.get("profiles") or []
    if not perfis_srv:
        return True
    return bool(frozenset(str(p) for p in perfis_srv) & perfis_ativos)


def _memoria_de_um_servico(srv: Mapping[str, Any]) -> int:
    limite = parsear_bytes_memoria(srv.get("mem_limit")) if srv.get("mem_limit") is not None else 0
    deploy = srv.get("deploy")
    replicas = 1
    if isinstance(deploy, Mapping):
        lim_deploy = ((deploy.get("resources") or {}).get("limits") or {}).get("memory")
        if lim_deploy is not None:
            limite = max(limite, parsear_bytes_memoria(lim_deploy))
        if deploy.get("replicas") is not None:
            replicas = max(int(deploy["replicas"]), 1)
    elif srv.get("scale") is not None:
        replicas = max(int(srv["scale"]), 1)
    return limite * replicas


def calcular_memoria_total_bytes(
    compose_dev: Mapping[str, Any],
    perfis_ativos: frozenset[str] = frozenset(),
) -> int:
    """Soma os limites de memória declarados nos serviços ativos da composição reescrita."""
    servicos = compose_dev.get("services") or {}
    if not isinstance(servicos, Mapping):
        return 0
    return sum(
        _memoria_de_um_servico(srv)
        for srv in servicos.values()
        if isinstance(srv, Mapping) and _servico_ativo_nos_perfis(srv, perfis_ativos)
    )


def _reescrever_redes_topo(
    stack: str,
    redes_originais: Mapping[str, Any],
    decl: DeclaracaoDesenvolvimento,
) -> tuple[dict[str, Any], frozenset[str], frozenset[str], frozenset[str]]:
    projeto_dev = f"{stack}-dev"
    redes_novas: dict[str, Any] = {}
    redes_removidas: set[str] = set()
    redes_leitura_chaves: set[str] = set()
    redes_externas_proibidas: set[str] = set()

    for chave_rede, cfg_bruta in redes_originais.items():
        cfg_rede = dict(cfg_bruta) if isinstance(cfg_bruta, Mapping) else {}
        if _eh_rede_leitura(chave_rede, cfg_rede, decl):
            cfg_leitura: dict[str, Any] = {"external": True}
            if cfg_rede.get("name"):
                cfg_leitura["name"] = str(cfg_rede["name"])
            redes_novas[chave_rede] = cfg_leitura
            redes_leitura_chaves.add(chave_rede)
        elif _eh_rede_de_encontro(chave_rede, cfg_rede, decl):
            redes_removidas.add(chave_rede)
        elif bool(cfg_rede.get("external")):
            redes_removidas.add(chave_rede)
            redes_externas_proibidas.add(chave_rede)
        else:
            nome_antigo = str(cfg_rede.get("name") or "").strip()
            cfg_rede.pop("external", None)
            cfg_rede["name"] = f"{nome_antigo}-dev" if nome_antigo else f"{projeto_dev}-{chave_rede}"
            labels_rede = _normalizar_pares_chave_valor(cfg_rede.get("labels"))
            labels_rede.update({"pf.ambiente": "desenvolvimento", "pf.stack": stack})
            cfg_rede["labels"] = labels_rede
            redes_novas[chave_rede] = cfg_rede

    return (
        redes_novas,
        frozenset(redes_removidas),
        frozenset(redes_leitura_chaves),
        frozenset(redes_externas_proibidas),
    )


def _reescrever_volumes_topo(
    stack: str,
    volumes_originais: Mapping[str, Any],
) -> tuple[dict[str, Any], frozenset[str]]:
    projeto_dev = f"{stack}-dev"
    volumes_novos: dict[str, Any] = {}
    volumes_externos: set[str] = set()
    for chave_vol, cfg_vol_bruta in volumes_originais.items():
        cfg_vol = dict(cfg_vol_bruta) if isinstance(cfg_vol_bruta, Mapping) else {}
        if bool(cfg_vol.get("external")):
            volumes_externos.add(chave_vol)
            continue
        cfg_vol.pop("external", None)
        cfg_vol["name"] = f"{projeto_dev}-{chave_vol}"
        labels_vol = _normalizar_pares_chave_valor(cfg_vol.get("labels"))
        labels_vol.update({"pf.ambiente": "desenvolvimento", "pf.stack": stack})
        cfg_vol["labels"] = labels_vol
        volumes_novos[chave_vol] = cfg_vol
    return volumes_novos, frozenset(volumes_externos)


def _limpar_depends_on(srv: dict[str, Any], fora: frozenset[str]) -> None:
    deps = srv.get("depends_on")
    if isinstance(deps, Mapping):
        filtrado = {k: v for k, v in deps.items() if k not in fora}
        if filtrado:
            srv["depends_on"] = filtrado
        else:
            srv.pop("depends_on", None)
    elif isinstance(deps, Sequence) and not isinstance(deps, (str, bytes)):
        filtradas = [x for x in deps if str(x) not in fora]
        if filtradas:
            srv["depends_on"] = filtradas
        else:
            srv.pop("depends_on", None)


def _eh_caminho_sob_instancia(fonte: str, instancia_prefixo: str) -> bool:
    if not fonte:
        return False
    fonte_abs = str(Path(fonte).resolve())
    return fonte_abs == instancia_prefixo or fonte_abs.startswith(f"{instancia_prefixo}/")


def _volume_servico_permitido(
    vol: Any,
    volumes_externos: frozenset[str],
    instancia_prefixo: str,
) -> bool:
    if isinstance(vol, Mapping):
        tipo = str(vol.get("type") or "")
        fonte = str(vol.get("source") or "")
        if tipo == "volume" and fonte in volumes_externos:
            return False
        return not (
            tipo == "bind"
            and not bool(vol.get("read_only"))
            and _eh_caminho_sob_instancia(fonte, instancia_prefixo)
        )
    if isinstance(vol, str):
        partes = vol.split(":")
        if len(partes) >= MIN_PARTES_BIND:
            fonte_s = partes[0]
            modo = partes[2] if len(partes) >= PARTES_BIND_COM_MODO else ""
            eh_ro = "ro" in modo.split(",")
            if fonte_s in volumes_externos:
                return False
            if fonte_s.startswith("/") and not eh_ro and _eh_caminho_sob_instancia(fonte_s, instancia_prefixo):
                return False
    return True


def _reescrever_redes_do_servico(
    nome_srv: str,
    redes_srv: Any,
    mapa: _MapaIsolamentoCompose,
) -> tuple[dict[str, Any], bool, bool]:
    if isinstance(redes_srv, Mapping):
        nomes = list(redes_srv.keys())
    elif isinstance(redes_srv, Sequence) and not isinstance(redes_srv, (str, bytes)):
        nomes = [str(x) for x in redes_srv]
    else:
        nomes = []

    usa_leitura = False
    precisa_default = False
    redes_novas: dict[str, Any] = {}
    for ch_rede in nomes:
        if ch_rede in mapa.redes_externas_proibidas:
            raise ErroImplantacaoDev(
                "escrita-em-outra-stack",
                (
                    f"serviço '{nome_srv}' declara a rede externa '{ch_rede}' fora de redes_leitura; "
                    "retire a rede do serviço ou declare-a em x-platafirma.desenvolvimento.redes_leitura "
                    "no compose; corrija e rode o mesmo comando de novo"
                ),
                2,
            )
        if ch_rede in mapa.redes_removidas:
            continue
        if ch_rede in mapa.redes_leitura_chaves:
            usa_leitura = True
            redes_novas[ch_rede] = {}
            continue
        cfg_anexo = redes_srv.get(ch_rede) if isinstance(redes_srv, Mapping) else {}
        anexo = dict(cfg_anexo) if isinstance(cfg_anexo, Mapping) else {}
        anexo.pop("ipv4_address", None)
        anexo.pop("ipv6_address", None)
        redes_novas[ch_rede] = anexo
        if ch_rede == "default" and "default" not in mapa.redes_novas:
            precisa_default = True

    if not redes_novas:
        redes_novas["default"] = {}
        precisa_default = True
    return redes_novas, usa_leitura, precisa_default


def _reescrever_um_servico(
    nome_srv: str,
    srv_bruto: Mapping[str, Any],
    mapa: _MapaIsolamentoCompose,
) -> tuple[dict[str, Any], bool]:
    modo_rede = str(srv_bruto.get("network_mode") or "").strip()
    if modo_rede:
        raise ErroImplantacaoDev(
            "rede-host-proibida",
            (
                f"serviço '{nome_srv}' declara network_mode='{modo_rede}' no compose; "
                "remova network_mode para usar a rede isolada do ensaio -dev; "
                "corrija e rode o mesmo comando de novo"
            ),
            2,
        )

    srv = copy.deepcopy(dict(srv_bruto))
    srv.pop("container_name", None)
    srv.pop("x-platafirma", None)
    if "build" in srv:
        img_orig = str(srv.get("image") or "").strip()
        if not img_orig or not mapa.imagens_pinadas:
            srv["image"] = f"{mapa.stack}-dev-{nome_srv}"
        srv["pull_policy"] = "never"
        srv.pop("build", None)

    _limpar_depends_on(srv, mapa.decl.fora)
    if srv.get("ports"):
        srv["ports"] = [_reescrever_porta(p) for p in srv["ports"]]

    redes_srv, usa_leitura, precisa_default = _reescrever_redes_do_servico(
        nome_srv,
        srv.get("networks"),
        mapa,
    )
    srv["networks"] = redes_srv
    _validar_servico_outra_stack(
        nome_srv,
        srv_bruto,
        usa_rede_leitura=usa_leitura,
        servicos_internos=mapa.nomes_mantidos,
    )

    vols_filtrados = [
        v
        for v in (srv.get("volumes") or [])
        if _volume_servico_permitido(v, mapa.volumes_externos, mapa.instancia_prefixo)
    ]
    if vols_filtrados:
        srv["volumes"] = vols_filtrados
    else:
        srv.pop("volumes", None)

    labels_srv = _normalizar_pares_chave_valor(srv.get("labels"))
    labels_srv.update({"pf.ambiente": "desenvolvimento", "pf.stack": mapa.stack})
    srv["labels"] = labels_srv
    return srv, precisa_default


def reescrever_composicao_desenvolvimento(
    stack: str,
    compose_json: Mapping[str, Any],
    decl: DeclaracaoDesenvolvimento,
    *,
    instancia_dir: Path,
    sha: str = "",
) -> dict[str, Any]:
    """Reescreve o JSON interpolado da produção para a implantação isolada `<stack>-dev`."""
    projeto_orig = str(compose_json.get("name") or "").strip() or stack
    projeto_dev = f"{stack}-dev"
    doc: dict[str, Any] = copy.deepcopy(dict(compose_json))
    doc["name"] = projeto_dev
    doc.pop("x-platafirma", None)

    redes_orig = doc.get("networks") if isinstance(doc.get("networks"), Mapping) else {}
    redes_novas, redes_rem, redes_leit, redes_proib = _reescrever_redes_topo(stack, redes_orig, decl)
    vols_orig = doc.get("volumes") if isinstance(doc.get("volumes"), Mapping) else {}
    volumes_novos, volumes_ext = _reescrever_volumes_topo(stack, vols_orig)

    servicos_orig = doc.get("services") if isinstance(doc.get("services"), Mapping) else {}
    servicos_build = [
        s for s in servicos_orig.values() if isinstance(s, Mapping) and s.get("build")
    ]
    imagens_pinadas = bool(
        sha
        and servicos_build
        and all(str(s.get("image") or "").strip().endswith(f":{sha}") for s in servicos_build)
    )
    mapa = _MapaIsolamentoCompose(
        stack=stack,
        projeto_orig=projeto_orig,
        instancia_prefixo=str(instancia_dir.resolve()),
        decl=decl,
        nomes_mantidos=frozenset(k for k in servicos_orig if k not in decl.fora),
        redes_novas=redes_novas,
        redes_removidas=redes_rem,
        redes_leitura_chaves=redes_leit,
        redes_externas_proibidas=redes_proib,
        volumes_externos=volumes_ext,
        imagens_pinadas=imagens_pinadas,
    )

    servicos_novos: dict[str, Any] = {}
    precisa_rede_default = False
    for nome_srv, srv_bruto in servicos_orig.items():
        if nome_srv in decl.fora or not isinstance(srv_bruto, Mapping):
            continue
        srv_novo, pede_def = _reescrever_um_servico(nome_srv, srv_bruto, mapa)
        servicos_novos[nome_srv] = srv_novo
        precisa_rede_default = precisa_rede_default or pede_def

    if precisa_rede_default and "default" not in redes_novas:
        redes_novas["default"] = {
            "name": f"{projeto_dev}-default",
            "labels": {"pf.ambiente": "desenvolvimento", "pf.stack": stack},
        }

    doc["services"] = servicos_novos
    for chave_secao, conteudo in (("networks", redes_novas), ("volumes", volumes_novos)):
        if conteudo:
            doc[chave_secao] = conteudo
        else:
            doc.pop(chave_secao, None)
    return doc


def _arquivo_estado_dev(pontos_dir: Path, tipo: str, slug: str) -> Path:
    return pontos_dir / f".dev-{tipo}-{slug}.json"


def _gravar_estado_atomico(caminho: Path, dados: Mapping[str, Any]) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    tmp = caminho.with_name(f"{caminho.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(dict(dados), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, caminho)


def _gravar_estado_compose(
    caminho: Path,
    ctx: ContextoComposeDev,
    servicos: Sequence[str],
) -> None:
    _gravar_estado_atomico(
        caminho,
        {
            "tipo": "compose",
            "stack": ctx.stack,
            "projeto": f"{ctx.stack}-dev",
            "sha": ctx.sha,
            "manter": ctx.manter,
            "servicos": list(servicos),
        },
    )


def _listar_ids_docker_json(args_cmd: Sequence[str], campo_id: str) -> list[str]:
    res = subprocess.run(
        [*args_cmd, "--format", "{{json .}}"],
        text=True,
        capture_output=True,
        timeout=TIMEOUT_DOCKER_CURTO_S,
        check=False,
    )
    if res.returncode != 0:
        return []
    ids: list[str] = []
    for linha in res.stdout.splitlines():
        if not linha.strip():
            continue
        with contextlib.suppress(ValueError):
            obj = json.loads(linha)
            val = str(obj.get(campo_id) or "").strip()
            if val and val not in ids:
                ids.append(val)
    return ids


def derrubar_compose_dev(stack: str, *, pontos_dir: Path) -> int:
    """Derruba contêineres, redes e volumes efêmeros do projeto `<stack>-dev`."""
    projeto_dev = f"{stack}-dev"
    estado_arq = _arquivo_estado_dev(pontos_dir, "compose", stack)
    minimo = json.dumps({"name": projeto_dev, "services": {}})
    subprocess.run(
        ["docker", "compose", "-p", projeto_dev, "-f", "-", "down", "-v", "--remove-orphans"],
        input=minimo,
        text=True,
        capture_output=True,
        timeout=TIMEOUT_COMPOSE_S,
        check=False,
    )

    filtro_proj = f"label=com.docker.compose.project={projeto_dev}"
    cids = _listar_ids_docker_json(["docker", "ps", "-a", "--filter", filtro_proj], "ID")
    if cids:
        subprocess.run(
            ["docker", "rm", "-f", "-v", "--", *cids],
            capture_output=True,
            timeout=TIMEOUT_DOCKER_CURTO_S,
            check=False,
        )

    for subcmd in ("network", "volume"):
        ids = _listar_ids_docker_json(["docker", subcmd, "ls", "--filter", filtro_proj], "Name")
        ids_pf = _listar_ids_docker_json(
            [
                "docker",
                subcmd,
                "ls",
                "--filter",
                "label=pf.ambiente=desenvolvimento",
                "--filter",
                f"label=pf.stack={stack}",
            ],
            "Name",
        )
        todos = list(dict.fromkeys([*ids, *ids_pf]))
        if todos:
            subprocess.run(
                ["docker", subcmd, "rm", *todos],
                capture_output=True,
                timeout=TIMEOUT_DOCKER_CURTO_S,
                check=False,
            )

    estado_arq.unlink(missing_ok=True)
    return SAIDA_OK


def subredes_em_uso_docker() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """Sub-redes que as redes existentes do Docker já ocupam, lidas do IPAM de cada uma."""
    ids = _listar_ids_docker_json(["docker", "network", "ls"], "ID")
    if not ids:
        return []
    res = subprocess.run(
        ["docker", "network", "inspect", *ids],
        text=True,
        capture_output=True,
        timeout=TIMEOUT_DOCKER_CURTO_S,
        check=False,
    )
    if res.returncode != 0:
        return []
    try:
        redes = json.loads(res.stdout or "[]")
    except ValueError:
        return []
    em_uso: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for rede in redes if isinstance(redes, list) else []:
        ipam = rede.get("IPAM") if isinstance(rede, Mapping) else None
        for cfg in (ipam or {}).get("Config") or []:
            sub = str((cfg or {}).get("Subnet") or "").strip()
            if sub:
                with contextlib.suppress(ValueError):
                    em_uso.append(ipaddress.ip_network(sub, strict=False))
    return em_uso


def atribuir_subredes_dev(
    compose_dev: dict[str, Any],
    em_uso: Sequence[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> dict[str, str]:
    """Dá a cada rede que o projeto -dev cria um bloco livre de FAIXA_REDES_DEV.

    A rede externa (a de leitura) não nasce aqui e fica como está. A sub-rede herdada da
    produção sai, porque colidiria com a rede servida. Devolve rede → sub-rede escolhida.
    """
    redes = compose_dev.get("networks")
    if not isinstance(redes, dict) or not redes:
        return {}
    ocupadas = list(em_uso)
    livres = (
        bloco
        for bloco in FAIXA_REDES_DEV.subnets(new_prefix=PREFIXO_REDE_DEV)
        if not any(bloco.overlaps(o) for o in ocupadas if o.version == bloco.version)
    )
    escolhidas: dict[str, str] = {}
    for chave, cfg_bruta in redes.items():
        cfg = dict(cfg_bruta) if isinstance(cfg_bruta, Mapping) else {}
        if bool(cfg.get("external")):
            continue
        bloco = next(livres, None)
        if bloco is None:
            raise ErroImplantacaoDev(
                "sem-subrede-livre",
                (
                    f"nenhum bloco /{PREFIXO_REDE_DEV} livre em {FAIXA_REDES_DEV} para a rede '{chave}' "
                    "da implantação de desenvolvimento; derrube implantações -dev esquecidas "
                    "(ops derrubar <stack> --desenvolvimento) e rode o mesmo comando de novo"
                ),
                SAIDA_SEM_VEREDITO,
            )
        ipam = dict(cfg.get("ipam")) if isinstance(cfg.get("ipam"), Mapping) else {}
        ipam["config"] = [{"subnet": str(bloco)}]
        cfg["ipam"] = ipam
        redes[chave] = cfg
        ocupadas.append(bloco)
        escolhidas[chave] = str(bloco)
    return escolhidas


def _inspecionar_por_servico(projeto_dev: str) -> dict[str, dict[str, Any]]:
    filtro = f"label=com.docker.compose.project={projeto_dev}"
    cids = _listar_ids_docker_json(["docker", "ps", "-a", "--filter", filtro], "ID")
    if not cids:
        return {}
    insp = subprocess.run(
        ["docker", "inspect", *cids],
        text=True,
        capture_output=True,
        timeout=TIMEOUT_DOCKER_CURTO_S,
        check=False,
    )
    if insp.returncode != 0:
        return {}
    por_servico: dict[str, dict[str, Any]] = {}
    for cont in json.loads(insp.stdout or "[]"):
        lbls = (cont.get("Config") or {}).get("Labels") or {}
        srv = str(lbls.get("com.docker.compose.service") or "")
        if srv:
            por_servico[srv] = cont
    return por_servico


def _todos_servicos_prontos(
    projeto_dev: str,
    por_servico: Mapping[str, Mapping[str, Any]],
    servicos_esperados: Sequence[str],
) -> tuple[bool, bool]:
    """Devolve `(prontos, possui_healthcheck)` ou levanta `ErroImplantacaoDev` em falha terminal."""
    possui_health = False
    for srv in servicos_esperados:
        cont = por_servico.get(srv)
        if cont is None:
            return False, False
        estado = cont.get("State") or {}
        status = str(estado.get("Status") or "")
        saude = str((estado.get("Health") or {}).get("Status") or "")
        if saude:
            possui_health = True
        if status in {"exited", "dead", "restarting"}:
            raise ErroImplantacaoDev(
                "servico-nao-ficou-de-pe",
                f"serviço '{srv}' em {projeto_dev} ficou '{status}' (exit={estado.get('ExitCode')})",
                SAIDA_NAO,
            )
        if saude == "unhealthy":
            raise ErroImplantacaoDev(
                "servico-nao-ficou-de-pe",
                f"serviço '{srv}' em {projeto_dev} reprovou no teste de saúde (unhealthy)",
                SAIDA_NAO,
            )
        if status != "running" or (saude and saude != "healthy"):
            return False, possui_health
    return True, possui_health


def _aguardar_saude_projeto(
    projeto_dev: str,
    servicos_esperados: Sequence[str],
    *,
    prazo_s: float,
) -> None:
    if not servicos_esperados:
        return
    limite = time.monotonic() + prazo_s
    estabilizado_desde: float | None = None
    passo = 0.25

    while time.monotonic() < limite:
        por_servico = _inspecionar_por_servico(projeto_dev)
        prontos, possui_health = _todos_servicos_prontos(projeto_dev, por_servico, servicos_esperados)
        if prontos:
            if possui_health:
                return
            agora = time.monotonic()
            if estabilizado_desde is None:
                estabilizado_desde = agora
            elif agora - estabilizado_desde >= ESTABILIZACAO_SEM_HEALTH_S:
                return
        else:
            estabilizado_desde = None
        passo = _dormir_com_recuo(passo, 1.0)

    raise ErroImplantacaoDev(
        "servico-nao-ficou-de-pe",
        f"prazo esgotado ({prazo_s:g}s) aguardando serviços saudáveis em {projeto_dev}",
        SAIDA_NAO,
    )


def _ler_prazo_ipam_lock_s(prazo_s: float | None = None) -> float:
    if prazo_s is not None:
        return max(float(prazo_s), 0.0)
    bruto = os.environ.get("PF_DEV_IPAM_LOCK_S", "").strip()
    if not bruto:
        return TIMEOUT_IPAM_LOCK_PADRAO_S
    try:
        return max(float(bruto), 0.0)
    except ValueError:
        return TIMEOUT_IPAM_LOCK_PADRAO_S


@contextlib.contextmanager
def _travar_ipam_dev(pontos_dir: Path, *, prazo_s: float | None = None) -> Iterator[None]:
    """Serializa alocação de sub-rede /26 e `docker compose up` sob `.dev-ipam.lock` (lock folha)."""
    prazo = _ler_prazo_ipam_lock_s(prazo_s)
    pontos_dir.mkdir(parents=True, exist_ok=True)
    lock_arq = pontos_dir / ".dev-ipam.lock"
    fd = os.open(lock_arq, os.O_CREAT | os.O_RDWR, 0o644)
    limite = time.monotonic() + prazo
    passo = 0.05
    travado = False
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                travado = True
                break
            except OSError as exc:
                if exc.errno not in {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES}:
                    raise
                restante = limite - time.monotonic()
                if restante <= 0:
                    raise ErroImplantacaoDev(
                        "ipam-ocupado",
                        (
                            f"lock .dev-ipam.lock ocupado há mais de {prazo:g}s em {lock_arq}; "
                            "aguarde a subida de desenvolvimento em curso e tente novamente"
                        ),
                        SAIDA_SEM_VEREDITO,
                    ) from exc
                time.sleep(min(passo, restante))
                passo = min(passo * 1.4, 0.5)
        yield
    finally:
        if travado:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)


def _imagem_local_existe(imagem: str) -> bool:
    """Verifica se a imagem já está presente no daemon Docker local."""
    res = subprocess.run(
        ["docker", "image", "inspect", imagem],
        capture_output=True,
        text=True,
        timeout=TIMEOUT_DOCKER_CURTO_S,
        check=False,
    )
    return res.returncode == 0


def _garantir_imagens_locais_dev(
    projeto_dev: str,
    compose_json: Mapping[str, Any],
    compose_dev: Mapping[str, Any],
    servicos_ativos: Sequence[str],
) -> None:
    """Constrói localmente imagens de serviços `build:` ainda ausentes no daemon."""
    servs_orig = compose_json.get("services")
    servs_dev = compose_dev.get("services")
    if not isinstance(servs_orig, Mapping) or not isinstance(servs_dev, Mapping):
        return

    faltantes: dict[str, dict[str, Any]] = {}
    imagens_vistas: set[str] = set()
    for nome in servicos_ativos:
        orig = servs_orig.get(nome)
        dev_srv = servs_dev.get(nome)
        if not isinstance(orig, Mapping) or not isinstance(dev_srv, Mapping):
            continue
        build_spec = orig.get("build")
        img_alvo = str(dev_srv.get("image") or "").strip()
        if not build_spec or not img_alvo or img_alvo in imagens_vistas:
            continue
        imagens_vistas.add(img_alvo)
        if not _imagem_local_existe(img_alvo):
            faltantes[nome] = {
                "image": img_alvo,
                "build": copy.deepcopy(build_spec),
            }

    if not faltantes:
        return

    doc_build = {"name": projeto_dev, "services": faltantes}
    res = subprocess.run(
        ["docker", "compose", "-p", projeto_dev, "-f", "-", "build"],
        input=json.dumps(doc_build, ensure_ascii=False),
        text=True,
        capture_output=True,
        timeout=TIMEOUT_BUILD_DEV_S,
        check=False,
    )
    if res.returncode != 0:
        bruto = mascarar_segredos((res.stderr or res.stdout or "").strip())
        detalhe = " | ".join(ln.strip() for ln in bruto.splitlines() if ln.strip())
        raise ErroImplantacaoDev(
            "imagem-dev-falhou",
            f"docker compose build de {projeto_dev} falhou (saiu {res.returncode}): {detalhe}",
            SAIDA_NAO,
        )


def _reservar_imagens_dev(
    ctx: ContextoComposeDev,
    compose_dev: Mapping[str, Any],
    servicos_ativos: Sequence[str],
) -> ReservaAtiva:
    """Reserva as imagens da subida, para a limpeza de outra promoção não as apagar antes do contêiner."""
    servicos = compose_dev.get("services") or {}
    imagens: list[str] = []
    for nome in servicos_ativos:
        imagem = str(servicos[nome].get("image") or "").strip()
        if not imagem:
            continue
        # A limpeza compara pelo nome com etiqueta, como o Docker lista.
        tem_etiqueta = ":" in imagem.rsplit("/", 1)[-1]
        imagens.append(imagem if tem_etiqueta else f"{imagem}:latest")
    with travar_imagens(ctx.pontos_dir):
        return abrir_reserva(ctx.pontos_dir, f"{ctx.stack}-dev", ctx.sha, imagens=imagens)


def subir_compose_dev(
    ctx: ContextoComposeDev,
    compose_json: Mapping[str, Any],
) -> int:
    """Valida, reescreve e sobe `<stack>-dev` via stdin, aguardando todos os serviços de pé."""
    decl = extrair_declaracao_desenvolvimento(compose_json, ctx.arquivos_compose)
    compose_dev = reescrever_composicao_desenvolvimento(
        ctx.stack,
        compose_json,
        decl,
        instancia_dir=ctx.instancia_dir,
        sha=ctx.sha,
    )

    memoria_necessaria = calcular_memoria_total_bytes(compose_dev, ctx.perfis_ativos)
    memoria_disponivel = ler_memoria_disponivel_bytes()
    folga_extra = int(os.environ.get("PF_DEV_FOLGA_MEM_BYTES", "0") or "0")
    if memoria_necessaria > 0 and memoria_disponivel <= (memoria_necessaria + folga_extra):
        raise ErroImplantacaoDev(
            "memoria-sem-folga",
            (
                f"memória disponível ({memoria_disponivel} B) sem folga para {ctx.stack}-dev "
                f"(limites somam {memoria_necessaria} B)"
            ),
            SAIDA_SEM_VEREDITO,
        )

    servicos_ativos = sorted(
        nome
        for nome, srv in (compose_dev.get("services") or {}).items()
        if isinstance(srv, Mapping) and _servico_ativo_nos_perfis(srv, ctx.perfis_ativos)
    )
    projeto_dev = f"{ctx.stack}-dev"
    estado_arq = _arquivo_estado_dev(ctx.pontos_dir, "compose", ctx.stack)

    cmd = ["docker", "compose", "-p", projeto_dev, "-f", "-"]
    for pf in sorted(ctx.perfis_ativos):
        cmd.extend(["--profile", pf])
    cmd.extend(["up", "-d", "--no-build", "--force-recreate"])

    with _reservar_imagens_dev(ctx, compose_dev, servicos_ativos):
        _garantir_imagens_locais_dev(projeto_dev, compose_json, compose_dev, servicos_ativos)

        with _travar_ipam_dev(ctx.pontos_dir):
            derrubar_compose_dev(ctx.stack, pontos_dir=ctx.pontos_dir)
            # Depois do derrubar, para o bloco da subida anterior desta stack voltar a contar como livre.
            atribuir_subredes_dev(compose_dev, subredes_em_uso_docker())
            _gravar_estado_compose(estado_arq, ctx, servicos_ativos)

            if not servicos_ativos:
                _emitir_linha(f"ensaio-dev: {projeto_dev} sem serviços ativos após filtro ({ctx.sha[:7]})")
                if not ctx.manter:
                    estado_arq.unlink(missing_ok=True)
                return SAIDA_OK

            res = subprocess.run(
                cmd,
                input=json.dumps(compose_dev, ensure_ascii=False),
                text=True,
                capture_output=True,
                timeout=TIMEOUT_COMPOSE_S,
                check=False,
            )
    prazo_efetivo = ctx.prazo_s if ctx.prazo_s is not None else float(
        os.environ.get("PF_DEV_TIMEOUT_S", str(TIMEOUT_SAUDE_PADRAO_S))
    )
    try:
        if res.returncode != 0:
            bruto = mascarar_segredos((res.stderr or res.stdout or "").strip())
            detalhe = " | ".join(ln.strip() for ln in bruto.splitlines() if ln.strip())
            raise ErroImplantacaoDev(
                "servico-nao-ficou-de-pe",
                f"docker compose up de {projeto_dev} falhou (saiu {res.returncode}): {detalhe}",
                SAIDA_NAO,
            )
        _aguardar_saude_projeto(projeto_dev, servicos_ativos, prazo_s=prazo_efetivo)
    except Exception:
        if not ctx.manter:
            derrubar_compose_dev(ctx.stack, pontos_dir=ctx.pontos_dir)
        raise

    _emitir_linha(
        f"ensaio-dev: {projeto_dev} de pé fora do tráfego ({', '.join(servicos_ativos)}) @ {ctx.sha[:7]}"
    )
    return SAIDA_OK


def _resolver_familia_host(alvo: str) -> tuple[str, str]:
    familia = SLUGS_HOST_PARA_FAMILIA.get(alvo, alvo)
    if familia not in FAMILIAS_HOST:
        raise ErroImplantacaoDev(
            "familia-host-desconhecida",
            f"'{alvo}' não é stack nem família de host conhecida",
            SAIDA_USO,
        )
    return familia.removeprefix("platafirma-"), familia


def _caminho_socket_curto(env_dir: Path, slug: str) -> Path:
    candidato = env_dir / f"pd-{slug}.sock"
    if len(str(candidato)) <= LIMITE_UNIX_SOCK:
        return candidato
    resumo = hashlib.sha256(f"{env_dir}:{slug}".encode()).hexdigest()[:10]
    raiz_curta = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / f"pf-pd-{os.getuid()}"
    raiz_curta.mkdir(parents=True, exist_ok=True)
    os.chmod(raiz_curta, 0o700)
    return raiz_curta / f"{slug[:10]}-{resumo}.sock"


def _processo_porta_dev_vivo(pid: int, socket_esperado: str) -> bool:
    if pid <= 1 or not socket_esperado:
        return False
    bruto = b""
    with contextlib.suppress(OSError):
        bruto = Path(f"/proc/{pid}/cmdline").read_bytes()
    if not bruto:
        return False
    texto = bruto.replace(b"\x00", b" ").decode("utf-8", errors="replace")
    return "porta.app:subir_app" in texto and socket_esperado in texto


def _enviar_sinal_grupo(pid: int, sig: signal.Signals) -> None:
    try:
        os.killpg(pid, sig)
    except OSError:
        with contextlib.suppress(OSError):
            os.kill(pid, sig)


def _encerrar_processo_porta_dev(pid: int, sock_str: str) -> None:
    if not _processo_porta_dev_vivo(pid, sock_str):
        return
    _enviar_sinal_grupo(pid, signal.SIGTERM)
    prazo = time.monotonic() + 5.0
    passo = 0.08
    while time.monotonic() < prazo and _processo_porta_dev_vivo(pid, sock_str):
        passo = _dormir_com_recuo(passo, 0.4)
    if _processo_porta_dev_vivo(pid, sock_str):
        _enviar_sinal_grupo(pid, signal.SIGKILL)


def derrubar_host_dev(alvo: str, *, pontos_dir: Path) -> int:
    """Encerra o processo transitório da porta de desenvolvimento e limpa seu soquete."""
    slug, _ = _resolver_familia_host(alvo)
    estado_arq = _arquivo_estado_dev(pontos_dir, "host", slug)
    dados: dict[str, Any] = {}
    try:
        dados = json.loads(estado_arq.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return SAIDA_OK
    except (OSError, ValueError):
        dados = {}

    pid = int(dados.get("pid") or 0)
    sock_str = str(dados.get("socket") or "")
    run_dir_str = str(dados.get("run_dir") or "")

    _encerrar_processo_porta_dev(pid, sock_str)
    if sock_str:
        Path(sock_str).unlink(missing_ok=True)
    if run_dir_str:
        shutil.rmtree(run_dir_str, ignore_errors=True)
    estado_arq.unlink(missing_ok=True)
    return SAIDA_OK


def _consultar_health_unix(caminho_sock: Path) -> tuple[int, str]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
        cli.settimeout(2.0)
        cli.connect(str(caminho_sock))
        cli.sendall(b"GET /health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
        partes: list[bytes] = []
        while True:
            bloco = cli.recv(4096)
            if not bloco:
                break
            partes.append(bloco)
    resposta = b"".join(partes).decode("utf-8", errors="replace")
    primeira = resposta.splitlines()[0] if resposta else ""
    pedacos = primeira.split()
    codigo = int(pedacos[1]) if len(pedacos) >= MIN_PARTES_STATUS_HTTP and pedacos[1].isdigit() else 0
    corpo = resposta.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in resposta else ""
    return codigo, corpo


def _achar_uvicorn_porta(
    release_raiz: Path,
    atalhos: Path,
    arvore_porta: Path,
) -> str:
    override = (os.environ.get("PF_PORTA_DEV_UVICORN") or "").strip()
    if override:
        return override
    py_sys = Path(os.environ.get("PLATAFIRMA_PYTHON") or "/usr/bin/python3.12")
    py_real = str(py_sys.resolve()) if py_sys.exists() else str(py_sys)
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}"
    sufixo_env = f"\npython={py_real} {py_ver}\n".encode("utf-8")
    for rel_lock in ("venvs/porta/uv.lock", "porta/uv.lock"):
        try:
            conteudo_lock = (arvore_porta / rel_lock).read_bytes()
        except OSError:
            continue
        for blob in (conteudo_lock + sufixo_env, conteudo_lock):
            digest = hashlib.sha256(blob).hexdigest()[:12]
            cand = release_raiz / "venv" / f"porta-{digest}" / "bin" / "uvicorn"
            if os.access(cand, os.X_OK):
                return str(cand)
    venv_servido = atalhos / "venv" / "porta" / "bin" / "uvicorn"
    if os.access(venv_servido, os.X_OK):
        return str(venv_servido)
    achado = shutil.which("uvicorn")
    if achado:
        return achado
    raise ErroImplantacaoDev(
        "uvicorn-ausente",
        f"uvicorn não encontrado para a porta de desenvolvimento ({venv_servido})",
        SAIDA_SEM_VEREDITO,
    )


def _resolver_arvore_porta_host(
    familia: str,
    arvore_candidata: Path,
    atalhos: Path,
) -> Path | None:
    if familia in {"platafirma-porta", "platafirma-core"} and (
        arvore_candidata / "porta" / "app.py"
    ).is_file():
        return arvore_candidata
    for cand in (atalhos / "porta", atalhos / "core"):
        if (cand / "porta" / "app.py").is_file():
            return cand
    if familia == "platafirma-core":
        return None
    raise ErroImplantacaoDev(
        "porta-servida-ausente",
        f"nenhuma árvore com porta/app.py encontrada em {atalhos} para ensaiar {familia}",
        SAIDA_SEM_VEREDITO,
    )


def _montar_ambiente_porta_dev(
    ctx: ContextoHostDev,
    familia: str,
    arvore_candidata: Path,
    arvore_porta: Path,
    run_dir: Path,
) -> dict[str, str]:
    atalhos = ctx.release_raiz / "current"
    harness_dir = arvore_candidata if familia == "platafirma-harness" else (atalhos / "harness")
    core_dir = arvore_candidata if familia == "platafirma-core" else (atalhos / "core")
    pdp_dir = core_dir / "acesso"
    py_paths: list[str] = []
    if familia == "platafirma-leitor-escritor":
        py_paths.append(str(arvore_candidata))
    elif (atalhos / "leitor-escritor").is_dir():
        py_paths.append(str(atalhos / "leitor-escritor"))
    py_paths.append(str(arvore_porta))
    if (arvore_porta / "lib").is_dir():
        py_paths.append(str(arvore_porta / "lib"))
    if core_dir.is_dir() and core_dir != arvore_porta:
        py_paths.append(str(core_dir))
    if (harness_dir / "lib").is_dir():
        py_paths.append(str(harness_dir / "lib"))

    amb = dict(os.environ)
    amb.update(
        {
            "PF_RELEASE_RAIZ": str(ctx.release_raiz),
            "PLATAFIRMA_RELEASE": str(atalhos),
            "PLATAFIRMA_INSTANCIA": str(ctx.instancia_dir),
            "PF_HARNESS_DIR": str(harness_dir),
            "PF_REGISTRO_PORTA": str(harness_dir / "registro" / "porta.yaml"),
            "PDP_DIR": str(pdp_dir),
            "PYTHONPATH": ":".join(py_paths),
            "PATH": f"{harness_dir / 'bin'}:/usr/local/bin:/usr/bin:/bin",
            "PF_LEITOR_UNICO": "false",
            "PF_AMBIENTE_IMPLANTACAO": "desenvolvimento",
            "PF_RESULTADO_DIR": str(run_dir / "porta-log"),
            "OPS_LOG_DIR": str(run_dir / "ops-log"),
        }
    )
    amb.pop("TUNNEL_TOKEN", None)
    return amb


def _aguardar_porta_dev_saudavel(
    proc: subprocess.Popen[Any],
    sock_path: Path,
    log_arq: Path,
    *,
    familia: str,
    prazo_s: float,
) -> None:
    limite = time.monotonic() + prazo_s
    passo = 0.15
    while time.monotonic() < limite:
        rc_filho = proc.poll()
        if rc_filho is not None:
            trecho = mascarar_segredos(log_arq.read_text(encoding="utf-8", errors="replace")[-1200:])
            raise ErroImplantacaoDev(
                "servico-nao-ficou-de-pe",
                f"porta de desenvolvimento de {familia} encerrou na subida (exit={rc_filho}): {trecho.strip()}",
                SAIDA_NAO,
            )
        try:
            status_http, _ = _consultar_health_unix(sock_path)
            if status_http == HTTP_OK:
                return
        except OSError as exc:
            if exc.errno not in {errno.ENOENT, errno.ECONNREFUSED, errno.EAGAIN}:
                pass
        passo = _dormir_com_recuo(passo, 0.8)

    raise ErroImplantacaoDev(
        "servico-nao-ficou-de-pe",
        f"porta de desenvolvimento de {familia} não respondeu 200 em {sock_path} em {prazo_s:g}s",
        SAIDA_NAO,
    )


def subir_host_dev(ctx: ContextoHostDev) -> int:
    """Sobe uma porta de desenvolvimento em soquete próprio com o leitor em processo."""
    slug, familia = _resolver_familia_host(ctx.alvo)
    atalhos = ctx.release_raiz / "current"
    arvore_candidata = ctx.release_raiz / familia / ctx.sha
    if not arvore_candidata.is_dir():
        raise ErroImplantacaoDev(
            "arvore-candidata-ausente",
            f"árvore {arvore_candidata} não encontrada para ensaio de host",
            SAIDA_INDISPONIVEL,
        )

    arvore_porta = _resolver_arvore_porta_host(familia, arvore_candidata, atalhos)
    if arvore_porta is None:
        _emitir_linha(f"ensaio-dev: {familia} sem porta/app.py na árvore {ctx.sha[:7]} — nada de host a subir")
        return SAIDA_OK

    derrubar_host_dev(familia, pontos_dir=ctx.pontos_dir)

    ctx.env_dir.mkdir(parents=True, exist_ok=True)
    run_dir = ctx.env_dir / f"porta-dev-{slug}"
    shutil.rmtree(run_dir, ignore_errors=True)
    (run_dir / "porta-log").mkdir(parents=True, exist_ok=True)
    (run_dir / "ops-log").mkdir(parents=True, exist_ok=True)
    os.chmod(run_dir, 0o700)

    sock_path = _caminho_socket_curto(ctx.env_dir, slug)
    sock_path.unlink(missing_ok=True)

    uvicorn_bin = _achar_uvicorn_porta(ctx.release_raiz, atalhos, arvore_porta)
    amb = _montar_ambiente_porta_dev(ctx, familia, arvore_candidata, arvore_porta, run_dir)
    try:
        cred_oidc = gerar_credencial_oidc_dev(uvicorn_bin)
    except RuntimeError as exc:
        raise ErroImplantacaoDev("oidc-dev-indisponivel", str(exc), SAIDA_SEM_VEREDITO) from exc
    jwks_bytes = cred_oidc[0] if cred_oidc is not None else None
    token_jwt = cred_oidc[1] if cred_oidc is not None else None
    if cred_oidc is not None:
        tabela_dev = run_dir / "harnesses-dev.yaml"
        tabela_dev.write_text(
            f"harnesses:\n  - cliente_oauth: {OIDC_CLIENTE_DEV}\n    superficie: ensaio-dev\n",
            encoding="utf-8",
        )
        amb["OIDC_ISSUER"] = OIDC_ISSUER_DEV
        amb["OIDC_AUDIENCE"] = OIDC_AUDIENCE_DEV
        amb["PF_HARNESSES_TABELA"] = str(tabela_dev)
    log_arq = run_dir / "uvicorn.log"

    with servidor_jwks_dev(jwks_bytes) as jwks_url:
        if jwks_url is not None:
            amb["OIDC_JWKS_URL"] = jwks_url
        with log_arq.open("w", encoding="utf-8") as saida_log:
            proc = subprocess.Popen(
                [uvicorn_bin, "--factory", "porta.app:subir_app", "--uds", str(sock_path)],
                cwd=str(arvore_porta / "porta"),
                env=amb,
                stdout=saida_log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

        _gravar_estado_atomico(
            _arquivo_estado_dev(ctx.pontos_dir, "host", slug),
            {
                "tipo": "host",
                "stack": slug,
                "familia": familia,
                "sha": ctx.sha,
                "pid": proc.pid,
                "socket": str(sock_path),
                "run_dir": str(run_dir),
                "leitor_unico": "false",
                "manter": ctx.manter,
            },
        )

        prazo_efetivo = ctx.prazo_s if ctx.prazo_s is not None else float(
            os.environ.get("PF_DEV_TIMEOUT_S", str(TIMEOUT_HOST_PADRAO_S))
        )
        try:
            _aguardar_porta_dev_saudavel(
                proc,
                sock_path,
                log_arq,
                familia=familia,
                prazo_s=prazo_efetivo,
            )
            if token_jwt is not None:
                try:
                    ensaiar_mcp_porta_dev(
                        sock_path,
                        log_arq,
                        token_jwt,
                        familia=familia,
                        mascarar=mascarar_segredos,
                    )
                except ValueError as exc:
                    raise ErroImplantacaoDev("mcp-ensaio-falhou", str(exc), SAIDA_NAO) from exc
        except Exception:
            if not ctx.manter:
                derrubar_host_dev(familia, pontos_dir=ctx.pontos_dir)
            raise

    _emitir_linha(
        f"ensaio-dev: porta de desenvolvimento ({familia} @ {ctx.sha[:7]}) "
        f"de pé em {sock_path} com leitor em processo"
    )
    return SAIDA_OK


def _construir_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ops_dev_implantacao")
    sub = p.add_subparsers(dest="acao", required=True)

    sc_up = sub.add_parser("subir-compose")
    sc_up.add_argument("--stack", required=True)
    sc_up.add_argument("--sha", required=True)
    sc_up.add_argument("--instancia", required=True)
    sc_up.add_argument("--pontos", required=True)
    sc_up.add_argument("--compose-file", action="append", default=[])
    sc_up.add_argument("--profile", action="append", default=[])
    sc_up.add_argument("--manter", action="store_true")

    sc_down = sub.add_parser("derrubar-compose")
    sc_down.add_argument("--stack", required=True)
    sc_down.add_argument("--pontos", required=True)

    sh_up = sub.add_parser("subir-host")
    sh_up.add_argument("--alvo", required=True)
    sh_up.add_argument("--sha", required=True)
    sh_up.add_argument("--release-raiz", required=True)
    sh_up.add_argument("--instancia", required=True)
    sh_up.add_argument("--pontos", required=True)
    sh_up.add_argument("--env-dir", required=True)
    sh_up.add_argument("--manter", action="store_true")

    sh_down = sub.add_parser("derrubar-host")
    sh_down.add_argument("--alvo", required=True)
    sh_down.add_argument("--pontos", required=True)

    sc_decl = sub.add_parser("tem-declaracao")
    sc_decl.add_argument("--compose-file", action="append", default=[])
    return p


def _despachar_cli(args: argparse.Namespace) -> int:
    if args.acao == "tem-declaracao":
        extrair_declaracao_desenvolvimento({}, [Path(c) for c in args.compose_file])
        return SAIDA_OK
    if args.acao == "subir-compose":
        bruto = sys.stdin.read()
        compose_json = json.loads(bruto) if bruto.strip() else {}
        ctx_c = ContextoComposeDev(
            stack=args.stack,
            sha=args.sha,
            instancia_dir=Path(args.instancia),
            pontos_dir=Path(args.pontos),
            arquivos_compose=tuple(Path(c) for c in args.compose_file),
            perfis_ativos=frozenset(args.profile),
            manter=bool(args.manter),
        )
        return subir_compose_dev(ctx_c, compose_json)
    if args.acao == "derrubar-compose":
        return derrubar_compose_dev(args.stack, pontos_dir=Path(args.pontos))
    if args.acao == "subir-host":
        ctx_h = ContextoHostDev(
            alvo=args.alvo,
            sha=args.sha,
            release_raiz=Path(args.release_raiz),
            instancia_dir=Path(args.instancia),
            pontos_dir=Path(args.pontos),
            env_dir=Path(args.env_dir),
            manter=bool(args.manter),
        )
        return subir_host_dev(ctx_h)
    if args.acao == "derrubar-host":
        return derrubar_host_dev(args.alvo, pontos_dir=Path(args.pontos))
    return SAIDA_USO


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada de linha de comando para o ajudante de stack e de ops."""
    args = _construir_parser().parse_args(argv)
    try:
        return _despachar_cli(args)
    except ErroImplantacaoDev as exc:
        _emitir_linha(f"ensaio-dev: {exc.codigo}: {exc.mensagem}", erro=True)
        return exc.saida


if __name__ == "__main__":
    raise SystemExit(main())
