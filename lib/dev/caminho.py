# componente: componente:verbo-repo
"""Caminho da mudança até a `main`: `sincronizar`, `base` e `mesclar` (#4499.t4).

Regras cumpridas:
- Nenhum portão de guarda embutido no verbo `dev` (referência da esteira, Políticas 0004 e 0007):
  o julgamento pertence exclusivamente às guardas nos laços do pipeline `esteira` via `ops`.
- `base` e `mesclar` leem sempre o `sha` do commit na ponta da bancada (regra 4420.r29).
- A `main` anda somente em avanço direto (`fast-forward`), e a repetição converge de forma idempotente.
- Conflitos de rebase resolvidos com `dev gravar` ou `dev retirar` são marcados automaticamente
  no índice na retomada de `dev sincronizar` (DT #1570).
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from .bancada import (
    ResultadoOperacao,
    ServicoBancada,
    _limpar_card,
    criar_commit_resgate,
    tem_marcadores_conflito,
)
from .portas import (
    DetalheErro,
    ErroDev,
    MainAndou,
    Passes,
)
from .trava_testes import exigir_diff_ok, validar_mudancas_ramo


@dataclass(frozen=True, slots=True)
class _AlvoFecho:
    repositorio: str
    card: str
    wt: Path
    ramo: str
    pedido: str | None


class ServicoCaminho:
    """Camada de serviço das operações `sincronizar`, `base` e `mesclar`."""

    def __init__(
        self,
        *,
        bancada: ServicoBancada,
        passes: Passes | None = None,
        hoje: date | None = None,
    ) -> None:
        self.bancada = bancada
        self.passes = passes
        self._hoje = hoje

    def _garantir_regime_codigo(self, ato: str, repositorio: str) -> None:
        if self.bancada.eh_direto_em_main(repositorio):
            raise ErroDev(
                2,
                "operacao-fora-do-regime",
                DetalheErro(
                    onde=f"dev {ato}",
                    recebido=repositorio,
                    regra=f"O ato '{ato}' não se aplica ao regime direto de {repositorio}.",
                    cura=f"Publique diretamente por 'dev empurrar bancada {repositorio}'.",
                    proximo=f"dev empurrar bancada {repositorio}",
                ),
            )

    def _arvore_rastreada_suja(self, wt: Path) -> bool:
        st = self.bancada._git_cmd(wt, ["status", "--porcelain", "--untracked-files=no"])
        return bool(st.stdout.strip())

    def _dir_rebase(self, wt: Path) -> Path | None:
        for nome in ("rebase-merge", "rebase-apply"):
            p = self.bancada._git_cmd(wt, ["rev-parse", "--git-path", nome]).stdout.strip()
            if p:
                caminho = Path(p) if Path(p).is_absolute() else (wt / p)
                if caminho.is_dir():
                    return caminho
        return None

    def _conflitos_pendentes(self, wt: Path) -> list[str]:
        out = self.bancada._git_cmd(wt, ["diff", "--name-only", "--diff-filter=U"]).stdout
        return [linha.strip() for linha in out.splitlines() if linha.strip()]

    def _marcar_conflitos_resolvidos(self, wt: Path) -> list[str]:
        """Marca no índice arquivos UU/DD/UD/DU já resolvidos (sem marcadores ou removidos, DT #1570)."""
        pendentes = self._conflitos_pendentes(wt)
        for rel in pendentes:
            alvo = wt / rel
            if not alvo.exists():
                self.bancada._git_cmd(wt, ["rm", "-f", "--", rel])
                continue
            try:
                texto = alvo.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if not tem_marcadores_conflito(texto):
                self.bancada._git_cmd(wt, ["add", "--", rel])
        return self._conflitos_pendentes(wt)

    def _retomar_sincronizar(
        self,
        repositorio: str,
        card: str,
        wt: Path,
        dir_reb: Path,
    ) -> ResultadoOperacao:
        del dir_reb
        conflitos = self._marcar_conflitos_resolvidos(wt)
        if conflitos:
            raise ErroDev(
                2,
                "conflito",
                DetalheErro(
                    onde="dev sincronizar",
                    recebido=", ".join(conflitos),
                    regra="Ainda há arquivos com marcadores de conflito não resolvidos na bancada.",
                    cura="Resolva os marcadores com dev gravar (ou remova com dev retirar) e repita dev sincronizar",
                    proximo=f"dev sincronizar bancada {repositorio} {card}",
                ),
            )
        cont = self.bancada._git_cmd(
            wt, ["-c", "core.editor=true", "-c", "commit.cleanup=scissors", "rebase", "--continue"]
        )
        if cont.returncode != 0:
            novos_conf = self._conflitos_pendentes(wt)
            raise ErroDev(
                2,
                "conflito",
                DetalheErro(
                    onde="dev sincronizar",
                    recebido=", ".join(novos_conf) or cont.stderr.strip(),
                    regra="Novo conflito ao retomar o refazer sobre a main.",
                    cura="Resolva os marcadores com dev gravar (ou remova com dev retirar) e repita dev sincronizar",
                    proximo=f"dev sincronizar bancada {repositorio} {card}",
                ),
            )
        sha_cand = self.bancada._git_cmd(wt, ["rev-parse", "HEAD"]).stdout.strip()
        ponta_main = self.bancada._git_cmd(wt, ["rev-parse", "origin/main"]).stdout.strip()
        _, ramo, _, _ = self.bancada._info_bancada(wt)
        ns = self.bancada._git_cmd(wt, ["diff", "--name-status", f"{ponta_main}..{sha_cand}"])
        validar_mudancas_ramo(
            ramo,
            exigir_diff_ok(ns, "sincronizar", f"{repositorio} {card}"),
            "sincronizar",
            card=_limpar_card(card),
        )
        return ResultadoOperacao(
            primeira_linha=sha_cand,
            linhas=(f"base_main: {ponta_main}",),
            dados={"sha": sha_cand, "base_main": ponta_main, "retomado": True},
        )

    def sincronizar(
        self,
        repositorio: str,
        card: str | None,
        *,
        pedido: str | None = None,
    ) -> ResultadoOperacao:
        """Refaz os commits do ramo sobre `origin/main` (sem portão embutido no verbo)."""
        self._garantir_regime_codigo("sincronizar", repositorio)
        if not card:
            raise ErroDev(2, "card-ausente", DetalheErro(onde="dev sincronizar", recebido=repositorio, regra="Informe a chave do item de trabalho: o número do card ou a chave do item da lousa."))
        limpo = _limpar_card(card)
        wt = self.bancada.resolver_bancada(repositorio, card)

        dir_reb = self._dir_rebase(wt)
        if dir_reb is not None:
            return self._retomar_sincronizar(repositorio, card, wt, dir_reb)

        if self._arvore_rastreada_suja(wt):
            raise ErroDev(
                2,
                "arvore-suja",
                DetalheErro(
                    onde="dev sincronizar",
                    recebido=f"{repositorio} {card}",
                    regra="Sincronizar exige bancada sem alterações rastreadas fora de commit.",
                    cura="Commite ou descarte as alterações antes de sincronizar.",
                    proximo=f"dev commitar bancada {repositorio} {card}",
                ),
            )

        if self.bancada.mudancas is not None and self.bancada.mudancas.estado(repositorio, limpo) == "julgada":
            self.bancada.mudancas.transitar(repositorio, limpo, "julgada", "escrita", pedido=pedido)

        ponta_main = self.bancada.forge.buscar_main(wt, repositorio)
        reb = self.bancada._git_cmd(wt, ["rebase", ponta_main])
        if reb.returncode != 0:
            conflitos = self._conflitos_pendentes(wt)
            raise ErroDev(
                2,
                "conflito",
                DetalheErro(
                    onde="dev sincronizar",
                    recebido=", ".join(conflitos) or reb.stderr.strip(),
                    regra="Conflito ao refazer os commits sobre origin/main; marcas preservadas na bancada.",
                    cura="Resolva os marcadores com dev gravar (ou remova com dev retirar) e repita dev sincronizar",
                    proximo=f"dev sincronizar bancada {repositorio} {card}",
                ),
            )

        sha_cand = self.bancada._git_cmd(wt, ["rev-parse", "HEAD"]).stdout.strip()
        _, ramo, _, _ = self.bancada._info_bancada(wt)
        ns = self.bancada._git_cmd(wt, ["diff", "--name-status", f"{ponta_main}..{sha_cand}"])
        validar_mudancas_ramo(
            ramo,
            exigir_diff_ok(ns, "sincronizar", f"{repositorio} {card}"),
            "sincronizar",
            card=limpo,
        )
        return ResultadoOperacao(
            primeira_linha=sha_cand,
            linhas=(f"base_main: {ponta_main}",),
            dados={"sha": sha_cand, "base_main": ponta_main, "retomado": False},
        )

    def base(
        self,
        repositorio: str,
        card: str | None,
        *,
        pedido: str | None = None,
    ) -> ResultadoOperacao:
        """Confirma que a `main` remota é ancestral do candidato e grava `julgada`."""
        self._garantir_regime_codigo("base", repositorio)
        if not card:
            raise ErroDev(2, "card-ausente", DetalheErro(onde="dev base", recebido=repositorio, regra="Informe a chave do item de trabalho: o número do card ou a chave do item da lousa."))
        limpo = _limpar_card(card)
        wt = self.bancada.resolver_bancada(repositorio, card)

        if self._arvore_rastreada_suja(wt):
            raise ErroDev(
                2,
                "arvore-suja",
                DetalheErro(
                    onde="dev base",
                    recebido=f"{repositorio} {card}",
                    regra="Confirmar a base exige bancada limpa.",
                    cura="Commite ou descarte as alterações antes de confirmar a base.",
                    proximo=f"dev commitar bancada {repositorio} {card}",
                ),
            )

        sha_cand = self.bancada._git_cmd(wt, ["rev-parse", "--verify", "HEAD^{commit}"]).stdout.strip()

        ponta_main_remota = self.bancada.forge.ponta_main_remota(wt, repositorio)
        eh_ancestral = (
            self.bancada._git_cmd(wt, ["merge-base", "--is-ancestor", ponta_main_remota, sha_cand]).returncode == 0
        )
        if not eh_ancestral:
            raise ErroDev(
                2,
                "main-andou",
                DetalheErro(
                    onde="dev base",
                    recebido=ponta_main_remota,
                    regra="A main no forge avançou desde a sincronização do commit candidato.",
                    cura="Sincronize novamente a bancada sobre a main atual.",
                    proximo=f"dev sincronizar bancada {repositorio} {card}",
                ),
            )

        if self.bancada.mudancas is not None:
            estado_atual = self.bancada.mudancas.estado(repositorio, limpo)
            if estado_atual != "julgada":
                self.bancada.mudancas.transitar(repositorio, limpo, estado_atual, "julgada", pedido=pedido)

        return ResultadoOperacao(
            primeira_linha=sha_cand,
            linhas=(f"base_main: {ponta_main_remota}", "estado: julgada"),
            dados={"sha": sha_cand, "base_main": ponta_main_remota, "estado": "julgada"},
        )

    def _concluir_pos_push(self, alvo: _AlvoFecho) -> str:
        limpo = _limpar_card(alvo.card)
        ramo_resgate = ""
        try:
            st = self.bancada._git_cmd(alvo.wt, ["status", "--porcelain"]).stdout.strip()
            if st:
                resgate_sha = criar_commit_resgate(
                    alvo.wt,
                    git_bin=self.bancada._git,
                    env=self.bancada._env,
                    mensagem=f"wip: sobras pós-mesclar {alvo.repositorio} {alvo.card}",
                )
                carimbo = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                ramo_resgate = f"wip/{limpo}-{carimbo}"
                self.bancada.forge.empurrar_resgate(alvo.wt, alvo.repositorio, resgate_sha, ramo_resgate)

            if self.bancada.mudancas is not None:
                estado_atual = self.bancada.mudancas.estado(alvo.repositorio, limpo)
                if estado_atual != "juntada":
                    self.bancada.mudancas.transitar(alvo.repositorio, limpo, estado_atual, "juntada", pedido=alvo.pedido)

            if alvo.ramo and alvo.ramo not in ("HEAD", "main", "master"):
                self.bancada.forge.apagar_ramo_remoto(alvo.wt, alvo.repositorio, alvo.ramo)

            base = self.bancada.clone_base(alvo.repositorio)
            if self.bancada._git_cmd(base, ["worktree", "remove", "--force", str(alvo.wt)]).returncode != 0:
                shutil.rmtree(alvo.wt, ignore_errors=True)
                self.bancada._git_cmd(base, ["worktree", "prune"])
            if alvo.ramo and alvo.ramo not in ("HEAD", "main", "master"):
                self.bancada._git_cmd(base, ["branch", "-D", alvo.ramo])
        except Exception as exc:
            proximo_cmd = f"dev mesclar bancada {alvo.repositorio} {alvo.card}"
            if alvo.pedido:
                proximo_cmd = f"{proximo_cmd} --pedido {alvo.pedido}"
            raise ErroDev(
                5,
                "juncao-incompleta",
                DetalheErro(
                    onde="dev mesclar",
                    recebido=str(exc),
                    regra="A main já avançou, mas a gravação de juntada ou a limpeza foi interrompida.",
                    cura="Repita dev mesclar com o mesmo --pedido para concluir o fecho sem novo push.",
                    proximo=proximo_cmd,
                ),
            ) from exc
        return ramo_resgate

    def _mesclar_ja_removida(self, repositorio: str, limpo: str) -> ResultadoOperacao | None:
        if self.bancada.mudancas is None or self.bancada.mudancas.estado(repositorio, limpo) != "juntada":
            return None
        base = self.bancada.clone_base(repositorio)
        ponta = self.bancada.forge.ponta_main_remota(base, repositorio) if (base / ".git").exists() else ""
        return ResultadoOperacao(
            primeira_linha=f"já juntada · {ponta}".strip(" ·"),
            dados={"sha": ponta, "estado": "juntada", "ja_juntada": True},
        )

    def _contido_na_main(self, wt: Path, repositorio: str, sha: str, ponta_main: str) -> bool:
        """Diz se `sha` já está na `main` do forge, buscando a ponta quando o objeto falta no clone.

        A ponta vem de `ls-remote`, que não traz objetos: se outra cadeira avançou a `main`, o
        `merge-base` sairia 128 sem a busca e a repetição daria `main-andou` em vez de convergir.
        """
        if ponta_main == sha:
            return True
        tem_objeto = self.bancada._git_cmd(wt, ["cat-file", "-e", f"{ponta_main}^{{commit}}"]).returncode == 0
        if not tem_objeto:
            self.bancada.forge.buscar_main(wt, repositorio)
        return self.bancada._git_cmd(wt, ["merge-base", "--is-ancestor", sha, ponta_main]).returncode == 0

    def _houve_juncao(self, repositorio: str, limpo: str) -> bool:
        """Evidência de junção anterior: a mudança passou pela base (`julgada`) ou já foi `juntada`."""
        if self.bancada.mudancas is None:
            return False
        return self.bancada.mudancas.estado(repositorio, limpo) in ("julgada", "juntada")

    def _convergir_juntada(self, alvo: _AlvoFecho, ponta_main: str) -> ResultadoOperacao:
        ramo_resgate = self._concluir_pos_push(alvo)
        return ResultadoOperacao(
            primeira_linha=f"já juntada · {ponta_main}",
            linhas=(f"resgate: {ramo_resgate}",) if ramo_resgate else (),
            dados={
                "sha": ponta_main,
                "estado": "juntada",
                "ja_juntada": True,
                "ramo_resgate": ramo_resgate,
            },
        )

    def mesclar(
        self,
        repositorio: str,
        card: str | None,
        *,
        pedido: str | None = None,
    ) -> ResultadoOperacao:
        """Avança a `main` em avanço direto e limpa a bancada."""
        self._garantir_regime_codigo("mesclar", repositorio)
        if not card:
            raise ErroDev(2, "card-ausente", DetalheErro(onde="dev mesclar", recebido=repositorio, regra="Informe a chave do item de trabalho: o número do card ou a chave do item da lousa."))
        limpo = _limpar_card(card)

        try:
            wt = self.bancada.resolver_bancada(repositorio, card)
        except ErroDev as exc:
            if exc.codigo == "bancada-inexistente":
                ja_feita = self._mesclar_ja_removida(repositorio, limpo)
                if ja_feita is not None:
                    return ja_feita
            raise

        sha_ponta, ramo, _, _ = self.bancada._info_bancada(wt)
        alvo = _AlvoFecho(repositorio=repositorio, card=card, wt=wt, ramo=ramo, pedido=pedido)

        ponta_main_remota = self.bancada.forge.ponta_main_remota(wt, repositorio)
        ja_na_main = self._contido_na_main(wt, repositorio, sha_ponta, ponta_main_remota)
        if ja_na_main and self._houve_juncao(repositorio, limpo):
            return self._convergir_juntada(alvo, ponta_main_remota)

        if ja_na_main:
            return self._convergir_juntada(alvo, ponta_main_remota)

        ns = self.bancada._git_cmd(wt, ["diff", "--name-status", f"{ponta_main_remota}..{sha_ponta}"])
        validar_mudancas_ramo(
            ramo,
            exigir_diff_ok(ns, "mesclar", f"{repositorio} {card}"),
            "mesclar",
            card=limpo,
        )

        try:
            self.bancada.forge.empurrar_sha(wt, repositorio, sha_ponta, "main", forcar=False)
        except MainAndou as exc:
            raise ErroDev(
                2,
                "main-andou",
                DetalheErro(
                    onde="dev mesclar",
                    recebido=str(exc),
                    regra="A main no forge avançou durante a subida e recusou o avanço direto.",
                    cura="Sincronize novamente a bancada sobre a main atual.",
                    proximo=f"dev sincronizar bancada {repositorio} {card}",
                ),
            ) from exc

        ramo_resgate = self._concluir_pos_push(alvo)
        linhas = ("estado: juntada", f"resgate: {ramo_resgate}") if ramo_resgate else ("estado: juntada",)
        return ResultadoOperacao(
            primeira_linha=sha_ponta,
            linhas=linhas,
            dados={"sha": sha_ponta, "estado": "juntada", "ja_juntada": False, "ramo_resgate": ramo_resgate},
        )
