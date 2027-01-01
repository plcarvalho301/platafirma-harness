# componente: componente:verbo-repo
"""Saneamento determinístico e idempotente de clones base, bancadas e ramos remotos (#4499.t3).

Regras cumpridas:
- Nenhuma remoção ou limpeza ocorre sem preservar antes eventuais sobras ou commits fora da `main` em ramo de resgate `wip/...` no forge.
- A `main` nunca sai; em repositório direto em `main`, worktrees legadas fora de `main` (como `sessao/*`) saem com resgate, e `--tudo` limpa a árvore fixa `main` de volta a `origin/main` após salvar sobras em `wip/...`.
- Como a `main` anda apenas em avanço direto, ancestralidade direta em `origin/main` basta
  para reconhecer bancada ou ramo já entregues; com `--tudo`, bancadas vivas também saem com resgate.
- Pasta solta declarada nunca sai: o clone ou a bancada que toca uma fica como está.
- Com `--relatar`, apenas relata pendências sem modificar disco ou forge.
- Bancada viva cujo card já fechou, ou que o rastreador não conhece, sai marcada na linha dela, sem ser recolhida.
"""
from __future__ import annotations

import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rastreador.cliente import ClienteRastreador, ErroAPI
from rastreador.estagio import SituacaoCard, ler_situacao, referencia_de_card

from .bancada import (
    ResultadoOperacao,
    ServicoBancada,
    criar_commit_resgate,
)
from .portas import DetalheErro, ErroDev, ErroForgeServidor, ForgeIndisponivel

_MIN_CAMPOS_REF_REMOTA = 3
_SEGUNDOS_POR_DIA = 86400
_PRAZO_RASTREADOR_S = 2.0
_PREFIXOS_RAMO_DE_CARD = ("fabrica/", "teste/")


@dataclass
class _ResumoSaneamento:
    acoes: list[str] = field(default_factory=list)
    vivas: list[str] = field(default_factory=list)
    incidentes: list[str] = field(default_factory=list)
    removidas: int = 0
    orfas_movidas: int = 0
    caches_destacados: int = 0
    remotos_apagados: int = 0


@dataclass(frozen=True, slots=True)
class _ContextoRepo:
    repo: str
    base: Path
    ponta_main: str
    relatar: bool
    agora: int
    resumo: _ResumoSaneamento
    tudo: bool = False
    ramos_resgatados: set[str] = field(default_factory=set)


@dataclass(frozen=True, slots=True)
class _EstadoWorktree:
    wt_path: Path
    ramo: str
    head: str
    sujo: bool
    ancestral: bool

    @property
    def fora_da_main(self) -> bool:
        return bool(self.head) and not self.ancestral


def _listar_worktrees_git(bancada: ServicoBancada, base: Path) -> dict[Path, str]:
    proc = bancada._git_cmd(base, ["worktree", "list", "--porcelain"])
    if proc.returncode != 0:
        return {}
    mapa: dict[Path, str] = {}
    atual_path: Path | None = None
    atual_branch = ""
    for linha in (*proc.stdout.splitlines(), ""):
        if not linha.strip():
            if atual_path is not None:
                mapa[atual_path.resolve()] = atual_branch
            atual_path = None
            atual_branch = ""
            continue
        if linha.startswith("worktree "):
            atual_path = Path(linha.removeprefix("worktree ").strip())
        elif linha.startswith("branch "):
            atual_branch = linha.removeprefix("branch ").strip().removeprefix("refs/heads/")
    return mapa


def _eh_worktree_orfa(pasta: Path) -> bool:
    git_entry = pasta / ".git"
    if not git_entry.is_file():
        return False
    texto = git_entry.read_text(encoding="utf-8", errors="replace").strip()
    if not texto.startswith("gitdir:"):
        return True
    alvo = texto.removeprefix("gitdir:").strip()
    gitdir = Path(alvo) if Path(alvo).is_absolute() else (pasta / alvo)
    return not gitdir.is_dir()


class ServicoSaneamento:
    """Camada de serviço do ato `dev sanear`."""

    def __init__(self, *, bancada: ServicoBancada, rastreador: ClienteRastreador | None = None) -> None:
        self.bancada = bancada
        self._rastreador = rastreador
        self._situacoes: dict[str, SituacaoCard | None] = {}

    def _marca_do_card(self, ramo: str) -> str:
        """Marca a bancada viva cujo card já fechou ou que o rastreador não conhece; vazio nos outros casos.

        É só aviso: a bancada segue viva. Com o rastreador mudo, a linha sai sem marca.
        """
        prefixo = next((p for p in _PREFIXOS_RAMO_DE_CARD if ramo.startswith(p)), None)
        ref = referencia_de_card(ramo.removeprefix(prefixo)) if prefixo else None
        if ref is None:
            return ""
        if ref not in self._situacoes:
            try:
                if self._rastreador is None:
                    self._rastreador = ClienteRastreador(prazo_s=_PRAZO_RASTREADOR_S)
                self._situacoes[ref] = ler_situacao(self._rastreador, ref)
            except (ErroAPI, OSError):
                return ""
        situacao = self._situacoes[ref]
        if situacao is None:
            return f" · card {ref} sem registro no rastreador"
        if not situacao.aberto:
            return f" · card {situacao.chave} fechado em {situacao.estado}"
        return ""

    def _repos_alvo(self, repositorio: str | None) -> list[str]:
        if repositorio:
            base = self.bancada.clone_base(repositorio)
            if not base.exists():
                raise ErroDev(
                    1,
                    "repositorio-inexistente",
                    DetalheErro(
                        onde="dev sanear",
                        recebido=repositorio,
                        regra="O repositório pedido precisa existir na raiz da bancada.",
                        cura="Confira o nome do repositório ou rode dev sanear sem filtro.",
                        proximo="dev sanear --relatar",
                    ),
                )
            return [repositorio]
        if not self.bancada.raiz.is_dir():
            return []
        return [
            item.name
            for item in sorted(self.bancada.raiz.iterdir())
            if item.is_dir() and item.name != "wt" and not item.name.startswith(".") and (item / ".git").exists()
        ]

    def _empurrar_sobras_wip(self, ctx: _ContextoRepo, dir_git: Path, sufixo: str, mensagem: str) -> str:
        resgate_sha = criar_commit_resgate(
            dir_git,
            git_bin=self.bancada._git,
            env=self.bancada._env,
            mensagem=mensagem,
            forcar_commit=True,
        )
        carimbo = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        ramo_resgate = f"wip/{self.bancada.cadeira}/{sufixo}-{carimbo}"
        self.bancada.forge.empurrar_resgate(dir_git, ctx.repo, resgate_sha, ramo_resgate)
        ctx.ramos_resgatados.add(ramo_resgate)
        return ramo_resgate

    def _sanear_cache(self, ctx: _ContextoRepo) -> None:
        ramo_p = self.bancada._git_cmd(ctx.base, ["symbolic-ref", "--short", "HEAD"])
        ramo = ramo_p.stdout.strip() if ramo_p.returncode == 0 else "HEAD"
        head = self.bancada._git_cmd(ctx.base, ["rev-parse", "HEAD"]).stdout.strip()
        sujo = bool(self.bancada._git_cmd(ctx.base, ["status", "--porcelain"]).stdout.strip())
        if not sujo and ramo == "HEAD" and head == ctx.ponta_main:
            return
        if ctx.relatar:
            ctx.resumo.acoes.append(f"{ctx.repo} cache: relataria destacar em origin/main (atual {ramo} @ {head[:7]})")
            return
        fora_da_main = (
            self.bancada._git_cmd(ctx.base, ["merge-base", "--is-ancestor", head, ctx.ponta_main]).returncode != 0
        )
        ramo_resgate = ""
        if sujo or fora_da_main:
            ramo_resgate = self._empurrar_sobras_wip(
                ctx,
                ctx.base,
                f"cache-{ctx.repo}",
                f"wip: resgate do clone base {ctx.repo}",
            )
        if self.bancada._git_cmd(ctx.base, ["checkout", "-q", "--detach", ctx.ponta_main]).returncode != 0:
            ctx.resumo.incidentes.append(f"{ctx.repo} cache: falha ao destacar em origin/main")
            return
        ctx.resumo.caches_destacados += 1
        extra = f" (salvo em {ramo_resgate})" if ramo_resgate else ""
        ctx.resumo.acoes.append(f"{ctx.repo} cache: destacado em origin/main {ctx.ponta_main[:7]}{extra}")

    def _sanear_orfas(self, ctx: _ContextoRepo) -> None:
        wt_repo = self.bancada.raiz / "wt" / ctx.repo
        if not wt_repo.is_dir():
            return
        for pasta in sorted(wt_repo.iterdir()):
            if not pasta.is_dir() or pasta.name.startswith(".") or self.bancada.pasta_declarada_em(pasta):
                continue
            if _eh_worktree_orfa(pasta):
                self._tratar_orfa(ctx, pasta)

    def _tratar_orfa(self, ctx: _ContextoRepo, pasta: Path) -> None:
        if ctx.relatar:
            ctx.resumo.acoes.append(f"{ctx.repo} órfã {pasta.name}: relataria mover para wt/.orfas")
            return
        carimbo = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        destino_orfa = self.bancada.raiz / "wt" / ".orfas" / f"{ctx.repo}-{pasta.name}-{carimbo}"
        destino_orfa.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(pasta), str(destino_orfa))
        ramo = f"sessao/{pasta.name}" if self.bancada.eh_direto_em_main(ctx.repo) else f"fabrica/{pasta.name}"
        rem_ref = f"refs/remotes/origin/{ramo}"
        origem = (
            rem_ref
            if self.bancada._git_cmd(ctx.base, ["rev-parse", "--verify", "--quiet", rem_ref]).returncode == 0
            else ctx.ponta_main
        )
        self.bancada._git_cmd(ctx.base, ["worktree", "add", "-B", ramo, str(pasta), origem])
        ctx.resumo.orfas_movidas += 1
        ctx.resumo.acoes.append(f"{ctx.repo} órfã {pasta.name}: movida para {destino_orfa.name} e recriada")

    def _inspecionar_worktree(self, ctx: _ContextoRepo, wt_path: Path, ramo: str) -> _EstadoWorktree:
        head = self.bancada._git_cmd(wt_path, ["rev-parse", "--verify", "HEAD^{commit}"]).stdout.strip()
        sujo = bool(self.bancada._git_cmd(wt_path, ["status", "--porcelain"]).stdout.strip())
        ancestral = (
            bool(head)
            and self.bancada._git_cmd(ctx.base, ["merge-base", "--is-ancestor", head, ctx.ponta_main]).returncode == 0
        )
        return _EstadoWorktree(wt_path=wt_path, ramo=ramo, head=head, sujo=sujo, ancestral=ancestral)

    def _remover_worktree(self, ctx: _ContextoRepo, wt: _EstadoWorktree, *, salvar_resgate: bool, motivo: str) -> None:
        rotulo_ramo = wt.ramo or "HEAD destacado"
        if ctx.relatar:
            ctx.resumo.acoes.append(
                f"{ctx.repo} {wt.wt_path.name} ({rotulo_ramo}): relataria remover ({motivo})"
            )
            return
        ramo_resgate = ""
        if salvar_resgate:
            ramo_resgate = self._empurrar_sobras_wip(
                ctx,
                wt.wt_path,
                wt.wt_path.name,
                f"wip: sobras ao sanear {ctx.repo} {wt.wt_path.name}",
            )
        if self.bancada._git_cmd(ctx.base, ["worktree", "remove", "--force", str(wt.wt_path)]).returncode != 0:
            shutil.rmtree(wt.wt_path, ignore_errors=True)
            self.bancada._git_cmd(ctx.base, ["worktree", "prune"])
        if wt.ramo:
            self.bancada._git_cmd(ctx.base, ["branch", "-D", wt.ramo])
        ctx.resumo.removidas += 1
        extra = f" (sobras em {ramo_resgate})" if ramo_resgate else ""
        ctx.resumo.acoes.append(f"{ctx.repo} {wt.wt_path.name} ({rotulo_ramo}): removida{extra}")

    def _recolher_worktree(
        self,
        ctx: _ContextoRepo,
        wt: _EstadoWorktree,
        vivos: set[str],
        *,
        motivo: str,
    ) -> None:
        self._remover_worktree(ctx, wt, salvar_resgate=wt.sujo or wt.fora_da_main, motivo=motivo)
        if ctx.relatar and wt.ramo:
            vivos.add(wt.ramo)

    def _sanear_main_direta(self, ctx: _ContextoRepo, wt: _EstadoWorktree) -> None:
        if not ctx.tudo:
            ctx.resumo.vivas.append(f"{ctx.repo} {wt.wt_path.name} (main): viva (direto em main)")
            return
        if not wt.sujo and wt.head == ctx.ponta_main:
            return
        if ctx.relatar:
            ctx.resumo.acoes.append(
                f"{ctx.repo} {wt.wt_path.name} (main): relataria limpar para origin/main (--tudo)"
            )
            return
        ramo_resgate = ""
        if wt.sujo or wt.fora_da_main:
            ramo_resgate = self._empurrar_sobras_wip(
                ctx,
                wt.wt_path,
                f"{ctx.repo}-main",
                f"wip: sobras ao sanear {ctx.repo} main",
            )
        reset_p = self.bancada._git_cmd(wt.wt_path, ["reset", "--hard", ctx.ponta_main])
        clean_p = self.bancada._git_cmd(wt.wt_path, ["clean", "-fd"]) if reset_p.returncode == 0 else reset_p
        if clean_p.returncode != 0:
            ctx.resumo.incidentes.append(f"{ctx.repo} {wt.wt_path.name}: falha ao limpar main para origin/main")
            return
        if not self.bancada._arvore_do_grupo_escritor(wt.wt_path):
            self.bancada._abrir_escrita_ao_grupo(wt.wt_path)
        extra = f" (sobras em {ramo_resgate})" if ramo_resgate else ""
        ctx.resumo.acoes.append(f"{ctx.repo} {wt.wt_path.name} (main): limpa em origin/main {ctx.ponta_main[:7]}{extra}")

    def _registrar_viva(self, ctx: _ContextoRepo, wt: _EstadoWorktree, vivos: set[str]) -> None:
        if wt.ramo:
            vivos.add(wt.ramo)
        atras = self.bancada._git_cmd(wt.wt_path, ["rev-list", "--count", f"HEAD..{ctx.ponta_main}"]).stdout.strip() or "0"
        frente = self.bancada._git_cmd(wt.wt_path, ["rev-list", "--count", f"{ctx.ponta_main}..HEAD"]).stdout.strip() or "0"
        rotulo_ramo = wt.ramo or "HEAD destacado"
        marca = self._marca_do_card(wt.ramo)
        ctx.resumo.vivas.append(f"{ctx.repo} {wt.wt_path.name} ({rotulo_ramo}): viva (+{frente}/-{atras}){marca}")

    def _sanear_uma_worktree(self, ctx: _ContextoRepo, wt_path: Path, ramo: str, vivos: set[str]) -> None:
        if not wt_path.exists():
            if not ctx.relatar:
                self.bancada._git_cmd(ctx.base, ["worktree", "prune"])
            return
        pasta = self.bancada.pasta_declarada_em(wt_path)
        if pasta:
            if ramo:
                vivos.add(ramo)
            ctx.resumo.vivas.append(f"{ctx.repo} {wt_path.name}: intocada (pasta:{pasta} declarada)")
            return
        wt = self._inspecionar_worktree(ctx, wt_path, ramo)
        if self.bancada.eh_direto_em_main(ctx.repo):
            if ramo == "main":
                vivos.add(ramo)
                self._sanear_main_direta(ctx, wt)
                return
            self._recolher_worktree(ctx, wt, vivos, motivo="legada em repositório direto em main")
            return
        if ramo not in ("main", "master") and (wt.ancestral or ctx.tudo):
            motivo = "ancestral de origin/main" if wt.ancestral else "--tudo"
            self._recolher_worktree(ctx, wt, vivos, motivo=motivo)
            return
        self._registrar_viva(ctx, wt, vivos)

    def _sanear_worktrees(self, ctx: _ContextoRepo) -> set[str]:
        vivos: set[str] = set()
        base_real = ctx.base.resolve()
        for wt_path, ramo in sorted(_listar_worktrees_git(self.bancada, ctx.base).items()):
            if wt_path != base_real:
                self._sanear_uma_worktree(ctx, wt_path, ramo, vivos)
        return vivos

    def _ramo_padrao_remoto(self, base: Path) -> str | None:
        proc = self.bancada._git_cmd(base, ["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"])
        if proc.returncode != 0:
            return None
        alvo = proc.stdout.strip()
        if not alvo:
            return None
        return alvo.removeprefix("refs/remotes/origin/").removeprefix("origin/") or None

    def _sanear_remotos(self, ctx: _ContextoRepo, vivos: set[str]) -> None:
        dias_raw = self.bancada._env.get("PF_SANEAR_DIAS", "7").strip()
        try:
            dias = int(dias_raw)
        except ValueError:
            ctx.resumo.incidentes.append(f"{ctx.repo}: PF_SANEAR_DIAS inválido ({dias_raw})")
            return
        limite = ctx.agora - dias * _SEGUNDOS_POR_DIA
        ramo_padrao = self._ramo_padrao_remoto(ctx.base)
        protegidos = {"main", "master"}
        if ramo_padrao:
            protegidos.add(ramo_padrao)
        refs_p = self.bancada._git_cmd(
            ctx.base,
            ["for-each-ref", "--format=%(refname:short) %(objectname) %(committerdate:unix)", "refs/remotes/origin"],
        )
        for linha in refs_p.stdout.splitlines():
            partes = linha.split()
            if len(partes) < _MIN_CAMPOS_REF_REMOTA:
                continue
            ref_curta, sha, ts_str = partes[0], partes[1], partes[2]
            if ref_curta in ("origin", "origin/HEAD", "origin/main", "origin/master"):
                continue
            ramo = ref_curta.removeprefix("origin/")
            if ramo in protegidos or ramo in vivos:
                continue
            if not ts_str.isdigit():
                continue
            self._avaliar_remoto(ctx, (ramo, sha, int(ts_str)), limite=limite, dias=dias)

    def _avaliar_remoto(
        self,
        ctx: _ContextoRepo,
        ref_info: tuple[str, str, int],
        *,
        limite: int,
        dias: int,
    ) -> None:
        ramo, sha, ts = ref_info
        vencido = ts < limite
        ancestral = (
            not ramo.startswith("wip/")
            and self.bancada._git_cmd(ctx.base, ["merge-base", "--is-ancestor", sha, ctx.ponta_main]).returncode == 0
        )
        if not vencido and not ancestral:
            return
        motivo = "ancestral da main" if ancestral else f"parado > {dias}d"
        if ctx.relatar:
            ctx.resumo.acoes.append(f"{ctx.repo} origin/{ramo}: relataria apagar ({motivo}, {sha[:7]})")
            return
        try:
            self.bancada.forge.apagar_ramo_remoto(ctx.base, ctx.repo, ramo)
        except (ErroForgeServidor, ForgeIndisponivel, ErroDev) as exc:
            ctx.resumo.incidentes.append(f"{ctx.repo} origin/{ramo}: recusa ao apagar ({exc})")
            return
        ctx.resumo.remotos_apagados += 1
        ctx.resumo.acoes.append(f"{ctx.repo} origin/{ramo}: apagado ({motivo}, sha {sha})")

    def sanear(
        self,
        repositorio: str | None = None,
        *,
        relatar: bool = False,
        tudo: bool = False,
        agora: int | None = None,
    ) -> ResultadoOperacao:
        """Executa saneamento (ou apenas relata com `relatar=True`)."""
        repos = self._repos_alvo(repositorio)
        resumo = _ResumoSaneamento()
        ts_ref = int(time.time()) if agora is None else agora

        for repo in repos:
            base = self.bancada.clone_base(repo)
            pasta = self.bancada.pasta_declarada_em(base)
            if pasta:
                resumo.vivas.append(f"{repo}: intocado (pasta:{pasta} declarada)")
                continue
            if self.bancada._git_cmd(base, ["rev-parse", "--git-dir"]).returncode != 0:
                resumo.incidentes.append(f"{repo}: .git corrompido — nada alterado")
                continue
            try:
                ponta_main = self.bancada.forge.buscar_main(base, repo)
            except ForgeIndisponivel as exc:
                resumo.incidentes.append(f"{repo}: fetch falhou ({exc}) — nada alterado")
                continue

            ctx = _ContextoRepo(
                repo=repo,
                base=base,
                ponta_main=ponta_main,
                relatar=relatar,
                agora=ts_ref,
                resumo=resumo,
                tudo=tudo,
            )
            self._sanear_cache(ctx)
            self._sanear_orfas(ctx)
            vivos = self._sanear_worktrees(ctx)
            self._sanear_remotos(ctx, vivos | ctx.ramos_resgatados)

        if resumo.incidentes:
            raise ErroDev(
                5,
                "indeterminavel",
                DetalheErro(
                    onde="dev sanear",
                    recebido="; ".join(resumo.incidentes),
                    regra="Clone corrompido ou fetch falho interrompe o saneamento sem mutação destrutiva.",
                    cura="Abra incidente na TI para inspecionar os repositórios sinalizados.",
                    proximo="dev sanear --relatar",
                ),
            )

        modo = "relato" if relatar else "saneado"
        primeira = (
            f"{modo}: {len(repos)} repo(s) · {resumo.removidas} removida(s) · "
            f"{resumo.orfas_movidas} órfã(s) · {resumo.caches_destacados} cache(s) · "
            f"{resumo.remotos_apagados} remoto(s)"
        )
        dados: dict[str, Any] = {
            "relatar": relatar,
            "tudo": tudo,
            "repos": repos,
            "removidas": resumo.removidas,
            "orfas_movidas": resumo.orfas_movidas,
            "caches_destacados": resumo.caches_destacados,
            "remotos_apagados": resumo.remotos_apagados,
            "acoes": resumo.acoes,
            "vivas": resumo.vivas,
        }
        return ResultadoOperacao(primeira_linha=primeira, linhas=(*resumo.acoes, *resumo.vivas), dados=dados)
