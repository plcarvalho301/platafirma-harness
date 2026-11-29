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
_REFS_MAIN = frozenset({"main", "refs/heads/main", "origin/main"})
_MIN_PARTES_LS_REMOTE = 2
_MIN_PARTES_PORCELAIN = 2
_MIN_POSICIONAIS_REBASE_ALVO = 2
_FLAGS_REBASE_COM_VALOR = frozenset({
    "-s",
    "--strategy",
    "-X",
    "--strategy-option",
    "-S",
    "--gpg-sign",
    "-x",
    "--exec",
    "--empty",
    "--reapply-cherry-picks",
})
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


def _destinos_explicitos_push(tokens: Sequence[str]) -> list[str]:
    """Detecta tentativas explícitas de tocar ou apagar a `main` nos argumentos de `push`."""
    destinos: list[str] = []
    tem_delete = any(t in ("-d", "--delete") for t in tokens)
    for tok in tokens:
        if tok in ("--all", "--mirror"):
            destinos.append("refs/heads/main")
            continue
        if tok.startswith("-"):
            continue
        if ":" in tok:
            _, dst = tok.split(":", 1)
            if eh_ref_main(dst):
                destinos.append("refs/heads/main")
        elif eh_ref_main(tok):
            destinos.append("refs/heads/main")
    if tem_delete and any(eh_ref_main(t) for t in tokens if not t.startswith("-")):
        destinos.append("refs/heads/main")
    return destinos


def _extrair_posicionais_rebase(args: Sequence[str]) -> list[str]:
    """Extrai os argumentos posicionais de `git rebase`, pulando opções com valor."""
    posicionais: list[str] = []
    i = 0
    lista = list(args)
    while i < len(lista):
        tok = lista[i]
        if tok == "--":
            posicionais.extend(lista[i + 1 :])
            break
        if tok == "--onto" or tok in _FLAGS_REBASE_COM_VALOR:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        posicionais.append(tok)
        i += 1
    return posicionais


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
                2,
                "destino-proibido",
                DetalheErro(
                    onde="forge empurrar",
                    recebido=ref_completa,
                    regra="A main anda apenas em avanço direto e nunca aceita push forçado (regra 4420.r4).",
                    cura="Refaça a mudança sobre a main atual antes de mesclar.",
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
                2,
                "destino-proibido",
                DetalheErro(
                    onde="forge apagar-ramo",
                    recebido=ramo,
                    regra="A referência principal nunca pode ser apagada no forge.",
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

    def _destino_implicito_ramo_atual(self, repo_dir: Path) -> list[str]:
        up = self._rodar_git(repo_dir, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])
        if up.returncode == 0 and eh_ref_main(up.stdout.strip()):
            return ["refs/heads/main"]
        atual = self._rodar_git(repo_dir, ["symbolic-ref", "--short", "HEAD"])
        if atual.returncode == 0 and eh_ref_main(atual.stdout.strip()):
            return ["refs/heads/main"]
        return []

    def destinos_push(
        self,
        repo_dir: Path,
        repositorio: str,
        args_push: Sequence[str],
    ) -> list[str]:
        """Resolve os destinos efetivos de um `git push` pelo ensaio `--dry-run --porcelain`."""
        tokens = list(args_push)
        explicitos = _destinos_explicitos_push(tokens)
        if explicitos:
            return explicitos

        tem_posicional = any(not t.startswith("-") for t in tokens)
        if not tem_posicional and self._urls.get(repositorio, "").strip():
            implicitos = self._destino_implicito_ramo_atual(repo_dir)
            if implicitos:
                return implicitos

        proc = self._rodar_git(repo_dir, ["push", "--dry-run", "--porcelain", "--no-verify", *tokens])
        if proc.returncode != 0:
            # Sem o ensaio não se prova que o destino não é a main: recusa antes do push real.
            raise ErroDev(
                2,
                "destino-proibido",
                DetalheErro(
                    onde="dev git push",
                    recebido=_limpar_credenciais((proc.stderr or proc.stdout or "").strip())[:200],
                    regra="O push só sai depois de o ensaio --dry-run dizer os destinos, e o ensaio falhou.",
                    cura="Corrija os argumentos do push ou empurre o ramo do card pelo ato próprio.",
                    proximo=f"dev empurrar bancada {repositorio} <card>",
                ),
            )
        destinos: list[str] = []
        for linha in proc.stdout.splitlines():
            partes = linha.split("\t")
            if len(partes) < _MIN_PARTES_PORCELAIN:
                continue
            refspec = partes[1]
            _, _, dst = refspec.partition(":")
            destinos.append((dst or refspec).strip())
        return destinos

    def destino_merge_ou_rebase(
        self,
        repo_dir: Path,
        subcomando: str,
        args: Sequence[str],
    ) -> str | None:
        """Resolve qual ramo `merge` ou `rebase` vai reescrever."""
        cur = self._rodar_git(repo_dir, ["symbolic-ref", "--short", "HEAD"])
        ramo_atual = cur.stdout.strip() if cur.returncode == 0 else None
        if subcomando == "merge":
            return ramo_atual
        if subcomando == "rebase":
            posicionais = _extrair_posicionais_rebase(args)
            if len(posicionais) >= _MIN_POSICIONAIS_REBASE_ALVO:
                return posicionais[1]
            return ramo_atual
        return None

    def _slug_github(self, repositorio: str) -> str:
        url = self.url_repositorio(repositorio)
        casou = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", url)
        if not casou:
            raise ForgeIndisponivel(f"URL sem slug GitHub para webhooks: {repositorio}")
        return casou.group(1)

    def listar_webhooks(self, repositorio: str) -> list[dict[str, Any]]:
        """Lista webhooks cadastrados no forge para o repositório."""
        slug = self._slug_github(repositorio)
        proc = self._rodar_gh(["api", f"repos/{slug}/hooks"])
        if proc.returncode != 0:
            raise ForgeIndisponivel(_limpar_credenciais(proc.stderr.strip() or proc.stdout.strip()))
        dados = json.loads(proc.stdout or "[]")
        return dados if isinstance(dados, list) else []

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
