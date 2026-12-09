"""conteudos — leitura de alvos e fichário sob um único retrato de leitura (card #4454).

Usa `Retrato` de `lib/cliente_io/` e `catalogo_db` de `lib/busca/` para ler fichas e réguas numa única transação
REPEATABLE READ READ ONLY por chamada, respeitando o teto de quatro conexões do papel de leitura.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from busca.catalogo_db import (
    SQL_FICHA_INTEIRA,
    caminho_do_molde,
    ficha_da_chave,
    resolver as resolver_alvo_casa,
)
from cliente_io.recusa import Recusa
from cliente_io.retrato import Retrato

import sys

from .tipos import (
    CHAVE_FIGURA_INLINE,
    CHAVE_PROSA_INLINE,
    CLASSE_FIGURA_INLINE,
    CLASSE_PROSA_INLINE,
    CLASSES_VISUAL,
    REGUA_CONFERIR_DIAGRAMAS,
    AlvoVerificado,
    LeitorFichario,
    PedidoVerificacao,
    ReguaFicha,
)

_REGRA_CONTEUDOS = "ato:verificar §Como o veredito se forma?"
_CLASSES_CODIGO = frozenset({"componente", "repositorio", "release"})
_RE_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")


def traduzir_recusa_retrato(exc: Recusa) -> Recusa:
    """Normaliza recusas internas do `Retrato` para a tabela de códigos do ato `verificar`."""
    if exc.codigo in ("conexoes-esgotadas", "banco-indisponivel"):
        return Recusa(
            3,
            "dependencia-sem-resposta",
            onde=exc.onde or "leitor",
            recebido=exc.recebido,
            regra=_REGRA_CONTEUDOS,
            cura=exc.cura or "o banco casa não respondeu ou atingiu o teto de conexões",
        )
    if exc.codigo == "prazo-estourado":
        return Recusa(
            5,
            "tempo-esgotado",
            onde=exc.onde or "leitor",
            recebido=exc.recebido,
            regra=_REGRA_CONTEUDOS,
            cura=exc.cura or "o prazo do retrato de leitura esgotou",
        )
    return exc


def _normalizar_nome_classe(ref: str) -> str:
    limpo = ref.strip()
    if limpo.startswith("shape:"):
        return limpo.removeprefix("shape:")
    return limpo


def _raiz_release_platafirma() -> Path:
    bruto = (
        os.environ.get("PF_RELEASE_RAIZ")
        or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
        or "/opt/platafirma"
    ).strip()
    return Path(bruto)


def _pasta_release_casa() -> Path:
    rel_env = (os.environ.get("PLATAFIRMA_RELEASE") or "").strip()
    candidatos = [
        *( [Path(rel_env) / "casa"] if rel_env else [] ),
        _raiz_release_platafirma() / "current" / "casa",
        _raiz_release_platafirma() / "platafirma-casa" / "current",
    ]
    for pasta in candidatos:
        if pasta.is_dir():
            return pasta
    return candidatos[0]


def _ler_texto_release_casa(documento: str | None) -> tuple[Path | None, str | None]:
    if not documento:
        return None, None
    release_casa = _pasta_release_casa()
    caminho = release_casa / documento
    try:
        return release_casa, caminho.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return release_casa, None


def _achar_documento_ficha_na_casa(classe: str, slug: str, dados: Mapping[str, Any]) -> str | None:
    release_casa = _pasta_release_casa()
    goldens = dados.get("golden")
    if isinstance(goldens, list):
        for item in goldens:
            if isinstance(item, Mapping) and item.get("endereco"):
                end = str(item["endereco"]).strip()
                if (release_casa / end).is_file():
                    return end
    ref = dados.get("referencia")
    if isinstance(ref, Mapping) and ref.get("endereco"):
        end = str(ref["endereco"]).strip()
        if (release_casa / end).is_file():
            return end
    partes = slug.split(":")
    for prefixo in ("instancias", "referencias/instancias"):
        base = release_casa / prefixo / classe
        if not base.is_dir():
            continue
        direto = base / ("/".join(partes) + ".md")
        if direto.is_file():
            return direto.relative_to(release_casa).as_posix()
        if len(partes) == 1:
            casados = sorted(base.glob(f"{partes[0]}-*.md"))
            if casados:
                return casados[0].relative_to(release_casa).as_posix()
    return None


class FicharioBanco:
    """Adaptador de `LeitorFichario` sobre um único `Retrato` aberto para a chamada inteira."""

    def __init__(self, retrato: Retrato) -> None:
        self._retrato = retrato
        self._cache_ficha: dict[str, dict[str, Any] | None] = {}

    def _ler_completa(self, chave: str) -> dict[str, Any] | None:
        if chave in self._cache_ficha:
            return self._cache_ficha[chave]
        try:
            f = ficha_da_chave(self._retrato, chave)
            if f is None:
                self._cache_ficha[chave] = None
                return None
            linhas = self._retrato.consultar(SQL_FICHA_INTEIRA, f.uuid)
        except Recusa as exc:
            raise traduzir_recusa_retrato(exc) from exc
        if not linhas or not isinstance(linhas[0].get("ficha"), Mapping):
            self._cache_ficha[chave] = None
            return None
        dados = dict(linhas[0]["ficha"])
        dados["_ficha_obj"] = f
        self._cache_ficha[chave] = dados
        return dados

    def ler_regua(self, chave: str) -> ReguaFicha | None:
        dados = self._ler_completa(chave)
        if dados is None:
            return None
        forma = str(dados.get("classe") or "").strip()
        if forma not in ("gabarito", "teste", "bateria"):
            return None
        bruto_campos = dados.get("campos") or dados.get("dados")
        campos = bruto_campos if isinstance(bruto_campos, Mapping) else {}

        def _primeiro(val: object) -> str:
            if isinstance(val, list):
                return str(val[0]).strip() if val else ""
            return str(val).strip() if val is not None else ""

        ligs_saida = (
            dados.get("ligacoes", {}).get("saida", {})
            if isinstance(dados.get("ligacoes"), Mapping)
            else {}
        )
        sobre = tuple(
            str(x)
            for x in (
                ligs_saida.get("trata-de")
                or ligs_saida.get("sobre")
                or ligs_saida.get("usa")
                or []
            )
            if str(x).strip()
        )
        garantido = ligs_saida.get("apoia-se-em") or ligs_saida.get("garantido-por") or []
        garantido_por = str(garantido[0]).strip() if garantido else None
        contra = _primeiro(campos.get("contra-o-que")) or "construcao"
        versao = _primeiro(campos.get("rev")) or _primeiro(campos.get("versao")) or str(dados.get("fornada") or "1")
        verifica_list = ligs_saida.get("verifica") or []
        verifica = str(verifica_list[0]).strip() if verifica_list else None
        return ReguaFicha(
            chave=str(dados.get("chave") or chave),
            forma=forma,
            sobre=sobre,
            contra_o_que=contra,
            garantido_por=garantido_por,
            versao=versao,
            verifica=verifica,
        )

    def regua_padrao(self, classe: str) -> str | None:
        dados = self._ler_completa(f"shape:{classe}")
        if dados is None:
            return None
        ligs_saida = (
            dados.get("ligacoes", {}).get("saida", {})
            if isinstance(dados.get("ligacoes"), Mapping)
            else {}
        )
        padroes = ligs_saida.get("regua-padrao") or ligs_saida.get("verifica-se-por") or ligs_saida.get("verificado-por") or []
        return str(padroes[0]).strip() if padroes else None

    def ler_alvo(self, chave: str) -> AlvoVerificado | None:
        dados = self._ler_completa(chave)
        if dados is None:
            return None
        f_obj = dados["_ficha_obj"]
        decl = dados.get("declaracao") if isinstance(dados.get("declaracao"), Mapping) else {}
        molde = str(decl.get("molde") or "") if decl else ""
        documento: str | None = None
        if molde:
            documento, _ = caminho_do_molde(molde, f_obj)
        else:
            shape_dados = self._ler_completa(f"shape:{f_obj.classe}")
            shape_decl = shape_dados.get("declaracao") if isinstance(shape_dados, Mapping) else None
            if isinstance(shape_decl, Mapping) and shape_decl.get("molde"):
                documento, _ = caminho_do_molde(str(shape_decl["molde"]), f_obj)

        slug = f_obj.chave.split(":", 1)[1] if ":" in f_obj.chave else f_obj.chave
        if not documento:
            resolvido = resolver_alvo_casa(self._retrato, f_obj, _raiz_release_platafirma())
            if resolvido.documento and resolvido.caminho is not None and resolvido.caminho.is_file():
                documento = resolvido.documento
            else:
                documento = _achar_documento_ficha_na_casa(f_obj.classe, slug, dados)
        raiz_casa, texto = _ler_texto_release_casa(documento)
        versao = str(dados.get("fornada") or "vigente")
        return AlvoVerificado(
            chave=f_obj.chave_lida,
            classe=f_obj.classe,
            slug=slug,
            versao=versao,
            raiz=raiz_casa,
            caminho=documento,
            texto=texto,
        )

    def linhagem_compativel(self, classe_alvo: str, sobre: Sequence[str]) -> bool:
        alvo_norm = _normalizar_nome_classe(classe_alvo)
        return any(_normalizar_nome_classe(s) == alvo_norm for s in sobre)


def _resolver_commit_git(origem: Path, revisao: str) -> str | None:
    if not origem.is_dir():
        return None
    eh_bare = (origem / "HEAD").is_file() and not (origem / ".git").exists()
    cmd = (
        ["git", "--git-dir", str(origem), "rev-parse", "--verify", f"{revisao}^{{commit}}"]
        if eh_bare
        else ["git", "-C", str(origem), "rev-parse", "--verify", f"{revisao}^{{commit}}"]
    )
    if not eh_bare and not (origem / ".git").exists():
        return None
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None


def extrair_arvore_limpa(
    origem: Path,
    revisao: str,
    *,
    pilha: ExitStack | None = None,
) -> tuple[Path, str] | None:
    """Extrai árvore limpa de `revisao` a partir de `origem` (worktree ou espelho bare)."""
    sha_full = _resolver_commit_git(origem, revisao)
    if sha_full is None:
        return None
    tmp = Path(tempfile.mkdtemp(prefix=f"pf-verif-{sha_full[:8]}-"))
    if pilha is not None:
        pilha.callback(shutil.rmtree, tmp, True)
    proc_clone = subprocess.run(
        ["git", "clone", "--shared", "--no-checkout", "--quiet", str(origem), str(tmp)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc_clone.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        return None
    proc_co = subprocess.run(
        ["git", "-C", str(tmp), "-c", "advice.detachedHead=false", "checkout", "--detach", "--quiet", sha_full],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc_co.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        return None
    sha_main_origem = _resolver_sha_main(origem)
    if sha_main_origem:
        subprocess.run(
            ["git", "-C", str(tmp), "update-ref", "refs/remotes/origin/main", sha_main_origem],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    return tmp, sha_full


def _resolver_espelho_git(raiz: Path | None) -> Path | None:
    if raiz is None or not raiz.is_dir():
        return None
    if (raiz / ".git").exists() or (raiz / "HEAD").is_file():
        return raiz
    espelho = raiz.parent / ".repo.git"
    if espelho.is_dir() and (espelho / "HEAD").is_file():
        return espelho
    return None


def _resolver_sha_main(raiz: Path | None) -> str:
    origem = _resolver_espelho_git(raiz)
    if origem is None:
        return ""
    eh_bare = (origem / "HEAD").is_file() and not (origem / ".git").exists()
    base_cmd = ["git", "--git-dir", str(origem)] if eh_bare else ["git", "-C", str(origem)]
    for ref in ("origin/main", "main", "refs/remotes/origin/main", "refs/heads/main"):
        proc = subprocess.run(
            [*base_cmd, "rev-parse", "--verify", f"{ref}^{{commit}}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    return ""


def _carregar_json_arquivo(caminho: Path) -> Any:
    if not caminho.is_file():
        return None
    try:
        return json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _familia_da_stack_release(stack: str, rel_raiz: Path) -> str:
    if stack.startswith("platafirma-") or stack == "abertura":
        return stack
    proj_dir = Path(os.environ.get("PF_PROJECOES_DIR") or str(rel_raiz / "projecoes")) / "current"

    fam_arq = Path(os.environ.get("PLATAFIRMA_FAMILIAS") or str(proj_dir / "familias.json"))
    dados_fam = _carregar_json_arquivo(fam_arq)
    candidato = f"platafirma-{stack}"
    if isinstance(dados_fam, Mapping):
        fams = dados_fam.get("familias")
        if isinstance(fams, Mapping) and candidato in fams:
            return candidato
        if isinstance(fams, list) and candidato in fams:
            return candidato

    topo_arq = Path(os.environ.get("PLATAFIRMA_TOPOLOGIA") or str(proj_dir / "stacks.json"))
    dados_topo = _carregar_json_arquivo(topo_arq)
    if isinstance(dados_topo, Mapping) and "stacks" in dados_topo:
        proc = dados_topo.get("procedencia")
        if not (isinstance(proc, Mapping) and proc.get("versao_formato") != 1):
            itens = dados_topo.get("stacks") or []
        else:
            itens = []
    elif isinstance(dados_topo, list):
        itens = dados_topo
    elif isinstance(dados_topo, Mapping):
        itens = [dados_topo]
    else:
        itens = []
    for item in itens:
        if isinstance(item, Mapping) and item.get("slug") == stack and item.get("repo"):
            return str(item["repo"]).strip()

    if (rel_raiz / candidato).is_dir():
        return candidato
    return stack


def _achar_diretorio_release(dir_fam: Path, sha_alvo: str) -> tuple[Path, str] | None:
    if sha_alvo:
        exato = dir_fam / sha_alvo
        if exato.is_dir():
            return exato.resolve(), exato.name
        if dir_fam.is_dir():
            cands = [
                d
                for d in sorted(dir_fam.iterdir())
                if d.is_dir()
                and not d.name.startswith(".")
                and d.name != "current"
                and d.name.startswith(sha_alvo)
            ]
            if len(cands) == 1:
                return cands[0].resolve(), cands[0].name
        return None
    atual = dir_fam / "current"
    if atual.is_dir():
        real = atual.resolve()
        return real, real.name
    return None


def leitor_arvore_release(chave: str, _substrato: str | None = None) -> AlvoVerificado | None:
    """Resolve `release:<stack>[:<sha>]` na árvore montada em `PF_RELEASE_RAIZ`."""
    if not chave.startswith("release:"):
        return None
    resto = chave.removeprefix("release:")
    stack, sep, sha_alvo = resto.partition(":")
    stack = stack.strip()
    sha_alvo = sha_alvo.strip()
    invalido = (
        not resto
        or not stack
        or (sep and not sha_alvo)
        or ":" in sha_alvo
        or "/" in stack
        or ".." in stack
        or "/" in sha_alvo
        or ".." in sha_alvo
    )
    if invalido:
        raise Recusa(
            2,
            "chave-invalida",
            onde="alvo",
            recebido=chave,
            regra=_REGRA_CONTEUDOS,
            cura="use release:<stack> ou release:<stack>:<sha> sem '..' nem separadores de caminho",
            proximo="ops listar arvore-da-release release",
        )

    rel_raiz = Path(
        os.environ.get("PF_RELEASE_RAIZ")
        or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
        or "/opt/platafirma"
    )
    familia = _familia_da_stack_release(stack, rel_raiz)
    dir_fam = rel_raiz / familia
    achado = _achar_diretorio_release(dir_fam, sha_alvo)
    if achado is None:
        return None
    real, sha_dir = achado

    origem_git = _resolver_espelho_git(real)
    sha_full = _resolver_commit_git(origem_git, sha_alvo or sha_dir) if origem_git is not None else None
    sha_efetivo = sha_full or sha_dir
    sha_main = _resolver_sha_main(real)

    sha_anterior = ""
    atual = dir_fam / "current"
    if atual.is_dir():
        ant_dir = atual.resolve().name
        ant_full = (_resolver_commit_git(origem_git, ant_dir) if origem_git is not None else None) or ant_dir
        if ant_full and ant_full != sha_efetivo and ant_dir != sha_dir:
            sha_anterior = ant_full

    return AlvoVerificado(
        chave=chave,
        classe="release",
        slug=resto,
        versao=sha_efetivo,
        raiz=real,
        familia=familia,
        sha=sha_efetivo,
        sha_main=sha_main,
        sha_anterior=sha_anterior,
    )


def _enriquecer_alvo_repositorio(
    alvo: AlvoVerificado,
    pedido: PedidoVerificacao,
) -> AlvoVerificado:
    sha_efetivo = (
        alvo.sha
        or (alvo.versao if _RE_SHA.fullmatch(alvo.versao) else "")
        or pedido.sha
        or pedido.revisao
        or ""
    )
    sha_main = alvo.sha_main or pedido.sha_main or _resolver_sha_main(alvo.raiz)
    return AlvoVerificado(
        chave=alvo.chave,
        classe=alvo.classe,
        slug=alvo.slug,
        versao=alvo.versao,
        raiz=alvo.raiz,
        caminho=alvo.caminho,
        texto=alvo.texto,
        familia=alvo.familia or alvo.slug,
        card=alvo.card or pedido.card or "",
        sha=sha_efetivo,
        sha_main=sha_main,
        sha_anterior=alvo.sha_anterior,
    )


def _enriquecer_alvo_release(
    alvo: AlvoVerificado,
    pedido: PedidoVerificacao,
) -> AlvoVerificado:
    sha_efetivo = alvo.sha or (alvo.versao if _RE_SHA.fullmatch(alvo.versao) else "")
    sha_main = alvo.sha_main or pedido.sha_main or _resolver_sha_main(alvo.raiz)
    return AlvoVerificado(
        chave=alvo.chave,
        classe=alvo.classe,
        slug=alvo.slug,
        versao=alvo.versao,
        raiz=alvo.raiz,
        caminho=alvo.caminho,
        texto=alvo.texto,
        familia=alvo.familia,
        card=alvo.card or pedido.card or "",
        sha=sha_efetivo,
        sha_main=sha_main,
        sha_anterior=alvo.sha_anterior,
    )


def _tarefas_bin() -> str:
    sob = (os.environ.get("PF_LINT_TAREFAS") or "").strip()
    if sob:
        return sob
    local = Path(__file__).resolve().parents[2] / "bin" / "tarefas"
    return str(local) if local.is_file() else "tarefas"


def _recusa_card_inexistente(chave: str, num: str) -> Recusa:
    return Recusa(
        1,
        "alvo-inexistente",
        onde="alvo",
        recebido=chave,
        regra=_REGRA_CONTEUDOS,
        cura=f"o card '{chave}' não foi encontrado; a existência de card se lê por tarefas ler",
        proximo=f"tarefas ler {num}",
    )


def carregar_alvo_card(
    chave: str,
    *,
    rastreador: Any | None = None,
    prazo_s: float = 30.0,
) -> AlvoVerificado:
    """Confere a existência de `card:<n>` no rastreador apontando `tarefas ler` se ausente."""
    num = chave.split(":", 1)[1].lstrip("#") if ":" in chave else chave.lstrip("#")
    if rastreador is not None and callable(getattr(rastreador, "ler_card", None)):
        if not rastreador.ler_card(num):
            raise _recusa_card_inexistente(chave, num)
        return AlvoVerificado(chave=f"card:{num}", classe="card", slug=num, versao="vigente", card=num)

    try:
        proc = subprocess.run(
            [_tarefas_bin(), "ler", num, "--cabecalho"],
            capture_output=True,
            text=True,
            timeout=max(1.0, min(float(prazo_s), 30.0)),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="rastreador",
            recebido=chave,
            regra=_REGRA_CONTEUDOS,
            cura=f"o rastreador não respondeu ao verificar existência de '{chave}': {exc}",
        ) from exc

    if proc.returncode == 0 and proc.stdout.strip():
        return AlvoVerificado(chave=f"card:{num}", classe="card", slug=num, versao="vigente", card=num)
    if proc.returncode == 1:
        raise _recusa_card_inexistente(chave, num)
    detalhe = ((proc.stderr or proc.stdout).strip().splitlines() or [f"exit {proc.returncode}"])[0]
    raise Recusa(
        3,
        "dependencia-sem-resposta",
        onde="rastreador",
        recebido=chave,
        regra=_REGRA_CONTEUDOS,
        cura=f"o rastreador não respondeu ao verificar existência de '{chave}': {detalhe}",
    )


def _alvo_simbolico(chave: str, classe_alvo: str) -> AlvoVerificado:
    slug = chave.split(":", 1)[1] if ":" in chave else chave
    return AlvoVerificado(chave=chave, classe=classe_alvo, slug=slug, versao="vigente")


def _carregar_alvo_prosa_inline(chave: str) -> AlvoVerificado:
    if sys.stdin.isatty():
        raise Recusa(
            2,
            "texto-ausente",
            onde="stdin",
            recebido=chave,
            regra=_REGRA_CONTEUDOS,
            cura="envie o texto a verificar na entrada padrão (stdin) ao chamar casa verificar prosa ou casa verificar -",
            proximo="casa verificar prosa --regua gabarito:marcas-pt-br",
        )
    texto = sys.stdin.read()
    if not texto.strip():
        raise Recusa(
            2,
            "texto-ausente",
            onde="stdin",
            recebido="",
            regra=_REGRA_CONTEUDOS,
            cura="envie texto não vazio em stdin ao chamar casa verificar prosa ou casa verificar -",
            proximo="casa verificar prosa --regua gabarito:marcas-pt-br",
        )
    return AlvoVerificado(
        chave=CHAVE_PROSA_INLINE,
        classe=CLASSE_PROSA_INLINE,
        slug="inline",
        versao="inline",
        caminho="stdin",
        texto=texto,
    )


def _carregar_alvo_figura_inline(chave: str) -> AlvoVerificado:
    if sys.stdin.isatty():
        raise Recusa(
            2,
            "texto-ausente",
            onde="stdin",
            recebido=chave,
            regra=_REGRA_CONTEUDOS,
            cura="envie o HTML da figura na entrada padrão (stdin) ao chamar casa verificar figura",
            proximo="casa verificar figura",
        )
    texto = sys.stdin.read()
    if not texto.strip():
        raise Recusa(
            2,
            "texto-ausente",
            onde="stdin",
            recebido="",
            regra=_REGRA_CONTEUDOS,
            cura="envie HTML não vazio em stdin ao chamar casa verificar figura",
            proximo="casa verificar figura",
        )
    return AlvoVerificado(
        chave=CHAVE_FIGURA_INLINE,
        classe=CLASSE_FIGURA_INLINE,
        slug="inline",
        versao="inline",
        caminho="stdin",
        texto=texto,
    )


def _ler_html_local(caminho: Path) -> str | None:
    try:
        conteudo = caminho.read_text(encoding="utf-8")
    except OSError:
        return None
    return conteudo if conteudo.strip() else None


def _achar_html_na_release(classe_alvo: str, slug: str) -> tuple[Path, str, str] | None:
    release_casa = _pasta_release_casa()
    partes = slug.split(":")
    base = release_casa / "instancias" / classe_alvo
    candidatos = [base / ("/".join(partes) + ".html")]
    if len(partes) == 1 and base.is_dir():
        candidatos.extend(sorted(base.glob(f"*-{partes[0]}.html")))
    for cand in candidatos:
        html = _ler_html_local(cand)
        if html is not None:
            return release_casa, cand.relative_to(release_casa).as_posix(), html
    return None


def _resolver_html_chave_visual(
    chave: str,
    classe_alvo: str,
    fichario: LeitorFichario,
) -> AlvoVerificado:
    slug = chave.split(":", 1)[1] if ":" in chave else chave
    alvo = fichario.ler_alvo(chave)
    if alvo is not None and alvo.raiz is not None and alvo.caminho:
        arq = alvo.raiz / alvo.caminho
        if arq.suffix.lower() != ".html":
            arq = arq.with_suffix(".html")
        html = _ler_html_local(arq)
        if html is not None:
            rel = arq.relative_to(alvo.raiz).as_posix()
            return AlvoVerificado(
                chave=alvo.chave,
                classe=alvo.classe,
                slug=alvo.slug,
                versao=alvo.versao,
                raiz=alvo.raiz,
                caminho=rel,
                texto=html,
            )
    achado = _achar_html_na_release(classe_alvo, slug)
    if achado is not None:
        raiz_casa, rel, html = achado
        versao = alvo.versao if alvo is not None else "vigente"
        return AlvoVerificado(
            chave=chave,
            classe=classe_alvo,
            slug=slug,
            versao=versao,
            raiz=raiz_casa,
            caminho=rel,
            texto=html,
        )
    raise Recusa(
        1,
        "alvo-inexistente",
        onde="alvo",
        recebido=chave,
        regra=_REGRA_CONTEUDOS,
        cura=(
            f"não há arquivo HTML local disponível para '{chave}'; "
            "envie o HTML na entrada padrão com `casa verificar figura`"
        ),
        proximo="casa verificar figura",
    )


def carregar_alvos(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    fichario: LeitorFichario,
    *,
    leitor_arvore: Callable[[str, str | None], AlvoVerificado | None] | None = None,
    rastreador: Any | None = None,
) -> tuple[AlvoVerificado, ...]:
    """Carrega todos os alvos da chamada sob o mesmo fichário/retrato."""
    alvos: list[AlvoVerificado] = []
    revisao = pedido.sha or pedido.revisao
    substrato_arvore = f"revisao:{revisao}" if revisao else pedido.substrato
    for chave in pedido.alvos:
        if classe_alvo == CLASSE_PROSA_INLINE:
            alvos.append(_carregar_alvo_prosa_inline(chave))
            continue
        if chave == CHAVE_FIGURA_INLINE:
            alvos.append(_carregar_alvo_figura_inline(chave))
            continue
        if REGUA_CONFERIR_DIAGRAMAS in pedido.reguas and classe_alvo in CLASSES_VISUAL:
            alvos.append(_resolver_html_chave_visual(chave, classe_alvo, fichario))
            continue
        if classe_alvo in ("estrato", "acervo", "copia"):
            alvos.append(_alvo_simbolico(chave, classe_alvo))
            continue
        if classe_alvo == "card":
            alvos.append(carregar_alvo_card(chave, rastreador=rastreador, prazo_s=pedido.prazo_s))
            continue
        alvo: AlvoVerificado | None = None
        if classe_alvo in _CLASSES_CODIGO and leitor_arvore is not None:
            alvo = leitor_arvore(chave, substrato_arvore)
        if alvo is None:
            alvo = fichario.ler_alvo(chave)
        if alvo is None:
            raise Recusa(
                1,
                "alvo-inexistente",
                onde="alvo",
                recebido=chave,
                regra=_REGRA_CONTEUDOS,
                cura=f"o alvo '{chave}' não foi encontrado no substrato",
                proximo=f"busca ler {chave}",
            )
        if classe_alvo == "repositorio":
            alvo = _enriquecer_alvo_repositorio(alvo, pedido)
        elif classe_alvo == "release":
            alvo = _enriquecer_alvo_release(alvo, pedido)
        alvos.append(alvo)
    return tuple(alvos)
