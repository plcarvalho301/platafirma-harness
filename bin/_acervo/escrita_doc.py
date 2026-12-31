# componente: componente:verbo-acervo
"""Leitura de documentos frontmatter+corpo, verbetes e formatação de escrita do verbo `acervo`."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import yaml

from leitura_atos import LISTAS_ACERVO, LISTAS_TESAURO, recusa_forma

_RE_CONCEITO = re.compile(r"^c[0-9]{5,}$")
_RE_SECAO_MD = re.compile(r"^##\s+(.+?)\s*$")
_LISTAS_ACERVO_TODAS = frozenset(
    {
        *LISTAS_ACERVO,
        "tipos-de-documento",
        "tipo_documento",
        "vinculacoes",
        "papeis-de-responsavel",
        "papel_responsavel",
        "esquemas-de-identificador",
        "esquema_identificador",
        "formatos-digitais",
        "formato_digital",
        "fontes-de-campo",
        "fonte_campo",
        "generos-de-prosa",
        "genero_prosa",
    }
)
_LISTAS_TESAURO_TODAS = frozenset(
    {
        *LISTAS_TESAURO,
        "raias",
        "papeis",
        "familias",
        "naturezas",
        "estatutos",
        "garantias",
        "tipos-de-ligacao",
        "tipo_ligacao",
        "tipos-de-lastro",
        "tipo_lastro",
        "candidatas-a-raiz",
        "candidata_raiz",
    }
)


def ler_documento(bruto: str, *, ato: str) -> tuple[dict[str, Any], str]:
    """Lê documento YAML (com ou sem `---` + corpo de texto abaixo) da entrada padrão."""
    texto = bruto.lstrip("\ufeff")
    if not texto.strip():
        raise recusa_forma(ato, "argumento-ausente", "(stdin vazio)", "A entrada padrão está vazia; envie o documento ou texto exigido.")
    linhas = texto.splitlines()
    if linhas and linhas[0].strip() == "---":
        fim = next((i for i in range(1, len(linhas)) if linhas[i].strip() == "---"), None)
        if fim is None:
            raise recusa_forma(ato, "forma-invalida", "---", "Frontmatter YAML aberto com `---` sem linha de fechamento `---`.")
        cabecalho = "\n".join(linhas[1:fim])
        corpo = "\n".join(linhas[fim + 1 :]).strip()
    else:
        cabecalho, corpo = texto, ""
    if not cabecalho.strip():
        return {}, corpo
    try:
        dados = yaml.safe_load(cabecalho)
    except yaml.YAMLError as exc:
        raise recusa_forma(ato, "forma-invalida", str(exc)[:160], "YAML inválido na entrada padrão.") from exc
    if dados is None:
        return {}, corpo
    if not isinstance(dados, dict):
        raise recusa_forma(ato, "forma-invalida", type(dados).__name__, "Os dados do documento devem ser um mapeamento YAML (chave: valor).")
    return dict(dados), corpo


def ler_texto_obrigatorio(bruto: str, *, ato: str, campo: str) -> str:
    """Exige texto não vazio na entrada padrão (motivo, frase ou prova)."""
    limpo = bruto.lstrip("\ufeff").strip()
    if not limpo:
        raise recusa_forma(ato, "argumento-ausente", "(stdin vazio)", f"A entrada padrão está vazia; informe {campo}.")
    return limpo


def _papel_secao_verbete(titulo: str) -> str:
    low = titulo.lower()
    if "parece" in low or "não é" in low or "nao e" in low or "vizinho" in low:
        return "vizinho"
    if "caso" in low or "exemplo" in low:
        return "caso"
    return "livre"


def parse_verbete_markdown(texto: str, *, ato: str) -> dict[str, Any]:
    """Extrai `abertura` e `secoes` (a partir de cabeçalhos `##`) de um verbete em Markdown."""
    limpo = texto.lstrip("\ufeff").strip()
    if not limpo:
        raise recusa_forma(ato, "argumento-ausente", "(stdin vazio)", "Envie o texto do verbete na entrada padrão.")
    if limpo.startswith("---"):
        dados, corpo = ler_documento(limpo, ato=ato)
        if "abertura" in dados:
            return dados
        limpo = corpo
    abertura_linhas: list[str] = []
    secoes: list[dict[str, Any]] = []
    titulo_atual: str | None = None
    corpo_atual: list[str] = []
    for linha in limpo.splitlines():
        m = _RE_SECAO_MD.match(linha)
        if m:
            if titulo_atual is not None:
                secoes.append(
                    {
                        "titulo": titulo_atual,
                        "papel": _papel_secao_verbete(titulo_atual),
                        "corpo": "\n".join(corpo_atual).strip(),
                    }
                )
            titulo_atual = m.group(1).strip()
            corpo_atual = []
        elif titulo_atual is None:
            abertura_linhas.append(linha)
        else:
            corpo_atual.append(linha)
    if titulo_atual is not None:
        secoes.append(
            {
                "titulo": titulo_atual,
                "papel": _papel_secao_verbete(titulo_atual),
                "corpo": "\n".join(corpo_atual).strip(),
            }
        )
    abertura = "\n".join(abertura_linhas).strip()
    if not abertura:
        raise recusa_forma(ato, "forma-invalida", "(sem abertura)", "O verbete precisa de parágrafo de abertura antes de `##`.")
    payload: dict[str, Any] = {"abertura": abertura}
    if secoes:
        payload["secoes"] = secoes
    return payload


def eh_conceito(alvo: str) -> bool:
    """Informa se a chave segue o formato de conceito do tesauro (`c00001`)."""
    return bool(_RE_CONCEITO.match(alvo.strip().lower()))


def normalizar_obra(alvo: str) -> str:
    """Remove o prefixo opcional `obra:` do endereço de uma obra."""
    limpo = alvo.strip()
    return limpo[5:] if limpo.startswith("obra:") else limpo


def normalizar_conceito(alvo: str) -> str:
    """Remove o prefixo opcional `conceito:` do endereço de um conceito."""
    limpo = alvo.strip()
    return limpo[9:].lower() if limpo.startswith("conceito:") else limpo.lower()


def resolver_lista_e_chave(alvo: str, *, ato: str) -> tuple[str, str, str]:
    """Resolve `lista:<nome>.<chave>` para `(escopo, nome_lista, chave)`."""
    bruto = alvo[6:] if alvo.startswith("lista:") else alvo
    if "." not in bruto:
        raise recusa_forma(ato, "forma-invalida", alvo, "Use `lista:<nome>.<chave>` para gravar ou apagar um valor.")
    nome, chave = bruto.split(".", 1)
    nome, chave = nome.strip(), chave.strip()
    if not nome or not chave:
        raise recusa_forma(ato, "forma-invalida", alvo, "Informe o nome da lista e a chave separados por ponto.")
    if nome in _LISTAS_ACERVO_TODAS:
        return "acervo", nome, chave
    if nome in _LISTAS_TESAURO_TODAS:
        return "tesauro", nome, chave
    raise recusa_forma(ato, "valor-fora-da-lista", nome, f"Lista «{nome}» desconhecida.", campo="lista", valor=nome)


def formatar_linha_escrita(endereco: str, acao: str, dado: Any, *, ensaio: bool = False) -> str:
    """Formata a linha fixa de retorno humano (`<endereço> · <o que aconteceu>`) com resumo conciso."""
    prefixo = "[ensaio] " if ensaio else ""
    linhas = [f"{prefixo}{endereco} · {acao}"]
    if isinstance(dado, Mapping):
        for chave in ("codigo", "titulo", "situacao", "estado", "versao", "hash", "atualizado_por", "motivo"):
            if dado.get(chave) not in (None, ""):
                linhas.append(f"  {chave}: {dado[chave]}")
        if isinstance(dado.get("impressao"), Mapping) and dado["impressao"].get("hash"):
            linhas.append(f"  impressao: {dado['impressao']['hash']}")
        if isinstance(dado.get("objetos_guarda"), list) and dado["objetos_guarda"]:
            linhas.append(f"  objetos_guarda: {', '.join(str(x) for x in dado['objetos_guarda'])}")
        if isinstance(dado.get("objetos_falhos"), list) and dado["objetos_falhos"]:
            linhas.append(f"  objetos_falhos: {len(dado['objetos_falhos'])}")
    return "\n".join(linhas) + "\n"
