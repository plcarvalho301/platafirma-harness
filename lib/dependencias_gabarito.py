"""Coleta diária e verificação offline do gabarito móvel de dependências.

Separa em duas etapas desacopladas (como `apt update` vs verificação local):
1. Coleta diária (`coletar_gabarito_movel`): consulta somente leitura em fontes oficiais
   abertas (PyPI JSON API, npm Registry, OSV.dev, endoflife.date e GitHub Releases),
   aplica a quarentena de 7 dias (`controle-de-seguranca:quarentena`) e grava retrato
   datado atomicamente em `PLATAFIRMA_INSTANCIA/var/dependencias/gabarito-movel.json`.
2. Verificação offline (`avaliar_gabarito_movel`): sem abrir rede, confronta:
   (a) dependências travadas na casa × fichas `dependencia-externa` na Olaria;
   (b) fichas `dependencia-externa` e pinos em uso × gabarito móvel datado (versões
       mais atualizadas fora da quarentena, versões recolhidas `yanked` e avisos OSV);
   (c) versão-alvo das dependências acompanhadas no próprio fabricante × avisos que ele
       publicou (`avisos_do_fabricante`). Elas ficam fora de `dependencias`, porque a casa só
       as troca por correção de segurança, e versão nova sozinha não é divergência.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from avisos_do_fabricante import (
    FONTES_DE_AVISOS,
    Confronto,
    VersaoNaoEntendida,
    chave_da_versao,
    confrontar_versao,
    descrever_avisos,
    descrever_ultima_publicada,
    ler_avisos,
    montar_achado,
    registrar_avisos,
)
from cliente_io.recusa import Recusa, escrever
from projecoes.compilador import (
    _abrir_cliente_leitor,
    _contexto_compilador,
    _ler_classe_pelo_leitor,
)

VERSAO_FORMATO_GABARITO = 1
QUARENTENA_DIAS_PADRAO = 7
MAX_IDADE_GABARITO_H_PADRAO = 48.0
# A coleta roda meia hora antes da verificação: passar de 24 h quer dizer que a rodada do dia falhou.
MAX_IDADE_AVISOS_H = 24.0
TIMEOUT_HTTP_PADRAO_S = 15.0

_PYPI_JSON = "https://pypi.org/pypi/{nome}/json"
_NPM_REG = "https://registry.npmjs.org/{nome}"
_OSV_BASE = "https://api.osv.dev"
_EOL_BASE = "https://endoflife.date/api/{produto}.json"
_GH_RELEASE = "https://api.github.com/repos/{repo}/releases/latest"

_RE_PEP503 = re.compile(r"[-_.]+")
_RE_PRERELEASE = re.compile(r"(?i)(?:a|b|rc|dev|alpha|beta|pre|preview)\d*|-")
_RE_NUMEROS = re.compile(r"\d+")

_HOST_FONTES: Mapping[str, tuple[str, str]] = {
    "cpython": ("eol", "python"),
    "node": ("eol", "nodejs"),
    "uv": ("github", "astral-sh/uv"),
    "cloudflared": ("github", "cloudflare/cloudflared"),
    "zellij": ("github", "zellij-org/zellij"),
}
_USER_AGENT = "platafirma-dependencias-gabarito/1"


class ErroGabaritoIndisponivel(RuntimeError):
    """Falha ao ler a Olaria ou o retrato local do gabarito móvel."""


def norm_py(nome: str) -> str:
    """Normaliza nome de pacote PyPI segundo PEP 503."""
    return _RE_PEP503.sub("-", nome.strip()).lower()


def caminho_gabarito_movel(env: Mapping[str, str] | None = None) -> Path:
    """Devolve o caminho canônico do retrato diário na instância."""
    amb = os.environ if env is None else env
    override = (amb.get("PF_GABARITO_DEPENDENCIAS") or "").strip()
    if override:
        return Path(override)
    instancia = Path((amb.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip())
    return instancia / "var" / "dependencias" / "gabarito-movel.json"


def _chave_versao(versao: str) -> tuple[int, ...]:
    nums = [int(n) for n in _RE_NUMEROS.findall(versao)]
    return tuple(nums) if nums else (0,)


def _eh_estavel(versao: str) -> bool:
    limpa = versao.strip().lstrip("vV")
    if not limpa or not limpa[0].isdigit():
        return False
    return not bool(_RE_PRERELEASE.search(limpa))


def _parse_iso(texto: str) -> datetime | None:
    bruto = texto.strip()
    if not bruto:
        return None
    if bruto.endswith("Z"):
        bruto = bruto[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(bruto)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _http_json(
    url: str,
    *,
    metodo: str = "GET",
    corpo: Any = None,
    timeout_s: float = TIMEOUT_HTTP_PADRAO_S,
) -> Any:
    dados = json.dumps(corpo).encode("utf-8") if corpo is not None else None
    cab = {"Accept": "application/json", "User-Agent": _USER_AGENT}
    if dados is not None:
        cab["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=dados, method=metodo, headers=cab)
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.load(resp)


def _primeiro_dado(dados: Mapping[str, Any], chave: str) -> str:
    val = dados.get(chave)
    if isinstance(val, list) and val:
        return str(val[0]).strip()
    if isinstance(val, str):
        return val.strip()
    return ""


def ler_fichas_dependencia_externa() -> list[dict[str, str]]:
    """Lê todas as fichas `dependencia-externa` pelo leitor único (política 0012)."""
    try:
        leitor = _abrir_cliente_leitor()
        _fornada, fichas = _ler_classe_pelo_leitor(
            leitor, _contexto_compilador(), "dependencia-externa"
        )
    except Exception as exc:
        raise ErroGabaritoIndisponivel(
            f"leitor único indisponível para dependencia-externa: {exc}"
        ) from exc
    saida: list[dict[str, str]] = []
    for f in fichas:
        if not isinstance(f, Mapping):
            continue
        chave = str(f.get("chave") or "").strip()
        dados = f.get("dados") if isinstance(f.get("dados"), Mapping) else {}
        if not chave:
            continue
        saida.append(
            {
                "chave": chave,
                "nome": _primeiro_dado(dados, "nome"),
                "origem": _primeiro_dado(dados, "origem"),
                "versao_alvo": _primeiro_dado(dados, "versao-alvo"),
                "pino": _primeiro_dado(dados, "pino"),
            }
        )
    return sorted(saida, key=lambda x: x["chave"])


def _coletar_pypi(nome: str, corte_quarentena: datetime, *, timeout_s: float) -> dict[str, Any]:
    url = _PYPI_JSON.format(nome=urllib.parse.quote(nome, safe=""))
    dados = _http_json(url, timeout_s=timeout_s)
    releases = dados.get("releases") if isinstance(dados, Mapping) else {}
    info = dados.get("info") if isinstance(dados, Mapping) else {}
    estaveis: list[tuple[tuple[int, ...], str, datetime | None]] = []
    yanked: list[str] = []
    for ver, arqs in (releases or {}).items():
        if not isinstance(arqs, list) or not arqs:
            continue
        ativos = [a for a in arqs if isinstance(a, Mapping) and not a.get("yanked")]
        if not ativos:
            yanked.append(str(ver))
            continue
        if not _eh_estavel(str(ver)):
            continue
        datas = [
            dt
            for a in ativos
            if (dt := _parse_iso(str(a.get("upload_time_iso_8601") or a.get("upload_time") or "")))
            is not None
        ]
        estaveis.append((_chave_versao(str(ver)), str(ver), min(datas) if datas else None))
    estaveis.sort(key=lambda item: item[0], reverse=True)
    mais_recente = estaveis[0][1] if estaveis else str(info.get("version") or "")
    pub_recente = estaveis[0][2].isoformat() if estaveis and estaveis[0][2] else ""
    fora_q = next((v for _, v, dt in estaveis if dt is not None and dt <= corte_quarentena), "")
    pub_fora_q = next(
        (dt.isoformat() for _, v, dt in estaveis if v == fora_q and dt is not None),
        "",
    )
    licenca = str(info.get("license_expression") or info.get("license") or "").strip()[:120]
    return {
        "fonte": "pypi.org",
        "mais_recente": mais_recente,
        "publicada_em": pub_recente,
        "mais_recente_fora_quarentena": fora_q or mais_recente,
        "fora_quarentena_publicada_em": pub_fora_q or pub_recente,
        "yanked_versoes": sorted(yanked),
        "licenca": licenca,
    }


def _coletar_npm(nome: str, corte_quarentena: datetime, *, timeout_s: float) -> dict[str, Any]:
    url = _NPM_REG.format(nome=urllib.parse.quote(nome, safe="@/"))
    dados = _http_json(url, timeout_s=timeout_s)
    tempos = dados.get("time") if isinstance(dados, Mapping) else {}
    estaveis: list[tuple[tuple[int, ...], str, datetime | None]] = []
    for ver, ts in (tempos or {}).items():
        if ver in {"created", "modified"} or not _eh_estavel(str(ver)):
            continue
        estaveis.append((_chave_versao(str(ver)), str(ver), _parse_iso(str(ts))))
    estaveis.sort(key=lambda item: item[0], reverse=True)
    mais_recente = estaveis[0][1] if estaveis else str((dados.get("dist-tags") or {}).get("latest") or "")
    fora_q = next((v for _, v, dt in estaveis if dt is not None and dt <= corte_quarentena), "")
    return {
        "fonte": "registry.npmjs.org",
        "mais_recente": mais_recente,
        "mais_recente_fora_quarentena": fora_q or mais_recente,
        "yanked_versoes": [],
        "licenca": str(dados.get("license") or "")[:120],
    }


def _coletar_host(
    slug_host: str,
    versao_alvo: str,
    corte_quarentena: datetime,
    *,
    timeout_s: float,
) -> dict[str, Any] | None:
    fonte = _HOST_FONTES.get(slug_host)
    if fonte is None:
        return None
    tipo, alvo = fonte
    if tipo == "eol":
        ciclos = _http_json(_EOL_BASE.format(produto=alvo), timeout_s=timeout_s)
        if not isinstance(ciclos, list):
            return None
        escolhido = next(
            (c for c in ciclos if isinstance(c, Mapping) and str(c.get("cycle") or "") == versao_alvo),
            ciclos[0] if ciclos and isinstance(ciclos[0], Mapping) else None,
        )
        if not escolhido:
            return None
        latest = str(escolhido.get("latest") or "")
        return {
            "fonte": f"endoflife.date:{alvo}",
            "ciclo": str(escolhido.get("cycle") or ""),
            "mais_recente": latest,
            "mais_recente_fora_quarentena": latest,
            "eol": escolhido.get("eol"),
            "yanked_versoes": [],
        }
    rel = _http_json(_GH_RELEASE.format(repo=alvo), timeout_s=timeout_s)
    tag = str(rel.get("tag_name") or "").lstrip("vV")
    pub = _parse_iso(str(rel.get("published_at") or ""))
    fora_q = tag if (pub is not None and pub <= corte_quarentena) else ""
    return {
        "fonte": f"github:{alvo}",
        "mais_recente": tag,
        "publicada_em": pub.isoformat() if pub else "",
        "mais_recente_fora_quarentena": fora_q,
        "yanked_versoes": [],
    }


def _coletar_osv_lote(
    chaves: Sequence[tuple[str, str, str]],
    *,
    timeout_s: float,
) -> dict[str, list[dict[str, str]]]:
    eco_map = {"pypi": "PyPI", "npm": "npm"}
    validas = sorted({(e, n, v) for e, n, v in chaves if e in eco_map and v and v != "?"})
    if not validas:
        return {}
    url_base = (os.environ.get("PF_OSV_URL") or _OSV_BASE).rstrip("/")
    avisos_por_chave: dict[str, list[dict[str, str]]] = {}
    detalhes: dict[str, dict[str, Any]] = {}
    for ini in range(0, len(validas), 500):
        lote = validas[ini : ini + 500]
        resp = _http_json(
            f"{url_base}/v1/querybatch",
            metodo="POST",
            corpo={
                "queries": [
                    {"package": {"name": n, "ecosystem": eco_map[e]}, "version": v}
                    for e, n, v in lote
                ]
            },
            timeout_s=timeout_s,
        )
        resultados = resp.get("results") if isinstance(resp, Mapping) else []
        for (e, n, v), item in zip(lote, resultados or [], strict=False):
            ids = [
                str(x["id"])
                for x in ((item or {}).get("vulns") or [])
                if isinstance(x, Mapping) and x.get("id")
            ]
            if not ids:
                continue
            lista: list[dict[str, str]] = []
            for vid in ids:
                if vid not in detalhes:
                    det = _http_json(
                        f"{url_base}/v1/vulns/{urllib.parse.quote(vid, safe='')}",
                        timeout_s=timeout_s,
                    )
                    detalhes[vid] = det if isinstance(det, dict) else {}
                det_v = detalhes[vid]
                if det_v.get("withdrawn"):
                    continue
                grav = str((det_v.get("database_specific") or {}).get("severity") or "")
                lista.append({"id": vid, "resumo": str(det_v.get("summary") or "").strip(), "gravidade": grav})
            if lista:
                avisos_por_chave[f"{e}:{n}@{v}"] = lista
    return avisos_por_chave


def _carregar_chaves_locks_casa() -> list[tuple[str, str, str]]:
    from verificador.executores.producao_artefatos import _coletar_locks_alvos, _ler_locks_alvos
    from verificador.executores.producao_operacao import caminhos_operacao

    paths = caminhos_operacao()
    registro = os.path.join(paths["harness"], "registro", "venvs.json")
    if not os.path.isfile(registro):
        registro = os.path.join(paths["release"], "harness", "registro", "venvs.json")
    dados = json.loads(Path(registro).read_text(encoding="utf-8"))
    locks = _coletar_locks_alvos(dados, None, paths["prod_raiz"])
    _, _, todas_linhas = _ler_locks_alvos(locks, "servico:verbos:ops")
    return [(p.ecossistema, p.pacote, p.versao) for p in todas_linhas]


def _gravar_json_atomico(destino: Path, payload: Mapping[str, Any]) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(prefix=".gabarito-movel-", suffix=".tmp", dir=str(destino.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp_str, destino)
    except Exception:
        Path(tmp_str).unlink(missing_ok=True)
        raise


def coletar_gabarito_movel(
    *,
    destino: Path | None = None,
    timeout_s: float = TIMEOUT_HTTP_PADRAO_S,
    quarentena_dias: int = QUARENTENA_DIAS_PADRAO,
    agora: datetime | None = None,
) -> dict[str, Any]:
    """Executa a coleta diária em fontes oficiais e grava o retrato atômico na instância."""
    ts = (agora or datetime.now(UTC)).astimezone(UTC)
    corte_q = ts - timedelta(days=quarentena_dias)
    fichas = ler_fichas_dependencia_externa()
    entradas: dict[str, dict[str, Any]] = {}
    erros: list[dict[str, str]] = []

    for f in fichas:
        chave, nome, origem = f["chave"], f["nome"], f["origem"]
        try:
            if origem == "pypi.org" and nome:
                entradas[chave] = _coletar_pypi(nome, corte_q, timeout_s=timeout_s)
            elif origem in {"registry.npmjs.org", "npm"} and nome:
                entradas[chave] = _coletar_npm(nome, corte_q, timeout_s=timeout_s)
            elif chave.startswith("dependencia-externa:host:"):
                slug_h = chave.removeprefix("dependencia-externa:host:")
                res_h = _coletar_host(slug_h, f["versao_alvo"], corte_q, timeout_s=timeout_s)
                if res_h is not None:
                    entradas[chave] = res_h
        except (OSError, ValueError, urllib.error.URLError) as exc:
            erros.append({"chave": chave, "erro": str(exc)})

    avisos_osv: dict[str, list[dict[str, str]]] = {}
    try:
        avisos_osv = _coletar_osv_lote(_carregar_chaves_locks_casa(), timeout_s=timeout_s)
    except (OSError, ValueError, urllib.error.URLError) as exc:
        erros.append({"chave": "osv.dev", "erro": str(exc)})

    if not entradas and erros:
        raise ErroGabaritoIndisponivel(f"nenhuma dependência coletada; erros: {erros[:3]}")

    versoes_alvo = {f["chave"]: f["versao_alvo"] for f in fichas}
    avisos_do_fabricante: dict[str, dict[str, Any]] = {}
    for chave, fonte in FONTES_DE_AVISOS.items():
        bloco = ler_avisos(fonte, timeout_s=timeout_s, agora=agora)
        versao = versoes_alvo.get(chave, "")
        avisos_do_fabricante[chave] = {
            **bloco,
            "versao_no_ar": versao,
            "pendencias": registrar_avisos(fonte, bloco, versao),
        }

    retrato = {
        "versao_formato": VERSAO_FORMATO_GABARITO,
        "coletado_em": ts.isoformat(),
        "quarentena_dias": quarentena_dias,
        "total_fichas": len(fichas),
        "total_coletadas": len(entradas),
        "total_avisos_osv": sum(len(v) for v in avisos_osv.values()),
        "dependencias": entradas,
        "avisos_osv": avisos_osv,
        "avisos_do_fabricante": avisos_do_fabricante,
        "erros": erros,
    }
    alvo_arq = destino or caminho_gabarito_movel()
    _gravar_json_atomico(alvo_arq, retrato)
    return retrato


def _versao_casa_bate_alvo(versao_lock: str, versao_alvo: str) -> bool:
    v_lock = versao_lock.strip().lstrip("vV")
    v_alvo = versao_alvo.strip().lstrip("vV")
    if not v_alvo or v_lock == v_alvo:
        return True
    return v_lock.startswith(v_alvo + ".")


def _chave_ficha_do_pacote(ecossistema: str, pacote: str) -> str:
    if ecossistema == "pypi":
        return f"dependencia-externa:pypi.org:{norm_py(pacote)}"
    if ecossistema == "npm":
        return f"dependencia-externa:npm:{pacote.strip().lower()}"
    return f"dependencia-externa:{ecossistema}:{pacote}"


def _apontamentos_pacote_casa(
    *,
    rotulo: str,
    caminho: str,
    pacote: Any,
    por_chave: Mapping[str, Mapping[str, str]],
    deps_gabarito: Mapping[str, Any],
    avisos_osv: Mapping[str, Any],
) -> tuple[str, str, Mapping[str, str] | None, list[Any]]:
    from verificador.tipos import Apontamento

    chave_ficha = _chave_ficha_do_pacote(pacote.ecossistema, pacote.pacote)
    ficha = por_chave.get(chave_ficha)
    chave_item = f"dependencias:ficha:{rotulo}:{pacote.ecossistema}:{pacote.pacote}@{pacote.versao}"
    aponts: list[Apontamento] = []

    if pacote.direto and ficha is None:
        aponts.append(
            Apontamento(
                item="DP3",
                alvo=chave_item,
                lugar=caminho,
                exigencia=f"dependência direta '{pacote.pacote}' sem ficha '{chave_ficha}' na Olaria",
                severidade="bloqueante",
                cura=f"crie a ficha '{chave_ficha}' na Olaria com versao-alvo declarada",
            )
        )
    elif ficha is not None and ficha["versao_alvo"] and not _versao_casa_bate_alvo(pacote.versao, ficha["versao_alvo"]):
        aponts.append(
            Apontamento(
                item="DP4",
                alvo=chave_item,
                lugar=caminho,
                exigencia=(
                    f"versão travada '{pacote.versao}' diverge da versao-alvo "
                    f"'{ficha['versao_alvo']}' em {chave_ficha}"
                ),
                severidade="bloqueante",
                cura=f"alinhe o lock de {rotulo} para {ficha['versao_alvo']} ou atualize {chave_ficha}",
            )
        )

    info_gab = deps_gabarito.get(chave_ficha)
    yanked = info_gab.get("yanked_versoes") if isinstance(info_gab, Mapping) else ()
    if pacote.versao in (yanked or ()):
        aponts.append(
            Apontamento(
                item="DP6",
                alvo=chave_item,
                lugar=caminho,
                exigencia=f"versão '{pacote.versao}' de '{pacote.pacote}' foi recolhida (yanked) na origem",
                severidade="bloqueante",
                cura=f"atualize '{pacote.pacote}' para versão estável ativa no lock de {rotulo}",
            )
        )

    chave_osv = f"{pacote.ecossistema}:{pacote.pacote}@{pacote.versao}"
    for av in avisos_osv.get(chave_osv) or ():
        if not isinstance(av, Mapping):
            continue
        sev = f" ({av.get('gravidade')})" if av.get("gravidade") else ""
        aponts.append(
            Apontamento(
                item="DP2",
                alvo=chave_item,
                lugar=caminho,
                exigencia=f"aviso OSV {av.get('id')}{sev}: {av.get('resumo') or 'sem resumo'}",
                severidade="bloqueante",
                cura=f"atualize '{pacote.pacote}' no lock de {rotulo} para versão sem aviso OSV",
            )
        )
    return chave_item, chave_ficha, ficha, aponts


def _avaliar_locks_contra_fichas(
    *,
    coletados: Sequence[tuple[str, str, Sequence[Any]]],
    por_chave: Mapping[str, Mapping[str, str]],
    deps_gabarito: Mapping[str, Any],
    avisos_osv: Mapping[str, Any],
    motor: str,
) -> list[Any]:
    from verificador.tipos import VereditoItem

    itens: list[VereditoItem] = []
    for rotulo, caminho, pacotes in coletados:
        for p in sorted(pacotes, key=lambda x: (x.pacote.lower(), x.versao)):
            chave_item, chave_ficha, ficha, aponts = _apontamentos_pacote_casa(
                rotulo=rotulo,
                caminho=caminho,
                pacote=p,
                por_chave=por_chave,
                deps_gabarito=deps_gabarito,
                avisos_osv=avisos_osv,
            )
            if aponts:
                itens.append(
                    VereditoItem(
                        alvo=chave_item,
                        resultado="nao",
                        constatacao="divergente",
                        apontamentos=tuple(aponts),
                        motor=motor,
                        servido={
                            "stack": rotulo,
                            "pacote": p.pacote,
                            "versao": p.versao,
                            "ficha": chave_ficha,
                            "versao_alvo": ficha["versao_alvo"] if ficha else None,
                        },
                    )
                )
    return itens


def _avaliar_fichas_contra_gabarito(
    *,
    fichas: Sequence[Mapping[str, str]],
    deps_gabarito: Mapping[str, Any],
    coletado_em: str,
    arq: Path,
    motor: str,
) -> list[Any]:
    from verificador.tipos import Apontamento, VereditoItem

    itens: list[VereditoItem] = []
    for f in fichas:
        chave = f["chave"]
        alvo_v = f["versao_alvo"]
        info_gab = deps_gabarito.get(chave)
        if not alvo_v or not isinstance(info_gab, Mapping):
            continue
        ref_ver = str(info_gab.get("mais_recente_fora_quarentena") or "").strip()
        chave_item = f"dependencias:gabarito:{chave}"
        aponts_gab: list[Apontamento] = []
        if ref_ver and not _versao_casa_bate_alvo(ref_ver, alvo_v):
            aponts_gab.append(
                Apontamento(
                    item="DP5",
                    alvo=chave_item,
                    lugar=str(arq),
                    exigencia=(
                        f"versao-alvo '{alvo_v}' em {chave} difere da versão mais atualizada "
                        f"fora da quarentena '{ref_ver}' ({info_gab.get('fonte') or 'origem'})"
                    ),
                    severidade="bloqueante",
                    cura=f"avalie atualizar versao-alvo de {chave} para '{ref_ver}'",
                )
            )
        if alvo_v in (info_gab.get("yanked_versoes") or ()):
            aponts_gab.append(
                Apontamento(
                    item="DP6",
                    alvo=chave_item,
                    lugar=str(arq),
                    exigencia=f"versao-alvo '{alvo_v}' em {chave} foi recolhida (yanked) na origem",
                    severidade="bloqueante",
                    cura=f"troque versao-alvo de {chave} para versão ativa ({ref_ver or 'mais recente'})",
                )
            )
        itens.append(
            VereditoItem(
                alvo=chave_item,
                resultado="nao" if aponts_gab else "sim",
                constatacao="divergente" if aponts_gab else "conforme",
                apontamentos=tuple(aponts_gab),
                motor=motor,
                servido={
                    "ficha": chave,
                    "versao_alvo": alvo_v,
                    "mais_recente_fora_quarentena": ref_ver,
                    "coletado_em": coletado_em,
                },
            )
        )
    return itens


def _olhar_avisos(
    bloco: Mapping[str, Any], versao: str, ts_agora: datetime
) -> tuple[Confronto, list[tuple[str, str]]]:
    """Confronta a versão com o bloco e devolve também cada motivo de não ter olhado tudo, com a cura."""
    recoletar = "rode `ops despachar pipeline dependencias-coleta` e verifique de novo"
    faltas: list[tuple[str, str]] = []
    lido_em = _parse_iso(str(bloco.get("lido_em") or ""))
    if lido_em is None:
        faltas.append((str(bloco.get("motivo") or "o retrato não traz a leitura dos avisos"), recoletar))
    elif ts_agora - lido_em > timedelta(hours=MAX_IDADE_AVISOS_H):
        faltas.append((f"a última leitura tem mais de {MAX_IDADE_AVISOS_H:g} h", recoletar))
    try:
        confronto = confrontar_versao(bloco, versao)
    except VersaoNaoEntendida as exc:
        faltas.append((f"versao-alvo da ficha: {exc}", "corrija a versao-alvo da ficha na Olaria"))
        return Confronto((), ()), faltas
    faltas.extend(
        (f"a faixa do aviso {identificador} não foi entendida", "leia o aviso na página do fabricante")
        for identificador in confronto.nao_lidos
    )
    return confronto, faltas


def _avaliar_avisos_do_fabricante(
    retrato: Mapping[str, Any],
    por_chave: Mapping[str, Mapping[str, str]],
    *,
    arq: Path,
    ts_agora: datetime,
    motor: str,
) -> list[Any]:
    """Um item por dependência acompanhada no fabricante, sempre, mesmo quando não deu para olhar."""
    from verificador.tipos import Apontamento, VereditoItem

    blocos = retrato.get("avisos_do_fabricante") or {}
    itens: list[VereditoItem] = []
    for chave, fonte in FONTES_DE_AVISOS.items():
        bloco = blocos.get(chave) or {}
        versao = por_chave.get(chave, {}).get("versao_alvo", "")
        confronto, faltas = _olhar_avisos(bloco, versao, ts_agora)
        lido_em = _parse_iso(str(bloco.get("lido_em") or ""))
        leitura = f"avisos lidos em {lido_em:%d/%m/%Y às %H:%M} UTC" if lido_em else "avisos sem leitura"
        chave_item = f"dependencias:gabarito:{chave}"
        linhas = [
            (
                "DP7",
                "aviso",
                f"{fonte.nome} no ar {versao or 'desconhecido'}; {descrever_ultima_publicada(bloco)}; {leitura}",
                "nenhuma: é o estado do dia, e versão nova sozinha não pede troca",
            ),
            *(
                (
                    "DP2",
                    "bloqueante",
                    f"aviso do fabricante alcança a versão no ar: {linha}",
                    f"leve a {aviso.corrigida} ao ar e atualize a versao-alvo de {chave}",
                )
                for aviso, linha in zip(confronto.alcancam, descrever_avisos(confronto.alcancam), strict=True)
            ),
            *(
                ("DP0", "bloqueante", f"não consegui olhar os avisos do {fonte.nome}: {motivo}", cura)
                for motivo, cura in faltas
            ),
            *(
                (
                    "DP8",
                    "bloqueante",
                    f"aviso {p['aviso']} do {fonte.nome}: {p['motivo']}",
                    (
                        f"confira com `fila listar balde achado --filtro stack={fonte.stack}`; "
                        "o achado que não entrou, a próxima coleta tenta de novo"
                    ),
                )
                for p in bloco.get("pendencias") or ()
            ),
        ]
        if confronto.alcancam:
            resultado, constatacao = "nao", "divergente"
        elif faltas:
            resultado, constatacao = "nao-sei", "inconclusivo"
        else:
            resultado, constatacao = "sim", "conforme"
        itens.append(
            VereditoItem(
                alvo=chave_item,
                resultado=resultado,
                constatacao=constatacao,
                apontamentos=tuple(
                    Apontamento(
                        item=codigo,
                        alvo=chave_item,
                        lugar=str(arq),
                        exigencia=exigencia,
                        severidade=severidade,
                        cura=cura,
                    )
                    for codigo, severidade, exigencia, cura in linhas
                ),
                motor=motor,
                servido={
                    "ficha": chave,
                    "versao_alvo": versao,
                    "ultima_publicada": bloco.get("ultima_publicada") or "",
                    "lido_em": bloco.get("lido_em") or "",
                },
            )
        )
    return itens


def avaliar_gabarito_movel(
    *,
    coletados: Sequence[tuple[str, str, Sequence[Any]]],
    motor: str,
    caminho_gabarito: Path | None = None,
    max_idade_h: float = MAX_IDADE_GABARITO_H_PADRAO,
    agora: datetime | None = None,
) -> list[Any]:
    """Confronta offline locks da casa × fichas, fichas × gabarito móvel e fichas × avisos do fabricante."""
    arq = caminho_gabarito or caminho_gabarito_movel()
    try:
        retrato = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ErroGabaritoIndisponivel(
            f"gabarito móvel ausente ou ilegível em {arq}: {exc} — rode `ops despachar pipeline dependencias-coleta`"
        ) from exc

    coletado_str = str(retrato.get("coletado_em") or "")
    coletado_em = _parse_iso(coletado_str)
    ts_agora = (agora or datetime.now(UTC)).astimezone(UTC)
    if coletado_em is None or (ts_agora - coletado_em) > timedelta(hours=max_idade_h):
        raise ErroGabaritoIndisponivel(
            f"gabarito móvel em {arq} está defasado ({coletado_str or 'sem data'}; máximo {max_idade_h:g}h)"
        )

    fichas = ler_fichas_dependencia_externa()
    por_chave = {f["chave"]: f for f in fichas}
    deps_gabarito = retrato.get("dependencias") if isinstance(retrato.get("dependencias"), Mapping) else {}
    avisos_osv = retrato.get("avisos_osv") if isinstance(retrato.get("avisos_osv"), Mapping) else {}

    itens_casa = _avaliar_locks_contra_fichas(
        coletados=coletados,
        por_chave=por_chave,
        deps_gabarito=deps_gabarito,
        avisos_osv=avisos_osv,
        motor=motor,
    )
    itens_gab = _avaliar_fichas_contra_gabarito(
        fichas=fichas,
        deps_gabarito=deps_gabarito,
        coletado_em=coletado_str,
        arq=arq,
        motor=motor,
    )
    itens_avisos = _avaliar_avisos_do_fabricante(
        retrato, por_chave, arq=arq, ts_agora=ts_agora, motor=motor
    )
    return [*itens_casa, *itens_gab, *itens_avisos]


def _resumir_avisos(bloco: Mapping[str, Any], versao: str) -> dict[str, Any]:
    """Resposta de uma versão contra o bloco, com a mesma forma na rodada diária e na comparação avulsa."""
    resumo: dict[str, Any] = {
        "nome": bloco["nome"],
        "versao": versao,
        "ultima_publicada": bloco["ultima_publicada"],
        "ultima_publicada_em": bloco["ultima_publicada_em"],
        "avisos_lidos": len(bloco["avisos"]),
        "alcancam": [],
        "nao_lidos": [],
        "pendencias": bloco.get("pendencias") or [],
        "motivo": bloco["motivo"],
    }
    if bloco["motivo"]:
        return resumo
    try:
        confronto = confrontar_versao(bloco, versao)
    except VersaoNaoEntendida as exc:
        return {**resumo, "motivo": str(exc)}
    return {**resumo, "alcancam": descrever_avisos(confronto.alcancam), "nao_lidos": list(confronto.nao_lidos)}


def _linha_dos_avisos(resumo: Mapping[str, Any]) -> str:
    inicio = f"{resumo['nome']} {resumo['versao'] or 'sem versão'}, {descrever_ultima_publicada(resumo)}"
    if resumo["motivo"]:
        return f"{inicio}, não consegui olhar os avisos: {resumo['motivo']}"
    linha = f"{inicio}, {resumo['avisos_lidos']} aviso(s) lido(s), {len(resumo['alcancam'])} alcança(m) a versão"
    if resumo["nao_lidos"]:
        linha += f", {len(resumo['nao_lidos'])} com faixa não entendida ({', '.join(resumo['nao_lidos'])})"
    if resumo["pendencias"]:
        linha += f", {len(resumo['pendencias'])} pendência(s) de registro no balde"
    return linha


def _comparar_versao_cli(versao: str, *, como_json: bool) -> int:
    """Mostra os avisos que alcançam a versão dada e o achado de cada um, sem gravar retrato nem balde."""
    onde = "ops despachar pipeline dependencias-coleta"
    try:
        chave_da_versao(versao)
    except VersaoNaoEntendida:
        recusa = Recusa(
            2,
            "parametro-invalido",
            onde=onde,
            recebido=f"comparar_versao={versao}",
            regra="comparar_versao exige um número de versão",
            cura="informe --param comparar_versao=<número>, como 32.8.2",
        )
        escrever(recusa, verbo="ops", ato="despachar")
        return recusa.saida
    resumos: list[dict[str, Any]] = []
    for fonte in FONTES_DE_AVISOS.values():
        bloco = ler_avisos(fonte, timeout_s=TIMEOUT_HTTP_PADRAO_S)
        achados = [montar_achado(a, fonte, bloco, versao) for a in confrontar_versao(bloco, versao).alcancam]
        resumos.append({**_resumir_avisos(bloco, versao), "achados": achados})
    sem_resposta = [r for r in resumos if r["motivo"]]
    if sem_resposta:
        recusa = Recusa(
            3,
            "dependencia-sem-resposta",
            onde=onde,
            recebido="; ".join(_linha_dos_avisos(r) for r in sem_resposta),
            regra="a comparação precisa dos avisos publicados pelo fabricante",
            cura="repita a chamada quando o fabricante responder",
        )
        escrever(recusa, verbo="ops", ato="despachar")
        return recusa.saida
    if como_json:
        sys.stdout.write(json.dumps(resumos, ensure_ascii=False) + "\n")
        return 0
    for resumo in resumos:
        linhas = [f"dependencias-coleta: {_linha_dos_avisos(resumo)}"]
        for aviso, achado in zip(resumo["alcancam"], resumo["achados"], strict=True):
            linhas.append(f"  - {aviso}")
            linhas.append("    achado que entraria no balde, se esta versão estivesse no ar:")
            linhas.extend(f"      {campo}: {valor}" for campo, valor in achado.items())
        sys.stdout.write("\n".join(linhas) + "\n")
    return 0


def executar_coleta_cli(params: Mapping[str, Any], *, como_json: bool = False) -> int:
    """Ponto de entrada para `ops despachar pipeline dependencias-coleta`.

    Com `comparar_versao`, só lê os avisos do fabricante e mostra os que alcançam aquela versão.
    """
    if "comparar_versao" in params:
        return _comparar_versao_cli(str(params["comparar_versao"]).strip(), como_json=como_json)
    quarentena = int(params.get("quarentena_dias") or QUARENTENA_DIAS_PADRAO)
    destino_str = str(params.get("destino") or "").strip()
    destino = Path(destino_str) if destino_str else caminho_gabarito_movel()
    try:
        retrato = coletar_gabarito_movel(destino=destino, quarentena_dias=quarentena)
    except ErroGabaritoIndisponivel as exc:
        sys.stderr.write(f"dependencias-coleta: erro: {exc}\n")
        return 3
    resumo = {
        "destino": str(destino),
        "coletado_em": retrato["coletado_em"],
        "total_fichas": retrato["total_fichas"],
        "total_coletadas": retrato["total_coletadas"],
        "total_avisos_osv": retrato["total_avisos_osv"],
        "total_erros": len(retrato["erros"]),
        "avisos_do_fabricante": [
            _resumir_avisos(bloco, bloco["versao_no_ar"]) for bloco in retrato["avisos_do_fabricante"].values()
        ],
    }
    if como_json:
        sys.stdout.write(json.dumps(resumo, ensure_ascii=False) + "\n")
    else:
        no_fabricante = "; ".join(f"no ar: {_linha_dos_avisos(r)}" for r in resumo["avisos_do_fabricante"])
        sys.stdout.write(
            f"dependencias-coleta: {resumo['total_coletadas']}/{resumo['total_fichas']} fichas coletadas, "
            f"{resumo['total_avisos_osv']} aviso(s) OSV, {resumo['total_erros']} erro(s); {no_fabricante} "
            f"-> {destino}\n"
        )
    return 0
