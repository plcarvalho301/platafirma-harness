# componente: componente:verbo-repo
"""Regravação e conferência de travas de dependência (`uv.lock` e `package-lock.json`) (#4499.t3)."""
from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from .bancada import (
    ResultadoOperacao,
    ServicoBancada,
    resolver_caminho_seguro,
)
from .portas import DetalheErro, ErroDev

_PADRAO_PACOTE = re.compile(r"^(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9][A-Za-z0-9._-]*(?:@[A-Za-z0-9._+*^~>=<-]+)?$")
_TIMEOUT_RESOLVEDOR_S = 180
_MARCAS_REDE = ("failed to download", "connection", "dns", "timed out", "network")


@dataclass(frozen=True, slots=True)
class OpcoesTrava:
    """Opções agrupadas do ato `dev travar`."""

    conferir: bool = False
    atualizar: tuple[str, ...] = ()
    atualizar_tudo: bool = False


def _validar_opcoes_trava(opcoes: OpcoesTrava) -> None:
    if opcoes.atualizar_tudo and opcoes.conferir:
        raise ErroDev(
            2,
            "forma-invalida",
            DetalheErro(
                onde="dev travar",
                recebido="--atualizar-tudo --conferir",
                regra="--atualizar-tudo e --conferir são mutuamente exclusivos.",
                cura="Escolha apenas uma das opções.",
                proximo="dev travar --help",
            ),
        )
    if opcoes.atualizar_tudo and opcoes.atualizar:
        raise ErroDev(
            2,
            "forma-invalida",
            DetalheErro(
                onde="dev travar",
                recebido="--atualizar-tudo --atualizar",
                regra="--atualizar-tudo já inclui todos os pacotes e não combina com --atualizar.",
                cura="Remova uma das opções.",
                proximo="dev travar --help",
            ),
        )
    if opcoes.conferir and opcoes.atualizar:
        raise ErroDev(
            2,
            "forma-invalida",
            DetalheErro(
                onde="dev travar",
                recebido="--conferir --atualizar",
                regra="--conferir apenas mede e não combina com --atualizar.",
                cura="Remova uma das opções.",
                proximo="dev travar --help",
            ),
        )
    for spec in opcoes.atualizar:
        if not _PADRAO_PACOTE.match(spec.strip()):
            raise ErroDev(
                2,
                "forma-invalida",
                DetalheErro(
                    onde="--atualizar",
                    recebido=spec,
                    regra="A especificação do pacote precisa seguir 'nome' ou 'nome@versão'.",
                    cura="Informe um nome de pacote válido.",
                    proximo="dev travar --help",
                ),
            )


def _env_uv_isolado(base_env: Mapping[str, str]) -> dict[str, str]:
    env = dict(base_env)
    for var in (
        "UV_MANAGED_PYTHON",
        "UV_NO_MANAGED_PYTHON",
        "UV_PYTHON",
        "UV_SYSTEM_PYTHON",
        "VIRTUAL_ENV",
    ):
        env.pop(var, None)
    env["UV_PYTHON_PREFERENCE"] = "only-system"
    env["UV_PYTHON_DOWNLOADS"] = "never"
    return env


class ServicoTrava:
    """Camada de serviço do ato `dev travar`."""

    def __init__(
        self,
        *,
        bancada: ServicoBancada,
        uv_bin: str | None = None,
        npm_bin: str | None = None,
        python_bin: str | None = None,
    ) -> None:
        self.bancada = bancada
        self._uv_bin = uv_bin
        self._npm_bin = npm_bin
        self._python_bin = python_bin

    def _localizar_binario(self, nome: str, explicito: str | None, fallback: str = "") -> str:
        if explicito:
            return explicito
        achado = shutil.which(nome) or fallback
        if not achado or not Path(achado).is_file():
            raise ErroDev(
                3,
                "resolvedor-indisponivel",
                DetalheErro(
                    onde="dev travar",
                    recebido=nome,
                    regra=f"O resolvedor {nome} precisa estar instalado no ambiente.",
                    cura=f"Verifique a instalação de {nome} no host.",
                    proximo="ops verificar instancia stack:harness --regua declarado",
                ),
            )
        return achado

    def _executar_resolvedor(
        self,
        cmd: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        rel: str,
        conferir: bool,
    ) -> ResultadoOperacao:
        try:
            proc = subprocess.run(
                list(cmd),
                cwd=str(cwd),
                capture_output=True,
                text=True,
                check=False,
                env=dict(env),
                timeout=_TIMEOUT_RESOLVEDOR_S,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ErroDev(
                3,
                "resolvedor-indisponivel",
                DetalheErro(
                    onde="dev travar",
                    recebido=str(exc),
                    regra="O resolvedor de pacotes precisa responder dentro do prazo.",
                    cura="Confira o ambiente e a conectividade com o índice de pacotes.",
                    proximo="ops verificar instancia stack:harness --regua declarado",
                ),
            ) from exc

        if proc.returncode == 0:
            primeira = f"em dia: {rel}" if conferir else f"travado: {rel}"
            linhas = tuple(linha for linha in proc.stderr.splitlines() if linha.strip())
            return ResultadoOperacao(
                primeira_linha=primeira,
                linhas=linhas,
                dados={"arquivo": rel, "conferir": conferir, "em_dia": True},
            )

        err_txt = (proc.stderr or proc.stdout).strip()
        if any(marca in err_txt.lower() for marca in _MARCAS_REDE):
            raise ErroDev(
                3,
                "resolvedor-indisponivel",
                DetalheErro(
                    onde="dev travar",
                    recebido=err_txt,
                    regra="O índice de pacotes não respondeu durante a resolução.",
                    cura="Verifique a conectividade com o índice antes de repetir.",
                    proximo="ops verificar instancia stack:harness --regua declarado",
                ),
            )
        if conferir:
            raise ErroDev(
                1,
                "trava-desatualizada",
                DetalheErro(
                    onde="dev travar",
                    recebido=rel,
                    regra="O arquivo de trava precisa corresponder ao manifesto do projeto.",
                    cura=f"Regrave a trava sem --conferir para atualizar {rel}.",
                    proximo="dev travar --help",
                ),
            )
        raise ErroDev(
            3,
            "resolvedor-indisponivel",
            DetalheErro(
                onde="dev travar",
                recebido=err_txt,
                regra="O resolvedor falhou ao regravar o arquivo de trava.",
                cura="Verifique o manifesto do projeto e tente novamente.",
            ),
        )

    def _montar_cmd_uv(self, dir_proj: Path, opcoes: OpcoesTrava) -> list[str]:
        uv = self._localizar_binario("uv", self._uv_bin, "/usr/local/bin/uv")
        py = self._python_bin or shutil.which("python3") or "python3"
        cmd = [uv, "lock", "--python", py, "--project", str(dir_proj)]
        if opcoes.conferir:
            cmd.append("--check")
        elif opcoes.atualizar_tudo:
            cmd.append("--upgrade")
        else:
            for spec in opcoes.atualizar:
                cmd.extend(["--upgrade-package", spec.replace("@", "==")])
        return cmd

    def _montar_cmd_node(self, dir_proj: Path, rel: str, opcoes: OpcoesTrava) -> list[str]:
        npm = self._localizar_binario("npm", self._npm_bin)
        if opcoes.conferir:
            if not (dir_proj / "package-lock.json").is_file():
                raise ErroDev(1, "trava-desatualizada", DetalheErro(onde="dev travar", recebido=rel, regra="package-lock.json ausente."))
            return [npm, "ci", "--dry-run"]
        if opcoes.atualizar_tudo:
            return [npm, "update", "--package-lock-only"]
        if opcoes.atualizar:
            return [npm, "install", "--package-lock-only", *opcoes.atualizar]
        return [npm, "install", "--package-lock-only"]

    def travar(
        self,
        repositorio: str,
        card: str | None,
        projeto: str,
        opcoes: OpcoesTrava | None = None,
    ) -> ResultadoOperacao:
        """Confere ou regrava o arquivo de trava de um projeto Python (`uv`) ou Node (`npm`)."""
        opts = opcoes if opcoes is not None else OpcoesTrava()
        _validar_opcoes_trava(opts)

        wt = self.bancada.resolver_bancada(repositorio, card)
        proj_limpo = projeto.rstrip("/") or "."
        dir_proj = wt if proj_limpo == "." else resolver_caminho_seguro(wt, proj_limpo)

        tem_py = (dir_proj / "pyproject.toml").is_file()
        tem_node = (dir_proj / "package.json").is_file()
        if not tem_py and tem_node:
            rel = "package-lock.json" if proj_limpo == "." else f"{proj_limpo}/package-lock.json"
            cmd = self._montar_cmd_node(dir_proj, rel, opts)
            return self._executar_resolvedor(cmd, cwd=dir_proj, env=self.bancada._env, rel=rel, conferir=opts.conferir)
        if not tem_py:
            raise ErroDev(
                1,
                "arquivo-inexistente",
                DetalheErro(
                    onde="dev travar",
                    recebido=projeto,
                    regra="O diretório do projeto precisa conter pyproject.toml ou package.json.",
                    cura="Confira o caminho do projeto na bancada.",
                    proximo=f"dev listar bancada {repositorio} {card or ''}".strip(),
                ),
            )
        rel = "uv.lock" if proj_limpo == "." else f"{proj_limpo}/uv.lock"
        cmd = self._montar_cmd_uv(dir_proj, opts)
        return self._executar_resolvedor(
            cmd,
            cwd=dir_proj,
            env=_env_uv_isolado(self.bancada._env),
            rel=rel,
            conferir=opts.conferir,
        )
