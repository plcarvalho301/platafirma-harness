"""esteira_admissao — predicados do gabarito da admissão (AD1 a AD6, card #4503).

Implementa os seis detectores mecânicos nomeados em `gabarito:admissao`:
- AD1: CARD_FORA_DE_EXECUCAO
- AD2: COMMIT_SEM_CARD
- AD3: TESTE_SEM_FICHA (com suporte à catraca para arquivos legados não tocados)
- AD4: TESTE_VINCULO_INVALIDO
- AD5: FICHA_SEM_ARQUIVO_COLETADO
- AD6: TESTE_SILENCIADO_CALADO
"""
from __future__ import annotations

import difflib
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .esteira import (
    AchadoEsteira,
    ContextoGuarda,
    Indeterminado,
    PredicadoEsteira,
    RetornoPredicado,
)
from .testes import ler_linha, listas_de_portao

_PASTAS_FORA = frozenset(
    {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "build", "dist"}
)
_CLASSES_SOBRE = frozenset({"componente", "servico", "stack", "tela"})
_ESTADOS_FECHADOS = frozenset(
    {"entregue", "fechada", "fechado", "cancelada", "cancelado", "descartada", "descartado", "resolvido", "saida", "englobada"}
)
_MOTIVO_ESTADO_CARD = "estado-do-card-mutavel"

_RE_CABECALHO_CAMPO = re.compile(r"^\s*#\s*(sobre|componente|verifica|exige)\s*:\s*(.+?)\s*$")
_RE_SILENCIO_MARCA = re.compile(r"\bpytest\.(?:mark\.(?:skipif|skip|xfail)|(?:skip|xfail)\s*\()")
_RE_ASSERT = re.compile(r"^\s*assert\b")
_RE_DEBITO_NUM = re.compile(r"#(\d+)")
_MAX_LINHAS_CABECALHO = 30


@dataclass(frozen=True, slots=True)
class CabecalhoTeste:
    """Vínculos extraídos dos comentários de topo de um arquivo de teste."""

    sobres: tuple[tuple[int, str], ...]
    verificas: tuple[tuple[int, str], ...]
    exiges: tuple[tuple[int, str], ...]

    @property
    def tem_par_multiplo(self) -> bool:
        return len(self.sobres) > 1 or len(self.verificas) > 1

    @property
    def linha_duplicada(self) -> int:
        if len(self.sobres) > 1:
            return self.sobres[1][0]
        if len(self.verificas) > 1:
            return self.verificas[1][0]
        return 1

    def todas_chaves(self) -> list[tuple[str, int, str]]:
        saida: list[tuple[str, int, str]] = []
        saida.extend(("sobre", ln, ch) for ln, ch in self.sobres)
        saida.extend(("verifica", ln, ch) for ln, ch in self.verificas)
        saida.extend(("exige", ln, ch) for ln, ch in self.exiges)
        return saida


def _eh_arquivo_pytest(nome: str) -> bool:
    return nome.endswith(".py") and (nome.startswith("test_") or nome.endswith("_test.py"))


def coletar_arquivos_pytest(raiz: Path) -> list[str]:
    """Coleta arquivos de teste pela convenção padrão do pytest (`test_*.py`, `*_test.py`)."""
    achados: list[str] = []
    for dirpath, dirs, nomes in os.walk(raiz):
        dirs[:] = sorted(d for d in dirs if d not in _PASTAS_FORA)
        pasta = Path(dirpath)
        for nome in sorted(nomes):
            if _eh_arquivo_pytest(nome):
                rel = (pasta / nome).relative_to(raiz).as_posix()
                achados.append(rel)
    return sorted(achados)


def _registrar_campo_cabecalho(
    lineno: int,
    campo: str,
    valor: str,
    grupos: dict[str, list[tuple[int, str]]],
) -> None:
    if campo == "componente":
        grupos["sobre"].append((lineno, valor if ":" in valor else f"componente:{valor}"))
    elif campo in ("sobre", "verifica"):
        grupos[campo].append((lineno, valor))
    elif campo == "exige":
        grupos["exige"].extend((lineno, p) for p in re.split(r"[\s,]+", valor) if p)


def ler_cabecalho_teste(texto: str) -> CabecalhoTeste:
    """Lê `# sobre:`, `# componente:` (transição), `# verifica:` e `# exige:` do topo do arquivo."""
    grupos: dict[str, list[tuple[int, str]]] = {"sobre": [], "verifica": [], "exige": []}

    for lineno, linha in enumerate(texto.splitlines()[:_MAX_LINHAS_CABECALHO], 1):
        limpa = linha.strip()
        if not limpa:
            continue
        if not limpa.startswith("#"):
            break
        match = _RE_CABECALHO_CAMPO.match(linha)
        if match:
            _registrar_campo_cabecalho(lineno, match.group(1), match.group(2).strip(), grupos)

    return CabecalhoTeste(
        sobres=tuple(grupos["sobre"]),
        verificas=tuple(grupos["verifica"]),
        exiges=tuple(grupos["exige"]),
    )


def _classe_da_chave(chave: str) -> str:
    return chave.split(":", 1)[0].strip() if ":" in chave else ""


_RE_CHAVE_DT = re.compile(
    r"^dt-((?:(?:\d{2}\.)?\d+)(?:-(?:(?:\d{2}\.)?\d+))*)(?:-|$)",
    re.IGNORECASE,
)
_RE_CHAVE_DT_CANONICA = re.compile(
    r"^(?:\d{2}|\d{4})\.(\d+)\.(?:dt|achado|desvio)$",
    re.IGNORECASE,
)
_RE_ANO_NUMERO_CARD = re.compile(r"^(?:(\d{4})|(\d{2}))\.(\d+)$")


def extrair_dts_da_chave(card: str) -> tuple[str, ...]:
    """Extrai referências de entrega pequena de `dt-<n>`, `dt-26.<n>`, `2026.<n>.dt` ou `dt-<n1>-<n2>[-<slug>]`."""
    limpo = card.strip()
    achado = _RE_CHAVE_DT.match(limpo)
    if achado is not None:
        return tuple(achado.group(1).split("-"))
    canon = _RE_CHAVE_DT_CANONICA.match(limpo)
    if canon is not None:
        return (canon.group(1),)
    return ()


def _normalizar_numero_card(card: str) -> str:
    limpo = card.strip().lstrip("#")
    if len(limpo) > 1 and limpo[0].lower() in {"s", "f", "e"} and limpo[1].isdigit():
        return limpo[1:]
    return limpo


def _regex_num_com_zeros(token: str) -> str:
    if "." in token:
        ano_txt, num_txt = token.split(".", 1)
        num_int = str(int(num_txt)) if num_txt.isdigit() and int(num_txt) > 0 else num_txt
        yy = ano_txt[-2:]
        return rf"(?:(?:20)?{re.escape(yy)}\.)?0*{re.escape(num_int)}"
    num_int = str(int(token)) if token.isdigit() and int(token) > 0 else token
    return rf"(?:(?:\d{{2}}|\d{{4}})\.)?0*{re.escape(num_int)}"


def _padrao_citacao_card(card: str) -> tuple[re.Pattern[str], str]:
    dts = extrair_dts_da_chave(card)
    if dts:
        alts = "|".join(_regex_num_com_zeros(n) for n in dts)
        rotulo = f"dt-{'-'.join(dts)}"
        padrao = re.compile(
            rf"(?i)(?:(?<!\w)#(?:{alts})\b|\bdts?\b(?:[-#\s,/]+(?:{alts}))+\b|\b(?:{alts})\.(?:dt|achado|desvio)\b)"
        )
        return padrao, rotulo
    num = _normalizar_numero_card(card)
    m_ano = _RE_ANO_NUMERO_CARD.match(num)
    if m_ano is not None:
        yy = (m_ano.group(1) or m_ano.group(2))[-2:]
        num_int = str(int(m_ano.group(3))) if int(m_ano.group(3)) > 0 else m_ano.group(3)
        padrao = re.compile(
            rf"(?i)(?:(?<!\w)#(?:(?:20)?{re.escape(yy)}\.)?0*{re.escape(num_int)}\b|\b(?:20)?{re.escape(yy)}\.0*{re.escape(num_int)}\b)"
        )
        return padrao, f"#{num}"
    if num.isdigit() and int(num) > 0:
        num_int = str(int(num))
        padrao = re.compile(
            rf"(?i)(?:(?<!\w)#(?:(?:\d{{2}}|\d{{4}})\.)?0*{re.escape(num_int)}\b|\b(?:\d{{2}}|\d{{4}})\.0*{re.escape(num_int)}\b)"
        )
        return padrao, f"#{num}"
    return re.compile(rf"(?<!\w)#{re.escape(num)}\b"), f"#{num}"


def card_fora_de_execucao(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """AD1: o card vinculado ao ramo não está em `em-execucao`/`em-mitigacao`/`mitigado` (ou `aberta` para `dt-<n>`)."""
    if ctx.rastreador is None:
        return Indeterminado("rastreador indisponível")
    if not ctx.card:
        return [
            AchadoEsteira(
                "card",
                1,
                "card não informado na guarda da admissão",
                reutilizavel=False,
                motivo_sem_reuso=_MOTIVO_ESTADO_CARD,
            )
        ]
    dts = extrair_dts_da_chave(ctx.card)
    estado = ctx.rastreador.estado(ctx.card)
    if dts:
        if estado is None:
            return Indeterminado(f"estado da entrega pequena {ctx.card} não lido no rastreador")
        if estado.strip().lower() not in {"aberta", "em-execucao"}:
            return [
                AchadoEsteira(
                    f"dt:{ctx.card}",
                    1,
                    f"entrega pequena {ctx.card} está em '{estado}' (esperado 'aberta')",
                    reutilizavel=False,
                    motivo_sem_reuso=_MOTIVO_ESTADO_CARD,
                )
            ]
        return []
    if estado is None:
        return Indeterminado(f"estado do card #{ctx.card} não lido no rastreador")
    if estado.strip().lower() not in {"em-execucao", "em-mitigacao", "mitigado"}:
        return [
            AchadoEsteira(
                f"card:{ctx.card}",
                1,
                f"card #{ctx.card} está em '{estado}' (esperado 'em-execucao' ou 'em-mitigacao')",
                reutilizavel=False,
                motivo_sem_reuso=_MOTIVO_ESTADO_CARD,
            )
        ]
    return []


def commit_sem_card(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """AD2: commit exclusivo do ramo não cita o número do card ou da entrega pequena na mensagem."""
    if ctx.git is None or not ctx.sha_main or not ctx.sha:
        return Indeterminado("git ou revisões main/ramo indisponíveis")
    if not ctx.card:
        return [AchadoEsteira("git", 1, "card não informado para verificar mensagens de commit")]

    padrao, rotulo = _padrao_citacao_card(ctx.card)
    base_ramo = _base_do_ramo(ctx)
    achados: list[AchadoEsteira] = []
    for commit_sha, mensagem in ctx.git.mensagens(base_ramo, ctx.sha):
        if not padrao.search(mensagem):
            curto = commit_sha[:8] or "HEAD"
            achados.append(
                AchadoEsteira(
                    f"commit:{curto}",
                    1,
                    f"commit {curto} não cita {rotulo} na mensagem",
                )
            )
    return achados


def _base_do_ramo(ctx: ContextoGuarda) -> str:
    """Resolve o merge-base entre `sha_main` e `sha` para isolar o diff real do ramo."""
    if ctx.git is None or not ctx.sha_main or not ctx.sha:
        return ctx.sha_main
    fn = getattr(ctx.git, "base_comum", None)
    if callable(fn):
        comum = fn(ctx.sha_main, ctx.sha)
        if comum:
            return comum
    return ctx.sha_main


def teste_sem_ficha(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """AD3: arquivo coletado pelo pytest sem cabeçalho de vínculo resolvido no catálogo."""
    if ctx.fichario is None or ctx.git is None or ctx.raiz is None or not ctx.sha_main or not ctx.sha:
        return Indeterminado("fichário, git ou árvore indisponíveis")

    base_ramo = _base_do_ramo(ctx)
    alterados = {Path(p).as_posix() for p in ctx.git.arquivos_alterados(base_ramo, ctx.sha)}
    achados: list[AchadoEsteira] = []

    for rel in coletar_arquivos_pytest(ctx.raiz):
        texto = (ctx.raiz / rel).read_text(encoding="utf-8", errors="replace")
        cab = ler_cabecalho_teste(texto)
        valido = False
        if cab.sobres:
            _, sobre = cab.sobres[0]
            if _classe_da_chave(sobre) in _CLASSES_SOBRE and ctx.fichario.ficha(sobre) is not None:
                valido = True
        if valido:
            continue

        eh_legado = rel not in alterados and ctx.git.conteudo(base_ramo, rel) is not None
        detalhe = (
            "arquivo de teste legado sem cabeçalho de vínculo resolvido"
            if eh_legado
            else "arquivo de teste novo ou alterado sem cabeçalho de vínculo resolvido"
        )
        achados.append(AchadoEsteira(rel, 1, detalhe, na_catraca=eh_legado))

    return achados


def teste_vinculo_invalido(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """AD4: arquivo de teste declara mais de um par `(sobre, verifica)` ou chave inexistente."""
    if ctx.fichario is None or ctx.raiz is None:
        return Indeterminado("fichário ou árvore indisponíveis")

    achados: list[AchadoEsteira] = []
    for rel in coletar_arquivos_pytest(ctx.raiz):
        texto = (ctx.raiz / rel).read_text(encoding="utf-8", errors="replace")
        cab = ler_cabecalho_teste(texto)
        if cab.tem_par_multiplo:
            achados.append(
                AchadoEsteira(
                    rel,
                    cab.linha_duplicada,
                    "arquivo declara mais de um par (sobre, verifica) no cabeçalho",
                )
            )
        for campo, lineno, chave in cab.todas_chaves():
            if ctx.fichario.ficha(chave) is None:
                achados.append(
                    AchadoEsteira(
                        rel,
                        lineno,
                        f"chave inexistente no catálogo em {campo}: {chave}",
                    )
                )
    return achados


def _caminhos_da_ficha_teste(ficha: Mapping[str, Any]) -> list[str]:
    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
    candidatos: list[Any] = [
        ficha.get("arquivo"),
        ficha.get("caminho"),
        dados.get("arquivo"),
        dados.get("caminho"),
    ]
    caminhos: list[str] = []
    for item in candidatos:
        if isinstance(item, str) and item.strip():
            caminhos.append(Path(item.strip()).as_posix())
        elif isinstance(item, (list, tuple)):
            for elem in item:
                if isinstance(elem, str) and elem.strip():
                    caminhos.append(Path(elem.strip()).as_posix())
    return list(dict.fromkeys(caminhos))


def _par_da_ficha_teste(ficha: Mapping[str, Any]) -> tuple[str | None, str | None]:
    ligs = ficha.get("ligacoes") if isinstance(ficha.get("ligacoes"), Mapping) else {}
    saida = ligs.get("saida") if isinstance(ligs.get("saida"), Mapping) else {}
    sobres = saida.get("trata-de") or saida.get("sobre") or []
    verificas = saida.get("verifica") or []
    sobre = str(sobres[0]).strip() if sobres else (str(ficha.get("sobre") or "").strip() or None)
    verifica = str(verificas[0]).strip() if verificas else (str(ficha.get("verifica") or "").strip() or None)
    return sobre, verifica


def _ficha_retirada(ficha: Mapping[str, Any]) -> bool:
    situacao = str(ficha.get("situacao") or "").strip().lower()
    return bool(ficha.get("retirada")) or situacao == "retirada"


def _par_do_cabecalho(texto: str) -> tuple[str, str | None] | None:
    cab = ler_cabecalho_teste(texto)
    if not cab.sobres:
        return None
    verifica = cab.verificas[0][1] if cab.verificas else None
    return cab.sobres[0][1], verifica


def _cabecalhos_da_main(ctx: ContextoGuarda, coletados: set[str]) -> tuple[set[tuple[str, str | None]], bool] | None:
    """Pares declarados nos testes da main e se a main ainda tem teste sem cabeçalho.

    Os candidatos são os arquivos coletados agora e os arquivos de teste que a
    mudança tocou (inclusive os apagados), lidos na revisão da main. Sem git ou
    sem a revisão da main, devolve `None`, e o AD5 julga sem o resguardo.
    """
    if ctx.git is None or not ctx.sha_main or not ctx.sha:
        return None
    base_ramo = _base_do_ramo(ctx)
    tocados = {
        Path(p).as_posix()
        for p in ctx.git.arquivos_alterados(base_ramo, ctx.sha)
        if _eh_arquivo_pytest(Path(p).name)
    }
    pares: set[tuple[str, str | None]] = set()
    sem_cabecalho = False
    for rel in sorted(coletados | tocados):
        texto = ctx.git.conteudo(base_ramo, rel)
        if texto is None:
            continue
        par = _par_do_cabecalho(texto)
        if par is None:
            sem_cabecalho = True
        else:
            pares.add(par)
    return pares, sem_cabecalho


def ficha_sem_arquivo_coletado(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """AD5: ficha de teste do repositório não tem arquivo presente e coletado pelo pytest.

    Resguardo da transição de cabeçalho: a ficha sem caminho cujo par
    `(sobre, verifica)` também falta nos cabeçalhos da main não barra enquanto a
    main ainda tiver teste sem cabeçalho, porque o arquivo dela é um desses
    legados, que o AD3 já acompanha. A ficha cujo par a main declarava e a
    mudança tirou barra sempre, e o resguardo acaba quando a main migrar.
    """
    if ctx.fichario is None or ctx.raiz is None:
        return Indeterminado("fichário ou árvore indisponíveis")

    coletados = set(coletar_arquivos_pytest(ctx.raiz))
    pares_coletados: set[tuple[str, str | None]] = set()
    for rel in coletados:
        par = _par_do_cabecalho((ctx.raiz / rel).read_text(encoding="utf-8", errors="replace"))
        if par is not None:
            pares_coletados.add(par)

    main: tuple[set[tuple[str, str | None]], bool] | None = None
    main_lida = False
    achados: list[AchadoEsteira] = []
    for ficha in ctx.fichario.fichas_de_teste(ctx.familia):
        if _ficha_retirada(ficha):
            continue
        chave = str(ficha.get("chave") or "teste:?").strip()
        caminhos = _caminhos_da_ficha_teste(ficha)
        if caminhos:
            if not any(c in coletados for c in caminhos):
                achados.append(
                    AchadoEsteira(
                        caminhos[0],
                        1,
                        f"ficha {chave} sem arquivo coletado pelo pytest ({caminhos[0]})",
                    )
                )
            continue

        sobre, verifica = _par_da_ficha_teste(ficha)
        if sobre and (sobre, verifica) not in pares_coletados:
            if not main_lida:
                main, main_lida = _cabecalhos_da_main(ctx, coletados), True
            if main is not None:
                pares_main, transicao_aberta = main
                if transicao_aberta and (sobre, verifica) not in pares_main:
                    continue
            achados.append(
                AchadoEsteira(
                    chave,
                    1,
                    f"ficha {chave} sem arquivo correspondente coletado pelo pytest",
                )
            )
    return achados


def _debito_aberto(ctx: ContextoGuarda, debito_id: str) -> bool:
    if ctx.rastreador is None:
        return True
    estado_deb = ctx.rastreador.estado(debito_id)
    return estado_deb is not None and estado_deb.strip().lower() not in _ESTADOS_FECHADOS


def _coletar_quarentenas_arquivo(verdes: Path, raiz_res: Path, ctx: ContextoGuarda) -> set[str]:
    try:
        texto = verdes.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    vigentes: set[str] = set()
    for lineno, bruta in enumerate(texto.splitlines(), 1):
        linha = ler_linha(bruta, lineno)
        if linha is None or not linha.quarentena:
            continue
        m_deb = _RE_DEBITO_NUM.search(linha.quarentena)
        if not m_deb or not _debito_aberto(ctx, m_deb.group(1)):
            continue
        for base in (raiz_res, verdes.parent):
            candidato = (base / linha.arquivo).resolve()
            if candidato.is_relative_to(raiz_res):
                vigentes.add(candidato.relative_to(raiz_res).as_posix())
        vigentes.add(Path(linha.arquivo).as_posix())
    return vigentes


def _quarentenas_vigentes(ctx: ContextoGuarda) -> set[str]:
    """Lê linhas com `quarentena #<débito>` em arquivos `VERDES` e valida se o débito está aberto."""
    if ctx.raiz is None:
        return set()
    raiz_res = ctx.raiz.resolve()
    vigentes: set[str] = set()
    for verdes in listas_de_portao(ctx.raiz):
        vigentes |= _coletar_quarentenas_arquivo(verdes, raiz_res, ctx)
    return vigentes


def _citado_no_card(rel: str, texto_card: str) -> bool:
    if not texto_card:
        return False
    return rel in texto_card or Path(rel).name in texto_card


def _achados_silenciamento_arquivo(rel: str, antes: str, depois: str) -> list[AchadoEsteira]:
    linhas_antes = antes.splitlines()
    linhas_depois = depois.splitlines()
    matcher = difflib.SequenceMatcher(None, linhas_antes, linhas_depois)
    achados: list[AchadoEsteira] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        for idx in range(j1, j2):
            ln_nova = linhas_depois[idx]
            if _RE_SILENCIO_MARCA.search(ln_nova):
                achados.append(
                    AchadoEsteira(
                        rel,
                        idx + 1,
                        f"diff acrescenta supressão de teste ({ln_nova.strip()})",
                    )
                )

        asserts_removidos = [idx for idx in range(i1, i2) if _RE_ASSERT.match(linhas_antes[idx])]
        asserts_adicionados = [idx for idx in range(j1, j2) if _RE_ASSERT.match(linhas_depois[idx])]
        excedente = len(asserts_removidos) - len(asserts_adicionados)
        if excedente > 0:
            for idx_ant in asserts_removidos[:excedente]:
                linha_rel = min(j1 + 1, max(1, len(linhas_depois)))
                achados.append(
                    AchadoEsteira(
                        rel,
                        linha_rel,
                        f"diff remove asserção sem declaração no card ({linhas_antes[idx_ant].strip()})",
                    )
                )
    return achados


def teste_silenciado_calado(ctx: ContextoGuarda, _item: Mapping[str, Any]) -> RetornoPredicado:
    """AD6: diff acrescenta skip/skipif/xfail ou remove assert sem declaração no card nem quarentena."""
    if ctx.git is None or not ctx.sha_main or not ctx.sha:
        return Indeterminado("git ou revisões main/ramo indisponíveis")

    texto_card = ""
    if ctx.rastreador is not None and ctx.card:
        texto_card = ctx.rastreador.texto_do_card(ctx.card) or ""

    quarentenas = _quarentenas_vigentes(ctx)
    achados: list[AchadoEsteira] = []
    base_ramo = _base_do_ramo(ctx)

    for bruto in ctx.git.arquivos_alterados(base_ramo, ctx.sha):
        rel = Path(bruto).as_posix()
        if not _eh_arquivo_pytest(Path(rel).name):
            continue
        if _citado_no_card(rel, texto_card) or rel in quarentenas:
            continue

        antes = ctx.git.conteudo(base_ramo, rel) or ""
        depois = ctx.git.conteudo(ctx.sha, rel)
        if depois is None and ctx.raiz is not None:
            try:
                depois = (ctx.raiz / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                depois = ""
        if depois is None:
            depois = ""
        achados.extend(_achados_silenciamento_arquivo(rel, antes, depois))

    return achados


PREDICADOS_ADMISSAO: dict[str, PredicadoEsteira] = {
    "CARD_FORA_DE_EXECUCAO": card_fora_de_execucao,
    "COMMIT_SEM_CARD": commit_sem_card,
    "TESTE_SEM_FICHA": teste_sem_ficha,
    "TESTE_VINCULO_INVALIDO": teste_vinculo_invalido,
    "FICHA_SEM_ARQUIVO_COLETADO": ficha_sem_arquivo_coletado,
    "TESTE_SILENCIADO_CALADO": teste_silenciado_calado,
}
