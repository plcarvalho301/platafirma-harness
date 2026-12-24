"""Avisos de segurança que o fabricante publica no GitHub e a versão que cada um alcança.

Cobre as dependências de `FONTES_DE_AVISOS`, que não têm registro de pacotes onde o OSV as ache.
`ler_avisos` consulta o fabricante e devolve um bloco em JSON para o retrato diário;
`confrontar_versao` diz, sem rede, quais avisos do bloco alcançam uma versão. A coleta e a
verificação chamam a mesma comparação, para que as duas deem a mesma resposta.
`registrar_avisos` leva ao balde `achado` o que alcança a versão no ar e avisa a cadeira de TI.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_HOST_API = "api.github.com"
_AVISOS_POR_PAGINA = 100
_TETO_PAGINAS = 20
_USER_AGENT = "avisos-do-fabricante/1"
_TIMEOUT_FILA_S = 15.0
_TETO_MOTIVO = 300
# A troca de versão atravessa a quarentena, que pede exceção para a correção recém-publicada.
_CONTROLE_DA_TROCA = "controle-de-seguranca:quarentena"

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
    """Fabricante acompanhado: o nome que a casa lê e o repositório onde ele publica.

    `stack` e `raio` dizem onde a casa usa a dependência e o arquivo que prende a versão.
    """

    nome: str
    repositorio: str
    stack: str
    raio: str


FONTES_DE_AVISOS: Mapping[str, FonteDeAvisos] = {
    "dependencia-externa:github.com:jgraph-drawio": FonteDeAvisos(
        nome="draw.io",
        repositorio="jgraph/drawio",
        stack="editor-de-diagramas",
        raio="platafirma-ui@editor-de-diagramas/Dockerfile",
    ),
}


class ErroFabricante(RuntimeError):
    """O fabricante não respondeu ou respondeu fora do formato esperado."""


class ErroFila(RuntimeError):
    """A fila recusou a chamada, caiu ou passou do prazo."""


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
            return f"a correção está na {self.corrigida}"
        return f"o fabricante não diz a versão que corrige, e vale a última publicada, {self.corrigida}"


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


def montar_achado(
    aviso: AvisoQueAlcanca, fonte: FonteDeAvisos, bloco: Mapping[str, Any], versao: str
) -> dict[str, str]:
    """Campos do item do balde `achado`, com texto da casa.

    O resumo do fabricante fica de fora porque o balde recusa palavras que ele pode trazer.
    """
    sem_gravidade = "" if aviso.gravidade else " O fabricante não informou a gravidade, e o item entra como média."
    return {
        "texto": (
            f"O {fonte.nome} {versao}, que está no ar, está na faixa atingida por uma falha de segurança "
            f"publicada em {dia(aviso.publicado_em)}: {aviso.descrever_correcao()}. "
            f"Hoje: {descrever_ultima_publicada(bloco)}.{sem_gravidade}"
        ),
        "onde": f"{aviso.identificador} · {aviso.endereco} · faixa {aviso.faixa}",
        "esperado": (
            f"A TI julga se a falha alcança o uso da casa. Se alcança, a {aviso.corrigida} vai ao ar pela troca "
            f"descrita em stack:{fonte.stack}, com a exceção da quarentena se ela tiver menos de sete dias."
        ),
        "raio": fonte.raio,
        "stack": fonte.stack,
        "gravidade": aviso.gravidade or "media",
        "controle": _CONTROLE_DA_TROCA,
    }


def _chamar_fila(args: Sequence[str], *, entrada: str = "") -> str:
    """Saída de `bin/fila`; levanta `ErroFila` com a causa em qualquer saída que não seja zero."""
    raiz_bin = Path(os.environ.get("PF_BIN") or Path(__file__).resolve().parents[1] / "bin")
    # A fila gravaria a recusa dela no arquivo de desfecho de quem chamou a coleta.
    ambiente = {k: v for k, v in os.environ.items() if k != "PF_DESFECHO_ARQUIVO"}
    try:
        feito = subprocess.run(
            [str(raiz_bin / "fila"), *args],
            input=entrada,
            text=True,
            capture_output=True,
            env=ambiente,
            timeout=_TIMEOUT_FILA_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ErroFila(f"a fila passou de {_TIMEOUT_FILA_S:g} s") from exc
    except OSError as exc:
        raise ErroFila(f"a fila não executou: {exc}") from exc
    if feito.returncode != 0:
        detalhe = " ".join((feito.stderr or feito.stdout).split())[:_TETO_MOTIVO]
        raise ErroFila(f"a fila saiu {feito.returncode}: {detalhe}")
    return feito.stdout.strip()


def _ler_lugares_registrados(stack: str) -> str:
    """Campo `onde` dos itens da stack que impedem novo registro; o resolvido não impede.

    Depois de resolvido, o aviso só volta a alcançar se a casa voltar a uma versão atingida.
    """
    saida = _chamar_fila(
        ["listar", "balde", "achado", "--situacao", "todas", "--filtro", f"stack={stack}", "--json"]
    )
    try:
        itens = json.loads(saida)["itens"]
        return "\n".join(str(i["onde"]) for i in itens if i["estado"] != "resolvida")
    except (ValueError, KeyError, TypeError) as exc:
        raise ErroFila("a listagem do balde veio fora do formato") from exc


def _enviar_achado(achado: Mapping[str, str], medido_em: str) -> str:
    """Admite o item no balde e devolve a chave dele."""
    campos = [f"--{campo}={achado[campo]}" for campo in ("texto", "onde", "esperado")]
    dados = [f"--dado={campo}={achado[campo]}" for campo in ("raio", "stack", "gravidade", "controle")]
    return _chamar_fila(["enviar", "balde", "achado", f"--medido-em={medido_em}", *campos, *dados])


def _enviar_carta(chave: str, achado: Mapping[str, str], fonte: FonteDeAvisos) -> None:
    # Dentro da rotina não há cadeira, e a fila só aceita como remetente a rotina em execução.
    rotinas = [s for s in os.environ.get("PF_ROTINA_SLUGS", "").split(",") if s]
    remetente = ["--de", f"rotina:{rotinas[-1]}"] if rotinas else []
    assunto = f"Falha publicada alcança o {fonte.nome} que está no ar"
    _chamar_fila(
        ["enviar", "ti", "--tipo", "pedido", "--assunto", assunto, "--ref", chave, *remetente],
        entrada=f"{achado['texto']}\n\n{achado['esperado']}\n\nItem no balde achado: {chave}\nAviso: {achado['onde']}\n",
    )


def registrar_avisos(fonte: FonteDeAvisos, bloco: Mapping[str, Any], versao: str) -> list[dict[str, str]]:
    """Admite no balde cada aviso novo que alcança a versão no ar e envia uma carta à TI por item.

    Devolve o que ficou pendente, com o motivo, em vez de levantar erro: a rodada seguinte vê o
    balde de novo e tenta só o que não entrou.
    """
    try:
        alcancam = confrontar_versao(bloco, versao).alcancam
    except VersaoNaoEntendida:
        # Sem versão legível não há o que registrar, e a verificação acusa a ficha.
        return []
    if not alcancam:
        return []
    try:
        registrados = _ler_lugares_registrados(fonte.stack)
    except ErroFila as exc:
        motivo = f"achado não registrado, porque o balde não foi lido: {exc}"
        return [{"aviso": a.identificador, "motivo": motivo} for a in alcancam]
    pendencias: list[dict[str, str]] = []
    for aviso in alcancam:
        if aviso.identificador in registrados:
            continue
        achado = montar_achado(aviso, fonte, bloco, versao)
        falta = "achado não registrado"
        try:
            chave = _enviar_achado(achado, str(bloco["lido_em"])[:10])
            falta = f"achado {chave} registrado, mas a carta à TI não saiu"
            _enviar_carta(chave, achado, fonte)
        except ErroFila as exc:
            pendencias.append({"aviso": aviso.identificador, "motivo": f"{falta}: {exc}"})
    return pendencias


def descrever_avisos(avisos: Sequence[AvisoQueAlcanca]) -> list[str]:
    """Uma linha por aviso, com gravidade, data, faixa, correção e endereço."""
    return [
        f"{a.identificador} (gravidade {a.gravidade or 'não informada'}, publicado em {dia(a.publicado_em)}): "
        f"atinge {a.faixa}; {a.descrever_correcao()} — {a.endereco}"
        for a in avisos
    ]
