"""Verificadores de produção de artefatos no ar: dependencias e parte de execução de front.

Opera em modo somente leitura, sem importar `bin/_release/conferir/` e sem imprimir em stdout.
Falhas de leitura em `registro/venvs.json`, locks, OSV (com `--avisos`), `platafirma-ui` ou
no contrato `lista-de-botoes` pelo leitor único levantam `ErroVerificacaoParcial` (saída 5)
preservando os itens já coletados.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.request
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomllib
from cliente_io.leitor import (
    PRAZO_LEITOR_PADRAO_MS,
    ClienteLeitor,
    ContextoChamada,
    ErroClienteLeitor,
    ler_config_leitura,
)
from cliente_io.recusa import Recusa

from ..emissao import resolver_versao_servico_real
from ..tipos import (
    AmbienteVerificacao,
    Apontamento,
    PedidoVerificacao,
    ReguaCasada,
    VereditoItem,
)
from .producao_operacao import (
    caminhos_operacao,
    item_veredito,
    parcial_nao_olhado,
    slugs_alvos,
)

_REGRA_PRODUCAO = "ato:verificar §Como o veredito se forma?"
_NPM_OFICIAL = "https://registry.npmjs.org/"
_PYPI_OFICIAL = "https://pypi.org/simple"
_OSV_BASE = "https://api.osv.dev"
_ECO_OSV: Mapping[str, str] = {"npm": "npm", "pypi": "PyPI"}
_RE_ID_OSV = re.compile(r"^[A-Za-z0-9._:-]{1,80}$")
_RE_URL_REQ = re.compile(r"^(git\+|[a-z][a-z0-9+.-]*://)", re.IGNORECASE)
_RE_REQ = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?\s*(==|>=|<=|~=|!=|>|<)?\s*([^\s;#\\]+)?"
)
_LOTE_OSV = 500
_TIMEOUT_OSV_S = 30
_MAX_PAGINAS_OSV = 50
_MIN_LOCKFILE_VERSION = 2
_PREFIXO_HASH = 16
_PREFIXO_SHA = 12
_PULAR_DIRS_LOCK = frozenset({"node_modules", ".git", "__pycache__", ".venv", "venv", ".tox"})

_UI_REPO = "platafirma-ui"
_FRONT_UI_NOMES = frozenset({"ui", _UI_REPO})
_FRONT_FORA_VARREDURA = frozenset({"deploy", "wt", "base", "var", "bin"})
_FRONT_ABERTAS = frozenset({"core", "platafirma-core"})
_MAX_PROF_FRONT = 3
_PECAS_DIR = os.path.join("src", "pf")
_PAGINAS_DIR = "exemplo"
_RETRATO_CAMINHO = os.path.join("src", "retrato", "atos.json")
_FORMA_LISTA_BOTOES = "ler_lista_botoes"
_ESQUEMA_LISTA_BOTOES = "lista-de-botoes/1"
_CONTRATO_LISTA_BOTOES = "padrao-de-interface:lista-de-botoes"
_RE_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_PRAZO_MIN_LEITOR_MS = 50

_RE_ENV_FILE = re.compile(r"^[^#\n]*\benv_file\s*:", re.MULTILINE)
_RE_ENVIRON = re.compile(r"^[^#\n]*\benvironment\s*:", re.MULTILINE)
_RE_VOL_SEGREDO = re.compile(
    r"^[^#\n]*-\s*[^#\n]*(?:\.env|/run/secrets|secrets?/)", re.MULTILINE | re.IGNORECASE
)
_RE_PROXY_PASS = re.compile(r"^[^#\n]*\bproxy_pass\b\s+\S", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class PacoteLock:
    """Dependência extraída de um arquivo de trava (`uv.lock`, `requirements` ou `package-lock.json`)."""

    stack: str
    ecossistema: str
    pacote: str
    versao: str
    direto: bool
    fonte: str
    integridade: str
    problema: str = ""


def _norm_py(nome: str) -> str:
    return re.sub(r"[-_.]+", "-", nome).lower()


def _diretos_uv_lock(pacotes: Sequence[Mapping[str, Any]]) -> set[str]:
    diretos: set[str] = set()
    for p in pacotes:
        src = p.get("source") or {}
        if not any(k in src for k in ("virtual", "editable", "directory")):
            continue
        for d in p.get("dependencies") or []:
            diretos.add(_norm_py(str(d.get("name", ""))))
        for lista in (p.get("optional-dependencies") or {}).values():
            for d in lista:
                diretos.add(_norm_py(str(d.get("name", ""))))
    return diretos


def _ler_uv_lock(stack: str, caminho: str) -> list[PacoteLock]:
    with open(caminho, "rb") as fh:
        dados = tomllib.load(fh)
    pacotes = dados.get("package") or []
    diretos = _diretos_uv_lock(pacotes)
    saida: list[PacoteLock] = []
    for p in pacotes:
        src = p.get("source") or {}
        if any(k in src for k in ("virtual", "editable", "directory")):
            continue
        nome = str(p.get("name") or "?")
        versao = str(p.get("version") or "?")
        hashes = [str(w["hash"]) for w in (p.get("wheels") or []) if w.get("hash")]
        if (p.get("sdist") or {}).get("hash"):
            hashes.insert(0, str(p["sdist"]["hash"]))
        integ = hashes[0].replace("sha256:", "")[:_PREFIXO_HASH] if hashes else ""
        if src.get("registry") == _PYPI_OFICIAL:
            fonte, problema = "pypi.org", ""
        else:
            fonte = str(next(iter(src.values()), "?")) if src else "?"
            problema = f"fonte fora do PyPI oficial: {fonte}"
        if not problema and not integ:
            problema = "o lock não traz hash para este pacote"
        saida.append(
            PacoteLock(stack, "pypi", nome, versao, _norm_py(nome) in diretos, fonte, integ, problema)
        )
    return saida


def _ler_requirements(stack: str, caminho: str) -> list[PacoteLock]:
    saida: list[PacoteLock] = []
    texto = Path(caminho).read_text(encoding="utf-8").replace("\\\n", " ")
    for bruta in texto.splitlines():
        linha = bruta.split("#", 1)[0].strip()
        if not linha or linha.startswith("-"):
            continue
        if _RE_URL_REQ.match(linha):
            saida.append(
                PacoteLock(
                    stack, "pypi", linha, "?", True, linha, "", "fonte fora do PyPI oficial (url ou git)"
                )
            )
            continue
        m = _RE_REQ.match(linha)
        if not m:
            continue
        nome, _extras, op, versao = m.groups()
        hashes = re.findall(r"--hash=sha256:([0-9a-f]{16})", linha)
        problema = (
            f"versão não fixada ({op or 'sem'}{versao or ''}): a trava não prende"
            if op != "==" or not versao
            else ""
        )
        saida.append(
            PacoteLock(stack, "pypi", nome, versao or "?", True, "pypi.org", hashes[0] if hashes else "", problema)
        )
    return saida


def _ler_package_lock(stack: str, caminho: str) -> list[PacoteLock]:
    dados = json.loads(Path(caminho).read_text(encoding="utf-8"))
    if int(dados.get("lockfileVersion", 0)) < _MIN_LOCKFILE_VERSION or "packages" not in dados:
        raise ValueError("package-lock.json sem `packages` (lockfileVersion 1): não consigo ler")
    pacotes = dados["packages"]
    raiz = pacotes.get("") or {}
    diretos: set[str] = set()
    for ch in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        diretos.update((raiz.get(ch) or {}).keys())
    saida: list[PacoteLock] = []
    for chave, info in pacotes.items():
        if not chave or not isinstance(info, Mapping) or info.get("link"):
            continue
        nome = str(info.get("name") or chave.rsplit("node_modules/", 1)[-1])
        resolvido = str(info.get("resolved") or "")
        integ = str(info.get("integrity") or "")
        problema = ""
        if not resolvido.startswith(_NPM_OFICIAL):
            problema = f"fonte fora do registro oficial do npm: {resolvido or 'sem resolved'}"
        elif not integ:
            problema = "o lock não traz integridade para este pacote"
        saida.append(
            PacoteLock(
                stack,
                "npm",
                nome,
                str(info.get("version") or "?"),
                nome in diretos,
                "registry.npmjs.org" if resolvido.startswith(_NPM_OFICIAL) else resolvido,
                integ.split("-", 1)[-1][:_PREFIXO_HASH] if integ else "",
                problema,
            )
        )
    return saida


def _ler_lock(stack: str, caminho: str) -> list[PacoteLock]:
    base = os.path.basename(caminho)
    if base == "uv.lock":
        return _ler_uv_lock(stack, caminho)
    if base == "package-lock.json":
        return _ler_package_lock(stack, caminho)
    return _ler_requirements(stack, caminho)


def _stacks_venvs(dados: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    brutas = (
        dados["stacks"]
        if isinstance(dados.get("stacks"), Mapping)
        else {k: v for k, v in dados.items() if not k.startswith("_") and k != "repositorios"}
    )
    return {
        str(k): v
        for k, v in brutas.items()
        if isinstance(v, Mapping) and v.get("lock") and v.get("promovida", True) is not False
    }


def _descobrir_locks_soltos(
    dados: Mapping[str, Any],
    stacks: Mapping[str, Mapping[str, Any]],
    prod_raiz: str,
) -> Iterator[tuple[str, str, str]]:
    declaradas = {(str(d.get("familia") or ""), str(d["lock"])) for d in stacks.values()}
    familias: set[str] = {str(d.get("familia") or "") for d in stacks.values() if d.get("familia")}
    repos = dados.get("repositorios")
    if isinstance(repos, Mapping):
        for nome, decl in repos.items():
            if isinstance(decl, Mapping) and decl.get("esteira") != "documento":
                familias.add(str(nome))
    for familia in sorted(f for f in familias if f):
        raiz = os.path.join(prod_raiz, familia, "current")
        if not os.path.isdir(raiz):
            continue
        real = os.path.realpath(raiz)
        for dp, dns, fns in os.walk(real):
            dns[:] = sorted(d for d in dns if d not in _PULAR_DIRS_LOCK)
            for fn in sorted(fns):
                if fn in ("uv.lock", "package-lock.json"):
                    rel = os.path.relpath(os.path.join(dp, fn), real)
                    if (familia, rel) not in declaradas:
                        yield familia, rel, os.path.join(dp, fn)


def _prazo_restante_osv(limite_mono: float | None) -> float:
    if limite_mono is None:
        return float(_TIMEOUT_OSV_S)
    restante = limite_mono - time.monotonic()
    if restante <= 0.0:
        raise OSError("prazo monotônico esgotado na consulta de avisos OSV")
    return max(0.5, min(float(_TIMEOUT_OSV_S), restante))


def _osv_http(
    metodo: str,
    caminho: str,
    corpo: Any = None,
    *,
    timeout_s: float = _TIMEOUT_OSV_S,
) -> dict[str, Any]:
    url = (os.environ.get("PF_OSV_URL") or _OSV_BASE).rstrip("/") + caminho
    dados = json.dumps(corpo).encode("utf-8") if corpo is not None else None
    req = urllib.request.Request(
        url,
        data=dados,
        method=metodo,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "platafirma-verificador-dependencias",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=max(0.5, min(float(timeout_s), float(_TIMEOUT_OSV_S)))) as resp:
            carregado = json.load(resp)
            return carregado if isinstance(carregado, dict) else {}
    except (OSError, ValueError) as exc:
        raise OSError(f"OSV {metodo} {caminho}: {exc}") from exc


def _versoes_corrigidas_osv(detalhe: Mapping[str, Any], eco: str, nome: str) -> str:
    alvo = _norm_py(nome) if eco == "pypi" else nome
    fixas: list[str] = []
    for af in detalhe.get("affected") or []:
        pkg = af.get("package") or {}
        n = str(pkg.get("name") or "")
        if (_norm_py(n) if eco == "pypi" else n) != alvo:
            continue
        for faixa in af.get("ranges") or []:
            for ev in faixa.get("events") or []:
                corrigida = ev.get("fixed")
                if corrigida and corrigida not in fixas:
                    fixas.append(str(corrigida))
    return ", ".join(fixas[:5]) if fixas else "sem correção publicada"


def _buscar_ids_osv(
    chaves: Sequence[tuple[str, str, str]],
    *,
    limite_mono: float | None = None,
) -> dict[tuple[str, str, str], list[str]]:
    ids_de: dict[tuple[str, str, str], list[str]] = {}
    for idx in range(0, len(chaves), _LOTE_OSV):
        lote = chaves[idx : idx + _LOTE_OSV]
        resp = _osv_http(
            "POST",
            "/v1/querybatch",
            {
                "queries": [
                    {"package": {"name": n, "ecosystem": _ECO_OSV[e]}, "version": v}
                    for e, n, v in lote
                ]
            },
            timeout_s=_prazo_restante_osv(limite_mono),
        )
        resultados = resp.get("results") or []
        if len(resultados) != len(lote):
            raise OSError(f"OSV devolveu {len(resultados)} resultados para {len(lote)} consultas")
        for (e, n, v), r in zip(lote, resultados, strict=True):
            r_map = r or {}
            ids = [str(x["id"]) for x in (r_map.get("vulns") or []) if x.get("id")]
            token = r_map.get("next_page_token")
            tokens_vistos: set[str] = set()
            paginas = 0
            while token:
                tok_str = str(token)
                if tok_str in tokens_vistos or paginas >= _MAX_PAGINAS_OSV:
                    raise OSError(
                        f"paginação OSV excedeu o limite ou repetiu token para {e}:{n}@{v}"
                    )
                tokens_vistos.add(tok_str)
                paginas += 1
                pag = _osv_http(
                    "POST",
                    "/v1/query",
                    {"package": {"name": n, "ecosystem": _ECO_OSV[e]}, "version": v, "page_token": token},
                    timeout_s=_prazo_restante_osv(limite_mono),
                )
                ids.extend(str(x["id"]) for x in (pag.get("vulns") or []) if x.get("id"))
                token = pag.get("next_page_token")
            if ids:
                ids_de[(e, n, v)] = ids
    return ids_de


def _consultar_avisos_osv(
    linhas: Sequence[PacoteLock],
    *,
    limite_mono: float | None = None,
) -> dict[tuple[str, str, str], list[dict[str, str]]]:
    chaves = sorted(
        {
            (p.ecossistema, p.pacote, p.versao)
            for p in linhas
            if p.ecossistema in _ECO_OSV and p.versao not in ("", "?")
        }
    )
    ids_de = _buscar_ids_osv(chaves, limite_mono=limite_mono)
    detalhes: dict[str, dict[str, Any]] = {}
    saida: dict[tuple[str, str, str], list[dict[str, str]]] = {}
    for (e, n, v), ids in ids_de.items():
        lista: list[dict[str, str]] = []
        for vid in sorted(set(ids)):
            if not _RE_ID_OSV.match(vid):
                continue
            if vid not in detalhes:
                detalhes[vid] = _osv_http(
                    "GET",
                    f"/v1/vulns/{vid}",
                    None,
                    timeout_s=_prazo_restante_osv(limite_mono),
                )
            d = detalhes[vid]
            if d.get("withdrawn"):
                continue
            lista.append(
                {
                    "id": vid,
                    "resumo": str(d.get("summary") or "").strip(),
                    "gravidade": str((d.get("database_specific") or {}).get("severity") or ""),
                    "corrigido_em": _versoes_corrigidas_osv(d, e, n),
                }
            )
        if lista:
            saida[(e, n, v)] = lista
    return saida


def _itens_de_pacotes(
    rotulo: str,
    caminho: str,
    pacotes: Sequence[PacoteLock],
    motor: str,
    avisos_por_pkg: Mapping[tuple[str, str, str], list[dict[str, str]]],
) -> list[VereditoItem]:
    itens: list[VereditoItem] = []
    for p in sorted(pacotes, key=lambda x: (x.pacote.lower(), x.versao)):
        chave_item = f"dependencias:{rotulo}:{p.ecossistema}:{p.pacote}@{p.versao}"
        aponts: list[Apontamento] = []
        if p.problema:
            aponts.append(
                Apontamento(
                    item="DP1",
                    alvo=chave_item,
                    lugar=caminho,
                    exigencia=p.problema,
                    severidade="bloqueante",
                    cura="fixe versão, registro oficial e integridade no lock da stack",
                )
            )
        for av in avisos_por_pkg.get((p.ecossistema, p.pacote, p.versao), []):
            sev = f" ({av['gravidade']})" if av["gravidade"] else ""
            aponts.append(
                Apontamento(
                    item="DP2",
                    alvo=chave_item,
                    lugar=caminho,
                    exigencia=(
                        f"aviso de segurança {av['id']}{sev}: "
                        f"{av['resumo'] or 'sem resumo'} — corrigido em {av['corrigido_em']}"
                    ),
                    severidade="bloqueante",
                    cura=f"atualize '{p.pacote}' para versão corrigida ({av['corrigido_em']})",
                )
            )
        itens.append(
            VereditoItem(
                alvo=chave_item,
                resultado="nao" if aponts else "sim",
                constatacao="divergente" if aponts else "conforme",
                apontamentos=tuple(aponts),
                motor=motor,
                versao_servico=resolver_versao_servico_real(),
                servido={
                    "stack": rotulo,
                    "ecossistema": p.ecossistema,
                    "pacote": p.pacote,
                    "versao": p.versao,
                    "fonte": p.fonte,
                    "integridade": p.integridade,
                },
            )
        )
    return itens


def _coletar_locks_alvos(
    dados: Mapping[str, Any],
    alvos_slugs: Sequence[str] | None,
    prod_raiz: str,
) -> list[tuple[str, str]]:
    stacks = _stacks_venvs(dados)
    alvos_set = set(alvos_slugs) if alvos_slugs else None
    locks_alvos: list[tuple[str, str]] = []
    for stack, decl in sorted(stacks.items()):
        if alvos_set is not None and stack not in alvos_set:
            continue
        caminho = os.path.join(prod_raiz, str(decl.get("familia") or ""), "current", str(decl["lock"]))
        locks_alvos.append((stack, caminho))
    for familia, rel, caminho in _descobrir_locks_soltos(dados, stacks, prod_raiz):
        rotulo = f"{familia}:{os.path.dirname(rel) or '.'}"
        if alvos_set is not None and rotulo not in alvos_set:
            continue
        locks_alvos.append((rotulo, caminho))
    return locks_alvos


def _ler_locks_alvos(
    locks_alvos: Sequence[tuple[str, str]],
    motor: str,
) -> tuple[list[tuple[str, str, list[PacoteLock]]], list[VereditoItem], list[PacoteLock]]:
    coletados: list[tuple[str, str, list[PacoteLock]]] = []
    itens_falha: list[VereditoItem] = []
    todas_linhas: list[PacoteLock] = []
    for rotulo, caminho in locks_alvos:
        try:
            pacotes = _ler_lock(rotulo, caminho)
        except FileNotFoundError:
            ap = ("DP0", caminho, f"lock ausente na árvore servida: {caminho}", "promova a release da família")
            itens_falha.append(item_veredito(f"dependencias:{rotulo}", "nao-sei", motor, apontamento=ap))
            continue
        except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
            ap = ("DP0", caminho, f"lock ilegível ({caminho}): {exc}", "corrija o formato do lock na família")
            itens_falha.append(item_veredito(f"dependencias:{rotulo}", "nao-sei", motor, apontamento=ap))
            continue
        coletados.append((rotulo, caminho, pacotes))
        todas_linhas.extend(pacotes)
    return coletados, itens_falha, todas_linhas


def _anexar_gabarito_movel(
    pedido: PedidoVerificacao,
    coletados: Sequence[tuple[str, str, list[PacoteLock]]],
    itens: list[VereditoItem],
    motor: str,
) -> None:
    if not pedido.com_gabarito_movel:
        return
    from dependencias_gabarito import ErroGabaritoIndisponivel, avaliar_gabarito_movel

    try:
        itens.extend(avaliar_gabarito_movel(coletados=coletados, motor=motor))
    except ErroGabaritoIndisponivel as exc:
        raise parcial_nao_olhado(
            "gabarito-movel",
            ",".join(pedido.alvos),
            str(exc),
            itens,
            proximo="ops despachar pipeline dependencias-coleta",
        ) from exc


def verificar_dependencias(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Verifica os locks declarados em `registro/venvs.json` na árvore servida (e OSV sob `--avisos`)."""
    paths = caminhos_operacao()
    registro = os.path.join(paths["harness"], "registro", "venvs.json")
    if not os.path.isfile(registro):
        registro = os.path.join(paths["release"], "harness", "registro", "venvs.json")
    try:
        dados = json.loads(Path(registro).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise parcial_nao_olhado(
            "dependencias",
            registro,
            f"registro/venvs.json ausente ou ilegível em {registro}: {exc}",
            [],
            proximo="ops verificar instancia dependencias",
        ) from exc

    alvos_slugs = slugs_alvos(pedido, "dependencias")
    locks_alvos = _coletar_locks_alvos(dados, alvos_slugs, paths["prod_raiz"])
    if alvos_slugs:
        achados = {rot for rot, _ in locks_alvos}
        for slug_req in alvos_slugs:
            if slug_req not in achados:
                raise Recusa(
                    1,
                    "alvo-inexistente",
                    onde="alvo",
                    recebido=f"dependencias:{slug_req}",
                    regra=_REGRA_PRODUCAO,
                    cura=f"stack '{slug_req}' não declarada em registro/venvs.json nem trava na release",
                    proximo="ops verificar instancia dependencias",
                )

    limite_mono = time.monotonic() + max(0.5, float(ambiente.prazo_s))
    coletados, itens_falha, todas_linhas = _ler_locks_alvos(locks_alvos, regua_casada.servico)
    avisos_osv: dict[tuple[str, str, str], list[dict[str, str]]] = {}
    if pedido.com_avisos and todas_linhas:
        try:
            avisos_osv = _consultar_avisos_osv(todas_linhas, limite_mono=limite_mono)
        except OSError as exc:
            parciais = list(itens_falha)
            for rotulo, caminho, pacotes in coletados:
                parciais.extend(_itens_de_pacotes(rotulo, caminho, pacotes, regua_casada.servico, {}))
            raise parcial_nao_olhado(
                "osv",
                ",".join(pedido.alvos),
                f"consulta de avisos no OSV falhou, não consegui olhar: {exc}",
                parciais,
                proximo="ops verificar instancia dependencias --avisos",
            ) from exc

    itens: list[VereditoItem] = list(itens_falha)
    for rotulo, caminho, pacotes in coletados:
        itens.extend(_itens_de_pacotes(rotulo, caminho, pacotes, regua_casada.servico, avisos_osv))

    _anexar_gabarito_movel(pedido, coletados, itens, regua_casada.servico)

    if itens_falha:
        raise parcial_nao_olhado(
            "dependencias",
            ",".join(pedido.alvos),
            "um ou mais locks de dependências estão ausentes ou ilegíveis na árvore servida",
            itens,
            proximo="ops verificar instancia dependencias",
        )
    return itens


def _telas_de_front(raiz: str) -> list[tuple[str, str]]:
    if not os.path.isdir(raiz):
        return []
    achados: list[tuple[str, str]] = []
    for topo in sorted(os.listdir(raiz)):
        if topo.startswith(".") or topo in _FRONT_FORA_VARREDURA:
            continue
        base = os.path.join(raiz, topo)
        if not os.path.isdir(base):
            continue
        real_base = os.path.realpath(base)
        for dirpath, dirnames, filenames in os.walk(real_base):
            dirnames[:] = [
                d for d in dirnames if not d.startswith(".") and d not in ("node_modules", "provas")
            ]
            rel_interno = os.path.relpath(dirpath, real_base)
            prof = 0 if rel_interno == "." else rel_interno.count(os.sep) + 1
            if prof > _MAX_PROF_FRONT:
                dirnames[:] = []
                continue
            if "index.html" in filenames and "Dockerfile" in filenames:
                dir_rel = topo if rel_interno == "." else os.path.join(topo, rel_interno)
                achados.append((dir_rel, topo))
    return achados


def _viola_segredo_ou_api(dir_abs: str) -> tuple[bool, bool, list[str], list[str]]:
    detalhe: list[str] = []
    erros_leitura: list[str] = []
    monta_segredo = False
    serve_api = False
    try:
        nomes = sorted(os.listdir(dir_abs))
    except OSError as exc:
        return False, False, [], [f"{dir_abs}: {exc}"]
    for nome in nomes:
        caminho = os.path.join(dir_abs, nome)
        if not os.path.isfile(caminho):
            continue
        low = nome.lower()
        try:
            texto = Path(caminho).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            erros_leitura.append(f"{nome}: {exc}")
            continue
        if low.endswith((".yml", ".yaml")) or low.startswith("docker-compose"):
            if _RE_ENV_FILE.search(texto):
                monta_segredo = True
                detalhe.append(f"{nome}: env_file")
            if _RE_ENVIRON.search(texto):
                monta_segredo = True
                detalhe.append(f"{nome}: environment")
            if _RE_VOL_SEGREDO.search(texto):
                monta_segredo = True
                detalhe.append(f"{nome}: volume de segredo (.env/secrets)")
        if (low.endswith(".conf") or "nginx" in low) and _RE_PROXY_PASS.search(texto):
            serve_api = True
            detalhe.append(f"{nome}: proxy_pass")
    return monta_segredo, serve_api, detalhe, erros_leitura


def _prazo_leitor_ms(
    cfg: Mapping[str, Any],
    pedido: PedidoVerificacao,
    ambiente: AmbienteVerificacao,
) -> int:
    prazo_cfg = cfg.get("prazo_ms")
    base = (
        prazo_cfg
        if isinstance(prazo_cfg, int) and not isinstance(prazo_cfg, bool) and prazo_cfg > 0
        else PRAZO_LEITOR_PADRAO_MS
    )
    limites = [base]
    if ambiente.prazo_s > 0:
        limites.append(int(ambiente.prazo_s * 1000))
    if pedido.contexto is not None and pedido.contexto.prazo_restante_ms > 0:
        limites.append(int(pedido.contexto.prazo_restante_ms))
    return max(_PRAZO_MIN_LEITOR_MS, min(limites))


def _contexto_leitor_verificador(
    pedido: PedidoVerificacao,
    ambiente: AmbienteVerificacao,
    prazo_ms: int,
) -> ContextoChamada:
    ctx_ped = pedido.contexto
    verbo = (pedido.verbo or "").strip()
    if not verbo and ctx_ped is not None:
        verbo = (ctx_ped.verbo or "").strip()
    return ContextoChamada(
        sujeito_jwt=ctx_ped.sujeito_jwt if ctx_ped is not None else None,
        sujeito=ctx_ped.sujeito if ctx_ped is not None else (ambiente.sujeito or ""),
        sessao_id=ctx_ped.sessao_id if ctx_ped is not None else ambiente.sessao,
        ordem_id=(ctx_ped.pedido_id or None) if ctx_ped is not None else None,
        verbo=verbo or "ops",
        origem_autenticada="verificador",
        origem_declarada="verificador",
        prazo_ms=prazo_ms,
    )


def _extrair_selo_lista_botoes(resp: object) -> tuple[str | None, str | None]:
    if not isinstance(resp, Mapping):
        return None, f"resposta inválida do leitor único para {_FORMA_LISTA_BOTOES}"
    exit_code = resp.get("exit_code")
    if resp.get("ok") is not True or isinstance(exit_code, bool) or exit_code != 0:
        recusa = resp.get("recusa")
        codigo = str(recusa.get("codigo") or "").strip() if isinstance(recusa, Mapping) else ""
        cura = str(recusa.get("cura") or "").strip() if isinstance(recusa, Mapping) else ""
        detalhe = f"{codigo}: {cura}" if (codigo and cura) else (codigo or cura or f"exit_code={exit_code}")
        return None, f"leitor único recusou {_CONTRATO_LISTA_BOTOES} (saída {exit_code}, {detalhe})"
    resultado = resp.get("resultado")
    if not isinstance(resultado, Mapping):
        return None, f"envelope de {_FORMA_LISTA_BOTOES} sem bloco resultado"
    esquema = resultado.get("esquema")
    if esquema != _ESQUEMA_LISTA_BOTOES:
        return (
            None,
            f"esquema incompatível em {_CONTRATO_LISTA_BOTOES}: esperado {_ESQUEMA_LISTA_BOTOES}, recebido {esquema!r}",
        )
    selo = resultado.get("selo")
    if not isinstance(selo, str) or not _RE_SHA256_HEX.fullmatch(selo):
        return (
            None,
            f"selo ausente ou inválido em {_CONTRATO_LISTA_BOTOES} (esperado SHA-256 em 64 hex minúsculos)",
        )
    return selo, None


def _selo_lista_botoes_servido(
    pedido: PedidoVerificacao,
    ambiente: AmbienteVerificacao,
) -> tuple[str | None, str | None]:
    """Consulta o selo de `lista-de-botoes` pelo leitor único, sem recuo para projeções."""
    cfg = ler_config_leitura()
    prazo_ms = _prazo_leitor_ms(cfg, pedido, ambiente)
    ctx = _contexto_leitor_verificador(pedido, ambiente, prazo_ms)
    cliente = (
        ambiente.cliente_leitor
        if ambiente.cliente_leitor is not None
        else ClienteLeitor(socket_path=cfg.get("socket"))
    )
    try:
        resp = cliente.enviar_pedido(ctx, _FORMA_LISTA_BOTOES, {})
    except ErroClienteLeitor as exc:
        rec = exc.recusa
        detalhe = rec.cura.strip() if rec.cura else ""
        motivo = f"{rec.codigo}: {detalhe}" if detalhe else rec.codigo
        return None, f"leitor único indisponível ao consultar {_CONTRATO_LISTA_BOTOES} ({motivo})"
    except OSError as exc:
        return None, f"falha de acesso ao soquete do leitor único ({type(exc).__name__}: {exc})"
    return _extrair_selo_lista_botoes(resp)


def _verificar_pecas_ui(base: str, motor: str) -> tuple[list[VereditoItem], bool]:
    pecas_dir = os.path.join(base, _PECAS_DIR)
    paginas_dir = os.path.join(base, _PAGINAS_DIR)
    if not os.path.isdir(pecas_dir):
        ap = ("FR0", pecas_dir, f"{_PECAS_DIR}/ ausente em {base}", "verifique a árvore servida de platafirma-ui")
        return [item_veredito("front:pecas", "nao-sei", motor, apontamento=ap)], True
    paginas_txt: list[str] = []
    erros_leitura: list[str] = []
    if os.path.isdir(paginas_dir):
        for dp, dns, fns in os.walk(paginas_dir):
            dns[:] = [d for d in dns if not d.startswith(".") and d != "node_modules"]
            for fn in fns:
                if fn.lower().endswith(".html"):
                    try:
                        paginas_txt.append(Path(dp, fn).read_text(encoding="utf-8", errors="replace"))
                    except OSError as exc:
                        erros_leitura.append(f"{os.path.join(dp, fn)}: {exc}")
    itens: list[VereditoItem] = []
    if erros_leitura:
        ap_err = (
            "FR0",
            paginas_dir,
            "falha ao ler páginas de exemplo: " + "; ".join(erros_leitura),
            "verifique as permissões de leitura na árvore servida",
        )
        itens.append(item_veredito("front:paginas", "nao-sei", motor, apontamento=ap_err))
    for fn in sorted(os.listdir(pecas_dir)):
        if not (fn.startswith("pf-") and fn.endswith(".js")):
            continue
        tag = fn.removesuffix(".js")
        alvo_tag = f"front:peca:{tag}"
        monta = re.compile(r"<" + re.escape(tag) + r"[\s>/]")
        if any(monta.search(t) for t in paginas_txt):
            itens.append(item_veredito(alvo_tag, "sim", motor))
        else:
            ap = (
                "R13",
                os.path.join(pecas_dir, fn),
                f"sem página com a peça montada: nenhum .html de {_PAGINAS_DIR}/ traz <{tag}>",
                f"monte <{tag}> numa página de {_PAGINAS_DIR}/",
            )
            itens.append(item_veredito(alvo_tag, "nao", motor, apontamento=ap))
    return itens, bool(erros_leitura)


def _verificar_consumidores_ui(base: str, motor: str) -> tuple[list[VereditoItem], bool]:
    bin_dir = str(Path(__file__).resolve().parents[3] / "bin")
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    from _lint import front as lint_front

    raizes_front = lint_front.raizes_release_padrao()
    raizes_front[_UI_REPO] = Path(base)
    try:
        res_front = lint_front.conferir_consumidores(raizes=raizes_front)
    except lint_front.ErroListaConsumidores as exc:
        ap = ("FR0", base, f"não consegui olhar consumidores da Taipa: {exc}", "verifique a lista na release")
        return [item_veredito("front:consumidores-taipa", "nao-sei", motor, apontamento=ap)], True

    itens: list[VereditoItem] = []
    nao_olhado = False
    for item_c in res_front.itens:
        alvo_c = f"front:versao:{item_c.id}"
        if item_c.estado == lint_front.ESTADO_CONFORME:
            itens.append(item_veredito(alvo_c, "sim", motor))
        elif item_c.estado == lint_front.ESTADO_DIVERGENTE:
            ap = ("R1", base, item_c.detalhe, "alinhe a versão da Taipa no consumidor")
            itens.append(item_veredito(alvo_c, "nao", motor, apontamento=ap))
        else:
            nao_olhado = True
            ap = ("FR0", base, item_c.detalhe, "verifique a árvore do consumidor na release")
            itens.append(item_veredito(alvo_c, "nao-sei", motor, apontamento=ap))
    for nm in res_front.nao_medidos:
        nao_olhado = True
        ap = ("FR0", base, f"não medido: {nm.detalhe}", "verifique o consumidor na release")
        itens.append(item_veredito(f"front:versao:{nm.id}", "nao-sei", motor, apontamento=ap))
    return itens, nao_olhado


def _verificar_retrato_ui(
    base: str,
    motor: str,
    pedido: PedidoVerificacao,
    ambiente: AmbienteVerificacao,
) -> tuple[VereditoItem, bool]:
    arq_retrato = os.path.join(base, _RETRATO_CAMINHO)
    alvo_ret = "front:retrato-atos"
    try:
        retrato = json.loads(Path(arq_retrato).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        retrato = None
    if not isinstance(retrato, Mapping):
        ap = (
            "FR0",
            arq_retrato,
            f"sem retrato em {_RETRATO_CAMINHO} (gerado no build)",
            f"regere {_RETRATO_CAMINHO} a partir de {_CONTRATO_LISTA_BOTOES} e promova {_UI_REPO}",
        )
        return item_veredito(alvo_ret, "nao-sei", motor, apontamento=ap), True
    sha_bruto = retrato.get("sha_registro")
    sha_ret = sha_bruto.strip() if isinstance(sha_bruto, str) else ""
    if not sha_ret:
        ap = (
            "R45",
            arq_retrato,
            "o catálogo de botões não grava sha_registro",
            f"regere {_RETRATO_CAMINHO} a partir de {_CONTRATO_LISTA_BOTOES} e promova {_UI_REPO}",
        )
        return item_veredito(alvo_ret, "nao", motor, apontamento=ap), False
    servido, erro_reg = _selo_lista_botoes_servido(pedido, ambiente)
    if not servido:
        ap = (
            "FR0",
            _CONTRATO_LISTA_BOTOES,
            erro_reg or f"não foi possível ler o selo servido de {_CONTRATO_LISTA_BOTOES} no leitor único",
            f"confira leitor.service e a oferta de {_CONTRATO_LISTA_BOTOES} em platafirma-leitor-escritor",
        )
        return item_veredito(alvo_ret, "nao-sei", motor, apontamento=ap), True
    if sha_ret == servido:
        return item_veredito(alvo_ret, "sim", motor, servido={"sha_registro": servido[:_PREFIXO_SHA]}), False
    ap = (
        "R45",
        arq_retrato,
        (
            f"catálogo de botões gerado do selo {sha_ret[:_PREFIXO_SHA]}; "
            f"o contrato {_CONTRATO_LISTA_BOTOES} servido está em {servido[:_PREFIXO_SHA]}"
        ),
        f"regere {_RETRATO_CAMINHO} a partir do contrato lista-de-botoes e promova {_UI_REPO}",
    )
    serv = {"sha_retrato": sha_ret[:_PREFIXO_SHA], "sha_servido": servido[:_PREFIXO_SHA]}
    return item_veredito(alvo_ret, "nao", motor, apontamento=ap, servido=serv), False


def _verificar_pacote_ui(
    base: str,
    motor: str,
    pedido: PedidoVerificacao,
    ambiente: AmbienteVerificacao,
) -> tuple[list[VereditoItem], bool]:
    if not os.path.isdir(base):
        ap = ("FR0", base, f"{_UI_REPO} ausente em {base}", "promova a release de platafirma-ui")
        return [item_veredito(f"front:{_UI_REPO}", "nao-sei", motor, apontamento=ap)], True
    itens_pecas, no_pecas = _verificar_pecas_ui(base, motor)
    itens_cons, no_cons = _verificar_consumidores_ui(base, motor)
    item_ret, no_ret = _verificar_retrato_ui(base, motor, pedido, ambiente)
    return [*itens_pecas, *itens_cons, item_ret], (no_pecas or no_cons or no_ret)


def verificar_front_producao(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Confere o layout de execução de front (telas + pacote `platafirma-ui` na release)."""
    paths = caminhos_operacao()
    raiz_release = paths["release"]
    alvos_slugs = slugs_alvos(pedido, "front")
    telas = _telas_de_front(raiz_release)
    if alvos_slugs:
        telas = [t for t in telas if any(s in t[0] for s in alvos_slugs)]

    itens: list[VereditoItem] = []
    houve_nao_olhado = False
    for dir_rel, repo in telas:
        if repo in _FRONT_ABERTAS:
            continue
        dir_abs = os.path.join(raiz_release, dir_rel)
        monta_segredo, serve_api, detalhe, erros_leitura = _viola_segredo_ou_api(dir_abs)
        alvo_tela = f"front:{dir_rel}"
        aponts: list[Apontamento] = []
        if repo not in _FRONT_UI_NOMES:
            aponts.append(
                Apontamento(
                    item="FR1",
                    alvo=alvo_tela,
                    lugar=dir_abs,
                    exigencia=f"tela de aplicação mora em {repo}, não em {_UI_REPO}",
                    severidade="bloqueante",
                    cura=f"mova a tela para {_UI_REPO}/app/",
                )
            )
        if monta_segredo:
            aponts.append(
                Apontamento(
                    item="FR2",
                    alvo=alvo_tela,
                    lugar=dir_abs,
                    exigencia="monta segredo de outra camada: " + ", ".join(detalhe),
                    severidade="bloqueante",
                    cura="remova env_file, environment e volumes de segredo do compose da tela",
                )
            )
        if serve_api:
            aponts.append(
                Apontamento(
                    item="FR3",
                    alvo=alvo_tela,
                    lugar=dir_abs,
                    exigencia="serve rota de API: " + ", ".join(detalhe),
                    severidade="bloqueante",
                    cura="remova proxy_pass do nginx da tela; quem roteia /api é o gate",
                )
            )
        tem_divergencia = bool(aponts)
        if erros_leitura:
            houve_nao_olhado = True
            aponts.append(
                Apontamento(
                    item="FR0",
                    alvo=alvo_tela,
                    lugar=dir_abs,
                    exigencia="falha ao ler arquivos da tela: " + ", ".join(erros_leitura),
                    severidade="bloqueante",
                    cura="verifique as permissões de leitura na árvore servida",
                )
            )
        res_tela = "nao" if tem_divergencia else ("nao-sei" if erros_leitura else "sim")
        const_tela = "divergente" if tem_divergencia else ("inconclusivo" if erros_leitura else "conforme")
        itens.append(
            VereditoItem(
                alvo=alvo_tela,
                resultado=res_tela,
                constatacao=const_tela,
                apontamentos=tuple(aponts),
                motor=regua_casada.servico,
                versao_servico=resolver_versao_servico_real(),
                servido={"repo": repo, "dir": dir_rel},
            )
        )

    pediu_pacote = not alvos_slugs or any(s in (_UI_REPO, "ui", "pacote") for s in alvos_slugs)
    if pediu_pacote:
        base_ui = os.path.join(raiz_release, "ui")
        base_alt = os.path.join(raiz_release, _UI_REPO)
        base_pkg = base_ui if os.path.isdir(base_ui) else base_alt
        itens_pkg, nao_olhado_pkg = _verificar_pacote_ui(
            base_pkg, regua_casada.servico, pedido, ambiente
        )
        itens.extend(itens_pkg)
        houve_nao_olhado = houve_nao_olhado or nao_olhado_pkg

    if alvos_slugs:
        for slug_req in alvos_slugs:
            eh_pkg = slug_req in (_UI_REPO, "ui", "pacote")
            if not eh_pkg and not any(slug_req in t[0] for t in telas):
                raise Recusa(
                    1,
                    "alvo-inexistente",
                    onde="alvo",
                    recebido=f"front:{slug_req}",
                    regra=_REGRA_PRODUCAO,
                    cura=f"nenhuma tela ou pacote de front encontrado para '{slug_req}'",
                    proximo="ops verificar instancia front",
                )

    if houve_nao_olhado:
        raise parcial_nao_olhado(
            "front",
            ",".join(pedido.alvos),
            "uma ou mais fontes de front na árvore servida não puderam ser lidas",
            itens,
            proximo="ops verificar instancia front",
        )
    return itens
