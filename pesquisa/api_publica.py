"""Executor e validadores de APIs públicas por catálogo versionado (2026.4473.r9, r14).

Regra fechada:
  - Só consulta endpoints declarados em `catalogo_api.yaml` (sem URL livre);
  - Toda URL do catálogo deve ser `https`, e chave identificada é permitida
    exclusivamente para hosts `gov.br` (catálogo irregular invalida todas as chamadas);
  - GraphQL validado pelo parser `graphql-core` (somente query única, sem fragmentos
    nomeados, profundidade <= 8, campos <= 300);
  - SPARQL validado pelo parser `rdflib` (somente SELECT/ASK/CONSTRUCT/DESCRIBE,
    sem SERVICE nem FROM);
  - JSON validado pelo schema de campos do endpoint;
  - Sem redirecionamentos, sob o transporte da guarda única, com tetos de 16 KiB
    de corpo, 10 MiB de resposta, 100 chamadas por endpoint por trabalho e 1 s
    entre chamadas ao mesmo endpoint;
  - Credenciais do gov.br vão somente em cabeçalho e são redigidas (`[redigido]`)
    antes de qualquer gravação ou retorno.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode, urlsplit

from . import guarda
from . import manifesto as M
from .envelope import FalhaFonte, UsoInvalido
from .prazo import CONEXAO_S, Relogio, com_prazo

if TYPE_CHECKING:
    from .memoria import RegistroTrabalho

CAMINHO_CATALOGO_PADRAO = Path(__file__).resolve().parent / "catalogo_api.yaml"
TETO_CORPO_BYTES = 16 * 1024
TETO_RESPOSTA_BYTES = 10 * 1024 * 1024
TETO_CHAMADAS_TRABALHO = 100
INTERVALO_ENDPOINT_S = 1.0
MAX_PROFUNDIDADE_GRAPHQL = 8
MAX_CAMPOS_GRAPHQL = 300
MAX_CHARS_PADRAO = 6000

_TIPOS_API = frozenset({"graphql", "sparql", "json"})
_METODOS_API = frozenset({"GET", "POST"})
_CODIGOS_REDIRECT = frozenset({301, 302, 303, 307, 308})
_HTTP_OK_MIN = 200
_HTTP_OK_MAX = 300
_MIN_PARTES_SPARQL = 2
_SPARQL_PERMITIDOS = frozenset({"SelectQuery", "AskQuery", "ConstructQuery", "DescribeQuery"})


@dataclass(frozen=True)
class EndpointCatalogo:
    """Definição validada de um endpoint público somente-leitura."""

    id: str
    tipo: str
    url: str
    metodo: str
    descricao: str
    campos: dict[str, dict[str, Any]] = field(default_factory=dict)
    chave_cabecalho: str | None = None
    chave_credencial: str | None = None
    teto_corpo_bytes: int = TETO_CORPO_BYTES
    teto_resposta_bytes: int = TETO_RESPOSTA_BYTES
    teto_chamadas: int = TETO_CHAMADAS_TRABALHO
    intervalo_s: float = INTERVALO_ENDPOINT_S

    @property
    def exige_chave(self) -> bool:
        return bool(self.chave_cabecalho and self.chave_credencial)


@dataclass(frozen=True)
class CatalogoApi:
    """Catálogo versionado já validado."""

    versao: str
    endpoints: dict[str, EndpointCatalogo]


@dataclass(frozen=True)
class OpcoesExecucaoApi:
    """Dependências opcionais de execução para injeção e testes."""

    memoria: RegistroTrabalho | None = None
    relogio: Relogio | None = None
    caminho_catalogo: Path | None = None
    transport: Any | None = None
    guarda_resolvedor: guarda.Resolvedor | None = None
    ler_credencial: Callable[[str], str | None] | None = None


_CACHE_CATALOGO: dict[Path, CatalogoApi] = {}
_LOCK_CATALOGO = threading.Lock()


class _ControladorIntervaloApi:
    """Garante intervalo mínimo entre chamadas ao mesmo endpoint no processo."""

    def __init__(
        self,
        *,
        relogio: Callable[[], float] = time.monotonic,
        dormir: Callable[[float], None] = time.sleep,
    ) -> None:
        self._relogio = relogio
        self._dormir = dormir
        self._lock = threading.Lock()
        self._ultimo: dict[str, float] = {}

    def aguardar(self, endpoint_id: str, intervalo_s: float) -> None:
        espera = 0.0
        with self._lock:
            agora = self._relogio()
            anterior = self._ultimo.get(endpoint_id)
            if anterior is not None:
                falta = intervalo_s - (agora - anterior)
                if falta > 0:
                    espera = falta
            self._ultimo[endpoint_id] = agora + espera
        if espera > 0:
            self._dormir(espera)


_INTERVALO_GLOBAL = _ControladorIntervaloApi()


def _validar_chave_endpoint(ep_id: str, host: str, chave_cfg: Any) -> tuple[str | None, str | None]:
    if chave_cfg is None:
        return None, None
    if not isinstance(chave_cfg, dict):
        raise FalhaFonte("catalogo-invalido", detalhe=f"chave-malformada:{ep_id}")
    if not guarda._eh_govbr(host):
        raise FalhaFonte("catalogo-invalido", detalhe=f"chave-fora-govbr:{ep_id}")
    chave_cab = str(chave_cfg.get("cabecalho") or "").strip()
    chave_cred = str(chave_cfg.get("credencial") or "").strip()
    if not chave_cab or not chave_cred:
        raise FalhaFonte("catalogo-invalido", detalhe=f"chave-incompleta:{ep_id}")
    return chave_cab, chave_cred


def _validar_entrada_endpoint(item: Any) -> EndpointCatalogo:
    if not isinstance(item, dict):
        raise FalhaFonte("catalogo-invalido", detalhe="endpoint-nao-eh-objeto")
    ep_id = str(item.get("id") or "").strip()
    tipo = str(item.get("tipo") or "").strip().lower()
    url = str(item.get("url") or "").strip()
    metodo = str(item.get("metodo") or "").strip().upper()
    descricao = str(item.get("descricao") or "").strip()
    if not ep_id or tipo not in _TIPOS_API or metodo not in _METODOS_API:
        raise FalhaFonte("catalogo-invalido", detalhe=f"endpoint-malformado:{ep_id or 'sem-id'}")
    partes = urlsplit(url)
    host = (partes.hostname or "").strip().lower()
    if (partes.scheme or "").lower() != "https" or not host:
        raise FalhaFonte("catalogo-invalido", detalhe=f"url-sem-https:{ep_id}")
    chave_cab, chave_cred = _validar_chave_endpoint(ep_id, host, item.get("chave"))
    campos = item.get("campos") or {}
    tetos = item.get("tetos") or {}
    if not isinstance(campos, dict) or not isinstance(tetos, dict):
        raise FalhaFonte("catalogo-invalido", detalhe=f"schema-invalido:{ep_id}")
    return EndpointCatalogo(
        id=ep_id,
        tipo=tipo,
        url=url,
        metodo=metodo,
        descricao=descricao,
        campos=dict(campos),
        chave_cabecalho=chave_cab,
        chave_credencial=chave_cred,
        teto_corpo_bytes=min(TETO_CORPO_BYTES, int(tetos.get("corpo_bytes", TETO_CORPO_BYTES))),
        teto_resposta_bytes=min(TETO_RESPOSTA_BYTES, int(tetos.get("resposta_bytes", TETO_RESPOSTA_BYTES))),
        teto_chamadas=min(TETO_CHAMADAS_TRABALHO, int(tetos.get("chamadas", TETO_CHAMADAS_TRABALHO))),
        intervalo_s=max(INTERVALO_ENDPOINT_S, float(tetos.get("intervalo_s", INTERVALO_ENDPOINT_S))),
    )


def carregar_catalogo(caminho: Path | None = None, *, forcar: bool = False) -> CatalogoApi:
    """Lê e valida o catálogo versionado (falha fechada em qualquer irregularidade)."""
    import yaml

    arq = (caminho or CAMINHO_CATALOGO_PADRAO).resolve()
    if not forcar:
        with _LOCK_CATALOGO:
            if arq in _CACHE_CATALOGO:
                return _CACHE_CATALOGO[arq]
    try:
        bruto = yaml.safe_load(arq.read_text(encoding="utf-8"))
    except Exception as exc:
        raise FalhaFonte("catalogo-invalido", detalhe=f"{type(exc).__name__}: {str(exc)[:160]}") from exc
    if not isinstance(bruto, dict):
        raise FalhaFonte("catalogo-invalido", detalhe="raiz-invalida")
    versao = str(bruto.get("versao") or "").strip()
    lista = bruto.get("endpoints")
    if not versao or not isinstance(lista, list) or not lista:
        raise FalhaFonte("catalogo-invalido", detalhe="versao-ou-endpoints-ausentes")
    endpoints: dict[str, EndpointCatalogo] = {}
    for item in lista:
        ep = _validar_entrada_endpoint(item)
        if ep.id in endpoints:
            raise FalhaFonte("catalogo-invalido", detalhe=f"endpoint-duplicado:{ep.id}")
        endpoints[ep.id] = ep
    cat = CatalogoApi(versao=versao, endpoints=endpoints)
    with _LOCK_CATALOGO:
        _CACHE_CATALOGO[arq] = cat
    return cat


def redigir_segredos(texto: str, segredos: Sequence[str]) -> str:
    """Substitui qualquer ocorrência de segredos conhecidos por `[redigido]`."""
    out = texto
    for seg in segredos:
        if seg:
            out = out.replace(seg, "[redigido]")
    return out


def _ler_credencial_govbr(nome_credencial: str) -> str | None:
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    if cred_dir:
        try:
            val = (Path(cred_dir) / nome_credencial).read_text(encoding="utf-8").strip()
            if val:
                return val
        except OSError:
            pass
    env_nome = "PF_API_CREDENCIAL_" + nome_credencial.upper().replace("-", "_")
    val_env = (os.environ.get(env_nome) or "").strip()
    return val_env or None


# ------------------------------------------------------------------ validadores
def _contar_selecao_graphql(selecao: Any, profundidade: int, contador: list[int]) -> None:
    from graphql.language.ast import FieldNode, FragmentSpreadNode, InlineFragmentNode

    if selecao is None:
        return
    if profundidade > MAX_PROFUNDIDADE_GRAPHQL:
        raise UsoInvalido("graphql-recusado:profundidade-acima-do-teto")
    for no in selecao.selections:
        if isinstance(no, FragmentSpreadNode):
            raise UsoInvalido("graphql-recusado:fragmento-nomeado")
        if isinstance(no, InlineFragmentNode):
            _contar_selecao_graphql(no.selection_set, profundidade, contador)
            continue
        if isinstance(no, FieldNode):
            contador[0] += 1
            if contador[0] > MAX_CAMPOS_GRAPHQL:
                raise UsoInvalido("graphql-recusado:campos-acima-do-teto")
            if no.selection_set is not None:
                _contar_selecao_graphql(no.selection_set, profundidade + 1, contador)


def validar_graphql(consulta: str) -> None:
    """Valida GraphQL somente-leitura via `graphql-core`."""
    from graphql import GraphQLError, parse
    from graphql.language.ast import FragmentDefinitionNode, OperationDefinitionNode, OperationType

    texto = (consulta or "").strip()
    if not texto:
        raise UsoInvalido("graphql-recusado:consulta-vazia")
    try:
        doc = parse(texto)
    except GraphQLError as exc:
        raise UsoInvalido(f"graphql-recusado:sintaxe-invalida:{str(exc)[:120]}") from exc

    operacoes: list[OperationDefinitionNode] = []
    for defn in doc.definitions:
        if isinstance(defn, FragmentDefinitionNode):
            raise UsoInvalido("graphql-recusado:fragmento-nomeado")
        if isinstance(defn, OperationDefinitionNode):
            operacoes.append(defn)
        else:
            raise UsoInvalido("graphql-recusado:definicao-nao-permitida")
    if len(operacoes) != 1:
        raise UsoInvalido("graphql-recusado:operacoes-multiplas")
    op = operacoes[0]
    if op.operation != OperationType.QUERY:
        raise UsoInvalido("graphql-recusado:mutacao-ou-assinatura")
    _contar_selecao_graphql(op.selection_set, 1, [0])


def _varrer_arvore_sparql(no: Any) -> None:
    nome = getattr(no, "name", None)
    if nome == "ServiceGraphPattern":
        raise UsoInvalido("sparql-recusado:federacao-service")
    if nome == "DatasetClause":
        raise UsoInvalido("sparql-recusado:dataset-from")
    if isinstance(no, dict):
        for val in no.values():
            _varrer_arvore_sparql(val)
        return
    if isinstance(no, (list, tuple)):
        for item in no:
            _varrer_arvore_sparql(item)


def validar_sparql(consulta: str) -> None:
    """Valida SPARQL somente-leitura via parser do `rdflib`."""
    from rdflib.plugins.sparql.parser import parseQuery

    texto = (consulta or "").strip()
    if not texto:
        raise UsoInvalido("sparql-recusado:consulta-vazia")
    try:
        arvore = parseQuery(texto)
    except Exception as exc:
        raise UsoInvalido(f"sparql-recusado:sintaxe-invalida:{str(exc)[:120]}") from exc

    if len(arvore) < _MIN_PARTES_SPARQL:
        raise UsoInvalido("sparql-recusado:consulta-incompleta")
    tipo_q = getattr(arvore[1], "name", None)
    if tipo_q not in _SPARQL_PERMITIDOS:
        raise UsoInvalido("sparql-recusado:operacao-nao-permitida")
    _varrer_arvore_sparql(arvore)


def _checar_tipo_campo(nome: str, valor: Any, tipo: str) -> None:
    ok_por_tipo = {
        "str": isinstance(valor, str),
        "int": isinstance(valor, int) and not isinstance(valor, bool),
        "bool": isinstance(valor, bool),
        "float": isinstance(valor, (int, float)) and not isinstance(valor, bool),
    }
    if tipo in ok_por_tipo and not ok_por_tipo[tipo]:
        raise UsoInvalido(f"filtro-recusado:{nome}")


def _validar_valor_campo(nome: str, valor: Any, regra: Mapping[str, Any]) -> Any:
    tipo = str(regra.get("tipo") or "str")
    _checar_tipo_campo(nome, valor, tipo)
    maximo = regra.get("maximo")
    if maximo is not None:
        if tipo == "str" and len(valor) > int(maximo):
            raise UsoInvalido(f"filtro-recusado:{nome}")
        if tipo in ("int", "float") and float(valor) > float(maximo):
            raise UsoInvalido(f"filtro-recusado:{nome}")
    valores = regra.get("valores")
    if valores is not None and valor not in valores:
        raise UsoInvalido(f"filtro-recusado:{nome}")
    return valor


def validar_filtro_json(
    filtro: Mapping[str, Any] | None, schema_campos: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """Valida filtro JSON contra os campos declarados no catálogo do endpoint."""
    if filtro is None:
        return {}
    if not isinstance(filtro, Mapping):
        raise UsoInvalido("filtro-recusado:estrutura")
    validado: dict[str, Any] = {}
    for k, v in filtro.items():
        if k not in schema_campos:
            raise UsoInvalido(f"filtro-recusado:{k}")
        validado[k] = _validar_valor_campo(k, v, schema_campos[k])
    return validado


# ------------------------------------------------------------------ listagem e consulta
def listar_endpoints(*, caminho_catalogo: Path | None = None) -> dict[str, Any]:
    """Devolve versão do catálogo e resumo dos endpoints públicos catalogados."""
    cat = carregar_catalogo(caminho_catalogo)
    itens = [
        {
            "id": ep.id,
            "tipo": ep.tipo,
            "metodo": ep.metodo,
            "descricao": ep.descricao,
            "campos": ep.campos,
            "exige_chave": ep.exige_chave,
        }
        for ep in cat.endpoints.values()
    ]
    return {"versao_catalogo": cat.versao, "endpoints": itens, "total": len(itens)}


def _preparar_requisicao(
    ep: EndpointCatalogo,
    *,
    consulta: str | None,
    filtro: Mapping[str, Any] | None,
    variaveis: Mapping[str, Any] | None,
) -> tuple[str, bytes | None, dict[str, str], str]:
    headers = {"User-Agent": M.UA, "Accept": "application/json"}
    if ep.tipo == "graphql":
        q = (consulta or "").strip()
        validar_graphql(q)
        payload: dict[str, Any] = {"query": q}
        if variaveis:
            if not isinstance(variaveis, Mapping):
                raise UsoInvalido("variaveis-invalidas")
            payload["variables"] = dict(variaveis)
        corpo = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if len(corpo) > ep.teto_corpo_bytes:
            raise UsoInvalido("corpo-acima-do-teto")
        headers["Content-Type"] = "application/json; charset=utf-8"
        return ep.url, corpo, headers, M.sha256_bytes(corpo)

    if ep.tipo == "sparql":
        q = (consulta or "").strip()
        validar_sparql(q)
        corpo = urlencode({"query": q}).encode("utf-8")
        if len(corpo) > ep.teto_corpo_bytes:
            raise UsoInvalido("corpo-acima-do-teto")
        headers["Accept"] = "application/sparql-results+json, application/json"
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=utf-8"
        return ep.url, corpo, headers, M.sha256_bytes(corpo)

    validado = validar_filtro_json(filtro, ep.campos)
    if ep.metodo == "GET":
        qs = urlencode(validado)
        if len(qs.encode("utf-8")) > ep.teto_corpo_bytes:
            raise UsoInvalido("corpo-acima-do-teto")
        url_final = f"{ep.url}?{qs}" if qs else ep.url
        return url_final, None, headers, M.sha256_texto(qs)
    corpo = json.dumps(validado, ensure_ascii=False).encode("utf-8")
    if len(corpo) > ep.teto_corpo_bytes:
        raise UsoInvalido("corpo-acima-do-teto")
    headers["Content-Type"] = "application/json; charset=utf-8"
    return ep.url, corpo, headers, M.sha256_bytes(corpo)


def _executar_http_api(
    ep: EndpointCatalogo,
    req_info: tuple[str, bytes | None, dict[str, str]],
    trab: M.Trabalho,
    opc: OpcoesExecucaoApi,
) -> tuple[int, bytes]:
    import httpx

    url_req, corpo_req, headers = req_info
    rel = opc.relogio or Relogio()
    transp = opc.transport or guarda.criar_transporte_guarda(
        resolvedor=opc.guarda_resolvedor,
        registrar_conexao=trab.grava_conexao,
        trabalho=trab.slug,
        origem="api",
    )

    def _fazer() -> tuple[int, bytes]:
        prazo = max(1.0, rel.resta())
        try:
            with (
                httpx.Client(
                    timeout=httpx.Timeout(prazo, connect=min(CONEXAO_S, prazo)),
                    follow_redirects=False,
                    trust_env=False,
                    transport=transp,
                    headers=headers,
                ) as cli,
                cli.stream(ep.metodo, url_req, content=corpo_req) as r,
            ):
                if r.status_code in _CODIGOS_REDIRECT:
                    raise FalhaFonte("api-redirecionou", status=r.status_code)
                buf = bytearray()
                for pedaco in r.iter_bytes():
                    buf.extend(pedaco)
                    if len(buf) > ep.teto_resposta_bytes:
                        raise FalhaFonte("resposta-acima-do-teto", teto=ep.teto_resposta_bytes)
                return r.status_code, bytes(buf)
        except guarda.UrlRecusada as rec:
            raise FalhaFonte(f"guarda-de-rede:{rec.causa}") from rec
        except httpx.TimeoutException as exc:
            raise FalhaFonte("timeout", onde="api", detalhe=str(exc)[:160]) from exc
        except httpx.HTTPError as exc:
            raise FalhaFonte(f"rede:{type(exc).__name__}", detalhe=str(exc)[:160]) from exc

    return com_prazo(_fazer, rel.resta(), onde="api")


def _injetar_credencial_govbr(
    ep: EndpointCatalogo,
    cat: CatalogoApi,
    sha_consulta: str,
    trab: M.Trabalho,
    opc: OpcoesExecucaoApi,
) -> tuple[dict[str, str], list[str]]:
    if not (ep.exige_chave and ep.chave_cabecalho and ep.chave_credencial):
        return {}, []
    leitor = opc.ler_credencial or _ler_credencial_govbr
    valor_chave = leitor(ep.chave_credencial)
    if not valor_chave:
        trab.grava_linha(
            {
                "ato": "api", "acao": "consultar", "endpoint": ep.id, "alvo": ep.id,
                "versao_catalogo": cat.versao, "tipo_api": ep.tipo,
                "sha256_consulta": sha_consulta, "nao_achado": True, "falha": True,
                "causa": "chave-ausente",
            }
        )
        raise FalhaFonte("chave-ausente", endpoint=ep.id, credencial=ep.chave_credencial)
    return {ep.chave_cabecalho: valor_chave}, [valor_chave]


def _registrar_falha_api(
    ep: EndpointCatalogo,
    cat: CatalogoApi,
    sha_consulta: str,
    trab: M.Trabalho,
    *,
    causa: str,
    extra: dict[str, Any],
) -> FalhaFonte:
    linha_err = trab.grava_linha(
        {
            "ato": "api", "acao": "consultar", "endpoint": ep.id, "alvo": ep.id,
            "versao_catalogo": cat.versao, "tipo_api": ep.tipo,
            "sha256_consulta": sha_consulta, "nao_achado": True, "falha": True,
            "causa": causa, **({k: extra[k] for k in ("status", "sha256", "bytes") if k in extra}),
        }
    )
    out_extra = dict(extra)
    ref_err = trab.ref_manifesto(linha_err)
    if ref_err is not None:
        out_extra["manifesto"] = ref_err
    return FalhaFonte(causa, endpoint=ep.id, **out_extra)


def consultar_endpoint(
    endpoint_id: str,
    trab: M.Trabalho,
    *,
    consulta: str | None = None,
    filtro: Mapping[str, Any] | None = None,
    variaveis: Mapping[str, Any] | None = None,
    url_livre: str | None = None,
    max_chars: int = MAX_CHARS_PADRAO,
    offset: int = 0,
    custodia: bool = False,
    opcoes: OpcoesExecucaoApi | None = None,
) -> dict[str, Any]:
    """Consulta um endpoint catalogado com validação estrita, redação e manifesto."""
    if url_livre:
        raise UsoInvalido("url-livre-recusada")
    opc = opcoes or OpcoesExecucaoApi()
    cat = carregar_catalogo(opc.caminho_catalogo)
    ep = cat.endpoints.get((endpoint_id or "").strip())
    if ep is None:
        raise UsoInvalido("endpoint-fora-do-catalogo")

    url_req, corpo_req, headers, sha_consulta = _preparar_requisicao(
        ep, consulta=consulta, filtro=filtro, variaveis=variaveis
    )
    if opc.memoria is not None and opc.memoria.registrar_chamada_api(ep.id, teto=ep.teto_chamadas) is None:
        raise UsoInvalido("teto-de-chamadas")

    cab_chave, segredos = _injetar_credencial_govbr(ep, cat, sha_consulta, trab, opc)
    headers.update(cab_chave)
    _INTERVALO_GLOBAL.aguardar(ep.id, ep.intervalo_s)

    try:
        status, bruto = _executar_http_api(ep, (url_req, corpo_req, headers), trab, opc)
    except FalhaFonte as exc:
        causa_limpa = redigir_segredos(exc.causa, segredos)
        extra_limpo = {
            k: redigir_segredos(v, segredos) if isinstance(v, str) else v
            for k, v in exc.extra.items()
        }
        raise _registrar_falha_api(ep, cat, sha_consulta, trab, causa=causa_limpa, extra=extra_limpo) from exc

    texto_limpo = redigir_segredos(bruto.decode("utf-8", "replace"), segredos)
    bruto_limpo = texto_limpo.encode("utf-8")
    sha_resp = M.sha256_bytes(bruto_limpo)
    if not (_HTTP_OK_MIN <= status < _HTTP_OK_MAX):
        raise _registrar_falha_api(
            ep, cat, sha_consulta, trab,
            causa=f"status-{status}",
            extra={"status": status, "sha256": sha_resp, "bytes": len(bruto_limpo)},
        )

    com_custodia = bool(custodia and trab.custodia)
    n = trab.proximo_n() if com_custodia else None
    p_bruto = trab.guarda_bruto(n, bruto_limpo, "json") if (com_custodia and n is not None) else None
    if com_custodia and n is not None:
        trab.guarda_derivado(n, texto_limpo, "md")

    linha_dados: dict[str, Any] = {
        "ato": "api", "acao": "consultar", "endpoint": ep.id, "alvo": ep.id,
        "versao_catalogo": cat.versao, "tipo_api": ep.tipo, "status": status,
        "sha256_consulta": sha_consulta, "sha256": sha_resp, "bytes": len(bruto_limpo),
        "nao_achado": False,
    }
    if n is not None:
        linha_dados["n"] = n
    if p_bruto is not None:
        linha_dados["bruto"] = str(p_bruto)
    linha_idx = trab.grava_linha(linha_dados)

    chars_total = len(texto_limpo)
    janela = texto_limpo[offset : offset + max_chars]
    truncado = (offset + max_chars) < chars_total
    out: dict[str, Any] = {
        "endpoint": ep.id, "tipo_api": ep.tipo, "versao_catalogo": cat.versao,
        "status": status, "sha256_consulta": sha_consulta, "sha256": sha_resp,
        "bytes": len(bruto_limpo), "conteudo": janela, "chars_total": chars_total,
        "truncado": truncado, "next_offset": (offset + max_chars) if truncado else None,
        "custodia": com_custodia,
    }
    if n is not None:
        out["n"] = n
    if p_bruto is not None:
        out["bruto"] = str(p_bruto)
    ref = trab.ref_manifesto(linha_idx)
    if ref is not None:
        out["manifesto"] = ref
    return out
