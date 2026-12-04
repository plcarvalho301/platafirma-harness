"""Conferência de conduta (`conferir conduta`, card #4641, regra 2026.4596.r6).

Confere no fichário (via Olaria HTTP) e na árvore publicada da casa:
- se todas as chaves de gancho citadas em `cultura:da-casa` (`gatilho:*`,
  `parada:*`, `procedimento:*`, `missao:*`, `processo:*`) existem no fichário;
- se há pontos de ação ou parada na cultura sem chave explícita;
- se toda ficha de `parada` cumpre `shape:parada` e `referencia:parada`
  (propriedade `familia`, ligações `incide-em`, `dispara`, `inere-em` e
  `implementado-por`, restrição de `regra-dura` a controle de segurança ou
  política, e seções `Sinal`, `Morada`, `Disparo falso` e `Disparo perdido`).

Opera exclusivamente em modo acusatório (sem barrar promoção):
- 0: conforme
- 1: divergente (apontamentos estruturados em texto ou JSON)
- 2: erro de uso (flag ou argumento desconhecido, sem consultar a Olaria)
- 3: dependência fora (OLARIA_URL/OLARIA_CHAVE, conexão, resposta ou cultura)
- 5: indeterminável (prazo acabado ou timeout durante as consultas)
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from _olaria import saida as sd
from _olaria.cliente import (
    AmbienteIncompleto,
    Cliente,
    PrazoAcabou,
    Resposta,
    SemConexao,
    SemResposta,
    preencher_do_cofre,
)
from _olaria.saida import Saida

PEDIDOS_DE_AJUDA = ("--help", "-h", "--ajuda")
PROXIMO_PADRAO = "conferir conduta"
HTTP_OK = 200
HTTP_NAO_ENCONTRADO = (404, 422)
HTTP_INDISPONIVEL = 503
MARGEM_PRAZO_S = 0.1
AVISO_GABARITO_AUSENTE = (
    "gabarito-ausente: gabarito:conduta ainda não está fichado; "
    "aplicadas as regras canônicas de 2026.4596.r6 e shape:parada"
)

USAGE = """\
uso:
  conferir conduta [--json]
  conferir conduta --help

saídas:
  0  conforme: chaves da cultura existem no fichário, nenhum ponto de ação/parada está sem chave e todas as paradas estão completas
  1  divergente: há chave quebrada ou ponto sem chave na cultura, ou parada incompleta (acusatório, sem barrar promoção)
  2  uso: argumento ou opção desconhecida (aceita apenas `--json` e `--help`)
  3  dependência: a Olaria ou o texto de cultura:da-casa não responderam, ou falta OLARIA_URL / OLARIA_CHAVE
  5  indeterminável: o prazo acabou no meio da conferência
"""

FAMILIAS_PARADA = frozenset(
    {
        "continua",
        "paciencia",
        "teto",
        "regra-dura",
        "autoridade",
        "forca-maior",
        "espera",
        "cultura",
    }
)
MECANISMOS_PERMITIDOS = frozenset(
    {
        "controle-de-seguranca",
        "cultura",
        "ente",
        "persona",
        "politica",
        "verbo",
        "verificacao",
    }
)
MECANISMOS_REGRA_DURA = frozenset({"controle-de-seguranca", "politica"})
LIGACOES_OBRIGATORIAS_PARADA = ("incide-em", "dispara", "inere-em", "implementado-por")
SECOES_OBRIGATORIAS_PARADA = (
    ("sinal", "Sinal"),
    ("morada", "Morada"),
    ("disparo-falso", "Disparo falso"),
    ("disparo-perdido", "Disparo perdido"),
)

_RE_CHAVE_GANCHO = re.compile(
    r"(?<![a-zA-Z0-9_/-])(gatilho|parada|procedimento|missao|processo):([a-z0-9][a-z0-9-]*)"
)
_RE_CABECALHO_MD = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_RE_ITEM_LISTA = re.compile(r"^\s*(?:[-*]|\d+\.)\s+(.+?)\s*$")
_RE_SECAO_PARADA = re.compile(
    r"\b(?:quando parar|para e segue|para e devolve|paradas)\b",
    re.IGNORECASE,
)
_RE_MARCA_OU_REFERENCIA_CONDUTA = re.compile(
    r"(?:🔵|🟡|🔑|🔴"
    r"|\bparada\s+[A-ZÁÉÍÓÚÂÊÔÃÕÇ]"
    r"|\b(?:siga|chame|dispara|dispare)\s+(?:o\s+|a\s+)?(?:procedimento|gatilho|parada|miss[ãa]o|processo)\b)",
)


class _ErroDependencia(Exception):
    """Falha de dependência externa (saída 3)."""


class _ErroIndeterminavel(Exception):
    """Prazo esgotado ou timeout durante a conferência (saída 5)."""


@dataclass(frozen=True)
class _InsumosConduta:
    texto_cultura: str
    gabarito_presente: bool
    fichas_parada: tuple[dict[str, Any], ...]
    por_classe: Mapping[str, set[str]]
    avisos: tuple[str, ...]


@dataclass(frozen=True)
class _ResultadoCultura:
    erros: tuple[dict[str, Any], ...]
    chaves_conferidas: int
    chaves_quebradas: int
    pontos_sem_chave: int


def _envelope_json(estado: str, erros: Sequence[dict[str, Any]], **extras: Any) -> str:
    payload: dict[str, Any] = {
        "estado": estado,
        "alvo": "conduta",
        **extras,
        "erros": list(erros),
        "total": len(erros),
    }
    return sd._json(payload)


def _separar_json(args: list[str]) -> tuple[list[str], bool]:
    return [a for a in args if a != "--json"], "--json" in args


def _erro_uso(onde: str, recebido: object, cura: str, *, como_json: bool = False) -> Saida:
    return sd.erro_de_uso(
        "uso-invalido",
        onde,
        recebido,
        "A conferência da conduta aceita apenas `conferir conduta [--json]`.",
        cura,
        PROXIMO_PADRAO,
        como_json=como_json,
    )


def _erro_prazo(motivo: str, *, como_json: bool = False) -> Saida:
    d = sd.erro_6(
        "prazo-estourado",
        "conduta",
        motivo,
        "A conferência da conduta precisa terminar dentro do prazo do verbo.",
        "Confira a saúde da Olaria e repita `conferir conduta`.",
        PROXIMO_PADRAO,
    )
    if como_json:
        return Saida(sd.INDETERMINAVEL, _envelope_json("indeterminavel", [d]))
    return Saida(
        sd.INDETERMINAVEL,
        sd._linhas(sd.linha_de_erro(d)),
        stderr=f"conferir conduta: prazo estourado ({motivo})\n",
    )


def _erro_dependencia(motivo: str, *, como_json: bool = False) -> Saida:
    if como_json:
        d = sd.erro_6(
            "dependencia-indisponivel",
            "conduta",
            motivo,
            "A conferência da conduta depende da Olaria e do texto publicado de cultura:da-casa.",
            "Confira se a Olaria responde e se a release da casa está montada.",
            PROXIMO_PADRAO,
        )
        return Saida(
            sd.FORA,
            _envelope_json("indisponivel", [d]),
            stderr=f"conferir conduta: {motivo}\n",
        )
    return Saida(sd.FORA, stderr=f"conferir conduta: {motivo}\n")


def _raiz_casa(env: Mapping[str, str]) -> Path:
    release_dir = (env.get("PLATAFIRMA_RELEASE") or "").strip()
    if release_dir:
        return Path(release_dir) / "casa"
    raiz = (env.get("PF_RELEASE_RAIZ") or "").strip() or "/opt/platafirma"
    return Path(raiz) / "current" / "casa"


def _chamar_olaria(cliente: Cliente, chamada: Any, descricao: str) -> Resposta:
    try:
        return chamada()
    except SemConexao as erro:
        raise _ErroDependencia(
            f"a Olaria não responde em {cliente.url} ao {descricao}: {erro}"
        ) from erro
    except PrazoAcabou as erro:
        raise _ErroIndeterminavel(f"após {cliente.prazo_s:g} s ao {descricao}") from erro
    except SemResposta as erro:
        texto = str(erro)
        if "Timeout" in texto or "timed out" in texto.lower() or cliente.restante() <= MARGEM_PRAZO_S:
            raise _ErroIndeterminavel(
                texto or f"após {cliente.prazo_s:g} s ao {descricao}"
            ) from erro
        raise _ErroDependencia(f"a resposta da Olaria não chegou ao {descricao}: {texto}") from erro


def _checar_status_obrigatorio(resp: Resposta, descricao: str) -> None:
    if resp.status == HTTP_OK:
        return
    erro = resp.corpo.get("erro") or resp.corpo.get("estado") or resp.corpo
    if resp.status == HTTP_INDISPONIVEL:
        motivos = resp.corpo.get("motivos") or []
        if any("teto" in str(m) or "prazo" in str(m) for m in motivos):
            raise _ErroIndeterminavel("; ".join(map(str, motivos)))
    raise _ErroDependencia(f"Olaria respondeu {resp.status} ao {descricao}: {erro}")


def _listar_chaves(cliente: Cliente, classe: str) -> set[str]:
    resp = _chamar_olaria(cliente, lambda: cliente.listar(classe), f"listar {classe}")
    _checar_status_obrigatorio(resp, f"listar {classe}")
    chaves: set[str] = set()
    for bruto in resp.corpo.get("chaves") or []:
        texto = str(bruto).strip()
        if texto:
            chaves.add(texto if ":" in texto else f"{classe}:{texto}")
    return chaves


def _ler_fichas_parada(cliente: Cliente) -> tuple[dict[str, Any], ...]:
    resp = _chamar_olaria(
        cliente,
        lambda: cliente.ler("parada", fichas=True),
        "ler fichas de parada",
    )
    _checar_status_obrigatorio(resp, "ler fichas de parada")
    texto_yaml = str(resp.corpo.get("yaml") or "")
    try:
        doc = yaml.safe_load(texto_yaml) if texto_yaml.strip() else {}
    except yaml.YAMLError as erro:
        raise _ErroDependencia(f"YAML ilegível ao ler fichas de parada: {erro}") from erro
    if not isinstance(doc, dict):
        return ()
    fichas = doc.get("fichas")
    if not isinstance(fichas, list):
        return ()
    return tuple(f for f in fichas if isinstance(f, dict))


def _consultar_gabarito_conduta(cliente: Cliente) -> bool:
    resp = _chamar_olaria(
        cliente,
        lambda: cliente.ler("gabarito", ["gabarito:conduta"]),
        "consultar gabarito:conduta",
    )
    if resp.status == HTTP_OK:
        texto = str(resp.corpo.get("yaml") or "")
        return "gabarito:conduta" in texto or bool(resp.corpo.get("fichas"))
    if resp.status in HTTP_NAO_ENCONTRADO:
        return False
    _checar_status_obrigatorio(resp, "consultar gabarito:conduta")
    return False


def _ler_texto_cultura(cliente: Cliente, raiz_casa: Path) -> str:
    caminho = raiz_casa / "instancias" / "cultura" / "da-casa.md"
    try:
        texto = caminho.read_text(encoding="utf-8")
        if texto.strip():
            return texto
    except FileNotFoundError:
        pass
    except OSError as erro:
        raise _ErroDependencia(f"não consegui ler {caminho}: {erro}") from erro

    resp = _chamar_olaria(
        cliente,
        lambda: cliente.ler("cultura", ["cultura:da-casa"]),
        "ler cultura:da-casa",
    )
    if resp.status == HTTP_OK:
        for campo in ("texto", "documento", "conteudo"):
            valor = resp.corpo.get(campo)
            if isinstance(valor, str) and valor.strip():
                return valor
    raise _ErroDependencia(
        f"texto de cultura:da-casa inacessível em {caminho} e sem documento no retorno da Olaria"
    )


def _coletar_insumos(cliente: Cliente, raiz_casa: Path) -> _InsumosConduta:
    texto_cultura = _ler_texto_cultura(cliente, raiz_casa)
    gabarito_presente = _consultar_gabarito_conduta(cliente)
    avisos = () if gabarito_presente else (AVISO_GABARITO_AUSENTE,)
    fichas_parada = _ler_fichas_parada(cliente)
    chaves_parada = {
        (str(f["chave"]) if ":" in str(f["chave"]) else f"parada:{f['chave']}")
        for f in fichas_parada
        if f.get("chave")
    }
    por_classe: dict[str, set[str]] = {
        "parada": chaves_parada,
        "gatilho": _listar_chaves(cliente, "gatilho"),
        "procedimento": _listar_chaves(cliente, "procedimento"),
        "missao": _listar_chaves(cliente, "missao"),
        "processo": _listar_chaves(cliente, "processo"),
    }
    return _InsumosConduta(
        texto_cultura=texto_cultura,
        gabarito_presente=gabarito_presente,
        fichas_parada=fichas_parada,
        por_classe=por_classe,
        avisos=avisos,
    )


def _normalizar_lista(valor: Any) -> list[str]:
    if valor is None:
        return []
    if isinstance(valor, str):
        limpo = valor.strip()
        return [limpo] if limpo else []
    if isinstance(valor, Sequence):
        return [str(v).strip() for v in valor if str(v).strip()]
    limpo = str(valor).strip()
    return [limpo] if limpo else []


def _extrair_secoes_md(texto: str) -> dict[str, str]:
    secoes: dict[str, list[str]] = {}
    atual: str | None = None
    for linha in texto.splitlines():
        if linha.startswith("## ") and not linha.startswith("### "):
            atual = " ".join(linha[3:].strip().lower().split())
            secoes.setdefault(atual, [])
        elif atual is not None:
            secoes[atual].append(linha)
    return {k: "\n".join(v).strip() for k, v in secoes.items()}


def _chave_existe(chave: str, por_classe: Mapping[str, set[str]]) -> bool:
    classe, _, _slug = chave.partition(":")
    if classe == "processo":
        return (
            chave in por_classe["processo"]
            or chave in por_classe["procedimento"]
            or chave in por_classe["missao"]
        )
    return chave in por_classe.get(classe, set())


def _validar_chaves_na_linha(
    num_linha: int,
    chaves: Sequence[str],
    por_classe: Mapping[str, set[str]],
) -> list[dict[str, Any]]:
    erros: list[dict[str, Any]] = []
    for chave in chaves:
        if not _chave_existe(chave, por_classe):
            erros.append(
                sd.erro_6(
                    "chave-quebrada",
                    f"cultura:da-casa:{num_linha}",
                    chave,
                    "Todo ponto da cultura que manda agir ou parar aponta chave existente de gatilho, parada ou processo (2026.4596.r6).",
                    f"Corrija a chave `{chave}` em cultura:da-casa ou fiche o alvo correspondente na Olaria.",
                    f"busca ler {chave}",
                )
            )
    return erros


def _atualizar_estado_secao(
    cab: re.Match[str],
    *,
    secao_em_parada: bool,
    nivel_secao_parada: int,
) -> tuple[bool, int]:
    nivel = len(cab.group(1))
    titulo = cab.group(2).strip()
    if _RE_SECAO_PARADA.search(titulo):
        return True, nivel
    if secao_em_parada and nivel <= nivel_secao_parada:
        return False, 0
    return secao_em_parada, nivel_secao_parada


def _conferir_cultura(
    texto_cultura: str,
    por_classe: Mapping[str, set[str]],
) -> _ResultadoCultura:
    erros: list[dict[str, Any]] = []
    chaves_conferidas = 0
    chaves_quebradas = 0
    pontos_sem_chave = 0
    em_bloco_codigo = False
    secao_em_parada = False
    nivel_secao_parada = 0

    for num_linha, linha in enumerate(texto_cultura.splitlines(), start=1):
        limpa = linha.strip()
        if limpa.startswith("```"):
            em_bloco_codigo = not em_bloco_codigo
            continue
        if em_bloco_codigo or not limpa:
            continue

        cab = _RE_CABECALHO_MD.match(linha)
        if cab:
            secao_em_parada, nivel_secao_parada = _atualizar_estado_secao(
                cab,
                secao_em_parada=secao_em_parada,
                nivel_secao_parada=nivel_secao_parada,
            )
            continue

        chaves_na_linha = [f"{m.group(1)}:{m.group(2)}" for m in _RE_CHAVE_GANCHO.finditer(linha)]
        if chaves_na_linha:
            chaves_conferidas += len(chaves_na_linha)
            quebradas = _validar_chaves_na_linha(num_linha, chaves_na_linha, por_classe)
            chaves_quebradas += len(quebradas)
            erros.extend(quebradas)
            continue

        item = _RE_ITEM_LISTA.match(linha)
        if item and (secao_em_parada or _RE_MARCA_OU_REFERENCIA_CONDUTA.search(item.group(1))):
            pontos_sem_chave += 1
            erros.append(
                sd.erro_6(
                    "ponto-sem-chave",
                    f"cultura:da-casa:{num_linha}",
                    item.group(1),
                    "Todo ponto da cultura que manda agir ou parar aponta pela chave um gatilho, uma parada ou um processo (2026.4596.r6).",
                    "Aponte a chave explícita (`gatilho:<slug>`, `parada:<slug>`, `procedimento:<slug>`, `missao:<slug>` ou `processo:<slug>`) neste trecho.",
                    PROXIMO_PADRAO,
                )
            )

    return _ResultadoCultura(
        erros=tuple(erros),
        chaves_conferidas=chaves_conferidas,
        chaves_quebradas=chaves_quebradas,
        pontos_sem_chave=pontos_sem_chave,
    )


def _conferir_familia_parada(chave: str, dados: Mapping[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    familias = _normalizar_lista(dados.get("familia"))
    if not familias:
        return "", [
            sd.erro_6(
                "parada-incompleta",
                f"{chave}:familia",
                "(ausente)",
                "Toda parada declara a propriedade `familia` do dicionário `familia-de-parada` (shape:parada).",
                f"Preencha `dados.familia` em `{chave}` com um valor de `dicionario:familia-de-parada`.",
                f"busca ler {chave}",
            )
        ]
    familia_valor = familias[0] if len(familias) == 1 else ""
    if len(familias) > 1 or familia_valor not in FAMILIAS_PARADA:
        return "", [
            sd.erro_6(
                "parada-familia-invalida",
                f"{chave}:familia",
                ", ".join(familias),
                "A propriedade `familia` aceita exatamente um valor de `dicionario:familia-de-parada` (shape:parada).",
                f"Corrija `dados.familia` em `{chave}` para um valor válido de `dicionario:familia-de-parada`.",
                "busca ler dicionario:familia-de-parada",
            )
        ]
    return familia_valor, []


def _conferir_implementado_por(chave: str, familia_valor: str, destinos: Sequence[str]) -> list[dict[str, Any]]:
    erros: list[dict[str, Any]] = []
    for destino in destinos:
        classe_dest = destino.partition(":")[0] if ":" in destino else ""
        if familia_valor == "regra-dura" and classe_dest not in MECANISMOS_REGRA_DURA:
            erros.append(
                sd.erro_6(
                    "parada-mecanismo-invalido",
                    f"{chave}:implementado-por",
                    destino,
                    "A parada de família `regra-dura` aponta em `implementado-por` apenas controle de segurança ou política.",
                    f"Troque `{destino}` em `{chave}` por `controle-de-seguranca:<slug>` ou `politica:<slug>`.",
                    f"busca ler {chave}",
                )
            )
        elif classe_dest and classe_dest not in MECANISMOS_PERMITIDOS:
            erros.append(
                sd.erro_6(
                    "parada-mecanismo-invalido",
                    f"{chave}:implementado-por",
                    destino,
                    "A ligação `implementado-por` aceita apenas mecanismos permitidos por `shape:parada`.",
                    f"Aponte um mecanismo válido em `implementado-por` de `{chave}`.",
                    "busca ler shape:parada",
                )
            )
    return erros


def _conferir_ligacoes_parada(
    chave: str,
    familia_valor: str,
    ligacoes: Mapping[str, Any],
) -> list[dict[str, Any]]:
    erros: list[dict[str, Any]] = []
    for prop in LIGACOES_OBRIGATORIAS_PARADA:
        destinos = _normalizar_lista(ligacoes.get(prop))
        if not destinos:
            erros.append(
                sd.erro_6(
                    "parada-incompleta",
                    f"{chave}:{prop}",
                    "(ausente)",
                    f"Toda parada declara ao menos um destino em `{prop}` (shape:parada).",
                    f"Adicione a ligação `{prop}` em `{chave}`.",
                    f"busca ler {chave}",
                )
            )
            continue
        if prop == "dispara" and len(destinos) > 1:
            erros.append(
                sd.erro_6(
                    "parada-incompleta",
                    f"{chave}:dispara",
                    ", ".join(destinos),
                    "A ligação `dispara` de parada aceita no máximo uma instrução (shape:parada).",
                    f"Deixe apenas uma instrução em `ligacoes.dispara` de `{chave}`.",
                    f"busca ler {chave}",
                )
            )
        if prop == "implementado-por":
            erros.extend(_conferir_implementado_por(chave, familia_valor, destinos))
    return erros


def _conferir_secoes_parada(chave: str, slug: str, raiz_casa: Path) -> list[dict[str, Any]]:
    arq_parada = raiz_casa / "instancias" / "parada" / f"{slug}.md"
    try:
        texto_parada = arq_parada.read_text(encoding="utf-8")
    except OSError:
        texto_parada = ""

    if not texto_parada.strip():
        return [
            sd.erro_6(
                "parada-sem-documento",
                f"{chave}:documento",
                str(arq_parada),
                "Toda parada fichada mantém documento com as seções obrigatórias de `shape:parada`.",
                f"Publique `instancias/parada/{slug}.md` com as seções Sinal, Morada, Disparo falso e Disparo perdido.",
                f"busca ler {chave}",
            )
        ]

    secoes = _extrair_secoes_md(texto_parada)
    erros: list[dict[str, Any]] = []
    for slug_secao, rotulo in SECOES_OBRIGATORIAS_PARADA:
        if not secoes.get(rotulo.lower(), ""):
            erros.append(
                sd.erro_6(
                    "parada-secao-ausente",
                    f"{chave}:{slug_secao}",
                    f"## {rotulo} (ausente ou vazia)",
                    f"Toda parada exige a seção `{rotulo}` preenchida em prosa (shape:parada).",
                    f"Preencha a seção `## {rotulo}` em `instancias/parada/{slug}.md`.",
                    f"busca ler {chave}",
                )
            )
    return erros


def _conferir_paradas(
    fichas_parada: Sequence[Mapping[str, Any]],
    raiz_casa: Path,
) -> list[dict[str, Any]]:
    erros: list[dict[str, Any]] = []
    for ficha in fichas_parada:
        chave_bruta = str(ficha.get("chave") or "").strip()
        if not chave_bruta:
            continue
        chave = chave_bruta if ":" in chave_bruta else f"parada:{chave_bruta}"
        slug = chave.split(":", 1)[1]
        dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
        ligacoes = ficha.get("ligacoes") if isinstance(ficha.get("ligacoes"), Mapping) else {}
        familia_valor, erros_familia = _conferir_familia_parada(chave, dados)
        erros.extend(erros_familia)
        erros.extend(_conferir_ligacoes_parada(chave, familia_valor, ligacoes))
        erros.extend(_conferir_secoes_parada(chave, slug, raiz_casa))
    return erros


def _validar_argumentos(argv: Sequence[str]) -> tuple[Saida | None, bool]:
    if any(a in PEDIDOS_DE_AJUDA for a in argv):
        return Saida(0, USAGE), False
    args, como_json = _separar_json(list(argv))
    flags = [a for a in args if a.startswith("-")]
    if flags:
        return (
            _erro_uso(
                "flag",
                flags[0],
                f"Opção desconhecida `{flags[0]}`; use apenas `--json` ou `--help`.",
                como_json=como_json,
            ),
            como_json,
        )
    if args:
        return (
            _erro_uso(
                "argumento",
                " ".join(args),
                "`conferir conduta` não aceita argumentos posicionais; use `conferir conduta [--json]`.",
                como_json=como_json,
            ),
            como_json,
        )
    return None, como_json


def _montar_saida(
    insumos: _InsumosConduta,
    res_cultura: _ResultadoCultura,
    erros_paradas: Sequence[dict[str, Any]],
    *,
    como_json: bool,
) -> Saida:
    erros = [*res_cultura.erros, *erros_paradas]
    estado = "conforme" if not erros else "divergente"
    codigo = sd.OK if not erros else sd.RECUSOU
    if como_json:
        corpo = _envelope_json(
            estado,
            erros,
            bloqueante=False,
            gabarito="gabarito:conduta" if insumos.gabarito_presente else None,
            paradas_conferidas=len(insumos.fichas_parada),
            chaves_conferidas=res_cultura.chaves_conferidas,
            chaves_validas=res_cultura.chaves_conferidas - res_cultura.chaves_quebradas,
            chaves_quebradas=res_cultura.chaves_quebradas,
            pontos_sem_chave=res_cultura.pontos_sem_chave,
            paradas_divergencias=len(erros_paradas),
            avisos=list(insumos.avisos),
        )
        return Saida(codigo, corpo)

    linhas = [
        f"conduta · {estado} · {len(insumos.fichas_parada)} parada(s) · {res_cultura.chaves_conferidas} chave(s) conferida(s)",
        *(f"aviso: {aviso}" for aviso in insumos.avisos),
        *(sd.linha_de_erro(erro) for erro in erros),
    ]
    stderr = (
        f"conferir conduta: {len(erros)} divergência(s) (acusatório, sem bloquear promoção)\n"
        if erros
        else ""
    )
    return Saida(codigo, sd._linhas(*linhas), stderr=stderr)


def executar(argv: list[str], env: dict[str, str] | None = None, *, prog: str | None = None) -> Saida:
    """Executa `conferir conduta` recebendo os argumentos após o subato `conduta`."""
    del prog
    saida_arg, como_json = _validar_argumentos(argv)
    if saida_arg is not None:
        return saida_arg

    do_processo = env is None
    amb = dict(os.environ if env is None else env)
    if do_processo:
        preencher_do_cofre(amb)

    try:
        cliente = Cliente.do_ambiente(amb)
    except AmbienteIncompleto as erro:
        return _erro_dependencia(
            f"{erro} não está no ambiente: o verbo não chama a Olaria sem ela",
            como_json=como_json,
        )

    raiz_casa = _raiz_casa(amb)
    try:
        insumos = _coletar_insumos(cliente, raiz_casa)
    except _ErroIndeterminavel as erro:
        return _erro_prazo(str(erro), como_json=como_json)
    except _ErroDependencia as erro:
        return _erro_dependencia(str(erro), como_json=como_json)

    res_cultura = _conferir_cultura(insumos.texto_cultura, insumos.por_classe)
    erros_paradas = _conferir_paradas(insumos.fichas_parada, raiz_casa)
    return _montar_saida(insumos, res_cultura, erros_paradas, como_json=como_json)
