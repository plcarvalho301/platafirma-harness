# componente: componente:verbo-repo
"""Protocolo git e webhooks com o forge, sem expor URL nem credencial.

A URL de cada repositório vem sempre da projeção compilada `familias.json` (Política 0012,
nunca do remote do clone). Todo `push` sai com `--no-verify` porque o passe das guardas
substitui o gancho `pre-push`, e `refs/heads/main` nunca recebe push forçado (regra 4420.r4).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from projecoes import ErroCompilacaoProjecao, ErroVersaoProjecao, ler_projecao_json

from .portas import (
    DetalheErro,
    ErroDev,
    ErroForgeServidor,
    ForgeIndisponivel,
    MainAndou,
)

_PADRAO_SHA = re.compile(r"^[0-9a-f]{40}$")
_RE_SLUG_GITHUB = re.compile(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$")
_REFS_MAIN = frozenset({"main", "refs/heads/main", "origin/main"})
_MIN_PARTES_LS_REMOTE = 2
_ERROS_REDE_GIT = (
    "could not resolve host",
    "unable to access",
    "connection refused",
    "connection timed out",
    "failed to connect",
    "network is unreachable",
    "could not read from remote repository",
    "repository not found",
    "does not appear to be a git repository",
    "the remote end hung up unexpectedly",
    "authentication failed",
)
_ERROS_NAO_FF = (
    "non-fast-forward",
    "fetch first",
    "[rejected]",
    "cannot lock ref",
)


@dataclass(frozen=True, slots=True)
class ConfigForge:
    """Configuração imutável da fachada do forge."""

    urls_familias: Mapping[str, str] | None = None
    familias_path: Path | None = None
    git_bin: str = "git"
    gh_bin: str = "gh"
    env: Mapping[str, str] | None = None
    timeout_s: int = 60


def _extrair_url_item(entrada: Any) -> str:
    if isinstance(entrada, str):
        return entrada.strip()
    if isinstance(entrada, Mapping):
        for campo in ("url", "forge", "origem"):
            val = entrada.get(campo)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _extrair_mapa_familias(bruto: Mapping[str, Any]) -> dict[str, str]:
    corpo = bruto["familias"] if isinstance(bruto.get("familias"), (Mapping, list)) else bruto
    urls: dict[str, str] = {}
    if isinstance(corpo, Mapping):
        for chave, entrada in corpo.items():
            if not isinstance(chave, str) or chave in ("procedencia", "versao_formato"):
                continue
            url = _extrair_url_item(entrada)
            if url:
                urls[chave] = url
    elif isinstance(corpo, list):
        for item in corpo:
            if not isinstance(item, Mapping):
                continue
            nome = str(item.get("familia") or item.get("nome") or item.get("repo") or "").strip()
            url = _extrair_url_item(item)
            if nome and url:
                urls[nome] = url
    return urls


def _carregar_familias(
    caminho: Path | None,
    env: Mapping[str, str],
) -> dict[str, str]:
    explicito = caminho
    if explicito is None:
        env_fam = (env.get("PLATAFIRMA_FAMILIAS") or "").strip()
        if env_fam:
            explicito = Path(env_fam)
    try:
        bruto = ler_projecao_json(
            "familias.json",
            env=env,
            caminho_explicito=explicito,
        )
    except ErroVersaoProjecao as exc:
        raise ErroDev(
            5,
            "indeterminavel",
            DetalheErro(
                onde="familias.json",
                recebido=str(exc),
                regra="Política 0012: a projeção familias.json exige versao_formato=1.",
                cura="Recompile a projeção de famílias antes de repetir.",
                proximo="ops promover arvore-da-release",
            ),
        ) from exc
    except ErroCompilacaoProjecao as exc:
        raise ForgeIndisponivel(f"projeção de famílias indisponível: {exc}") from exc
    return _extrair_mapa_familias(bruto)


def _parece_erro_rede(stderr: str) -> bool:
    baixo = stderr.lower()
    return any(marca in baixo for marca in _ERROS_REDE_GIT)


def _parece_nao_ff(stderr: str) -> bool:
    baixo = stderr.lower()
    return any(marca in baixo for marca in _ERROS_NAO_FF)


def _limpar_credenciais(texto: str) -> str:
    """Remove credenciais embutidas em URLs antes de devolver diagnóstico."""
    return re.sub(r"(https?://)[^/@\s]+@", r"\1***@", texto)


def eh_ref_main(ref: str) -> bool:
    """Indica se a referência nomeia a `main`."""
    limpa = ref.strip().lstrip("+")
    return limpa in _REFS_MAIN


def _extrair_slug_github(url: str) -> str | None:
    casou = _RE_SLUG_GITHUB.search(url.strip())
    return casou.group(1) if casou else None


def _decodificar_lista_webhooks(texto: str, repositorio: str) -> list[dict[str, Any]]:
    bruto = texto.strip()
    if not bruto:
        return []
    dec = json.JSONDecoder()
    pos = 0
    total = len(bruto)
    itens: list[dict[str, Any]] = []
    while pos < total:
        while pos < total and bruto[pos].isspace():
            pos += 1
        if pos >= total:
            break
        try:
            bloco, pos = dec.raw_decode(bruto, pos)
        except ValueError as exc:
            raise ErroForgeServidor(f"resposta JSON inválida para webhooks de {repositorio}: {exc}") from exc
        if not isinstance(bloco, list):
            raise ErroForgeServidor(f"resposta de webhooks de {repositorio} fora de lista JSON")
        for item in bloco:
            if not isinstance(item, dict):
                raise ErroForgeServidor(f"item de webhook inválido na resposta de {repositorio}")
            itens.append(item)
    return itens


class Forge:
    """Fachada para o protocolo git e webhooks do forge."""

    def __init__(self, config: ConfigForge | None = None) -> None:
        cfg = config if config is not None else ConfigForge()
        self._git = cfg.git_bin
        self._gh = cfg.gh_bin
        self._timeout_s = cfg.timeout_s
        self._env = dict(os.environ if cfg.env is None else cfg.env)
        if cfg.urls_familias is not None:
            self._urls = {str(k): str(v) for k, v in cfg.urls_familias.items()}
        else:
            self._urls = _carregar_familias(cfg.familias_path, self._env)

    def _rodar_git(
        self,
        cwd: Path,
        args: Sequence[str],
        *,
        timeout_s: int | None = None,
    ) -> subprocess.CompletedProcess[str]:
        cmd = [self._git, "-C", str(cwd), *args]
        try:
            return subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                env=self._env,
                timeout=timeout_s or self._timeout_s,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ForgeIndisponivel(_limpar_credenciais(str(exc))) from exc

    def _rodar_gh(self, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                [self._gh, *args],
                capture_output=True,
                text=True,
                check=False,
                env=self._env,
                timeout=self._timeout_s,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ForgeIndisponivel(_limpar_credenciais(str(exc))) from exc

    def url_repositorio(self, repositorio: str) -> str:
        """Resolve a URL do repositório exclusivamente pelo registro de famílias."""
        url = self._urls.get(repositorio, "").strip()
        if not url:
            raise ErroDev(
                2,
                "repositorio-sem-ficha",
                DetalheErro(
                    onde="repositorio",
                    recebido=repositorio,
                    regra="O repositório precisa constar na projeção de famílias da casa (Política 0012).",
                    cura=f"Confira o nome ou fiche 'repositorio:{repositorio}' na Olaria.",
                    proximo="dev listar",
                ),
            )
        return url

    def tem_repositorio(self, repositorio: str) -> bool:
        """Indica se o repositório está declarado no registro de famílias."""
        return bool(self._urls.get(repositorio, "").strip())

    def clonar_base(self, repositorio: str, destino: Path) -> str:
        """Clona o repositório do forge como clone base destacado em `origin/main`."""
        url = self.url_repositorio(repositorio)
        destino.parent.mkdir(parents=True, exist_ok=True)
        try:
            proc = subprocess.run(
                [self._git, "clone", "--no-checkout", url, str(destino)],
                capture_output=True,
                text=True,
                check=False,
                env=self._env,
                timeout=self._timeout_s,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ForgeIndisponivel(_limpar_credenciais(str(exc))) from exc
        if proc.returncode != 0:
            raise ForgeIndisponivel(_limpar_credenciais(proc.stderr.strip() or proc.stdout.strip()))

        ponta = self.buscar_main(destino, repositorio)
        det = self._rodar_git(destino, ["checkout", "-q", "--detach", ponta])
        if det.returncode != 0:
            raise ErroForgeServidor(_limpar_credenciais(det.stderr.strip()))
        return ponta

    def buscar_main(self, repo_dir: Path, repositorio: str) -> str:
        """Busca as referências do forge usando a URL do registro e devolve o sha de `origin/main`."""
        url = self.url_repositorio(repositorio)
        proc = self._rodar_git(
            repo_dir,
            ["fetch", "--prune", url, "+refs/heads/*:refs/remotes/origin/*"],
        )
        if proc.returncode != 0:
            raise ForgeIndisponivel(_limpar_credenciais(proc.stderr.strip() or proc.stdout.strip()))
        rev = self._rodar_git(repo_dir, ["rev-parse", "--verify", "refs/remotes/origin/main^{commit}"])
        if rev.returncode != 0:
            raise ForgeIndisponivel(f"sem refs/remotes/origin/main após fetch de {repositorio}")
        return rev.stdout.strip()

    def ponta_main_remota(self, repo_dir: Path, repositorio: str) -> str:
        """Consulta no forge o sha atual de `refs/heads/main` sem alterar referências locais."""
        url = self.url_repositorio(repositorio)
        proc = self._rodar_git(repo_dir, ["ls-remote", url, "refs/heads/main"])
        if proc.returncode != 0:
            raise ForgeIndisponivel(_limpar_credenciais(proc.stderr.strip() or proc.stdout.strip()))
        for linha in proc.stdout.splitlines():
            partes = linha.split()
            if (
                len(partes) >= _MIN_PARTES_LS_REMOTE
                and partes[1] == "refs/heads/main"
                and _PADRAO_SHA.match(partes[0])
            ):
                return partes[0]
        raise ForgeIndisponivel(f"refs/heads/main não encontrada no forge para {repositorio}")

    def empurrar_sha(
        self,
        repo_dir: Path,
        repositorio: str,
        sha: str,
        ramo_destino: str,
        *,
        forcar: bool = False,
    ) -> str:
        """Empurra um sha de commit para um ramo no forge com `--no-verify`.

        Nunca força push em `refs/heads/main` (regra 4420.r4).
        """
        destino_limpo = ramo_destino.strip()
        ref_completa = (
            destino_limpo
            if destino_limpo.startswith("refs/heads/")
            else f"refs/heads/{destino_limpo}"
        )

        if forcar and eh_ref_main(ref_completa):
            raise ErroDev(
                3,
                "destino-proibido",
                DetalheErro(
                    onde="forge empurrar",
                    recebido=ref_completa,
                    regra="politica:0009-uma-release-montada-da-main: a main anda apenas em avanço direto e nunca aceita push forçado.",
                    cura="Refaça a mudança sobre a main atual antes de mesclar ou reverta por novo commit na main.",
                    proximo=f"dev sincronizar bancada {repositorio} <card>",
                ),
            )

        url = self.url_repositorio(repositorio)
        refspec = f"+{sha}:{ref_completa}" if forcar else f"{sha}:{ref_completa}"
        proc = self._rodar_git(repo_dir, ["push", "--no-verify", url, refspec])
        if proc.returncode == 0:
            nome_curto = ref_completa.removeprefix("refs/heads/")
            self._rodar_git(repo_dir, ["update-ref", f"refs/remotes/origin/{nome_curto}", sha])
            return sha

        erro_txt = _limpar_credenciais((proc.stderr or proc.stdout or "").strip())
        if eh_ref_main(ref_completa) and _parece_nao_ff(erro_txt):
            raise MainAndou(erro_txt)
        if _parece_erro_rede(erro_txt):
            raise ForgeIndisponivel(erro_txt)
        raise ErroForgeServidor(erro_txt)

    def empurrar_resgate(
        self,
        repo_dir: Path,
        repositorio: str,
        sha: str,
        ramo_resgate: str,
    ) -> str:
        """Empurra um ramo de resgate (`wip/...`) com `--no-verify`."""
        return self.empurrar_sha(repo_dir, repositorio, sha, ramo_resgate, forcar=True)

    def apagar_ramo_remoto(self, repo_dir: Path, repositorio: str, ramo: str) -> None:
        """Apaga um ramo remoto no forge, preservando sempre `main` e `master`."""
        limpo = ramo.strip().removeprefix("refs/heads/").removeprefix("origin/")
        if limpo in ("main", "master", ""):
            raise ErroDev(
                3,
                "destino-proibido",
                DetalheErro(
                    onde="forge apagar-ramo",
                    recebido=ramo,
                    regra="politica:0009-uma-release-montada-da-main: a referência principal nunca pode ser apagada no forge.",
                    cura="Informe um ramo de card ou de resgate.",
                ),
            )
        url = self.url_repositorio(repositorio)
        proc = self._rodar_git(repo_dir, ["push", "--no-verify", url, "--delete", limpo])
        if proc.returncode == 0:
            self._rodar_git(repo_dir, ["update-ref", "-d", f"refs/remotes/origin/{limpo}"])
            return
        erro_txt = _limpar_credenciais((proc.stderr or proc.stdout or "").strip())
        if "remote ref does not exist" in erro_txt.lower():
            return
        if _parece_erro_rede(erro_txt):
            raise ForgeIndisponivel(erro_txt)
        raise ErroForgeServidor(erro_txt)

    def repositorios_github(self) -> list[str]:
        """Devolve em ordem alfabética os repositórios de `familias.json` com slug GitHub."""
        return sorted(
            nome
            for nome, url in self._urls.items()
            if isinstance(url, str) and _extrair_slug_github(url)
        )

    def _slug_github(self, repositorio: str) -> str:
        slug = _extrair_slug_github(self.url_repositorio(repositorio))
        if not slug:
            raise ForgeIndisponivel(f"URL sem slug GitHub para webhooks: {repositorio}")
        return slug

    def listar_webhooks(self, repositorio: str) -> list[dict[str, Any]]:
        """Lista webhooks cadastrados no forge para o repositório, paginando a resposta."""
        slug = self._slug_github(repositorio)
        proc = self._rodar_gh(["api", "--paginate", f"repos/{slug}/hooks"])
        if proc.returncode != 0:
            raise ForgeIndisponivel(_limpar_credenciais(proc.stderr.strip() or proc.stdout.strip()))
        return _decodificar_lista_webhooks(proc.stdout or "", repositorio)

    def apagar_webhook(self, repositorio: str, webhook_id: str) -> None:
        """Apaga um webhook pelo identificador no forge."""
        slug = self._slug_github(repositorio)
        proc = self._rodar_gh(["api", "-X", "DELETE", f"repos/{slug}/hooks/{webhook_id}"])
        if proc.returncode == 0:
            return
        err = _limpar_credenciais(proc.stderr.strip() or proc.stdout.strip())
        if "404" in err or "not found" in err.lower():
            raise ErroDev(
                1,
                "webhook-inexistente",
                DetalheErro(
                    onde="dev apagar",
                    recebido=f"webhook:{webhook_id}",
                    regra="O webhook informado precisa existir no repositório no forge.",
                    cura=f"Liste os webhooks de '{repositorio}' antes de apagar.",
                    proximo=f"dev listar repositorio:{repositorio} webhook",
                ),
            )
        raise ForgeIndisponivel(err)
