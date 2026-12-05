# componente: componente:verbo-repo
"""Regravação e conferência de travas de dependência (`uv.lock` e `package-lock.json`) (#4499.t3, #4757.t3)."""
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
_REPO_RECEITAS_ANALISE = "platafirma-conhecimento"
_PROFUNDIDADE_RECEITA = 2
_SAIDA_ERRO = 2
_SAIDA_INDISPONIVEL = 3


@dataclass(frozen=True, slots=True)
class OpcoesTrava:
    """Opções agrupadas do ato `dev travar`."""

    conferir: bool = False
    atualizar: tuple[str, ...] = ()
    atualizar_tudo: bool = False


def _validar_opcoes_trava(opcoes: OpcoesTrava) -> None:
    if opcoes.atualizar_tudo and opcoes.conferir:
        raise ErroDev(
            _SAIDA_ERRO,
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
            _SAIDA_ERRO,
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
            _SAIDA_ERRO,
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
                _SAIDA_ERRO,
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


def _nome_receita_analise(repositorio: str, proj_limpo: str) -> str | None:
    if repositorio != _REPO_RECEITAS_ANALISE:
        return None
    partes = Path(proj_limpo).parts
    if len(partes) == _PROFUNDIDADE_RECEITA and partes[0] == "analise" and partes[1] not in {"", ".", ".."}:
        return partes[1]
    return None


def _conferir_pacotes_lock_analise(dados: Mapping[str, object], rel: str, proximo: str) -> None:
    pacotes = dados.get("package")
    if not isinstance(pacotes, list):
        return
    for pacote in pacotes:
        if not isinstance(pacote, Mapping):
            continue
        nome_pkg = str(pacote.get("name") or "desconhecido")
        source = pacote.get("source") if isinstance(pacote.get("source"), Mapping) else {}
        if "registry" not in source and source.get("virtual") != ".":
            raise ErroDev(
                _SAIDA_ERRO,
                "regra-violada",
                DetalheErro(
                    onde="dev travar",
                    recebido=nome_pkg,
                    regra="Receita analítica só aceita dependências vindas do índice.",
                    cura=f"Remova a dependência fora do índice '{nome_pkg}' em {rel}.",
                    proximo=proximo,
                ),
            )
        if "registry" in source:
            wheels = pacote.get("wheels")
            valido = isinstance(wheels, list) and bool(wheels) and all(
                isinstance(w, Mapping) and str(w.get("hash") or "").startswith("sha256:")
                for w in wheels
            )
            if not valido:
                raise ErroDev(
                    _SAIDA_ERRO,
                    "regra-violada",
                    DetalheErro(
                        onde="dev travar",
                        recebido=nome_pkg,
                        regra="Receita analítica aceita apenas pacotes em wheel com hash sha256.",
                        cura=f"O pacote '{nome_pkg}' não possui wheel com sha256 em {rel}.",
                        proximo=proximo,
                    ),
                )


def _traduzir_falha_analise(exc: Exception, *, projeto: str, proximo: str) -> ErroDev:
    causa = str(getattr(exc, "causa", "") or exc)
    saida = int(getattr(exc, "exit", _SAIDA_INDISPONIVEL))
    if causa == "pyproject-ausente":
        return ErroDev(
            _SAIDA_ERRO,
            "forma-invalida",
            DetalheErro(
                onde="dev travar",
                recebido=projeto,
                regra="A pasta da receita analítica precisa conter pyproject.toml.",
                cura=f"Crie pyproject.toml em {projeto} antes de travar a receita.",
                proximo=proximo,
            ),
        )
    if causa == "dependencia-fora-do-indice":
        return ErroDev(
            _SAIDA_ERRO,
            "regra-violada",
            DetalheErro(
                onde="dev travar",
                recebido=projeto,
                regra="Receita analítica aceita apenas dependências declaradas por nome no índice.",
                cura="Remova URLs, '@' ou caminhos locais de project.dependencies em pyproject.toml.",
                proximo=proximo,
            ),
        )
    if causa == "indice-nao-autorizado":
        return ErroDev(
            _SAIDA_ERRO,
            "regra-violada",
            DetalheErro(
                onde="dev travar",
                recebido=projeto,
                regra="Receita analítica não pode declarar índices customizados em tool.uv.",
                cura="Remova sources, index, index-url, extra-index-url e find-links de tool.uv.",
                proximo=proximo,
            ),
        )
    if causa.startswith(("pacote-sem-wheel:", "dependencia-sem-wheel-ou-incompativel:")):
        pkg = causa.split(":", 1)[1]
        return ErroDev(
            _SAIDA_ERRO,
            "regra-violada",
            DetalheErro(
                onde="dev travar",
                recebido=pkg,
                regra="Receita analítica aceita apenas pacotes com wheel compatível e sha256.",
                cura=f"O pacote '{pkg}' não possui wheel compatível com sha256 para o ambiente da receita.",
                proximo=proximo,
            ),
        )
    if saida == _SAIDA_INDISPONIVEL or causa in {"indice-fora-do-alcance", "lock-nao-gerado"}:
        return ErroDev(
            _SAIDA_INDISPONIVEL,
            "resolvedor-indisponivel",
            DetalheErro(
                onde="dev travar",
                recebido=causa,
                regra="O construtor isolado e o índice de pacotes precisam responder.",
                cura="Confira o acesso ao índice de pacotes e a saúde do construtor isolado.",
                proximo="ops verificar instancia stack:harness --regua declarado",
            ),
        )
    return ErroDev(
        _SAIDA_ERRO,
        "regra-violada",
        DetalheErro(
            onde="dev travar",
            recebido=causa,
            regra="A receita analítica violou uma regra de validação de dependências.",
            cura=f"Corrija '{causa}' em {projeto} e repita dev travar.",
            proximo=proximo,
        ),
    )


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

    def _dir_cache_analise(self) -> Path:
        inst_env = (self.bancada._env.get("PLATAFIRMA_INSTANCIA") or "").strip()
        if inst_env:
            return Path(inst_env) / "var/analise/ambientes"
        from raizes import instancia

        return instancia() / "var/analise/ambientes"

    def _localizar_binario(self, nome: str, explicito: str | None, fallback: str = "") -> str:
        if explicito:
            return explicito
        achado = shutil.which(nome) or fallback
        if not achado or not Path(achado).is_file():
            raise ErroDev(
                _SAIDA_INDISPONIVEL,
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
                _SAIDA_INDISPONIVEL,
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
                _SAIDA_INDISPONIVEL,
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
            _SAIDA_INDISPONIVEL,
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

    def _travar_receita_analise(
        self,
        *,
        dir_proj: Path,
        rel: str,
        receita: str,
        opcoes: OpcoesTrava,
    ) -> ResultadoOperacao:
        proximo = f"dev travar bancada {_REPO_RECEITAS_ANALISE} <card> analise/{receita}"
        if opcoes.atualizar or opcoes.atualizar_tudo:
            rec_flag = "--atualizar-tudo" if opcoes.atualizar_tudo else "--atualizar"
            raise ErroDev(
                _SAIDA_ERRO,
                "forma-invalida",
                DetalheErro(
                    onde="dev travar",
                    recebido=rec_flag,
                    regra="Receita analítica gera trava limpa a partir do pyproject.toml e não aceita --atualizar nem --atualizar-tudo.",
                    cura="Remova --atualizar e --atualizar-tudo e repita dev travar.",
                    proximo=proximo,
                ),
            )
        import tomllib
        from analise import Falha, ambiente, hash_arquivo

        try:
            if opcoes.conferir:
                ambiente.validar_projeto(dir_proj)
                lock = dir_proj / "uv.lock"
                if not lock.is_file():
                    raise ErroDev(
                        1,
                        "trava-desatualizada",
                        DetalheErro(
                            onde="dev travar",
                            recebido=rel,
                            regra="uv.lock ausente na receita analítica.",
                            cura=f"Gere a trava sem --conferir para {rel}.",
                            proximo=proximo,
                        ),
                    )
                dados_lock = tomllib.loads(lock.read_text(encoding="utf-8"))
                _conferir_pacotes_lock_analise(dados_lock, rel, proximo)
                sha = hash_arquivo(lock)
                return ResultadoOperacao(
                    primeira_linha=f"em dia: {rel}",
                    dados={"arquivo": rel, "sha256": sha, "receita": receita, "conferir": True, "em_dia": True},
                )
            sha = ambiente.travar(dir_proj, self._dir_cache_analise())
        except Falha as exc:
            raise _traduzir_falha_analise(exc, projeto=f"analise/{receita}", proximo=proximo) from None
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ErroDev(
                _SAIDA_INDISPONIVEL if isinstance(exc, OSError) else _SAIDA_ERRO,
                "resolvedor-indisponivel" if isinstance(exc, OSError) else "forma-invalida",
                DetalheErro(
                    onde="dev travar",
                    recebido=str(exc),
                    regra="A trava da receita analítica precisa ser gerada e lida sem erro.",
                    cura="Verifique pyproject.toml, uv.lock e a unidade isolada de análise.",
                    proximo=proximo,
                ),
            ) from exc

        return ResultadoOperacao(
            primeira_linha=f"travado: {rel}",
            dados={"arquivo": rel, "sha256": sha, "receita": receita, "conferir": False, "em_dia": True},
        )

    def travar(
        self,
        repositorio: str,
        card: str | None,
        projeto: str,
        opcoes: OpcoesTrava | None = None,
    ) -> ResultadoOperacao:
        """Confere ou regrava o arquivo de trava de um projeto Python (`uv`), Node (`npm`) ou receita analítica."""
        opts = opcoes if opcoes is not None else OpcoesTrava()
        _validar_opcoes_trava(opts)

        wt = self.bancada.resolver_bancada(repositorio, card)
        proj_limpo = projeto.rstrip("/") or "."
        dir_proj = wt if proj_limpo == "." else resolver_caminho_seguro(wt, proj_limpo)

        receita_analise = _nome_receita_analise(repositorio, proj_limpo)
        if receita_analise is not None:
            return self._travar_receita_analise(
                dir_proj=dir_proj,
                rel=f"{proj_limpo}/uv.lock",
                receita=receita_analise,
                opcoes=opts,
            )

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
