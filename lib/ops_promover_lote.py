"""Orquestrador multi-alvo do `ops promover` em ondas com preparação paralela (story #4590).

Valida todos os alvos antes de tocar o host, particiona em ondas:
  - Onda 0: `platafirma-harness` e `platafirma-ui` (quando há consumidor no lote);
  - Onda 1: famílias independentes (preparação paralela até `PF_PROMOCAO_PARALELO`, padrão 2;
    troca serializada em `.troca.lock` respeitando `reversao.exige`);
  - Onda 2: `platafirma-leitor-escritor`;
  - Onda 3: `platafirma-porta` (sempre por último).

Stacks do mesmo repositório na mesma revisão formam um alvo só, e a árvore dele troca uma vez.

Aplica concorrência estruturada (`with ThreadPoolExecutor`) por onda e bulkhead por alvo:
falha de um alvo não cancela alvos independentes e os que trocaram ficam no ar; no fim,
executa um único expurgo e um único reinício da porta quando aplicável.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Collection, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

from cliente_io.recusa import Recusa, escrever, formato_lista
from fontes_da_stack import fontes_da_stack, repositorio_da_revisao

SAIDA_OK = 0
SAIDA_INEXISTENTE = 1
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
PARALELISMO_PADRAO = 2

FAMILIA_HARNESS = "platafirma-harness"
FAMILIA_UI = "platafirma-ui"
FAMILIA_LEITOR_ESCRITOR = "platafirma-leitor-escritor"
FAMILIA_PORTA = "platafirma-porta"
FAMILIA_CORE = "platafirma-core"

_RE_SHA_HEX = re.compile(r"^[0-9a-fA-F]{7,40}$")
_RE_REV_SIMPLES = re.compile(r"^(?:main|HEAD|origin/.+|v[0-9][0-9A-Za-z._-]*)$")
_RE_LINHA_DE = re.compile(r"^de:\s*(\S+)", re.MULTILINE)
_RE_LINHA_NO_AR = re.compile(r"^no ar:\s+\S+\s+([0-9a-fA-F]{7,40})\b", re.MULTILINE)
_RE_LINHA_CURRENT = re.compile(r"^current:\s+\S+\s+→\s+([0-9a-fA-F]{7,40})\b", re.MULTILINE)
_RE_LINHA_JA_NO_AR = re.compile(r"^já no ar:\s+\S+\s+current\s+→\s+([0-9a-fA-F]{7,40})\b", re.MULTILINE)
_RE_LINHA_LOG = re.compile(r"^log:\s*(\S+)", re.MULTILINE)
# O que a promoção de cada alvo deixou por fazer ou fora do ar, o incidente que abriu e quanto demorou.
_RE_LINHA_DE_RESSALVA = re.compile(r"^(?:pendente|fora do ar|incidente|duração):.*$", re.MULTILINE)
_RE_SHA_COMPLETO = re.compile(r"^[0-9a-fA-F]{40}$", re.MULTILINE)

_FLAGS_REPASSADAS = frozenset(
    {
        "--aceitar-suite-indisponivel",
        "--reconstruir",
        "--reversao",
        "--manter",
    }
)


class ErroValidacaoLote(ValueError):
    """Erro de validação pré-voo de uma chamada multi-alvo (sempre saída 2)."""

    def __init__(
        self,
        codigo: str,
        mensagem: str,
        *,
        recebido: str = "",
        cura: str = "corrija a lista de alvos e tente novamente",
    ) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem
        self.recebido = recebido
        self.cura = cura

    @property
    def orientacao(self) -> str:
        """Motivo e correção, em duas frases, para quem chamou."""
        return " ".join(f"{t[:1].upper()}{t[1:]}." for t in (self.mensagem, self.cura) if t)


@dataclass(frozen=True, slots=True)
class AlvoPromocao:
    """Um alvo normalizado da chamada multi-alvo de `ops promover`."""

    entrada: str
    familia: str
    rev: str = ""
    stack_ref: str = ""
    # Outras stacks do mesmo repositório, que sobem na mesma troca da árvore.
    vizinhas: tuple[str, ...] = ()

    @property
    def stacks(self) -> tuple[str, ...]:
        return (self.stack_ref, *self.vizinhas)

    @property
    def argumentos_cli(self) -> tuple[str, ...]:
        if self.vizinhas:
            sufixo = f":{self.rev}" if self.rev else ""
            return tuple(f"release:{stack}{sufixo}" for stack in self.stacks)
        if self.entrada.startswith("release:"):
            return (self.entrada,)
        if self.rev:
            return (f"{self.familia}@{self.rev}",)
        return (self.familia,)


@dataclass(frozen=True, slots=True)
class OndaPromocao:
    """Grupo de alvos promovidos na mesma onda."""

    indice: int
    nome: str
    alvos: tuple[AlvoPromocao, ...]
    paralela: bool = False
    dependencias_na_onda: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PlanoLote:
    """Plano validado e ordenado para promoção multi-alvo."""

    alvos: tuple[AlvoPromocao, ...]
    flags: tuple[str, ...] = ()
    como_json: bool = False
    paralelismo: int = PARALELISMO_PADRAO
    ondas: tuple[OndaPromocao, ...] = ()


@dataclass(frozen=True, slots=True)
class ResultadoAlvo:
    """Bloco de resposta individual de um alvo do lote."""

    alvo: AlvoPromocao
    versao_antes: str
    versao_no_ar: str
    exit_code: int
    resultado: str
    stdout: str = ""
    stderr: str = ""
    log: str = ""
    execucao_id: str = ""

    @property
    def falhou(self) -> bool:
        return self.exit_code != SAIDA_OK


@dataclass(frozen=True, slots=True)
class ResultadoLote:
    """Agregação final de uma promoção multi-alvo."""

    resultados: tuple[ResultadoAlvo, ...]
    exit_code: int
    expurgo_executado: bool = False
    porta_reiniciada: bool = False


class ExecutorAlvo(Protocol):
    """Contrato injetável para executar a promoção de um alvo do lote."""

    def __call__(
        self,
        alvo: AlvoPromocao,
        *,
        flags: Sequence[str],
        fase: str | None = None,
        pipeline: bool = False,
    ) -> ResultadoAlvo: ...


class ExecutorFechamento(Protocol):
    """Contrato injetável para fechamento único do lote (expurgo e reinício da porta)."""

    def expurgar(self) -> int: ...

    def reiniciar_porta(self, familia: str, sha: str) -> int: ...


def ler_paralelismo(valor_env: str | None = None) -> int:
    """Lê e valida `PF_PROMOCAO_PARALELO` (inteiro >= 1, padrão 2)."""
    bruto = os.environ.get("PF_PROMOCAO_PARALELO", "") if valor_env is None else valor_env
    limpo = str(bruto or "").strip()
    if not limpo:
        return PARALELISMO_PADRAO
    if not re.fullmatch(r"[0-9]+", limpo) or int(limpo) < 1:
        raise ErroValidacaoLote(
            "paralelismo-invalido",
            f"PF_PROMOCAO_PARALELO inválido: '{limpo}' (exige inteiro >= 1)",
            recebido=limpo,
            cura="defina PF_PROMOCAO_PARALELO com inteiro maior ou igual a 1",
        )
    return int(limpo)


def parece_revisao_alvo_unico(
    segundo_posicional: str,
    *,
    familias_validas: Mapping[str, str],
) -> bool:
    """Retorna True se o segundo posicional é revisão de `<familia> <rev>`, não segunda família."""
    tok = segundo_posicional.strip()
    if not tok or "@" in tok or tok.startswith("release:"):
        return False
    if tok in familias_validas:
        return False
    return bool(_RE_SHA_HEX.fullmatch(tok) or _RE_REV_SIMPLES.fullmatch(tok))


def _resolver_token_alvo(
    token: str,
    *,
    familias_validas: Mapping[str, str],
    stacks_por_slug: Mapping[str, Mapping[str, Any]],
) -> AlvoPromocao:
    tok = token.strip()
    if not tok:
        raise ErroValidacaoLote(
            "alvo-desconhecido",
            "alvo vazio na lista de promoção",
            recebido=token,
        )

    if tok.startswith("release:"):
        resto = tok.removeprefix("release:")
        if ":" in resto:
            stack_ref, rev = resto.split(":", 1)
        else:
            stack_ref, rev = resto, ""
        stack_ref = stack_ref.strip()
        rev = rev.strip()
        familia = _resolver_familia_por_stack(stack_ref, rev, familias_validas, stacks_por_slug)
        if not familia:
            raise ErroValidacaoLote(
                "alvo-desconhecido",
                f"alvo desconhecido: {tok}",
                recebido=tok,
                cura=f"informe família ou stack conhecida em vez de '{tok}'",
            )
        return AlvoPromocao(entrada=tok, familia=familia, rev=rev, stack_ref=stack_ref)

    if "@" in tok:
        fam, rev = tok.split("@", 1)
        fam = fam.strip()
        rev = rev.strip()
        if not fam or not rev or fam not in familias_validas:
            raise ErroValidacaoLote(
                "alvo-desconhecido",
                f"alvo desconhecido ou revisão ausente: {tok}",
                recebido=tok,
                cura=f"informe <familia>@<sha> com família conhecida em vez de '{tok}'",
            )
        return AlvoPromocao(entrada=tok, familia=fam, rev=rev, stack_ref=fam)

    if tok not in familias_validas:
        raise ErroValidacaoLote(
            "alvo-desconhecido",
            f"alvo desconhecido: {tok}",
            recebido=tok,
            cura=f"informe uma família conhecida em vez de '{tok}'",
        )
    return AlvoPromocao(entrada=tok, familia=tok, rev="", stack_ref=tok)


def _resolver_familia_por_stack(
    stack_ref: str,
    rev: str,
    familias_validas: Mapping[str, str],
    stacks_por_slug: Mapping[str, Mapping[str, Any]],
) -> str:
    if not stack_ref:
        return ""
    if stack_ref in familias_validas:
        return stack_ref
    fontes = [r for r in fontes_da_stack(stacks_por_slug.get(stack_ref) or {}) if r in familias_validas]
    if fontes:
        return repositorio_da_revisao(fontes, rev)
    cand = f"platafirma-{stack_ref}"
    return cand if cand in familias_validas else ""


def _mesma_revisao(uma: str, outra: str) -> bool:
    """Diz se as duas grafias nomeiam a mesma revisão; o sha pode vir abreviado."""
    if not (_RE_SHA_HEX.fullmatch(uma) and _RE_SHA_HEX.fullmatch(outra)):
        return uma == outra
    curta, longa = sorted((uma.lower(), outra.lower()), key=len)
    return longa.startswith(curta)


def _juntar_vizinha(
    primeiro: AlvoPromocao,
    alvo: AlvoPromocao,
    stacks_por_slug: Mapping[str, Mapping[str, Any]],
) -> AlvoPromocao:
    """Soma ao alvo outra stack do mesmo repositório, na mesma revisão.

    Recusa a stack repetida e o repositório inteiro ao lado de uma stack dele.
    """
    fam = alvo.familia
    sao_stacks = primeiro.stack_ref in stacks_por_slug and alvo.stack_ref in stacks_por_slug
    if not sao_stacks or alvo.stack_ref in primeiro.stacks:
        raise ErroValidacaoLote(
            "familia-repetida",
            f"família repetida no lote: {fam}",
            recebido=alvo.entrada,
            cura=f"informe '{fam}' inteiro ou as stacks dele, cada uma apenas uma vez no lote",
        )
    if not _mesma_revisao(primeiro.rev, alvo.rev):
        raise ErroValidacaoLote(
            "revisoes-diferentes",
            f"stacks de {fam} em revisões diferentes no lote: {primeiro.rev} e {alvo.rev}",
            recebido=alvo.entrada,
            cura=f"informe as stacks de '{fam}' na mesma revisão ou promova uma por chamada",
        )
    return replace(
        primeiro,
        entrada=f"{primeiro.entrada} {alvo.entrada}",
        vizinhas=(*primeiro.vizinhas, alvo.stack_ref),
    )


def parsear_e_validar_alvos(
    argv: Sequence[str],
    *,
    familias_validas: Mapping[str, str],
    stacks_por_slug: Mapping[str, Mapping[str, Any]] | None = None,
    paralelismo_env: str | None = None,
) -> PlanoLote:
    """Valida flags, teto de paralelismo e todos os alvos antes de tocar o host."""
    paralelismo = ler_paralelismo(paralelismo_env)
    stacks_map = stacks_por_slug or {}
    flags: list[str] = []
    posicionais: list[str] = []
    como_json = False

    args = list(argv)
    if args and args[0] == "arvore-da-release":
        args = args[1:]

    for tok in args:
        if tok == "--json":
            como_json = True
            continue
        if tok in _FLAGS_REPASSADAS:
            if tok not in flags:
                flags.append(tok)
            continue
        if tok.startswith("-"):
            raise ErroValidacaoLote(
                "flag-invalida",
                f"opção desconhecida em ops promover: {tok}",
                recebido=tok,
                cura="use apenas flags declaradas em ops promover --help",
            )
        posicionais.append(tok)

    if not posicionais:
        raise ErroValidacaoLote(
            "alvo-ausente",
            "alvo obrigatório para ops promover",
            recebido="",
            cura="informe uma ou mais famílias",
        )

    alvos: list[AlvoPromocao] = []
    if (
        len(posicionais) == 2
        and "@" not in posicionais[0]
        and not posicionais[0].startswith("release:")
        and posicionais[0] in familias_validas
        and parece_revisao_alvo_unico(posicionais[1], familias_validas=familias_validas)
    ):
        alvos.append(
            AlvoPromocao(
                entrada=f"{posicionais[0]} {posicionais[1]}",
                familia=posicionais[0],
                rev=posicionais[1],
                stack_ref=posicionais[0],
            )
        )
    else:
        por_familia: dict[str, AlvoPromocao] = {}
        for tok in posicionais:
            alvo = _resolver_token_alvo(tok, familias_validas=familias_validas, stacks_por_slug=stacks_map)
            primeiro = por_familia.get(alvo.familia)
            por_familia[alvo.familia] = (
                alvo if primeiro is None else _juntar_vizinha(primeiro, alvo, stacks_map)
            )
        alvos.extend(por_familia.values())

    return PlanoLote(
        alvos=tuple(alvos),
        flags=tuple(flags),
        como_json=como_json,
        paralelismo=paralelismo,
    )


def _limpar_ciclos_dependencias(
    fams_onda: Sequence[str],
    deps_raw: Mapping[str, Collection[str]],
) -> dict[str, tuple[str, ...]]:
    conjunto = set(fams_onda)
    grafo: dict[str, list[str]] = {
        f: [d for d in deps_raw.get(f, ()) if d in conjunto and d != f]
        for f in fams_onda
    }
    limpo: dict[str, tuple[str, ...]] = {}
    for fam in fams_onda:
        deps_validas: list[str] = []
        for dep in grafo[fam]:
            if not _alcanca(grafo, dep, fam):
                deps_validas.append(dep)
        if deps_validas:
            limpo[fam] = tuple(dict.fromkeys(deps_validas))
    return limpo


def _alcanca(grafo: Mapping[str, Sequence[str]], origem: str, destino: str) -> bool:
    visitados: set[str] = set()
    pilha = [origem]
    while pilha:
        atual = pilha.pop()
        if atual == destino:
            return True
        if atual in visitados:
            continue
        visitados.add(atual)
        pilha.extend(grafo.get(atual, ()))
    return False


def ordenar_em_ondas(
    alvos: Sequence[AlvoPromocao],
    *,
    consumidores_ui: Collection[str] = (),
    dependencias_exige: Mapping[str, Collection[str]] | None = None,
) -> list[OndaPromocao]:
    """Particiona alvos nas ondas canônicas respeitando dependências declaradas."""
    fams_lote = {a.familia for a in alvos}
    consumidores_set = set(consumidores_ui)
    tem_consumidor_ui = bool((fams_lote - {FAMILIA_UI}) & consumidores_set)

    onda0: list[AlvoPromocao] = []
    onda1: list[AlvoPromocao] = []
    onda2: list[AlvoPromocao] = []
    onda3: list[AlvoPromocao] = []

    for alvo in alvos:
        if alvo.familia == FAMILIA_HARNESS:
            onda0.append(alvo)
        elif alvo.familia == FAMILIA_UI and tem_consumidor_ui:
            onda0.append(alvo)
        elif alvo.familia == FAMILIA_LEITOR_ESCRITOR:
            onda2.append(alvo)
        elif alvo.familia == FAMILIA_PORTA:
            onda3.append(alvo)
        else:
            onda1.append(alvo)

    # Dentro da Onda 0, harness sempre precede ui.
    onda0.sort(key=lambda a: 0 if a.familia == FAMILIA_HARNESS else 1)

    ondas: list[OndaPromocao] = []
    if onda0:
        ondas.append(OndaPromocao(indice=0, nome="base", alvos=tuple(onda0), paralela=False))
    if onda1:
        deps_onda1 = _limpar_ciclos_dependencias(
            [a.familia for a in onda1],
            dependencias_exige or {},
        )
        ondas.append(
            OndaPromocao(
                indice=1,
                nome="independentes",
                alvos=tuple(onda1),
                paralela=True,
                dependencias_na_onda=deps_onda1,
            )
        )
    if onda2:
        ondas.append(OndaPromocao(indice=2, nome="leitor-escritor", alvos=tuple(onda2), paralela=False))
    if onda3:
        ondas.append(OndaPromocao(indice=3, nome="porta", alvos=tuple(onda3), paralela=False))
    return ondas


def _executar_onda_paralela(
    onda: OndaPromocao,
    *,
    flags: Sequence[str],
    executor_alvo: ExecutorAlvo,
    paralelismo: int,
    pipeline: bool,
) -> list[ResultadoAlvo]:
    deps_mapa = onda.dependencias_na_onda
    eventos_troca: dict[str, threading.Event] = {a.familia: threading.Event() for a in onda.alvos}
    resultados_por_fam: dict[str, ResultadoAlvo] = {}
    trava_res = threading.Lock()

    def _rodar_alvo(alvo: AlvoPromocao) -> ResultadoAlvo:
        deps = deps_mapa.get(alvo.familia, ())
        try:
            if not deps or pipeline:
                for dep in deps:
                    eventos_troca[dep].wait()
                res = executor_alvo(alvo, flags=flags, fase=None, pipeline=pipeline)
            else:
                res_prep = executor_alvo(alvo, flags=flags, fase="preparar", pipeline=False)
                if res_prep.falhou or res_prep.resultado == "ja-no-ar":
                    res = res_prep
                else:
                    for dep in deps:
                        eventos_troca[dep].wait()
                    res = executor_alvo(alvo, flags=flags, fase="trocar", pipeline=False)
        except Exception as exc:
            res = ResultadoAlvo(
                alvo=alvo,
                versao_antes="?",
                versao_no_ar="?",
                exit_code=5,
                resultado="falhou",
                stderr=f"erro interno ao promover {alvo.familia}: {exc}",
            )
        finally:
            eventos_troca[alvo.familia].set()
        with trava_res:
            resultados_por_fam[alvo.familia] = res
        return res

    # Concorrência estruturada: bloco `with` garante que todo worker encerra antes da onda seguinte.
    max_workers = max(1, min(paralelismo, len(onda.alvos)))
    futuros: list[tuple[AlvoPromocao, Future[ResultadoAlvo]]] = []
    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="pf-promover") as pool:
        for alvo in onda.alvos:
            futuros.append((alvo, pool.submit(_rodar_alvo, alvo)))
        wait([f for _, f in futuros])

    return [resultados_por_fam[a.familia] for a in onda.alvos]


def executar_lote(
    plano: PlanoLote,
    *,
    executor_alvo: ExecutorAlvo,
    executor_fechamento: ExecutorFechamento | None = None,
    paralelismo: int | None = None,
    pipeline: bool = False,
) -> ResultadoLote:
    """Executa o lote onda por onda com fechamento único (expurgo + reinício da porta)."""
    teto = plano.paralelismo if paralelismo is None else max(1, int(paralelismo))
    ondas = plano.ondas or tuple(ordenar_em_ondas(plano.alvos))
    flags_worker = tuple(plano.flags)

    resultados: list[ResultadoAlvo] = []
    primeiro_erro = SAIDA_OK
    houve_troca_pre_porta = False
    porta_promovida: tuple[str, str] | None = None
    expurgo_executado = False
    porta_reiniciada = False

    def _acumular(itens: Sequence[ResultadoAlvo]) -> None:
        nonlocal primeiro_erro, houve_troca_pre_porta, porta_promovida
        for res in itens:
            resultados.append(res)
            if res.falhou and primeiro_erro == SAIDA_OK:
                primeiro_erro = res.exit_code
            if res.resultado == "promovido":
                if res.alvo.familia == FAMILIA_PORTA:
                    porta_promovida = (res.alvo.familia, res.versao_no_ar)
                else:
                    houve_troca_pre_porta = True
                    if res.alvo.familia == FAMILIA_CORE:
                        porta_promovida = (res.alvo.familia, res.versao_no_ar)

    ondas_pre_porta = [o for o in ondas if o.indice < 3]
    ondas_porta = [o for o in ondas if o.indice >= 3]

    for onda in ondas_pre_porta:
        if onda.paralela and len(onda.alvos) > 1:
            _acumular(
                _executar_onda_paralela(
                    onda,
                    flags=flags_worker,
                    executor_alvo=executor_alvo,
                    paralelismo=teto,
                    pipeline=pipeline,
                )
            )
        else:
            for alvo in onda.alvos:
                res = executor_alvo(alvo, flags=flags_worker, fase=None, pipeline=pipeline)
                _acumular([res])

    if not pipeline and executor_fechamento is not None and houve_troca_pre_porta:
        executor_fechamento.expurgar()
        expurgo_executado = True

    for onda in ondas_porta:
        for alvo in onda.alvos:
            res = executor_alvo(alvo, flags=flags_worker, fase=None, pipeline=pipeline)
            _acumular([res])

    if not pipeline and executor_fechamento is not None and porta_promovida is not None:
        if not expurgo_executado:
            executor_fechamento.expurgar()
            expurgo_executado = True
        fam_p, sha_p = porta_promovida
        executor_fechamento.reiniciar_porta(fam_p, sha_p)
        porta_reiniciada = True

    return ResultadoLote(
        resultados=tuple(resultados),
        exit_code=primeiro_erro,
        expurgo_executado=expurgo_executado,
        porta_reiniciada=porta_reiniciada,
    )


def formatar_blocos_texto(resultado: ResultadoLote) -> str:
    """Formata um bloco por alvo (família, antes, no ar, resultado, log/execução)."""
    blocos: list[str] = []
    for item in resultado.resultados:
        linhas = [
            f"== ops promover {item.alvo.familia} ==",
            f"familia:   {item.alvo.familia}",
            *([f"stacks:    {', '.join(item.alvo.stacks)}"] if item.alvo.vizinhas else []),
            f"antes:     {item.versao_antes or '(sem current)'}",
            f"no ar:     {item.versao_no_ar or '(inalterado)'}",
            f"resultado: {item.resultado} (exit={item.exit_code})",
        ]
        if item.execucao_id:
            linhas.append(f"execucao:  {item.execucao_id}")
        if item.log:
            linhas.append(f"log:       {item.log}")
        linhas.extend(_RE_LINHA_DE_RESSALVA.findall(item.stdout))
        if item.falhou and item.stderr.strip():
            ultima = item.stderr.strip().splitlines()[-1]
            linhas.append(f"detalhe:   {ultima}")
        blocos.append("\n".join(linhas))
    return ("\n\n".join(blocos) + "\n") if blocos else ""


def formatar_resultado_json(resultado: ResultadoLote, *, paralelismo: int) -> str:
    payload = {
        "exit_code": resultado.exit_code,
        "paralelismo": paralelismo,
        "expurgo_executado": resultado.expurgo_executado,
        "porta_reiniciada": resultado.porta_reiniciada,
        "alvos": [
            {
                "familia": r.alvo.familia,
                "entrada": r.alvo.entrada,
                "antes": r.versao_antes,
                "no_ar": r.versao_no_ar,
                "resultado": r.resultado,
                "exit_code": r.exit_code,
                "log": r.log or None,
                "execucao_id": r.execucao_id or None,
            }
            for r in resultado.resultados
        ],
    }
    return json.dumps(payload, ensure_ascii=False) + "\n"


def _carregar_familias_e_stacks(
    prod_raiz: Path,
    projecoes_dir: Path,
) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    fam_arq = Path(os.environ.get("PLATAFIRMA_FAMILIAS") or (projecoes_dir / "current" / "familias.json"))
    familias: dict[str, str] = {}
    if fam_arq.is_file():
        try:
            bruto = json.loads(fam_arq.read_text(encoding="utf-8"))
            mapa = bruto.get("familias") if isinstance(bruto, Mapping) and isinstance(bruto.get("familias"), Mapping) else bruto
            if isinstance(mapa, Mapping):
                familias = {str(k): str(v) for k, v in mapa.items() if isinstance(k, str) and isinstance(v, str)}
        except (OSError, ValueError):
            familias = {}

    if not familias and prod_raiz.is_dir():
        for d in sorted(prod_raiz.iterdir()):
            if d.is_dir() and d.name not in {"current", "venv", "terceiros", "projecoes", "release"} and not d.name.startswith("."):
                familias[d.name] = ""

    stacks_arq = Path(os.environ.get("PLATAFIRMA_TOPOLOGIA") or (projecoes_dir / "current" / "stacks.json"))
    stacks_por_slug: dict[str, dict[str, Any]] = {}
    if stacks_arq.is_file():
        try:
            bruto_s = json.loads(stacks_arq.read_text(encoding="utf-8"))
            itens = bruto_s.get("stacks") if isinstance(bruto_s, Mapping) and isinstance(bruto_s.get("stacks"), list) else (
                bruto_s if isinstance(bruto_s, list) else []
            )
            for s in itens:
                if isinstance(s, Mapping) and s.get("slug"):
                    stacks_por_slug[str(s["slug"])] = dict(s)
        except (OSError, ValueError):
            stacks_por_slug = {}

    return familias, stacks_por_slug


def _analisar_taipa_dockerfile(texto: str) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    base = Path(os.environ.get("PF_HARNESS_DIR") or Path(__file__).resolve().parents[1]) / "bin"
    if not (base / "_lint" / "front.py").is_file():
        base = Path(__file__).resolve().parents[1] / "bin"
    if not (base / "_lint" / "front.py").is_file():
        return [], []
    if str(base) not in sys.path:
        sys.path.insert(0, str(base))
    from _lint.front import analisar_dockerfile_taipa

    return analisar_dockerfile_taipa(texto)


def _detectar_consumidores_ui(prod_raiz: Path) -> frozenset[str]:
    if not prod_raiz.is_dir():
        return frozenset()
    achados: set[str] = set()
    try:
        familias = sorted(p for p in prod_raiz.iterdir() if p.is_dir() and p.name.startswith("platafirma-"))
    except OSError:
        return frozenset()
    for fam in familias:
        cur = fam / "current"
        if not cur.is_dir():
            continue
        for df in cur.rglob("Dockerfile*"):
            if not df.is_file() or any(p in {".git", "node_modules", ".venv"} for p in df.parts):
                continue
            try:
                txt = df.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            versoes, sem_tag = _analisar_taipa_dockerfile(txt)
            if versoes or sem_tag:
                achados.add(fam.name)
                break
    return frozenset(achados)


def _extrair_dependencias_exige(
    stacks_por_slug: Mapping[str, Mapping[str, Any]],
) -> dict[str, frozenset[str]]:
    deps: dict[str, set[str]] = {}
    for _slug, s in stacks_por_slug.items():
        repo = str(s.get("repo") or "").strip()
        if not repo:
            continue
        rev = s.get("reversao")
        exige = rev.get("exige") if isinstance(rev, Mapping) else None
        if not isinstance(exige, Sequence) or isinstance(exige, (str, bytes)):
            continue
        for dep_slug in exige:
            dep_info = stacks_por_slug.get(str(dep_slug))
            dep_repo = str(dep_info.get("repo") or "").strip() if isinstance(dep_info, Mapping) else ""
            if dep_repo and dep_repo != repo:
                deps.setdefault(repo, set()).add(dep_repo)
    return {k: frozenset(v) for k, v in deps.items()}


def _sha_current_atual(prod_raiz: Path, familia: str) -> str:
    link = prod_raiz / familia / "current"
    if not link.exists():
        return ""
    try:
        nome = link.resolve().name
        return nome[:7] if _RE_SHA_HEX.fullmatch(nome) else nome
    except OSError:
        return ""


def _extrair_resultado_subprocesso(
    alvo: AlvoPromocao,
    proc: subprocess.CompletedProcess[str],
    antes: str,
    depois: str,
) -> ResultadoAlvo:
    stdout = proc.stdout or ""
    stderr = proc.stderr or ""
    m_de = _RE_LINHA_DE.search(stdout)
    versao_antes = m_de.group(1) if m_de else (antes or "(sem current)")
    m_log = _RE_LINHA_LOG.search(stdout)
    log = m_log.group(1) if m_log else ""

    m_ja = _RE_LINHA_JA_NO_AR.search(stdout)
    if proc.returncode in (0, 1) and m_ja:
        versao_ar = m_ja.group(1)
        return ResultadoAlvo(
            alvo=alvo,
            versao_antes=versao_ar,
            versao_no_ar=versao_ar,
            exit_code=SAIDA_OK,
            resultado="ja-no-ar",
            stdout=stdout,
            stderr=stderr,
            log=log,
        )

    m_ar = _RE_LINHA_NO_AR.search(stdout) or _RE_LINHA_CURRENT.search(stdout)
    if m_ar:
        versao_no_ar = m_ar.group(1)
    else:
        m_full = _RE_SHA_COMPLETO.findall(stdout)
        versao_no_ar = m_full[-1][:7] if m_full else (depois or versao_antes)

    if proc.returncode == 0:
        res_txt = "promovido"
    else:
        res_txt = "falhou"
        versao_no_ar = depois or versao_antes

    return ResultadoAlvo(
        alvo=alvo,
        versao_antes=versao_antes,
        versao_no_ar=versao_no_ar,
        exit_code=proc.returncode,
        resultado=res_txt,
        stdout=stdout,
        stderr=stderr,
        log=log,
    )


class ExecutorSubprocessoOps:
    """Executor real via `bin/ops promover` (e `ops despachar pipeline promocao`)."""

    def __init__(self, *, bin_ops: Path, prod_raiz: Path) -> None:
        self.bin_ops = bin_ops
        self.prod_raiz = prod_raiz

    def __call__(
        self,
        alvo: AlvoPromocao,
        *,
        flags: Sequence[str],
        fase: str | None = None,
        pipeline: bool = False,
    ) -> ResultadoAlvo:
        antes = _sha_current_atual(self.prod_raiz, alvo.familia)
        # A recusa de um alvo não fala pelo lote, que pode ter trocado os outros.
        env = {ch: v for ch, v in os.environ.items() if ch != "PF_DESFECHO_ARQUIVO"}
        env["PF_PROMOVER_LOTE_FILHO"] = "1"
        if pipeline:
            # O pipeline da promoção leva uma stack por execução; a vizinha acha a árvore já trocada.
            for argumento in alvo.argumentos_cli:
                cmd = [str(self.bin_ops), "promover", argumento, *flags]
                proc = subprocess.run(cmd, text=True, capture_output=True, env=env, check=False)
                if proc.returncode != 0:
                    break
            depois = _sha_current_atual(self.prod_raiz, alvo.familia)
            linhas = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
            exec_id = linhas[0].split()[0] if linhas else ""
            return ResultadoAlvo(
                alvo=alvo,
                versao_antes=antes or "(sem current)",
                versao_no_ar=depois or (antes or "(sem current)"),
                exit_code=proc.returncode,
                resultado="promovido" if proc.returncode == 0 else "falhou",
                stdout=proc.stdout or "",
                stderr=proc.stderr or "",
                execucao_id=exec_id,
            )

        cmd = [
            str(self.bin_ops),
            "promover",
            *alvo.argumentos_cli,
            "--sem-expurgo",
            "--sem-reiniciar-porta",
            *flags,
        ]
        if fase:
            cmd.extend(["--fase", fase])
        proc = subprocess.run(cmd, text=True, capture_output=True, env=env, check=False)
        depois = _sha_current_atual(self.prod_raiz, alvo.familia)
        return _extrair_resultado_subprocesso(alvo, proc, antes, depois)


class ExecutorFechamentoSubprocessoOps:
    """Executa expurgo único e reinício único da porta via `bin/ops`."""

    def __init__(self, *, bin_ops: Path) -> None:
        self.bin_ops = bin_ops

    def expurgar(self) -> int:
        proc = subprocess.run(
            [str(self.bin_ops), "expurgar"],
            text=True,
            capture_output=True,
            check=False,
        )
        return proc.returncode

    def reiniciar_porta(self, familia: str, sha: str) -> int:
        del familia, sha
        if os.environ.get("PF_RELEASE_PORTA", "1") != "1":
            return SAIDA_OK
        proc = subprocess.run(
            [str(self.bin_ops), "reiniciar", "porta"],
            text=True,
            capture_output=True,
            check=False,
        )
        return proc.returncode


def _emitir_recusa_validacao(exc: ErroValidacaoLote, *, como_json: bool) -> int:
    """Recusa o lote antes de tocar no host, pela tabela de desfechos do verbo."""
    recusa = Recusa(
        saida=SAIDA_USO,
        codigo=exc.codigo,
        onde="ops promover",
        recebido=exc.recebido,
        fatos={"orientacao": exc.orientacao},
    )
    if como_json:
        envelope = formato_lista([recusa], verbo="ops", ato="promover")
        sys.stdout.write(json.dumps(envelope, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return escrever(recusa, verbo="ops", ato="promover")


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    como_json = "--json" in args
    harness_dir = Path(os.environ.get("PF_HARNESS_DIR") or Path(__file__).resolve().parents[1])
    bin_ops = harness_dir / "bin" / "ops"
    prod_raiz = Path(os.environ.get("PF_RELEASE_RAIZ", "/opt/platafirma"))
    projecoes_dir = Path(os.environ.get("PF_PROJECOES_DIR") or (prod_raiz / "projecoes"))

    familias, stacks_por_slug = _carregar_familias_e_stacks(prod_raiz, projecoes_dir)
    try:
        plano_base = parsear_e_validar_alvos(
            args,
            familias_validas=familias,
            stacks_por_slug=stacks_por_slug,
        )
    except ErroValidacaoLote as exc:
        return _emitir_recusa_validacao(exc, como_json=como_json)

    consumidores_ui = _detectar_consumidores_ui(prod_raiz)
    deps_exige = _extrair_dependencias_exige(stacks_por_slug)
    ondas = tuple(
        ordenar_em_ondas(
            plano_base.alvos,
            consumidores_ui=consumidores_ui,
            dependencias_exige=deps_exige,
        )
    )
    plano = PlanoLote(
        alvos=plano_base.alvos,
        flags=plano_base.flags,
        como_json=plano_base.como_json,
        paralelismo=plano_base.paralelismo,
        ondas=ondas,
    )

    pipeline_ativo = os.environ.get("PF_PROMOVER_PIPELINE_ATIVO") == "1"
    executor = ExecutorSubprocessoOps(bin_ops=bin_ops, prod_raiz=prod_raiz)
    fechamento = ExecutorFechamentoSubprocessoOps(bin_ops=bin_ops)
    resultado = executar_lote(
        plano,
        executor_alvo=executor,
        executor_fechamento=fechamento,
        pipeline=pipeline_ativo,
    )

    if plano.como_json:
        sys.stdout.write(formatar_resultado_json(resultado, paralelismo=plano.paralelismo))
    else:
        sys.stdout.write(formatar_blocos_texto(resultado))
    sys.stdout.flush()
    return resultado.exit_code


if __name__ == "__main__":
    sys.exit(main())
