"""Exportador sob demanda do banco novo do tesauro para vault Markdown e JSON (contrato v1)."""
from __future__ import annotations

import json
import os
import re
import sys
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_RAIZ = Path(__file__).resolve().parents[2]
_LIB = _RAIZ / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from cliente_io.recusa import Recusa

from tesauro_novo_conceito import REGRA_TESAURO, analisar_args
from tesauro_novo_db import (
    SAIDA_BLOQUEIO,
    SAIDA_FORMA,
    OpcoesExecucao,
    executar_json,
)

FORMATOS_VALIDOS = frozenset({"vault", "json", "ambos"})
_RE_PROIBIDO_ARQ = re.compile(r'[/\\:*?"<>|]+')
_RE_ESPACOS = re.compile(r"\s+")
_RE_NOTA_LEGADA = re.compile(r"^c[0-9]{5,}-.+\.md$")
_RE_CABECALHO_CODIGO = re.compile(r'^codigo:\s*"c[0-9]{5,}"\s*$')
_RE_WIKILINK = re.compile(r"\[\[([^\]|\\#]+?)(?:(\\?\|)([^\]]*))?\]\]")
_RE_CODIGO = re.compile(r"c[0-9]{5,}")
_SEQ_LEGADO_ONTOLOGIA = ("ontologia", "acervo")
_SEQ_LEGADO_RAG = ("rag", "docs", "ontologia")

_SQL_LER_TODOS_CONCEITOS = """
WITH params AS (
    SELECT convert_from(decode(:'pf_payload', 'base64'), 'UTF8')::jsonb AS p
)
SELECT COALESCE(
    (
        SELECT jsonb_agg(lc.documento ORDER BY lc.codigo)
          FROM params,
               tesauro.ler_conceitos(COALESCE((params.p->>'incluir_rascunho')::boolean, false)) lc
    ),
    '[]'::jsonb
)::text;
"""


def _nome_base_nota(texto: str, codigo: str) -> str:
    limpo = _RE_PROIBIDO_ARQ.sub("-", _RE_ESPACOS.sub(" ", (texto or "").strip())).strip(" .")
    return limpo or codigo


def _construir_mapas_vault(
    conceitos: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, str], dict[str, str]]:
    mapa_nome: dict[str, str] = {}
    bases: dict[str, str] = {}
    contagem: dict[str, int] = defaultdict(int)
    for doc in conceitos:
        cod = str(doc["codigo"])
        ficha = doc.get("ficha") or {}
        nome = str(ficha.get("nome_preferido") or cod)
        base = _nome_base_nota(nome, cod)
        mapa_nome[cod] = nome
        bases[cod] = base
        contagem[base.casefold()] += 1
    mapa_stem = {
        cod: f"{base} ({cod})" if contagem[base.casefold()] > 1 else base
        for cod, base in bases.items()
    }
    return mapa_stem, mapa_nome


def _yaml_valor(valor: Any) -> str:
    if valor is None:
        return "null"
    if isinstance(valor, bool):
        return "true" if valor else "false"
    if isinstance(valor, int):
        return str(valor)
    return json.dumps(str(valor), ensure_ascii=False)


def _anexar_lista_yaml(linhas: list[str], chave: str, itens: Sequence[str]) -> None:
    if itens:
        linhas.append(f"{chave}:")
        for item in itens:
            linhas.append(f"  - {_yaml_valor(item)}")
    else:
        linhas.append(f"{chave}: []")


def _contem_sequencia(partes: tuple[str, ...], alvo: tuple[str, ...]) -> bool:
    tam = len(alvo)
    return any(partes[i : i + tam] == alvo for i in range(max(0, len(partes) - tam + 1)))


def _eh_destino_legado(caminho_bruto: str, resolvido: Path) -> bool:
    texto_bruto = caminho_bruto.replace("\\", "/").lower()
    partes = tuple(p.lower() for p in resolvido.parts)
    if resolvido.name.lower() == "vocabulario.json" or texto_bruto.endswith("/vocabulario.json"):
        return True
    if "ontologia/acervo" in texto_bruto or "rag/docs/ontologia" in texto_bruto:
        return True
    return _contem_sequencia(partes, _SEQ_LEGADO_ONTOLOGIA) or _contem_sequencia(partes, _SEQ_LEGADO_RAG)


def _validar_pasta_saida(saida_bruta: str | None, onde: str) -> Path:
    if not saida_bruta or not saida_bruta.strip():
        raise Recusa(
            saida=SAIDA_FORMA,
            codigo="forma-invalida",
            onde=onde,
            recebido="",
            regra="2026.4392.r10",
            cura="informe a pasta de saída com --saida <pasta>",
            proximo="acervo exportar tesauro --saida <pasta> --formato vault",
        )
    resolvido = Path(saida_bruta.strip()).expanduser().resolve()
    if _eh_destino_legado(saida_bruta, resolvido):
        raise Recusa(
            saida=SAIDA_BLOQUEIO,
            codigo="destino-proibido",
            onde=onde,
            recebido=saida_bruta,
            regra="2026.4392.r10",
            cura="destino aponta para arquivos congelados do exportador legado (ontologia/acervo ou vocabulario.json); escolha outra pasta",
            proximo="acervo exportar tesauro --saida /tmp/vault-tesauro --formato vault",
        )
    if resolvido.exists() and not resolvido.is_dir():
        raise Recusa(
            saida=SAIDA_FORMA,
            codigo="forma-invalida",
            onde=onde,
            recebido=saida_bruta,
            regra=REGRA_TESAURO,
            cura="--saida deve apontar para uma pasta, não para um arquivo",
            proximo="acervo exportar tesauro --saida <pasta>",
        )
    return resolvido


def _escrever_atomico(caminho: Path, conteudo: str) -> None:
    tmp = caminho.with_name(f".{caminho.name}.tmp.{os.getpid()}")
    tmp.write_text(conteudo, encoding="utf-8")
    os.replace(tmp, caminho)


def _eh_nota_exportada(caminho: Path) -> bool:
    if _RE_NOTA_LEGADA.fullmatch(caminho.name):
        return True
    if caminho.suffix != ".md":
        return False
    try:
        with caminho.open(encoding="utf-8") as fh:
            primeira = fh.readline().strip()
            segunda = fh.readline().strip()
    except OSError:
        return False
    return primeira == "---" and bool(_RE_CABECALHO_CODIGO.fullmatch(segunda))


def _wikilink(codigo: str, mapa_stem: Mapping[str, str], mapa_nome: Mapping[str, str]) -> str:
    stem = mapa_stem.get(codigo, codigo)
    nome = mapa_nome.get(codigo, codigo)
    return f"[[{stem}]]" if stem == nome else f"[[{stem}|{nome}]]"


def _resolver_links_do_verbete(
    texto: str,
    mapa_stem: Mapping[str, str],
    mapa_nome: Mapping[str, str],
) -> str:
    """Aponta o link do verbete (código ou nome) à nota do conceito; alvo fora do export vira só o rótulo."""
    stem_por_nome = {nome.casefold(): mapa_stem[cod] for cod, nome in mapa_nome.items() if cod in mapa_stem}

    def _trocar(m: re.Match[str]) -> str:
        alvo, sep, rotulo = m.group(1).strip(), m.group(2) or "|", m.group(3)
        if _RE_CODIGO.fullmatch(alvo):
            stem = mapa_stem.get(alvo)
            padrao = mapa_nome.get(alvo, stem or alvo)
        else:
            stem = stem_por_nome.get(alvo.casefold())
            padrao = alvo
        rot = rotulo if rotulo else padrao
        if stem is None:
            return rot
        return f"[[{stem}]]" if rot == stem else f"[[{stem}{sep}{rot}]]"

    return _RE_WIKILINK.sub(_trocar, texto)


def _renderizar_frontmatter(doc: Mapping[str, Any]) -> list[str]:
    ficha = doc.get("ficha") or {}
    nomes = doc.get("nomes") or []
    papeis = doc.get("papeis") or []
    variantes = [str(n.get("forma")) for n in nomes if n.get("tipo") == "variante" and n.get("forma")]
    papeis_fmt = [
        f"{pp.get('raia') or ''}/{pp.get('papel') or ''}"
        + (f" ({pp['camada']})" if pp.get("camada") else "")
        for pp in papeis
    ]

    linhas = [
        "---",
        f"codigo: {_yaml_valor(doc.get('codigo'))}",
        f"nome_preferido: {_yaml_valor(ficha.get('nome_preferido'))}",
        f"lingua: {_yaml_valor(ficha.get('lingua_preferida') or 'pt')}",
        f"estado: {_yaml_valor(doc.get('estado'))}",
        f"versao: {_yaml_valor(doc.get('versao', 0))}",
        f"comunidade: {_yaml_valor(ficha.get('comunidade'))}",
        f"pergunta_competencia: {_yaml_valor(ficha.get('pergunta_competencia'))}",
        f"familia: {_yaml_valor(ficha.get('familia'))}",
        f"natureza: {_yaml_valor(ficha.get('natureza'))}",
        f"estatuto: {_yaml_valor(ficha.get('estatuto'))}",
    ]
    if ficha.get("nota_historica"):
        linhas.append(f"nota_historica: {_yaml_valor(ficha.get('nota_historica'))}")
    _anexar_lista_yaml(linhas, "papeis", papeis_fmt)
    _anexar_lista_yaml(linhas, "variantes", variantes)
    if variantes:
        _anexar_lista_yaml(linhas, "aliases", variantes)
    linhas.append("---")
    return linhas


def _renderizar_relacoes(
    doc: Mapping[str, Any],
    mapa_stem: Mapping[str, str],
    mapa_nome: Mapping[str, str],
) -> list[str]:
    linhas: list[str] = []
    pais_dir = [p for p in (doc.get("pais") or []) if p.get("profundidade") == 1]
    if pais_dir:
        linhas.extend(["", "## Pais", ""])
        for p in pais_dir:
            linhas.append(f"- {_wikilink(str(p['codigo']), mapa_stem, mapa_nome)}")

    filhos_dir = [f for f in (doc.get("filhos") or []) if f.get("profundidade") == 1]
    if filhos_dir:
        linhas.extend(["", "## Filhos", ""])
        for f in filhos_dir:
            linhas.append(f"- {_wikilink(str(f['codigo']), mapa_stem, mapa_nome)}")

    laterais = doc.get("laterais") or []
    if laterais:
        linhas.extend(["", "## Ligações laterais", ""])
        for lat in laterais:
            alvo = _wikilink(str(lat["codigo"]), mapa_stem, mapa_nome)
            tipo = lat.get("tipo") or ""
            direcao = lat.get("direcao") or ""
            frase = lat.get("frase") or ""
            linhas.append(f"- **{tipo}** ({direcao}) → {alvo}: {frase}")

    disjuntas = doc.get("disjuntas") or []
    if disjuntas:
        linhas.extend(["", "## Disjuntas", ""])
        for dj in disjuntas:
            alvo = _wikilink(str(dj["codigo"]), mapa_stem, mapa_nome)
            frase = dj.get("frase") or ""
            linhas.append(f"- {alvo}: {frase}")
    return linhas


def _renderizar_lastro_e_garantias(doc: Mapping[str, Any]) -> list[str]:
    linhas: list[str] = []
    lastros = doc.get("lastro") or []
    if lastros:
        linhas.extend(["", "## Lastro", ""])
        for las in lastros:
            origem = " (origem)" if las.get("eh_origem") else ""
            secao = f" · seção {las['secao']}" if las.get("secao") else ""
            linhas.append(f"- `{las.get('obra')}` · {las.get('tipo')}{origem}{secao}: {las.get('frase')}")

    garantias = doc.get("garantias") or []
    if garantias:
        linhas.extend(["", "## Garantias", ""])
        for gar in garantias:
            ref = gar.get("obra") or gar.get("endereco") or gar.get("evento") or ""
            suf = f" (`{ref}`)" if ref else ""
            linhas.append(f"- **{gar.get('garantia')}**{suf}: {gar.get('texto')}")
    return linhas


def _renderizar_nota_conceito(
    doc: Mapping[str, Any],
    mapa_stem: Mapping[str, str],
    mapa_nome: Mapping[str, str],
) -> str:
    linhas = _renderizar_frontmatter(doc)
    verbete = doc.get("verbete") or {}
    abertura = (verbete.get("abertura") or "").strip()
    if abertura:
        linhas.extend(["", _resolver_links_do_verbete(abertura, mapa_stem, mapa_nome)])
    for sec in verbete.get("secoes") or []:
        titulo = (sec.get("titulo") or "").strip()
        corpo = (sec.get("corpo") or "").strip()
        if titulo and corpo:
            linhas.extend(["", f"## {titulo}", "", _resolver_links_do_verbete(corpo, mapa_stem, mapa_nome)])
    linhas.extend(_renderizar_relacoes(doc, mapa_stem, mapa_nome))
    linhas.extend(_renderizar_lastro_e_garantias(doc))
    return "\n".join(linhas).rstrip() + "\n"


def _renderizar_indice(
    conceitos: Sequence[Mapping[str, Any]],
    mapa_stem: Mapping[str, str],
    mapa_nome: Mapping[str, str],
) -> str:
    por_raia: dict[str, dict[tuple[int, str], list[str]]] = {
        "saber": defaultdict(list),
        "pratica": defaultdict(list),
    }
    sem_papel: list[str] = []

    for doc in conceitos:
        cod = str(doc["codigo"])
        papeis = doc.get("papeis") or []
        if not papeis:
            sem_papel.append(cod)
            continue
        for pp in papeis:
            raia = str(pp.get("raia") or "")
            papel = str(pp.get("papel") or "")
            degrau = int(pp.get("degrau") or 0)
            if raia in por_raia:
                por_raia[raia][(degrau, papel)].append(cod)

    linhas = ["# Índice do tesauro", ""]
    for raia, titulo in (("saber", "Raia do saber"), ("pratica", "Raia da prática")):
        linhas.append(f"## {titulo}")
        linhas.append("")
        grupos = por_raia[raia]
        if not grupos:
            linhas.append("*(nenhum conceito com papel nesta raia)*")
            linhas.append("")
            continue
        for (_, papel), cods in sorted(grupos.items()):
            linhas.append(f"### {papel}")
            linhas.append("")
            for cod in sorted(set(cods), key=lambda c: (mapa_nome.get(c, c).casefold(), c)):
                linhas.append(f"- {_wikilink(cod, mapa_stem, mapa_nome)}")
            linhas.append("")

    if sem_papel:
        linhas.append("## Demais conceitos")
        linhas.append("")
        for cod in sorted(set(sem_papel), key=lambda c: (mapa_nome.get(c, c).casefold(), c)):
            linhas.append(f"- {_wikilink(cod, mapa_stem, mapa_nome)}")
        linhas.append("")

    return "\n".join(linhas).rstrip() + "\n"


def _gravar_vault(
    pasta: Path,
    conceitos: Sequence[Mapping[str, Any]],
) -> tuple[int, int]:
    mapa_stem, mapa_nome = _construir_mapas_vault(conceitos)

    arquivos_gerados: set[str] = set()
    for doc in conceitos:
        cod = str(doc["codigo"])
        nome_arq = f"{mapa_stem[cod]}.md"
        arquivos_gerados.add(nome_arq)
        conteudo = _renderizar_nota_conceito(doc, mapa_stem, mapa_nome)
        _escrever_atomico(pasta / nome_arq, conteudo)

    _escrever_atomico(pasta / "_indice.md", _renderizar_indice(conceitos, mapa_stem, mapa_nome))

    removidos = 0
    for existente in pasta.iterdir():
        if (
            existente.is_file()
            and existente.name != "_indice.md"
            and existente.name not in arquivos_gerados
            and _eh_nota_exportada(existente)
        ):
            existente.unlink()
            removidos += 1
    return len(arquivos_gerados), removidos


def executar_exportacao(
    args: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Exporta conceitos do banco novo para vault Markdown e/ou JSON numa pasta declarada."""
    onde = "acervo exportar tesauro"
    fl = analisar_args(args, flags_bool=frozenset({"--incluir-rascunho", "--json"}), onde=onde)
    formato = (fl.valores.get("--formato") or "vault").strip().lower()
    if formato not in FORMATOS_VALIDOS:
        raise Recusa(
            saida=SAIDA_FORMA,
            codigo="forma-invalida",
            onde=onde,
            recebido=formato,
            regra=REGRA_TESAURO,
            cura=f"--formato inválido; use um de: {', '.join(sorted(FORMATOS_VALIDOS))}",
            proximo="acervo exportar tesauro --saida <pasta> --formato vault",
        )
    pasta = _validar_pasta_saida(fl.valores.get("--saida"), onde)
    incluir_rascunho = "--incluir-rascunho" in fl.booleanos

    conceitos = executar_json(
        "acervo",
        _SQL_LER_TODOS_CONCEITOS,
        {"incluir_rascunho": incluir_rascunho},
        opcoes=OpcoesExecucao(escrita=False, onde=onde, recebido=str(pasta)),
        env=env,
    )
    lista_conceitos = list(conceitos or [])
    pasta.mkdir(parents=True, exist_ok=True)

    notas_gravadas = 0
    notas_removidas = 0
    arquivo_json: str | None = None

    if formato in {"vault", "ambos"}:
        notas_gravadas, notas_removidas = _gravar_vault(pasta, lista_conceitos)

    if formato in {"json", "ambos"}:
        destino_json = pasta / "tesauro.json"
        payload_json = {
            "versao_contrato": 1,
            "incluir_rascunho": incluir_rascunho,
            "total": len(lista_conceitos),
            "conceitos": lista_conceitos,
        }
        _escrever_atomico(destino_json, json.dumps(payload_json, ensure_ascii=False, indent=2) + "\n")
        arquivo_json = str(destino_json)

    return {
        "saida": str(pasta),
        "formato": formato,
        "incluir_rascunho": incluir_rascunho,
        "total_conceitos": len(lista_conceitos),
        "notas_gravadas": notas_gravadas,
        "notas_removidas": notas_removidas,
        "indice": str(pasta / "_indice.md") if formato in {"vault", "ambos"} else None,
        "arquivo_json": arquivo_json,
    }
