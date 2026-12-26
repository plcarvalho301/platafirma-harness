#!/usr/bin/env python3
# capacidade: metrica
# dono: ia
"""abertura — tokens do pacote de abertura, por cadeira e por peça.

Miolo de `metrica abertura`. MODULO IMPORTAVEL: `bin/metrica` importa `main` daqui
e despacha `abertura` para ca antes do argparse comum, porque os args (`<cadeira>`,
`--tudo`, `--json`, `--chapeu <s>`) nao sao os de `metrica` (`<dia>`).

Mede o pacote real servido por `lib/abertura` sobre `instancias/` da casa nova
(`PF_CASA_RAIZ` ou `PLATAFIRMA_RELEASE/casa`), usando o tokenizador qwen2.5
(`terceiros/tokenizers/qwen2.5.json`, fallback bytes/4 declarado).
Nunca converte erro de leitura ou ausência de casa/cadeiras em zero calado com exit 0.

uso:
  metrica abertura                     todas as cadeiras, uma linha de total cada
  metrica abertura <cadeira>           quebra por peca/arquivo de uma cadeira
  metrica abertura --tudo              quebra por peca de TODAS as cadeiras
  metrica abertura [...] --json        idem, em json
  metrica abertura [...] --chapeu <s>  inclui o chapeu <s> na conta (default: sem chapeu)

A medida e do pacote servido agora, sem historico: data, janela e cadeira desconhecida levantam `RecorteRecusado`,
que `cli.py` devolve como recusa declarada.

exit: 0 ok · 1 erro de leitura · 2 uso · 3 casa/morada indisponivel
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

# miolo mora em bin/_metrica/ -> sobe 2 niveis ate platafirma-harness/
RAIZ = Path(__file__).resolve().parents[2]
LIB_DIR = RAIZ / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from cliente_io.nomes_casa import SecaoDasCadeiras, raiz_casa_padrao, resolver as resolver_nomes  # noqa: E402
from cliente_io.porta_cli import chamar_abertura_json, porta_dir  # noqa: E402
from tokenizador import (
    caminho_tokenizador,
    conta_tokens as _conta_tokens_lib,
    medidor as _medidor_lib,
)

TOKENIZADOR = caminho_tokenizador()

USO = """uso:
  metrica abertura                     todas as cadeiras, uma linha de total cada
  metrica abertura <cadeira>           quebra por peca/arquivo de uma cadeira
  metrica abertura --tudo              quebra por peca de TODAS as cadeiras
  metrica abertura [...] --json        idem, em json
  metrica abertura [...] --chapeu <s>  inclui o chapeu <s> na conta (default: sem chapeu)

exit: 0 ok · 1 erro de leitura · 2 uso · 3 casa/morada indisponivel
"""

CHAMADA = "ops ler telemetria abertura"
OPCOES = ("--tudo", "--resumo", "--json", "--chapeu")
_OPCOES_DE_JANELA = ("--desde", "--ate", "--dia")
_DATA = re.compile(r"\d{4}-\d{2}-\d{2}")


class RecorteRecusado(ValueError):
    """Argumento que o recorte não aceita, com a correção; `opcao` é a que ele não conhece."""

    def __init__(self, oque: str, correcoes: tuple[str, ...] = (), opcao: str = ""):
        super().__init__(oque)
        self.correcoes, self.opcao = correcoes, opcao


def _ler_argumentos(argv: list[str]) -> tuple[str, str | None]:
    """Devolve (cadeira, chapéu) ou levanta `RecorteRecusado`."""
    cadeira, chapeu = "", None
    resto = list(argv)
    while resto:
        tok = resto.pop(0)
        nome = tok.split("=", 1)[0]
        if nome in _OPCOES_DE_JANELA or _DATA.fullmatch(tok):
            raise RecorteRecusado(
                "abertura mede o pacote servido agora e não aceita data nem janela",
                (f"Chame sem data: {CHAMADA} [<cadeira>]",),
            )
        if tok == "--chapeu":
            if not resto or resto[0].startswith("-"):
                raise RecorteRecusado("--chapeu pede o nome do chapéu", (f"{CHAMADA} <cadeira> --chapeu <slug>",))
            chapeu = resto.pop(0)
        elif tok.startswith("-"):
            if tok not in OPCOES:
                raise RecorteRecusado(f"opção desconhecida '{tok}'", opcao=tok)
        elif cadeira:
            raise RecorteRecusado(f"argumento a mais '{tok}'", (f"{CHAMADA} aceita uma cadeira por chamada",))
        else:
            cadeira = tok
    if "--json" in argv and "--resumo" in argv:
        raise RecorteRecusado("--json não combina com --resumo", ("Use um dos dois",))
    return cadeira, chapeu


def medidor():
    """Delega ao tokenizador único da casa (`lib/tokenizador.py`)."""
    return _medidor_lib()


def conta_tokens(texto: str) -> int:
    if not texto:
        return 0
    tokens, _ = _conta_tokens_lib(texto)
    return int(tokens)


def _base_casa() -> Path:
    return raiz_casa_padrao()


def _listar_cadeiras(base: Path) -> tuple[list[str], str | None]:
    pasta_cadeiras = base / "instancias" / "cadeira"
    if not pasta_cadeiras.is_dir():
        return [], f"morada nao publicada: nao existe {pasta_cadeiras}"
    slugs = [arq.stem for arq in sorted(pasta_cadeiras.glob("*.md"))]
    secao = SecaoDasCadeiras.de_pasta(base)
    cadeiras = sorted(secao.cadeiras.keys()) or sorted(slugs)
    if not cadeiras:
        return [], f"morada nao publicada: nenhuma cadeira encontrada em {pasta_cadeiras}"
    return cadeiras, None


def _linhas_do_pacote(saida: dict) -> list[dict]:
    linhas: list[dict] = []
    cad = saida.get("cadeira") or ""
    chapeu = saida.get("chapeu")
    pecas = saida.get("pecas") or {}
    refs_principais = {
        "persona": f"persona:{cad}",
        "cultura": "cultura:da-casa",
        "chapeu": f"chapeu:{chapeu}" if chapeu else "chapeu:",
    }
    for nome in ("persona", "cultura", "chapeu"):
        conteudo = pecas.get(nome)
        if conteudo:
            linhas.append({
                "peca": nome,
                "ref": refs_principais[nome],
                "tokens": conta_tokens(conteudo),
                "frescor": "fresco",
            })
    roteiro = saida.get("roteiro") or {}
    for parte in roteiro.get("partes") or []:
        if not isinstance(parte, dict):
            continue
        conteudo = parte.get("conteudo") or ""
        frescor = parte.get("frescor") or "fresco"
        if not conteudo and frescor != "indisponivel":
            continue
        linhas.append({
            "peca": parte.get("parte") or "roteiro",
            "ref": parte.get("ref") or "—",
            "tokens": conta_tokens(conteudo),
            "frescor": frescor,
        })
    rotinas_txt = ((saida.get("rotinas") or {}).get("conteudo")) or ""
    if rotinas_txt:
        linhas.append({
            "peca": "rotinas",
            "ref": "rotinas",
            "tokens": conta_tokens(rotinas_txt),
            "frescor": "fresco",
        })
    pauta_txt = ((saida.get("pauta") or {}).get("conteudo")) or ""
    if pauta_txt:
        linhas.append({
            "peca": "pauta",
            "ref": "pauta",
            "tokens": conta_tokens(pauta_txt),
            "frescor": "fresco",
        })
    return linhas


def _montar_pacote_estatico_local(
    raiz: Path, cadeira: str, chapeu: str | None
) -> tuple[dict[str, object], int]:
    """Mede diretamente os arquivos estáticos de `instancias/` quando a suíte roda isolada sem `current/porta`."""
    secao = SecaoDasCadeiras.de_pasta(raiz)
    cad_slug = cadeira
    chapeu_slug = chapeu
    if secao.cadeiras:
        res = resolver_nomes(cadeira, chapeu, secao=secao)
        if res.ok and res.cadeira:
            cad_slug = res.cadeira
            chapeu_slug = res.chapeu
        elif not (raiz / "instancias" / "cadeira" / f"{cadeira}.md").is_file():
            return {"ok": False, "codigo": "cadeira-ausente", "erro": res.erro or f"cadeira ausente para '{cadeira}'"}, 2

    arq_cadeira = raiz / "instancias" / "cadeira" / f"{cad_slug}.md"
    arq_persona = raiz / "instancias" / "persona" / f"{cad_slug}.md"
    if not arq_cadeira.is_file() and not arq_persona.is_file():
        return {"ok": False, "codigo": "cadeira-ausente", "erro": f"cadeira ausente: {arq_cadeira}"}, 2
    arq_cultura = raiz / "instancias" / "cultura" / "da-casa.md"
    if not arq_cultura.is_file():
        return {"ok": False, "codigo": "cultura-ausente", "erro": f"cultura 'da-casa' ausente: {arq_cultura}"}, 2

    pecas: dict[str, str] = {
        "cultura": arq_cultura.read_text(encoding="utf-8"),
    }
    try:
        pecas["persona"] = arq_persona.read_text(encoding="utf-8")
    except FileNotFoundError:
        pass

    return {
        "ok": True,
        "cadeira": cad_slug,
        "chapeu": chapeu_slug,
        "pecas": pecas,
        "roteiro": {"partes": []},
        "rotinas": {"conteudo": ""},
        "pauta": {"conteudo": "lousa: 0 guardados\ncaixa: 0 cartas"},
    }, 0


def conta_cadeira(cadeira: str, chapeu: str | None = None, base: Path | None = None) -> tuple[dict, list[dict]]:
    """Devolve (envelope_total, linhas_por_peca) para uma cadeira, via lib/abertura sobre instancias/."""
    raiz = base or _base_casa()
    cadeiras_validas, erro_morada = _listar_cadeiras(raiz)
    if erro_morada is not None:
        return {
            "erro": erro_morada,
            "dependencia_ausente": True,
            "cadeiras_validas": [],
        }, []

    entrada: dict[str, object] = {
        "cadeira": cadeira,
        "casa_raiz": str(raiz),
        "sem_valkey": True,
    }
    if chapeu:
        entrada["chapeu"] = chapeu

    if not os.environ.get("PF_PORTA_DIR") and not (porta_dir() / "lib" / "abertura").is_dir():
        saida, rc = _montar_pacote_estatico_local(raiz, cadeira, chapeu)
    else:
        saida, rc = chamar_abertura_json("abrir", entrada, env_extra={"PF_CASA_RAIZ": str(raiz)})
    if rc != 0 or not saida.get("ok"):
        codigo = str(saida.get("codigo") or "")
        dep_ausente = rc == 3 or codigo in {
            "porta-indisponivel",
            "cultura-ausente",
            "tabela-harnesses-invalida",
            "registro-verbos-invalido",
        }
        msg = str(saida.get("erro") or f"falha ao montar abertura de '{cadeira}'")
        if codigo == "persona-ausente" and "desconhecida" not in msg.lower():
            msg = f"cadeira desconhecida '{cadeira}': {msg}"
        return {
            "erro": msg,
            "codigo": codigo or "abertura-falhou",
            "dependencia_ausente": dep_ausente,
            "cadeiras_validas": cadeiras_validas,
        }, []

    linhas = _linhas_do_pacote(saida)
    total = {
        "cadeira": saida["cadeira"],
        "pecas": len(linhas),
        "tokens": sum(int(item["tokens"]) for item in linhas),
        "indisponiveis": sum(1 for item in linhas if item["frescor"] == "indisponivel"),
    }
    return total, linhas


def main(argv: list[str]) -> int:
    """`argv` e so o que vem DEPOIS de `abertura` — sem nome de programa nem ato."""
    if any(a in ("--ajuda", "--help", "-h", "ajuda") for a in argv):
        print(USO)
        return 0
    quer_json = "--json" in argv
    quer_tudo = "--tudo" in argv
    cadeira, chapeu = _ler_argumentos(argv)

    _, metodo = medidor()
    raiz = _base_casa()

    # uma cadeira, quebra por peca
    if cadeira:
        total, linhas = conta_cadeira(cadeira, chapeu, base=raiz)
        if "erro" in total:
            validas = total.get("cadeiras_validas", [])
            if not total.get("dependencia_ausente") and cadeira not in validas:
                raise RecorteRecusado(f"cadeira desconhecida '{cadeira}'",
                                      (f"As cadeiras são {', '.join(validas)}",))
            exit_code = 3 if total.get("dependencia_ausente") else 1
            saida = {"erro": total["erro"], "cadeiras_validas": validas}
            if quer_json:
                print(json.dumps(saida, ensure_ascii=False, indent=2))
            else:
                print(total["erro"], file=sys.stderr)
                if total.get("cadeiras_validas"):
                    print("validas: " + ", ".join(total["cadeiras_validas"]), file=sys.stderr)
            return exit_code
        if quer_json:
            print(json.dumps({"metodo_tokens": metodo, "total": total, "pecas": linhas},
                             ensure_ascii=False, indent=2))
            return 0
        print(f"# {total['cadeira']} — {total['tokens']} tokens em {total['pecas']} pecas"
              f"  ({metodo})")
        larg = max((len(l["peca"] or "") for l in linhas), default=4)
        for item in sorted(linhas, key=lambda x: -x["tokens"]):
            flag = "  ⚠ indisponivel" if item["frescor"] == "indisponivel" else ""
            print(f"  {item['tokens']:>6}  {(item['peca'] or ''):<{larg}}  {item['ref']}{flag}")
        return 0

    # todas as cadeiras
    cadeiras, erro_morada = _listar_cadeiras(raiz)
    if erro_morada is not None:
        saida = {"erro": erro_morada, "cadeiras_validas": []}
        if quer_json:
            print(json.dumps(saida, ensure_ascii=False, indent=2))
        else:
            print(erro_morada, file=sys.stderr)
        return 3

    resumo: list[tuple[dict, list[dict]]] = []
    erros: list[dict] = []
    for c in cadeiras:
        total, linhas = conta_cadeira(c, chapeu, base=raiz)
        if "erro" in total:
            erros.append({
                "cadeira": c,
                "erro": total["erro"],
                "dependencia_ausente": bool(total.get("dependencia_ausente")),
            })
            continue
        resumo.append((total, linhas))

    if erros:
        exit_code = 3 if any(e["dependencia_ausente"] for e in erros) else 1
        msg = f"falha ao medir abertura de {len(erros)}/{len(cadeiras)} cadeira(s)"
        if quer_json:
            out = {
                "erro": msg,
                "erros": [{"cadeira": e["cadeira"], "erro": e["erro"]} for e in erros],
                "metodo_tokens": metodo,
                "cadeiras": [
                    {"total": t, "pecas": (ll if quer_tudo else None)}
                    for t, ll in resumo
                ],
            }
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(msg, file=sys.stderr)
            for e in erros:
                print(f"  {e['cadeira']}: {e['erro']}", file=sys.stderr)
        return exit_code

    if quer_json:
        out = {
            "metodo_tokens": metodo,
            "cadeiras": [
                {"total": t, "pecas": (ll if quer_tudo else None)}
                for t, ll in resumo
            ],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    print(f"# abertura — tokens por cadeira  ({metodo})")
    larg = max((len(t["cadeira"]) for t, _ in resumo), default=6)
    for t, linhas in sorted(resumo, key=lambda x: -x[0]["tokens"]):
        ind = f"  ({t['indisponiveis']} indisp.)" if t["indisponiveis"] else ""
        print(f"  {t['tokens']:>6}  {t['cadeira']:<{larg}}  {t['pecas']} pecas{ind}")
        if quer_tudo:
            for item in sorted(linhas, key=lambda x: -x["tokens"]):
                flag = "  ⚠" if item["frescor"] == "indisponivel" else ""
                print(f"           {item['tokens']:>6}  {item['peca']}{flag}")
    total_geral = sum(t["tokens"] for t, _ in resumo)
    print(f"  {'-' * 6}")
    print(f"  {total_geral:>6}  TOTAL ({len(resumo)} cadeiras)")
    return 0
