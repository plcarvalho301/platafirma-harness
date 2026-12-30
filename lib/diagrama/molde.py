"""Montador de envelope de diagramas a partir da exportação vigente da Taipa (#5052).

Consome o envelope exportado por `platafirma-ui@src/base/exportar-diagrama.mjs`
(bloco `:root`, folha comum da gramática e script de setas) e envolve o corpo
enxuto da figura em HTML completo para conferência visual ou prévia, mantendo
compatibilidade com HTML completo já montado. Do mesmo envelope sai `modelo.drawio`,
o arquivo de que a cadeira parte para criar um diagrama no draw.io.
"""
from __future__ import annotations

import argparse
import html as html_mod
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SAIDA_OK = 0
_SAIDA_ERRO = 1
_SAIDA_USO = 2
_SAIDA_DEPENDENCIA = 3

_PRAZO_NODE_S = 30

_RE_PROLOG_XML = re.compile(r"<\?xml\b[\s\S]*?\?>", re.IGNORECASE)
_RE_COMENTARIO = re.compile(r"<!--[\s\S]*?-->")
_RE_INICIO_HTML = re.compile(r"(?:<!doctype\s+html(?:\s|>|$)|<html(?=[\s/>]|$))", re.IGNORECASE)
_RE_STYLE_BLOCO = re.compile(r"<style\b[^>]*>[\s\S]*?</style\s*>", re.IGNORECASE)
_RE_TITULO_H1 = re.compile(r"<h1\b[^>]*>([\s\S]*?)</h1\s*>", re.IGNORECASE)
_RE_TAGS = re.compile(r"<[^>]+>")
_RE_BLOCO_ROOT = re.compile(r":root\s*\{[^}]*\}", flags=re.DOTALL)
_RE_VERSAO_NO_ARQUIVO = re.compile(r' modelo="[^"]*"')
_RE_ERRO_DO_NODE = re.compile(r"^\w*Error\b.*", re.MULTILINE)


class ErroMolde(Exception):
    """Falha esperada na carga do envelope ou na montagem do diagrama, com código de saída."""

    def __init__(self, codigo: int, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo = codigo


@dataclass(frozen=True, slots=True)
class ResultadoMolde:
    """Resumo da conferência dos modelos da skill; `alterado` diz se `modelo.drawio` diferia da Taipa."""

    caminho: Path
    arquivo_inicial: Path
    total_tokens: int
    primitivos: int
    semanticos: int
    tematicos: int
    alterado: bool


def caminho_molde_padrao() -> Path:
    """Caminho padrão de skills/diagrama/modelo.html na árvore do harness."""
    return Path(__file__).resolve().parents[2] / "skills" / "diagrama" / "modelo.html"


def _inicio_documento(texto: str) -> int:
    n = len(texto)
    pos = 0
    while pos < n and texto[pos] == "\ufeff":
        pos += 1
    while pos < n:
        while pos < n and texto[pos].isspace():
            pos += 1
        m = _RE_PROLOG_XML.match(texto, pos) or _RE_COMENTARIO.match(texto, pos)
        if not m:
            break
        pos = m.end()
    return pos


def eh_html_completo(texto: str) -> bool:
    """Verdadeiro quando `texto` começa por `<!doctype html` ou `<html`."""
    if not isinstance(texto, str):
        return False
    pos = _inicio_documento(texto)
    return pos < len(texto) and bool(_RE_INICIO_HTML.match(texto, pos))


def _localizar_raiz_taipa(raiz_taipa: Path | None) -> Path:
    if raiz_taipa is not None:
        alvo = raiz_taipa / "src" / "base" / "exportar-diagrama.mjs"
        if alvo.is_file():
            return raiz_taipa
        raise ErroMolde(
            _SAIDA_DEPENDENCIA,
            f"exportar-diagrama.mjs ausente em {alvo}; promova platafirma-ui ou informe --raiz-taipa",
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
        if (cand / "src" / "base" / "exportar-diagrama.mjs").is_file():
            return cand
    raise ErroMolde(
        _SAIDA_DEPENDENCIA,
        "envelope de diagramas ausente na release servida de platafirma-ui "
        "(src/base/exportar-diagrama.mjs não encontrado em PF_RELEASE_RAIZ nem /opt/platafirma)",
    )


def _validar_envelope(dados: Any, origem: str) -> dict[str, Any]:
    if not isinstance(dados, dict):
        raise ErroMolde(_SAIDA_DEPENDENCIA, f"envelope de diagramas inválido em {origem}")
    root_css = dados.get("root_css")
    css_comum = dados.get("css_comum")
    script_setas = dados.get("script_setas")
    if not all(isinstance(v, str) and v.strip() for v in (root_css, css_comum, script_setas)):
        raise ErroMolde(
            _SAIDA_DEPENDENCIA,
            f"envelope de diagramas incompleto em {origem} (esperados root_css, css_comum e script_setas)",
        )
    return dados


def carregar_envelope_taipa(
    *,
    raiz_taipa: str | Path | None = None,
    caminho_envelope: str | Path | None = None,
) -> dict[str, Any]:
    """Carrega o envelope vigente de diagramas da Taipa (arquivo JSON ou execução do exportador)."""
    if caminho_envelope is not None:
        arq = Path(caminho_envelope)
        try:
            bruto = arq.read_text(encoding="utf-8")
        except OSError as err:
            raise ErroMolde(
                _SAIDA_DEPENDENCIA,
                f"arquivo de envelope de diagramas ilegível em {arq}: {err}",
            ) from err
        try:
            dados = json.loads(bruto)
        except json.JSONDecodeError as err:
            raise ErroMolde(
                _SAIDA_DEPENDENCIA,
                f"JSON inválido no envelope de diagramas em {arq}:{err.lineno}: {err.msg}",
            ) from err
        return _validar_envelope(dados, str(arq))

    raiz = _localizar_raiz_taipa(Path(raiz_taipa) if raiz_taipa is not None else None).resolve()
    artefato_dist = raiz / "dist" / "pf-ui.diagrama.json"
    if artefato_dist.is_file():
        return carregar_envelope_taipa(caminho_envelope=artefato_dist)

    script_mod = (raiz / "src" / "base" / "exportar-diagrama.mjs").resolve()
    node_bin = shutil.which("node")
    if not node_bin:
        raise ErroMolde(
            _SAIDA_DEPENDENCIA,
            "binário node não encontrado no PATH; instale node ou informe --envelope <arquivo>",
        )

    try:
        proc = subprocess.run(
            [node_bin, str(script_mod), "--raiz", str(raiz)],
            capture_output=True,
            text=True,
            timeout=_PRAZO_NODE_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as err:
        raise ErroMolde(
            _SAIDA_DEPENDENCIA,
            f"falha ao executar exportar-diagrama.mjs em {raiz}: {err}",
        ) from err

    if proc.returncode != _SAIDA_OK:
        # O Node mostra o arquivo e o trecho antes do erro, e a recusa corta o texto longo.
        erro_do_node = _RE_ERRO_DO_NODE.search(proc.stderr)
        detalhe = erro_do_node[0] if erro_do_node else (proc.stderr or proc.stdout).strip()
        detalhe = detalhe or f"saída {proc.returncode}"
        raise ErroMolde(
            _SAIDA_DEPENDENCIA,
            f"exportar-diagrama.mjs falhou em {raiz}: {detalhe}",
        )

    try:
        dados = json.loads(proc.stdout)
    except json.JSONDecodeError as err:
        raise ErroMolde(
            _SAIDA_DEPENDENCIA,
            f"saída inválida de exportar-diagrama.mjs em {raiz}: {err.msg}",
        ) from err
    return _validar_envelope(dados, str(script_mod))


def _extrair_titulo_do_corpo(corpo: str) -> str:
    m = _RE_TITULO_H1.search(corpo)
    if not m:
        return "Figura"
    limpo = re.sub(r"\s+", " ", html_mod.unescape(_RE_TAGS.sub(" ", m.group(1)))).strip()
    return limpo or "Figura"


def montar_html_com_envelope(
    corpo: str,
    *,
    titulo: str | None = None,
    envelope: dict[str, Any] | None = None,
    raiz_taipa: str | Path | None = None,
    caminho_envelope: str | Path | None = None,
) -> str:
    """Combina o envelope vigente da Taipa com o corpo enxuto da figura.

    Quando `corpo` já é um documento HTML completo (`<!doctype html` ou `<html`),
    devolve-o intacto para manter compatibilidade durante a transição.
    """
    if eh_html_completo(corpo):
        return corpo

    env = (
        _validar_envelope(envelope, "envelope em memória")
        if envelope is not None
        else carregar_envelope_taipa(raiz_taipa=raiz_taipa, caminho_envelope=caminho_envelope)
    )
    root_css = env["root_css"].strip()
    css_comum = env["css_comum"].strip()
    script_setas = env["script_setas"].strip()

    estilos_proprios: list[str] = []

    def _coletar(match: re.Match[str]) -> str:
        estilos_proprios.append(match.group(0))
        return ""

    corpo_sem_style = _RE_STYLE_BLOCO.sub(_coletar, corpo).strip()
    titulo_final = (titulo or "").strip() or _extrair_titulo_do_corpo(corpo_sem_style)
    titulo_seguro = html_mod.escape(titulo_final)
    ja_tem_script_setas = (
        "dataset.desenhado" in corpo_sem_style
        or "getElementById('setas')" in corpo_sem_style
        or 'getElementById("setas")' in corpo_sem_style
    )

    partes_head = [
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{titulo_seguro}</title>",
        f"<style>\n{root_css}\n\n{css_comum}\n</style>",
    ]
    if estilos_proprios:
        partes_head.append("\n".join(estilos_proprios))
    cabeca = "\n".join(partes_head)
    bloco_script = f"\n<script>\n{script_setas}\n</script>" if not ja_tem_script_setas else ""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="pt-BR">\n'
        "<head>\n"
        f"{cabeca}\n"
        "</head>\n"
        "<body>\n"
        f"{corpo_sem_style}"
        f"{bloco_script}\n"
        "</body>\n"
        "</html>\n"
    )


def _regravar_arquivo_inicial(envelope: dict[str, Any], alvo: Path, *, checar: bool) -> bool:
    """Iguala `alvo` ao arquivo inicial da Taipa e devolve se ele diferia; com `checar`, nada grava.

    A versão da Taipa fica anotada no arquivo e não conta como diferença, porque muda também
    quando o modelo visual continua o mesmo.
    """
    texto, versao = envelope.get("arquivo_inicial_drawio"), envelope.get("versao_taipa")
    if not (isinstance(texto, str) and texto.startswith("<mxfile ") and isinstance(versao, str)):
        raise ErroMolde(
            _SAIDA_DEPENDENCIA,
            "o envelope da Taipa não traz o arquivo inicial do draw.io; promova platafirma-ui",
        )
    try:
        atual = alvo.read_text(encoding="utf-8") if alvo.is_file() else ""
        if _RE_VERSAO_NO_ARQUIVO.sub("", atual, count=1) == texto:
            return False
        if not checar:
            anotado = texto.replace("<mxfile ", f'<mxfile modelo="taipa-{versao}" ', 1)
            alvo.write_text(anotado, encoding="utf-8")
    except OSError as err:
        raise ErroMolde(_SAIDA_ERRO, f"arquivo inicial inacessível em {alvo}: {err}") from err
    return True


def atualizar_molde(
    *,
    caminho_envelope: str | Path | None = None,
    raiz_taipa: str | Path | None = None,
    caminho_molde: str | Path | None = None,
    checar: bool = False,
) -> ResultadoMolde:
    """Confere `modelo.html` contra o envelope da Taipa e regrava `modelo.drawio`, na mesma pasta.

    Com `checar`, só diz se o arquivo do draw.io está igual ao da Taipa, sem gravar.
    """
    alvo = Path(caminho_molde) if caminho_molde is not None else caminho_molde_padrao()
    try:
        corpo = alvo.read_text(encoding="utf-8")
    except OSError as err:
        raise ErroMolde(_SAIDA_ERRO, f"molde ilegível em {alvo}: {err}") from err

    if _RE_BLOCO_ROOT.search(corpo):
        raise ErroMolde(
            _SAIDA_ERRO,
            f"o modelo {alvo} ainda contém bloco :root congelado; remova-o e mantenha apenas o corpo enxuto",
        )

    envelope = carregar_envelope_taipa(raiz_taipa=raiz_taipa, caminho_envelope=caminho_envelope)
    montar_html_com_envelope(corpo, envelope=envelope)
    tokens_info = envelope.get("tokens") if isinstance(envelope.get("tokens"), dict) else {}
    n_prim = len(tokens_info.get("primitivos") or ())
    n_sem = len(tokens_info.get("semanticos") or ())
    n_tem = len(tokens_info.get("tematicos") or ())
    total = int(envelope.get("total_tokens") or (n_prim + n_sem + n_tem))
    inicial = alvo.with_name("modelo.drawio")
    diferia = _regravar_arquivo_inicial(envelope, inicial, checar=checar)
    return ResultadoMolde(
        caminho=alvo,
        arquivo_inicial=inicial,
        total_tokens=total,
        primitivos=n_prim,
        semanticos=n_sem,
        tematicos=n_tem,
        alterado=diferia,
    )


def _construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="diagrama molde",
        description="Monta HTML completo a partir de corpo enxuto usando o envelope vigente da Taipa.",
    )
    parser.add_argument("--envelope", dest="envelope", default=None, help="caminho de pf-ui.diagrama.json")
    parser.add_argument("--raiz-taipa", dest="raiz_taipa", default=None, help="diretório da árvore da Taipa")
    parser.add_argument("--molde", dest="molde", default=None, help="caminho de modelo.html a conferir")
    parser.add_argument("--montar", action="store_true", help="lê corpo enxuto do stdin e grava HTML no stdout")
    parser.add_argument("--titulo", default=None, help="título usado no <title> ao montar")
    parser.add_argument("--checar", action="store_true", help="diz se os modelos estão iguais aos da Taipa, sem gravar")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada CLI do montador de envelope."""
    parser = _construir_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as err:
        return err.code if isinstance(err.code, int) else _SAIDA_USO

    try:
        if args.montar:
            corpo = sys.stdin.read()
            if not corpo.strip():
                raise ErroMolde(_SAIDA_USO, "envie o corpo enxuto da figura pela entrada padrão")
            html_final = montar_html_com_envelope(
                corpo,
                titulo=args.titulo,
                raiz_taipa=args.raiz_taipa,
                caminho_envelope=args.envelope,
            )
            sys.stdout.write(html_final)
            return _SAIDA_OK

        res = atualizar_molde(
            caminho_envelope=args.envelope,
            raiz_taipa=args.raiz_taipa,
            caminho_molde=args.molde,
            checar=args.checar,
        )
    except ErroMolde as err:
        sys.stderr.write(f"diagrama molde: erro: {err}\n")
        return err.codigo

    sys.stdout.write(
        f"{res.caminho}: conforme ({res.total_tokens} tokens no envelope da Taipa: "
        f"{res.primitivos} primitivos, {res.semanticos} semânticos, {res.tematicos} temáticos)\n"
    )
    if not res.alterado:
        estado = "igual ao da Taipa"
    elif args.checar:
        estado = "diferente do da Taipa; rode sem --checar para regravar"
    else:
        estado = "regravado a partir da Taipa"
    sys.stdout.write(f"{res.arquivo_inicial}: {estado}\n")
    return _SAIDA_ERRO if res.alterado and args.checar else _SAIDA_OK


if __name__ == "__main__":
    sys.exit(main())
