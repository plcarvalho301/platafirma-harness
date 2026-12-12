# componente: componente:verbo-repo
"""Adaptadores reais das portas `Passes` e `Mudancas` do verbo `dev` (#4499.t2).

Isolam toda comunicação externa do núcleo (`lib/dev/caminho.py` e `lib/dev/bancada.py`):
- `AdaptadorPasses`: lê vereditos do Valkey pela chave gravada por `lib/verificador/contexto.py`
  (`<sujeito>:veredito:repositorio:<repositorio>@<sha>|*`) e decisões de escape do dono em
  `var/esteira/escapes-do-dono.jsonl` (`PF_ESCAPE_REGISTRO`), falhando fechado com saída 3
  (`BuscaIndisponivel`) quando o Valkey ou o registro de escape falham.
- `AdaptadorMudancas`: lê o estado da ficha `mudanca:<repositorio>:<card>` pelo `ClienteLeitor`
  e grava transições pelo `ClienteEscritor` (`lib/cliente_io`), de forma idempotente e sem
  importar módulos internos de `platafirma-leitor-escritor`.
"""
from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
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
    eh_uuidv7,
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
_ESTADOS_VALIDOS: frozenset[str] = frozenset({"escrita", "julgada", "juntada", "descartada"})
_ARQUIVO_ESCAPE = "escapes-do-dono.jsonl"
_MASCARA_VERSAO_UUID = ~(0xF << 76)
_BITS_VERSAO_UUIDV7 = 0x7 << 76
_MASCARA_VARIANTE_UUID = ~(0x3 << 62)
_BITS_VARIANTE_RFC4122 = 0x2 << 62


def _pedido_uuidv7(pedido: str | None, *, chave: str, para: str) -> str:
    """Normaliza a chave de idempotência para UUIDv7 canônico aceito pelo escritor."""
    if not pedido:
        return gerar_uuidv7()
    limpo = pedido.strip()
    if eh_uuidv7(limpo):
        return limpo
    base = uuid.uuid5(uuid.NAMESPACE_URL, f"dev-pedido:{chave}:{para}:{limpo}").int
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


def _chave_mudanca(repositorio: str, card: str) -> str:
    repo_limpo = repositorio.strip().lower()
    card_limpo = card.strip().lstrip("#").lower()
    return f"mudanca:{repo_limpo}:{card_limpo}"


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


def _extrair_estado_e_versao(resposta: Mapping[str, Any]) -> tuple[EstadoMudanca | None, str | None]:
    versao = str(resposta.get("versao_ficha") or resposta.get("versao") or "").strip() or None
    dados_obj = _objeto_da_ficha(resposta)
    if dados_obj is None:
        return None, versao
    dados = dados_obj.get("dados") if isinstance(dados_obj.get("dados"), Mapping) else dados_obj
    bruto_estado = dados.get("estado") if isinstance(dados, Mapping) else None
    if isinstance(bruto_estado, list):
        bruto_estado = bruto_estado[0] if bruto_estado else None
    estado_str = str(bruto_estado or "").strip()
    if estado_str in _ESTADOS_VALIDOS:
        return estado_str, versao  # type: ignore[return-value]
    return None, versao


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
        self._escritor = cfg.escritor
        self._socket_escritor = cfg.socket_escritor

    def _cadeira(self) -> str:
        bruta = (_sujeito_ambiente(self._env) or "engenharia").strip()
        return bruta.removeprefix("claudinho-").removeprefix("claudinha-") or "engenharia"

    def _ler_ficha(self, repositorio: str, card: str) -> tuple[EstadoMudanca | None, str | None]:
        estado, versao, _ = self._ler_ficha_completa(repositorio, card)
        return estado, versao

    def _ler_ficha_completa(
        self, repositorio: str, card: str
    ) -> tuple[EstadoMudanca | None, str | None, frozenset[str]]:
        chave = _chave_mudanca(repositorio, card)
        ctx = ContextoChamada(
            sujeito=_sujeito_ambiente(self._env) or self._cadeira(),
            sessao_id=self._env.get("PF_SESSAO") or None,
            ordem_id=self._env.get("PF_ORDEM_ID") or None,
            verbo="busca",
        )
        try:
            resp = self._leitor.ler(ctx, [chave], classe="mudanca")
        except ErroClienteLeitor as exc:
            if exc.saida == _SAIDA_NAO_ENCONTRADO:
                return None, None, frozenset()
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
            return None, None, frozenset()
        # O leitor único embrulha a leitura em `resultado`; a versão e o conteúdo moram lá (#4557).
        if isinstance(resp, Mapping) and isinstance(resp.get("resultado"), Mapping):
            resp = resp["resultado"]
        estado, versao = _extrair_estado_e_versao(resp)
        return estado, versao, _extrair_altera(resp)

    def estado(self, repositorio: str, card: str) -> EstadoMudanca | None:
        """Lê o estado vigente da mudança do card no fichário, ou `None` se inexistente."""
        est, _ = self._ler_ficha(repositorio, card)
        return est

    def transitar(
        self, repositorio: str, card: str, de: EstadoMudanca | None, para: EstadoMudanca, pedido: str | None = None
    ) -> EstadoMudanca:
        """Persiste a transição da mudança pelo escritor único (idempotente por estado e pedido)."""
        del de
        atual, versao, altera = self._ler_ficha_completa(repositorio, card)
        if atual == para:
            return para
        try:
            self._gravar(repositorio, card, para, altera, versao, pedido)
        except ErroDev as exc:
            if versao is not None or not _eh_chave_ja_existe(exc):
                raise
            atual, versao_atual, altera = self._ler_ficha_completa(repositorio, card)
            if atual == para:
                return para
            if not versao_atual:
                raise
            self._gravar(repositorio, card, para, altera, versao_atual, None)
        return para

    def componentes(self, repositorio: str, card: str) -> frozenset[str]:
        """Componentes que a mudança do card já liga por `altera`."""
        return self._ler_ficha_completa(repositorio, card)[2]

    def ligar_componentes(
        self, repositorio: str, card: str, componentes: frozenset[str], pedido: str | None = None
    ) -> frozenset[str]:
        """Soma `componentes` à ligação `altera` da mudança, preservando o estado gravado."""
        atual, versao, altera = self._ler_ficha_completa(repositorio, card)
        todos = altera | componentes
        if todos == altera:
            return altera
        try:
            self._gravar(repositorio, card, atual or "escrita", todos, versao, pedido)
        except ErroDev as exc:
            if versao is not None or not _eh_chave_ja_existe(exc):
                raise
            atual, versao_atual, altera = self._ler_ficha_completa(repositorio, card)
            todos = altera | componentes
            if todos == altera:
                return altera
            if not versao_atual:
                raise
            self._gravar(repositorio, card, atual or "escrita", todos, versao_atual, None)
        return todos

    def _gravar(
        self,
        repositorio: str,
        card: str,
        para: EstadoMudanca,
        altera: frozenset[str],
        versao: str | None,
        pedido: str | None,
    ) -> None:
        chave = _chave_mudanca(repositorio, card)
        card_limpo = card.strip().lstrip("#")
        ficha: dict[str, Any] = {
            "chave": chave,
            "classe": "mudanca",
            "dados": {"estado": para, "nome-do-repositorio": repositorio, "numero-do-card": card_limpo},
        }
        if altera:
            ficha["ligacoes"] = {"altera": sorted(altera)}
        payload_yaml = yaml.safe_dump({"fichas": [ficha]}, allow_unicode=True, sort_keys=False).encode("utf-8")

        forma = "trocar" if versao else "criar"
        pedido_id = _pedido_uuidv7(pedido, chave=chave, para=para)
        argv_esc = [forma, "mudanca", chave, *([versao] if versao else []), "--pedido", pedido_id]
        ctx = ContextoEscrita(
            verbo="dev",
            cadeira=self._cadeira(),
            sujeito=_sujeito_ambiente(self._env) or self._cadeira(),
            sessao_id=self._env.get("PF_SESSAO") or "",
            ordem_id=self._env.get("PF_ORDEM_ID") or self._env.get("PF_SESSAO") or "",
            card=card_limpo,
            token=ler_token_descritor(),
        )
        try:
            if self._escritor is not None:
                ped_esc = parsear_pedido(
                    "dev", argv_esc, payload_yaml, politica=carregar_politica(), contexto=ctx
                )
                self._escritor.enviar_escrita(ped_esc, argv_esc, payload_yaml)
            else:
                executar_ato_escrever(
                    "dev",
                    argv_esc,
                    payload_yaml,
                    opcoes=OpcoesExecucao(contexto=ctx, socket_path=self._socket_escritor),
                )
        except RecusaEscrita as exc:
            if exc.erros[0].saida == _SAIDA_DEPENDENCIA:
                raise MoradaSemResposta(exc.erros[0].cura or exc.erros[0].codigo) from exc
            raise _erro_recusa_escrita(exc) from exc
