# componente: componente:verbo-repo
"""Adaptadores reais das portas `Passes` e `Mudancas` do verbo `dev` (#4499.t2).

Isolam toda comunicação externa do núcleo (`lib/dev/caminho.py` e `lib/dev/bancada.py`):
- `AdaptadorPasses`: lê vereditos do Valkey pela chave gravada por `lib/verificador/contexto.py`
  (`<sujeito>:veredito:repositorio:<repositorio>@<sha>|*`) e decisões de escape do dono em
  `var/esteira/escapes-do-dono.jsonl` (`PF_ESCAPE_REGISTRO`), falhando fechado com saída 3
  (`BuscaIndisponivel`) quando o Valkey ou o registro de escape falham.
- `AdaptadorMudancas`: lê a ficha `mudanca:<card>` e o último evento de transição dela pelo leitor
  único, e grava a ficha e cada passagem de estado pelo `ClienteEscritor` (`lib/cliente_io`), de
  forma idempotente e sem importar módulos internos de `platafirma-leitor-escritor`.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

import yaml
from cliente_io.escritor import (
    OpcoesExecucao,
    TransporteEscritor,
    executar_ato_escrever,
)
from cliente_io.escritor_borda import (
    carregar_politica,
    gerar_uuidv7,
    ler_token_descritor,
    parsear_pedido,
)
from cliente_io.escritor_tipos import ContextoEscrita, RecusaEscrita
from cliente_io.leitor import (
    ClienteLeitor,
    ContextoChamada,
    ErroClienteLeitor,
    TransporteLeitor,
)
from cliente_io.recusa import Recusa
from cliente_io.retrato import Retrato

from .bancada import _erro_recusa_escrita
from .portas import (
    BuscaIndisponivel,
    DetalheErro,
    ErroDev,
    EstadoMudanca,
    MoradaSemResposta,
    PasseGuarda,
)

_TIMEOUT_VALKEY_S = 0.5
_TIMEOUT_CONEXAO_VALKEY_S = 0.1
_SEGMENTOS_CHAVE_MIN = 3
_TTL_EXPIRADO = -2
_SAIDA_NAO_ENCONTRADO = 1
_SAIDA_DEPENDENCIA = 3
# As passagens que `shape:mudanca` declara. A Olaria confere cada uma ao gravar; aqui elas servem para
# achar os passos entre o estado vigente e o pedido.
_PASSAGENS: Mapping[EstadoMudanca | None, tuple[EstadoMudanca, ...]] = {
    None: ("escrita",),
    "escrita": ("julgada", "descartada"),
    "julgada": ("juntada", "escrita", "descartada"),
    "juntada": ("escrita", "descartada", "fechada"),
    "descartada": ("escrita",),
    "fechada": (),
}
# O card, com o ano na frente ou o sufixo da bancada atrás: `4381`, `2026.4381`, `4381-fix` e `inc-27.0001`.
# Só o ano de 2026 cai, porque as fichas daquele ano nasceram sem ele.
_RE_CARD = re.compile(r"^(?:(?:20)?26\.)?((?:(?:pe|inc|ideia)-)?(?:\d{2}\.)?\d{1,6})(?:-.*)?$")
_SQL_ESTADO = """
SELECT e.payload->>'para' AS estado
  FROM casa.ficha f
  JOIN casa.shape c ON c.uuid = f.classe AND c.slug = 'mudanca'
  JOIN casa.ficha_evento e ON e.payload->>'uso' = 'transitar' AND e.payload->>'ficha' = f.uuid::text
 WHERE f.chave_humana = $1
 ORDER BY e.ocorrido_em DESC, e.uuid DESC
"""
_ARQUIVO_ESCAPE = "escapes-do-dono.jsonl"
_MASCARA_VERSAO_UUID = ~(0xF << 76)
_BITS_VERSAO_UUIDV7 = 0x7 << 76
_MASCARA_VARIANTE_UUID = ~(0x3 << 62)
_BITS_VARIANTE_RFC4122 = 0x2 << 62


def _pedido_uuidv7(pedido: str | None, *, chave: str, para: str) -> str:
    """Deriva do pedido do ato um UUIDv7 por gravação, porque um ato pode gravar a ficha e mais de uma passagem."""
    if not pedido:
        return gerar_uuidv7()
    base = uuid.uuid5(uuid.NAMESPACE_URL, f"dev-pedido:{chave}:{para}:{pedido.strip()}").int
    ajustado = (base & _MASCARA_VERSAO_UUID) | _BITS_VERSAO_UUIDV7
    ajustado = (ajustado & _MASCARA_VARIANTE_UUID) | _BITS_VARIANTE_RFC4122
    return str(uuid.UUID(int=ajustado))


def _caminho_escape_padrao(env: Mapping[str, str]) -> Path:
    explicito = (env.get("PF_ESCAPE_REGISTRO") or "").strip()
    if explicito:
        return Path(explicito)
    instancia = Path((env.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip())
    return instancia / "var" / "esteira" / _ARQUIVO_ESCAPE


def _sujeito_ambiente(env: Mapping[str, str]) -> str:
    from verificador.contexto import sujeito_atual

    return sujeito_atual(env)


def _guarda_bate_escape(guarda: str, reg: Mapping[str, Any]) -> bool:
    alvo = guarda.strip().lower()
    g_reg = str(reg.get("guarda") or reg.get("guarda_id") or "").strip().lower()
    if not g_reg:
        return False
    return g_reg in (alvo, f"guarda:{alvo}", f"gabarito:{alvo}")


def _alvo_bate_escape(repositorio: str, sha: str, reg: Mapping[str, Any]) -> bool:
    alvo_ref = f"repositorio:{repositorio}@{sha}"
    for campo in ("quadrupla", "chave", "veredito_chave"):
        q = str(reg.get(campo) or "").strip()
        if q.startswith((alvo_ref, f"veredito:{alvo_ref}")):
            return True
    repo_reg = str(reg.get("repositorio") or "").strip()
    sha_reg = str(reg.get("sha") or reg.get("arvore_mudanca") or "").strip()
    return repo_reg == repositorio and sha_reg == sha


def _decodificar_objeto_json(texto: str, origem: str) -> dict[str, Any]:
    try:
        obj = json.loads(texto)
    except ValueError as exc:
        raise BuscaIndisponivel(f"JSON malformado em {origem}: {exc}") from exc
    if not isinstance(obj, dict):
        raise BuscaIndisponivel(f"registro inválido em {origem}: esperado objeto JSON")
    return obj


def _buscar_escape_dono(
    caminho: Path,
    guarda: str,
    repositorio: str,
    sha: str,
) -> dict[str, Any] | None:
    if not caminho.is_file():
        return None
    try:
        linhas = caminho.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise BuscaIndisponivel(f"registro de escape ilegível em {caminho}: {exc}") from exc
    encontrado: dict[str, Any] | None = None
    for bruto in linhas:
        txt = bruto.strip()
        if not txt:
            continue
        reg = _decodificar_objeto_json(txt, str(caminho))
        if reg.get("evento") != "escape-do-dono":
            continue
        if not str(reg.get("motivo") or "").strip():
            continue
        if _guarda_bate_escape(guarda, reg) and _alvo_bate_escape(repositorio, sha, reg):
            encontrado = reg
    return encontrado


def _segmento_reguas(chave: str) -> str:
    limpa = chave.split("veredito:", 1)[1] if "veredito:" in chave else chave
    partes = limpa.split("|")
    return partes[2].lower() if len(partes) >= _SEGMENTOS_CHAVE_MIN else ""


def _veredito_casa_guarda(guarda: str, chave: str, registro: Mapping[str, Any]) -> bool:
    g_norm = guarda.strip().lower()
    g_payload = str(registro.get("guarda") or "").strip().lower()
    if g_payload:
        return g_payload in (g_norm, f"guarda:{g_norm}")
    reguas = _segmento_reguas(chave)
    if g_norm == "admissao":
        return "gabarito:admissao" in reguas or "admissao" in reguas
    if g_norm == "subida":
        return "subida" in reguas or "raio" in reguas or "gabarito:subida" in reguas
    if g_norm == "sincronizacao":
        if "subida" in reguas or "raio" in reguas:
            return False
        return "sincronizacao" in reguas or "gabarito:cobertura" in reguas or "teste:" in reguas
    return g_norm in reguas


def _extrair_data_catraca(registro: Mapping[str, Any]) -> str | None:
    marca = registro.get("marca_catraca")
    if not isinstance(marca, Mapping):
        return None
    data_fim = str(marca.get("data_fim") or "").strip()
    return data_fim or None


def _combinar_vereditos(guarda: str, registros: list[dict[str, Any]]) -> PasseGuarda:
    if not registros:
        return PasseGuarda(guarda=guarda, resultado="ausente")
    for reg in registros:
        if str(reg.get("resultado") or "").strip() == "nao":
            return PasseGuarda(
                guarda=guarda,
                resultado="nao",
                motivo=str(reg.get("constatacao") or ""),
            )
    inconclusivos = [r for r in registros if str(r.get("resultado") or "").strip() == "nao-sei"]
    if inconclusivos:
        datas = [_extrair_data_catraca(r) for r in inconclusivos]
        if all(datas):
            menor = min(d for d in datas if d is not None)
            return PasseGuarda(guarda=guarda, resultado="nao-sei-na-catraca", catraca_fim=menor)
        return PasseGuarda(guarda=guarda, resultado="nao-sei")
    if all(str(r.get("resultado") or "").strip() == "sim" for r in registros):
        return PasseGuarda(guarda=guarda, resultado="sim")
    return PasseGuarda(guarda=guarda, resultado="ausente")


def _conectar_valkey(host: str, porta: int, timeout_s: float) -> Any:
    try:
        import redis
    except ImportError as exc:
        raise BuscaIndisponivel(f"cliente redis/valkey ausente: {exc}") from exc
    return redis.Redis(
        host=host,
        port=porta,
        decode_responses=True,
        socket_timeout=timeout_s,
        socket_connect_timeout=min(_TIMEOUT_CONEXAO_VALKEY_S, timeout_s),
    )


@dataclass(frozen=True, slots=True)
class ConfigAdaptadorPasses:
    """Configuração injetável do adaptador real de passes (Valkey + escapes)."""

    env: Mapping[str, str] | None = None
    cliente_valkey: Any | None = None
    caminho_escape: Path | None = None
    host: str | None = None
    porta: int | None = None
    timeout_s: float = _TIMEOUT_VALKEY_S


class AdaptadorPasses:
    """Lê passes de guarda no Valkey e decisões de escape em `escapes-do-dono.jsonl`."""

    def __init__(self, config: ConfigAdaptadorPasses | None = None) -> None:
        cfg = config if config is not None else ConfigAdaptadorPasses()
        self._env = dict(os.environ if cfg.env is None else cfg.env)
        self._cliente = cfg.cliente_valkey
        self._caminho_escape = (
            cfg.caminho_escape if cfg.caminho_escape is not None else _caminho_escape_padrao(self._env)
        )
        self._host = cfg.host or self._env.get("FILA_REDIS_HOST", "127.0.0.1")
        self._porta = int(cfg.porta or self._env.get("FILA_REDIS_PORT", "6379"))
        self._timeout_s = float(cfg.timeout_s)

    def _obter_cliente(self) -> Any:
        if self._cliente is not None:
            return self._cliente
        return _conectar_valkey(self._host, self._porta, self._timeout_s)

    def _chaves_candidatas(self, cli: Any, repositorio: str, sha: str) -> list[str]:
        sujeito = _sujeito_ambiente(self._env)
        padroes: list[str] = []
        if sujeito:
            padroes.append(f"{sujeito}:veredito:repositorio:{repositorio}@{sha}|*")
        padroes.append(f"veredito:repositorio:{repositorio}@{sha}|*")
        chaves: list[str] = []
        for padrao in padroes:
            achadas: Iterable[str] = cli.scan_iter(match=padrao)
            for k in achadas:
                chave_str = k.decode("utf-8") if isinstance(k, bytes) else str(k)
                if chave_str not in chaves:
                    chaves.append(chave_str)
            if chaves:
                break
        return chaves

    def _ler_registro_chave(self, cli: Any, chave: str) -> dict[str, Any] | None:
        if hasattr(cli, "ttl") and cli.ttl(chave) == _TTL_EXPIRADO:
            return None
        bruto = cli.get(chave)
        if not bruto:
            return None
        texto = bruto.decode("utf-8") if isinstance(bruto, bytes) else str(bruto)
        return _decodificar_objeto_json(texto, chave)

    def passe(self, guarda: str, repositorio: str, sha: str) -> PasseGuarda:
        """Consulta escape do dono e vereditos no Valkey para `(guarda, repositorio, sha)`."""
        escape = _buscar_escape_dono(self._caminho_escape, guarda, repositorio, sha)
        if escape is not None:
            return PasseGuarda(
                guarda=guarda,
                resultado="escape",
                motivo=str(escape.get("motivo") or ""),
            )
        try:
            cli = self._obter_cliente()
            chaves = self._chaves_candidatas(cli, repositorio, sha)
            registros: list[dict[str, Any]] = []
            for chave in chaves:
                reg = self._ler_registro_chave(cli, chave)
                if reg is not None and _veredito_casa_guarda(guarda, chave, reg):
                    registros.append(reg)
        except BuscaIndisponivel:
            raise
        except Exception as exc:
            raise BuscaIndisponivel(f"Valkey indisponível ao consultar guarda '{guarda}': {exc}") from exc
        return _combinar_vereditos(guarda, registros)


def _numero_do_card(item: str) -> str | None:
    """O número do card da bancada, ou `None` quando ela é de débito técnico ou de item da lousa."""
    casou = _RE_CARD.match(item.strip().lstrip("#").lower())
    return casou.group(1) if casou else None


def _chave_mudanca(item: str) -> str:
    return f"mudanca:{_numero_do_card(item) or item.strip().lstrip('#').lower()}"


def _passos(de: EstadoMudanca | None, para: EstadoMudanca) -> list[EstadoMudanca]:
    """O menor caminho declarado de um estado ao outro.

    Sem caminho, devolve só o destino, e a recusa vem da Olaria, que nomeia a passagem não declarada.
    """
    caminhos: list[list[EstadoMudanca]] = [[p] for p in _PASSAGENS[de]]
    vistos: set[EstadoMudanca] = set(_PASSAGENS[de])
    while caminhos:
        caminho = caminhos.pop(0)
        if caminho[-1] == para:
            return caminho
        for proximo in _PASSAGENS[caminho[-1]]:
            if proximo not in vistos:
                vistos.add(proximo)
                caminhos.append([*caminho, proximo])
    return [para]


def _objeto_da_ficha(resposta: Mapping[str, Any]) -> Mapping[str, Any] | None:
    corpo = resposta.get("conteudo") or resposta.get("ficha") or resposta.get("texto")
    if isinstance(corpo, Mapping):
        return corpo
    if isinstance(corpo, str) and corpo.strip():
        return _decodificar_objeto_json(corpo, "ficha mudanca")
    return None


def _extrair_altera(resposta: Mapping[str, Any]) -> frozenset[str]:
    """Componentes que a mudança já liga por `altera` (sentido de saída)."""
    obj = _objeto_da_ficha(resposta)
    lig = obj.get("ligacoes") if isinstance(obj, Mapping) else None
    if not isinstance(lig, Mapping):
        return frozenset()
    saida = lig.get("saida") if isinstance(lig.get("saida"), Mapping) else lig
    alvos = saida.get("altera") if isinstance(saida, Mapping) else None
    if isinstance(alvos, str):
        alvos = [alvos]
    if not isinstance(alvos, list):
        return frozenset()
    return frozenset(str(a).strip() for a in alvos if str(a).strip())


def _tratar_resposta_leitor_nao_ok(resp: Mapping[str, Any], chave: str) -> bool:
    """Trata envelope `ok: False` devolvido pelo leitor único; retorna True apenas em não-encontrado."""
    if resp.get("ok") is not False:
        return False
    saida = int(resp.get("exit_code") or 5)
    if saida == _SAIDA_NAO_ENCONTRADO:
        return True
    rec = resp.get("recusa") if isinstance(resp.get("recusa"), Mapping) else {}
    codigo = str(rec.get("codigo") or "indeterminavel")
    cura = str(rec.get("cura") or "")
    if saida == _SAIDA_DEPENDENCIA:
        raise MoradaSemResposta(cura or codigo)
    raise ErroDev(
        saida,
        codigo,
        DetalheErro(
            onde=str(rec.get("onde") or "dev mudanca"),
            recebido=str(rec.get("recebido") or chave),
            regra=str(rec.get("regra") or "Leitura da ficha mudanca recusada pelo leitor único."),
            cura=cura,
            proximo=str(rec.get("proximo") or ""),
        ),
    )


def _eh_chave_ja_existe(exc: ErroDev) -> bool:
    """Identifica recusa da Olaria quando `criar` colide com ficha `mudanca` já existente."""
    if exc.codigo == "ficha-chave-ja-existe":
        return True
    if exc.codigo != "chave-invalida":
        return False
    texto = f"{exc.detalhe.regra} {exc.detalhe.recebido} {exc.detalhe.cura}".lower()
    return "ficha-chave-ja-existe" in texto


def _yaml_da_ficha(card: str, altera: frozenset[str]) -> bytes:
    numero = _numero_do_card(card)
    ficha: dict[str, Any] = {
        "chave": _chave_mudanca(card),
        "classe": "mudanca",
        "dados": {"numero-do-card": f"card:{numero}"} if numero else {},
    }
    if altera:
        ficha["ligacoes"] = {"altera": sorted(altera)}
    return yaml.safe_dump({"fichas": [ficha]}, allow_unicode=True, sort_keys=False).encode("utf-8")


@dataclass(frozen=True, slots=True)
class ConfigAdaptadorMudancas:
    """Configuração injetável do adaptador real de fichas `mudanca`."""

    env: Mapping[str, str] | None = None
    leitor: TransporteLeitor | None = None
    escritor: TransporteEscritor | None = None
    socket_leitor: Path | None = None
    socket_escritor: Path | None = None


class AdaptadorMudancas:
    """Lê e transita fichas `mudanca` pelo `ClienteLeitor` e pelo `ClienteEscritor`."""

    def __init__(self, config: ConfigAdaptadorMudancas | None = None) -> None:
        cfg = config if config is not None else ConfigAdaptadorMudancas()
        self._env = dict(os.environ if cfg.env is None else cfg.env)
        self._leitor = cfg.leitor if cfg.leitor is not None else ClienteLeitor(cfg.socket_leitor)
        self._socket_leitor = cfg.socket_leitor
        self._escritor = cfg.escritor
        self._socket_escritor = cfg.socket_escritor

    def _cadeira(self) -> str:
        bruta = (_sujeito_ambiente(self._env) or "engenharia").strip()
        return bruta.removeprefix("claudinho-").removeprefix("claudinha-") or "engenharia"

    @cached_property
    def _token(self) -> str:
        # O descritor herdado se esgota na primeira leitura, e um ato pode gravar várias vezes.
        return ler_token_descritor()

    def _contexto_leitura(self) -> ContextoChamada:
        return ContextoChamada(
            sujeito=_sujeito_ambiente(self._env) or self._cadeira(),
            sessao_id=self._env.get("PF_SESSAO") or None,
            ordem_id=self._env.get("PF_ORDEM_ID") or None,
            verbo="busca",
        )

    def _passagens(self, card: str) -> list[EstadoMudanca]:
        """Os estados por que a mudança passou, do mais novo ao mais antigo."""
        try:
            with Retrato(socket_path=self._socket_leitor, contexto=self._contexto_leitura()) as retrato:
                linhas = retrato.consultar(_SQL_ESTADO, _chave_mudanca(card))
        except Recusa as exc:
            if exc.saida == _SAIDA_DEPENDENCIA:
                raise MoradaSemResposta(exc.cura or exc.codigo) from exc
            raise ErroDev(
                exc.saida,
                exc.codigo,
                DetalheErro(
                    onde=exc.onde,
                    recebido=exc.recebido,
                    regra=exc.regra,
                    cura=exc.cura,
                    proximo=exc.proximo,
                ),
            ) from exc
        return [linha["estado"] for linha in linhas]

    def _ler_ficha(self, card: str) -> tuple[str | None, frozenset[str]]:
        """A versão da ficha, `None` quando ela não existe, e os componentes que ela liga por `altera`."""
        chave = _chave_mudanca(card)
        try:
            resp = self._leitor.ler(self._contexto_leitura(), [chave], classe="mudanca")
        except ErroClienteLeitor as exc:
            if exc.saida == _SAIDA_NAO_ENCONTRADO:
                return None, frozenset()
            if exc.saida == _SAIDA_DEPENDENCIA:
                raise MoradaSemResposta(exc.recusa.cura or exc.recusa.codigo) from exc
            raise ErroDev(
                exc.saida,
                exc.recusa.codigo,
                DetalheErro(
                    onde=exc.recusa.onde or "dev mudanca",
                    recebido=exc.recusa.recebido,
                    regra=exc.recusa.regra,
                    cura=exc.recusa.cura,
                    proximo=exc.recusa.proximo,
                ),
            ) from exc
        except OSError as exc:
            raise MoradaSemResposta(f"leitor único sem resposta: {exc}") from exc
        if isinstance(resp, Mapping) and _tratar_resposta_leitor_nao_ok(resp, chave):
            return None, frozenset()
        # O leitor único embrulha a leitura em `resultado`; a versão e o conteúdo moram lá.
        if isinstance(resp, Mapping) and isinstance(resp.get("resultado"), Mapping):
            resp = resp["resultado"]
        versao = str(resp.get("versao_ficha") or resp.get("versao") or "").strip() or None
        return versao, _extrair_altera(resp)

    def estado(self, card: str) -> EstadoMudanca | None:
        """O estado vigente da mudança do card, ou `None` antes da primeira passagem."""
        passagens = self._passagens(card)
        return passagens[0] if passagens else None

    def ja_juntada(self, card: str) -> bool:
        """Diz se a mudança do card já passou por `juntada`, mesmo que tenha voltado à escrita."""
        return "juntada" in self._passagens(card)

    def transitar(self, card: str, para: EstadoMudanca, pedido: str | None = None) -> None:
        """Leva a mudança ao estado `para`, um evento por passagem declarada, criando a ficha se faltar."""
        atual = self.estado(card)
        if atual == para:
            return
        if atual is None and self._ler_ficha(card)[0] is None:
            self._criar_ficha(card, pedido)
        chave = _chave_mudanca(card)
        try:
            for passo in _passos(atual, para):
                pedido_id = _pedido_uuidv7(pedido, chave=chave, para=passo)
                self._escrever(card, ["transitar", "mudanca", chave, passo], None, pedido_id)
        except ErroDev:
            # Outra bancada do mesmo card pode ter gravado a passagem entre a leitura e a escrita.
            if self.estado(card) != para:
                raise

    def ligar_componentes(
        self, card: str, componentes: frozenset[str], pedido: str | None = None
    ) -> frozenset[str]:
        """Soma `componentes` à ligação `altera` da mudança e devolve o conjunto gravado."""
        versao, altera = self._ler_ficha(card)
        if versao is None:
            self.transitar(card, "escrita", pedido)
            versao, altera = self._ler_ficha(card)
        todos = altera | componentes
        if todos != altera:
            chave = _chave_mudanca(card)
            argv = ["trocar", "mudanca", chave, versao or ""]
            pedido_id = _pedido_uuidv7(pedido, chave=chave, para=",".join(sorted(todos)))
            self._escrever(card, argv, _yaml_da_ficha(card, todos), pedido_id)
        return todos

    def _criar_ficha(self, card: str, pedido: str | None) -> None:
        chave = _chave_mudanca(card)
        try:
            self._escrever(
                card,
                ["criar", "mudanca", chave],
                _yaml_da_ficha(card, frozenset()),
                _pedido_uuidv7(pedido, chave=chave, para="criar"),
            )
        except ErroDev as exc:
            if not _eh_chave_ja_existe(exc):
                raise

    def _escrever(self, card: str, argv: list[str], payload: bytes | None, pedido_id: str) -> None:
        argv_esc = [*argv, "--pedido", pedido_id]
        ctx = ContextoEscrita(
            verbo="dev",
            cadeira=self._cadeira(),
            sujeito=_sujeito_ambiente(self._env) or self._cadeira(),
            sessao_id=self._env.get("PF_SESSAO") or "",
            ordem_id=self._env.get("PF_ORDEM_ID") or self._env.get("PF_SESSAO") or "",
            card=card.strip().lstrip("#"),
            token=self._token,
        )
        try:
            if self._escritor is not None:
                ped_esc = parsear_pedido(
                    "dev", argv_esc, payload, politica=carregar_politica(), contexto=ctx
                )
                self._escritor.enviar_escrita(ped_esc, argv_esc, payload)
            else:
                executar_ato_escrever(
                    "dev",
                    argv_esc,
                    payload,
                    opcoes=OpcoesExecucao(contexto=ctx, socket_path=self._socket_escritor),
                )
        except RecusaEscrita as exc:
            if exc.erros[0].saida == _SAIDA_DEPENDENCIA:
                raise MoradaSemResposta(exc.erros[0].cura or exc.erros[0].codigo) from exc
            raise _erro_recusa_escrita(exc) from exc
