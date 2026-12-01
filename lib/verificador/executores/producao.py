"""Executor de produção: confronta estado servido no host × declarado no fichário (story #4397).

Lê o lado servido em processo pela morada `servido` (`platafirma-leitor-escritor@leitura/moradas/servido.py`)
sem depender do banco `casa-db`, do daemon `leitor.service` nem do verbo `ops`, e confronta com o lado
declarado no fichário e na projeção de topologia (`lib/topologia.py`).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from busca.catalogo_db import SQL_FICHA_INTEIRA
from cliente_io.recusa import Recusa
from topologia import carregar_topologia_projecao, stack_do_container

from ..agregador import agregar_vereditos
from ..conteudos import traduzir_recusa_retrato
from ..tipos import (
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    ErroVerificacaoParcial,
    PedidoVerificacao,
    ReguaCasada,
    VereditoEmitido,
    VereditoItem,
)

_REGRA_PRODUCAO = "ato:verificar §Como o veredito se forma?"
_PROFUNDIDADE_MAX = 4
_MIN_PREFIXO_HEX = 12
_PARTES_SERVICO_CANONICO = 3
_PARTES_SERVICO_LEGADO = 2
_RE_SUFIXO_HEX = re.compile(r"-([0-9a-fA-F]{12,64})$")
_RE_DIGEST = re.compile(r"sha256:([0-9a-fA-F]{12,64})")
_RE_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")

_SQL_LISTAR_CLASSE = """
SELECT f.uuid::text AS uuid, f.chave_humana AS chave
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
    chegada: Mapping[str, tuple[str, ...]]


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
    topologia: tuple[dict[str, Any], ...]
    limite_mono: float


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


def _garantir_caminho_leitor_escritor() -> None:
    candidatos: list[Path] = []
    env_dir = (os.environ.get("PF_LEITOR_ESCRITOR_DIR") or "").strip()
    if env_dir:
        candidatos.append(Path(env_dir))
    rel_cur = Path(os.environ.get("PLATAFIRMA_RELEASE") or "/opt/platafirma/current")
    candidatos.append(rel_cur / "leitor-escritor")
    rel_raiz = Path(
        os.environ.get("PF_RELEASE_RAIZ")
        or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
        or "/opt/platafirma"
    )
    candidatos.append(rel_raiz / "platafirma-leitor-escritor" / "current")
    for pasta in candidatos:
        if (pasta / "leitura" / "moradas" / "servido.py").is_file():
            texto = str(pasta)
            if texto not in sys.path:
                sys.path.insert(0, texto)
            return


def _obter_adaptador_servido(ambiente: AmbienteVerificacao) -> Any:
    if ambiente.adaptador_servido is not None:
        return ambiente.adaptador_servido
    _garantir_caminho_leitor_escritor()
    try:
        from leitura.moradas.servido import AdaptadorServido
    except ImportError as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="morada:servido",
            recebido="leitura.moradas.servido",
            regra=_REGRA_PRODUCAO,
            cura=f"morada servido indisponível no ambiente Python ({exc})",
        ) from exc
    return AdaptadorServido()


def _criar_alvo_morada(classe: str, chave: str, endereco: str) -> tuple[Any, Any]:
    _garantir_caminho_leitor_escritor()
    try:
        from leitura.tipos import AlvoResolvido, SeletorParte

        alvo = AlvoResolvido(
            chave_pedida=chave,
            chave_canonica=chave,
            classe=classe,
            morada="servido",
            endereco=endereco,
            universo_fechado=False,
            digest_release=None,
        )
        return alvo, SeletorParte()
    except ImportError:
        from types import SimpleNamespace

        alvo = SimpleNamespace(
            chave_pedida=chave,
            chave_canonica=chave,
            classe=classe,
            morada="servido",
            endereco=endereco,
            universo_fechado=False,
            digest_release=None,
        )
        return alvo, SimpleNamespace()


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
            cura=f"falha na morada servido ao ler {chave}: {exc}",
        ) from exc
    if not obj.dados:
        return {}
    dados = json.loads(obj.dados.decode("utf-8"))
    return dados if isinstance(dados, dict) else {}


def _converter_ficha_crua(chave: str, classe: str, bruto: Mapping[str, Any]) -> FichaProducao:
    dados_brutos = bruto.get("dados") or bruto.get("campos") or {}
    dados = dict(dados_brutos) if isinstance(dados_brutos, Mapping) else {}
    ligs = bruto.get("ligacoes") if isinstance(bruto.get("ligacoes"), Mapping) else {}
    saida_raw = ligs.get("saida") if isinstance(ligs.get("saida"), Mapping) else {}
    cheg_raw = ligs.get("chegada") if isinstance(ligs.get("chegada"), Mapping) else {}
    saida = {str(k): _lista_str(v) for k, v in saida_raw.items()}
    chegada = {str(k): _lista_str(v) for k, v in cheg_raw.items()}
    return FichaProducao(
        chave=str(bruto.get("chave") or chave),
        classe=str(bruto.get("classe") or classe),
        dados=dados,
        saida=saida,
        chegada=chegada,
    )


def _carregar_classe_retrato(retrato: Any, classe: str) -> dict[str, FichaProducao]:
    try:
        linhas = retrato.consultar(_SQL_LISTAR_CLASSE, classe)
    except Recusa as exc:
        raise traduzir_recusa_retrato(exc) from exc
    out: dict[str, FichaProducao] = {}
    for linha in linhas:
        uuid_f = str(linha.get("uuid") or "")
        chave = str(linha.get("chave") or "")
        if not uuid_f or not chave:
            continue
        try:
            det = retrato.consultar(SQL_FICHA_INTEIRA, uuid_f)
        except Recusa as exc:
            raise traduzir_recusa_retrato(exc) from exc
        if det and isinstance(det[0].get("ficha"), Mapping):
            out[chave] = _converter_ficha_crua(chave, classe, det[0]["ficha"])
    return out


def _carregar_fichas_producao(
    retrato: Any | None,
    ambiente: AmbienteVerificacao,
) -> tuple[
    dict[str, FichaProducao],
    dict[str, FichaProducao],
    dict[str, FichaProducao],
    dict[str, FichaProducao],
]:
    if ambiente.fichario_producao is not None:
        fp = ambiente.fichario_producao
        return (
            {k: _converter_ficha_crua(k, "servico", v) if isinstance(v, Mapping) else v for k, v in fp.get("servico", {}).items()},
            {k: _converter_ficha_crua(k, "stack", v) if isinstance(v, Mapping) else v for k, v in fp.get("stack", {}).items()},
            {k: _converter_ficha_crua(k, "imagem", v) if isinstance(v, Mapping) else v for k, v in fp.get("imagem", {}).items()},
            {k: _converter_ficha_crua(k, "release", v) if isinstance(v, Mapping) else v for k, v in fp.get("release", {}).items()},
        )
    if retrato is None:
        return {}, {}, {}, {}
    return (
        _carregar_classe_retrato(retrato, "servico"),
        _carregar_classe_retrato(retrato, "stack"),
        _carregar_classe_retrato(retrato, "imagem"),
        _carregar_classe_retrato(retrato, "release"),
    )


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
    if _RE_SHA.fullmatch(limpo):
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


def _servicos_da_stack(
    slug_stack: str,
    ficha_stack: FichaProducao | None,
    fichas_servico: Mapping[str, FichaProducao],
) -> list[FichaProducao]:
    chave_stack = f"stack:{slug_stack}"
    encontrados: dict[str, FichaProducao] = {}
    if ficha_stack is not None:
        for ch in ficha_stack.chegada.get("faz-parte-de", ()):
            if ch in fichas_servico:
                encontrados[ch] = fichas_servico[ch]
    for chave, ficha in fichas_servico.items():
        if chave_stack in ficha.saida.get("faz-parte-de", ()):
            encontrados[chave] = ficha
            continue
        st, _ = normalizar_chave_servico(chave)
        if st == slug_stack:
            encontrados[chave] = ficha
    return [encontrados[k] for k in sorted(encontrados)]


def _digest_declarado_para_servico(
    ficha_svc: FichaProducao,
    digests_release: Sequence[str],
    ctx: ContextoProducao,
) -> str:
    direto = _primeiro_str(ficha_svc.dados, "digest")
    if direto:
        return _normalizar_hex_digest(direto)
    for lig_tipo in ("usa", "mapeia", "roda", "deriva-de"):
        for destino in ficha_svc.saida.get(lig_tipo, ()):
            if destino in ctx.fichas_imagem:
                dig = _digest_da_ficha_imagem(ctx.fichas_imagem[destino])
                if dig:
                    return dig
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
    for c in candidatos:
        c_nome = str(c.get("nome") or "")
        c_svc = str(c.get("servico_compose") or "")
        if nome_decl and c_nome == nome_decl:
            return dict(c)
        if c_nome == nome or c_svc == nome or c_nome == f"{st}-{nome}":
            return dict(c)
        if c_nome.startswith(f"{st}-{nome}-") or c_nome.startswith(f"{nome}-"):
            return dict(c)
    return None


def _verificar_servico_host(
    alvo_chave: str,
    ficha_svc: FichaProducao,
    ficha_stack: FichaProducao | None,
    ctx: ContextoProducao,
) -> VereditoItem:
    st, nome = normalizar_chave_servico(ficha_svc.chave)
    unidade = _primeiro_str(ficha_svc.dados, "unidade") or f"{nome}.service"
    soquete = _primeiro_str(ficha_svc.dados, "soquete")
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
                cura=f"suba ou reinicie a stack com `ops subir instancia stack:{st}` e repita a verificação",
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
        fam = _primeiro_str(ficha_stack.dados, "familia-de-release") if ficha_stack else st
        releases = ctx.retrato_host.get("releases") or {}
        rel_info = releases.get(fam) or releases.get(st) or releases.get(f"platafirma-{st}")
        sha_atual = str((rel_info or {}).get("sha") or "").strip().lower()
        if sha_servido and sha_atual and not (
            sha_atual.startswith(sha_servido) or sha_servido.startswith(sha_atual)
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
        servido=dados_unit or {"unidade": unidade, "ativo": False},
    )


def _verificar_servico_conteiner(
    alvo_chave: str,
    ficha_svc: FichaProducao,
    conteiner: Mapping[str, Any] | None,
    digests_release: Sequence[str],
    ctx: ContextoProducao,
) -> VereditoItem:
    st, nome = normalizar_chave_servico(ficha_svc.chave)
    apontamentos: list[Apontamento] = []
    if conteiner is None:
        apontamentos.append(
            Apontamento(
                item="PR1",
                alvo=alvo_chave,
                lugar=f"stack:{st}",
                exigencia=f"serviço '{alvo_chave}' sem contêiner em execução no host",
                severidade="bloqueante",
                cura=f"suba a stack com `ops subir instancia stack:{st}`",
            )
        )
        return VereditoItem(
            alvo=alvo_chave,
            resultado="nao",
            constatacao="divergente",
            apontamentos=tuple(apontamentos),
            motor=ctx.regua.servico,
            servido={"servico": nome, "ativo": False},
        )

    c_nome = str(conteiner.get("nome") or nome)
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
    digest_decl = _digest_declarado_para_servico(ficha_svc, digests_release, ctx)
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
                    cura=f"promova a revisão correta ou alinhe a stack com `ops subir instancia stack:{st}`",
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

    bloqueantes = [a for a in apontamentos if a.severidade == "bloqueante"]
    return VereditoItem(
        alvo=alvo_chave,
        resultado="nao" if bloqueantes else "sim",
        constatacao="divergente" if bloqueantes else "conforme",
        apontamentos=tuple(apontamentos),
        motor=ctx.regua.servico,
        servido=dict(conteiner),
    )


def _verificar_servico_ficha(
    alvo_chave: str,
    ficha_svc: FichaProducao,
    ficha_stack: FichaProducao | None,
    conteineres_stack: Sequence[Mapping[str, Any]],
    digests_release: Sequence[str],
    ctx: ContextoProducao,
) -> tuple[VereditoItem, str | None]:
    forma_stack = _primeiro_str(ficha_stack.dados, "forma") if ficha_stack else ""
    eh_host = (
        bool(_primeiro_str(ficha_svc.dados, "unidade"))
        or bool(_primeiro_str(ficha_svc.dados, "soquete"))
        or forma_stack == "host"
    )
    if eh_host:
        return _verificar_servico_host(alvo_chave, ficha_svc, ficha_stack, ctx), None
    cont = _casar_conteiner_do_servico(ficha_svc, conteineres_stack)
    item = _verificar_servico_conteiner(alvo_chave, ficha_svc, cont, digests_release, ctx)
    return item, (str(cont.get("nome") or "") if cont is not None else None)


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


def _verificar_stack(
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
        if conts_stack:
            return [
                VereditoItem(
                    alvo=f"conteiner:{c['nome']}",
                    resultado="nao",
                    constatacao="divergente",
                    apontamentos=(
                        Apontamento(
                            item="PR2",
                            alvo=f"conteiner:{c['nome']}",
                            lugar=f"stack:{slug_stack}",
                            exigencia=f"achado sem ficha: contêiner '{c['nome']}' ativo na stack '{slug_stack}' sem ficha no fichário",
                            severidade="bloqueante",
                            cura="cadastre a ficha da stack e do serviço no fichário ou remova a sobra com `ops limpar instancia`",
                        ),
                    ),
                    motor=ctx.regua.servico,
                    servido=dict(c),
                )
                for c in conts_stack
            ]
        raise Recusa(
            1,
            "alvo-inexistente",
            onde="alvo",
            recebido=chave_stack,
            regra=_REGRA_PRODUCAO,
            cura=f"o alvo '{chave_stack}' não existe no fichário nem no estado servido — corrija e tente novamente",
            proximo="busca listar stack",
        )

    servicos = _servicos_da_stack(slug_stack, ficha_stack, ctx.fichas_servico)
    itens: list[VereditoItem] = []
    casados: set[str] = set()
    for ficha_svc in servicos:
        _checar_prazo_e_ciclo(ficha_svc.chave, profundidade + 1, vistos, [*prontos, *itens], ctx)
        item, nome_cont = _verificar_servico_ficha(
            ficha_svc.chave,
            ficha_svc,
            ficha_stack,
            conts_stack,
            digests_release,
            ctx,
        )
        itens.append(item)
        if nome_cont:
            casados.add(nome_cont)

    for c in conts_stack:
        c_nome = str(c.get("nome") or "")
        if c_nome and c_nome not in casados:
            itens.append(
                VereditoItem(
                    alvo=f"conteiner:{c_nome}",
                    resultado="nao",
                    constatacao="divergente",
                    apontamentos=(
                        Apontamento(
                            item="PR2",
                            alvo=f"conteiner:{c_nome}",
                            lugar=f"stack:{slug_stack}",
                            exigencia=(
                                f"achado sem ficha: contêiner '{c_nome}' em execução na stack "
                                f"'{slug_stack}' sem ficha de serviço correspondente no fichário"
                            ),
                            severidade="bloqueante",
                            cura="cadastre a ficha do serviço no fichário ou remova o contêiner com `ops limpar instancia`",
                        ),
                    ),
                    motor=ctx.regua.servico,
                    servido=dict(c),
                )
            )

    if not itens:
        forma_stack = _primeiro_str(ficha_stack.dados, "forma")
        itens.append(
            VereditoItem(
                alvo=chave_stack,
                resultado="sim",
                constatacao="conforme",
                motor=ctx.regua.servico,
                servido={"stack": slug_stack, "forma": forma_stack, "conteineres": []},
            )
        )
    return itens


def _verificar_servico_unico(chave_alvo: str, ctx: ContextoProducao) -> list[VereditoItem]:
    st, nome = normalizar_chave_servico(chave_alvo)
    ficha_svc = _achar_ficha_servico(chave_alvo, ctx.fichas_servico)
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
            return [
                VereditoItem(
                    alvo=chave_alvo,
                    resultado="nao",
                    constatacao="divergente",
                    apontamentos=(
                        Apontamento(
                            item="PR2",
                            alvo=chave_alvo,
                            lugar=f"stack:{st}" if st else "host",
                            exigencia=f"achado sem ficha: '{chave_alvo}' está de pé no host sem ficha no fichário",
                            severidade="bloqueante",
                            cura="cadastre a ficha do serviço no fichário ou remova a sobra com `ops limpar instancia`",
                        ),
                    ),
                    motor=ctx.regua.servico,
                    servido=cont_encontrado or unit_encontrada,
                )
            ]
        raise Recusa(
            1,
            "alvo-inexistente",
            onde="alvo",
            recebido=chave_alvo,
            regra=_REGRA_PRODUCAO,
            cura=f"o serviço '{chave_alvo}' não existe no fichário nem no host — corrija e tente novamente",
            proximo="busca listar servico",
        )

    item, _ = _verificar_servico_ficha(chave_alvo, ficha_svc, ficha_stack, conts_stack, (), ctx)
    return [item]


def _verificar_release(chave_alvo: str, ctx: ContextoProducao) -> list[VereditoItem]:
    resto = chave_alvo.removeprefix("release:")
    slug_stack, _, sha_pedido = resto.partition(":")
    ficha_rel = ctx.fichas_release.get(chave_alvo)
    digests_release: list[str] = []
    if ficha_rel is not None:
        stacks_rel = ficha_rel.saida.get("release-de", ())
        if stacks_rel:
            slug_stack = stacks_rel[0].removeprefix("stack:")
        for img_chave in ficha_rel.saida.get("mapeia", ()):
            f_img = ctx.fichas_imagem.get(img_chave)
            dig = _digest_da_ficha_imagem(f_img) if f_img is not None else ""
            if not dig:
                m = _RE_SUFIXO_HEX.search(img_chave)
                dig = m.group(1).lower() if m else ""
            if dig:
                digests_release.append(dig)

    itens: list[VereditoItem] = []
    if sha_pedido:
        releases = ctx.retrato_host.get("releases") or {}
        ficha_st = ctx.fichas_stack.get(f"stack:{slug_stack}")
        fam = _primeiro_str(ficha_st.dados, "familia-de-release") if ficha_st else slug_stack
        rel_serv = releases.get(fam) or releases.get(slug_stack) or releases.get(f"platafirma-{slug_stack}")
        sha_serv = str((rel_serv or {}).get("sha") or "").strip().lower()
        sha_ped_low = sha_pedido.strip().lower()
        if sha_serv and not (sha_serv.startswith(sha_ped_low) or sha_ped_low.startswith(sha_serv)):
            itens.append(
                VereditoItem(
                    alvo=chave_alvo,
                    resultado="nao",
                    constatacao="divergente",
                    apontamentos=(
                        Apontamento(
                            item="PR4",
                            alvo=chave_alvo,
                            lugar=f"release:{fam}",
                            exigencia=(
                                f"revisão servida ({sha_serv[:12]}) diverge do sha da release "
                                f"verificada ({sha_ped_low[:12]})"
                            ),
                            severidade="bloqueante",
                            cura=f"promova a release esperada com `ops promover arvore-da-release {chave_alvo}`",
                        ),
                    ),
                    motor=ctx.regua.servico,
                    servido=dict(rel_serv) if isinstance(rel_serv, Mapping) else {"sha": sha_serv},
                )
            )

    itens_stack = _verificar_stack(
        slug_stack,
        ctx,
        digests_release=tuple(digests_release),
        profundidade=1,
        visitados={chave_alvo},
        itens_acumulados=itens,
    )
    return [*itens, *itens_stack]


def _coletar_parciais_banco_fora(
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
                and (c.get("nome") == nome or c.get("servico_compose") == nome)
            ]
            unit_dados: dict[str, Any] | None = None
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

        itens.append(
            VereditoItem(
                alvo=chave,
                resultado="nao-sei",
                constatacao="inconclusivo",
                apontamentos=(
                    Apontamento(
                        item="PR0",
                        alvo=chave,
                        lugar="fichario",
                        exigencia=(
                            f"banco casa indisponível ({erro_banco.cura}): "
                            "lado servido lido no host e lado declarado em nao-sei"
                        ),
                        severidade="bloqueante",
                        cura="restabeleça casa-db e repita a verificação de produção",
                    ),
                ),
                motor=regua_casada.servico,
                servido=servido_alvo,
            )
        )

    raise ErroVerificacaoParcial(
        Recusa(
            5,
            "parte-nao-olhada",
            onde="fichario",
            recebido=",".join(pedido.alvos),
            regra=_REGRA_PRODUCAO,
            cura=(
                "banco casa indisponível; o lado servido foi lido no host e o lado declarado "
                "ficou em nao-sei (inconclusivo)"
            ),
            proximo=f"ops verificar instancia {pedido.alvos[0]} --regua declarado",
        ),
        itens,
    )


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
    adaptador = _obter_adaptador_servido(ambiente)
    if erro_banco is not None:
        _coletar_parciais_banco_fora(
            pedido, classe_alvo, regua_casada, adaptador, ambiente, erro_banco
        )

    limite_mono = time.monotonic() + max(1.0, float(ambiente.prazo_s))
    prazo_ms = int(max(500.0, (limite_mono - time.monotonic()) * 1000.0))
    retrato_host = _ler_servido_json(adaptador, "host", "host:casa", "", prazo_ms)

    try:
        fichas_svc, fichas_stack, fichas_img, fichas_rel = _carregar_fichas_producao(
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
        topologia=_carregar_topologia_segura(ambiente),
        limite_mono=limite_mono,
    )

    itens: list[VereditoItem] = []
    alvos_verif: list[AlvoVerificado] = []
    for chave in pedido.alvos:
        alvos_verif.append(
            AlvoVerificado(
                chave=chave,
                classe=classe_alvo,
                slug=chave.split(":", 1)[1] if ":" in chave else chave,
                versao="producao",
            )
        )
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
                cura=f"a verificação de produção aceita servico, stack ou release, não '{classe_alvo}'",
            )

    return agregar_vereditos(regua_casada, tuple(alvos_verif), tuple(itens), ambiente)
