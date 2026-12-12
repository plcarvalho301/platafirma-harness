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

import json
import shutil
from collections.abc import Sequence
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


_ARQ_MARCA_MESCLAR = "pf-mesclar-pendente.json"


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

    @staticmethod
    def _erro_commit_fora_da_main(
        repositorio: str,
        card: str,
        ramo: str,
        sha: str,
        *,
        proximo: str | None = None,
    ) -> ErroDev:
        limpo = _limpar_card(card)
        return ErroDev(
            2,
            "regra-violada",
            DetalheErro(
                onde="dev mesclar",
                recebido=f"{ramo}@{sha[:12]}",
                regra="Há commit local fora da main neste ramo; dev mesclar não pode responder 'já juntada' nem limpar a bancada sem enviá-lo.",
                cura="Inspecione o commit local na bancada, sincronize sobre a main e reenvie pela esteira.",
                proximo=proximo or f"dev estado bancada {repositorio} {limpo}",
            ),
        )

    def _ramo_local_fora_da_main(
        self,
        dir_git: Path,
        repositorio: str,
        ramos: Sequence[str],
        ponta_main: str,
    ) -> tuple[str, str] | None:
        for ramo in dict.fromkeys(ramos):
            if not ramo or ramo in ("HEAD", "main", "master"):
                continue
            proc = self.bancada._git_cmd(dir_git, ["rev-parse", "--verify", "--quiet", f"refs/heads/{ramo}^{{commit}}"])
            sha_ramo = proc.stdout.strip() if proc.returncode == 0 else ""
            if sha_ramo and not self._contido_na_main(dir_git, repositorio, sha_ramo, ponta_main):
                return ramo, sha_ramo
        return None

    def _garantir_seguro_para_limpar(self, alvo: _AlvoFecho, ponta_main: str) -> None:
        """Confirma que HEAD e o ramo local estão contidos na `main` antes de remover a bancada."""
        sha_atual = self.bancada._git_cmd(alvo.wt, ["rev-parse", "--verify", "HEAD^{commit}"]).stdout.strip()
        if not sha_atual:
            raise ErroDev(
                5,
                "indeterminavel",
                DetalheErro(
                    onde="dev mesclar",
                    recebido=f"{alvo.repositorio} {alvo.card}",
                    regra="O HEAD da bancada não aponta para um commit válido; a bancada foi preservada.",
                    cura="Inspecione a bancada antes de repetir.",
                    proximo=f"dev estado bancada {alvo.repositorio} {alvo.card}",
                ),
            )
        if not self._contido_na_main(alvo.wt, alvo.repositorio, sha_atual, ponta_main):
            raise self._erro_commit_fora_da_main(alvo.repositorio, alvo.card, alvo.ramo or "HEAD", sha_atual)
        pendente = self._ramo_local_fora_da_main(alvo.wt, alvo.repositorio, (alvo.ramo,), ponta_main)
        if pendente is not None:
            raise self._erro_commit_fora_da_main(alvo.repositorio, alvo.card, pendente[0], pendente[1])

    def _concluir_pos_push(self, alvo: _AlvoFecho, ponta_main: str) -> str:
        self._garantir_seguro_para_limpar(alvo, ponta_main)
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
                self._transitar_para_juntada(alvo.repositorio, limpo, alvo.pedido)

            if alvo.ramo and alvo.ramo not in ("HEAD", "main", "master"):
                self.bancada.forge.apagar_ramo_remoto(alvo.wt, alvo.repositorio, alvo.ramo)

            self._limpar_marca_mesclar(alvo.wt)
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
        tem_git = (base / ".git").exists()
        ponta = self.bancada.forge.ponta_main_remota(base, repositorio) if tem_git else ""
        if tem_git:
            pendente = self._ramo_local_fora_da_main(base, repositorio, (f"fabrica/{limpo}", f"teste/{limpo}"), ponta)
            if pendente is not None:
                raise self._erro_commit_fora_da_main(
                    repositorio,
                    limpo,
                    pendente[0],
                    pendente[1],
                    proximo=f"dev abrir bancada {repositorio} {limpo}",
                )
        return ResultadoOperacao(
            primeira_linha=f"já juntada · {ponta}".strip(" ·"),
            dados={"sha": ponta, "estado": "juntada", "ja_juntada": True},
        )

    def _contido_na_main(self, wt: Path, repositorio: str, sha: str, ponta_main: str) -> bool:
        """Diz se `sha` já está na `main` do forge, buscando a ponta quando o objeto falta no clone.

        A ponta vem de `ls-remote`, que não traz objetos: se outra cadeira avançou a `main`, o
        `merge-base` sairia 128 sem a busca e a repetição daria `main-andou` em vez de convergir.
        """
        if not sha or not ponta_main:
            return False
        if self.bancada._git_cmd(wt, ["cat-file", "-e", f"{sha}^{{commit}}"]).returncode != 0:
            return False
        if ponta_main == sha:
            return True
        tem_objeto = self.bancada._git_cmd(wt, ["cat-file", "-e", f"{ponta_main}^{{commit}}"]).returncode == 0
        if not tem_objeto:
            self.bancada.forge.buscar_main(wt, repositorio)
        return self.bancada._git_cmd(wt, ["merge-base", "--is-ancestor", sha, ponta_main]).returncode == 0

    def _caminho_marca_mesclar(self, wt: Path) -> Path | None:
        proc = self.bancada._git_cmd(wt, ["rev-parse", "--git-path", _ARQ_MARCA_MESCLAR])
        if proc.returncode != 0:
            return None
        caminho = proc.stdout.strip()
        if not caminho:
            return None
        p = Path(caminho)
        return p if p.is_absolute() else (wt / p)

    def _gravar_marca_mesclar(self, wt: Path, sha: str, pedido: str | None) -> None:
        arq = self._caminho_marca_mesclar(wt)
        if arq is None:
            return
        try:
            arq.parent.mkdir(parents=True, exist_ok=True)
            arq.write_text(
                json.dumps({"sha": sha, "pedido": pedido}, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            return

    def _limpar_marca_mesclar(self, wt: Path) -> None:
        arq = self._caminho_marca_mesclar(wt)
        if arq is None:
            return
        try:
            arq.unlink(missing_ok=True)
        except OSError:
            return

    def _marca_mesclar_casa(self, wt: Path, sha: str, pedido: str | None) -> bool:
        arq = self._caminho_marca_mesclar(wt)
        if arq is None or not arq.is_file():
            return False
        try:
            dados = json.loads(arq.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(dados, dict) or dados.get("sha") != sha:
            return False
        pedido_gravado = dados.get("pedido")
        return not (pedido_gravado and pedido and pedido_gravado != pedido)

    def _transitar_para_juntada(self, repositorio: str, limpo: str, pedido: str | None) -> None:
        """Avança a ficha `mudanca` até `juntada` respeitando as transições declaradas da shape."""
        if self.bancada.mudancas is None:
            return
        estado_atual = self.bancada.mudancas.estado(repositorio, limpo)
        if estado_atual == "juntada":
            return
        if estado_atual is None:
            self.bancada.mudancas.transitar(repositorio, limpo, None, "escrita")
            estado_atual = "escrita"
        if estado_atual == "escrita":
            self.bancada.mudancas.transitar(repositorio, limpo, "escrita", "julgada")
            estado_atual = "julgada"
        self.bancada.mudancas.transitar(repositorio, limpo, estado_atual, "juntada", pedido=pedido)

    def _houve_juncao(self, alvo: _AlvoFecho, sha_ponta: str) -> bool:
        """Evidência de junção anterior: marca local do push ou mudança em `julgada`/`juntada`."""
        if self._marca_mesclar_casa(alvo.wt, sha_ponta, alvo.pedido):
            return True
        if self.bancada.mudancas is None:
            return False
        return self.bancada.mudancas.estado(alvo.repositorio, _limpar_card(alvo.card)) in ("julgada", "juntada")

    def _convergir_juntada(self, alvo: _AlvoFecho, ponta_main: str) -> ResultadoOperacao:
        ramo_resgate = self._concluir_pos_push(alvo, ponta_main)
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

    def _validar_pronto_para_mesclar(self, wt: Path, repositorio: str, card: str) -> tuple[str, str, str]:
        if self._arvore_rastreada_suja(wt):
            raise ErroDev(
                2,
                "arvore-suja",
                DetalheErro(
                    onde="dev mesclar",
                    recebido=f"{repositorio} {card}",
                    regra="Mesclar exige bancada sem alterações rastreadas fora de commit.",
                    cura="Commite ou descarte as alterações antes de mesclar.",
                    proximo=f"dev commitar bancada {repositorio} {card}",
                ),
            )
        sha_ponta, ramo, _, _ = self.bancada._info_bancada(wt)
        ponta_main_remota = self.bancada.forge.ponta_main_remota(wt, repositorio)
        if not sha_ponta or not ponta_main_remota:
            raise ErroDev(
                5,
                "indeterminavel",
                DetalheErro(
                    onde="dev mesclar",
                    recebido=f"{repositorio} {card}",
                    regra="Não foi possível determinar o HEAD local ou a ponta remota da main; a bancada foi preservada.",
                    cura="Confira o estado da bancada e a conexão com o forge antes de repetir.",
                    proximo=f"dev estado bancada {repositorio} {card}",
                ),
            )
        return sha_ponta, ramo, ponta_main_remota

    def _resolver_se_ja_na_main(
        self,
        alvo: _AlvoFecho,
        sha_ponta: str,
        ponta_main_remota: str,
    ) -> ResultadoOperacao | None:
        if not self._contido_na_main(alvo.wt, alvo.repositorio, sha_ponta, ponta_main_remota):
            return None
        limpo = _limpar_card(alvo.card)
        pendente = self._ramo_local_fora_da_main(
            alvo.wt,
            alvo.repositorio,
            (alvo.ramo, f"fabrica/{limpo}", f"teste/{limpo}"),
            ponta_main_remota,
        )
        if pendente is not None:
            raise self._erro_commit_fora_da_main(alvo.repositorio, alvo.card, pendente[0], pendente[1])
        if self._houve_juncao(alvo, sha_ponta):
            return self._convergir_juntada(alvo, ponta_main_remota)
        raise ErroDev(
            2,
            "regra-violada",
            DetalheErro(
                onde="dev mesclar",
                recebido=f"{alvo.repositorio} {alvo.card} ({sha_ponta[:12]})",
                regra="O HEAD da bancada já está contido na main sem commit novo para mesclar nem registro de junção prévia; a bancada foi preservada.",
                cura="Commite a mudança na bancada antes de mesclar, ou descarte a bancada se não houver entrega.",
                proximo=f"dev estado bancada {alvo.repositorio} {alvo.card}",
            ),
        )

    def _empurrar_para_main(self, alvo: _AlvoFecho, sha_ponta: str, ponta_main_remota: str) -> str:
        limpo = _limpar_card(alvo.card)
        if self.bancada._git_cmd(alvo.wt, ["merge-base", "--is-ancestor", ponta_main_remota, sha_ponta]).returncode != 0:
            raise ErroDev(
                2,
                "main-andou",
                DetalheErro(
                    onde="dev mesclar",
                    recebido=ponta_main_remota,
                    regra="A main no forge avançou e o ramo não pode avançar direto.",
                    cura="Sincronize novamente a bancada sobre a main atual.",
                    proximo=f"dev sincronizar bancada {alvo.repositorio} {alvo.card}",
                ),
            )
        ns = self.bancada._git_cmd(alvo.wt, ["diff", "--name-status", f"{ponta_main_remota}..{sha_ponta}"])
        validar_mudancas_ramo(
            alvo.ramo,
            exigir_diff_ok(ns, "mesclar", f"{alvo.repositorio} {alvo.card}"),
            "mesclar",
            card=limpo,
        )
        self._gravar_marca_mesclar(alvo.wt, sha_ponta, alvo.pedido)
        try:
            self.bancada.forge.empurrar_sha(alvo.wt, alvo.repositorio, sha_ponta, "main", forcar=False)
        except MainAndou as exc:
            self._limpar_marca_mesclar(alvo.wt)
            raise ErroDev(
                2,
                "main-andou",
                DetalheErro(
                    onde="dev mesclar",
                    recebido=str(exc),
                    regra="A main no forge avançou durante a subida e recusou o avanço direto.",
                    cura="Sincronize novamente a bancada sobre a main atual.",
                    proximo=f"dev sincronizar bancada {alvo.repositorio} {alvo.card}",
                ),
            ) from exc
        return self.bancada.forge.ponta_main_remota(alvo.wt, alvo.repositorio)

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

        sha_ponta, ramo, ponta_main_remota = self._validar_pronto_para_mesclar(wt, repositorio, card)
        alvo = _AlvoFecho(repositorio=repositorio, card=card, wt=wt, ramo=ramo, pedido=pedido)

        ja_resolvida = self._resolver_se_ja_na_main(alvo, sha_ponta, ponta_main_remota)
        if ja_resolvida is not None:
            return ja_resolvida

        ponta_confirmada = self._empurrar_para_main(alvo, sha_ponta, ponta_main_remota)
        ramo_resgate = self._concluir_pos_push(alvo, ponta_confirmada)
        linhas = ("estado: juntada", f"resgate: {ramo_resgate}") if ramo_resgate else ("estado: juntada",)
        return ResultadoOperacao(
            primeira_linha=sha_ponta,
            linhas=linhas,
            dados={"sha": sha_ponta, "estado": "juntada", "ja_juntada": False, "ramo_resgate": ramo_resgate},
        )
