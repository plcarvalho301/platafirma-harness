"""Parser e validador de documentos YAML + Markdown do verbo `tarefas`."""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from typing import Any

import yaml

from cliente_io.recusa import Recusa

from .enderecos import (
    CAMPOS_CORPO,
    CAMPOS_CORPO_SET,
    analisar_endereco,
    normalizar_chave_com_classe,
    validar_chave_inteira,
)

_RE_CERCA = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_RE_H2 = re.compile(r"^##(?:\s+(.*))?$")

# Mapeamento normalizado (sem acento, minúsculo, sem hífen/espaço) -> nome canônico do campo
def _norm_titulo(texto: str) -> str:
    nfd = unicodedata.normalize("NFD", (texto or "").strip())
    sem_acento = "".join(c for c in nfd if unicodedata.category(c) != "Mn")
    return re.sub(r"[\s_-]+", "-", sem_acento.lower()).strip("-")


_MAPA_TITULO_CAMPO: dict[str, str] = {_norm_titulo(c): c for c in CAMPOS_CORPO}

ROTULOS_CAMPO: dict[str, str] = {
    "pedido": "Pedido",
    "problema": "Problema",
    "resultado-esperado": "Resultado esperado",
    "premissas": "Premissas",
    "diagnostico": "Diagnóstico",
    "propostas": "Propostas",
    "riscos": "Riscos",
    "compromissos": "Compromissos",
    "avaliacao": "Avaliação",
}

# Campos aceitos no cabeçalho YAML por contexto
_CAMPOS_YAML_CRIAR: dict[str, frozenset[str]] = {
    "epico": frozenset({"titulo", "capacidades", "cadeira", "fluxo", "ideia"}),
    "solucao": frozenset({"titulo", "capacidades", "pai", "cadeira", "fluxo", "ideia", "ideias"}),
    "feature": frozenset({"titulo", "capacidades", "pai", "cadeira", "fluxo", "ideia", "ideias"}),
    "story": frozenset(
        {"titulo", "capacidades", "pai", "cadeira", "executor", "componentes", "fluxo", "ideia"}
    ),
    "incidente": frozenset(
        {"titulo", "capacidades", "alvo", "pai", "cadeira", "executor", "fluxo"}
    ),
    "ideia": frozenset({"titulo", "capacidades", "cadeira", "produto"}),
    "lote": frozenset({"itens", "titulo", "capacidades", "cadeira", "executor"}),
    "tarefa": frozenset({"titulo", "estado", "com_quem_esta"}),
    "task": frozenset({"titulo", "estado", "com_quem_esta"}),
    "insumo": frozenset({"titulo", "vira", "alvos", "tarefa", "posicao", "com_quem_esta", "gera"}),
}

_CAMPOS_YAML_TROCAR_CARD: frozenset[str] = frozenset(
    {
        "titulo",
        "nivel",
        "pai",
        "cadeira",
        "executor",
        "capacidades",
        "componentes",
        "alvo",
        "produto",
        "ideias",
        *CAMPOS_CORPO,
    }
)
_CAMPOS_YAML_TROCAR_TAREFA: frozenset[str] = frozenset({"titulo", "com_quem_esta"})
_CAMPOS_YAML_TROCAR_INSUMO: frozenset[str] = frozenset(
    {"titulo", "vira", "alvos", "tarefa", "posicao", "com_quem_esta", "gera", "destinos"}
)
_RE_NUM_TAREFA = re.compile(r"^(?:[^\s]+\.)?t?(\d+)$", re.IGNORECASE)


class _CarregadorSemDuplicata(yaml.SafeLoader):
    """SafeLoader que recusa chaves duplicadas no cabeçalho YAML."""


def _construir_mapeamento(loader: yaml.SafeLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    mapa: dict[Any, Any] = {}
    for k_node, v_node in node.value:
        chave = loader.construct_object(k_node, deep=False)
        if chave in mapa:
            raise yaml.YAMLError(f"chave duplicada no cabeçalho YAML: {chave!r}")
        mapa[chave] = loader.construct_object(v_node, deep=False)
    return mapa


# Chave de card tem a forma de um número com casa decimal (`2026.5230`), e o YAML a leria como
# 2026.523. Nenhum dado do card é decimal: o que tem ponto fica texto, como `tarefas ler` imprime.
_CarregadorSemDuplicata.yaml_implicit_resolvers = {
    inicial: [(tag, padrao) for tag, padrao in resolvedores if tag != "tag:yaml.org,2002:float"]
    for inicial, resolvedores in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_CarregadorSemDuplicata.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construir_mapeamento
)


def separar_documento(texto: str, *, ato: str) -> tuple[dict[str, Any], str, int]:
    """Separa cabeçalho YAML (se a 1ª linha for `---`) e corpo Markdown.

    Retorna `(dados_yaml, corpo_markdown, linha_inicio_corpo)`.
    """
    linhas = texto.splitlines()
    if not linhas:
        return {}, "", 1
    if linhas[0].strip() != "---":
        return {}, texto, 1

    fim_idx = -1
    for i in range(1, len(linhas)):
        if linhas[i].strip() == "---":
            fim_idx = i
            break
    if fim_idx == -1:
        raise Recusa(
            2,
            "argumento-invalido",
            onde=f"tarefas {ato}",
            recebido="--- (sem fechamento)",
            regra="verbo:tarefas#o-documento",
            cura="Feche o cabeçalho YAML com uma segunda linha '---'.",
            proximo=f"tarefas {ato} --help",
            fatos={"campo": "stdin", "detalhe": "cabeçalho YAML aberto com '---' sem linha de fechamento"},
        )

    bloco_yaml = "\n".join(linhas[1:fim_idx])
    corpo = "\n".join(linhas[fim_idx + 1 :])
    linha_inicio_corpo = fim_idx + 2

    if not bloco_yaml.strip():
        return {}, corpo, linha_inicio_corpo

    try:
        carregado = yaml.load(bloco_yaml, Loader=_CarregadorSemDuplicata)
    except yaml.YAMLError as exc:
        raise Recusa(
            2,
            "argumento-invalido",
            onde=f"tarefas {ato}",
            recebido=str(exc)[:180],
            regra="verbo:tarefas#o-documento",
            cura=f"Corrija o YAML no cabeçalho do documento: {exc}",
            proximo=f"tarefas {ato} --help",
            fatos={"campo": "stdin", "detalhe": str(exc)},
        ) from exc

    if carregado is None:
        return {}, corpo, linha_inicio_corpo
    if not isinstance(carregado, dict):
        raise Recusa(
            2,
            "argumento-invalido",
            onde=f"tarefas {ato}",
            recebido=type(carregado).__name__,
            regra="verbo:tarefas#o-documento",
            cura="O cabeçalho YAML deve ser um mapeamento chave: valor.",
            proximo=f"tarefas {ato} --help",
            fatos={"campo": "stdin", "detalhe": "cabeçalho YAML não é um objeto"},
        )
    return {str(k): v for k, v in carregado.items()}, corpo, linha_inicio_corpo


def validar_sem_h2_fora_de_codigo(texto: str, *, ato: str, alvo: str) -> None:
    """Recusa cabeçalho `##` fora de bloco de código cercado (endereço `<card>.<campo>`)."""
    cerca_aberta: str | None = None
    for idx, linha in enumerate(texto.splitlines(), start=1):
        m_cerca = _RE_CERCA.match(linha)
        if m_cerca:
            marc = m_cerca.group(1)
            if cerca_aberta is None:
                cerca_aberta = marc[0] * len(marc)
            elif marc[0] == cerca_aberta[0] and len(marc) >= len(cerca_aberta):
                cerca_aberta = None
            continue
        if cerca_aberta is not None:
            continue
        if _RE_H2.match(linha):
            raise Recusa(
                2,
                "argumento-invalido",
                onde=f"tarefas {ato} {alvo}",
                recebido=linha,
                regra="verbo:tarefas#o-documento",
                cura=(
                    f"Cabeçalho '##' na linha {idx} não é permitido dentro de um campo do card; "
                    "use '###' para subtítulos de prosa."
                ),
                proximo=f"tarefas {ato} --help",
                fatos={"linha": idx, "recebido": linha, "esperado": "### para subtítulo"},
            )


def extrair_campos_corpo_card(
    corpo: str, *, linha_base: int = 1, ato: str = "trocar"
) -> dict[str, str]:
    """Divide o corpo Markdown do card nos nove campos reservados a `##`."""
    if not corpo or not corpo.strip():
        return {}

    campos: dict[str, str] = {}
    atual: str | None = None
    buf: list[str] = []
    cerca_aberta: str | None = None

    def _fechar_atual() -> None:
        nonlocal atual, buf
        if atual is None:
            return
        conteudo = "\n".join(buf).strip()
        if conteudo:
            campos[atual] = conteudo
        buf = []

    for offset, linha in enumerate(corpo.splitlines()):
        num_linha = linha_base + offset
        m_cerca = _RE_CERCA.match(linha)
        if m_cerca:
            marc = m_cerca.group(1)
            if cerca_aberta is None:
                cerca_aberta = marc[0] * len(marc)
            elif marc[0] == cerca_aberta[0] and len(marc) >= len(cerca_aberta):
                cerca_aberta = None
            if atual is None:
                raise Recusa(
                    2,
                    "argumento-invalido",
                    onde=f"tarefas {ato}",
                    recebido=linha,
                    regra="verbo:tarefas#o-documento",
                    cura=(
                        f"Texto solto na linha {num_linha} antes do primeiro título '##'. "
                        f"Campos aceitos: {', '.join(CAMPOS_CORPO)}."
                    ),
                    proximo=f"tarefas {ato} --help",
                    fatos={
                        "linha": num_linha,
                        "recebido": linha,
                        "validos": ", ".join(CAMPOS_CORPO),
                    },
                )
            buf.append(linha)
            continue

        if cerca_aberta is None:
            m_h2 = _RE_H2.match(linha)
            if m_h2:
                titulo_raw = (m_h2.group(1) or "").strip()
                chave_norm = _norm_titulo(titulo_raw)
                campo = _MAPA_TITULO_CAMPO.get(chave_norm)
                if campo is None:
                    raise Recusa(
                        2,
                        "valor-fora-da-lista",
                        onde=f"tarefas {ato}",
                        recebido=linha,
                        regra="verbo:tarefas#o-documento",
                        cura=(
                            f"Título '##' desconhecido na linha {num_linha}: {linha!r}. "
                            f"Campos aceitos: {', '.join(CAMPOS_CORPO)}. "
                            "Use '###' para subtítulos de prosa."
                        ),
                        proximo=f"tarefas {ato} --help",
                        fatos={
                            "linha": num_linha,
                            "campo": "secao",
                            "valor": titulo_raw or "##",
                            "validos": ", ".join(CAMPOS_CORPO),
                        },
                    )
                if campo in campos or campo == atual:
                    raise Recusa(
                        2,
                        "combinacao-invalida",
                        onde=f"tarefas {ato}",
                        recebido=linha,
                        regra="verbo:tarefas#o-documento",
                        cura=f"Campo '{campo}' repetido na linha {num_linha}.",
                        proximo=f"tarefas {ato} --help",
                        fatos={
                            "linha": num_linha,
                            "campo": campo,
                            "validos": ", ".join(CAMPOS_CORPO),
                        },
                    )
                _fechar_atual()
                atual = campo
                continue

        if atual is None:
            if not linha.strip():
                continue
            raise Recusa(
                2,
                "argumento-invalido",
                onde=f"tarefas {ato}",
                recebido=linha,
                regra="verbo:tarefas#o-documento",
                cura=(
                    f"Texto solto na linha {num_linha} antes do primeiro título '##'. "
                    f"Campos aceitos: {', '.join(CAMPOS_CORPO)}."
                ),
                proximo=f"tarefas {ato} --help",
                fatos={
                    "linha": num_linha,
                    "recebido": linha,
                    "validos": ", ".join(CAMPOS_CORPO),
                },
            )
        buf.append(linha)

    _fechar_atual()
    return campos


def _validar_chaves_conhecidas(
    dados: Mapping[str, Any], aceitas: frozenset[str], *, ato: str, contexto: str
) -> None:
    desconhecidas = [k for k in dados if k not in aceitas]
    if desconhecidas:
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde=f"tarefas {ato}",
            recebido=", ".join(desconhecidas),
            regra="verbo:tarefas#o-documento",
            cura=(
                f"Dado(s) desconhecido(s) para {contexto}: {', '.join(desconhecidas)}. "
                f"Aceitos: {', '.join(sorted(aceitas))}."
            ),
            proximo=f"tarefas {ato} --help",
            fatos={
                "campo": desconhecidas[0],
                "valor": ", ".join(desconhecidas),
                "validos": ", ".join(sorted(aceitas)),
            },
        )


def _como_lista_str(valor: Any, *, campo: str, ato: str) -> list[str]:
    if valor is None:
        return []
    if isinstance(valor, str):
        limpo = valor.strip()
        return [limpo] if limpo else []
    if isinstance(valor, list):
        out: list[str] = []
        for item in valor:
            if not isinstance(item, (str, int)):
                raise Recusa(
                    2,
                    "argumento-invalido",
                    onde=f"tarefas {ato}",
                    recebido=repr(item),
                    regra="verbo:tarefas#o-documento",
                    cura=f"Cada item de '{campo}' deve ser texto.",
                    proximo=f"tarefas {ato} --help",
                    fatos={"campo": campo, "valor": repr(item)},
                )
            texto = str(item).strip()
            if texto:
                out.append(texto)
        return out
    raise Recusa(
        2,
        "argumento-invalido",
        onde=f"tarefas {ato}",
        recebido=type(valor).__name__,
        regra="verbo:tarefas#o-documento",
        cura=f"O campo '{campo}' deve ser uma lista.",
        proximo=f"tarefas {ato} --help",
        fatos={"campo": campo, "valor": str(valor)},
    )


def _normalizar_ref_card_dado(valor: Any, *, campo: str, ato: str) -> str | None:
    if valor is None:
        return None
    if not isinstance(valor, (str, int)) or isinstance(valor, bool):
        raise Recusa(
            2,
            "argumento-invalido",
            onde=f"tarefas {ato}",
            recebido=str(valor),
            regra="verbo:tarefas#o-documento",
            cura=f"O campo '{campo}' deve ser a chave de um card (ex.: 5229 ou 2026.5229).",
            proximo=f"tarefas {ato} --help",
            fatos={"campo": campo, "valor": str(valor)},
        )
    end = analisar_endereco(str(valor), aceitos=("card",), ato=ato)
    return end.ref


def _normalizar_texto_escalar(valor: Any, *, campo: str, ato: str) -> str | None:
    if valor is None:
        return None
    if isinstance(valor, (dict, list, bool)):
        raise Recusa(
            2,
            "argumento-invalido",
            onde=f"tarefas {ato}",
            recebido=str(valor),
            regra="verbo:tarefas#o-documento",
            cura=f"O campo '{campo}' deve ser texto simples.",
            proximo=f"tarefas {ato} --help",
            fatos={"campo": campo, "valor": str(valor)},
        )
    return str(valor).strip()


def montar_payload_criar(
    tipo: str, texto_stdin: str, *, alvo_extra: str = ""
) -> tuple[dict[str, Any], str | None]:
    """Analisa a entrada padrão de `criar <tipo>` e devolve `(payload, ref_ideia_opcional)`."""
    if not texto_stdin or not texto_stdin.strip():
        raise Recusa(
            2,
            "argumento-ausente",
            onde=f"tarefas criar {tipo}",
            recebido="",
            regra="verbo:tarefas#criar",
            cura="Envie o documento do objeto na entrada padrão (cabeçalho YAML entre '---' e texto embaixo).",
            proximo="tarefas criar --help",
            fatos={"campo": "stdin", "esperado": "documento YAML + Markdown"},
        )

    dados, corpo, linha_corpo = separar_documento(texto_stdin, ato="criar")
    aceitas = _CAMPOS_YAML_CRIAR[tipo]
    _validar_chaves_conhecidas(dados, aceitas, ato="criar", contexto=f"criar {tipo}")

    if tipo in ("tarefa", "task"):
        payload: dict[str, Any] = {"nivel": "tarefa", "card": alvo_extra}
        if "titulo" in dados:
            titulo = _normalizar_texto_escalar(dados["titulo"], campo="titulo", ato="criar")
            if titulo:
                payload["titulo"] = titulo
        if "estado" in dados and dados["estado"] is not None:
            est = _normalizar_texto_escalar(dados["estado"], campo="estado", ato="criar")
            if est:
                payload["estado"] = est.lower()
        if "com_quem_esta" in dados and dados["com_quem_esta"] is not None:
            com = _normalizar_texto_escalar(dados["com_quem_esta"], campo="com_quem_esta", ato="criar")
            if com:
                payload["com_quem_esta"] = com
        if corpo.strip():
            payload["texto"] = corpo.strip()
        return payload, None

    if tipo == "insumo":
        payload = {}
        for c in ("titulo", "vira", "posicao", "com_quem_esta"):
            if c in dados and dados[c] is not None:
                val = _normalizar_texto_escalar(dados[c], campo=c, ato="criar")
                if val is not None:
                    payload[c] = val
        if "tarefa" in dados and dados["tarefa"] is not None:
            payload["tarefa"] = normalizar_num_tarefa(dados["tarefa"], ato="criar")
        if "alvos" in dados:
            payload["alvos"] = [
                validar_chave_inteira(x, campo="alvos", ato="criar")
                for x in _como_lista_str(dados["alvos"], campo="alvos", ato="criar")
            ]
        if "gera" in dados:
            payload["gera"] = [
                validar_chave_inteira(x, campo="gera", ato="criar", aceita_classe_solta=True)
                for x in _como_lista_str(dados["gera"], campo="gera", ato="criar")
            ]
        if corpo.strip():
            payload["texto"] = corpo.strip()
        return payload, None

    if tipo == "lote":
        payload = {}
        if "itens" in dados:
            payload["itens"] = _como_lista_str(dados["itens"], campo="itens", ato="criar")
        if "titulo" in dados and dados["titulo"] is not None:
            val = _normalizar_texto_escalar(dados["titulo"], campo="titulo", ato="criar")
            if val:
                payload["titulo"] = val
        if "capacidades" in dados:
            payload["capacidades"] = [
                normalizar_chave_com_classe(x, "capacidade", campo="capacidades", ato="criar")
                for x in _como_lista_str(dados["capacidades"], campo="capacidades", ato="criar")
            ]
        for c in ("cadeira", "executor"):
            if c in dados and dados[c] is not None:
                val = _normalizar_texto_escalar(dados[c], campo=c, ato="criar")
                if val:
                    payload[c] = val
        campos = extrair_campos_corpo_card(corpo, linha_base=linha_corpo, ato="criar")
        if campos:
            payload["campos"] = campos
        return payload, None

    if tipo == "ideia":
        payload = {"nivel": "ideia"}
        if "titulo" in dados and dados["titulo"] is not None:
            val = _normalizar_texto_escalar(dados["titulo"], campo="titulo", ato="criar")
            if val:
                payload["titulo"] = val
        if "capacidades" in dados:
            payload["capacidades"] = [
                normalizar_chave_com_classe(x, "capacidade", campo="capacidades", ato="criar")
                for x in _como_lista_str(dados["capacidades"], campo="capacidades", ato="criar")
            ]
        if "cadeira" in dados and dados["cadeira"] is not None:
            val = _normalizar_texto_escalar(dados["cadeira"], campo="cadeira", ato="criar")
            if val:
                payload["cadeira"] = val
        if "produto" in dados and dados["produto"] is not None:
            val = _normalizar_texto_escalar(dados["produto"], campo="produto", ato="criar")
            if val:
                payload["produto"] = normalizar_chave_com_classe(
                    val, "produto", campo="produto", ato="criar"
                )
        if corpo.strip():
            payload["texto"] = corpo.strip()
        return payload, None

    # Card em fluxo: epico, solucao, feature, story, incidente
    nivel_api = "story" if tipo == "incidente" else tipo
    fluxo_padrao = "restabelecer-producao" if tipo == "incidente" else "entregar-valor"
    payload = {
        "nivel": nivel_api,
        "fluxo": _normalizar_texto_escalar(dados.get("fluxo"), campo="fluxo", ato="criar")
        or fluxo_padrao,
    }
    if "titulo" in dados and dados["titulo"] is not None:
        val = _normalizar_texto_escalar(dados["titulo"], campo="titulo", ato="criar")
        if val:
            payload["titulo"] = val
    if "capacidades" in dados:
        payload["capacidades"] = [
            normalizar_chave_com_classe(x, "capacidade", campo="capacidades", ato="criar")
            for x in _como_lista_str(dados["capacidades"], campo="capacidades", ato="criar")
        ]
    if "componentes" in dados:
        payload["componentes"] = [
            normalizar_chave_com_classe(x, "componente", campo="componentes", ato="criar")
            for x in _como_lista_str(dados["componentes"], campo="componentes", ato="criar")
        ]
    if "pai" in dados and dados["pai"] is not None:
        payload["pai"] = _normalizar_ref_card_dado(dados["pai"], campo="pai", ato="criar")
    if "alvo" in dados and dados["alvo"] is not None:
        val = _normalizar_texto_escalar(dados["alvo"], campo="alvo", ato="criar")
        if val:
            payload["alvo"] = validar_chave_inteira(val, campo="alvo", ato="criar")
    for c in ("cadeira", "executor"):
        if c in dados and dados[c] is not None:
            val = _normalizar_texto_escalar(dados[c], campo=c, ato="criar")
            if val:
                payload[c] = val

    campos = extrair_campos_corpo_card(corpo, linha_base=linha_corpo, ato="criar")
    if campos:
        payload["campos"] = campos

    ref_ideia = _extrair_ideias_criar(dados, payload, tipo)
    return payload, ref_ideia


def _normalizar_lista_ideias(valor: Any, *, ato: str) -> list[str]:
    return [
        ref
        for x in _como_lista_str(valor, campo="ideias", ato=ato)
        if (ref := _normalizar_ref_card_dado(x, campo="ideias", ato=ato))
    ]


def _extrair_ideias_criar(dados: Mapping[str, Any], payload: dict[str, Any], tipo: str) -> str | None:
    ref_ideia = _normalizar_ref_card_dado(dados["ideia"], campo="ideia", ato="criar") if dados.get("ideia") is not None else None
    if ref_ideia is not None and dados.get("ideias") is not None:
        raise Recusa(
            2,
            "combinacao-invalida",
            onde=f"tarefas criar {tipo}",
            recebido="ideia, ideias",
            regra="verbo:tarefas#criar",
            cura="Informe 'ideia' para converter uma ideia ou 'ideias' para vincular ideias em pré-aposta, nunca ambos.",
            proximo="tarefas criar --help",
            fatos={"campo": "ideias", "conflito": "ideia"},
        )
    if "ideias" in dados:
        ideias_norm = _normalizar_lista_ideias(dados["ideias"], ato="criar")
        if ideias_norm:
            payload["ideias"] = ideias_norm
    return ref_ideia


def montar_payload_trocar_card(
    texto_stdin: str, *, eh_ideia: bool = False
) -> dict[str, Any]:
    """Monta `EdicaoDeCard` (sem `operacao`) a partir do documento em stdin."""
    if not texto_stdin or not texto_stdin.strip():
        raise Recusa(
            2,
            "argumento-ausente",
            onde="tarefas trocar",
            recebido="",
            regra="verbo:tarefas#trocar",
            cura="Entrada vazia recusada. Envie apenas os dados ou campos que mudam.",
            proximo="tarefas trocar --help",
            fatos={"campo": "stdin"},
        )

    dados, corpo, linha_corpo = separar_documento(texto_stdin, ato="trocar")
    _validar_chaves_conhecidas(dados, _CAMPOS_YAML_TROCAR_CARD, ato="trocar", contexto="card")

    payload: dict[str, Any] = {}
    campos_limpar: dict[str, str | None] = {}

    for c in ("titulo", "nivel", "cadeira", "executor"):
        if c in dados:
            payload[c] = _normalizar_texto_escalar(dados[c], campo=c, ato="trocar")
    if "pai" in dados:
        payload["pai"] = _normalizar_ref_card_dado(dados["pai"], campo="pai", ato="trocar")
    if "alvo" in dados:
        if dados["alvo"] is None:
            payload["alvo"] = None
        else:
            val = _normalizar_texto_escalar(dados["alvo"], campo="alvo", ato="trocar")
            payload["alvo"] = validar_chave_inteira(val or "", campo="alvo", ato="trocar")
    if "produto" in dados:
        if dados["produto"] is None:
            payload["produto"] = None
        else:
            val = _normalizar_texto_escalar(dados["produto"], campo="produto", ato="trocar")
            payload["produto"] = normalizar_chave_com_classe(
                val or "", "produto", campo="produto", ato="trocar"
            )
    if "capacidades" in dados:
        payload["capacidades"] = [
            normalizar_chave_com_classe(x, "capacidade", campo="capacidades", ato="trocar")
            for x in _como_lista_str(dados["capacidades"], campo="capacidades", ato="trocar")
        ]
    if "componentes" in dados:
        payload["componentes"] = [
            normalizar_chave_com_classe(x, "componente", campo="componentes", ato="trocar")
            for x in _como_lista_str(dados["componentes"], campo="componentes", ato="trocar")
        ]
    if "ideias" in dados:
        payload["ideias"] = _normalizar_lista_ideias(dados["ideias"], ato="trocar")

    for campo in CAMPOS_CORPO:
        if campo in dados:
            if dados[campo] is not None:
                raise Recusa(
                    2,
                    "argumento-invalido",
                    onde="tarefas trocar",
                    recebido=f"{campo}: {dados[campo]}",
                    regra="verbo:tarefas#o-documento",
                    cura=(
                        f"Nos dados YAML, '{campo}' só aceita null (para esvaziar o campo). "
                        f"Para escrever texto, use '## {ROTULOS_CAMPO[campo]}' abaixo do cabeçalho."
                    ),
                    proximo="tarefas trocar --help",
                    fatos={"campo": campo, "valor": str(dados[campo])},
                )
            campos_limpar[campo] = None

    if corpo.strip():
        if eh_ideia:
            payload["texto"] = corpo.strip()
        else:
            campos_corpo = extrair_campos_corpo_card(corpo, linha_base=linha_corpo, ato="trocar")
            conflitos = [k for k in campos_corpo if k in campos_limpar]
            if conflitos:
                raise Recusa(
                    2,
                    "combinacao-invalida",
                    onde="tarefas trocar",
                    recebido=", ".join(conflitos),
                    regra="verbo:tarefas#o-documento",
                    cura=f"O campo '{conflitos[0]}' foi pedido como null nos dados e preenchido no corpo.",
                    proximo="tarefas trocar --help",
                    fatos={"campo": conflitos[0]},
                )
            campos_limpar.update(campos_corpo)

    if campos_limpar:
        payload["campos"] = campos_limpar

    if not payload:
        raise Recusa(
            2,
            "argumento-ausente",
            onde="tarefas trocar",
            recebido="",
            regra="verbo:tarefas#trocar",
            cura="Nenhuma alteração encontrada na entrada padrão (cabeçalho vazio e nenhum campo preenchido).",
            proximo="tarefas trocar --help",
            fatos={"campo": "stdin"},
        )
    return payload


def normalizar_num_tarefa(
    valor: Any, *, ato: str, campo: str = "tarefa", permitir_nulo: bool = False
) -> int | None:
    """Aceita inteiro positivo, `t<n>` ou `<card>.t<n>` e devolve o número inteiro da tarefa."""
    if valor is None:
        if permitir_nulo:
            return None
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde=f"tarefas {ato}",
            recebido="null",
            regra="verbo:tarefas#o-documento",
            cura=f"Em '{campo}', informe o número da tarefa (ex.: 1, t1 ou <card>.t1).",
            proximo=f"tarefas {ato} --help",
            fatos={"campo": campo, "valor": "null", "validos": "inteiro >= 1 ou t<n>"},
        )
    if isinstance(valor, bool):
        num = 0
    elif isinstance(valor, int):
        num = valor
    elif isinstance(valor, str):
        m = _RE_NUM_TAREFA.fullmatch(valor.strip().lstrip("#").strip())
        num = int(m.group(1)) if m else 0
    else:
        num = 0
    if num < 1:
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde=f"tarefas {ato}",
            recebido=str(valor),
            regra="verbo:tarefas#o-documento",
            cura=f"Em '{campo}', informe o número da tarefa (inteiro a partir de 1, ex.: 1, t1 ou <card>.t1).",
            proximo=f"tarefas {ato} --help",
            fatos={"campo": campo, "valor": str(valor), "validos": "inteiro >= 1 ou t<n>"},
        )
    return num


def montar_payload_trocar_tarefa(texto_stdin: str) -> dict[str, Any]:
    """Monta `EdicaoDeTarefa` (sem `operacao`) a partir do documento em stdin."""
    if not texto_stdin or not texto_stdin.strip():
        raise Recusa(
            2,
            "argumento-ausente",
            onde="tarefas trocar",
            recebido="",
            regra="verbo:tarefas#trocar",
            cura="Entrada vazia recusada. Envie os dados que mudam e/ou o texto da tarefa.",
            proximo="tarefas trocar --help",
            fatos={"campo": "stdin"},
        )
    dados, corpo, _ = separar_documento(texto_stdin, ato="trocar")
    _validar_chaves_conhecidas(dados, _CAMPOS_YAML_TROCAR_TAREFA, ato="trocar", contexto="tarefa")
    payload: dict[str, Any] = {}
    if "titulo" in dados and dados["titulo"] is not None:
        payload["titulo"] = _normalizar_texto_escalar(dados["titulo"], campo="titulo", ato="trocar")
    if "com_quem_esta" in dados:
        payload["com_quem_esta"] = _normalizar_texto_escalar(
            dados["com_quem_esta"], campo="com_quem_esta", ato="trocar"
        )
    if corpo.strip():
        payload["texto"] = corpo.strip()
    if not payload:
        raise Recusa(
            2,
            "argumento-ausente",
            onde="tarefas trocar",
            recebido="",
            regra="verbo:tarefas#trocar",
            cura="Nenhuma alteração encontrada para a tarefa na entrada padrão.",
            proximo="tarefas trocar --help",
            fatos={"campo": "stdin"},
        )
    return payload


def montar_payload_trocar_insumo(texto_stdin: str) -> dict[str, Any]:
    """Monta `EdicaoDeRascunho` (sem `operacao`) a partir do documento em stdin."""
    if not texto_stdin or not texto_stdin.strip():
        raise Recusa(
            2,
            "argumento-ausente",
            onde="tarefas trocar",
            recebido="",
            regra="verbo:tarefas#trocar",
            cura="Entrada vazia recusada. Envie os dados que mudam e/ou o texto novo do rascunho.",
            proximo="tarefas trocar --help",
            fatos={"campo": "stdin"},
        )
    dados, corpo, _ = separar_documento(texto_stdin, ato="trocar")
    _validar_chaves_conhecidas(dados, _CAMPOS_YAML_TROCAR_INSUMO, ato="trocar", contexto="insumo")
    payload: dict[str, Any] = {}
    for c in ("titulo", "vira", "posicao", "com_quem_esta"):
        if c in dados:
            payload[c] = _normalizar_texto_escalar(dados[c], campo=c, ato="trocar")
    if "tarefa" in dados:
        payload["tarefa"] = normalizar_num_tarefa(dados["tarefa"], ato="trocar", permitir_nulo=True)
    if "alvos" in dados:
        payload["alvos"] = [
            validar_chave_inteira(x, campo="alvos", ato="trocar")
            for x in _como_lista_str(dados["alvos"], campo="alvos", ato="trocar")
        ]
    if "gera" in dados:
        payload["gera"] = [
            validar_chave_inteira(x, campo="gera", ato="trocar", aceita_classe_solta=True)
            for x in _como_lista_str(dados["gera"], campo="gera", ato="trocar")
        ]
    if "destinos" in dados:
        payload["destinos"] = [
            validar_chave_inteira(x, campo="destinos", ato="trocar")
            for x in _como_lista_str(dados["destinos"], campo="destinos", ato="trocar")
        ]
    if corpo.strip():
        payload["texto"] = corpo.strip()
    if not payload:
        raise Recusa(
            2,
            "argumento-ausente",
            onde="tarefas trocar",
            recebido="",
            regra="verbo:tarefas#trocar",
            cura="Nenhuma alteração encontrada para o rascunho na entrada padrão.",
            proximo="tarefas trocar --help",
            fatos={"campo": "stdin"},
        )
    return payload


def analisar_trecho_json(texto_stdin: str, *, ato: str = "trocar") -> tuple[str, str]:
    """Valida a entrada JSON `{"antes": "...", "depois": "..."}` de `--formato trecho`."""
    if not texto_stdin or not texto_stdin.strip():
        raise Recusa(
            2,
            "argumento-ausente",
            onde=f"tarefas {ato}",
            recebido="",
            regra="verbo:tarefas#trocar",
            cura='Com --formato trecho, envie JSON {"antes": "...", "depois": "..."} na entrada padrão.',
            proximo=f"tarefas {ato} --help",
            fatos={"campo": "stdin", "esperado": '{"antes": "...", "depois": "..."}'},
        )
    try:
        doc = json.loads(texto_stdin)
    except ValueError as exc:
        raise Recusa(
            2,
            "argumento-invalido",
            onde=f"tarefas {ato}",
            recebido=str(exc)[:180],
            regra="verbo:tarefas#trocar",
            cura='Com --formato trecho, a entrada padrão deve ser um JSON {"antes": "...", "depois": "..."}.',
            proximo=f"tarefas {ato} --help",
            fatos={"campo": "stdin", "detalhe": str(exc)},
        ) from exc
    if not isinstance(doc, dict):
        raise Recusa(
            2,
            "argumento-invalido",
            onde=f"tarefas {ato}",
            recebido=type(doc).__name__,
            regra="verbo:tarefas#trocar",
            cura='O JSON de --formato trecho deve ser um objeto com "antes" e "depois".',
            proximo=f"tarefas {ato} --help",
            fatos={"campo": "stdin"},
        )
    extras = [k for k in doc if k not in ("antes", "depois")]
    if extras:
        raise Recusa(
            2,
            "valor-fora-da-lista",
            onde=f"tarefas {ato}",
            recebido=", ".join(extras),
            regra="verbo:tarefas#trocar",
            cura=f"Campo(s) desconhecido(s) no JSON de trecho: {', '.join(extras)}. Aceitos: antes, depois.",
            proximo=f"tarefas {ato} --help",
            fatos={"campo": extras[0], "valor": ", ".join(extras), "validos": "antes, depois"},
        )
    antes = doc.get("antes")
    depois = doc.get("depois")
    if not isinstance(antes, str) or not antes or not isinstance(depois, str):
        raise Recusa(
            2,
            "argumento-invalido",
            onde=f"tarefas {ato}",
            recebido=json.dumps(doc, ensure_ascii=False)[:180],
            regra="verbo:tarefas#trocar",
            cura='"antes" (texto não vazio) e "depois" (texto) são obrigatórios em --formato trecho.',
            proximo=f"tarefas {ato} --help",
            fatos={"campo": "stdin", "esperado": '{"antes": "...", "depois": "..."}'},
        )
    return antes, depois


def analisar_documento_despriorizada(texto_stdin: str) -> tuple[str | None, str | None]:
    """Lê documento de `mover <card> despriorizada`: `motivo:` nos dados (→ `motivo_codigo`) + texto opcional."""
    if not texto_stdin or not texto_stdin.strip():
        return None, None
    linhas = texto_stdin.splitlines()
    if linhas[0].strip() != "---":
        raise Recusa(
            2,
            "argumento-invalido",
            onde="tarefas mover",
            recebido=linhas[0].strip(),
            regra="verbo:tarefas#mover",
            cura=(
                "Para mover a 'despriorizada', envie um documento YAML com 'motivo: <codigo>' "
                "entre linhas '---' e a explicação opcional abaixo."
            ),
            proximo="tarefas mover --help",
            fatos={"campo": "stdin", "esperado": "---\\nmotivo: <codigo>\\n---\\n<explicacao opcional>"},
        )
    dados, corpo, _ = separar_documento(texto_stdin, ato="mover")
    _validar_chaves_conhecidas(dados, frozenset({"motivo"}), ato="mover", contexto="mover despriorizada")
    motivo_codigo = _normalizar_texto_escalar(dados.get("motivo"), campo="motivo", ato="mover")
    explicacao = corpo.strip() or None
    return motivo_codigo, explicacao


def analisar_destinos_integracao(texto_stdin: str) -> list[str]:
    """Lê chaves de destino (uma por linha) da entrada padrão de `encerrar insumo:<n> integrado`."""
    destinos: list[str] = []
    for linha in (texto_stdin or "").splitlines():
        limpa = linha.strip()
        if not limpa or limpa.startswith("#"):
            continue
        destinos.append(validar_chave_inteira(limpa, campo="destinos", ato="encerrar"))
    return destinos
