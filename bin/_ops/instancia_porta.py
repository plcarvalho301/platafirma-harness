"""Leitura da instância da `stack:porta` com revisões de biblioteca de `/health` (DT 2336).

Consulta o estado no systemd e a rota `/health` de cada um dos quatro serviços da porta
(`porta`, `porta-delegacao`, `porta-cadeirinha-senior` e `porta-telas`), extraindo os
cabeçalhos `x-pf-poda-revisao`, `x-pf-desfechante-revisao` e `x-pf-validacao-de-token-revisao`.
Somente leitura.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

_LIB_DIR = Path(__file__).resolve().parents[2] / "lib"
if str(_LIB_DIR) not in sys.path:
    sys.path.insert(0, str(_LIB_DIR))

from cliente_io.recusa import Recusa, escrever

_HTTP_OK = 200
_TIMEOUT_HTTP_S = 3.0
_TIMEOUT_SYSTEMD_S = 5.0
_MAX_CORPO_BYTES = 1024
_CABECALHOS_INTERESSE: tuple[str, ...] = (
    "x-pf-poda-revisao",
    "x-pf-desfechante-revisao",
    "x-pf-validacao-de-token-revisao",
    "x-pf-tokenizador",
    "x-pf-pdp-resumo",
)


@dataclass(frozen=True, slots=True)
class _ConfigServicosPorta:
    instancia: Path
    telas_sock: Path


@dataclass(frozen=True, slots=True)
class _EspecificacaoServico:
    nome: str
    unidade: str
    usa_poda: bool
    host: str = "127.0.0.1"
    porta: int | None = None
    soquete_unix: Path | None = None

    @property
    def endereco(self) -> str:
        if self.soquete_unix is not None:
            return f"unix://{self.soquete_unix}"
        return f"http://{self.host}:{self.porta}/health"


class _ConexaoHTTPUnix(http.client.HTTPConnection):
    def __init__(self, caminho_soquete: Path, *, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._caminho_soquete = str(caminho_soquete)

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._caminho_soquete)
        self.sock = sock


def _carregar_config() -> _ConfigServicosPorta:
    instancia = Path(
        (os.environ.get("PLATAFIRMA_INSTANCIA") or os.environ.get("PF_INSTANCIA_DIR") or "/srv/platafirma/casa").strip()
    )
    telas_dir_env = (os.environ.get("PLATAFIRMA_TELAS_SOCK_DIR") or "").strip()
    telas_dir = Path(telas_dir_env) if telas_dir_env else (instancia / "var" / "run" / "porta")
    return _ConfigServicosPorta(instancia=instancia, telas_sock=telas_dir / "telas.sock")


def _especificacoes(cfg: _ConfigServicosPorta) -> tuple[_EspecificacaoServico, ...]:
    return (
        _EspecificacaoServico(nome="porta", unidade="porta.service", usa_poda=True, porta=8010),
        _EspecificacaoServico(nome="porta-delegacao", unidade="porta-delegacao.service", usa_poda=True, porta=8011),
        _EspecificacaoServico(
            nome="porta-cadeirinha-senior", unidade="porta-cadeirinha-senior.service", usa_poda=True, porta=8012
        ),
        _EspecificacaoServico(
            nome="porta-telas", unidade="porta-telas.service", usa_poda=False, soquete_unix=cfg.telas_sock
        ),
    )


def _sondar_systemd(unidade: str) -> dict[str, Any]:
    props = "LoadState,ActiveState,SubState,MainPID,UnitFileState,FragmentPath"
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "show", unidade, f"--property={props}"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SYSTEMD_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"erro": str(exc)}
    if proc.returncode != 0:
        detalhe = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip().splitlines()[0]
        return {"erro": detalhe}
    dados: dict[str, str] = {}
    for linha in proc.stdout.splitlines():
        if "=" in linha:
            chave, val = linha.split("=", 1)
            dados[chave.strip()] = val.strip()
    return {
        "load_state": dados.get("LoadState", ""),
        "active_state": dados.get("ActiveState", ""),
        "sub_state": dados.get("SubState", ""),
        "main_pid": dados.get("MainPID", ""),
        "unit_file_state": dados.get("UnitFileState", ""),
        "fragment_path": dados.get("FragmentPath", ""),
    }


def _sondar_health(spec: _EspecificacaoServico) -> tuple[dict[str, Any], dict[str, str]]:
    if spec.soquete_unix is not None:
        conn: http.client.HTTPConnection = _ConexaoHTTPUnix(spec.soquete_unix, timeout=_TIMEOUT_HTTP_S)
    else:
        conn = http.client.HTTPConnection(spec.host, spec.porta, timeout=_TIMEOUT_HTTP_S)
    try:
        conn.request("GET", "/health", headers={"Host": "localhost"})
        resp = conn.getresponse()
        corpo = resp.read(_MAX_CORPO_BYTES).decode("utf-8", errors="replace").strip()
        headers_brutos = {k.lower(): v.strip() for k, v in resp.getheaders()}
        cabecalhos = {k: headers_brutos[k] for k in _CABECALHOS_INTERESSE if k in headers_brutos}
        saude = {
            "ok": resp.status == _HTTP_OK,
            "http_status": resp.status,
            "corpo": corpo,
            "erro": None if resp.status == _HTTP_OK else f"HTTP {resp.status}",
        }
        return saude, cabecalhos
    except (OSError, http.client.HTTPException) as exc:
        return {"ok": False, "http_status": None, "corpo": "", "erro": str(exc)}, {}
    finally:
        conn.close()


@dataclass(frozen=True, slots=True)
class ServicoPortaEstado:
    """Retrato somente-leitura de um serviço da stack `porta` com revisões de biblioteca."""

    nome: str
    unidade: str
    endereco: str
    usa_poda: bool
    systemd: Mapping[str, Any]
    saude: Mapping[str, Any]
    revisoes: Mapping[str, str | None]
    cabecalhos: Mapping[str, str]


def coletar_estado_porta() -> dict[str, Any]:
    """Coleta estado systemd e cabeçalhos `/health` dos quatro serviços da `stack:porta`."""
    cfg = _carregar_config()
    servicos: list[dict[str, Any]] = []
    for spec in _especificacoes(cfg):
        sd = _sondar_systemd(spec.unidade)
        saude, cab = _sondar_health(spec)
        revisoes = {
            "poda": cab.get("x-pf-poda-revisao") or None,
            "desfechante": cab.get("x-pf-desfechante-revisao") or None,
            "validacao_de_token": cab.get("x-pf-validacao-de-token-revisao") or None,
        }
        item = ServicoPortaEstado(
            nome=spec.nome,
            unidade=spec.unidade,
            endereco=spec.endereco,
            usa_poda=spec.usa_poda,
            systemd=sd,
            saude=saude,
            revisoes=revisoes,
            cabecalhos=cab,
        )
        servicos.append(asdict(item))
    return {"stack": "porta", "servicos": servicos}


def _formatar_texto(dados: Mapping[str, Any]) -> str:
    linhas: list[str] = ["== stack:porta (serviços e revisões de biblioteca)"]
    for svc in dados.get("servicos") or []:
        sd = svc.get("systemd") or {}
        saude = svc.get("saude") or {}
        revs = svc.get("revisoes") or {}
        estado_sd = (
            f"{sd.get('active_state') or '?'} ({sd.get('sub_state') or '?'})"
            if "erro" not in sd
            else f"erro systemd: {sd['erro']}"
        )
        pid = sd.get("main_pid")
        pid_txt = f" · pid={pid}" if pid and pid != "0" else ""
        health_txt = "ok (200)" if saude.get("ok") else f"falha ({saude.get('erro') or '?'})"
        rev_poda = revs.get("poda")
        if rev_poda:
            poda_txt = rev_poda
        elif not svc.get("usa_poda"):
            poda_txt = "não usa"
        else:
            poda_txt = "ausente"
        desf_txt = revs.get("desfechante") or "ausente"
        tok_txt = revs.get("validacao_de_token")
        linhas.append(f"{svc['nome']} ({svc['unidade']})")
        linhas.append(f"  systemd: {estado_sd}{pid_txt} · /health: {health_txt} · {svc['endereco']}")
        partes_rev = [f"poda={poda_txt}", f"desfechante={desf_txt}"]
        if tok_txt:
            partes_rev.append(f"validacao-de-token={tok_txt}")
        linhas.append("  revisões: " + " · ".join(partes_rev))
    return "\n".join(linhas)


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada de `ops ler instancia stack:porta [--json]`."""
    args = list(sys.argv[1:] if argv is None else argv)
    em_json = False
    for arg in args:
        if arg == "--json":
            em_json = True
        else:
            escrever(
                Recusa(
                    2,
                    "flag-desconhecida",
                    onde=arg,
                    recebido=arg,
                    fatos={"flag": arg, "aceitas": ["--json"]},
                ),
                verbo="ops",
                ato="ler",
            )
            return 2

    dados = coletar_estado_porta()
    if em_json:
        print(json.dumps(dados, ensure_ascii=False))
    else:
        print(_formatar_texto(dados))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
