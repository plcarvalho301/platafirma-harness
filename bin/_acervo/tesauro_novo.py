"""Roteador único da partição `tesauro` no verbo `acervo` (story #4807)."""
from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

_AQUI = Path(__file__).resolve().parent
_RAIZ = _AQUI.parents[1]
_LIB = _RAIZ / "lib"
for _p in (str(_LIB), str(_AQUI)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from cliente_io.recusa import Recusa, escrever_lista

from tesauro_novo_candidato import executar_ato_candidato
from tesauro_novo_conceito import REGRA_TESAURO, executar_ato_conceito
from tesauro_novo_conferencia import executar_conferencia
from tesauro_novo_db import SAIDA_FORMA
from tesauro_novo_exportar import executar_exportacao

ATOS_SUPORTADOS = frozenset(
    {
        "ler",
        "listar",
        "criar",
        "trocar",
        "renomear",
        "escrever",
        "definir",
        "retirar",
        "relacionar",
        "desrelacionar",
        "apagar",
        "admitir",
        "descartar",
        "ingerir",
        "ensaiar",
        "verificar",
        "exportar",
    }
)

_ENTIDADES_CANDIDATO = frozenset({"candidato", "candidatos"})
_ATOS_SO_CANDIDATO = frozenset({"admitir", "descartar", "ingerir"})
_MAX_ACHADOS_TEXTO = 10


def _quer_json(args: Sequence[str]) -> bool:
    return any(tok == "--json" or tok.startswith("--json=") for tok in args)


def _formatar_conceito_linha(doc: Mapping[str, Any]) -> str:
    ficha = doc.get("ficha") or {}
    cod = doc.get("codigo") or ""
    nome = ficha.get("nome_preferido") or "(sem nome)"
    estado = doc.get("estado") or ""
    fam = ficha.get("familia") or "-"
    papeis = ",".join(str(p.get("papel")) for p in (doc.get("papeis") or [])) or "-"
    return f"{cod} · {nome} · {estado} · familia={fam} · papeis={papeis}"


def _formatar_conferencia_texto(rel: Mapping[str, Any]) -> str:
    status = "CONFORME" if rel.get("conforme") else "DIVERGENTE"
    linhas = [
        f"conferência do tesauro: {status} · bloqueantes={rel.get('total_bloqueantes', 0)} · avisos={rel.get('total_avisos', 0)}",
        f"áreas piloto: {', '.join(rel.get('areas_piloto') or [])}",
    ]
    confs = rel.get("conferencias") or {}
    for nome, bloco in confs.items():
        total = int(bloco.get("total", 0))
        sev = bloco.get("severidade", "bloqueante")
        marca = "ok" if total == 0 else f"{total} ({sev})"
        linhas.append(f"  - {nome}: {marca}")
        for achado in (bloco.get("achados") or [])[:_MAX_ACHADOS_TEXTO]:
            linhas.append(f"      * {json.dumps(achado, ensure_ascii=False)}")
        if total > _MAX_ACHADOS_TEXTO:
            linhas.append(f"      … (+{total - _MAX_ACHADOS_TEXTO} achados; use --json para ver todos)")
    return "\n".join(linhas) + "\n"


def _formatar_texto(ato: str, dados: Mapping[str, Any]) -> str:
    if ato == "verificar":
        return _formatar_conferencia_texto(dados)
    if ato == "exportar":
        return (
            f"exportação concluída ({dados.get('formato')}): {dados.get('total_conceitos', 0)} conceito(s) em "
            f"{dados.get('saida')} (gravadas={dados.get('notas_gravadas', 0)}, removidas={dados.get('notas_removidas', 0)})\n"
        )
    if "conceito" in dados and isinstance(dados["conceito"], Mapping):
        pref = "[ensaio] " if dados.get("ensaio") else ""
        ver = dados.get("versao_publicacao")
        saiu = " · saiu_de_ativo=true" if dados.get("saiu_de_ativo") else ""
        return f"{pref}{_formatar_conceito_linha(dados['conceito'])} · v{ver}{saiu}\n"
    if "ficha" in dados and "codigo" in dados:
        return _formatar_conceito_linha(dados) + "\n"
    if "itens" in dados and isinstance(dados["itens"], list):
        itens = dados["itens"]
        if not itens:
            return "(vazio)\n"
        if isinstance(itens[0], Mapping) and "ficha" in itens[0]:
            return "\n".join(_formatar_conceito_linha(it) for it in itens) + "\n"
        return "\n".join(json.dumps(it, ensure_ascii=False) for it in itens) + "\n"
    return json.dumps(dados, ensure_ascii=False, indent=2) + "\n"


def _rotear(
    ato: str,
    resto: Sequence[str],
    env: Mapping[str, str] | None,
) -> tuple[int, dict[str, Any]]:
    if ato == "verificar":
        return executar_conferencia(resto, env=env)
    if ato == "exportar":
        return 0, executar_exportacao(resto, env=env)
    if ato in _ATOS_SO_CANDIDATO:
        return 0, executar_ato_candidato(ato, resto, env=env)
    if ato in {"ler", "listar", "criar"} and resto and resto[0].strip().lower() in _ENTIDADES_CANDIDATO:
        return 0, executar_ato_candidato(ato, resto, env=env)
    if ato == "ensaiar" and resto:
        subato = resto[0].strip().lower()
        subresto = resto[1:]
        if subato in _ATOS_SO_CANDIDATO or (
            subato == "criar" and subresto and subresto[0].strip().lower() in _ENTIDADES_CANDIDATO
        ):
            return 0, executar_ato_candidato(subato, subresto, ensaio=True, env=env)
    return 0, executar_ato_conceito(ato, resto, env=env)


def executar(
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    saida: TextIO | None = None,
    erro: TextIO | None = None,
) -> int:
    """Ponto de entrada da partição `tesauro` no verbo `acervo`."""
    out = sys.stdout if saida is None else saida
    err = sys.stderr if erro is None else erro
    if not argv:
        rec = Recusa(
            saida=SAIDA_FORMA,
            codigo="forma-invalida",
            onde="acervo tesauro",
            recebido="",
            regra=REGRA_TESAURO,
            cura="informe o ato da partição tesauro",
            proximo="acervo --help",
        )
        return escrever_lista([rec], fluxo=err, verbo="acervo")

    ato = argv[0].strip().lower()
    resto = list(argv[1:])
    if ato not in ATOS_SUPORTADOS:
        rec = Recusa(
            saida=SAIDA_FORMA,
            codigo="forma-invalida",
            onde=f"acervo {ato} tesauro",
            recebido=ato,
            regra=REGRA_TESAURO,
            cura=f"ato '{ato}' não suportado na partição tesauro; válidos: {', '.join(sorted(ATOS_SUPORTADOS))}",
            proximo="acervo --help",
        )
        return escrever_lista([rec], fluxo=err, verbo="acervo", ato=ato)

    try:
        codigo_saida, dados = _rotear(ato, resto, env)
    except Recusa as rec:
        return escrever_lista([rec], fluxo=err, verbo="acervo", ato=ato)

    if _quer_json(resto):
        out.write(json.dumps(dados, ensure_ascii=False, indent=2) + "\n")
    else:
        out.write(_formatar_texto(ato, dados))
    out.flush()
    return codigo_saida


if __name__ == "__main__":
    sys.exit(executar(sys.argv[1:]))
