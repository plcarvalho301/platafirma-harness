"""Gera o bloco :root de skills/diagrama/modelo.html a partir de pf-ui.tokens.json.

Lê a exportação estruturada dos tokens da Taipa (via --tokens ou executando
src/base/exportar-tokens.mjs da release servida de platafirma-ui), descobre o
fecho transitivo dos tokens usados abaixo de :root no molde e reescreve apenas
o bloco :root (e o comentário de origem logo acima dele) preservando a sintaxe
literal de src/tokens.css (var() e light-dark()).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SAIDA_OK = 0
_SAIDA_ERRO = 1
_SAIDA_USO = 2
_SAIDA_DEPENDENCIA = 3

_PRAZO_NODE_S = 30
_HEX_COMPLETO = 6
_PROF_GRUPO = 2
_PROF_TEMA = 3
_COMENTARIO_ORIGEM = (
    "/* Tokens gerados de pf-ui.tokens.json por lib/diagrama/molde.py."
    " Não edite à mão; nenhuma cor fora deste bloco. */"
)
_SCRIPT_EXPORTAR_NODE = (
    "import { pathToFileURL } from 'node:url';\n"
    "const mod = process.env.PF_EXPORTAR_TOKENS_MOD;\n"
    "const raiz = process.env.PF_TAIPA_RAIZ;\n"
    "const { textoDosTokens } = await import(pathToFileURL(mod).href);\n"
    "process.stdout.write(textoDosTokens(raiz));\n"
)

_FAMILIAS_GENERICAS = frozenset(
    {
        "serif",
        "sans-serif",
        "monospace",
        "cursive",
        "fantasy",
        "system-ui",
        "ui-serif",
        "ui-sans-serif",
        "ui-monospace",
        "ui-rounded",
        "math",
        "emoji",
        "fangsong",
        "-apple-system",
    }
)

_RE_BLOCO_ROOT = re.compile(
    r"(?:^[ \t]*/\*[^\n]*\*/[ \t]*\n)?[ \t]*:root\s*\{[^}]*\}",
    flags=re.MULTILINE | re.DOTALL,
)
_RE_COMENTARIO_CSS = re.compile(r"/\*[\s\S]*?\*/")
_RE_COMENTARIO_HTML = re.compile(r"<!--[\s\S]*?-->")
_RE_VAR_PLATAFIRMA = re.compile(r"var\(\s*--platafirma-([a-z0-9-]+)\b")
_RE_ALIAS = re.compile(r"^\{([a-z0-9_.-]+)\}$")
_RE_DESC_CSS = re.compile(r"^Valor original em CSS:\s*(.+)$")
_RE_DESC_CH = re.compile(r"\((\d+(?:\.\d+)?ch)\)")


class ErroMolde(Exception):
    """Falha esperada na geração ou conferência do molde, com código de saída."""

    def __init__(self, codigo: int, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo = codigo


@dataclass(frozen=True, slots=True)
class ResultadoMolde:
    """Resumo da geração ou conferência do bloco :root do molde."""

    caminho: Path
    total_tokens: int
    primitivos: int
    semanticos: int
    tematicos: int
    alterado: bool


@dataclass(frozen=True, slots=True)
class _GruposTokens:
    primitivos: dict[str, Any]
    semanticos: dict[str, Any]
    claro: dict[str, Any]
    escuro: dict[str, Any]


@dataclass(slots=True)
class _EstadoFecho:
    grupos: _GruposTokens
    primitivos: dict[str, str]
    semanticos: dict[str, str]
    tematicos: dict[str, str]
    ausentes: set[str]


def caminho_molde_padrao() -> Path:
    """Caminho padrão de skills/diagrama/modelo.html na árvore do harness."""
    return Path(__file__).resolve().parents[2] / "skills" / "diagrama" / "modelo.html"


def _localizar_raiz_taipa(raiz_taipa: Path | None) -> Path:
    if raiz_taipa is not None:
        alvo = raiz_taipa / "src" / "base" / "exportar-tokens.mjs"
        if alvo.is_file():
            return raiz_taipa
        raise ErroMolde(
            _SAIDA_DEPENDENCIA,
            f"exportar-tokens.mjs ausente em {alvo}; passe --raiz-taipa apontando para a árvore da Taipa",
        )

    rel_raiz = Path(
        (
            os.environ.get("PF_RELEASE_RAIZ")
            or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
            or "/opt/platafirma"
        ).strip()
    )
    candidatos = (
        rel_raiz / "current" / "ui",
        rel_raiz / "platafirma-ui" / "current",
        Path("/opt/platafirma/current/ui"),
        Path("/opt/platafirma/platafirma-ui/current"),
    )
    for cand in candidatos:
        if (cand / "src" / "base" / "exportar-tokens.mjs").is_file():
            return cand
    raise ErroMolde(
        _SAIDA_DEPENDENCIA,
        "release servida de platafirma-ui não encontrada (procurado em PF_RELEASE_RAIZ e /opt/platafirma)",
    )


def _carregar_tokens_arquivo(caminho: Path) -> dict[str, Any]:
    try:
        bruto = caminho.read_text(encoding="utf-8")
    except OSError as err:
        raise ErroMolde(
            _SAIDA_ERRO,
            f"arquivo de tokens ilegível em {caminho}: {err}",
        ) from err
    try:
        dados = json.loads(bruto)
    except json.JSONDecodeError as err:
        raise ErroMolde(
            _SAIDA_ERRO,
            f"JSON inválido em {caminho}:{err.lineno}: {err.msg}",
        ) from err
    if not isinstance(dados, dict):
        raise ErroMolde(_SAIDA_ERRO, f"arquivo de tokens {caminho} deve conter um objeto JSON")
    return dados


def _carregar_tokens_taipa(raiz_taipa: Path | None) -> dict[str, Any]:
    raiz = _localizar_raiz_taipa(raiz_taipa).resolve()
    script_mod = (raiz / "src" / "base" / "exportar-tokens.mjs").resolve()
    node_bin = shutil.which("node")
    if not node_bin:
        raise ErroMolde(
            _SAIDA_DEPENDENCIA,
            "binário node não encontrado no PATH; instale node ou informe --tokens <arquivo>",
        )

    env = dict(os.environ)
    env["PF_EXPORTAR_TOKENS_MOD"] = str(script_mod)
    env["PF_TAIPA_RAIZ"] = str(raiz)
    try:
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", _SCRIPT_EXPORTAR_NODE],
            capture_output=True,
            text=True,
            timeout=_PRAZO_NODE_S,
            check=False,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as err:
        raise ErroMolde(
            _SAIDA_DEPENDENCIA,
            f"falha ao executar exportar-tokens.mjs em {raiz}: {err}",
        ) from err

    if proc.returncode != _SAIDA_OK:
        detalhe = (proc.stderr or proc.stdout).strip() or f"saída {proc.returncode}"
        raise ErroMolde(
            _SAIDA_DEPENDENCIA,
            f"exportar-tokens.mjs falhou em {raiz}: {detalhe}",
        )

    try:
        dados = json.loads(proc.stdout)
    except json.JSONDecodeError as err:
        raise ErroMolde(
            _SAIDA_DEPENDENCIA,
            f"saída inválida de exportar-tokens.mjs em {raiz}: {err.msg}",
        ) from err

    if not isinstance(dados, dict):
        raise ErroMolde(
            _SAIDA_DEPENDENCIA,
            f"saída de exportar-tokens.mjs em {raiz} não é um objeto JSON",
        )
    return dados


def _extrair_grupos(dados: dict[str, Any]) -> _GruposTokens:
    primitivos = dados.get("primitivos")
    semanticos = dados.get("semanticos")
    temas = dados.get("temas")
    claro = temas.get("claro") if isinstance(temas, dict) else None
    escuro = temas.get("escuro") if isinstance(temas, dict) else None
    if not all(isinstance(g, dict) for g in (primitivos, semanticos, claro, escuro)):
        raise ErroMolde(
            _SAIDA_ERRO,
            "pf-ui.tokens.json sem os grupos obrigatórios primitivos, semanticos, temas.claro e temas.escuro",
        )
    return _GruposTokens(
        primitivos=primitivos,
        semanticos=semanticos,
        claro=claro,
        escuro=escuro,
    )


def _eh_token(no: Any) -> bool:
    return isinstance(no, dict) and "$type" in no and "$value" in no


def _formatar_numero(valor: int | float) -> str:
    if isinstance(valor, bool):
        raise ErroMolde(_SAIDA_ERRO, f"valor numérico inválido em token: {valor!r}")
    if isinstance(valor, int):
        return str(valor)
    if valor.is_integer():
        return str(int(valor))
    return format(valor, "f").rstrip("0").rstrip(".")


def _formatar_cor(nome: str, valor: Any) -> str:
    if not isinstance(valor, dict) or not isinstance(valor.get("hex"), str):
        raise ErroMolde(_SAIDA_ERRO, f"cor malformada em --platafirma-{nome}: {valor!r}")
    hx = valor["hex"].strip().lower()
    alpha = valor.get("alpha")
    if alpha is None or alpha >= 1:
        return hx
    if alpha == 0 and hx == "#000000":
        return "transparent"
    limpo = hx.lstrip("#")
    if len(limpo) != _HEX_COMPLETO:
        raise ErroMolde(_SAIDA_ERRO, f"hex inválido em --platafirma-{nome}: {hx}")
    r = int(limpo[0:2], 16)
    g = int(limpo[2:4], 16)
    b = int(limpo[4:6], 16)
    return f"rgba({r}, {g}, {b}, {_formatar_numero(alpha)})"


def _formatar_dimensao(nome: str, valor: Any, descricao: str) -> str:
    m_css = _RE_DESC_CSS.match(descricao)
    if m_css:
        return m_css.group(1).strip()
    if not isinstance(valor, dict) or "value" not in valor or "unit" not in valor:
        raise ErroMolde(_SAIDA_ERRO, f"dimensão malformada em --platafirma-{nome}: {valor!r}")
    return f"{_formatar_numero(valor['value'])}{valor['unit']}"


def _formatar_font_family(nome: str, valor: Any) -> str:
    if not isinstance(valor, list) or not valor:
        raise ErroMolde(_SAIDA_ERRO, f"fontFamily malformada em --platafirma-{nome}: {valor!r}")
    partes: list[str] = []
    for familia in valor:
        if not isinstance(familia, str) or not familia.strip():
            raise ErroMolde(_SAIDA_ERRO, f"família de fonte inválida em --platafirma-{nome}: {familia!r}")
        limpa = familia.strip()
        if limpa.lower() in _FAMILIAS_GENERICAS:
            partes.append(limpa)
        else:
            partes.append(f"'{limpa}'")
    return ", ".join(partes)


def _formatar_camada_sombra(nome: str, camada: Any) -> str:
    if not isinstance(camada, dict):
        raise ErroMolde(_SAIDA_ERRO, f"sombra malformada em --platafirma-{nome}: {camada!r}")
    ox = _formatar_dimensao(nome, camada.get("offsetX"), "")
    oy = _formatar_dimensao(nome, camada.get("offsetY"), "")
    blur = _formatar_dimensao(nome, camada.get("blur"), "")
    spread_obj = camada.get("spread")
    cor = _formatar_cor(nome, camada.get("color"))
    partes = [ox, oy, blur]
    if isinstance(spread_obj, dict) and spread_obj.get("value", 0) != 0:
        partes.append(_formatar_dimensao(nome, spread_obj, ""))
    partes.append(cor)
    return " ".join(partes)


def _formatar_sombra(nome: str, valor: Any, descricao: str) -> str:
    if descricao == "Sem elevação (none)":
        return "none"
    camadas = valor if isinstance(valor, list) else [valor]
    return ", ".join(_formatar_camada_sombra(nome, c) for c in camadas)


def _formatar_valor_tipado(nome: str, no: dict[str, Any]) -> str:
    tipo = no.get("$type")
    valor = no.get("$value")
    descricao = no.get("$description") if isinstance(no.get("$description"), str) else ""

    if tipo == "color":
        return _formatar_cor(nome, valor)
    if tipo == "dimension":
        return _formatar_dimensao(nome, valor, descricao)
    if tipo == "fontFamily":
        return _formatar_font_family(nome, valor)
    if tipo == "fontWeight":
        if not isinstance(valor, (int, float)) or isinstance(valor, bool):
            raise ErroMolde(_SAIDA_ERRO, f"peso inválido em --platafirma-{nome}: {valor!r}")
        return _formatar_numero(valor)
    if tipo == "number":
        m_ch = _RE_DESC_CH.search(descricao)
        if m_ch:
            return m_ch.group(1)
        if not isinstance(valor, (int, float)) or isinstance(valor, bool):
            raise ErroMolde(_SAIDA_ERRO, f"número inválido em --platafirma-{nome}: {valor!r}")
        return _formatar_numero(valor)
    if tipo == "shadow":
        return _formatar_sombra(nome, valor, descricao)
    raise ErroMolde(_SAIDA_ERRO, f"tipo de token não suportado em --platafirma-{nome}: {tipo!r}")


def _alvo_alias_existe(caminho: str, grupos: _GruposTokens) -> tuple[bool, str]:
    partes = caminho.split(".")
    alvo_nome = partes[-1]
    if partes[0] == "primitivos" and len(partes) == _PROF_GRUPO:
        return _eh_token(grupos.primitivos.get(alvo_nome)), alvo_nome
    if partes[0] == "semanticos" and len(partes) == _PROF_GRUPO:
        return _eh_token(grupos.semanticos.get(alvo_nome)), alvo_nome
    if partes[:_PROF_GRUPO] == ["temas", "claro"] and len(partes) == _PROF_TEMA:
        return _eh_token(grupos.claro.get(alvo_nome)), alvo_nome
    if partes[:_PROF_GRUPO] == ["temas", "escuro"] and len(partes) == _PROF_TEMA:
        return _eh_token(grupos.escuro.get(alvo_nome)), alvo_nome
    return False, alvo_nome


def _resolver_ramo(
    nome: str,
    no: dict[str, Any],
    estado: _EstadoFecho,
    pilha: tuple[str, ...],
) -> str:
    valor = no.get("$value")
    if isinstance(valor, str):
        m_alias = _RE_ALIAS.match(valor.strip())
        if m_alias:
            caminho = m_alias.group(1)
            existe, alvo_nome = _alvo_alias_existe(caminho, estado.grupos)
            if not existe:
                estado.ausentes.add(alvo_nome)
                return f"var(--platafirma-{alvo_nome})"
            _visitar_token(alvo_nome, estado, pilha)
            return f"var(--platafirma-{alvo_nome})"
    return _formatar_valor_tipado(nome, no)


def _visitar_token(nome: str, estado: _EstadoFecho, pilha: tuple[str, ...]) -> None:
    if nome in pilha:
        cadeia = " -> ".join(f"--platafirma-{n}" for n in (*pilha, nome))
        raise ErroMolde(_SAIDA_ERRO, f"ciclo de alias detectado nos tokens: {cadeia}")
    if nome in estado.primitivos or nome in estado.semanticos or nome in estado.tematicos:
        return

    nova_pilha = (*pilha, nome)
    no_prim = estado.grupos.primitivos.get(nome)
    if _eh_token(no_prim):
        estado.primitivos[nome] = _resolver_ramo(nome, no_prim, estado, nova_pilha)
        return

    no_sem = estado.grupos.semanticos.get(nome)
    if _eh_token(no_sem):
        estado.semanticos[nome] = _resolver_ramo(nome, no_sem, estado, nova_pilha)
        return

    no_claro = estado.grupos.claro.get(nome)
    no_escuro = estado.grupos.escuro.get(nome)
    if _eh_token(no_claro) and _eh_token(no_escuro):
        expr_claro = _resolver_ramo(nome, no_claro, estado, nova_pilha)
        expr_escuro = _resolver_ramo(nome, no_escuro, estado, nova_pilha)
        if expr_claro == expr_escuro:
            estado.tematicos[nome] = expr_claro
        else:
            estado.tematicos[nome] = f"light-dark({expr_claro}, {expr_escuro})"
        return

    estado.ausentes.add(nome)


def _descobrir_tokens_usados(html: str) -> tuple[re.Match[str], list[str]]:
    match_root = _RE_BLOCO_ROOT.search(html)
    if match_root is None:
        raise ErroMolde(
            _SAIDA_ERRO,
            "molde sem bloco :root reconhecível; nada foi alterado",
        )
    corpo = html[: match_root.start()] + html[match_root.end() :]
    corpo = _RE_COMENTARIO_CSS.sub("", corpo)
    corpo = _RE_COMENTARIO_HTML.sub("", corpo)
    usados = sorted(set(_RE_VAR_PLATAFIRMA.findall(corpo)))
    if not usados:
        raise ErroMolde(
            _SAIDA_ERRO,
            "nenhum token var(--platafirma-*) encontrado abaixo de :root no molde",
        )
    return match_root, usados


def _montar_bloco_root(estado: _EstadoFecho) -> str:
    linhas = [_COMENTARIO_ORIGEM, ":root {"]
    for nome in sorted(estado.primitivos):
        linhas.append(f"  --platafirma-{nome}: {estado.primitivos[nome]};")

    linhas.append("")
    linhas.append("  color-scheme: light dark;")
    for nome in sorted(estado.semanticos):
        linhas.append(f"  --platafirma-{nome}: {estado.semanticos[nome]};")

    if estado.tematicos:
        linhas.append("")
        for nome in sorted(estado.tematicos):
            linhas.append(f"  --platafirma-{nome}: {estado.tematicos[nome]};")

    linhas.append("}")
    return "\n".join(linhas)


def gerar_html_molde(html: str, dados_tokens: dict[str, Any]) -> tuple[str, int, int, int]:
    """Devolve o HTML do molde com :root regenerado e contagens por grupo."""
    grupos = _extrair_grupos(dados_tokens)
    match_root, usados = _descobrir_tokens_usados(html)
    estado = _EstadoFecho(
        grupos=grupos,
        primitivos={},
        semanticos={},
        tematicos={},
        ausentes=set(),
    )
    for nome in usados:
        _visitar_token(nome, estado, ())

    if estado.ausentes:
        lista = ", ".join(f"--platafirma-{n}" for n in sorted(estado.ausentes))
        raise ErroMolde(
            _SAIDA_ERRO,
            f"tokens ausentes em pf-ui.tokens.json: {lista}; corrija a exportação da Taipa sem escrever valor à mão",
        )

    bloco = _montar_bloco_root(estado)
    novo_html = html[: match_root.start()] + bloco + html[match_root.end() :]
    return novo_html, len(estado.primitivos), len(estado.semanticos), len(estado.tematicos)


def _gravar_atomico(caminho: Path, conteudo: str) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_nome = tempfile.mkstemp(prefix=f".{caminho.name}.", suffix=".tmp", dir=str(caminho.parent))
    tmp_path = Path(tmp_nome)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as arq:
            arq.write(conteudo)
            arq.flush()
            os.fsync(arq.fileno())
        os.replace(tmp_path, caminho)
    except OSError as err:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise ErroMolde(_SAIDA_ERRO, f"falha ao gravar {caminho}: {err}") from err


def atualizar_molde(
    *,
    caminho_tokens: str | Path | None = None,
    raiz_taipa: str | Path | None = None,
    caminho_molde: str | Path | None = None,
    checar: bool = False,
) -> ResultadoMolde:
    """Atualiza (ou confere com checar=True) o bloco :root do molde a partir de pf-ui.tokens.json."""
    alvo = Path(caminho_molde) if caminho_molde is not None else caminho_molde_padrao()
    try:
        html_atual = alvo.read_text(encoding="utf-8")
    except OSError as err:
        raise ErroMolde(_SAIDA_ERRO, f"molde ilegível em {alvo}: {err}") from err

    if caminho_tokens is not None:
        dados = _carregar_tokens_arquivo(Path(caminho_tokens))
    else:
        dados = _carregar_tokens_taipa(Path(raiz_taipa) if raiz_taipa is not None else None)

    novo_html, n_prim, n_sem, n_tem = gerar_html_molde(html_atual, dados)
    alterado = novo_html != html_atual
    total = n_prim + n_sem + n_tem

    if checar:
        if alterado:
            raise ErroMolde(
                _SAIDA_ERRO,
                f"molde divergente da exportação de tokens em {alvo}; rode `diagrama atualizar-molde` para regenerar",
            )
        return ResultadoMolde(
            caminho=alvo,
            total_tokens=total,
            primitivos=n_prim,
            semanticos=n_sem,
            tematicos=n_tem,
            alterado=False,
        )

    if alterado:
        _gravar_atomico(alvo, novo_html)
    return ResultadoMolde(
        caminho=alvo,
        total_tokens=total,
        primitivos=n_prim,
        semanticos=n_sem,
        tematicos=n_tem,
        alterado=alterado,
    )


def _construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="diagrama atualizar-molde",
        description="Regenera o bloco :root de skills/diagrama/modelo.html a partir de pf-ui.tokens.json.",
    )
    parser.add_argument("--tokens", dest="tokens", default=None, help="caminho de pf-ui.tokens.json já exportado")
    parser.add_argument("--raiz-taipa", dest="raiz_taipa", default=None, help="diretório da árvore da Taipa")
    parser.add_argument("--molde", dest="molde", default=None, help="caminho de modelo.html a atualizar")
    parser.add_argument(
        "--checar",
        action="store_true",
        help="confere se o molde coincide com pf-ui.tokens.json sem gravar o arquivo",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada CLI do ato atualizar-molde."""
    parser = _construir_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as err:
        codigo = err.code if isinstance(err.code, int) else _SAIDA_USO
        return codigo

    try:
        res = atualizar_molde(
            caminho_tokens=args.tokens,
            raiz_taipa=args.raiz_taipa,
            caminho_molde=args.molde,
            checar=args.checar,
        )
    except ErroMolde as err:
        sys.stderr.write(f"diagrama atualizar-molde: erro: {err}\n")
        return err.codigo

    estado = "conforme" if args.checar else ("atualizado" if res.alterado else "inalterado")
    sys.stdout.write(
        f"{res.caminho}: {estado} ({res.total_tokens} tokens: "
        f"{res.primitivos} primitivos, {res.semanticos} semânticos, {res.tematicos} temáticos)\n"
    )
    return _SAIDA_OK


if __name__ == "__main__":
    sys.exit(main())
