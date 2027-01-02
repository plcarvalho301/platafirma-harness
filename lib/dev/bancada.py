# componente: componente:verbo-repo
"""Gestão da bancada isolada de cada item de trabalho (card ou item da lousa) e operações fora do caminho até a `main`.

Reusa diretamente as camadas comuns da casa:
- `raizes` (`lib/raizes.py`) para resolução e confinamento da raiz da bancada;
- `cliente_io` (`lib/cliente_io`) para leitura/fatiamento, vedação, política e cliente do escritor;
- `oplog` (`lib/oplog.py`) e o registro do escritor para apurar arquivos da sessão em `commitar`.
"""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import oplog
from cliente_io.escritor import OpcoesExecucao, executar_ato_escrever, verbo_esta_ligado
from cliente_io.escritor_borda import (
    carregar_politica,
    ler_token_descritor,
    parsear_patch_estrito,
    parsear_trecho,
)
from cliente_io.escritor_tipos import (
    ContextoEscrita,
    PatchEstrito,
    PoliticaEscrita,
    RecusaEscrita,
    TrocaTrecho,
)
from cliente_io.fatiar import ler_conteudo_verbo
from cliente_io.vedacao import AlvoReservadoSeg, alvo_reservado_seg, eh_reservado_seg, eh_segredo
from raizes import BancadaProibida, validar_bancada
from rastreador.estagio import padrao_de_citacao

from .forge import Forge, eh_ref_main
from .pastas_declaradas import ler_declaradas, pasta_que_toca
from .portas import (
    DetalheErro,
    ErroDev,
    ErroForgeServidor,
    ForgeIndisponivel,
    MainAndou,
    Mudancas,
)
from .trava_testes import (
    exigir_diff_ok,
    validar_abertura_modo,
    validar_escrita_caminho,
    validar_mudancas_ramo,
)

REPOS_DIRETO_EM_MAIN = frozenset({"platafirma-casa"})
_MARCADORES_CONFLITO = ("<<<<<<<", "=======", ">>>>>>>", "|||||||")


def tem_marcadores_conflito(texto: str) -> bool:
    """Indica se o texto ainda contém marcadores de conflito de merge/rebase do git."""
    for linha in texto.splitlines():
        if linha.startswith(_MARCADORES_CONFLITO):
            return True
    return False
_TIMEOUT_GIT_PADRAO_S = 60
_TIMEOUT_SESSAO_S = 10
_SAIDA_ACESSO = 4
_SAIDA_FALHA_PARCIAL = 3
_PAR_DISTANCIA = 2  # `rev-list --left-right --count` devolve atrás e à frente
_MODO_EXECUTAVEL = 0o755
_TAMANHO_LOTE_GREP = 250
_PARTES_LINHA_GREP = 3




_TETO_RESUMO_COMMIT = 260
_RE_PRE_COMMIT_ITEM = re.compile(r"^\s*\[([^\]]+)\]\s+([^\s:]+)(?::(\d+))?:\s*(.+)$")
_RE_PRE_COMMIT_CURA = re.compile(r"^\s*cura:\s*(.+)$")
_SINAIS_AUTORIA_GIT = (
    "author identity unknown",
    "unable to auto-detect email address",
    "please tell me who you are",
    "empty ident name",
    "user.name",
    "user.email",
)


def _truncar_texto(texto: str, teto: int = _TETO_RESUMO_COMMIT) -> str:
    limpo = texto.strip()
    return limpo if len(limpo) <= teto else limpo[: teto - 1].rstrip() + "…"


def _juntar_unicos(itens: Sequence[str], sep: str, teto: int = _TETO_RESUMO_COMMIT) -> str:
    vistos: dict[str, None] = {}
    for item in itens:
        texto = item.strip()
        if texto:
            vistos[texto] = None
    return _truncar_texto(sep.join(vistos), teto)


def _resumir_erro_git(saida_erro: str) -> str:
    linhas = [ln.strip() for ln in saida_erro.splitlines() if ln.strip()]
    uteis = [ln for ln in linhas if not ln.startswith(("hint:", "***", "Run", "git config"))]
    escolhidas = uteis or linhas
    if not escolhidas:
        return "git commit falhou sem mensagem"
    return _juntar_unicos(escolhidas, " | ")


def _extrair_pre_commit(saida_erro: str) -> dict[str, str] | None:
    conferencias: list[str] = []
    arquivos: list[str] = []
    motivos: list[str] = []
    curas: list[str] = []
    for linha in saida_erro.splitlines():
        m_item = _RE_PRE_COMMIT_ITEM.match(linha)
        if m_item:
            mod, arq, num, desc = m_item.groups()
            conferencias.append(mod)
            arquivos.append(arq)
            loc = f"{arq}:{num}" if num else arq
            motivos.append(f"{loc}: {desc.strip()}")
            continue
        m_cura = _RE_PRE_COMMIT_CURA.match(linha)
        if m_cura:
            curas.append(m_cura.group(1))
    if not conferencias and "pre-commit:" not in saida_erro:
        return None
    fatos = {
        "conferencia": _juntar_unicos(conferencias, ", ") or "pre-commit",
        "motivo": _juntar_unicos(motivos, "; ") or _resumir_erro_git(saida_erro),
    }
    arqs_txt = _juntar_unicos(arquivos, ", ")
    if arqs_txt:
        fatos["arquivos"] = arqs_txt
    curas_txt = _juntar_unicos(curas, "; ")
    if curas_txt:
        fatos["cura_conferencia"] = curas_txt
    return fatos


def _classificar_falha_commit(
    saida_erro: str,
    repositorio: str,
    card: str | None,
) -> ErroDev:
    pre = _extrair_pre_commit(saida_erro)
    if pre is not None:
        fatos = {**pre, "repositorio": repositorio}
        if card:
            fatos["card"] = card
        return ErroDev(
            2,
            "commit-recusado",
            DetalheErro(
                onde="dev commitar",
                recebido=fatos.get("arquivos") or fatos["conferencia"],
                regra="O commit precisa cumprir as conferências de pre-commit da bancada.",
                cura=f"Conferência {fatos['conferencia']} recusou o commit: {fatos['motivo']}.",
                fatos=fatos,
            ),
        )
    erro_git = _resumir_erro_git(saida_erro)
    fatos_git: dict[str, str] = {"erro_git": erro_git, "repositorio": repositorio}
    if card:
        fatos_git["card"] = card
    baixo = saida_erro.lower()
    if any(sinal in baixo for sinal in _SINAIS_AUTORIA_GIT):
        fatos_git["causa"] = "autoria-ausente"
    return ErroDev(
        3,
        "git-commit-falhou",
        DetalheErro(
            onde="dev commitar",
            recebido=erro_git,
            regra="O comando git commit precisa concluir na bancada.",
            cura=f"O git recusou o commit: {erro_git}.",
            fatos=fatos_git,
        ),
    )


_LINHAS_CABECALHO_COMPONENTE = 12
_RE_LINHA_COMENTARIO = re.compile(r"^(?:#|//|--)")
_RE_COMENTARIO_COMPONENTE = re.compile(
    r"^(?:#(?!\!)|//|--)\s*componente\s*:\s*(?:componente:)?([a-z0-9][a-z0-9-]*)\s*$"
)


def _componente_do_arquivo(arq: Path) -> str | None:
    """Lê a linha `# componente: componente:<slug>` do bloco inicial de comentários do arquivo."""
    try:
        with arq.open(encoding="utf-8", errors="replace") as fh:
            linhas = [next(fh, "") for _ in range(_LINHAS_CABECALHO_COMPONENTE)]
    except OSError:
        return None
    iniciou = False
    for i, linha_crua in enumerate(linhas):
        linha = linha_crua.lstrip("\ufeff").strip()
        if i == 0 and linha.startswith("#!"):
            continue
        if not linha:
            if iniciou:
                break
            continue
        if not _RE_LINHA_COMENTARIO.match(linha):
            break
        iniciou = True
        casamento = _RE_COMENTARIO_COMPONENTE.match(linha)
        if casamento:
            return f"componente:{casamento.group(1)}"
    return None


def _componentes_dos_arquivos(wt: Path, caminhos: Sequence[str]) -> frozenset[str]:
    """Componentes declarados no cabeçalho dos arquivos commitados (o apagado não conta)."""
    achados = {_componente_do_arquivo(wt / c) for c in caminhos if (wt / c).is_file()}
    return frozenset(a for a in achados if a)


_PREFIXO_CARD = "card:"
_FORA_DO_NOME_DE_RAMO = re.compile(r"[^0-9A-Za-z._-]+")


def _limpar_card(card: str) -> str:
    """Normaliza a chave do item de trabalho para nome de ramo, de pasta e de mudança.

    A bancada abre por card ou por item da lousa. `#4499`, `card:4499` e `4499` dão `4499`;
    `turno:o20261209T015719-cf98db` dá `turno-o20261209T015719-cf98db`, porque o git não
    aceita dois-pontos, espaço e outros sinais no nome do ramo.
    """
    chave = card.strip().lstrip("#")
    if chave.startswith(_PREFIXO_CARD):
        chave = chave[len(_PREFIXO_CARD):].lstrip("#")
    chave = _FORA_DO_NOME_DE_RAMO.sub("-", chave)
    chave = re.sub(r"\.{2,}", ".", chave).strip("-.")
    if chave.endswith(".lock"):
        chave = chave[: -len(".lock")] + "-lock"
    return chave


_RE_CARD_ANO_NUMERO = re.compile(r"^(?:(\d{4})|(\d{2}))\.(\d+)$")


def _mensagem_cita_card(mensagem: str, limpo: str) -> bool:
    """Indica se a mensagem já cita o card em forma aceita por AD2."""
    if limpo.isdigit() and int(limpo) > 0:
        num = str(int(limpo))
        return bool(
            re.search(
                rf"(?i)(?:(?<!\w)#(?:(?:\d{{2}}|\d{{4}})\.)?0*{re.escape(num)}\b"
                rf"|\b(?:\d{{2}}|\d{{4}})\.0*{re.escape(num)}\b)",
                mensagem,
            )
        )
    m_ano = _RE_CARD_ANO_NUMERO.match(limpo)
    if m_ano is not None:
        yy = (m_ano.group(1) or m_ano.group(2))[-2:]
        num = str(int(m_ano.group(3))) if int(m_ano.group(3)) > 0 else m_ano.group(3)
        return bool(
            re.search(
                rf"(?i)(?:(?<!\w)#(?:(?:20)?{re.escape(yy)}\.)?0*{re.escape(num)}\b"
                rf"|\b(?:20)?{re.escape(yy)}\.0*{re.escape(num)}\b)",
                mensagem,
            )
        )
    com_sigla = padrao_de_citacao(limpo)
    if com_sigla is not None:
        return com_sigla.search(mensagem) is not None
    return f"#{limpo}" in mensagem or limpo in mensagem


def blob_sha1(dados: bytes) -> str:
    """Calcula o SHA-1 canônico de git blob."""
    cab = f"blob {len(dados)}\0".encode("ascii")
    return hashlib.sha1(cab + dados, usedforsecurity=False).hexdigest()


def _eh_texto_vedado_leitura(bruto: str, *, repositorio: str | None = None, raiz: Path | None = None) -> bool:
    return (
        not bruto
        or not bruto.strip()
        or "\x00" in bruto
        or eh_segredo(bruto)
        or eh_reservado_seg(bruto, raiz=raiz, repositorio=repositorio)
    )


def _alvo_reservado_leitura(
    caminho: str | Path,
    raiz: Path | None = None,
    *,
    repositorio: str | None = None,
    bancada_card: str | None = None,
) -> AlvoReservadoSeg | None:
    """Identifica se o caminho é reservado à leitura pelo verbo `seg`."""
    direto = alvo_reservado_seg(caminho, raiz=raiz, repositorio=repositorio, bancada_card=bancada_card)
    if direto is not None:
        return direto
    if raiz is None:
        return None
    try:
        p = Path(caminho)
        alvo = p if p.is_absolute() else (raiz / p)
        resolvido = alvo.resolve(strict=False)
        raiz_real = raiz.resolve(strict=False)
        candidatos = [str(alvo), str(resolvido)]
        if resolvido.is_relative_to(raiz_real):
            candidatos.append(resolvido.relative_to(raiz_real).as_posix())
        for cand in candidatos:
            achado = alvo_reservado_seg(cand, raiz=raiz, repositorio=repositorio, bancada_card=bancada_card)
            if achado is not None:
                return achado
    except OSError:
        return None
    return None


def _erro_reservado_seg(onde: str, caminho: str, reservado: AlvoReservadoSeg) -> ErroDev:
    fatos: dict[str, Any] = {
        "caminho": caminho,
        "chamada": reservado.chamada,
        "morada": reservado.morada,
    }
    if reservado.alvo:
        fatos["alvo"] = reservado.alvo
    if reservado.bancada:
        fatos["bancada"] = reservado.bancada
    return ErroDev(
        4,
        "leitura-reservada-ao-seg",
        DetalheErro(
            onde=onde,
            recebido=caminho,
            regra="politica:0007",
            cura=f"A leitura de {caminho} é reservada ao verbo de segurança; use `{reservado.chamada}`."
            ,
            proximo=reservado.chamada,
            fatos=fatos,
        ),
    )


def _eh_caminho_vedado_leitura(
    caminho: str | Path,
    raiz: Path | None = None,
    *,
    repositorio: str | None = None,
) -> bool:
    """Indica se `caminho` toca segredo ou artefato reservado fora do leitor geral (`politica:0007`)."""
    if _eh_texto_vedado_leitura(str(caminho), repositorio=repositorio, raiz=raiz):
        return True
    if raiz is None:
        return False
    vedado = False
    try:
        p = Path(caminho)
        alvo = p if p.is_absolute() else (raiz / p)
        resolvido = alvo.resolve(strict=False)
        raiz_real = raiz.resolve(strict=False)
        candidatos = [str(alvo), str(resolvido)]
        if resolvido.is_relative_to(raiz_real):
            candidatos.append(resolvido.relative_to(raiz_real).as_posix())
        vedado = any(_eh_texto_vedado_leitura(c, repositorio=repositorio, raiz=raiz) for c in candidatos)
    except OSError:
        vedado = True
    return vedado


def _caminho_de_busca(caminho: str | None) -> str | None:
    """Reduz a raiz da área de busca («.», «./» ou vazio) a busca sem caminho.

    A raiz não é superfície vedada: cada arquivo listado segue filtrado um a um por
    `_eh_caminho_vedado_leitura` antes do grep e na saída (incidente 5015).
    """
    if caminho is None:
        return None
    bruto = str(caminho).replace("\\", "/").strip()
    return None if posixpath.normpath(bruto or ".") == "." else caminho


def _sanitizar_url_webhook(url: str) -> str:
    """Remove userinfo e substitui query string da URL do webhook antes de filtrar ou emitir."""
    bruto = str(url or "")
    p = urlsplit(bruto)
    if p.scheme and p.netloc:
        host = p.netloc.rsplit("@", 1)[-1]
        sufixo = "?(query omitida)" if p.query else ""
        seguro = f"{p.scheme}://{host}{p.path}{sufixo}"
    else:
        seguro = bruto.split("?", 1)[0].split("#", 1)[0]
    return " ".join(seguro.split()) or "-"


def _eh_superficie_vedada(politica: PoliticaEscrita, caminho: str | Path) -> bool:
    bruto = str(caminho).replace("\\", "/").strip()
    if not bruto:
        return False
    if eh_segredo(bruto):
        return True
    norm = bruto.lstrip("/")
    while norm.startswith("./"):
        norm = norm[2:]
    partes = [p for p in norm.split("/") if p]
    nome = partes[-1] if partes else ""
    if nome in politica.nomes_vedados:
        return True
    if any(nome.startswith(pref) for pref in politica.prefixos_nome_vedados):
        return True
    if any(nome.endswith(suf) for suf in politica.sufixos_vedados):
        return True
    if any(seg in politica.segmentos_vedados for seg in partes):
        return True
    if any(bruto == pref or bruto.startswith(pref.rstrip("/") + "/") for pref in politica.prefixos_caminho_vedados):
        return True
    return any(norm == rel or norm.startswith(rel.rstrip("/") + "/") for rel in politica.caminhos_relativos_vedados)


def _aplicar_trecho_local(atual: str, trecho: TrocaTrecho) -> str:
    ocorrencias = atual.count(trecho.antes)
    if ocorrencias == 0:
        raise ErroDev(
            2,
            "trecho-nao-encontrado",
            DetalheErro(onde="dev gravar", recebido=trecho.antes[:80], regra="O trecho 'antes' precisa existir no arquivo."),
        )
    if ocorrencias > 1 and not trecho.todos:
        raise ErroDev(
            2,
            "trecho-ambiguo",
            DetalheErro(onde="dev gravar", recebido=f"{ocorrencias} ocorrencias", regra="O trecho 'antes' deve ser único ou marcar todos=true."),
        )
    return atual.replace(trecho.antes, trecho.depois) if trecho.todos else atual.replace(trecho.antes, trecho.depois, 1)


def _aplicar_hunk_local(linhas: list[str], pos: int, hunk_linhas: tuple[str, ...]) -> tuple[list[str], int]:
    saida: list[str] = []
    idx = pos
    for raw in hunk_linhas:
        if raw.startswith("\\"):
            continue
        pref, corpo = raw[0], raw[1:]
        if pref == " ":
            if idx >= len(linhas) or linhas[idx] != corpo:
                raise ErroDev(2, "patch-invalido", DetalheErro(onde="dev gravar", recebido=corpo.strip(), regra="Contexto do hunk não coincide com o arquivo."))
            saida.append(linhas[idx])
            idx += 1
        elif pref == "-":
            if idx >= len(linhas) or linhas[idx] != corpo:
                raise ErroDev(2, "patch-invalido", DetalheErro(onde="dev gravar", recebido=corpo.strip(), regra="Linha removida no hunk não coincide com o arquivo."))
            idx += 1
        elif pref == "+":
            saida.append(corpo)
    return saida, idx


def _aplicar_patch_local(atual: str, patch: PatchEstrito) -> str:
    linhas = atual.splitlines(keepends=True)
    resultado: list[str] = []
    cursor = 0
    for hunk in patch.hunks:
        # `@@ -N,0 +M,k @@` insere depois da linha N do original, e N = 0 é o topo do arquivo.
        inicio = hunk.old_start if hunk.old_count == 0 else max(0, hunk.old_start - 1)
        if inicio < cursor or inicio > len(linhas):
            raise ErroDev(2, "patch-invalido", DetalheErro(onde="dev gravar", recebido=f"@@ -{hunk.old_start}", regra="Hunk fora de ordem ou além do fim do arquivo."))
        resultado.extend(linhas[cursor:inicio])
        bloco, cursor = _aplicar_hunk_local(linhas, inicio, hunk.linhas)
        resultado.extend(bloco)
    resultado.extend(linhas[cursor:])
    return "".join(resultado)


def _erro_recusa_escrita(exc: RecusaEscrita) -> ErroDev:
    prim = exc.erros[0]
    return ErroDev(
        prim.saida,
        prim.codigo,
        DetalheErro(
            onde=prim.onde,
            recebido=prim.recebido,
            regra=prim.regra,
            cura=prim.cura,
            proximo=prim.proximo,
        ),
    )


def resolver_raiz_bancada(env: Mapping[str, str] | None = None) -> Path:
    """Resolve e valida a raiz da bancada a partir da conta, sem criar diretórios."""
    e = os.environ if env is None else env
    bruto = e.get("PLATAFIRMA_BANCADA", "").strip()
    arq_cfg = Path(
        e.get("PLATAFIRMA_ARQUIVO_BANCADA", "").strip()
        or str(Path.home() / ".config" / "platafirma" / "bancada")
    )
    if not bruto:
        try:
            linhas = arq_cfg.read_text(encoding="utf-8").splitlines()
        except OSError:
            linhas = []
        bruto = linhas[0].strip() if linhas else ""

    if not bruto:
        raise ErroDev(
            3,
            "dependencia-indisponivel",
            DetalheErro(
                onde="ambiente",
                recebido="PLATAFIRMA_BANCADA",
                regra="A conta precisa declarar a raiz da bancada em PLATAFIRMA_BANCADA ou no arquivo de configuração.",
                cura=f"Defina PLATAFIRMA_BANCADA ou grave a raiz em {arq_cfg}.",
            ),
        )

    caminho = Path(bruto).expanduser()
    try:
        return validar_bancada(caminho)
    except BancadaProibida as exc:
        raise ErroDev(
            4,
            "acesso-negado",
            DetalheErro(
                onde="ambiente",
                recebido=bruto,
                regra="A raiz da bancada precisa ficar fora da release e da instância.",
                cura=str(exc),
            ),
        ) from exc


def resolver_caminho_seguro(bancada: Path, caminho_rel: str) -> Path:
    """Resolve `caminho_rel` dentro de `bancada`, barrando escape lexical ou por symlink."""
    texto = caminho_rel.strip()
    if not texto or texto.startswith("/") or ".." in Path(texto).parts:
        raise ErroDev(
            2,
            "caminho-fora-da-raiz",
            DetalheErro(
                onde="caminho",
                recebido=caminho_rel,
                regra="O caminho precisa ser relativo à raiz da bancada e não pode escapar dela.",
                cura="Informe um caminho relativo dentro da bancada, sem '..' nem barra inicial.",
            ),
        )
    raiz_real = bancada.resolve()
    alvo = bancada / texto
    try:
        alvo.resolve().relative_to(raiz_real)
    except ValueError as exc:
        raise ErroDev(
            2,
            "caminho-fora-da-raiz",
            DetalheErro(
                onde="caminho",
                recebido=caminho_rel,
                regra="O caminho resolvido (inclusive por link simbólico) precisa permanecer dentro da bancada.",
                cura="Use apenas caminhos contidos na raiz da bancada.",
            ),
        ) from exc
    return alvo


@dataclass(frozen=True, slots=True)
class ConfigBancada:
    """Dependências e configurações agrupadas para `ServicoBancada`."""

    raiz_bancada: Path
    forge: Forge
    cadeira: str = "engenharia"
    mudancas: Mudancas | None = None
    arquivos_sessao: Callable[[str, Path], Sequence[str]] | None = None
    git_bin: str = "git"
    env: Mapping[str, str] | None = None
    timeout_git_s: int = _TIMEOUT_GIT_PADRAO_S
    usar_escritor: bool = False


@dataclass(frozen=True, slots=True)
class OpcoesLeituraArquivo:
    """Opções de leitura delegadas a `leitura.verbo`."""

    linhas: str | None = None
    versao: str | None = None
    offset: int | None = None
    max_bytes: int | None = None
    inteiro: bool = True
    numerar: bool = False


@dataclass(frozen=True, slots=True)
class OpcoesBuscaTexto:
    """Opções de busca textual segura em bancada ou revisão de repositório."""

    termos: tuple[str, ...]
    caminho: str | None = None
    versao: str | None = None
    literal: bool = False
    ignore_case: bool = False


@dataclass(frozen=True, slots=True)
class _AlvoBuscaGit:
    raiz: Path
    ref: str | None
    raiz_vedacao: Path | None
    repositorio: str | None = None


@dataclass(frozen=True, slots=True)
class OpcoesGravacao:
    """Opções de escrita de arquivo na bancada."""

    versao: str | None = None
    formato: str = "inteiro"
    pedido: str | None = None


@dataclass(frozen=True, slots=True)
class PedidoTrazer:
    """Parâmetros agrupados para copiar arquivo entre repositórios."""

    origem_repo: str
    revisao: str
    caminho_origem: str
    caminho_destino: str | None = None


@dataclass(frozen=True, slots=True)
class ResultadoOperacao:
    """Resultado padronizado de uma operação do verbo `dev`."""

    primeira_linha: str
    linhas: tuple[str, ...] = ()
    dados: dict[str, Any] | None = None
    saida: int = 0

    def texto_stdout(self) -> str:
        """Formata a saída padrão com a primeira linha contratual seguida das linhas extras."""
        todas = [self.primeira_linha, *self.linhas] if self.primeira_linha else list(self.linhas)
        return "\n".join(todas) + "\n" if todas else ""


def _rodar_git(
    cwd: Path,
    args: Sequence[str],
    *,
    git_bin: str = "git",
    env: Mapping[str, str] | None = None,
    timeout_s: int = _TIMEOUT_GIT_PADRAO_S,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [git_bin, "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=False,
        env=dict(os.environ if env is None else env),
        timeout=timeout_s,
    )


def _montar_arvore_resgate(
    bancada: Path,
    head_sha: str,
    git_bin: str,
    base_env: Mapping[str, str],
) -> str:
    with tempfile.NamedTemporaryFile(prefix="pf-resgate-idx-", delete=False) as tmp:
        idx_tmp = Path(tmp.name)
    try:
        idx_tmp.unlink(missing_ok=True)
        env_idx = {**base_env, "GIT_INDEX_FILE": str(idx_tmp)}
        if head_sha:
            _rodar_git(bancada, ["read-tree", head_sha], git_bin=git_bin, env=env_idx)
        add_p = _rodar_git(bancada, ["add", "-A"], git_bin=git_bin, env=env_idx)
        tree_p = _rodar_git(bancada, ["write-tree"], git_bin=git_bin, env=env_idx) if add_p.returncode == 0 else add_p
        if tree_p.returncode != 0:
            raise ErroDev(
                5,
                "indeterminavel",
                DetalheErro(
                    onde="resgate",
                    recebido=tree_p.stderr.strip(),
                    regra="Sobras da bancada precisam ser preservadas antes da remoção.",
                    cura="Verifique o estado do git na bancada antes de repetir.",
                ),
            )
        return tree_p.stdout.strip()
    finally:
        idx_tmp.unlink(missing_ok=True)


def _gravar_commit_resgate(
    tree_sha: str,
    head_sha: str,
    mensagem: str,
    exec_git: Callable[[list[str]], subprocess.CompletedProcess[str]],
) -> str:
    commit_args = (
        ["commit-tree", tree_sha, "-p", head_sha, "-m", mensagem]
        if head_sha
        else ["commit-tree", tree_sha, "-m", mensagem]
    )
    commit_p = exec_git(commit_args)
    if commit_p.returncode != 0:
        raise ErroDev(
            5,
            "indeterminavel",
            DetalheErro(
                onde="resgate",
                recebido=commit_p.stderr.strip(),
                regra="Sobras da bancada precisam ser preservadas antes da remoção.",
                cura="Confira user.name e user.email do git na conta.",
            ),
        )
    return commit_p.stdout.strip()


def criar_commit_resgate(
    bancada: Path,
    *,
    git_bin: str = "git",
    env: Mapping[str, str] | None = None,
    mensagem: str = "wip: resgate automático de sobras da bancada",
    forcar_commit: bool = False,
) -> str:
    """Cria commit de resgate com rastreados e não rastreados usando índice temporário.

    Com `forcar_commit=True`, árvore limpa com `HEAD` válido também recebe commit de resgate
    com a mesma árvore e pai `HEAD`, renovando `committerdate` para a janela de retenção.
    """
    base_env = dict(os.environ if env is None else env)

    def _git(args: list[str]) -> subprocess.CompletedProcess[str]:
        return _rodar_git(bancada, args, git_bin=git_bin, env=base_env)

    head_proc = _git(["rev-parse", "--verify", "HEAD^{commit}"])
    head_sha = head_proc.stdout.strip() if head_proc.returncode == 0 else ""

    status = _git(["status", "--porcelain"])
    if not status.stdout.strip():
        if not forcar_commit or not head_sha:
            return head_sha
        tree_p = _git(["rev-parse", "--verify", f"{head_sha}^{{tree}}"])
        if tree_p.returncode != 0:
            raise ErroDev(
                5,
                "indeterminavel",
                DetalheErro(
                    onde="resgate",
                    recebido=tree_p.stderr.strip(),
                    regra="Commits locais da bancada precisam ser preservados antes da remoção.",
                    cura="Verifique a integridade do HEAD na bancada antes de repetir.",
                ),
            )
        return _gravar_commit_resgate(tree_p.stdout.strip(), head_sha, mensagem, _git)

    tree_sha = _montar_arvore_resgate(bancada, head_sha, git_bin, base_env)
    return _gravar_commit_resgate(tree_sha, head_sha, mensagem, _git)


def _caminhos_do_registro_escritor(
    repo_nome: str,
    cadeira: str,
    sessao_id: str,
    env: Mapping[str, str],
) -> set[str]:
    reg_path = Path(env.get("PF_ESCRITA_REGISTRO", "/var/lib/platafirma-escritor/operacoes.jsonl"))
    vistos: set[str] = set()
    try:
        linhas = reg_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return vistos
    for bruto in linhas:
        texto = bruto.strip()
        if not texto:
            continue
        try:
            item = json.loads(texto)
        except ValueError:
            continue
        if not isinstance(item, dict) or item.get("morada") != "git" or int(item.get("exit_code", -1)) != 0:
            continue
        if item.get("repo") != repo_nome:
            continue
        if cadeira and item.get("cadeira") and item.get("cadeira") != cadeira:
            continue
        if sessao_id and item.get("sessao_id") and item.get("sessao_id") != sessao_id:
            continue
        rel = str(item.get("caminho_relativo") or "").strip()
        if rel:
            vistos.add(rel)
    return vistos


def _normalizar_caminho_evento(p_raw: str, wt_real: Path, bancada_raiz: Path) -> str | None:
    p_norm = os.path.normpath(p_raw)
    wt_str = str(wt_real)
    if p_norm == wt_str:
        return None
    if os.path.isabs(p_norm):
        if p_norm.startswith(wt_str + os.sep):
            return os.path.relpath(p_norm, wt_str)
        return None
    for base in (bancada_raiz, wt_real):
        cand = os.path.normpath(os.path.join(str(base), p_norm))
        if cand.startswith(wt_str + os.sep) and Path(cand).exists():
            return os.path.relpath(cand, wt_str)
    return None


def _dia_abertura_sessao(sessao_id: str, env: Mapping[str, str]) -> str:
    aberto_env = env.get("PF_SESSAO_ABERTA_EM", "").strip()
    if aberto_env:
        return oplog.dia_local(aberto_env)
    sessao_bin = env.get("PF_SESSAO_BIN") or str(Path(__file__).resolve().parents[2] / "bin" / "sessao")
    try:
        proc = subprocess.run(
            [sessao_bin, "ver", sessao_id, "--json"],
            capture_output=True,
            text=True,
            check=False,
            env=dict(env),
            timeout=_TIMEOUT_SESSAO_S,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ErroDev(
            3,
            "dependencia-indisponivel",
            DetalheErro(
                onde="dev commitar",
                recebido=sessao_id,
                regra=f"Falha ao consultar abertura da sessão ({exc}).",
                cura="Nomeie os caminhos explicitamente no dev commitar.",
            ),
        ) from exc
    if proc.returncode != 0:
        return ""
    try:
        dados = json.loads(proc.stdout or "{}")
    except ValueError as exc:
        raise ErroDev(
            3,
            "dependencia-indisponivel",
            DetalheErro(
                onde="dev commitar",
                recebido=sessao_id,
                regra=f"Retorno JSON inválido de sessao ver ({exc}).",
                cura="Nomeie os caminhos explicitamente no dev commitar.",
            ),
        ) from exc
    aberto_em = str(dados.get("aberto_em") or "").strip()
    return oplog.dia_local(aberto_em) if aberto_em and aberto_em != "-" else ""


def arquivos_gravados_na_sessao(
    repositorio: str,
    wt: Path,
    *,
    raiz_bancada: Path,
    cadeira: str,
    env: Mapping[str, str],
) -> list[str]:
    """Apura arquivos gravados pela sessão corrente via registro do escritor e `lib/oplog`."""
    sessao_id = env.get("PF_SESSAO", "").strip()
    if not sessao_id:
        raise ErroDev(
            3,
            "dependencia-indisponivel",
            DetalheErro(
                onde="dev commitar",
                recebido="PF_SESSAO",
                regra="Commitar sem caminhos explícitos exige PF_SESSAO para consultar o log da porta.",
                cura="Nomeie os caminhos explicitamente ou abra a sessão pela porta.",
                proximo=f"dev commitar bancada {repositorio} <card> <caminho>",
            ),
        )

    caminhos = _caminhos_do_registro_escritor(repositorio, cadeira, sessao_id, env)
    dia_aberto = _dia_abertura_sessao(sessao_id, env)
    if not dia_aberto:
        if caminhos:
            return sorted(caminhos)
        raise ErroDev(
            3,
            "dependencia-indisponivel",
            DetalheErro(
                onde="dev commitar",
                recebido=sessao_id,
                regra="A data de abertura da sessão precisa estar disponível para varrer o log da porta.",
                cura="Nomeie os caminhos explicitamente no dev commitar.",
                proximo=f"dev commitar bancada {repositorio} <card> <caminho>",
            ),
        )

    hoje_str = env.get("PF_HOJE", "").strip() or oplog.hoje_local().isoformat()
    log_dir = oplog.diretorio_do_ambiente(env)
    cortados = oplog.cortes_desde(dia_aberto, hoje=hoje_str, diretorio_=log_dir)
    if cortados:
        raise ErroDev(
            3,
            "dependencia-indisponivel",
            DetalheErro(
                onde="dev commitar",
                recebido=cortados[0],
                regra="Um dia da janela da sessão já foi cortado do bruto; commitar conjunto parcial é proibido.",
                cura="Nomeie os caminhos explicitamente no dev commitar.",
                proximo=f"dev commitar bancada {repositorio} <card> <caminho>",
            ),
        )

    wt_real = wt.resolve()
    bancada_real = raiz_bancada.resolve()
    for ev in oplog.ler(dia_aberto, hoje_str, diretorio_=log_dir, sessao=sessao_id):
        if str(ev.get("sessao_id") or "") != sessao_id:
            continue
        if ev.get("tool") == "write_file" and isinstance(ev.get("path"), str):
            rel = _normalizar_caminho_evento(ev["path"], wt_real, bancada_real)
            if rel and not rel.startswith(".."):
                caminhos.add(rel)
    return sorted(caminhos)


class ServicoBancada:
    """Camada de serviço das operações de bancada do verbo `dev`."""

    def __init__(self, config: ConfigBancada) -> None:
        self.raiz = config.raiz_bancada
        self.forge = config.forge
        self.cadeira = (
            config.cadeira.removeprefix("claudinho-").removeprefix("claudinha-").strip() or "engenharia"
        )
        self.mudancas = config.mudancas
        self._arquivos_sessao = config.arquivos_sessao
        self._git = config.git_bin
        self._env = dict(os.environ if config.env is None else config.env)
        self._timeout_git_s = config.timeout_git_s
        self._usar_escritor = config.usar_escritor

    def _git_cmd(self, cwd: Path, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return _rodar_git(
            cwd,
            args,
            git_bin=self._git,
            env=self._env,
            timeout_s=self._timeout_git_s,
        )

    def clone_base(self, repositorio: str) -> Path:
        """Devolve o caminho do clone base (cache compartilhado de objetos) do repositório."""
        return self.raiz / repositorio

    def pasta_declarada_em(self, caminho: Path) -> str | None:
        """Nome da pasta solta declarada em `caminho` ou dentro dele, que por isso não se recolhe nem apaga."""
        return pasta_que_toca(self._env, caminho)

    def eh_direto_em_main(self, repositorio: str) -> bool:
        """Indica se o repositório opera em regime direto na `main` (`platafirma-casa`)."""
        return repositorio in REPOS_DIRETO_EM_MAIN

    def _prepara_exclude_escritor(self, alvo: Path) -> None:
        p = self._git_cmd(alvo, ["rev-parse", "--git-path", "info/exclude"])
        if p.returncode != 0 or not p.stdout.strip():
            return
        exc_raw = p.stdout.strip()
        exc_arq = Path(exc_raw) if Path(exc_raw).is_absolute() else (alvo / exc_raw)
        try:
            atual = exc_arq.read_text(encoding="utf-8")
        except OSError:
            atual = ""
        if ".pf-esc-*.tmp" not in atual:
            exc_arq.parent.mkdir(parents=True, exist_ok=True)
            prefixo = "" if (not atual or atual.endswith("\n")) else "\n"
            exc_arq.write_text(atual + prefixo + ".pf-esc-*.tmp\n", encoding="utf-8")

    def _garantir_clone_base(self, repositorio: str) -> tuple[Path, str]:
        base = self.clone_base(repositorio)
        if not (base / ".git").exists():
            ponta = self.forge.clonar_base(repositorio, base)
            self._prepara_exclude_escritor(base)
            return base, ponta
        ponta = self.forge.buscar_main(base, repositorio)
        return base, ponta

    def _recusar_mutacao_casa(self, ato: str, repositorio: str) -> None:
        if not self.eh_direto_em_main(repositorio):
            return
        raise ErroDev(
            2,
            "operacao-fora-do-regime",
            DetalheErro(
                onde=f"dev {ato}",
                recebido=repositorio,
                regra=(
                    "Em platafirma-casa não há bancada por sessão nem mutação direta por dev; "
                    "documentos são escritos pela chave canônica via casa gravar."
                ),
                cura="Use casa gravar pela chave canônica da classe e depois dev commitar/empurrar em platafirma-casa.",
                proximo="casa gravar --help",
            ),
        )

    def _resolver_bancada_casa(self, repositorio: str, card: str | None) -> Path:
        if card:
            raise ErroDev(
                2,
                "operacao-fora-do-regime",
                DetalheErro(
                    onde="dev bancada",
                    recebido=f"{repositorio} {card}",
                    regra="Em platafirma-casa não há bancada por card; a árvore fixa segue direto na main.",
                    cura=f"Chame o ato sobre 'bancada {repositorio}' sem informar card.",
                    proximo=f"dev estado bancada {repositorio}",
                ),
            )
        raiz_env = (self._env.get("PF_CASA_RAIZ") or "").strip()
        pasta = Path(raiz_env).expanduser() if raiz_env else (self.raiz / "wt" / repositorio / "main")
        if (pasta / ".git").exists():
            if not raiz_env and not self._arvore_do_grupo_escritor(pasta):
                self._abrir_escrita_ao_grupo(pasta)
            return pasta
        if not raiz_env and not pasta.exists():
            # A árvore fixa nasce do clone base na primeira chamada, como a bancada de código em `abrir`.
            base, ponta_main = self._garantir_clone_base(repositorio)
            pasta.parent.mkdir(parents=True, exist_ok=True)
            if self._git_cmd(base, ["worktree", "add", "-B", "main", str(pasta), ponta_main]).returncode == 0:
                self._prepara_exclude_escritor(pasta)
                self._abrir_escrita_ao_grupo(pasta)
                return pasta
        raise self._erro_casa_sem_arvore(pasta, repositorio)

    @staticmethod
    def _arvore_do_grupo_escritor(pasta: Path) -> bool:
        """Diz se a raiz da árvore fixa já é do grupo do escritor, com escrita e setgid."""
        import grp

        try:
            gid = grp.getgrnam("platafirma-escrita").gr_gid
        except KeyError:
            return True
        st = pasta.stat()
        return st.st_gid == gid and (st.st_mode & 0o2070) == 0o2070

    @staticmethod
    def _abrir_escrita_ao_grupo(pasta: Path) -> None:
        """Dá escrita ao grupo do escritor nas pastas da árvore fixa, com setgid para herdar o grupo."""
        for raiz, dirs, _ in os.walk(pasta):
            dirs[:] = [d for d in dirs if d != ".git"]
            p = Path(raiz)
            try:
                shutil.chown(p, group="platafirma-escrita")
            except (LookupError, PermissionError):
                pass
            p.chmod(p.stat().st_mode | 0o2070)

    @staticmethod
    def _erro_casa_sem_arvore(pasta: Path, repositorio: str) -> ErroDev:
        return ErroDev(
            1,
            "bancada-inexistente",
            DetalheErro(
                onde="bancada",
                recebido=str(pasta),
                regra="A árvore fixa de platafirma-casa precisa estar provisionada em PF_CASA_RAIZ.",
                cura=f"Provisione o worktree fixo em {pasta} ou defina PF_CASA_RAIZ.",
                proximo=f"dev estado bancada {repositorio}",
            ),
        )

    def _resolver_bancada_codigo(self, repositorio: str, card: str | None) -> Path:
        if not card:
            raise ErroDev(
                2,
                "card-ausente",
                DetalheErro(
                    onde="bancada",
                    recebido=repositorio,
                    regra="Em repositório de código, a bancada se acha pela chave do item de trabalho: o número do card ou a chave do item da lousa.",
                    cura="Informe a chave ao lado do repositório. Item da lousa serve, sem story (ex.: turno:<id>).",
                    proximo=f"dev listar bancada {repositorio}",
                ),
            )
        raiz_repo = self.raiz / "wt" / repositorio
        limpo = _limpar_card(card)
        for candidato_nome in (card, limpo):
            exata = raiz_repo / candidato_nome
            if exata.is_dir() and (exata / ".git").exists():
                return exata

        candidatas = self._candidatas_por_sufixo(raiz_repo, card, limpo)
        if len(candidatas) == 1:
            return candidatas[0]
        if len(candidatas) > 1:
            nomes = ", ".join(c.name for c in candidatas)
            raise ErroDev(
                2,
                "bancada-ambigua",
                DetalheErro(
                    onde="bancada",
                    recebido=nomes,
                    regra="Mais de uma pasta para o mesmo card na bancada.",
                    cura=f"Há duas bancadas ({nomes}); remova a sobra com 'dev descartar bancada {repositorio} {candidatas[-1].name}'.",
                    proximo=f"dev descartar bancada {repositorio} {candidatas[-1].name}",
                ),
            )
        raise ErroDev(
            1,
            "bancada-inexistente",
            DetalheErro(
                onde="bancada",
                recebido=f"{repositorio} {card}",
                regra="A bancada do item de trabalho precisa estar aberta antes da operação.",
                cura=f"Abra a bancada com 'dev abrir bancada {repositorio} {limpo}'.",
                proximo=f"dev abrir bancada {repositorio} {limpo}",
            ),
        )

    @staticmethod
    def _candidatas_por_sufixo(raiz_repo: Path, card: str, limpo: str) -> list[Path]:
        if not raiz_repo.is_dir():
            return []
        vistos: set[Path] = set()
        candidatas: list[Path] = []
        for pref in (limpo, card):
            for pasta in sorted(raiz_repo.glob(f"{pref}-*")):
                if pasta.is_dir() and (pasta / ".git").exists() and pasta not in vistos:
                    vistos.add(pasta)
                    candidatas.append(pasta)
        return candidatas

    def resolver_bancada(self, repositorio: str, card: str | None) -> Path:
        """Acha a bancada pela pasta do card ou pela única pasta `<card>-*` (como `bancada_de`)."""
        if self.eh_direto_em_main(repositorio):
            return self._resolver_bancada_casa(repositorio, card)
        return self._resolver_bancada_codigo(repositorio, card)

    def _info_bancada(self, bancada: Path) -> tuple[str, str, str, bool]:
        sha = self._git_cmd(bancada, ["rev-parse", "--verify", "HEAD^{commit}"]).stdout.strip()
        ramo_p = self._git_cmd(bancada, ["symbolic-ref", "--short", "HEAD"])
        ramo = ramo_p.stdout.strip() if ramo_p.returncode == 0 else "HEAD"
        base_p = self._git_cmd(bancada, ["merge-base", "HEAD", "origin/main"])
        base_main = base_p.stdout.strip() if base_p.returncode == 0 else ""
        limpa = not bool(self._git_cmd(bancada, ["status", "--porcelain"]).stdout.strip())
        return sha, ramo, base_main, limpa

    def _gravar_nascimento(self, limpo: str, pedido: str | None) -> None:
        """Leva a mudança do card a `escrita`, no nascimento ou na volta para novo lote."""
        if self.mudancas is not None:
            self.mudancas.transitar(limpo, "escrita", pedido=pedido)

    def _gravar_descarte(self, repositorio: str, limpo: str, pedido: str | None) -> None:
        """Grava o fim da bancada na mudança do card, que pode seguir noutro repositório.

        Com bancada do mesmo card aberta noutro repositório, a mudança continua como está. Sem outra, ela
        volta a `juntada` quando parte dela já chegou à `main`, e só vira `descartada` quando nada chegou.
        """
        if self.mudancas is None:
            return
        outras = (b for b in (self.raiz / "wt").glob(f"*/{limpo}") if b.parent.name != repositorio)
        if any((b / ".git").exists() for b in outras):
            return
        self.mudancas.transitar(
            limpo, "juntada" if self.mudancas.ja_juntada(limpo) else "descartada", pedido=pedido
        )

    def _desfazer_abertura(self, base: Path, wt: Path, ramo: str, *, ramo_novo: bool) -> None:
        """Remove a bancada e, se nasceu nesta chamada, o ramo, sem mascarar o erro original."""
        if self._git_cmd(base, ["worktree", "remove", "--force", str(wt)]).returncode != 0:
            shutil.rmtree(wt, ignore_errors=True)
            self._git_cmd(base, ["worktree", "prune"])
        if ramo_novo:
            self._git_cmd(base, ["branch", "-D", ramo])

    def _buscar_bancada_existente(self, repositorio: str, card: str) -> Path | None:
        """Acha apenas a bancada exata do item com HEAD válido, sem herdar `<card>-*` na abertura."""
        raiz_repo = self.raiz / "wt" / repositorio
        limpo = _limpar_card(card)
        for candidato_nome in dict.fromkeys((card, limpo)):
            if not candidato_nome:
                continue
            exata = raiz_repo / candidato_nome
            if not (exata.is_dir() and (exata / ".git").exists()):
                continue
            if self._git_cmd(exata, ["rev-parse", "--verify", "HEAD^{commit}"]).returncode == 0:
                return exata
        return None

    def abrir(
        self,
        repositorio: str,
        card: str | None = None,
        *,
        pedido: str | None = None,
        modo_teste: bool = False,
    ) -> ResultadoOperacao:
        """Abre a bancada do item de trabalho (card ou item da lousa) a partir de `origin/main`."""
        self._recusar_mutacao_casa("abrir", repositorio)
        if not card:
            raise ErroDev(
                2,
                "card-ausente",
                DetalheErro(
                    onde="dev abrir",
                    recebido=repositorio,
                    regra="Abrir bancada em repositório de código pede a chave do item de trabalho: o número do card ou a chave do item da lousa.",
                    cura="Informe a chave ao lado do repositório. Item da lousa serve, sem story (ex.: turno:<id>).",
                    proximo=f"dev abrir bancada {repositorio} <item>",
                ),
            )
        if not _limpar_card(card):
            raise ErroDev(
                2,
                "card-ausente",
                DetalheErro(
                    onde="dev abrir",
                    recebido=card,
                    regra="A chave do item de trabalho não tem letra nem número que sirva de nome de ramo.",
                    cura="Informe o número do card ou a chave do item da lousa (ex.: turno:<id>).",
                    proximo=f"dev abrir bancada {repositorio} <item>",
                ),
            )
        self.forge.url_repositorio(repositorio)
        base, ponta_main = self._garantir_clone_base(repositorio)

        limpo = _limpar_card(card)
        existente = self._buscar_bancada_existente(repositorio, card)
        if existente is not None:
            sha, ramo, base_main, limpa = self._info_bancada(existente)
            validar_abertura_modo(self.raiz, limpo, modo_teste=modo_teste, ramo_existente=ramo)
            if self.mudancas is not None and self.mudancas.estado(limpo) in (None, "juntada"):
                # A abertura anterior caiu antes de gravar `escrita`, ou outro repositório do card foi juntado.
                self._gravar_nascimento(limpo, pedido)
            return ResultadoOperacao(
                primeira_linha=f"já aberta · {sha}",
                linhas=(f"bancada: {existente}", f"ramo: {ramo}"),
                dados={
                    "sha": sha,
                    "ramo": ramo,
                    "bancada": str(existente),
                    "base_main": base_main,
                    "limpa": limpa,
                    "ja_aberta": True,
                },
            )

        validar_abertura_modo(self.raiz, limpo, modo_teste=modo_teste)
        wt = self.raiz / "wt" / repositorio / limpo
        wt.parent.mkdir(parents=True, exist_ok=True)
        ramo = f"teste/{limpo}" if modo_teste else f"fabrica/{limpo}"
        ja_ramo = self._git_cmd(base, ["show-ref", "--verify", "--quiet", f"refs/heads/{ramo}"]).returncode == 0
        cmd_wt = ["worktree", "add", str(wt), ramo] if ja_ramo else ["worktree", "add", "-b", ramo, str(wt), ponta_main]
        wt_add = self._git_cmd(base, cmd_wt)
        if wt_add.returncode != 0:
            raise ErroDev(
                5,
                "indeterminavel",
                DetalheErro(
                    onde="dev abrir",
                    recebido=wt_add.stderr.strip(),
                    regra="Não foi possível criar a bancada do item de trabalho.",
                    cura="Verifique o clone base e repita a chamada.",
                    proximo=f"dev sanear {repositorio} --relatar",
                ),
            )
        self._prepara_exclude_escritor(wt)
        try:
            self._gravar_nascimento(limpo, pedido)
        except Exception:
            # Saída 3 não deixa estado: desfaz a bancada e o ramo criados nesta chamada.
            self._desfazer_abertura(base, wt, ramo, ramo_novo=not ja_ramo)
            raise
        return ResultadoOperacao(
            primeira_linha=ponta_main,
            linhas=(f"bancada: {wt}", f"ramo: {ramo}"),
            dados={"sha": ponta_main, "ramo": ramo, "bancada": str(wt), "ja_aberta": False},
        )

    def ler_bancada(self, repositorio: str, card: str | None) -> ResultadoOperacao:
        """Lê o sha da ponta do ramo, o ramo, a base na main e a limpeza da árvore, sem mutação."""
        wt = self.resolver_bancada(repositorio, card)
        sha, ramo, base_main, limpa = self._info_bancada(wt)
        return ResultadoOperacao(
            primeira_linha=sha,
            linhas=(f"ramo: {ramo}", f"base_main: {base_main}", f"arvore: {'limpa' if limpa else 'suja'}"),
            dados={"sha": sha, "ramo": ramo, "base_main": base_main, "limpa": limpa, "bancada": str(wt)},
        )

    def _delegar_leitura_comum(
        self,
        *,
        caminho: Path | None = None,
        dados: bytes | None = None,
        caminho_logico: str,
        opcoes: OpcoesLeituraArquivo,
    ) -> str:
        rc, out_b, err_s, meta = ler_conteudo_verbo(
            caminho=caminho,
            dados=dados,
            caminho_logico=caminho_logico,
            linhas=opcoes.linhas,
            offset=opcoes.offset,
            max_bytes=opcoes.max_bytes,
            inteiro=opcoes.inteiro,
            numerar=opcoes.numerar,
            rotulo_erro="dev ler",
            nome_memoria=Path(caminho_logico).name or "conteudo.txt",
        )
        if rc != 0:
            codigo = str(meta.get("erro") or ("acesso-negado" if rc == _SAIDA_ACESSO else "forma-invalida"))
            raise ErroDev(
                rc,
                codigo,
                DetalheErro(
                    onde="dev ler",
                    recebido=caminho_logico,
                    regra=err_s.strip() or "Falha na camada comum de leitura.",
                    cura="Verifique o caminho e as opções de fatiamento.",
                    proximo="dev ler --help",
                ),
            )
        return out_b.decode("utf-8", errors="replace")

    @staticmethod
    def _validar_caminho_revisao(caminho: str, *, repositorio: str | None = None) -> None:
        if caminho.startswith("/") or ".." in Path(caminho).parts:
            raise ErroDev(
                2,
                "caminho-fora-da-raiz",
                DetalheErro(onde="dev ler", recebido=caminho, regra="O caminho precisa ser relativo à raiz."),
            )
        reservado = _alvo_reservado_leitura(caminho, repositorio=repositorio)
        if reservado is not None:
            raise _erro_reservado_seg("dev ler", caminho, reservado)
        if _eh_caminho_vedado_leitura(caminho, repositorio=repositorio):
            raise ErroDev(
                4,
                "acesso-negado",
                DetalheErro(onde="dev ler", recebido=caminho, regra="Superfície vedada fora do leitor geral."),
            )

    def _resolver_revisao_clone(self, repositorio: str, versao: str | None) -> tuple[Path, str]:
        base = self.clone_base(repositorio)
        if not (base / ".git").exists():
            raise ErroDev(
                1,
                "repositorio-inexistente",
                DetalheErro(
                    onde="dev ler",
                    recebido=repositorio,
                    regra="O clone base do repositório precisa existir localmente.",
                    cura=f"Clone o repositório com 'dev clonar repositorio:{repositorio}'.",
                    proximo=f"dev clonar repositorio:{repositorio}",
                ),
            )
        rev = versao or "origin/main"
        rev_p = self._git_cmd(base, ["rev-parse", "--verify", f"{rev}^{{commit}}"])
        if rev_p.returncode != 0:
            raise ErroDev(
                1,
                "revisao-inexistente",
                DetalheErro(onde="dev ler", recebido=rev, regra="A revisão pedida precisa existir no repositório."),
            )
        return base, rev_p.stdout.strip()

    def _ler_arquivo_revisao(
        self,
        repositorio: str,
        caminho: str,
        opcoes: OpcoesLeituraArquivo,
    ) -> ResultadoOperacao:
        self._validar_caminho_revisao(caminho, repositorio=repositorio)
        base, rev_sha = self._resolver_revisao_clone(repositorio, opcoes.versao)
        show = self._git_cmd(base, ["show", f"{rev_sha}:{caminho}"])
        if show.returncode != 0:
            raise ErroDev(
                1,
                "arquivo-inexistente",
                DetalheErro(onde="dev ler", recebido=caminho, regra="O arquivo pedido não existe nessa revisão."),
            )
        corpo = self._delegar_leitura_comum(
            dados=show.stdout.encode("utf-8"),
            caminho_logico=caminho,
            opcoes=opcoes,
        )
        return ResultadoOperacao(
            primeira_linha=rev_sha,
            linhas=tuple(corpo.splitlines()),
            dados={"sha": rev_sha, "caminho": caminho, "conteudo": corpo},
        )

    def ler_arquivo(
        self,
        repositorio: str,
        card: str | None,
        caminho: str,
        opcoes: OpcoesLeituraArquivo | None = None,
    ) -> ResultadoOperacao:
        """Lê arquivo no substrato `bancada`, delegando à camada comum `lib/leitura`.

        Só a área direta da casa com `--versao` lê uma revisão do clone base; o substrato
        `repositorio:<repo>` tem a porta própria, `ler_arquivo_repositorio`.
        """
        opts = opcoes if opcoes is not None else OpcoesLeituraArquivo()
        if opts.versao is not None and self.eh_direto_em_main(repositorio):
            return self._ler_arquivo_revisao(repositorio, caminho, opts)

        wt = self.resolver_bancada(repositorio, card)
        alvo = resolver_caminho_seguro(wt, caminho)
        reservado = _alvo_reservado_leitura(
            caminho, wt, repositorio=repositorio, bancada_card=card
        ) or _alvo_reservado_leitura(alvo, wt, repositorio=repositorio, bancada_card=card)
        if reservado is not None:
            raise _erro_reservado_seg("dev ler", caminho, reservado)
        if _eh_caminho_vedado_leitura(caminho, wt, repositorio=repositorio) or _eh_caminho_vedado_leitura(
            alvo, wt, repositorio=repositorio
        ):
            raise ErroDev(
                4,
                "acesso-negado",
                DetalheErro(onde="dev ler", recebido=caminho, regra="Superfície vedada fora do leitor geral."),
            )
        try:
            bruto = alvo.read_bytes()
        except FileNotFoundError as exc:
            raise ErroDev(
                1,
                "arquivo-inexistente",
                DetalheErro(
                    onde="dev ler",
                    recebido=caminho,
                    regra="O arquivo pedido precisa existir na bancada.",
                    cura="Confira o caminho com dev listar.",
                    proximo=f"dev listar bancada {repositorio} {card or ''}".strip(),
                ),
            ) from exc
        except (IsADirectoryError, PermissionError) as exc:
            if isinstance(exc, PermissionError) and (alvo.is_symlink() or not alvo.is_dir()):
                raise
            proximo_partes = ["dev", "listar", "bancada", repositorio, *([card] if card else []), caminho]
            raise ErroDev(
                2,
                "forma-invalida",
                DetalheErro(
                    onde="dev ler",
                    recebido=caminho,
                    regra="dev ler lê apenas um arquivo; o caminho informado é um diretório.",
                    cura="Liste os arquivos do diretório com dev listar e leia um arquivo específico.",
                    proximo=" ".join(proximo_partes),
                ),
            ) from exc
        blob = blob_sha1(bruto)
        corpo = self._delegar_leitura_comum(caminho=alvo, caminho_logico=caminho, opcoes=opts)
        return ResultadoOperacao(
            primeira_linha=blob,
            linhas=tuple(corpo.splitlines()),
            dados={"sha": blob, "caminho": caminho, "conteudo": corpo},
        )

    def ler_arquivo_repositorio(
        self,
        repositorio: str,
        caminho: str,
        opcoes: OpcoesLeituraArquivo | None = None,
    ) -> ResultadoOperacao:
        """Lê arquivo no substrato `repositorio:<repo>`: `origin/main` do clone base ou `--versao`."""
        return self._ler_arquivo_revisao(repositorio, caminho, opcoes if opcoes is not None else OpcoesLeituraArquivo())

    def _listar_caminhos_busca(self, alvo: _AlvoBuscaGit, caminho: str | None) -> list[str]:
        if alvo.ref:
            cmd = ["ls-tree", "-r", "--name-only", alvo.ref]
        else:
            cmd = ["ls-files"]
        if caminho:
            cmd.extend(["--", caminho])
        proc = self._git_cmd(alvo.raiz, cmd)
        brutos = [ln for ln in proc.stdout.splitlines() if ln]
        return [
            rel
            for rel in sorted(set(brutos))
            if not _eh_caminho_vedado_leitura(rel, alvo.raiz_vedacao, repositorio=alvo.repositorio)
        ]

    def _rodar_grep_lotes(
        self,
        alvo: _AlvoBuscaGit,
        permitidos: Sequence[str],
        opcoes: OpcoesBuscaTexto,
    ) -> list[str]:
        flags = ["-n", "-F" if opcoes.literal else "-E"]
        if opcoes.ignore_case:
            flags.append("-i")
        padroes = [tok for t in opcoes.termos for tok in ("-e", t)]
        prefixo_ref = f"{alvo.ref}:" if alvo.ref else ""
        linhas_saida: list[str] = []
        for i in range(0, len(permitidos), _TAMANHO_LOTE_GREP):
            lote = permitidos[i : i + _TAMANHO_LOTE_GREP]
            cmd = ["grep", *flags, *padroes]
            if alvo.ref:
                cmd.append(alvo.ref)
            cmd.extend(["--", *lote])
            proc = self._git_cmd(alvo.raiz, cmd)
            if proc.returncode > 1:
                raise ErroDev(
                    2,
                    "forma-invalida",
                    DetalheErro(
                        onde="dev ler --termo",
                        recebido=" | ".join(opcoes.termos),
                        regra=proc.stderr.strip() or "Expressão de busca inválida no git grep.",
                        cura="Use --literal (-F) para texto fixo ou corrija a expressão regular.",
                        proximo="dev ler --help",
                    ),
                )
            for ln in proc.stdout.splitlines():
                if not ln:
                    continue
                limpa = ln[len(prefixo_ref) :] if prefixo_ref and ln.startswith(prefixo_ref) else ln
                arq = limpa.split(":", 1)[0]
                if not _eh_caminho_vedado_leitura(arq, alvo.raiz_vedacao, repositorio=alvo.repositorio):
                    linhas_saida.append(limpa)
        return linhas_saida

    @staticmethod
    def _montar_resultado_busca(
        repositorio: str,
        sha: str,
        opcoes: OpcoesBuscaTexto,
        linhas_saida: list[str],
        onde: str,
    ) -> ResultadoOperacao:
        termo_lbl = " | ".join(opcoes.termos)
        ocorrencias: list[dict[str, Any]] = []
        for ln in linhas_saida:
            partes = ln.split(":", 2)
            if len(partes) == _PARTES_LINHA_GREP:
                num = int(partes[1]) if partes[1].isdigit() else partes[1]
                ocorrencias.append({"caminho": partes[0], "linha": num, "texto": partes[2]})
            else:
                ocorrencias.append({"linha_crua": ln})
        dados: dict[str, Any] = {
            "repositorio": repositorio,
            "sha": sha,
            "termo": termo_lbl,
            "ocorrencias": ocorrencias,
            "total": len(linhas_saida),
        }
        if not linhas_saida:
            motivo = f"motivo: termo '{termo_lbl}' não encontrado {onde}"
            dados["motivo"] = motivo
            return ResultadoOperacao(primeira_linha=motivo, linhas=(), dados=dados)
        return ResultadoOperacao(primeira_linha="", linhas=tuple(linhas_saida), dados=dados)

    def procurar_repositorio(self, repositorio: str, opcoes: OpcoesBuscaTexto) -> ResultadoOperacao:
        """Procura ocorrências de texto em uma revisão do clone base de `repositorio:<repo>`."""
        caminho = _caminho_de_busca(opcoes.caminho)
        if caminho:
            self._validar_caminho_revisao(caminho, repositorio=repositorio)
        base, rev_sha = self._resolver_revisao_clone(repositorio, opcoes.versao)
        alvo = _AlvoBuscaGit(raiz=base, ref=rev_sha, raiz_vedacao=None, repositorio=repositorio)
        permitidos = self._listar_caminhos_busca(alvo, caminho)
        linhas = self._rodar_grep_lotes(alvo, permitidos, opcoes) if permitidos else []
        return self._montar_resultado_busca(repositorio, rev_sha, opcoes, linhas, f"em {rev_sha[:12]} ({repositorio})")

    def procurar(
        self,
        repositorio: str,
        card: str | None,
        opcoes: OpcoesBuscaTexto,
    ) -> ResultadoOperacao:
        """Procura ocorrências de texto na bancada, filtrando superfícies vedadas antes do grep."""
        if opcoes.versao is not None and self.eh_direto_em_main(repositorio):
            return self.procurar_repositorio(repositorio, opcoes)
        wt = self.resolver_bancada(repositorio, card)
        sha, _, _, _ = self._info_bancada(wt)
        caminho = _caminho_de_busca(opcoes.caminho)
        if caminho:
            alvo_path = resolver_caminho_seguro(wt, caminho)
            reservado = _alvo_reservado_leitura(
                caminho, wt, repositorio=repositorio, bancada_card=card
            ) or _alvo_reservado_leitura(alvo_path, wt, repositorio=repositorio, bancada_card=card)
            if reservado is not None:
                raise _erro_reservado_seg("dev ler", caminho, reservado)
            if _eh_caminho_vedado_leitura(caminho, wt, repositorio=repositorio) or _eh_caminho_vedado_leitura(
                alvo_path, wt, repositorio=repositorio
            ):
                raise ErroDev(
                    4,
                    "acesso-negado",
                    DetalheErro(onde="dev ler", recebido=caminho, regra="Superfície vedada fora do leitor geral."),
                )
        alvo = _AlvoBuscaGit(raiz=wt, ref=None, raiz_vedacao=wt, repositorio=repositorio)
        permitidos = self._listar_caminhos_busca(alvo, caminho)
        linhas = self._rodar_grep_lotes(alvo, permitidos, opcoes) if permitidos else []
        return self._montar_resultado_busca(repositorio, sha, opcoes, linhas, f"na bancada {repositorio}")

    def _listar_todas_bancadas(self) -> ResultadoOperacao:
        wt_root = self.raiz / "wt"
        achadas: list[str] = []
        if wt_root.is_dir():
            for repo_dir in sorted(wt_root.iterdir()):
                if not repo_dir.is_dir() or repo_dir.name.startswith("."):
                    continue
                achadas.extend(
                    f"{repo_dir.name} {b.name}"
                    for b in sorted(repo_dir.iterdir())
                    if b.is_dir() and (b / ".git").exists()
                )
        pastas = {nome: d["caminho"] for nome, d in sorted(ler_declaradas(self._env).items())}
        return ResultadoOperacao(
            primeira_linha=f"bancadas · {len(achadas)}",
            linhas=(*achadas, *(f"pasta:{nome} · {caminho}" for nome, caminho in pastas.items())),
            dados={"bancadas": achadas, "total": len(achadas), "pastas": pastas},
        )

    def _listar_bancadas_repo(self, repositorio: str) -> ResultadoOperacao:
        repo_dir = self.raiz / "wt" / repositorio
        achadas = (
            [b.name for b in sorted(repo_dir.iterdir()) if b.is_dir() and (b / ".git").exists()]
            if repo_dir.is_dir()
            else []
        )
        return ResultadoOperacao(
            primeira_linha=f"bancadas · {repositorio} · {len(achadas)}",
            linhas=tuple(achadas),
            dados={"repositorio": repositorio, "bancadas": achadas, "total": len(achadas)},
        )

    @staticmethod
    def _filtrar_webhooks_repo(
        repositorio: str,
        brutos: Sequence[Mapping[str, Any]],
        termo_norm: str,
    ) -> list[dict[str, Any]]:
        itens: list[dict[str, Any]] = []
        for hook in brutos:
            cfg = hook.get("config") if isinstance(hook.get("config"), Mapping) else {}
            url_segura = _sanitizar_url_webhook(str(cfg.get("url") or ""))
            if termo_norm and termo_norm not in url_segura.lower():
                continue
            eventos = [str(ev) for ev in (hook.get("events") or ()) if str(ev)]
            itens.append({
                "repositorio": repositorio,
                "id": hook.get("id"),
                "ativo": bool(hook.get("active")),
                "eventos": eventos,
                "url": url_segura,
            })
        return itens

    def _listar_webhooks(self, repositorio: str | None, termo: str | None) -> ResultadoOperacao:
        termo_norm = termo.lower() if termo else ""
        if repositorio:
            brutos = self.forge.listar_webhooks(repositorio)
            filtrados = self._filtrar_webhooks_repo(repositorio, brutos, termo_norm)
            linhas = tuple(f"{h['id']} · {h['url']}" for h in filtrados)
            return ResultadoOperacao(
                primeira_linha=f"repositorio:{repositorio} · webhooks · {len(filtrados)}",
                linhas=linhas,
                dados={
                    "repositorio": repositorio,
                    "repositorios": [repositorio],
                    "webhooks": filtrados,
                    "total": len(filtrados),
                    "falhas": [],
                },
            )
        repos_lidos: list[str] = []
        filtrados_globais: list[dict[str, Any]] = []
        falhas: list[dict[str, Any]] = []
        for repo in self.forge.repositorios_github():
            try:
                brutos = self.forge.listar_webhooks(repo)
            except (ForgeIndisponivel, ErroForgeServidor, ErroDev) as exc:
                cod = (
                    exc.codigo
                    if isinstance(exc, ErroDev)
                    else ("forge-indisponivel" if isinstance(exc, ForgeIndisponivel) else "indeterminavel")
                )
                falhas.append({"repositorio": repo, "codigo": cod, "motivo": str(exc)})
                continue
            repos_lidos.append(repo)
            filtrados_globais.extend(self._filtrar_webhooks_repo(repo, brutos, termo_norm))
        linhas_globais = [
            f"{h['repositorio']} · #{h['id']} · {'ativo' if h['ativo'] else 'inativo'} · {h['url']} · eventos: {','.join(h['eventos']) or '-'}"
            for h in filtrados_globais
        ]
        linhas_globais.extend(f"FALHOU {f['repositorio']}: {f['motivo']}" for f in falhas)
        resumo = f"webhooks · {len(repos_lidos)} repositório(s) · {len(filtrados_globais)}"
        if falhas:
            resumo = f"{resumo} · {len(falhas)} falha(s)"
        return ResultadoOperacao(
            primeira_linha=resumo,
            linhas=tuple(linhas_globais),
            dados={
                "repositorios": repos_lidos,
                "webhooks": filtrados_globais,
                "total": len(filtrados_globais),
                "falhas": falhas,
            },
            saida=_SAIDA_FALHA_PARCIAL if falhas else 0,
        )

    def listar(
        self,
        repositorio: str | None = None,
        card: str | None = None,
        caminho: str | None = None,
        *,
        webhook: bool = False,
        termo: str | None = None,
    ) -> ResultadoOperacao:
        """Lista bancadas abertas, arquivos da bancada ou webhooks dos repositórios."""
        if webhook:
            return self._listar_webhooks(repositorio, termo)
        if not repositorio:
            return self._listar_todas_bancadas()
        if card is None and not self.eh_direto_em_main(repositorio):
            return self._listar_bancadas_repo(repositorio)

        wt = self.resolver_bancada(repositorio, card)
        sha, _, _, _ = self._info_bancada(wt)
        args = ["ls-files"]
        if caminho:
            resolver_caminho_seguro(wt, caminho)
            args.extend(["--", caminho])
        arquivos = [linha for linha in self._git_cmd(wt, args).stdout.splitlines() if linha.strip()]
        alvo_lbl = f"{repositorio} {card}" if card else repositorio
        return ResultadoOperacao(
            primeira_linha=f"{alvo_lbl} · {sha[:12]} · {len(arquivos)}",
            linhas=tuple(arquivos),
            dados={"sha": sha, "arquivos": arquivos, "total": len(arquivos)},
        )

    def _distancia_main(self, wt: Path) -> tuple[int | None, int | None]:
        """Commits atrás e à frente de `origin/main`, ou `(None, None)` sem a referência."""
        proc = self._git_cmd(wt, ["rev-list", "--left-right", "--count", "origin/main...HEAD"])
        partes = proc.stdout.split()
        if proc.returncode != 0 or len(partes) != _PAR_DISTANCIA:
            return None, None
        return int(partes[0]), int(partes[1])

    def _resumo_bancada(self, repositorio: str, card: str | None, wt: Path) -> dict[str, Any]:
        sha, ramo, base_main, limpa = self._info_bancada(wt)
        st = self._git_cmd(wt, ["status", "--porcelain"]).stdout.splitlines()
        atras, a_frente = self._distancia_main(wt)
        mudanca = (
            self.mudancas.estado(_limpar_card(card))
            if self.mudancas is not None and card
            else None
        )
        distancia = "sem origin/main" if atras is None else f"atrás {atras} · à frente {a_frente}"
        arvore = "limpa" if limpa else f"{len(st)} pendente(s)"
        rotulo = f"{repositorio} {card}" if card else repositorio
        return {
            "linha": f"{rotulo} · {ramo} · {sha[:12]} · {distancia} · {arvore} · mudança: {mudanca or 'sem registro'}",
            "repositorio": repositorio,
            "card": card,
            "sha": sha,
            "ramo": ramo,
            "base_main": base_main,
            "atras": atras,
            "a_frente": a_frente,
            "limpa": limpa,
            "status": st,
            "mudanca": mudanca,
        }

    def estado(self, repositorio: str | None = None, card: str | None = None) -> ResultadoOperacao:
        """Resume as bancadas abertas da cadeira, as de um repositório ou a bancada pedida.

        Cada bancada sai com ramo, revisão, distância até `origin/main`, árvore e o estado da
        mudança no fichário, sem alterar nada.
        """
        if repositorio and (card is not None or self.eh_direto_em_main(repositorio)):
            wt = self.resolver_bancada(repositorio, card)
            resumo = self._resumo_bancada(repositorio, card, wt)
            return ResultadoOperacao(
                primeira_linha=resumo["linha"],
                linhas=tuple(resumo["status"]),
                dados={k: v for k, v in resumo.items() if k != "linha"},
            )
        raiz_wt = self.raiz / "wt"
        repos = [repositorio] if repositorio else (
            sorted(p.name for p in raiz_wt.iterdir() if p.is_dir() and not p.name.startswith("."))
            if raiz_wt.is_dir()
            else []
        )
        resumos: list[dict[str, Any]] = []
        for repo in repos:
            repo_dir = raiz_wt / repo
            if not repo_dir.is_dir():
                continue
            for wt in sorted(b for b in repo_dir.iterdir() if b.is_dir() and (b / ".git").exists()):
                card_wt = None if self.eh_direto_em_main(repo) else wt.name
                resumos.append(self._resumo_bancada(repo, card_wt, wt))
        alvo = repositorio or "todas"
        return ResultadoOperacao(
            primeira_linha=f"bancadas · {alvo} · {len(resumos)}",
            linhas=tuple(r["linha"] for r in resumos),
            dados={"bancadas": [{k: v for k, v in r.items() if k != "linha"} for r in resumos], "total": len(resumos)},
        )

    def historico(
        self,
        repositorio: str,
        card: str | None,
        caminho: str | None = None,
        *,
        n: int = 20,
    ) -> ResultadoOperacao:
        """Lista os commits recentes da bancada ou de um caminho."""
        wt = self.resolver_bancada(repositorio, card)
        sha, ramo, _, _ = self._info_bancada(wt)
        args = ["log", f"-n{n}", "--oneline"]
        if caminho:
            alvo_path = resolver_caminho_seguro(wt, caminho)
            reservado = _alvo_reservado_leitura(
                caminho, wt, repositorio=repositorio, bancada_card=card
            ) or _alvo_reservado_leitura(alvo_path, wt, repositorio=repositorio, bancada_card=card)
            if reservado is not None:
                raise _erro_reservado_seg("dev historico", caminho, reservado)
            if _eh_caminho_vedado_leitura(caminho, wt, repositorio=repositorio) or _eh_caminho_vedado_leitura(
                alvo_path, wt, repositorio=repositorio
            ):
                raise ErroDev(
                    4,
                    "acesso-negado",
                    DetalheErro(onde="dev historico", recebido=caminho, regra="Superfície vedada fora do leitor geral."),
                )
            args.extend(["--", caminho])
        linhas = self._git_cmd(wt, args).stdout.splitlines()
        return ResultadoOperacao(
            primeira_linha=f"{repositorio} · {ramo} · {sha[:12]} · {len(linhas)}",
            linhas=tuple(linhas),
            dados={"sha": sha, "ramo": ramo, "commits": linhas},
        )

    def diff(
        self,
        repositorio: str,
        card: str | None,
        caminho: str | None = None,
        *,
        staged: bool = False,
    ) -> ResultadoOperacao:
        """Devolve a diferença acumulada desde o ponto em que o ramo saiu da `main`, omitindo artefatos vedados.

        Compara o ponto de partida (`merge-base origin/main HEAD`) com a árvore de trabalho,
        cobrindo o que já foi commitado e o que ainda não foi; `--staged` mostra só o índice.
        Sem `origin/main` no clone, cai no diff da árvore de trabalho.
        """
        wt = self.resolver_bancada(repositorio, card)
        sha, ramo, _, _ = self._info_bancada(wt)
        if caminho:
            alvo_path = resolver_caminho_seguro(wt, caminho)
            reservado = _alvo_reservado_leitura(
                caminho, wt, repositorio=repositorio, bancada_card=card
            ) or _alvo_reservado_leitura(alvo_path, wt, repositorio=repositorio, bancada_card=card)
            if reservado is not None:
                raise _erro_reservado_seg("dev diff", caminho, reservado)
            if _eh_caminho_vedado_leitura(caminho, wt, repositorio=repositorio) or _eh_caminho_vedado_leitura(
                alvo_path, wt, repositorio=repositorio
            ):
                raise ErroDev(
                    4,
                    "acesso-negado",
                    DetalheErro(onde="dev diff", recebido=caminho, regra="Superfície vedada fora do leitor geral."),
                )
        ponto = self._git_cmd(wt, ["merge-base", "origin/main", "HEAD"])
        if staged:
            base_args = ["diff", "--cached"]
        elif ponto.returncode == 0 and ponto.stdout.strip():
            base_args = ["diff", ponto.stdout.strip()]
        else:
            base_args = ["diff"]
        nomes_args = [*base_args, "--name-only", *(["--", caminho] if caminho else [])]
        alterados = [ln for ln in self._git_cmd(wt, nomes_args).stdout.splitlines() if ln.strip()]
        permitidos: list[str] = []
        omitidos: list[str] = []
        for arq in alterados:
            if _eh_caminho_vedado_leitura(arq, wt, repositorio=repositorio):
                omitidos.append(arq)
            else:
                permitidos.append(arq)
        texto = self._git_cmd(wt, [*base_args, "--", *permitidos]).stdout if permitidos else ""
        linhas = texto.splitlines()
        cab = f"{repositorio} · {ramo} · {sha[:12]} · {len(linhas)} linha(s)"
        if omitidos:
            cab = f"{cab} · {len(omitidos)} omitido(s)"
        dados: dict[str, Any] = {"sha": sha, "ramo": ramo, "diff": texto}
        if omitidos:
            dados["omitidos"] = omitidos
        return ResultadoOperacao(primeira_linha=cab, linhas=tuple(linhas), dados=dados)

    def _tentar_escrita_daemon(
        self,
        repositorio: str,
        card: str | None,
        caminho: str,
        conteudo: str,
        opts: OpcoesGravacao,
    ) -> ResultadoOperacao | None:
        if not self._usar_escritor or not verbo_esta_ligado("dev"):
            return None
        chave_wt = f"{repositorio}@{card}:{caminho}" if card else f"{repositorio}:{caminho}"
        argv_esc = ["gravar", "componente", chave_wt]
        if opts.versao:
            argv_esc.append(opts.versao)
        if opts.formato != "inteiro":
            argv_esc.extend(["--formato", opts.formato])
        if opts.pedido:
            argv_esc.extend(["--pedido", opts.pedido])
        try:
            token = ler_token_descritor()
            ctx = ContextoEscrita(
                verbo="dev",
                cadeira=self.cadeira,
                sujeito=self._env.get("PF_SUJEITO") or self.cadeira,
                sessao_id=self._env.get("PF_SESSAO") or "",
                ordem_id=self._env.get("PF_ORDEM_ID") or self._env.get("PF_SESSAO") or "",
                card=card or "",
                token=token,
            )
            res = executar_ato_escrever(
                "dev",
                argv_esc,
                conteudo.encode("utf-8"),
                opcoes=OpcoesExecucao(contexto=ctx),
            )
        except RecusaEscrita as exc:
            raise _erro_recusa_escrita(exc) from exc
        sha_novo = res.versao_completa or res.versao or ""
        return ResultadoOperacao(
            primeira_linha=sha_novo,
            dados={"sha": sha_novo, "caminho": caminho, "bytes": res.bytes, "via": "escritor"},
        )

    def _transformar_conteudo(
        self,
        alvo: Path,
        caminho: str,
        conteudo: str,
        formato: str,
    ) -> str:
        if formato == "inteiro":
            return conteudo
        try:
            atual = alvo.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise ErroDev(
                1,
                "arquivo-inexistente",
                DetalheErro(onde="dev gravar", recebido=caminho, regra="Edição por trecho/patch exige arquivo existente."),
            ) from exc
        try:
            if formato == "trecho":
                return _aplicar_trecho_local(atual, parsear_trecho(conteudo))
            if formato == "patch":
                return _aplicar_patch_local(atual, parsear_patch_estrito(conteudo))
        except RecusaEscrita as exc:
            raise _erro_recusa_escrita(exc) from exc
        raise ErroDev(
            2,
            "forma-invalida",
            DetalheErro(onde="--formato", recebido=formato, regra="Formato aceito: inteiro, trecho ou patch."),
        )

    def gravar(
        self,
        repositorio: str,
        card: str | None,
        caminho: str,
        conteudo: str,
        opcoes: OpcoesGravacao | None = None,
    ) -> ResultadoOperacao:
        """Grava arquivo atomicamente na bancada dentro do sandbox claudinho (Política 0007, DT #1543)."""
        self._recusar_mutacao_casa("gravar", repositorio)
        opts = opcoes if opcoes is not None else OpcoesGravacao()

        wt = self.resolver_bancada(repositorio, card)
        alvo = resolver_caminho_seguro(wt, caminho)
        self._recusar_pasta_git("gravar", f"{repositorio} {card or ''}".strip(), wt, alvo)
        self._recusar_superficie_vedada("gravar", caminho, alvo)
        self._validar_escrita(wt, "gravar", caminho, card)

        if opts.versao is not None:
            try:
                atual_sha = blob_sha1(alvo.read_bytes())
            except FileNotFoundError:
                atual_sha = ""
            if not atual_sha or not atual_sha.startswith(opts.versao):
                raise ErroDev(
                    1,
                    "versao-divergente",
                    DetalheErro(
                        onde="dev gravar",
                        recebido=opts.versao,
                        regra="A versão informada precisa coincidir com o blob gravado na bancada.",
                        cura="Releia o arquivo na bancada antes de reenviar a escrita.",
                        proximo=f"dev ler bancada {repositorio} {card or ''} {caminho}".strip(),
                    ),
                )

        texto_final = self._transformar_conteudo(alvo, caminho, conteudo, opts.formato)
        dados = texto_final.encode("utf-8")
        alvo.parent.mkdir(parents=True, exist_ok=True)
        modo_anterior = alvo.stat().st_mode & 0o777 if alvo.exists() else None
        tmp = alvo.parent / f".pf-esc-{os.getpid()}.tmp"
        tmp.write_bytes(dados)
        if modo_anterior is not None:
            tmp.chmod(modo_anterior)
        elif dados.startswith(b"#!"):
            tmp.chmod(_MODO_EXECUTAVEL)
        tmp.replace(alvo)
        if not tem_marcadores_conflito(texto_final):
            self._marcar_conflito_resolvido_se_em_rebase(wt, caminho)
        novo_sha = blob_sha1(dados)
        return ResultadoOperacao(
            primeira_linha=novo_sha,
            dados={"sha": novo_sha, "caminho": caminho, "bytes": len(dados)},
        )

    def _em_rebase(self, wt: Path) -> bool:
        for nome in ("rebase-merge", "rebase-apply"):
            p = self._git_cmd(wt, ["rev-parse", "--git-path", nome]).stdout.strip()
            if p:
                caminho_dir = Path(p) if Path(p).is_absolute() else (wt / p)
                if caminho_dir.is_dir():
                    return True
        return False

    def _marcar_conflito_resolvido_se_em_rebase(
        self, wt: Path, caminho: str, *, removido: bool = False
    ) -> None:
        """Durante rebase, marca no índice qualquer caminho resolvido ou reeditado via dev gravar/retirar (DT #1570, 2026.2129.dt)."""
        if not self._em_rebase(wt):
            return
        if removido:
            self._git_cmd(wt, ["rm", "-f", "--ignore-unmatch", "--", caminho])
        else:
            self._git_cmd(wt, ["add", "--", caminho])

    @staticmethod
    def _recusar_pasta_git(ato: str, bancada: str, wt: Path, alvo: Path) -> None:
        """Recusa com saída 2, antes de tocar o disco, a gravação em `.git` ou dentro dela.

        Na bancada, `.git` é um arquivo que aponta o clone base: criar pasta sob ele quebra no meio
        da escrita, e gravar por cima dele solta a bancada do repositório.
        """
        no_git = (
            alvo.relative_to(wt).parts[:1] == (".git",)
            or alvo.resolve().relative_to(wt.resolve()).parts[:1] == (".git",)
        )
        if not no_git:
            return
        raise ErroDev(
            2,
            "caminho-na-pasta-git",
            DetalheErro(
                onde=f"dev {ato}",
                recebido=str(alvo.relative_to(wt)),
                regra="A pasta .git da bancada muda só pelos atos do dev, e não por gravação de arquivo.",
                cura="Use dev commitar, dev sincronizar ou dev restaurar para mudar o estado do git.",
                proximo=f"dev estado bancada {bancada}",
            ),
        )

    def _validar_escrita(self, wt: Path, ato: str, caminho: str, card: str | None) -> None:
        """Aplica a trava de arquivo de teste conforme o ramo da bancada."""
        _, ramo, _, _ = self._info_bancada(wt)
        validar_escrita_caminho(ramo, caminho, ato, card=_limpar_card(card) if card else None)

    def _recusar_superficie_vedada(self, ato: str, caminho: str, alvo: Path) -> None:
        """Recusa com saída 4 o ato que muda superfície vedada pela política de escrita."""
        politica = carregar_politica()
        if _eh_superficie_vedada(politica, caminho) or _eh_superficie_vedada(politica, alvo):
            raise ErroDev(
                4,
                "acesso-negado",
                DetalheErro(onde=f"dev {ato}", recebido=caminho, regra="Superfície vedada pela política de escrita."),
            )

    def retirar(self, repositorio: str, card: str | None, caminho: str) -> ResultadoOperacao:
        """Remove arquivo da árvore de trabalho da bancada."""
        self._recusar_mutacao_casa("retirar", repositorio)
        wt = self.resolver_bancada(repositorio, card)
        alvo = resolver_caminho_seguro(wt, caminho)
        self._recusar_superficie_vedada("retirar", caminho, alvo)
        self._validar_escrita(wt, "retirar", caminho, card)
        try:
            alvo.unlink()
        except FileNotFoundError as exc:
            raise ErroDev(
                1,
                "arquivo-inexistente",
                DetalheErro(
                    onde="dev retirar",
                    recebido=caminho,
                    regra="O arquivo a retirar precisa existir na bancada.",
                    cura="Confira o caminho com dev listar.",
                ),
            ) from exc
        except (IsADirectoryError, PermissionError) as exc:
            if isinstance(exc, PermissionError) and (alvo.is_symlink() or not alvo.is_dir()):
                raise
            proximo_partes = ["dev", "listar", "bancada", repositorio, *([card] if card else []), caminho]
            raise ErroDev(
                2,
                "forma-invalida",
                DetalheErro(
                    onde="dev retirar",
                    recebido=caminho,
                    regra="dev retirar remove apenas um arquivo; o caminho informado é um diretório.",
                    cura="Liste os arquivos do diretório com dev listar e retire cada arquivo individualmente.",
                    proximo=" ".join(proximo_partes),
                ),
            ) from exc
        self._marcar_conflito_resolvido_se_em_rebase(wt, caminho, removido=True)
        return ResultadoOperacao(
            primeira_linha=f"retirado: {caminho}",
            dados={"caminho": caminho, "retirado": True},
        )

    def restaurar(self, repositorio: str, card: str | None, caminho: str) -> ResultadoOperacao:
        """Restaura arquivo da bancada a partir do HEAD."""
        self._recusar_mutacao_casa("restaurar", repositorio)
        wt = self.resolver_bancada(repositorio, card)
        alvo = resolver_caminho_seguro(wt, caminho)
        self._recusar_superficie_vedada("restaurar", caminho, alvo)
        self._validar_escrita(wt, "restaurar", caminho, card)
        proc = self._git_cmd(wt, ["checkout", "HEAD", "--", caminho])
        if proc.returncode != 0:
            raise ErroDev(
                1,
                "arquivo-inexistente",
                DetalheErro(
                    onde="dev restaurar",
                    recebido=caminho,
                    regra="O caminho a restaurar precisa existir no HEAD da bancada.",
                    cura="Confira o caminho no histórico da bancada.",
                ),
            )
        return ResultadoOperacao(
            primeira_linha=f"restaurado: {caminho}",
            dados={"caminho": caminho, "restaurado": True},
        )

    def _resolver_alvos_commit(
        self,
        repositorio: str,
        card: str | None,
        wt: Path,
        caminhos: Sequence[str] | None,
    ) -> list[str]:
        if caminhos:
            alvos: list[str] = []
            for p in caminhos:
                alvo = resolver_caminho_seguro(wt, p)
                em_git = (
                    self._git_cmd(wt, ["ls-files", "--error-unmatch", p]).returncode == 0
                    or self._git_cmd(wt, ["cat-file", "-e", f"HEAD:{p}"]).returncode == 0
                )
                if not alvo.exists() and not em_git:
                    raise ErroDev(
                        1,
                        "arquivo-inexistente",
                        DetalheErro(
                            onde="dev commitar",
                            recebido=p,
                            regra="Todo caminho nomeado no commit precisa existir na bancada ou no HEAD.",
                            cura="Confira os caminhos alterados com dev estado.",
                            proximo=f"dev estado bancada {repositorio} {card or ''}".strip(),
                        ),
                    )
                alvos.append(p)
            return alvos

        if self._arquivos_sessao is not None:
            lista = list(self._arquivos_sessao(repositorio, wt))
        else:
            lista = arquivos_gravados_na_sessao(
                repositorio,
                wt,
                raiz_bancada=self.raiz,
                cadeira=self.cadeira,
                env=self._env,
            )
        for p in lista:
            resolver_caminho_seguro(wt, p)
        return lista

    def commitar(
        self,
        repositorio: str,
        card: str | None,
        mensagem: str,
        caminhos: Sequence[str] | None = None,
    ) -> ResultadoOperacao:
        """Fecha commit com os arquivos nomeados ou, sem nomes, com tudo o que está pendente na bancada.

        A área da casa é uma só para todas as sessões: quando o commit leva arquivo que a chamada não
        nomeou, a mensagem e o recibo listam todos os que foram.
        """
        msg = mensagem.strip()
        if not msg:
            raise ErroDev(
                2,
                "mensagem-vazia",
                DetalheErro(
                    onde="dev commitar",
                    recebido="(vazio)",
                    regra="A mensagem do commit vem pela entrada padrão e não pode estar vazia.",
                    cura="Envie a mensagem do commit em stdin.",
                    proximo=f"dev commitar bancada {repositorio} {card or ''}".strip(),
                ),
            )
        wt = self.resolver_bancada(repositorio, card)
        alvos, cmd_commit = self._preparar_indice_commit(wt, repositorio, card, caminhos)

        msg_final = msg
        if card:
            limpo = _limpar_card(card)
            if not _mensagem_cita_card(msg_final, limpo):
                linhas_msg = msg_final.splitlines()
                linhas_msg[0] = f"{linhas_msg[0]} (#{limpo})"
                msg_final = "\n".join(linhas_msg)

        self._validar_staged_contra_trava(wt, repositorio, card, alvos if caminhos else None)

        alvos, listados = self._arquivos_levados(repositorio, wt, alvos, caminhos)
        if listados:
            msg_final = "\n".join([msg_final, "", "Arquivos deste commit:", *(f"- {p}" for p in listados)])

        head_antes_p = self._git_cmd(wt, ["rev-parse", "--verify", "HEAD^{commit}"])
        sha_antes = head_antes_p.stdout.strip() if head_antes_p.returncode == 0 else ""

        cmd_commit[2] = msg_final
        commit_p = self._git_cmd(wt, cmd_commit)
        if commit_p.returncode != 0:
            raise _classificar_falha_commit(
                commit_p.stderr.strip() or commit_p.stdout.strip(),
                repositorio,
                card,
            )
        novo_sha = self._git_cmd(wt, ["rev-parse", "HEAD"]).stdout.strip()
        if card and self.mudancas is not None:
            self._ligar_componentes_ou_desfazer(wt, card, alvos, sha_antes)
        return ResultadoOperacao(
            primeira_linha=novo_sha,
            linhas=(f"arquivos: {len(alvos)}", *(f"- {p}" for p in listados)),
            dados={"sha": novo_sha, "arquivos": alvos, "nada_a_commitar": False},
        )

    def _preparar_indice_commit(
        self,
        wt: Path,
        repositorio: str,
        card: str | None,
        caminhos: Sequence[str] | None,
    ) -> tuple[list[str], list[str]]:
        if caminhos:
            alvos = self._resolver_alvos_commit(repositorio, card, wt, caminhos)
            add_p = self._git_cmd(wt, ["add", "--", *alvos])
            if add_p.returncode != 0:
                raise ErroDev(
                    3,
                    "dependencia-indisponivel",
                    DetalheErro(onde="dev commitar", recebido=add_p.stderr.strip(), regra="git add falhou."),
                )
            if self._git_cmd(wt, ["diff", "--cached", "--quiet", "--", *alvos]).returncode == 0:
                raise self._erro_nada_a_commitar(wt, repositorio, card, alvos)
            return alvos, ["commit", "-m", "", "--only", "--", *alvos]
        add_p = self._git_cmd(wt, ["add", "-A"])
        if add_p.returncode != 0:
            raise ErroDev(
                3,
                "dependencia-indisponivel",
                DetalheErro(onde="dev commitar", recebido=add_p.stderr.strip(), regra="git add falhou."),
            )
        diff_names = self._git_cmd(wt, ["diff", "--cached", "--name-only"])
        alvos = [ln.strip() for ln in diff_names.stdout.splitlines() if ln.strip()]
        if not alvos:
            raise self._erro_nada_a_commitar(wt, repositorio, card, [])
        return alvos, ["commit", "-m", ""]

    def _arquivos_levados(
        self, repositorio: str, wt: Path, alvos: list[str], nomeados: Sequence[str] | None
    ) -> tuple[list[str], list[str]]:
        """Devolve os arquivos do commit e os que a mensagem precisa listar.

        Só a área da casa, dividida entre sessões, lista: quando o commit leva exatamente os arquivos
        nomeados, a segunda lista vem vazia.
        """
        if not self.eh_direto_em_main(repositorio):
            return alvos, []
        levados = self._arquivos_no_indice(wt, alvos if nomeados else [])
        return levados, [] if set(levados) == set(nomeados or ()) else levados

    def _arquivos_no_indice(self, wt: Path, caminhos: Sequence[str]) -> list[str]:
        """Lista os arquivos do índice que diferem do HEAD, abrindo a pasta nomeada nos arquivos dela."""
        args = ["-c", "core.quotePath=false", "diff", "--cached", "--no-renames", "--name-only"]
        proc = self._git_cmd(wt, [*args, "--", *caminhos] if caminhos else args)
        if proc.returncode != 0:
            raise ErroDev(
                3,
                "dependencia-indisponivel",
                DetalheErro(onde="dev commitar", recebido=proc.stderr.strip(), regra="git diff falhou."),
            )
        return [ln for ln in proc.stdout.splitlines() if ln]

    def _erro_nada_a_commitar(
        self, wt: Path, repositorio: str, card: str | None, alvos: Sequence[str]
    ) -> ErroDev:
        """Diz por que não há o que commitar: onde o conteúdo já está ou que a bancada está limpa."""
        if alvos:
            na_main = self._git_cmd(wt, ["diff", "--quiet", "origin/main", "HEAD", "--", *alvos]).returncode == 0
            lugar = "na main" if na_main else "no último commit da bancada"
            sujeito = "o arquivo já está" if len(alvos) == 1 else "os arquivos já estão"
            motivo = f"{sujeito} {lugar}, sem diferença ({', '.join(alvos)})"
        else:
            motivo = "a bancada não tem alteração pendente"
        fatos = {"motivo": motivo, "repositorio": repositorio}
        if card:
            fatos["card"] = card
        return ErroDev(
            1,
            "nada-a-commitar",
            DetalheErro(
                onde="dev commitar",
                recebido=", ".join(alvos) or f"{repositorio} {card or ''}".strip(),
                regra="O commit precisa de ao menos uma diferença em relação ao último commit da bancada.",
                cura=f"Nada a commitar: {motivo}.",
                fatos=fatos,
            ),
        )

    def _validar_staged_contra_trava(
        self,
        wt: Path,
        repositorio: str,
        card: str | None,
        alvos_filtrados: Sequence[str] | None,
    ) -> None:
        _, ramo_commit, _, _ = self._info_bancada(wt)
        ns_args = (
            ["diff", "--cached", "--name-status", "--", *alvos_filtrados]
            if alvos_filtrados
            else ["diff", "--cached", "--name-status"]
        )
        ns_p = self._git_cmd(wt, ns_args)
        try:
            validar_mudancas_ramo(
                ramo_commit,
                exigir_diff_ok(ns_p, "commitar", repositorio),
                "commitar",
                card=_limpar_card(card) if card else None,
            )
        except ErroDev:
            reset_args = ["reset", "HEAD", "--", *alvos_filtrados] if alvos_filtrados else ["reset", "HEAD"]
            self._git_cmd(wt, reset_args)
            raise

    def _ligar_componentes_ou_desfazer(
        self,
        wt: Path,
        card: str,
        alvos: list[str],
        sha_antes: str,
    ) -> None:
        componentes = _componentes_dos_arquivos(wt, alvos)
        if not componentes or self.mudancas is None:
            return
        try:
            self.mudancas.ligar_componentes(_limpar_card(card), componentes)
        except Exception:
            if sha_antes:
                self._git_cmd(wt, ["reset", "--mixed", "-q", sha_antes])
            else:
                self._git_cmd(wt, ["update-ref", "-d", "HEAD"])
                self._git_cmd(wt, ["reset", "-q"])
            raise

    def _empurrar_casa(self, repositorio: str, ramo: str | None) -> ResultadoOperacao:
        if ramo and not eh_ref_main(ramo):
            raise ErroDev(
                2,
                "operacao-fora-do-regime",
                DetalheErro(
                    onde="dev empurrar",
                    recebido=ramo,
                    regra="Em platafirma-casa a publicação ocorre diretamente em main.",
                    cura=f"Rode 'dev empurrar bancada {repositorio}'.",
                    proximo=f"dev empurrar bancada {repositorio}",
                ),
            )
        wt = self.resolver_bancada(repositorio, None)
        ponta_main = self.forge.buscar_main(wt, repositorio)
        st = self._git_cmd(wt, ["status", "--porcelain", "--untracked-files=no"]).stdout.strip()
        novos = int(self._git_cmd(wt, ["rev-list", "--count", f"HEAD..{ponta_main}"]).stdout.strip() or "0")
        if novos > 0 and st:
            raise ErroDev(
                2,
                "arvore-suja",
                DetalheErro(
                    onde="dev empurrar",
                    recebido=repositorio,
                    regra="Não é possível refazer commits sobre a main remota com alteração não commitada.",
                    cura="Commite as alterações antes de empurrar.",
                    proximo=f"dev commitar bancada {repositorio}",
                ),
            )
        if novos > 0 and self._git_cmd(wt, ["rebase", ponta_main]).returncode != 0:
            self._git_cmd(wt, ["rebase", "--abort"])
            raise ErroDev(
                2,
                "conflito",
                DetalheErro(
                    onde="dev empurrar",
                    recebido=repositorio,
                    regra="Conflito ao refazer os commits da casa sobre origin/main.",
                    cura="Resolva os conflitos e tente novamente.",
                    proximo=f"dev empurrar bancada {repositorio}",
                ),
            )
        head = self._git_cmd(wt, ["rev-parse", "HEAD"]).stdout.strip()
        ns_casa = self._git_cmd(wt, ["diff", "--name-status", f"{ponta_main}..{head}"])
        validar_mudancas_ramo("main", exigir_diff_ok(ns_casa, "empurrar", repositorio), "empurrar")
        self.forge.empurrar_sha(wt, repositorio, head, "main", forcar=False)
        return ResultadoOperacao(primeira_linha=head, dados={"sha": head, "ramo": "main"})

    def empurrar(
        self,
        repositorio: str,
        card: str | None = None,
        *,
        ramo: str | None = None,
    ) -> ResultadoOperacao:
        """Empurra o próprio ramo da bancada em avanço direto (recusando `main` em código) ou publica `platafirma-casa`."""
        if self.eh_direto_em_main(repositorio):
            return self._empurrar_casa(repositorio, ramo)
        wt = self.resolver_bancada(repositorio, card)
        sha, ramo_atual, _, _ = self._info_bancada(wt)
        destino = ramo or ramo_atual
        if eh_ref_main(destino):
            raise ErroDev(
                3,
                "destino-proibido",
                DetalheErro(
                    onde="dev empurrar",
                    recebido=destino,
                    regra="Em repositório de código, dev empurrar nunca publica na main; avance a main somente por dev mesclar.",
                    cura="Use dev sincronizar, dev base e dev mesclar para levar a mudança à main.",
                    proximo=f"dev mesclar bancada {repositorio} {card or '<card>'}",
                ),
            )
        destino_norm = destino.strip().removeprefix("refs/heads/")
        if destino_norm != ramo_atual:
            raise ErroDev(
                _SAIDA_ACESSO,
                "ramo-destino-divergente",
                DetalheErro(
                    onde="dev empurrar",
                    recebido=destino,
                    regra="Em repositório de código, dev empurrar só pode publicar no próprio ramo da bancada.",
                    cura=f"Empurre para '{ramo_atual}' sem informar outro ramo de destino.",
                    proximo=f"dev empurrar bancada {repositorio} {card or '<card>'}",
                ),
            )
        ponta_main = self.forge.buscar_main(wt, repositorio)
        ns_emp = self._git_cmd(wt, ["diff", "--name-status", f"{ponta_main}..{sha}"])
        validar_mudancas_ramo(
            ramo_atual,
            exigir_diff_ok(ns_emp, "empurrar", repositorio),
            "empurrar",
            card=_limpar_card(card) if card else None,
        )
        try:
            self.forge.empurrar_sha(wt, repositorio, sha, destino, forcar=False)
        except MainAndou as exc:
            raise ErroDev(
                2,
                "main-andou",
                DetalheErro(
                    onde="dev empurrar",
                    recebido=str(exc),
                    regra="A main no forge avançou e recusou o avanço direto.",
                    cura="Sincronize a bancada sobre a main atual.",
                    proximo=f"dev sincronizar bancada {repositorio} {card or '<card>'}",
                ),
            ) from exc
        return ResultadoOperacao(primeira_linha=sha, linhas=(f"ramo: {destino}",), dados={"sha": sha, "ramo": destino})

    def atualizar(self, repositorio: str, card: str | None) -> ResultadoOperacao:
        """Traz em avanço direto o que outra sessão empurrou no ramo da bancada."""
        wt = self.resolver_bancada(repositorio, card)
        sha_antes, ramo, _, limpa = self._info_bancada(wt)
        if not limpa:
            raise ErroDev(
                2,
                "arvore-suja",
                DetalheErro(
                    onde="dev atualizar",
                    recebido=f"{repositorio} {card or ''}".strip(),
                    regra="A bancada precisa estar limpa para atualizar em avanço direto.",
                    cura="Commite ou guarde as alterações antes de atualizar.",
                    proximo=f"dev commitar bancada {repositorio} {card or ''}".strip(),
                ),
            )
        self.forge.buscar_main(wt, repositorio)
        alvo_remoto = f"refs/remotes/origin/{ramo}"
        if self._git_cmd(wt, ["rev-parse", "--verify", "--quiet", alvo_remoto]).returncode != 0:
            return ResultadoOperacao(
                primeira_linha=sha_antes,
                linhas=("sem ramo remoto correspondente",),
                dados={"sha": sha_antes, "ramo": ramo},
            )
        if self._git_cmd(wt, ["merge", "--ff-only", alvo_remoto]).returncode != 0:
            raise ErroDev(
                2,
                "avanco-nao-linear",
                DetalheErro(
                    onde="dev atualizar",
                    recebido=ramo,
                    regra="O ramo local divergiu do remoto e não admite avanço direto.",
                    cura="Inspecione a divergência antes de integrar.",
                    proximo=f"dev estado bancada {repositorio} {card or ''}".strip(),
                ),
            )
        novo_sha = self._git_cmd(wt, ["rev-parse", "HEAD"]).stdout.strip()
        return ResultadoOperacao(primeira_linha=novo_sha, dados={"sha": novo_sha, "ramo": ramo})

    def descartar(
        self,
        repositorio: str,
        card: str | None,
        *,
        pedido: str | None = None,
    ) -> ResultadoOperacao:
        """Guarda eventuais sobras num ramo de resgate no forge, grava o descarte na mudança e remove a bancada."""
        self._recusar_mutacao_casa("descartar", repositorio)
        wt = self.resolver_bancada(repositorio, card)
        pasta = self.pasta_declarada_em(wt)
        if pasta:
            raise ErroDev(
                2,
                "pasta-sem-git",
                DetalheErro(
                    onde="dev descartar",
                    recebido=str(wt),
                    regra="O dev nunca recolhe nem apaga pasta declarada, e esta bancada toca uma.",
                    cura="Em pasta solta valem abrir, listar, ler, gravar e retirar.",
                    proximo=f"dev listar bancada pasta:{pasta}",
                    fatos={"ato": "descartar", "pasta": f"pasta:{pasta}"},
                ),
            )
        base = self.clone_base(repositorio)
        sha, ramo, _, limpa = self._info_bancada(wt)
        exclusivos = int(self._git_cmd(wt, ["rev-list", "--count", "origin/main..HEAD"]).stdout.strip() or "0")

        resgate_sha = sha
        ramo_resgate = ""
        if not limpa or exclusivos > 0:
            ident = _limpar_card(card) if card else "sem-card"
            resgate_sha = criar_commit_resgate(
                wt,
                git_bin=self._git,
                env=self._env,
                mensagem=f"wip: resgate ao descartar {repositorio} {ident}",
            )
            carimbo = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            ramo_resgate = f"wip/{ident}-{carimbo}"
            self.forge.empurrar_resgate(wt, repositorio, resgate_sha, ramo_resgate)

        if card:
            self._gravar_descarte(repositorio, _limpar_card(card), pedido)

        if self._git_cmd(base, ["worktree", "remove", "--force", str(wt)]).returncode != 0:
            shutil.rmtree(wt, ignore_errors=True)
            self._git_cmd(base, ["worktree", "prune"])
        if ramo and ramo not in ("HEAD", "main", "master"):
            self._git_cmd(base, ["branch", "-D", ramo])

        linhas = (f"bancada: {wt}", f"resgate: {ramo_resgate}") if ramo_resgate else (f"bancada: {wt}",)
        return ResultadoOperacao(
            primeira_linha=resgate_sha,
            linhas=linhas,
            dados={"sha": resgate_sha, "ramo_resgate": ramo_resgate, "descartada": True},
        )

    def trazer(
        self,
        repositorio: str,
        card: str | None,
        pedido_trazer: PedidoTrazer,
    ) -> ResultadoOperacao:
        """Copia arquivo de outro repositório numa revisão direto para a bancada."""
        self._recusar_mutacao_casa("trazer", repositorio)
        wt = self.resolver_bancada(repositorio, card)
        base_origem = self.clone_base(pedido_trazer.origem_repo)
        if not (base_origem / ".git").exists():
            raise ErroDev(
                1,
                "origem-inexistente",
                DetalheErro(
                    onde="dev trazer",
                    recebido=pedido_trazer.origem_repo,
                    regra="O repositório de origem precisa existir no cache local.",
                    cura=f"Clone a origem com 'dev clonar repositorio:{pedido_trazer.origem_repo}'.",
                    proximo=f"dev clonar repositorio:{pedido_trazer.origem_repo}",
                ),
            )
        dst_rel = pedido_trazer.caminho_destino or pedido_trazer.caminho_origem
        alvo = resolver_caminho_seguro(wt, dst_rel)
        self._recusar_pasta_git("trazer", f"{repositorio} {card or ''}".strip(), wt, alvo)
        self._recusar_superficie_vedada("trazer", dst_rel, alvo)
        self._validar_escrita(wt, "trazer", dst_rel, card)
        show = self._git_cmd(base_origem, ["show", f"{pedido_trazer.revisao}:{pedido_trazer.caminho_origem}"])
        if show.returncode != 0:
            raise ErroDev(
                1,
                "origem-inexistente",
                DetalheErro(
                    onde="dev trazer",
                    recebido=f"{pedido_trazer.origem_repo}@{pedido_trazer.revisao}:{pedido_trazer.caminho_origem}",
                    regra="O caminho e a revisão de origem precisam existir.",
                    cura="Confira o caminho e a revisão na origem.",
                ),
            )
        alvo.parent.mkdir(parents=True, exist_ok=True)
        dados = show.stdout.encode("utf-8")
        alvo.write_bytes(dados)
        blob = blob_sha1(dados)
        return ResultadoOperacao(primeira_linha=blob, linhas=(f"destino: {dst_rel}",), dados={"sha": blob, "destino": dst_rel})

    def clonar(self, repositorio: str) -> ResultadoOperacao:
        """Cria ou atualiza o clone base de cache no host."""
        base, ponta = self._garantir_clone_base(repositorio)
        return ResultadoOperacao(primeira_linha=ponta, linhas=(f"clone: {base}",), dados={"sha": ponta, "clone": str(base)})

    def apagar_webhook(self, repositorio: str, webhook_id: str) -> ResultadoOperacao:
        """Apaga webhook no forge."""
        self.forge.apagar_webhook(repositorio, webhook_id)
        return ResultadoOperacao(
            primeira_linha=f"apagado: webhook:{webhook_id}",
            dados={"repositorio": repositorio, "webhook": webhook_id, "apagado": True},
        )


