"""Executor de produção: confronta estado servido no host × declarado no fichário (story #4397).

Lê o lado servido em processo pelas sondas locais de host (`lib/verificador/sondas_host.py`),
sem cruzar a fronteira de stacks importando `leitura` nem depender do banco `casa-db`, do daemon
`leitor.service` ou do verbo `ops`, e confronta com o lado declarado no fichário e na projeção
de topologia (`lib/topologia.py`). Despacha as classes de produção de operação (`verbo`, `skill`,
`jobs`, `unit`, `procedencia`, `ferramental`, `dependencias` e `front`) para os módulos dedicados.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import stat
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml
from busca.catalogo_db import SQL_FICHA_INTEIRA
from cliente_io.recusa import Recusa
from fontes_da_stack import revisao_dos_conteineres
from golden_da_release import CHAVE_RELEASE_DA_CASA, ErroGoldenDaRelease, ler_linhas
from topologia import carregar_topologia_projecao, stack_do_container

from ..agregador import agregar_vereditos
from ..conteudos import traduzir_recusa_retrato
from ..emissao import resolver_versao_servico_real
from ..sondas_host import AlvoSonda, SeletorSonda, SondasHost
from ..tipos import (
    CLASSES_PRODUCAO_HOST,
    CLASSES_PRODUCAO_SEG,
    AlvoColhido,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    ErroVerificacaoParcial,
    NaoJulgado,
    PedidoVerificacao,
    QuesitoResolvido,
    ReguaCasada,
    ReguaFicha,
    ResultadoJulgamento,
    VereditoEmitido,
    VereditoItem,
)
from .producao_artefatos import verificar_dependencias, verificar_front_producao
from .producao_host import executar_verificacao_host
from .producao_operacao import (
    item_veredito,
    parcial_nao_olhado,
    verificar_ferramental,
    verificar_jobs,
    verificar_procedencia,
    verificar_skill,
    verificar_unit,
    verificar_verbo,
)
from .producao_rotina import verificar_rotinas_da_stack
from .producao_seguranca import executar_verificacao_seguranca

_REGRA_PRODUCAO = "ato:verificar §Como o veredito se forma?"
_PROFUNDIDADE_MAX = 4
_MIN_PREFIXO_HEX = 12
_PARTES_SERVICO_CANONICO = 3
_PARTES_SERVICO_LEGADO = 2
_RE_SUFIXO_HEX = re.compile(r"-([0-9a-fA-F]{12,64})$")
_RE_DIGEST = re.compile(r"sha256:([0-9a-fA-F]{12,64})")
_RE_HEX_DIGEST = re.compile(r"^[0-9a-fA-F]{12,64}$")
_RE_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")
_TIMEOUT_PORTA_VALIDADOR_S = 15
_CONTA_COLETA = "conta-de-sistema-operacional:casa:pf-coleta"
_COLETA_OPS_PADRAO = "/usr/local/libexec/platafirma/coleta-ops"
_COLETA_SONDA_PADRAO = "/usr/local/libexec/platafirma/coleta-sonda"
_UNIDADE_SEARXNG = "pf-coleta-searxng.service"
_TIMEOUT_COLETA_S = 15.0

_CLASSES_OPERACAO_MODULO = frozenset(
    {"verbo", "skill", "jobs", "unit", "procedencia", "ferramental"}
)
_CLASSES_ARTEFATOS_MODULO = frozenset({"dependencias", "front"})
_ENV_GATE_CHAVES = frozenset(
    {"OAUTH2_PROXY_EMAIL_DOMAINS", "OAUTH2_PROXY_AUTHENTICATED_EMAILS_FILE"}
)

_ESTADO_SERVICO_DECLARADO = "declarado"
_PREFIXO_FAMILIA = "platafirma-"
_MODOS_SUBIDA_SEM_DAEMON = frozenset({"executor-dos-verbos", "cliente-do-agente", "cron", "posto"})
_QUANDO_VIVE_TRANSITORIO = frozenset({"durante-a-chamada", "durante-o-evento", "no-horario"})

_SQL_LISTAR_CLASSE = """
SELECT f.uuid::text AS uuid,
       f.chave_humana AS chave,
       (SELECT e.payload->>'para'
          FROM casa.ficha_evento e
         WHERE e.payload->>'uso' = 'transitar'
           AND e.payload->>'ficha' = f.uuid::text
         ORDER BY e.ocorrido_em DESC, e.uuid DESC
         LIMIT 1) AS estado
  FROM casa.ficha f
  JOIN casa.shape c ON c.uuid = f.classe
 WHERE c.slug = $1
 ORDER BY f.chave_humana
"""


@dataclass(frozen=True, slots=True)
class FichaProducao:
    """Visão imutável de uma ficha do fichário (`servico`, `stack`, `imagem` ou `release`)."""

    chave: str
    classe: str
    dados: Mapping[str, Any]
    saida: Mapping[str, tuple[str, ...]]
    estado: str = ""
    saida_atributos: Mapping[str, tuple[dict[str, Any], ...]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ContextoProducao:
    """Estado imutável compartilhado durante a verificação de produção de uma chamada."""

    regua: ReguaCasada
    ambiente: AmbienteVerificacao
    adaptador: Any
    retrato_host: Mapping[str, Any]
    fichas_servico: Mapping[str, FichaProducao]
    fichas_stack: Mapping[str, FichaProducao]
    fichas_imagem: Mapping[str, FichaProducao]
    fichas_release: Mapping[str, FichaProducao]
    fichas_substrato: Mapping[str, FichaProducao]
    topologia: tuple[dict[str, Any], ...]
    limite_mono: float
    retrato: Any | None = None


def _lista_str(valor: object) -> tuple[str, ...]:
    if isinstance(valor, list | tuple):
        return tuple(str(x).strip() for x in valor if str(x).strip())
    if isinstance(valor, str) and valor.strip():
        return (valor.strip(),)
    return ()


def _primeiro_str(dados: Mapping[str, Any], chave: str) -> str:
    vals = _lista_str(dados.get(chave))
    return vals[0] if vals else ""


def normalizar_chave_servico(chave: str) -> tuple[str, str]:
    """Normaliza `servico:<stack>:<nome>` e o formato legado `<stack>:<nome>` para `(stack, nome)`."""
    limpo = chave.strip()
    partes = limpo.split(":")
    if len(partes) >= _PARTES_SERVICO_CANONICO and partes[0] == "servico":
        return partes[1], ":".join(partes[2:])
    if len(partes) >= _PARTES_SERVICO_LEGADO:
        return partes[0], ":".join(partes[1:])
    return "", limpo


def _obter_adaptador_servido(ambiente: AmbienteVerificacao) -> Any:
    if ambiente.adaptador_servido is not None:
        return ambiente.adaptador_servido
    return SondasHost()


def _criar_alvo_morada(classe: str, chave: str, endereco: str) -> tuple[AlvoSonda, SeletorSonda]:
    alvo = AlvoSonda(
        chave_pedida=chave,
        chave_canonica=chave,
        classe=classe,
        morada="servido",
        endereco=endereco,
        universo_fechado=False,
        digest_release=None,
    )
    return alvo, SeletorSonda()


def _ler_servido_json(
    adaptador: Any,
    classe: str,
    chave: str,
    endereco: str,
    prazo_ms: int,
) -> dict[str, Any]:
    alvo, seletor = _criar_alvo_morada(classe, chave, endereco)
    try:
        obj = adaptador.ler_objeto(alvo, seletor, max(200, int(prazo_ms)))
    except Recusa:
        raise
    except Exception as exc:
        rec = getattr(exc, "recusa", None)
        if rec is not None:
            raise Recusa(
                int(getattr(rec, "saida", 3)),
                str(getattr(rec, "codigo", "dependencia-sem-resposta")),
                onde=str(getattr(rec, "onde", "morada:servido")),
                recebido=str(getattr(rec, "recebido", chave)),
                regra=str(getattr(rec, "regra", _REGRA_PRODUCAO)),
                cura=str(getattr(rec, "cura", str(exc))),
                proximo=str(getattr(rec, "proximo", "")),
            ) from exc
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="morada:servido",
            recebido=chave,
            regra=_REGRA_PRODUCAO,
            cura=f"falha nas sondas locais de host ao ler {chave}: {exc}",
        ) from exc
    if not obj.dados:
        return {}
    dados = json.loads(obj.dados.decode("utf-8"))
    return dados if isinstance(dados, dict) else {}


def _extrair_alvos_e_atributos(valor: object) -> tuple[tuple[str, ...], tuple[dict[str, Any], ...]]:
    itens = valor if isinstance(valor, list | tuple) else ([valor] if valor is not None else [])
    alvos: list[str] = []
    attrs: list[dict[str, Any]] = []
    for item in itens:
        if isinstance(item, Mapping):
            alvo = str(item.get("alvo") or item.get("chave") or "").strip()
            if alvo:
                alvos.append(alvo)
                attrs.append({"alvo": alvo, **dict(item)})
        else:
            texto = str(item).strip()
            if texto:
                alvos.append(texto)
    return tuple(alvos), tuple(attrs)


def _converter_ficha_crua(
    chave: str,
    classe: str,
    bruto: Mapping[str, Any],
    *,
    estado: str = "",
    saida_atributos_extra: Mapping[str, tuple[dict[str, Any], ...]] | None = None,
) -> FichaProducao:
    dados_brutos = bruto.get("dados") or bruto.get("campos") or {}
    dados = dict(dados_brutos) if isinstance(dados_brutos, Mapping) else {}
    ligs = bruto.get("ligacoes") if isinstance(bruto.get("ligacoes"), Mapping) else {}
    saida_raw = ligs.get("saida") if isinstance(ligs.get("saida"), Mapping) else {}
    saida: dict[str, tuple[str, ...]] = {}
    saida_attrs: dict[str, tuple[dict[str, Any], ...]] = {}
    for k, v in saida_raw.items():
        alvos_k, attrs_k = _extrair_alvos_e_atributos(v)
        saida[str(k)] = alvos_k
        if attrs_k:
            saida_attrs[str(k)] = attrs_k
    if saida_atributos_extra:
        for k, v in saida_atributos_extra.items():
            if v:
                saida_attrs[str(k)] = v
    estado_norm = (
        estado or str(bruto.get("estado") or "").strip() or _primeiro_str(dados, "estado")
    ).strip()
    return FichaProducao(
        chave=str(bruto.get("chave") or chave),
        classe=str(bruto.get("classe") or classe),
        dados=dados,
        saida=saida,
        estado=estado_norm,
        saida_atributos=saida_attrs,
    )


def _servico_declarado(ficha_svc: FichaProducao) -> bool:
    estado = (ficha_svc.estado or _primeiro_str(ficha_svc.dados, "estado")).strip().lower()
    return estado == _ESTADO_SERVICO_DECLARADO


def _linhas_do_golden(chave_release: str) -> tuple[dict[str, Any], ...]:
    try:
        linhas = ler_linhas(chave_release)
    except ErroGoldenDaRelease as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="morada:servido",
            recebido=chave_release,
            regra=_REGRA_PRODUCAO,
            cura=str(exc),
            proximo="ops listar arvore-da-release release",
        ) from exc
    return tuple({"alvo": f"stack:{slug}", **linha} for slug, linha in linhas.items())


def _carregar_classe_retrato(retrato: Any, classe: str) -> dict[str, FichaProducao]:
    try:
        linhas = retrato.consultar(_SQL_LISTAR_CLASSE, classe)
    except Recusa as exc:
        raise traduzir_recusa_retrato(exc) from exc
    out: dict[str, FichaProducao] = {}
    for linha in linhas:
        uuid_f = str(linha.get("uuid") or "")
        chave = str(linha.get("chave") or "")
        estado_f = str(linha.get("estado") or "").strip()
        if not uuid_f or not chave:
            continue
        try:
            det = retrato.consultar(SQL_FICHA_INTEIRA, uuid_f)
        except Recusa as exc:
            raise traduzir_recusa_retrato(exc) from exc
        if det and isinstance(det[0].get("ficha"), Mapping):
            extra_attrs: dict[str, tuple[dict[str, Any], ...]] | None = None
            if classe == "release":
                extra_attrs = {"declara": _linhas_do_golden(chave)}
            out[chave] = _converter_ficha_crua(
                chave,
                classe,
                det[0]["ficha"],
                estado=estado_f,
                saida_atributos_extra=extra_attrs,
            )
    return out


def _carregar_fichas_producao(
    retrato: Any | None,
    ambiente: AmbienteVerificacao,
) -> tuple[
    dict[str, FichaProducao],
    dict[str, FichaProducao],
    dict[str, FichaProducao],
    dict[str, FichaProducao],
    dict[str, FichaProducao],
]:
    if ambiente.fichario_producao is not None:
        fp = ambiente.fichario_producao
        return (
            {
                k: _converter_ficha_crua(k, "servico", v) if isinstance(v, Mapping) else v
                for k, v in fp.get("servico", {}).items()
            },
            {
                k: _converter_ficha_crua(k, "stack", v) if isinstance(v, Mapping) else v
                for k, v in fp.get("stack", {}).items()
            },
            {
                k: _converter_ficha_crua(k, "imagem", v) if isinstance(v, Mapping) else v
                for k, v in fp.get("imagem", {}).items()
            },
            {
                k: _converter_ficha_crua(k, "release", v) if isinstance(v, Mapping) else v
                for k, v in fp.get("release", {}).items()
            },
            {
                k: _converter_ficha_crua(k, "substrato", v) if isinstance(v, Mapping) else v
                for k, v in fp.get("substrato", {}).items()
            },
        )
    if retrato is None:
        return {}, {}, {}, {}, {}
    # O motor é serviço e tem ficha só na classe dele. O que roda dentro de outro serviço não declara contêiner.
    motores_em_conteiner = {
        chave: ficha
        for chave, ficha in _carregar_classe_retrato(retrato, "motor").items()
        if _primeiro_str(ficha.dados, "conteiner")
    }
    return (
        {**_carregar_classe_retrato(retrato, "servico"), **motores_em_conteiner},
        _carregar_classe_retrato(retrato, "stack"),
        _carregar_classe_retrato(retrato, "imagem"),
        _carregar_classe_retrato(retrato, "release"),
        _carregar_classe_retrato(retrato, "substrato"),
    )


def _fichas_de_rotina(ctx: ContextoProducao) -> dict[str, FichaProducao]:
    """Lê as fichas de rotina só quando a stack não tem outra coisa para olhar."""
    if ctx.ambiente.fichario_producao is not None:
        return {
            k: _converter_ficha_crua(k, "rotina", v) if isinstance(v, Mapping) else v
            for k, v in ctx.ambiente.fichario_producao.get("rotina", {}).items()
        }
    return _carregar_classe_retrato(ctx.retrato, "rotina") if ctx.retrato is not None else {}


def _carregar_topologia_segura(ambiente: AmbienteVerificacao) -> tuple[dict[str, Any], ...]:
    if ambiente.topologia is not None:
        return tuple(dict(item) for item in ambiente.topologia)
    try:
        return tuple(carregar_topologia_projecao())
    except Exception:  # noqa: BLE001 — fallback local quando projeção ainda não existe
        return ()


def _normalizar_hex_digest(valor: str) -> str:
    limpo = valor.strip().lower()
    if not limpo:
        return ""
    m = _RE_DIGEST.search(limpo)
    if m:
        return m.group(1)
    if limpo.startswith("sha256:"):
        return limpo.removeprefix("sha256:")
    if _RE_HEX_DIGEST.fullmatch(limpo) or _RE_SHA.fullmatch(limpo):
        return limpo
    return ""


def _digest_da_ficha_imagem(ficha: FichaProducao) -> str:
    explicito = _primeiro_str(ficha.dados, "digest")
    if explicito:
        return _normalizar_hex_digest(explicito)
    m = _RE_SUFIXO_HEX.search(ficha.chave)
    return m.group(1).lower() if m else ""


def _digests_compativeis(servido: str, declarado: str) -> bool:
    h_serv = _normalizar_hex_digest(servido)
    h_decl = _normalizar_hex_digest(declarado)
    if not h_serv or not h_decl:
        return False
    return h_serv == h_decl or h_serv.startswith(h_decl) or h_decl.startswith(h_serv)


def _args_comando_gate(cmd: object) -> list[str]:
    if isinstance(cmd, str):
        try:
            return shlex.split(cmd)
        except ValueError:
            return cmd.split()
    return [str(a) for a in cmd] if isinstance(cmd, list | tuple) else []


def _e_gate_oauth2(servico: object, imagem: object) -> bool:
    return str(servico or "").startswith("oauth2-proxy") or "oauth2-proxy" in str(imagem or "")


def divergencia_filtro_gate(args: Sequence[str], env: Mapping[str, Any] | None = None) -> str | None:
    """Retorna motivo da divergência no filtro de e-mail de gate oauth2-proxy, ou None se conforme."""
    dominios: list[str] = []
    lista = False
    for idx, tok in enumerate(args):
        flag, igual, valor = tok.partition("=")
        if flag not in ("--email-domain", "--authenticated-emails-file"):
            continue
        if not igual:
            valor = (
                args[idx + 1]
                if idx + 1 < len(args) and not args[idx + 1].startswith("--")
                else ""
            )
        if flag == "--email-domain":
            dominios.extend(d.strip() for d in valor.split(",") if d.strip())
        elif valor.strip():
            lista = True
    env_map = env or {}
    env_dom = str(env_map.get("OAUTH2_PROXY_EMAIL_DOMAINS") or "")
    dominios.extend(d.strip() for d in env_dom.split(",") if d.strip())
    lista = lista or bool(str(env_map.get("OAUTH2_PROXY_AUTHENTICATED_EMAILS_FILE") or "").strip())
    curinga = "*" in dominios
    if curinga and lista:
        return (
            "--email-domain=* junto de --authenticated-emails-file: o curinga casa todo e-mail "
            "e a lista não filtra ninguém"
        )
    if curinga:
        return "--email-domain=* sem lista de e-mails: o gate aceita qualquer e-mail autenticado"
    if not lista and not dominios:
        return "sem --authenticated-emails-file nem --email-domain: o gate não filtra e-mail"
    return None


def _env_gate_do_compose(env_raw: object) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(env_raw, Mapping):
        for k, v in env_raw.items():
            chave = str(k)
            if chave in _ENV_GATE_CHAVES and v is not None:
                out[chave] = str(v)
    elif isinstance(env_raw, list):
        for item in env_raw:
            if isinstance(item, str) and "=" in item:
                k, v = item.split("=", 1)
                if k in _ENV_GATE_CHAVES:
                    out[k] = v
    return out


def _ler_gate_declarado_compose(conteiner: Mapping[str, Any]) -> tuple[list[str], dict[str, str]] | None:
    svc_nome = str(conteiner.get("servico_compose") or "").strip()
    cfg_files = str(conteiner.get("config_files") or "").strip()
    if not svc_nome or not cfg_files:
        return None
    for arq in [p.strip() for p in cfg_files.split(",") if p.strip()]:
        try:
            doc = yaml.safe_load(Path(arq).read_text(encoding="utf-8", errors="replace"))
        except (OSError, yaml.YAMLError):
            continue
        servicos = doc.get("services") if isinstance(doc, Mapping) else None
        svc = servicos.get(svc_nome) if isinstance(servicos, Mapping) else None
        if isinstance(svc, Mapping):
            return _args_comando_gate(svc.get("command")), _env_gate_do_compose(svc.get("environment"))
    return None


def _checar_gate_oauth2(
    alvo_chave: str,
    conteiner: Mapping[str, Any],
    ctx: ContextoProducao,
) -> list[Apontamento]:
    c_nome = str(conteiner.get("nome") or "")
    svc_comp = str(conteiner.get("servico_compose") or c_nome)
    if not _e_gate_oauth2(svc_comp, conteiner.get("imagem")):
        return []

    aponts: list[Apontamento] = []
    cmd_serv = conteiner.get("cmd")
    env_serv = conteiner.get("env_gate")
    if (cmd_serv is None or env_serv is None) and hasattr(ctx.adaptador, "inspecionar_gate_oauth2"):
        prazo_ms = int(max(500.0, (ctx.limite_mono - time.monotonic()) * 1000.0))
        det = ctx.adaptador.inspecionar_gate_oauth2(c_nome, prazo_ms)
        if not isinstance(det, Mapping):
            ap = (
                "PR0",
                f"conteiner:{c_nome}",
                f"gate '{c_nome}' servido não inspecionado (retorno vazio da sonda Docker)",
                "verifique o acesso ao soquete Docker e repita a verificação",
            )
            raise parcial_nao_olhado(
                "gate-oauth2",
                alvo_chave,
                f"inspeção do gate '{c_nome}' servido retornou vazia",
                [item_veredito(alvo_chave, "nao-sei", ctx.regua.servico, apontamento=ap, servido=dict(conteiner))],
            )
        cmd_serv = det.get("cmd", [])
        env_serv = det.get("env_gate", {})

    if cmd_serv is not None or env_serv is not None:
        div_serv = divergencia_filtro_gate(
            _args_comando_gate(cmd_serv),
            env_serv if isinstance(env_serv, Mapping) else {},
        )
        if div_serv:
            aponts.append(
                Apontamento(
                    item="PR6",
                    alvo=alvo_chave,
                    lugar=f"conteiner:{c_nome}",
                    exigencia=f"gate '{c_nome}' servido: {div_serv}",
                    severidade="bloqueante",
                    cura="configure --authenticated-emails-file sem --email-domain=* e reinicie o gate",
                )
            )

    decl_gate = _ler_gate_declarado_compose(conteiner)
    if decl_gate is not None:
        div_decl = divergencia_filtro_gate(decl_gate[0], decl_gate[1])
        if div_decl:
            aponts.append(
                Apontamento(
                    item="PR6",
                    alvo=alvo_chave,
                    lugar=str(conteiner.get("config_files") or f"conteiner:{c_nome}"),
                    exigencia=f"gate '{c_nome}' declarado: {div_decl}",
                    severidade="bloqueante",
                    cura="corrija o filtro de e-mail no compose do gate e reaplique a stack",
                )
            )
    return aponts


def _avaliar_um_daemon(
    nome: str,
    info: Mapping[str, Any],
    sha_atual: str,
    motor: str,
) -> tuple[VereditoItem, bool]:
    alvo_chave = f"servico:leitor-escritor:{nome}"
    sock = str(info.get("soquete") or f"{nome}.service")
    serv = dict(info)
    if info.get("sem_permissao"):
        ap = ("PR0", sock, f"sem permissão no soquete {sock}: {info.get('erro', '')}", "verifique permissões")
        return item_veredito(alvo_chave, "nao-sei", motor, apontamento=ap, servido=serv), True
    if not info.get("disponivel") or not info.get("ok"):
        err = info.get("erro") or "sem resposta ok"
        ap = ("PR1", sock, f"daemon '{nome}' indisponível ou sem ok em {sock}: {err}", f"reinicie {nome}.service")
        return item_veredito(alvo_chave, "nao", motor, apontamento=ap, servido=serv), False
    sha_serv = str(info.get("sha_servido") or "").strip().lower()
    if not sha_serv:
        ap = ("PR4", sock, f"daemon '{nome}' não declarou sha de código no quadro saúde", f"atualize {nome}.service")
        return item_veredito(alvo_chave, "nao", motor, apontamento=ap, servido=serv), False
    if not sha_atual:
        ap = ("PR0", "release:platafirma-leitor-escritor", "current de platafirma-leitor-escritor ilegível", "verifique current")
        return item_veredito(alvo_chave, "nao-sei", motor, apontamento=ap, servido=serv), True
    if not (sha_atual.startswith(sha_serv) or sha_serv.startswith(sha_atual)):
        exig = f"daemon '{nome}' serve {sha_serv[:7]}, current de platafirma-leitor-escritor é {sha_atual[:7]}"
        ap = ("PR4", sock, exig, f"reinicie {nome}.service sobre a release corrente")
        return item_veredito(alvo_chave, "nao", motor, apontamento=ap, servido=serv), False
    return item_veredito(alvo_chave, "sim", motor, servido=serv), False


def _verificar_daemons_leitor_escritor(
    nomes: Sequence[str],
    ctx: ContextoProducao,
) -> tuple[list[VereditoItem], bool]:
    prazo_ms = int(max(500.0, (ctx.limite_mono - time.monotonic()) * 1000.0))
    if hasattr(ctx.adaptador, "sondar_daemons_leitor_escritor"):
        sondas = ctx.adaptador.sondar_daemons_leitor_escritor(nomes, prazo_ms=prazo_ms)
    else:
        sondas = SondasHost().sondar_daemons_leitor_escritor(nomes, prazo_ms=prazo_ms)

    releases = ctx.retrato_host.get("releases") or {}
    rel_le = releases.get("platafirma-leitor-escritor") or releases.get("leitor-escritor") or {}
    sha_atual = str(rel_le.get("sha") or "").strip().lower()

    itens: list[VereditoItem] = []
    houve_nao_olhado = False
    for nome in nomes:
        item, no = _avaliar_um_daemon(nome, sondas.get(nome) or {}, sha_atual, ctx.regua.servico)
        itens.append(item)
        houve_nao_olhado = houve_nao_olhado or no
    return itens, houve_nao_olhado


def _extrair_execstart_uvicorn(linhas: Sequence[str]) -> tuple[bool, str] | None:
    for raw in linhas:
        limpa = raw.strip()
        if not limpa or limpa.startswith(("#", ";")) or not limpa.startswith("ExecStart="):
            continue
        val = limpa.split("=", 1)[1].strip()
        if "uvicorn" not in val:
            continue
        tokens = shlex.split(val)
        eh_factory = "--factory" in tokens
        alvo = next((t for t in tokens[1:] if ":" in t and not t.startswith("-")), None)
        if alvo:
            return eh_factory, alvo
    return None


def _resolver_arvore_porta(prod: Path) -> Path:
    env_dir = (os.environ.get("PF_PORTA_DIR") or os.environ.get("PF_CORE_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    cand_porta = prod / "current" / "porta"
    return cand_porta if (cand_porta / "porta").is_dir() else prod / "current" / "core"


def _verificar_unit_e_tunel_porta(
    u_path: Path,
    s_path: Path,
    motor: str,
) -> tuple[list[VereditoItem], bool]:
    itens: list[VereditoItem] = []
    nao_olhado = False
    try:
        linhas = u_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        ap = ("PR1", str(u_path), f"unit ausente: {u_path} (4406.r2)", "instale porta.service pelo setup")
        itens.append(item_veredito("servico:porta:unit", "nao", motor, apontamento=ap))
    except OSError as exc:
        nao_olhado = True
        ap = ("PR0", str(u_path), f"não consegui ler {u_path}: {exc}", "verifique permissões de leitura")
        itens.append(item_veredito("servico:porta:unit", "nao-sei", motor, apontamento=ap))
    else:
        tem_env = any(
            ln.strip().startswith("EnvironmentFile=") and ln.strip() != "EnvironmentFile="
            for ln in linhas
            if ln.strip() and not ln.strip().startswith(("#", ";"))
        )
        if tem_env:
            ap = ("PR7", str(u_path), "porta.service declara EnvironmentFile (4406.r2)", "remova EnvironmentFile")
            itens.append(item_veredito("servico:porta:unit", "nao", motor, apontamento=ap))
        else:
            itens.append(item_veredito("servico:porta:unit", "sim", motor))

    if os.geteuid() != 0:
        # A conta dos agentes não toca segredo da casa: a recusa de alcance é o esperado, e não
        # defeito. Existência, dono e modo do token se conferem só pela conta root (incidente 5016).
        return itens, nao_olhado
    try:
        st = s_path.stat()
    except PermissionError as exc:
        nao_olhado = True
        ap = (
            "PR0",
            str(s_path),
            f"sem permissão para inspecionar {s_path}: {exc} (existência, dono e modo 0600 root:root não comprovados)",
            "rode a conferência do token pela conta root, nunca pela conta dos agentes (incidente 5016)",
        )
        itens.append(item_veredito("servico:porta:tunnel-token", "nao-sei", motor, apontamento=ap))
    except FileNotFoundError:
        ap = ("PR7", str(s_path), f"segredo ausente: {s_path} (4406.r2)", "provisione TUNNEL_TOKEN root:root 0600")
        itens.append(item_veredito("servico:porta:tunnel-token", "nao", motor, apontamento=ap))
    except OSError as exc:
        nao_olhado = True
        ap = ("PR0", str(s_path), f"não consegui inspecionar {s_path}: {exc}", "verifique acesso ao diretório do segredo")
        itens.append(item_veredito("servico:porta:tunnel-token", "nao-sei", motor, apontamento=ap))
    else:
        modo = stat.S_IMODE(st.st_mode)
        legivel = (
            (os.geteuid() != 0 and os.access(s_path, os.R_OK))
            or st.st_uid != 0
            or (modo & 0o077) != 0
        )
        if legivel:
            msg = f"porta/TUNNEL_TOKEN legível pela conta claudinho (uid={st.st_uid} modo={oct(modo)}; 4406.r2)"
            ap = ("PR7", str(s_path), msg, "ajuste TUNNEL_TOKEN para root:root 0600")
            itens.append(item_veredito("servico:porta:tunnel-token", "nao", motor, apontamento=ap))
        else:
            itens.append(item_veredito("servico:porta:tunnel-token", "sim", motor))
    return itens, nao_olhado


def _verificar_execstart_porta(u_path: Path, arvore: Path, motor: str) -> tuple[VereditoItem, bool]:
    alvo_ex = "servico:porta:execstart"
    setup_path = arvore / "deploy" / "setup-porta.sh"
    if not setup_path.is_file():
        setup_path = arvore / "deploy" / "setup-ops.sh"
    try:
        inst_linhas = u_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        ap = ("PR1", str(u_path), f"unit ausente: {u_path}", "instale porta.service pelo setup da porta")
        return item_veredito(alvo_ex, "nao", motor, apontamento=ap), False
    except OSError as exc:
        ap = ("PR0", str(u_path), f"não consegui ler unit: {exc}", "verifique permissões de leitura")
        return item_veredito(alvo_ex, "nao-sei", motor, apontamento=ap), True

    try:
        decl_linhas = setup_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        ap = ("PR0", str(setup_path), f"setup da porta indisponível em {arvore}: {exc}", "verifique a release")
        return item_veredito(alvo_ex, "nao-sei", motor, apontamento=ap), True

    inst = _extrair_execstart_uvicorn(inst_linhas)
    decl = _extrair_execstart_uvicorn(decl_linhas)
    if not inst:
        ap = ("PR4", str(u_path), f"ExecStart uvicorn ausente em {u_path}", f"converja com {setup_path}")
        return item_veredito(alvo_ex, "nao", motor, apontamento=ap), False
    if not decl:
        ap = ("PR0", str(setup_path), f"ExecStart uvicorn não encontrado em {setup_path}", "verifique o setup")
        return item_veredito(alvo_ex, "nao-sei", motor, apontamento=ap), True
    if inst != decl:
        fmt_i = f"--factory {inst[1]}" if inst[0] else inst[1]
        fmt_d = f"--factory {decl[1]}" if decl[0] else decl[1]
        ap = ("PR4", str(u_path), f"unit chama '{fmt_i}', {setup_path.name} declara '{fmt_d}'", f"converja com {setup_path}")
        return item_veredito(alvo_ex, "nao", motor, apontamento=ap), False
    return item_veredito(alvo_ex, "sim", motor), False


def _verificar_config_porta(prod: Path, arvore: Path, motor: str) -> tuple[list[VereditoItem], bool]:
    validador = arvore / "porta" / "configuracao.py"
    if not validador.is_file():
        ap = ("PR0", str(arvore), f"validador porta.configuracao ausente em {arvore}", "verifique a release")
        itens_aus = [
            item_veredito(cfg, "nao-sei", motor, apontamento=ap)
            for cfg in ("servico:porta:armario-de-chaves", "servico:porta:conector-do-tunel")
        ]
        return itens_aus, True

    py_cand = prod / "current" / "venv" / "porta" / "bin" / "python"
    py = str(py_cand) if py_cand.is_file() else sys.executable
    env_val = dict(os.environ)
    env_val["PYTHONPATH"] = str(arvore)

    conector_arq = arvore / "deploy" / "conector-do-tunel.yaml"
    if not conector_arq.is_file():
        conector_arq = arvore / "deploy" / "porta" / "conector-do-tunel.yaml"
    armario_arq = arvore / "deploy" / "armario-de-chaves.yaml"
    if not armario_arq.is_file():
        armario_arq = prod / "current" / "core" / "deploy" / "armario-de-chaves.yaml"

    itens: list[VereditoItem] = []
    nao_olhado = False
    for tipo, arq, alvo_cfg in (
        ("armario", armario_arq, "servico:porta:armario-de-chaves"),
        ("conector", conector_arq, "servico:porta:conector-do-tunel"),
    ):
        try:
            proc = subprocess.run(
                [py, "-m", "porta.configuracao", "validar", tipo, str(arq)],
                capture_output=True,
                text=True,
                env=env_val,
                timeout=_TIMEOUT_PORTA_VALIDADOR_S,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            nao_olhado = True
            ap = ("PR0", str(arq), f"falha ao chamar validador de {tipo}: {exc}", "verifique o venv da porta")
            itens.append(item_veredito(alvo_cfg, "nao-sei", motor, apontamento=ap))
            continue
        if proc.returncode == 0:
            itens.append(item_veredito(alvo_cfg, "sim", motor))
        else:
            detalhe = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip().splitlines()[0]
            ap = ("PR7", str(arq), detalhe, f"corrija o esquema de {arq.name}")
            itens.append(item_veredito(alvo_cfg, "nao", motor, apontamento=ap))
    return itens, nao_olhado


def _verificar_stack_porta(ctx: ContextoProducao) -> tuple[list[VereditoItem], bool]:
    prod = Path(
        (os.environ.get("PF_PROD_RAIZ") or os.environ.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip()
    )
    instancia = Path((os.environ.get("PF_INSTANCIA_DIR") or "/srv/platafirma/casa").strip())
    u_path = Path.home() / ".config" / "systemd" / "user" / "porta.service"
    s_path = instancia / "segredos" / "porta" / "TUNNEL_TOKEN"
    arvore = _resolver_arvore_porta(prod)

    itens_u, no_u = _verificar_unit_e_tunel_porta(u_path, s_path, ctx.regua.servico)
    item_ex, no_ex = _verificar_execstart_porta(u_path, arvore, ctx.regua.servico)
    itens_cfg, no_cfg = _verificar_config_porta(prod, arvore, ctx.regua.servico)
    return [*itens_u, item_ex, *itens_cfg], (no_u or no_ex or no_cfg)


def _stack_do_conteiner_resolvida(
    conteiner: Mapping[str, Any],
    topologia: Sequence[Mapping[str, Any]],
) -> str:
    if topologia:
        via_topo = stack_do_container(dict(conteiner), [dict(s) for s in topologia])
        if via_topo:
            return via_topo
    return str(conteiner.get("projeto") or "").strip()


def _conteineres_da_stack(
    slug_stack: str,
    ficha_stack: FichaProducao | None,
    ctx: ContextoProducao,
) -> list[dict[str, Any]]:
    projeto_decl = _primeiro_str(ficha_stack.dados, "projeto") if ficha_stack else ""
    alvos_proj = {slug_stack}
    if projeto_decl:
        alvos_proj.add(projeto_decl)
    achados: list[dict[str, Any]] = []
    for c in ctx.retrato_host.get("conteineres") or []:
        if not isinstance(c, Mapping):
            continue
        st = _stack_do_conteiner_resolvida(c, ctx.topologia)
        if st in alvos_proj or str(c.get("projeto") or "").strip() in alvos_proj:
            achados.append(dict(c))
    return achados


def _achar_ficha_servico(
    chave_pedida: str,
    fichas_servico: Mapping[str, FichaProducao],
) -> FichaProducao | None:
    if chave_pedida in fichas_servico:
        return fichas_servico[chave_pedida]
    st, nome = normalizar_chave_servico(chave_pedida)
    for cand in (f"servico:{st}:{nome}", f"{st}:{nome}"):
        if cand in fichas_servico:
            return fichas_servico[cand]
    for ficha in fichas_servico.values():
        f_st, f_nome = normalizar_chave_servico(ficha.chave)
        if f_st == st and f_nome == nome:
            return ficha
    return None


def _repo_de_compose(composes: Sequence[str]) -> str:
    for bruto in composes:
        texto = str(bruto or "").strip()
        if "/current/" not in texto:
            continue
        curta = texto.split("/current/", 1)[1].split("/", 1)[0].strip()
        if curta:
            return curta if curta.startswith(_PREFIXO_FAMILIA) else f"{_PREFIXO_FAMILIA}{curta}"
    return ""


def _repositorio_da_stack(
    slug_stack: str,
    ficha_stack: FichaProducao | None,
    ctx: ContextoProducao,
) -> str:
    for item in ctx.topologia:
        if str(item.get("slug") or "").strip() == slug_stack:
            repo_topo = str(item.get("repo") or "").strip()
            if repo_topo:
                return repo_topo
            break
    if ficha_stack is not None:
        repo_comp = _repo_de_compose(_lista_str(ficha_stack.dados.get("compose")))
        if repo_comp:
            return repo_comp
    return slug_stack


def _stack_do_servico(
    ficha_svc: FichaProducao,
    fichas_stack: Mapping[str, FichaProducao],
) -> tuple[str, FichaProducao | None]:
    for chave_stack, ficha_stack in fichas_stack.items():
        if ficha_svc.chave in ficha_stack.saida.get("declara", ()):
            return chave_stack.removeprefix("stack:"), ficha_stack
    st, _ = normalizar_chave_servico(ficha_svc.chave)
    return st, (fichas_stack.get(f"stack:{st}") if st else None)


def _stacks_da_release(ficha_rel: FichaProducao) -> list[tuple[str, dict[str, Any]]]:
    por_alvo: dict[str, dict[str, Any]] = {}
    for entry in ficha_rel.saida_atributos.get("declara", ()):
        alvo = str(entry.get("alvo") or "").strip()
        if alvo.startswith("stack:"):
            por_alvo[alvo] = dict(entry)
    for alvo in ficha_rel.saida.get("declara", ()):
        if alvo.startswith("stack:") and alvo not in por_alvo:
            por_alvo[alvo] = {"alvo": alvo}
    return [(alvo, por_alvo[alvo]) for alvo in sorted(por_alvo)]


def _fontes_da_linha(attrs: Mapping[str, Any]) -> dict[str, str]:
    fontes = attrs.get("fontes")
    if not isinstance(fontes, Mapping):
        return {}
    return {str(repo): str(sha or "").strip().lower() for repo, sha in fontes.items()}


def _digests_da_linha(attrs: Mapping[str, Any], ctx: ContextoProducao) -> list[str]:
    bruto = attrs.get("imagens") if attrs.get("imagens") is not None else attrs.get("digests")
    itens = bruto if isinstance(bruto, list | tuple) else ([bruto] if bruto is not None else [])
    digests: list[str] = []
    for item in itens:
        if isinstance(item, Mapping):
            cand = str(item.get("digest") or item.get("alvo") or "").strip()
        else:
            cand = str(item or "").strip()
        if not cand:
            continue
        if cand in ctx.fichas_imagem:
            dig = _digest_da_ficha_imagem(ctx.fichas_imagem[cand])
            if dig:
                digests.append(dig)
                continue
        dig_norm = _normalizar_hex_digest(cand)
        if dig_norm:
            digests.append(dig_norm)
        else:
            m = _RE_SUFIXO_HEX.search(cand)
            if m:
                digests.append(m.group(1).lower())
    return list(dict.fromkeys(digests))


def _linha_da_stack(
    slug_stack: str,
    ctx: ContextoProducao,
) -> tuple[str, list[str]] | None:
    ficha_unica = ctx.fichas_release.get(CHAVE_RELEASE_DA_CASA)
    if ficha_unica is None:
        return None
    alvo_esperado = f"stack:{slug_stack}"
    for alvo, attrs in _stacks_da_release(ficha_unica):
        if alvo == alvo_esperado:
            repo = _repositorio_da_stack(slug_stack, ctx.fichas_stack.get(alvo), ctx)
            return _fontes_da_linha(attrs).get(repo, ""), _digests_da_linha(attrs, ctx)
    return None


def _servicos_da_stack(
    ficha_stack: FichaProducao,
    fichas_servico: Mapping[str, FichaProducao],
) -> list[FichaProducao]:
    declarados = sorted(set(ficha_stack.saida.get("declara", ())))
    return [fichas_servico[ch] for ch in declarados if ch in fichas_servico]


def _digest_declarado_para_servico(
    ficha_svc: FichaProducao,
    digests_release: Sequence[str],
) -> str:
    direto = _primeiro_str(ficha_svc.dados, "digest")
    if direto:
        return _normalizar_hex_digest(direto)
    if len(digests_release) == 1:
        return digests_release[0]
    return ""


def _casar_conteiner_do_servico(
    ficha_svc: FichaProducao,
    conteineres_stack: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    st, nome = normalizar_chave_servico(ficha_svc.chave)
    nome_decl = _primeiro_str(ficha_svc.dados, "conteiner")
    candidatos = [c for c in conteineres_stack if isinstance(c, Mapping)]
    nomes_exatos = (nome, f"{st}-{nome}")
    prefixos = (f"{st}-{nome}-", f"{nome}-")
    criterios = (
        lambda c: bool(nome_decl) and str(c.get("nome") or "") == nome_decl,
        lambda c: str(c.get("nome") or "") in nomes_exatos or str(c.get("servico_compose") or "") == nome,
        lambda c: str(c.get("nome") or "").startswith(prefixos),
    )
    for casa in criterios:
        for c in candidatos:
            if casa(c):
                return dict(c)
    return None


def _slug_stack_servico(ficha_stack: FichaProducao | None, fallback: str) -> str:
    if ficha_stack is not None and ficha_stack.chave.startswith("stack:"):
        return ficha_stack.chave.removeprefix("stack:")
    return fallback


def _verificar_servico_host(
    alvo_chave: str,
    ficha_svc: FichaProducao,
    ficha_stack: FichaProducao | None,
    ctx: ContextoProducao,
) -> VereditoItem:
    st, nome = normalizar_chave_servico(ficha_svc.chave)
    slug_stack = _slug_stack_servico(ficha_stack, st)
    unidade_decl = _primeiro_str(ficha_svc.dados, "unidade")
    soquete = _primeiro_str(ficha_svc.dados, "soquete")
    if not unidade_decl and not soquete:
        return VereditoItem(
            alvo=alvo_chave,
            resultado="sim",
            constatacao="conforme",
            apontamentos=(),
            motor=ctx.regua.servico,
            versao_servico=resolver_versao_servico_real(),
            servido={"modo": "cli", "unidade": None},
        )
    unidade = unidade_decl or f"{nome}.service"
    prazo_ms = int(max(500.0, (ctx.limite_mono - time.monotonic()) * 1000.0))

    dados_unit: dict[str, Any] | None = None
    try:
        dados_unit = _ler_servido_json(ctx.adaptador, "unidade", f"unidade:{unidade}", unidade, prazo_ms)
    except Recusa as exc:
        if exc.saida != 1:
            raise
        dados_unit = None

    apontamentos: list[Apontamento] = []
    if not dados_unit or not dados_unit.get("ativo"):
        estado_obs = (dados_unit or {}).get("active_state", "ausente")
        apontamentos.append(
            Apontamento(
                item="PR1",
                alvo=alvo_chave,
                lugar=f"unidade:{unidade}",
                exigencia=f"unidade '{unidade}' não está ativa no host (estado: {estado_obs})",
                severidade="bloqueante",
                cura=f"suba ou reinicie a stack com `ops subir instancia stack:{slug_stack}` e repita a verificação",
            )
        )
    else:
        saude_sock = dados_unit.get("saude_soquete")
        if soquete and isinstance(saude_sock, Mapping) and not saude_sock.get("ok"):
            apontamentos.append(
                Apontamento(
                    item="PR1",
                    alvo=alvo_chave,
                    lugar=f"soquete:{soquete}",
                    exigencia=f"sonda de saúde no soquete '{soquete}' falhou ({saude_sock.get('erro', 'sem ok')})",
                    severidade="bloqueante",
                    cura=f"reinicie o serviço '{unidade}' e confira a saúde do soquete",
                )
            )
        sha_servido = str(dados_unit.get("sha_servido") or "").strip().lower()
        fam = _repositorio_da_stack(slug_stack, ficha_stack, ctx)
        releases = ctx.retrato_host.get("releases") or {}
        rel_info = releases.get(fam) or releases.get(st) or releases.get(f"platafirma-{st}")
        sha_atual = str((rel_info or {}).get("sha") or "").strip().lower()
        if (
            sha_servido
            and sha_atual
            and not (sha_atual.startswith(sha_servido) or sha_servido.startswith(sha_atual))
        ):
            apontamentos.append(
                Apontamento(
                    item="PR4",
                    alvo=alvo_chave,
                    lugar=f"unidade:{unidade}",
                    exigencia=(
                        f"revisão servida ({sha_servido[:12]}) diverge da release corrente "
                        f"({sha_atual[:12]}) em /opt/platafirma/current"
                    ),
                    severidade="bloqueante",
                    cura=f"reinicie '{unidade}' sobre a release corrente e repita a verificação",
                )
            )

    bloqueantes = [a for a in apontamentos if a.severidade == "bloqueante"]
    return VereditoItem(
        alvo=alvo_chave,
        resultado="nao" if bloqueantes else "sim",
        constatacao="divergente" if bloqueantes else "conforme",
        apontamentos=tuple(apontamentos),
        motor=ctx.regua.servico,
        versao_servico=resolver_versao_servico_real(),
        servido=dados_unit or {"unidade": unidade, "ativo": False},
    )


def _resolver_compose_stack(caminho: str) -> Path:
    p = Path(caminho)
    if p.is_file():
        return p
    prefixo = "/opt/platafirma/current/"
    if caminho.startswith(prefixo):
        resto = caminho[len(prefixo) :]
        curta, _, rel = resto.partition("/")
        if curta and rel:
            prod = Path(
                (os.environ.get("PF_PROD_RAIZ") or os.environ.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip()
            )
            cand = prod / f"platafirma-{curta}" / "current" / rel
            if cand.is_file():
                return cand
    return p


def _compose_sob_demanda(caminho: str) -> bool:
    """True quando o compose declara `x-platafirma: {sob_demanda: true}`."""
    try:
        texto = _resolver_compose_stack(caminho).read_text(encoding="utf-8")
        doc = yaml.safe_load(texto)
    except (OSError, yaml.YAMLError):
        return False
    if not isinstance(doc, Mapping):
        return False
    meta = doc.get("x-platafirma")
    return isinstance(meta, Mapping) and meta.get("sob_demanda") is True


def _stack_sob_demanda(
    slug_stack: str,
    ficha_stack: FichaProducao | None,
    ctx: ContextoProducao,
) -> bool:
    composes = _lista_str(ficha_stack.dados.get("compose")) if ficha_stack else ()
    if not composes:
        for item in ctx.topologia:
            if str(item.get("slug") or "").strip() == slug_stack:
                composes = _lista_str(item.get("compose"))
                break
    return any(_compose_sob_demanda(c) for c in composes)


def _verificar_servico_conteiner(
    alvo_chave: str,
    ficha_svc: FichaProducao,
    conteiner: Mapping[str, Any] | None,
    digests_release: Sequence[str],
    ctx: ContextoProducao,
    ficha_stack: FichaProducao | None = None,
) -> VereditoItem:
    st_chave, nome = normalizar_chave_servico(ficha_svc.chave)
    st_lig, f_stack_lig = _stack_do_servico(ficha_svc, ctx.fichas_stack)
    f_stack = ficha_stack if ficha_stack is not None else f_stack_lig
    st = _slug_stack_servico(f_stack, st_lig or st_chave)
    quando_vive = _primeiro_str(ficha_svc.dados, "quando-vive").strip().lower()
    sob_demanda = _stack_sob_demanda(st, f_stack, ctx) or quando_vive == "sob-demanda"
    declarado = _servico_declarado(ficha_svc)
    if conteiner is None:
        if declarado:
            return item_veredito(
                alvo_chave,
                "sim",
                ctx.regua.servico,
                servido={
                    "servico": nome,
                    "ativo": False,
                    "estado_ficha": _ESTADO_SERVICO_DECLARADO,
                },
            )
        if sob_demanda:
            return item_veredito(
                alvo_chave,
                "sim",
                ctx.regua.servico,
                servido={"servico": nome, "ativo": False, "sob_demanda": True},
            )
        return item_veredito(
            alvo_chave,
            "nao",
            ctx.regua.servico,
            apontamento=(
                "PR1",
                f"stack:{st}",
                f"serviço '{alvo_chave}' sem contêiner em execução no host",
                f"suba a stack com `ops subir instancia stack:{st}`",
            ),
            servido={"servico": nome, "ativo": False},
        )

    apontamentos: list[Apontamento] = []
    c_nome = str(conteiner.get("nome") or nome)
    if declarado and not conteiner.get("ativo") and conteiner.get("saude") != "unhealthy":
        return item_veredito(
            alvo_chave,
            "sim",
            ctx.regua.servico,
            servido={**dict(conteiner), "estado_ficha": _ESTADO_SERVICO_DECLARADO},
        )
    if sob_demanda and not conteiner.get("ativo") and conteiner.get("saude") != "unhealthy":
        return item_veredito(
            alvo_chave,
            "sim",
            ctx.regua.servico,
            servido={**dict(conteiner), "sob_demanda": True},
        )
    if not conteiner.get("ativo") or conteiner.get("saude") == "unhealthy":
        apontamentos.append(
            Apontamento(
                item="PR1",
                alvo=alvo_chave,
                lugar=f"conteiner:{c_nome}",
                exigencia=(
                    f"contêiner '{c_nome}' fora de operação "
                    f"(estado={conteiner.get('estado')}, saude={conteiner.get('saude')})"
                ),
                severidade="bloqueante",
                cura=f"reinicie a stack com `ops reiniciar instancia stack:{st}`",
            )
        )

    digest_serv = str(conteiner.get("digest") or "").strip()
    digest_decl = _digest_declarado_para_servico(ficha_svc, digests_release)
    if digest_decl:
        if not _digests_compativeis(digest_serv, digest_decl):
            apontamentos.append(
                Apontamento(
                    item="PR3",
                    alvo=alvo_chave,
                    lugar=f"conteiner:{c_nome}",
                    exigencia=(
                        f"digest divergente em '{c_nome}': "
                        f"servido={digest_serv or 'ausente'}, declarado={digest_decl}"
                    ),
                    severidade="bloqueante",
                    cura=(
                        f"promova a release declarada ou alinhe `stack:{st}`"
                        if sob_demanda
                        else f"promova a revisão correta ou alinhe a stack com `ops subir instancia stack:{st}`"
                    ),
                )
            )
    elif digests_release:
        if not any(_digests_compativeis(digest_serv, d) for d in digests_release):
            apontamentos.append(
                Apontamento(
                    item="PR3",
                    alvo=alvo_chave,
                    lugar=f"conteiner:{c_nome}",
                    exigencia=(
                        f"digest divergente em '{c_nome}': "
                        f"servido={digest_serv or 'ausente'}, declarado={', '.join(digests_release)}"
                    ),
                    severidade="bloqueante",
                    cura=f"promova a release declarada ou alinhe `stack:{st}`",
                )
            )
    else:
        apontamentos.append(
            Apontamento(
                item="PR5",
                alvo=alvo_chave,
                lugar=f"conteiner:{c_nome}",
                exigencia=f"imagem servida em '{c_nome}' ({digest_serv or conteiner.get('imagem')}) sem digest pinado no fichário",
                severidade="aviso",
                cura="fixe o digest na ficha de imagem ou na release da stack",
            )
        )

    apontamentos.extend(_checar_gate_oauth2(alvo_chave, conteiner, ctx))

    bloqueantes = [a for a in apontamentos if a.severidade == "bloqueante"]
    return VereditoItem(
        alvo=alvo_chave,
        resultado="nao" if bloqueantes else "sim",
        constatacao="divergente" if bloqueantes else "conforme",
        apontamentos=tuple(apontamentos),
        motor=ctx.regua.servico,
        versao_servico=resolver_versao_servico_real(),
        servido=dict(conteiner),
    )


def _servico_em_conta_coleta(ficha_svc: FichaProducao) -> bool:
    return _CONTA_COLETA in ficha_svc.saida.get("roda-em", ())


def _comando_ajudante_coleta(
    env_cmd: str,
    env_bin: str,
    padrao: str,
    *,
    sem_sudo_env: str = "",
) -> list[str]:
    cmd_override = (os.environ.get(env_cmd) or "").strip() if env_cmd else ""
    if cmd_override:
        return shlex.split(cmd_override)
    caminho = (os.environ.get(env_bin) or padrao).strip()
    if sem_sudo_env and os.environ.get(sem_sudo_env) == "1":
        return [caminho]
    return ["sudo", "-n", caminho]


def _executar_ajudante_coleta(
    cmd: Sequence[str],
    *,
    timeout_s: float,
) -> tuple[int, dict[str, Any] | None, str]:
    try:
        cp = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, None, f"tempo esgotado ({int(timeout_s)}s)"
    except OSError as exc:
        return 125, None, f"{type(exc).__name__}: {exc}"
    out = (cp.stdout or "").strip()
    err = (cp.stderr or "").strip()
    dados: dict[str, Any] | None = None
    if out:
        try:
            bruto = json.loads(out)
            if isinstance(bruto, dict):
                dados = bruto
        except ValueError:
            dados = None
    detalhe = (err or out or f"exit {cp.returncode}").splitlines()[0][:200]
    return cp.returncode, dados, detalhe


def _checar_unit_coleta(
    alvo_chave: str,
    unidade: str,
    timeout_s: float,
) -> tuple[dict[str, Any], list[Apontamento]]:
    cmd_ops = [
        *_comando_ajudante_coleta("INFRA_COLETA_OPS_CMD", "PF_COLETA_OPS_BIN", _COLETA_OPS_PADRAO),
        "estado",
        unidade,
        "--sem-log",
    ]
    rc, dados, det = _executar_ajudante_coleta(cmd_ops, timeout_s=timeout_s)
    if dados is None:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="morada:servido",
            recebido=alvo_chave,
            regra=_REGRA_PRODUCAO,
            cura=f"ajudante coleta-ops indisponível ao verificar '{unidade}' ({det})",
        )
    unidades = dados.get("unidades")
    info_unit: dict[str, Any] = {}
    if isinstance(unidades, list):
        for item in unidades:
            if isinstance(item, Mapping) and str(item.get("unidade") or "") == unidade:
                info_unit = dict(item)
                break
        if not info_unit and unidades and isinstance(unidades[0], Mapping):
            info_unit = dict(unidades[0])
    active_state = str(info_unit.get("active_state") or "ausente")
    if rc != 0 or not dados.get("ok") or active_state != "active":
        motivo = str(dados.get("motivo") or f"estado={active_state}")
        return info_unit, [
            Apontamento(
                item="PR1",
                alvo=alvo_chave,
                lugar=f"unidade:{unidade}",
                exigencia=f"unidade '{unidade}' em pf-coleta não está ativa ({motivo})",
                severidade="bloqueante",
                cura=f"verifique ou reinicie '{unidade}' na conta pf-coleta via coleta-ops",
            )
        ]
    unit_file_state = str(info_unit.get("unit_file_state") or "ausente")
    if unit_file_state != "enabled":
        return info_unit, [
            Apontamento(
                item="PR1",
                alvo=alvo_chave,
                lugar=f"unidade:{unidade}",
                exigencia=f"unidade '{unidade}' em pf-coleta está ativa, mas não sobe no boot (unit_file_state={unit_file_state})",
                severidade="bloqueante",
                cura=f"habilite '{unidade}' no boot da conta pf-coleta (systemctl enable) via coleta-ops",
            )
        ]
    return info_unit, []


def _checar_sonda_searxng(
    alvo_chave: str,
    unidade: str,
    timeout_s: float,
) -> tuple[dict[str, Any], list[Apontamento]]:
    cmd_sonda = _comando_ajudante_coleta(
        "",
        "SINAL_COLETA_SONDA",
        _COLETA_SONDA_PADRAO,
        sem_sudo_env="SINAL_COLETA_SONDA_DIRETO",
    )
    rc, dados, det = _executar_ajudante_coleta(cmd_sonda, timeout_s=timeout_s)
    if dados is None:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="morada:servido",
            recebido=alvo_chave,
            regra=_REGRA_PRODUCAO,
            cura=f"ajudante coleta-sonda indisponível ao sondar '{unidade}' ({det})",
        )
    if rc != 0 or not dados.get("ok") or str(dados.get("estado") or "") != "no-ar":
        motivo = str(dados.get("motivo") or f"estado={dados.get('estado')} http={dados.get('http')}")
        return dados, [
            Apontamento(
                item="PR1",
                alvo=alvo_chave,
                lugar=f"sonda:{unidade}",
                exigencia=f"sonda /healthz de '{unidade}' em pf-coleta falhou ({motivo})",
                severidade="bloqueante",
                cura="verifique pf-coleta-searxng.service e o namespace pf-coleta com coleta-ops",
            )
        ]
    return dados, []


def _verificar_servico_coleta(
    alvo_chave: str,
    ficha_svc: FichaProducao,
    ctx: ContextoProducao,
) -> VereditoItem:
    _, nome = normalizar_chave_servico(ficha_svc.chave)
    unidade = _primeiro_str(ficha_svc.dados, "unidade") or f"pf-coleta-{nome}.service"
    timeout_s = min(_TIMEOUT_COLETA_S, max(1.0, ctx.limite_mono - time.monotonic()))
    info_unit, apontamentos = _checar_unit_coleta(alvo_chave, unidade, timeout_s)
    servido: dict[str, Any] = {
        "conta": _CONTA_COLETA,
        "unidade": unidade,
        "estado_unit": info_unit,
    }
    if unidade == _UNIDADE_SEARXNG or nome == "searxng":
        sonda_timeout = min(_TIMEOUT_COLETA_S, max(1.0, ctx.limite_mono - time.monotonic()))
        dados_sonda, ap_sonda = _checar_sonda_searxng(alvo_chave, unidade, sonda_timeout)
        servido["sonda"] = dados_sonda
        apontamentos.extend(ap_sonda)
    bloqueantes = [a for a in apontamentos if a.severidade == "bloqueante"]
    return VereditoItem(
        alvo=alvo_chave,
        resultado="nao" if bloqueantes else "sim",
        constatacao="divergente" if bloqueantes else "conforme",
        apontamentos=tuple(apontamentos),
        motor=ctx.regua.servico,
        versao_servico=resolver_versao_servico_real(),
        servido=servido,
    )


def _verificar_servico_em_conteineres(  # noqa: PLR0913 -- mesma fronteira de _verificar_servico_ficha
    alvo_chave: str,
    ficha_svc: FichaProducao,
    ficha_stack: FichaProducao | None,
    conteineres_stack: Sequence[Mapping[str, Any]],
    digests_release: Sequence[str],
    ctx: ContextoProducao,
) -> tuple[VereditoItem, tuple[str, ...]]:
    """Confere o serviço que nomeia mais de um contêiner: réplica igual ou peça que só ele usa.

    Cada nome da ficha tem de estar no host como estaria sozinho, e um só que falhe reprova o serviço.
    """
    no_host = {str(c.get("nome") or ""): c for c in conteineres_stack if isinstance(c, Mapping)}
    nomes = tuple(dict.fromkeys(_lista_str(ficha_svc.dados.get("conteiner"))))
    apontamentos: list[Apontamento] = []
    servidos: list[dict[str, Any]] = []
    for nome in nomes:
        item = _verificar_servico_conteiner(
            alvo_chave, ficha_svc, no_host.get(nome), digests_release, ctx, ficha_stack=ficha_stack
        )
        apontamentos.extend(replace(a, lugar=f"conteiner:{nome}") for a in item.apontamentos)
        servidos.append({"nome": nome, **dict(item.servido or {})})
    reprovado = any(a.severidade == "bloqueante" for a in apontamentos)
    return (
        VereditoItem(
            alvo=alvo_chave,
            resultado="nao" if reprovado else "sim",
            constatacao="divergente" if reprovado else "conforme",
            apontamentos=tuple(apontamentos),
            motor=ctx.regua.servico,
            versao_servico=resolver_versao_servico_real(),
            servido={"conteineres": servidos},
        ),
        tuple(n for n in nomes if n in no_host),
    )


def _verificar_servico_ficha(  # noqa: PLR0913 -- fronteira interna de verificação de ficha
    alvo_chave: str,
    ficha_svc: FichaProducao,
    ficha_stack: FichaProducao | None,
    conteineres_stack: Sequence[Mapping[str, Any]],
    digests_release: Sequence[str],
    ctx: ContextoProducao,
) -> tuple[VereditoItem, tuple[str, ...]]:
    """Confere o serviço pela ficha e devolve, com o veredito, os contêineres que ele explica."""
    if len(_lista_str(ficha_svc.dados.get("conteiner"))) > 1:
        return _verificar_servico_em_conteineres(
            alvo_chave, ficha_svc, ficha_stack, conteineres_stack, digests_release, ctx
        )
    if _servico_declarado(ficha_svc):
        _, nome = normalizar_chave_servico(ficha_svc.chave)
        cont_decl = _casar_conteiner_do_servico(ficha_svc, conteineres_stack)
        if cont_decl is not None:
            item = _verificar_servico_conteiner(
                alvo_chave, ficha_svc, cont_decl, digests_release, ctx, ficha_stack=ficha_stack
            )
            return item, _lista_str(cont_decl.get("nome"))
        return (
            item_veredito(
                alvo_chave,
                "sim",
                ctx.regua.servico,
                servido={
                    "servico": nome,
                    "ativo": False,
                    "estado_ficha": _ESTADO_SERVICO_DECLARADO,
                },
            ),
            (),
        )
    if _servico_em_conta_coleta(ficha_svc):
        return _verificar_servico_coleta(alvo_chave, ficha_svc, ctx), ()
    quem_poe = _primeiro_str(ficha_svc.dados, "quem-poe-de-pe").strip().lower()
    quando_vive = _primeiro_str(ficha_svc.dados, "quando-vive").strip().lower()
    if quem_poe in _MODOS_SUBIDA_SEM_DAEMON:
        return (
            item_veredito(
                alvo_chave,
                "sim",
                ctx.regua.servico,
                servido={"modo": quem_poe, "quem_poe_de_pe": quem_poe},
            ),
            (),
        )
    if quem_poe == "systemd":
        return _verificar_servico_host(alvo_chave, ficha_svc, ficha_stack, ctx), ()
    if quem_poe != "docker":
        if quando_vive in _QUANDO_VIVE_TRANSITORIO:
            return (
                item_veredito(
                    alvo_chave,
                    "sim",
                    ctx.regua.servico,
                    servido={"modo": quando_vive, "quando_vive": quando_vive},
                ),
                (),
            )
        forma_stack = _primeiro_str(ficha_stack.dados, "forma") if ficha_stack else ""
        sem_compose = ficha_stack is not None and not _lista_str(ficha_stack.dados.get("compose"))
        sem_conteiner_decl = not _primeiro_str(ficha_svc.dados, "conteiner")
        eh_host = (
            bool(_primeiro_str(ficha_svc.dados, "unidade"))
            or bool(_primeiro_str(ficha_svc.dados, "soquete"))
            or forma_stack == "host"
            or (sem_compose and forma_stack != "conteiner" and sem_conteiner_decl)
        )
        if eh_host:
            return _verificar_servico_host(alvo_chave, ficha_svc, ficha_stack, ctx), ()
    cont = _casar_conteiner_do_servico(ficha_svc, conteineres_stack)
    item = _verificar_servico_conteiner(
        alvo_chave, ficha_svc, cont, digests_release, ctx, ficha_stack=ficha_stack
    )
    return item, (_lista_str(cont.get("nome")) if cont is not None else ())


def _checar_prazo_e_ciclo(
    chave: str,
    profundidade: int,
    visitados: set[str],
    itens_prontos: Sequence[VereditoItem],
    ctx: ContextoProducao,
) -> None:
    if profundidade > _PROFUNDIDADE_MAX:
        raise ErroVerificacaoParcial(
            Recusa(
                5,
                "profundidade-excedida",
                onde="descida",
                recebido=chave,
                regra=_REGRA_PRODUCAO,
                cura=f"profundidade máxima ({_PROFUNDIDADE_MAX}) excedida na descida de produção",
            ),
            itens_prontos,
        )
    if chave in visitados:
        raise ErroVerificacaoParcial(
            Recusa(
                5,
                "ciclo-de-partes",
                onde="descida",
                recebido=chave,
                regra=_REGRA_PRODUCAO,
                cura=f"ciclo detectado na descida de partes em '{chave}'",
            ),
            itens_prontos,
        )
    if time.monotonic() > ctx.limite_mono:
        raise ErroVerificacaoParcial(
            Recusa(
                5,
                "tempo-esgotado",
                onde="descida",
                recebido=chave,
                regra=_REGRA_PRODUCAO,
                cura=f"prazo monotônico esgotado antes de inspecionar '{chave}'",
            ),
            itens_prontos,
        )


def _item_achado_sem_ficha(
    c: Mapping[str, Any],
    slug_stack: str,
    ctx: ContextoProducao,
) -> VereditoItem:
    c_nome = str(c.get("nome") or "")
    alvo_c = f"conteiner:{c_nome}"
    aponts = [
        Apontamento(
            item="PR2",
            alvo=alvo_c,
            lugar=f"stack:{slug_stack}",
            exigencia=(
                f"achado sem ficha: contêiner '{c_nome}' em execução na stack "
                f"'{slug_stack}' sem ficha de serviço correspondente no fichário"
            ),
            severidade="bloqueante",
            cura="cadastre a ficha do serviço no fichário ou remova o contêiner com `ops limpar instancia`",
        ),
        *_checar_gate_oauth2(alvo_c, c, ctx),
    ]
    return VereditoItem(
        alvo=alvo_c,
        resultado="nao",
        constatacao="divergente",
        apontamentos=tuple(aponts),
        motor=ctx.regua.servico,
        versao_servico=resolver_versao_servico_real(),
        servido=dict(c),
    )


def _nomes_do_compose(
    slug_stack: str,
    ficha_stack: FichaProducao | None,
    ctx: ContextoProducao,
    *,
    com_profiles: bool,
) -> set[str]:
    composes = _lista_str(ficha_stack.dados.get("compose")) if ficha_stack else ()
    if not composes:
        item_topo = next((i for i in ctx.topologia if str(i.get("slug") or "").strip() == slug_stack), {})
        composes = _lista_str(item_topo.get("compose"))
    projeto = _primeiro_str(ficha_stack.dados, "projeto") if ficha_stack else ""
    nomes: set[str] = set()
    for caminho in composes:
        try:
            doc = yaml.safe_load(_resolver_compose_stack(caminho).read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        servicos = doc.get("services") if isinstance(doc, Mapping) else None
        if not isinstance(servicos, Mapping):
            continue
        projeto_doc = str(doc.get("name") or projeto or slug_stack)
        for nome, corpo in servicos.items():
            if isinstance(corpo, Mapping) and bool(corpo.get("profiles")) == com_profiles:
                nomes.add(str(corpo.get("container_name") or f"{projeto_doc}-{nome}-1"))
    return nomes


def _conteineres_do_compose(
    slug_stack: str,
    ficha_stack: FichaProducao | None,
    ctx: ContextoProducao,
) -> set[str]:
    """Nomes dos contêineres que o compose da stack sempre põe de pé (fora os de `profiles`)."""
    return _nomes_do_compose(slug_stack, ficha_stack, ctx, com_profiles=False)


def _conteineres_de_perfil_do_compose(
    slug_stack: str,
    ficha_stack: FichaProducao | None,
    ctx: ContextoProducao,
) -> set[str]:
    """Nomes dos contêineres de apoio declarados sob `profiles` no compose da stack."""
    return _nomes_do_compose(slug_stack, ficha_stack, ctx, com_profiles=True)


def _itens_de_substrato(  # noqa: PLR0913 -- mesma fronteira de _verificar_servico_ficha
    slug_stack: str,
    ficha_stack: FichaProducao | None,
    conteineres_stack: Sequence[Mapping[str, Any]],
    casados: set[str],
    digests_release: Sequence[str],
    ctx: ContextoProducao,
) -> list[VereditoItem]:
    """Confere o banco que não tem ficha de serviço pela ficha do substrato que nomeia o contêiner.

    O banco que só um serviço usa é parte dele (`shape:servico`), e o contêiner fica declarado no
    substrato. O contêiner conferido entra em `casados`; o que o compose declara e não está no
    host sai divergente, como saía pela ficha de serviço.
    """
    no_host = {str(c.get("nome") or ""): c for c in conteineres_stack}
    esperados: set[str] | None = None
    itens: list[VereditoItem] = []
    for chave in sorted(ctx.fichas_substrato):
        ficha_sub = ctx.fichas_substrato[chave]
        nome = _primeiro_str(ficha_sub.dados, "conteiner")
        if not nome or nome in casados:
            continue
        if nome not in no_host:
            if esperados is None:
                esperados = _conteineres_do_compose(slug_stack, ficha_stack, ctx)
            if nome not in esperados:
                continue
        casados.add(nome)
        itens.append(
            _verificar_servico_conteiner(
                chave, ficha_sub, no_host.get(nome), digests_release, ctx, ficha_stack=ficha_stack
            )
        )
    return itens


_HTTP_OK_SONDA = 200


def _avaliar_rota_rastreador(
    info: Mapping[str, Any],
    motor: str,
) -> tuple[VereditoItem, bool]:
    rota = str(info.get("rota") or "?")
    alvo_chave = f"servico:rastreador:rota:{rota}"
    serv = dict(info)
    if not info.get("disponivel"):
        err = str(info.get("erro") or "rota inalcançável")
        ap = (
            "PR0",
            rota,
            f"rota '{rota}' do rastreador inalcançável: {err}",
            "verifique rastreador-api e repita",
        )
        return item_veredito(alvo_chave, "nao-sei", motor, apontamento=ap, servido=serv), True
    status = info.get("status")
    if status != _HTTP_OK_SONDA:
        ap = (
            "PR1",
            rota,
            f"rota '{rota}' respondeu HTTP {status} (esperado 200)",
            "inspecione ops ler telemetria stack:rastreador",
        )
        return item_veredito(alvo_chave, "nao", motor, apontamento=ap, servido=serv), False
    if not info.get("json_valido"):
        err = str(info.get("erro") or "resposta não é JSON válido")
        ap = (
            "PR1",
            rota,
            f"rota '{rota}' devolveu corpo inválido: {err}",
            "inspecione rastreador-api",
        )
        return item_veredito(alvo_chave, "nao", motor, apontamento=ap, servido=serv), False
    if info.get("tem_item_id"):
        aviso = Apontamento(
            item="PR5",
            alvo=alvo_chave,
            lugar=rota,
            exigencia=(
                f"rota '{rota}' ainda expõe identificador interno item.id "
                "(contração adiada por ordem do dono em #4930)"
            ),
            severidade="aviso",
            cura="promover a contração de item.id e elevar esta checagem para bloqueante",
        )
        return (
            VereditoItem(
                alvo=alvo_chave,
                resultado="sim",
                constatacao="conforme",
                apontamentos=(aviso,),
                motor=motor,
                versao_servico=resolver_versao_servico_real(),
                servido=serv,
            ),
            False,
        )
    return item_veredito(alvo_chave, "sim", motor, servido=serv), False


def _verificar_rotas_rastreador(ctx: ContextoProducao) -> tuple[list[VereditoItem], bool]:
    prazo_ms = int(max(500.0, (ctx.limite_mono - time.monotonic()) * 1000.0))
    if hasattr(ctx.adaptador, "sondar_rotas_rastreador"):
        leituras = ctx.adaptador.sondar_rotas_rastreador(prazo_ms=prazo_ms)
    else:
        leituras = SondasHost().sondar_rotas_rastreador(prazo_ms=prazo_ms)
    itens: list[VereditoItem] = []
    houve_nao_olhado = False
    for info in leituras:
        item, no = _avaliar_rota_rastreador(info, ctx.regua.servico)
        itens.append(item)
        houve_nao_olhado = houve_nao_olhado or no
    return itens, houve_nao_olhado


def _avaliar_projecao_rastreador(
    info: Mapping[str, Any],
    motor: str,
) -> tuple[VereditoItem, bool]:
    alvo_chave = "servico:rastreador:projecao"
    serv = dict(info)
    aponts_disco: list[Apontamento] = []
    if not info.get("rastreador_integro"):
        aponts_disco.append(
            Apontamento(
                item="PR3",
                alvo=alvo_chave,
                lugar=str(info.get("caminho_rastreador") or "projecoes/current/rastreador.json"),
                exigencia=str(info.get("erro_rastreador") or "rastreador.json ausente ou inválido em disco"),
                severidade="bloqueante",
                cura="rode `ops despachar pipeline compilar-projecoes` para recompilar a cópia publicada",
            )
        )
    if not info.get("mapa_integro"):
        aponts_disco.append(
            Apontamento(
                item="PR3",
                alvo=alvo_chave,
                lugar=str(info.get("caminho_mapa") or "projecoes/current/mapa-capacidades.json"),
                exigencia=str(info.get("erro_mapa") or "mapa-capacidades.json ausente ou inválido em disco"),
                severidade="bloqueante",
                cura="rode `ops despachar pipeline compilar-projecoes` para recompilar a cópia publicada",
            )
        )
    if aponts_disco:
        return (
            VereditoItem(
                alvo=alvo_chave,
                resultado="nao",
                constatacao="divergente",
                apontamentos=tuple(aponts_disco),
                motor=motor,
                versao_servico=resolver_versao_servico_real(),
                servido=serv,
            ),
            False,
        )
    if not info.get("disponivel"):
        err = str(info.get("erro") or "/health inalcançável")
        ap = ("PR0", "/health", f"rota '/health' do rastreador inalcançável: {err}", "verifique rastreador-api e repita")
        return item_veredito(alvo_chave, "nao-sei", motor, apontamento=ap, servido=serv), True
    if info.get("status") != _HTTP_OK_SONDA or not info.get("json_valido"):
        detalhe = str(info.get("erro") or f"HTTP {info.get('status')}")
        ap = ("PR1", "/health", f"rota '/health' do rastreador inválida: {detalhe}", "inspecione rastreador-api")
        return item_veredito(alvo_chave, "nao", motor, apontamento=ap, servido=serv), False
    digest_disco = str(info.get("digest_disco") or "").strip()
    digest_servido = str(info.get("digest_servido") or "").strip() or None
    if digest_servido is None:
        aviso = Apontamento(
            item="PR5",
            alvo=alvo_chave,
            lugar="/health",
            exigencia=(
                "rota '/health' do rastreador ainda não expõe projecao_digest "
                "(entrega seguinte #5072 ainda não subiu); integridade em disco conferida"
            ),
            severidade="aviso",
            cura="promover a entrega #5072 para o rastreador expor projecao_digest em /health",
        )
        return (
            VereditoItem(
                alvo=alvo_chave,
                resultado="sim",
                constatacao="conforme",
                apontamentos=(aviso,),
                motor=motor,
                versao_servico=resolver_versao_servico_real(),
                servido=serv,
            ),
            False,
        )
    if digest_servido != digest_disco:
        ap_div = Apontamento(
            item="PR3",
            alvo=alvo_chave,
            lugar="/health",
            exigencia=(
                f"projeção carregada pelo rastreador ({digest_servido[:12]}) diverge "
                f"da cópia publicada em disco ({digest_disco[:12]})"
            ),
            severidade="bloqueante",
            cura="recarregue o rastreador ou confira a montagem de /app/projecoes e repita",
        )
        return (
            VereditoItem(
                alvo=alvo_chave,
                resultado="nao",
                constatacao="divergente",
                apontamentos=(ap_div,),
                motor=motor,
                versao_servico=resolver_versao_servico_real(),
                servido=serv,
            ),
            False,
        )
    return item_veredito(alvo_chave, "sim", motor, servido=serv), False


def _verificar_projecao_rastreador(ctx: ContextoProducao) -> tuple[VereditoItem, bool]:
    prazo_ms = int(max(500.0, (ctx.limite_mono - time.monotonic()) * 1000.0))
    if hasattr(ctx.adaptador, "sondar_projecao_rastreador"):
        info = ctx.adaptador.sondar_projecao_rastreador(prazo_ms=prazo_ms)
    else:
        info = SondasHost().sondar_projecao_rastreador(prazo_ms=prazo_ms)
    return _avaliar_projecao_rastreador(info, ctx.regua.servico)


def _verificar_extras_stack(
    slug_stack: str,
    prontos: Sequence[VereditoItem],
    ctx: ContextoProducao,
) -> list[VereditoItem]:
    if slug_stack == "porta":
        itens_p, no_p = _verificar_stack_porta(ctx)
        if no_p:
            raise parcial_nao_olhado(
                "porta",
                f"stack:{slug_stack}",
                "uma ou mais verificações da stack porta não puderam ser lidas",
                [*prontos, *itens_p],
            )
        return itens_p
    if slug_stack == "leitor-escritor":
        itens_le, no_le = _verificar_daemons_leitor_escritor(("leitor", "escritor"), ctx)
        if no_le:
            raise parcial_nao_olhado(
                "leitor-escritor",
                f"stack:{slug_stack}",
                "um ou mais daemons leitor/escritor não puderam ser conferidos",
                [*prontos, *itens_le],
            )
        return itens_le
    if slug_stack == "rastreador":
        itens_r, no_r = _verificar_rotas_rastreador(ctx)
        item_proj, no_proj = _verificar_projecao_rastreador(ctx)
        itens_rast = [*itens_r, item_proj]
        if no_r or no_proj:
            raise parcial_nao_olhado(
                "rastreador",
                f"stack:{slug_stack}",
                "uma ou mais rotas ou a projeção do rastreador não puderam ser sondadas",
                [*prontos, *itens_rast],
            )
        return itens_rast
    return []


def _itens_de_rotina(
    ficha_stack: FichaProducao,
    prontos: Sequence[VereditoItem],
    ctx: ContextoProducao,
) -> list[VereditoItem]:
    """Confere a stack sem serviço nem contêiner pelas rotinas dela; sem rotina, não há o que olhar."""
    chave_stack = ficha_stack.chave
    slug_stack = chave_stack.removeprefix("stack:")
    itens = list(verificar_rotinas_da_stack(chave_stack, _fichas_de_rotina(ctx), ctx.regua.servico))
    if any(i.resultado == "nao-sei" for i in itens):
        raise parcial_nao_olhado(
            "rotina",
            chave_stack,
            f"uma ou mais rotinas da stack '{slug_stack}' não puderam ser conferidas",
            [*prontos, *itens],
        )
    if itens:
        return itens
    ap_vazia = (
        "PR0",
        chave_stack,
        f"stack '{slug_stack}' sem serviços, rotinas nem contêineres servidos para verificar",
        f"declare os serviços ou as rotinas da stack '{slug_stack}' no fichário ou verifique o estado servido",
    )
    item_vazio = item_veredito(
        chave_stack,
        "nao-sei",
        ctx.regua.servico,
        apontamento=ap_vazia,
        servido={
            "stack": slug_stack,
            "forma": _primeiro_str(ficha_stack.dados, "forma"),
            "conteineres": [],
        },
    )
    raise parcial_nao_olhado(
        "stack",
        chave_stack,
        f"stack '{slug_stack}' sem serviços, rotinas nem contêineres servidos (inconclusivo)",
        [*prontos, item_vazio],
        proximo=f"busca ler {chave_stack}",
    )


def _verificar_stack(  # noqa: PLR0913 -- assinatura de descida hierárquica
    slug_stack: str,
    ctx: ContextoProducao,
    *,
    digests_release: Sequence[str] = (),
    profundidade: int = 0,
    visitados: set[str] | None = None,
    itens_acumulados: list[VereditoItem] | None = None,
) -> list[VereditoItem]:
    chave_stack = f"stack:{slug_stack}"
    vistos = set() if visitados is None else set(visitados)
    prontos = [] if itens_acumulados is None else itens_acumulados
    _checar_prazo_e_ciclo(chave_stack, profundidade, vistos, prontos, ctx)
    vistos.add(chave_stack)

    ficha_stack = ctx.fichas_stack.get(chave_stack)
    conts_stack = _conteineres_da_stack(slug_stack, ficha_stack, ctx)

    if ficha_stack is None:
        extras = _verificar_extras_stack(slug_stack, prontos, ctx)
        if extras:
            return extras
        if conts_stack:
            return [_item_achado_sem_ficha(c, slug_stack, ctx) for c in conts_stack]
        raise Recusa(
            1,
            "alvo-inexistente",
            onde="alvo",
            recebido=chave_stack,
            regra=_REGRA_PRODUCAO,
            cura=f"o alvo '{chave_stack}' não existe no fichário nem no estado servido",
            proximo="busca listar stack",
        )

    if not digests_release:
        linha_release = _linha_da_stack(slug_stack, ctx)
        if linha_release is not None:
            digests_release = tuple(linha_release[1])
    servicos = _servicos_da_stack(ficha_stack, ctx.fichas_servico)
    itens: list[VereditoItem] = []
    casados: set[str] = set()
    for ficha_svc in servicos:
        _checar_prazo_e_ciclo(ficha_svc.chave, profundidade + 1, vistos, [*prontos, *itens], ctx)
        item, nomes_cont = _verificar_servico_ficha(
            ficha_svc.chave, ficha_svc, ficha_stack, conts_stack, digests_release, ctx
        )
        itens.append(item)
        casados.update(nomes_cont)

    itens.extend(
        _itens_de_substrato(slug_stack, ficha_stack, conts_stack, casados, digests_release, ctx)
    )
    perfis_compose = _conteineres_de_perfil_do_compose(slug_stack, ficha_stack, ctx)
    for c in conts_stack:
        c_nome = str(c.get("nome") or "")
        if c_nome and c_nome not in casados:
            if not c.get("ativo") and c_nome in perfis_compose:
                continue
            itens.append(_item_achado_sem_ficha(c, slug_stack, ctx))

    itens.extend(_verificar_extras_stack(slug_stack, [*prontos, *itens], ctx))

    return itens or _itens_de_rotina(ficha_stack, prontos, ctx)


def _verificar_todos_servicos(ctx: ContextoProducao) -> list[VereditoItem]:
    itens: list[VereditoItem] = []
    casados: set[str] = set()
    for chave_svc in sorted(ctx.fichas_servico):
        ficha_svc = ctx.fichas_servico[chave_svc]
        st, ficha_stack = _stack_do_servico(ficha_svc, ctx.fichas_stack)
        conts_st = _conteineres_da_stack(st, ficha_stack, ctx)
        item, nomes_cont = _verificar_servico_ficha(
            chave_svc, ficha_svc, ficha_stack, conts_st, (), ctx
        )
        itens.append(item)
        casados.update(nomes_cont)

    perfis_por_stack: dict[str, set[str]] = {}
    for chave_st, ficha_st in sorted(ctx.fichas_stack.items()):
        slug = chave_st.removeprefix("stack:")
        conts_st = _conteineres_da_stack(slug, ficha_st, ctx)
        itens.extend(_itens_de_substrato(slug, ficha_st, conts_st, casados, (), ctx))
        perfis_por_stack[slug] = _conteineres_de_perfil_do_compose(slug, ficha_st, ctx)

    for c in ctx.retrato_host.get("conteineres") or []:
        if not isinstance(c, Mapping):
            continue
        c_nome = str(c.get("nome") or "")
        if c_nome and c_nome not in casados:
            st = _stack_do_conteiner_resolvida(c, ctx.topologia) or "host"
            if not c.get("ativo") and c_nome in perfis_por_stack.get(st, ()):
                continue
            itens.append(_item_achado_sem_ficha(c, st, ctx))

    itens.extend(_verificar_extras_stack("leitor-escritor", itens, ctx))
    return itens


def _verificar_servico_especial(chave_alvo: str, ctx: ContextoProducao) -> list[VereditoItem] | None:
    if chave_alvo in ("servico:*", "servico"):
        return _verificar_todos_servicos(ctx)
    resto = chave_alvo.removeprefix("servico:")
    if resto in ("porta", "porta:porta"):
        return _verificar_extras_stack("porta", [], ctx)
    if resto in (
        "leitor-escritor",
        "leitor",
        "escritor",
        "leitor-escritor:leitor",
        "leitor-escritor:escritor",
    ):
        nomes = ("leitor", "escritor") if resto == "leitor-escritor" else (resto.split(":")[-1],)
        itens_le, no_le = _verificar_daemons_leitor_escritor(nomes, ctx)
        if no_le:
            raise parcial_nao_olhado(
                "leitor-escritor",
                chave_alvo,
                "um ou mais daemons leitor/escritor não puderam ser conferidos",
                itens_le,
            )
        return itens_le
    return None


def _verificar_servico_unico(chave_alvo: str, ctx: ContextoProducao) -> list[VereditoItem]:
    especial = _verificar_servico_especial(chave_alvo, ctx)
    if especial is not None:
        return especial

    st, nome = normalizar_chave_servico(chave_alvo)
    ficha_svc = _achar_ficha_servico(chave_alvo, ctx.fichas_servico)
    if ficha_svc is not None:
        st, ficha_stack = _stack_do_servico(ficha_svc, ctx.fichas_stack)
    else:
        ficha_stack = ctx.fichas_stack.get(f"stack:{st}") if st else None
    conts_stack = _conteineres_da_stack(st, ficha_stack, ctx) if st else []
    if not conts_stack:
        conts_stack = [
            dict(c)
            for c in (ctx.retrato_host.get("conteineres") or [])
            if isinstance(c, Mapping)
            and (c.get("nome") == nome or c.get("servico_compose") == nome)
        ]

    if ficha_svc is None:
        cont_encontrado = next(
            (c for c in conts_stack if c.get("nome") == nome or c.get("servico_compose") == nome),
            None,
        )
        nome_cont = str((cont_encontrado or {}).get("nome") or "")
        ficha_sub = next(
            (
                f
                for f in ctx.fichas_substrato.values()
                if nome_cont and _primeiro_str(f.dados, "conteiner") == nome_cont
            ),
            None,
        )
        if ficha_sub is not None:
            return [
                _verificar_servico_conteiner(
                    ficha_sub.chave, ficha_sub, cont_encontrado, (), ctx, ficha_stack=ficha_stack
                )
            ]
        prazo_ms = int(max(500.0, (ctx.limite_mono - time.monotonic()) * 1000.0))
        unit_encontrada: dict[str, Any] | None = None
        if cont_encontrado is None:
            try:
                unit_encontrada = _ler_servido_json(
                    ctx.adaptador, "unidade", f"unidade:{nome}.service", f"{nome}.service", prazo_ms
                )
            except Recusa as exc:
                if exc.saida != 1:
                    raise
        if cont_encontrado is not None or (unit_encontrada and unit_encontrada.get("ativo")):
            aponts = [
                Apontamento(
                    item="PR2",
                    alvo=chave_alvo,
                    lugar=f"stack:{st}" if st else "host",
                    exigencia=f"achado sem ficha: '{chave_alvo}' está de pé no host sem ficha no fichário",
                    severidade="bloqueante",
                    cura="cadastre a ficha do serviço no fichário ou remova a sobra com `ops limpar instancia`",
                )
            ]
            if cont_encontrado is not None:
                aponts.extend(_checar_gate_oauth2(chave_alvo, cont_encontrado, ctx))
            return [
                VereditoItem(
                    alvo=chave_alvo,
                    resultado="nao",
                    constatacao="divergente",
                    apontamentos=tuple(aponts),
                    motor=ctx.regua.servico,
                    versao_servico=resolver_versao_servico_real(),
                    servido=cont_encontrado or unit_encontrada,
                )
            ]
        raise Recusa(
            1,
            "alvo-inexistente",
            onde="alvo",
            recebido=chave_alvo,
            regra=_REGRA_PRODUCAO,
            cura=f"o serviço '{chave_alvo}' não existe no fichário nem no host",
            proximo="busca listar servico",
        )

    item, _ = _verificar_servico_ficha(chave_alvo, ficha_svc, ficha_stack, conts_stack, (), ctx)
    return [item]


def _checar_sha_release_servido(
    chave_alvo: str,
    fam: str,
    sha_esperado: str,
    rel_serv: Mapping[str, Any] | None,
    ctx: ContextoProducao,
) -> list[VereditoItem]:
    sha_ped_low = sha_esperado.strip().lower()
    if not sha_ped_low:
        return []
    sha_serv = str((rel_serv or {}).get("sha") or "").strip().lower()
    if sha_serv and not (sha_serv.startswith(sha_ped_low) or sha_ped_low.startswith(sha_serv)):
        ap = (
            "PR4",
            f"release:{fam}",
            f"revisão servida ({sha_serv[:12]}) diverge do sha da release verificada ({sha_ped_low[:12]})",
            f"promova a release esperada com `ops promover arvore-da-release {chave_alvo}`",
        )
        serv = dict(rel_serv) if isinstance(rel_serv, Mapping) else {"sha": sha_serv}
        return [item_veredito(chave_alvo, "nao", ctx.regua.servico, apontamento=ap, servido=serv)]
    if not sha_serv and isinstance(rel_serv, Mapping):
        ap = (
            "PR4",
            f"release:{fam}",
            f"release '{fam}' sem sha servido no host (esperado {sha_ped_low[:12]})",
            f"promova a release esperada com `ops promover arvore-da-release {chave_alvo}`",
        )
        return [item_veredito(chave_alvo, "nao", ctx.regua.servico, apontamento=ap, servido=dict(rel_serv))]
    return []


def _itens_da_stack_nao_olhada(
    alvo_stack: str,
    parcial: ErroVerificacaoParcial,
    ctx: ContextoProducao,
) -> list[VereditoItem]:
    """Itens da stack que não pôde ser lida por inteiro, sempre com ao menos um inconclusivo."""
    itens = list(parcial.itens)
    if any(i.resultado == "nao-sei" for i in itens):
        return itens
    ap = (
        "PR0",
        alvo_stack,
        str(parcial.recusa.cura),
        f"repita com `ops verificar instancia {alvo_stack} --regua checklist:declarado`",
    )
    return [*itens, item_veredito(alvo_stack, "nao-sei", ctx.regua.servico, apontamento=ap)]


def _juntar_itens_da_stack(
    slug_stack: str,
    chave_alvo: str,
    digests_release: Sequence[str],
    itens: list[VereditoItem],
    ctx: ContextoProducao,
) -> None:
    """Acrescenta a `itens` a conferência da stack; a que não pôde ser lida entra inconclusiva.

    Assim uma stack sem resposta não esconde o veredito das outras da mesma release.
    """
    try:
        itens.extend(
            _verificar_stack(
                slug_stack,
                ctx,
                digests_release=tuple(digests_release),
                profundidade=1,
                visitados={chave_alvo},
            )
        )
    except ErroVerificacaoParcial as exc:
        itens.extend(_itens_da_stack_nao_olhada(f"stack:{slug_stack}", exc, ctx))
        if exc.recusa.codigo != "parte-nao-olhada":
            raise ErroVerificacaoParcial(exc.recusa, itens) from exc


def _verificar_release_unica(
    chave_alvo: str,
    ficha_rel: FichaProducao,
    ctx: ContextoProducao,
) -> list[VereditoItem]:
    releases = ctx.retrato_host.get("releases") or {}
    itens: list[VereditoItem] = []
    for alvo_stack, attrs in _stacks_da_release(ficha_rel):
        st_slug = alvo_stack.removeprefix("stack:")
        ficha_st = ctx.fichas_stack.get(alvo_stack)
        conteineres = _conteineres_da_stack(st_slug, ficha_st, ctx)
        for repo, sha in _fontes_da_linha(attrs).items():
            em_uso = revisao_dos_conteineres(conteineres, repo)
            servida = {"familia": repo, "sha": em_uso} if em_uso else releases.get(repo)
            itens.extend(
                _checar_sha_release_servido(f"release:{st_slug}:{sha}", repo, sha, servida, ctx)
            )
        _juntar_itens_da_stack(st_slug, chave_alvo, _digests_da_linha(attrs, ctx), itens, ctx)
    if not itens:
        itens.append(item_veredito(chave_alvo, "sim", ctx.regua.servico, servido={"stacks": 0}))
    return itens


def _verificar_release(chave_alvo: str, ctx: ContextoProducao) -> list[VereditoItem]:
    ficha_rel = ctx.fichas_release.get(chave_alvo)
    if ficha_rel is not None and (
        chave_alvo == CHAVE_RELEASE_DA_CASA or _stacks_da_release(ficha_rel)
    ):
        return _verificar_release_unica(chave_alvo, ficha_rel, ctx)

    resto = chave_alvo.removeprefix("release:")
    slug_stack, _, sha_pedido = resto.partition(":")
    digests_release: list[str] = []

    linha_release = _linha_da_stack(slug_stack, ctx)
    if linha_release is not None:
        if not sha_pedido and linha_release[0]:
            sha_pedido = linha_release[0]
        if linha_release[1]:
            digests_release = list(linha_release[1])

    releases = ctx.retrato_host.get("releases") or {}
    ficha_st = ctx.fichas_stack.get(f"stack:{slug_stack}")
    fam = _repositorio_da_stack(slug_stack, ficha_st, ctx)
    rel_serv = (
        releases.get(fam) or releases.get(slug_stack) or releases.get(f"platafirma-{slug_stack}")
    )
    sha_serv = str((rel_serv or {}).get("sha") or "").strip().lower()

    itens = _checar_sha_release_servido(chave_alvo, fam, sha_pedido, rel_serv, ctx)

    if ficha_st is None and rel_serv is not None:
        stacks_da_familia = [
            ch.removeprefix("stack:")
            for ch, f_st in sorted(ctx.fichas_stack.items())
            if _repositorio_da_stack(ch.removeprefix("stack:"), f_st, ctx) == fam
        ]
        if stacks_da_familia:
            for st_slug in stacks_da_familia:
                _juntar_itens_da_stack(st_slug, chave_alvo, digests_release, itens, ctx)
            return itens
        if not itens:
            serv = dict(rel_serv) if isinstance(rel_serv, Mapping) else {"sha": sha_serv}
            itens.append(item_veredito(chave_alvo, "sim", ctx.regua.servico, servido=serv))
        return itens

    itens_stack = _verificar_stack(
        slug_stack,
        ctx,
        digests_release=tuple(digests_release),
        profundidade=1,
        visitados={chave_alvo},
        itens_acumulados=itens,
    )
    return [*itens, *itens_stack]


def _coletar_parciais_banco_fora(  # noqa: PLR0913 -- fronteira interna de coleta parcial
    pedido: PedidoVerificacao,
    classe_alvo: str,
    regua_casada: ReguaCasada,
    adaptador: Any,
    ambiente: AmbienteVerificacao,
    erro_banco: Recusa,
) -> None:
    prazo_ms = int(max(500.0, ambiente.prazo_s * 1000.0))
    retrato_host = _ler_servido_json(adaptador, "host", "host:casa", "", prazo_ms)
    topologia = _carregar_topologia_segura(ambiente)
    itens: list[VereditoItem] = []

    for chave in pedido.alvos:
        servido_alvo: dict[str, Any]
        if classe_alvo == "servico":
            st, nome = normalizar_chave_servico(chave)
            conts = [
                c
                for c in (retrato_host.get("conteineres") or [])
                if isinstance(c, Mapping)
                and (chave == "servico:*" or c.get("nome") == nome or c.get("servico_compose") == nome)
            ]
            unit_dados: dict[str, Any] | None = None
            if chave != "servico:*":
                try:
                    unit_dados = _ler_servido_json(
                        adaptador, "unidade", f"unidade:{nome}.service", f"{nome}.service", prazo_ms
                    )
                except Recusa as exc:
                    if exc.saida != 1:
                        raise
            servido_alvo = {
                "stack": st,
                "servico": nome,
                "conteineres": conts,
                "unidade": unit_dados,
                "release": (retrato_host.get("releases") or {}).get(st),
            }
        elif classe_alvo == "stack":
            slug = chave.removeprefix("stack:")
            conts = [
                c
                for c in (retrato_host.get("conteineres") or [])
                if isinstance(c, Mapping)
                and (
                    _stack_do_conteiner_resolvida(c, topologia) == slug
                    or str(c.get("projeto") or "") == slug
                )
            ]
            servido_alvo = {
                "stack": slug,
                "conteineres": conts,
                "units_usuario": retrato_host.get("units_usuario") or [],
                "release": (retrato_host.get("releases") or {}).get(slug),
            }
        else:
            slug = chave.removeprefix("release:").split(":", 1)[0]
            servido_alvo = {
                "release": (retrato_host.get("releases") or {}).get(slug)
                or (retrato_host.get("releases") or {}).get(f"platafirma-{slug}"),
                "conteineres": [
                    c
                    for c in (retrato_host.get("conteineres") or [])
                    if isinstance(c, Mapping)
                    and (
                        _stack_do_conteiner_resolvida(c, topologia) == slug
                        or str(c.get("projeto") or "") == slug
                    )
                ],
            }

        ap = (
            "PR0",
            "fichario",
            f"banco casa indisponível ({erro_banco.cura}): lado servido lido no host e lado declarado em nao-sei",
            "restabeleça casa-db e repita a verificação de produção",
        )
        itens.append(item_veredito(chave, "nao-sei", regua_casada.servico, apontamento=ap, servido=servido_alvo))

    raise parcial_nao_olhado(
        "fichario",
        ",".join(pedido.alvos),
        "banco casa indisponível; o lado servido foi lido no host e o lado declarado ficou em nao-sei (inconclusivo)",
        itens,
        proximo=f"ops verificar instancia {pedido.alvos[0]} --regua declarado",
    )


def _despachar_classe_operacao(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    regua_casada: ReguaCasada,
    ambiente: AmbienteVerificacao,
    retrato: Any | None,
) -> VereditoEmitido:
    despachantes: dict[str, Any] = {
        "verbo": lambda: verificar_verbo(pedido, regua_casada, ambiente, retrato=retrato),
        "skill": lambda: verificar_skill(pedido, regua_casada, ambiente),
        "jobs": lambda: verificar_jobs(pedido, regua_casada, ambiente),
        "unit": lambda: verificar_unit(pedido, regua_casada, ambiente),
        "procedencia": lambda: verificar_procedencia(pedido, regua_casada, ambiente),
        "ferramental": lambda: verificar_ferramental(pedido, regua_casada, ambiente),
        "dependencias": lambda: verificar_dependencias(pedido, regua_casada, ambiente),
        "front": lambda: verificar_front_producao(pedido, regua_casada, ambiente),
    }
    itens = despachantes[classe_alvo]()
    alvos_verif = tuple(
        AlvoVerificado(
            chave=ch,
            classe=classe_alvo,
            slug=ch.split(":", 1)[1] if ":" in ch else ch,
            versao="producao",
        )
        for ch in pedido.alvos
    )
    return agregar_vereditos(regua_casada, alvos_verif, tuple(itens), ambiente)


def _despachar_modulo_dedicado(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    regua_casada: ReguaCasada,
    ambiente: AmbienteVerificacao,
    retrato: Any | None,
) -> VereditoEmitido | None:
    if classe_alvo in CLASSES_PRODUCAO_SEG or classe_alvo in CLASSES_PRODUCAO_HOST:
        itens_mod = (
            executar_verificacao_seguranca(pedido, classe_alvo, regua_casada, ambiente)
            if classe_alvo in CLASSES_PRODUCAO_SEG
            else executar_verificacao_host(pedido, classe_alvo, regua_casada, ambiente)
        )
        alvos_mod = tuple(
            AlvoVerificado(
                chave=chave,
                classe=classe_alvo,
                slug=chave.split(":", 1)[1] if ":" in chave else chave,
                versao="producao",
            )
            for chave in pedido.alvos
        )
        return agregar_vereditos(regua_casada, alvos_mod, tuple(itens_mod), ambiente)
    if classe_alvo in _CLASSES_OPERACAO_MODULO or classe_alvo in _CLASSES_ARTEFATOS_MODULO:
        return _despachar_classe_operacao(pedido, classe_alvo, regua_casada, ambiente, retrato)
    return None


def executar_producao(  # noqa: PLR0913 -- assinatura de fronteira entre núcleo e executor
    pedido: PedidoVerificacao,
    classe_alvo: str,
    regua_casada: ReguaCasada,
    *,
    retrato: Any | None,
    erro_banco: Recusa | None,
    ambiente: AmbienteVerificacao,
) -> VereditoEmitido:
    """Executa o confronto servido × declarado no plano `producao`."""
    dedicado = _despachar_modulo_dedicado(pedido, classe_alvo, regua_casada, ambiente, retrato)
    if dedicado is not None:
        return dedicado

    adaptador = _obter_adaptador_servido(ambiente)
    if erro_banco is not None:
        _coletar_parciais_banco_fora(
            pedido, classe_alvo, regua_casada, adaptador, ambiente, erro_banco
        )

    limite_mono = time.monotonic() + max(1.0, float(ambiente.prazo_s))
    prazo_ms = int(max(500.0, (limite_mono - time.monotonic()) * 1000.0))
    retrato_host = _ler_servido_json(adaptador, "host", "host:casa", "", prazo_ms)

    try:
        fichas_svc, fichas_stack, fichas_img, fichas_rel, fichas_sub = _carregar_fichas_producao(
            retrato, ambiente
        )
    except Recusa as exc:
        if exc.saida in (3, 5):
            _coletar_parciais_banco_fora(
                pedido, classe_alvo, regua_casada, adaptador, ambiente, exc
            )
        raise

    ctx = ContextoProducao(
        regua=regua_casada,
        ambiente=ambiente,
        adaptador=adaptador,
        retrato_host=retrato_host,
        fichas_servico=fichas_svc,
        fichas_stack=fichas_stack,
        fichas_imagem=fichas_img,
        fichas_release=fichas_rel,
        fichas_substrato=fichas_sub,
        topologia=_carregar_topologia_segura(ambiente),
        limite_mono=limite_mono,
        retrato=retrato,
    )

    itens: list[VereditoItem] = []
    alvos_verif: list[AlvoVerificado] = []
    for chave in pedido.alvos:
        if time.monotonic() > limite_mono:
            raise ErroVerificacaoParcial(
                Recusa(
                    5,
                    "tempo-esgotado",
                    onde="producao",
                    recebido=chave,
                    regra=_REGRA_PRODUCAO,
                    cura=f"prazo monotônico esgotado antes de inspecionar '{chave}'",
                ),
                itens,
            )
        alvos_verif.append(
            AlvoVerificado(
                chave=chave,
                classe=classe_alvo,
                slug=chave.split(":", 1)[1] if ":" in chave else chave,
                versao="producao",
            )
        )
        try:
            if classe_alvo == "servico":
                itens.extend(_verificar_servico_unico(chave, ctx))
            elif classe_alvo == "stack":
                slug = chave.removeprefix("stack:")
                itens.extend(_verificar_stack(slug, ctx, itens_acumulados=itens))
            elif classe_alvo == "release":
                itens.extend(_verificar_release(chave, ctx))
            else:
                raise Recusa(
                    2,
                    "regua-incompativel",
                    onde="alvo",
                    recebido=chave,
                    regra=_REGRA_PRODUCAO,
                    cura=f"a verificação de produção não suporta a classe '{classe_alvo}'",
                )
        except Recusa as exc:
            if exc.saida in (3, 5) and itens:
                raise ErroVerificacaoParcial(exc, itens) from exc
            raise

    return agregar_vereditos(regua_casada, tuple(alvos_verif), tuple(itens), ambiente)


class JulgadorProducao:
    """Adaptador `JulgadorProtocol` para verificações de produção (serviço, stack, release e operação)."""

    def __init__(
        self,
        ambiente: AmbienteVerificacao,
        *,
        retrato: Any | None = None,
        erro_banco: Recusa | None = None,
    ) -> None:
        self._ambiente = ambiente
        self._retrato = retrato
        self._erro_banco = erro_banco

    def julgar(self, quesito: QuesitoResolvido, alvo: AlvoColhido) -> ResultadoJulgamento:
        regua = ReguaFicha(
            chave=quesito.chave,
            forma=quesito.forma,
            sobre=quesito.trata_de,
            contra_o_que=quesito.contra_o_que,
            garantido_por=quesito.apoia_se_em,
            versao=quesito.versao,
            itens=quesito.itens,
        )
        rc = ReguaCasada(
            forma=quesito.forma,
            servico=quesito.apoia_se_em,
            reguas=(regua,),
            contra_o_que=quesito.contra_o_que,
        )
        pedido = PedidoVerificacao(alvos=(alvo.chave_canonica,), reguas=(quesito.chave,))
        emitido = executar_producao(
            pedido,
            alvo.classe,
            rc,
            retrato=self._retrato,
            erro_banco=self._erro_banco,
            ambiente=self._ambiente,
        )
        abst = tuple(emitido.nao_julgados) or ("inconclusivo",) if emitido.resultado == "nao-sei" else ()
        return ResultadoJulgamento(
            servico=emitido.motor or quesito.apoia_se_em,
            versao_servico=resolver_versao_servico_real(),
            apontamentos=emitido.apontamentos,
            nao_julgados=tuple(NaoJulgado(item=nj) for nj in emitido.nao_julgados),
            abstencoes_bloqueantes=abst,
            modo="enquadrou",
            metodo="deterministico",
        )
