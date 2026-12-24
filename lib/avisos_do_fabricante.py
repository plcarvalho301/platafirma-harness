"""Avisos de segurança que o fabricante publica no GitHub e a versão que cada um alcança.

Cobre as dependências de `FONTES_DE_AVISOS`, que não têm registro de pacotes onde o OSV as ache.
`ler_avisos` consulta o fabricante e devolve um bloco em JSON para o retrato diário;
`confrontar_versao` diz, sem rede, quais avisos do bloco alcançam uma versão. A coleta e a
verificação chamam a mesma comparação, para que as duas deem a mesma resposta.
"""
from __future__ import annotations

import http.client
import json
import re
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

_HOST_API = "api.github.com"
_AVISOS_POR_PAGINA = 100
_TETO_PAGINAS = 20
_USER_AGENT = "avisos-do-fabricante/1"

_RE_VERSAO = re.compile(r"v?(\d+(?:\.\d+)*)", re.IGNORECASE)
_RE_CONDICAO = re.compile(r"(<=|>=|<|>|=)?\s*(v?\d+(?:\.\d+)*)", re.IGNORECASE)
_RE_GHSA = re.compile(r"GHSA(?:-[0-9a-z]{4}){3}")
_RE_PROXIMA_PAGINA = re.compile(r'<([^>]+)>;\s*rel="next"')

_GRAVIDADES: Mapping[str, str] = {
    "critical": "critica",
    "high": "alta",
    "medium": "media",
    "low": "baixa",
}


@dataclass(frozen=True, slots=True)
class FonteDeAvisos:
    """Fabricante acompanhado: o nome que a casa lê e o repositório onde ele publica."""

    nome: str
    repositorio: str


FONTES_DE_AVISOS: Mapping[str, FonteDeAvisos] = {
    "dependencia-externa:github.com:jgraph-drawio": FonteDeAvisos("draw.io", "jgraph/drawio"),
}


class ErroFabricante(RuntimeError):
    """O fabricante não respondeu ou respondeu fora do formato esperado."""


class VersaoNaoEntendida(ValueError):
    """Versão ou faixa escrita numa forma que a comparação não conhece."""


@dataclass(frozen=True, slots=True)
class AvisoQueAlcanca:
    """Aviso cuja faixa contém a versão confrontada.

    `corrigida` é a versão que resolve a falha; com `correcao_informada` falso, o fabricante não
    disse qual é, e ali está a última publicada.
    """

    identificador: str
    gravidade: str
    publicado_em: str
    endereco: str
    faixa: str
    corrigida: str
    correcao_informada: bool

    def descrever_correcao(self) -> str:
        """Oração que diz em que versão a falha se resolve."""
        if self.correcao_informada:
            return f"corrigido na {self.corrigida}"
        return f"o fabricante não diz a versão que corrige; vale a última publicada, {self.corrigida}"


@dataclass(frozen=True, slots=True)
class Confronto:
    """Resposta de uma versão contra um bloco: os avisos que a alcançam e os que não deu para ler."""

    alcancam: tuple[AvisoQueAlcanca, ...]
    nao_lidos: tuple[str, ...]


def chave_da_versao(texto: str) -> tuple[int, ...]:
    """Forma comparável da versão, com ou sem «v»; levanta `VersaoNaoEntendida` nas outras."""
    achado = _RE_VERSAO.fullmatch(texto.strip())
    if achado is None:
        raise VersaoNaoEntendida(f"versão não entendida: {texto.strip()!r}")
    partes = [int(p) for p in achado.group(1).split(".")]
    # 33.0 e 33.0.0 são a mesma versão, e tuplas de tamanhos diferentes não empatam.
    while len(partes) > 1 and partes[-1] == 0:
        partes.pop()
    return tuple(partes)


def faixa_contem(faixa: str, versao: str) -> bool:
    """Diz se `versao` cumpre todas as condições da faixa, separadas por vírgula."""
    alvo = chave_da_versao(versao)
    respostas: list[bool] = []
    for condicao in faixa.split(","):
        achado = _RE_CONDICAO.fullmatch(condicao.strip())
        if achado is None:
            raise VersaoNaoEntendida(f"faixa não entendida: {faixa!r}")
        limite = chave_da_versao(achado.group(2))
        respostas.append(
            {
                "<=": alvo <= limite,
                "<": alvo < limite,
                ">=": alvo >= limite,
                ">": alvo > limite,
                "=": alvo == limite,
            }[achado.group(1) or "="]
        )
    return all(respostas)


def _versao_corrigida(texto: str) -> str:
    """Versão que corrige, sem operador nem «v»; vazia quando o fabricante não a diz de forma legível."""
    achado = _RE_CONDICAO.fullmatch(texto.strip())
    return achado.group(2).lstrip("vV") if achado else ""


def _faixa_que_alcanca(trecho: Mapping[str, str], versao: str) -> str:
    """Faixa do trecho que contém a versão, ou vazio quando ela fica de fora."""
    faixa = trecho["faixa"]
    if not faixa:
        corrigida = _versao_corrigida(trecho["corrigida"])
        if not corrigida:
            raise VersaoNaoEntendida("aviso sem faixa e sem versão corrigida legível")
        faixa = f"< {corrigida}"
    return faixa if faixa_contem(faixa, versao) else ""


def confrontar_versao(bloco: Mapping[str, Any], versao: str) -> Confronto:
    """Separa os avisos do bloco que alcançam a versão e os que têm faixa não entendida.

    Levanta `VersaoNaoEntendida` só quando a própria `versao` não se lê.
    """
    chave_da_versao(versao)
    alcancam: list[AvisoQueAlcanca] = []
    nao_lidos: list[str] = []
    for aviso in bloco.get("avisos") or ():
        achado: tuple[str, str] | None = None
        entendido = bool(aviso["faixas"])
        for trecho in aviso["faixas"]:
            try:
                faixa = _faixa_que_alcanca(trecho, versao)
            except VersaoNaoEntendida:
                entendido = False
                continue
            if faixa and achado is None:
                achado = faixa, _versao_corrigida(trecho["corrigida"])
        if not entendido:
            nao_lidos.append(aviso["identificador"])
        if achado is not None:
            faixa, corrigida = achado
            alcancam.append(
                AvisoQueAlcanca(
                    identificador=aviso["identificador"],
                    gravidade=aviso["gravidade"],
                    publicado_em=aviso["publicado_em"],
                    endereco=aviso["endereco"],
                    faixa=faixa,
                    corrigida=corrigida or str(bloco.get("ultima_publicada") or ""),
                    correcao_informada=bool(corrigida),
                )
            )
    return Confronto(tuple(alcancam), tuple(nao_lidos))


def _exigir_host_da_api(url: str) -> str:
    partes = urllib.parse.urlsplit(url)
    if partes.scheme != "https" or partes.hostname != _HOST_API:
        raise ErroFabricante(f"endereço fora de {_HOST_API}: {url[:200]}")
    return url


def _ler_json(url: str, *, timeout_s: float) -> tuple[Any, str]:
    """Corpo em JSON e o endereço da página seguinte, vazio na última."""
    pedido = urllib.request.Request(
        _exigir_host_da_api(url),
        headers={"Accept": "application/vnd.github+json", "User-Agent": _USER_AGENT},
    )
    try:
        with urllib.request.urlopen(pedido, timeout=timeout_s) as resposta:
            _exigir_host_da_api(resposta.url)
            corpo = json.load(resposta)
            proxima = _RE_PROXIMA_PAGINA.search(resposta.headers.get("Link") or "")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise ErroFabricante(f"{url} não deu resposta legível: {exc}") from exc
    return corpo, proxima.group(1) if proxima else ""


def _ler_lista_de_avisos(repositorio: str, *, timeout_s: float) -> list[Any]:
    url = f"https://{_HOST_API}/repos/{repositorio}/security-advisories?per_page={_AVISOS_POR_PAGINA}"
    brutos: list[Any] = []
    for _ in range(_TETO_PAGINAS):
        pagina, proxima = _ler_json(url, timeout_s=timeout_s)
        if not isinstance(pagina, list):
            raise ErroFabricante("a lista de avisos veio fora do formato")
        brutos.extend(pagina)
        if len(pagina) < _AVISOS_POR_PAGINA or not proxima:
            return brutos
        url = proxima
    raise ErroFabricante(f"a lista passou de {_TETO_PAGINAS} páginas e não foi lida até o fim")


def _normalizar_aviso(bruto: Any, repositorio: str) -> dict[str, Any] | None:
    """Aviso nos campos que o bloco guarda, ou None quando o fabricante o retirou."""
    if not isinstance(bruto, Mapping):
        raise ErroFabricante("um aviso veio fora do formato")
    if bruto.get("withdrawn_at"):
        return None
    identificador = str(bruto.get("ghsa_id") or "")
    trechos = bruto.get("vulnerabilities") or []
    if _RE_GHSA.fullmatch(identificador) is None or not isinstance(trechos, list):
        raise ErroFabricante("um aviso veio sem identificador ou sem a lista de faixas")
    return {
        "identificador": identificador,
        "gravidade": _GRAVIDADES.get(str(bruto.get("severity") or "").lower(), ""),
        "publicado_em": str(bruto.get("published_at") or ""),
        "endereco": f"https://github.com/{repositorio}/security/advisories/{identificador}",
        "faixas": [
            {
                "faixa": str(t.get("vulnerable_version_range") or "").strip(),
                "corrigida": str(t.get("patched_versions") or "").strip(),
            }
            for t in trechos
            if isinstance(t, Mapping)
        ],
    }


def _ler_ultima_publicada(repositorio: str, *, timeout_s: float) -> tuple[str, str]:
    dados, _ = _ler_json(
        f"https://{_HOST_API}/repos/{repositorio}/releases/latest", timeout_s=timeout_s
    )
    etiqueta = str(dados.get("tag_name") or "") if isinstance(dados, Mapping) else ""
    if _RE_VERSAO.fullmatch(etiqueta) is None:
        raise ErroFabricante("a última versão publicada veio fora do formato")
    return etiqueta.lstrip("vV"), str(dados.get("published_at") or "")


def ler_avisos(fonte: FonteDeAvisos, *, timeout_s: float, agora: datetime | None = None) -> dict[str, Any]:
    """Lê no fabricante a última versão e os avisos em vigor e devolve o bloco do retrato.

    Não levanta erro de rede nem de formato: o bloco sai com `lido_em` vazio e a causa em
    `motivo`, para que a falha de um fabricante não derrube a coleta dos outros.
    """
    bloco: dict[str, Any] = {
        "nome": fonte.nome,
        "lido_em": "",
        "motivo": "",
        "ultima_publicada": "",
        "ultima_publicada_em": "",
        "avisos": [],
    }
    try:
        ultima, publicada_em = _ler_ultima_publicada(fonte.repositorio, timeout_s=timeout_s)
        brutos = _ler_lista_de_avisos(fonte.repositorio, timeout_s=timeout_s)
        avisos = [a for b in brutos if (a := _normalizar_aviso(b, fonte.repositorio)) is not None]
    except ErroFabricante as exc:
        return {**bloco, "motivo": str(exc)}
    return {
        **bloco,
        "lido_em": (agora or datetime.now(UTC)).astimezone(UTC).isoformat(),
        "ultima_publicada": ultima,
        "ultima_publicada_em": publicada_em,
        "avisos": avisos,
    }


def dia(momento: str) -> str:
    """Data ISO em dia/mês/ano, ou «sem data» quando ela falta ou não se lê."""
    try:
        return datetime.fromisoformat(momento).strftime("%d/%m/%Y")
    except ValueError:
        return "sem data"


def descrever_ultima_publicada(bloco: Mapping[str, Any]) -> str:
    """Oração com a última versão publicada e a data dela."""
    ultima = str(bloco.get("ultima_publicada") or "")
    if not ultima:
        return "última publicada desconhecida"
    return f"última publicada {ultima} ({dia(str(bloco.get('ultima_publicada_em') or ''))})"


def descrever_avisos(avisos: Sequence[AvisoQueAlcanca]) -> list[str]:
    """Uma linha por aviso, com gravidade, data, faixa, correção e endereço."""
    return [
        f"{a.identificador} (gravidade {a.gravidade or 'não informada'}, publicado em {dia(a.publicado_em)}): "
        f"atinge {a.faixa}; {a.descrever_correcao()} — {a.endereco}"
        for a in avisos
    ]
