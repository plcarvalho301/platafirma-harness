#!/usr/bin/env python3
"""Grava linha a linha a ficha única `release:casa` e acerta as fichas de imagem ao fim da promoção."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

_PASTA_ATUAL = str(Path(__file__).resolve().parent)
if _PASTA_ATUAL not in sys.path:
    sys.path.insert(0, _PASTA_ATUAL)

from fichas_de_imagem import (  # noqa: E402 -- módulo irmão no diretório bin/_release
    ErroFichasDeImagem,
    acertar_fichas_de_imagem,
)
from imagens_da_stack import (  # noqa: E402 -- módulo irmão no diretório bin/_release
    EstadoHost,
    Imagem,
    imagens_da_stack,
)

OLARIA_URL_PADRAO = "http://127.0.0.1:8103"
CHAVE_RELEASE_UNICA = "release:casa"
CLASSE_RELEASE = "release"
MAX_TENTATIVAS_CONFLITO = 3
TIMEOUT_OLARIA_S = 15.0
_HTTP_OK = 200
_TAMANHO_SHA = 40


class ErroOlaria(RuntimeError):
    """Falha ao conversar com a Olaria durante a gravação da release única."""


@dataclass(frozen=True)
class ContextoGravacao:
    """Dependências e limites da gravação otimista de `release:casa`."""

    prod_raiz: Path | None = None
    instancia_dir: Path | None = None
    pendentes_arquivo: Path | None = None
    cliente: ClienteOlaria | None = None
    topologia: Sequence[Mapping[str, Any]] | None = None
    estado_host: EstadoHost | None = None
    reconciliar: bool = True
    reconstruidas: Sequence[str] = ()
    max_tentativas: int = MAX_TENTATIVAS_CONFLITO
    env: Mapping[str, str] | None = None


@dataclass(frozen=True)
class _EstadoPreparado:
    topo: list[dict[str, Any]]
    stacks_prom: list[str]
    pendentes: dict[str, dict[str, Any]]
    arq_pend: Path
    host: EstadoHost
    linhas_novas: dict[str, dict[str, Any]]
    linhas_rec: dict[str, dict[str, Any]]
    reconciliadas: list[str]


@dataclass(frozen=True)
class _Rodada:
    ok: bool
    criada: bool
    codigo: str
    motivo: str
    linhas: Mapping[str, Mapping[str, Any]]


def garantir_lib_no_path() -> None:
    """Inclui `lib/` do repositório no `sys.path` quando ausente."""
    lib_dir = str(Path(__file__).resolve().parents[2] / "lib")
    if lib_dir not in sys.path:
        sys.path.insert(0, lib_dir)


def _novo_uuidv7() -> str:
    garantir_lib_no_path()
    from cliente_io.escritor_borda import gerar_uuidv7

    return gerar_uuidv7()


def _agora_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ler_chave_olaria(env: Mapping[str, str], instancia_dir: Path) -> str:
    """Resolve `OLARIA_CHAVE` do ambiente ou do cofre local da instância."""
    direta = (env.get("OLARIA_CHAVE") or "").strip()
    if direta:
        return direta
    for cand in (
        instancia_dir / "segredos" / "olaria" / "OLARIA_CHAVE",
        Path("/srv/platafirma/casa/segredos/olaria/OLARIA_CHAVE"),
    ):
        try:
            texto = cand.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if texto:
            return texto
    return ""


def carregar_stacks_projecao(
    prod_raiz: Path,
    env: Mapping[str, str],
    caminho_explicito: Path | None = None,
) -> list[dict[str, Any]]:
    """Lê a projeção `stacks.json` compilada da instância."""
    if caminho_explicito is not None:
        caminho = caminho_explicito
    else:
        proj_dir = Path((env.get("PF_PROJECOES_DIR") or "").strip() or str(prod_raiz / "projecoes"))
        caminho = proj_dir / "current" / "stacks.json"
    try:
        bruto = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    lista = bruto.get("stacks") if isinstance(bruto, Mapping) else bruto
    if not isinstance(lista, list):
        return []
    return [dict(item) for item in lista if isinstance(item, Mapping) and item.get("slug")]


def _codigos_erro(corpo: Mapping[str, Any]) -> list[str]:
    erros = corpo.get("erros")
    if not isinstance(erros, list):
        return []
    return [str(e.get("codigo") or "") for e in erros if isinstance(e, Mapping) and e.get("codigo")]


def _resumo_erro(status: int, corpo: Mapping[str, Any]) -> str:
    codigos = _codigos_erro(corpo)
    if codigos:
        return f"status {status}: {', '.join(codigos)}"
    msg = str(corpo.get("erro") or corpo.get("estado") or "").strip()
    return f"status {status}: {msg}" if msg else f"status {status}"


class ClienteOlaria:
    """Cliente HTTP mínimo da Olaria para leitura e gravação otimista de `release:casa`."""

    def __init__(
        self,
        *,
        url: str,
        chave: str,
        sujeito: str,
        timeout_s: float = TIMEOUT_OLARIA_S,
    ) -> None:
        self.url = url.rstrip("/")
        self.chave = chave
        self.sujeito = sujeito or "ti"
        self.timeout_s = timeout_s

    def post(self, rota: str, corpo: Mapping[str, Any], pedido: str = "") -> tuple[int, dict[str, Any]]:
        """Envia POST autenticado para a Olaria e devolve `(status, corpo_json)`."""
        if not self.chave:
            raise ErroOlaria("OLARIA_CHAVE ausente no ambiente e no cofre da instância")
        headers = {
            "X-Olaria-Chave": self.chave,
            "X-Olaria-Sujeito": self.sujeito,
            "X-Olaria-Origem": "ops promover",
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "platafirma-release",
        }
        if pedido:
            headers["X-Olaria-Pedido"] = pedido
            headers["X-Olaria-Fornada"] = pedido
        req = urllib.request.Request(
            self.url + rota,
            data=json.dumps(corpo, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                bruto, status = resp.read(), resp.status
        except urllib.error.HTTPError as exc:
            bruto, status = exc.read(), exc.code
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
            raise ErroOlaria(f"Olaria indisponível em {self.url}: {exc}") from exc
        return status, _decodificar_json_resposta(bruto)

    def novo_pedido(self) -> str:
        """Devolve um identificador novo de gravação, em UUID versão 7."""
        return _novo_uuidv7()

    def ler_release_casa(self) -> tuple[dict[str, Any] | None, str]:
        """Lê `release:casa` e sua versão, ou `(None, '')` quando ainda não existe."""
        status, corpo = self.post(
            "/ler",
            {"classe": CLASSE_RELEASE, "chaves": [CHAVE_RELEASE_UNICA], "fichas": True},
        )
        if status == _HTTP_OK:
            versao = str(corpo.get("versao") or "").strip()
            ficha = _extrair_ficha_de_yaml(str(corpo.get("yaml") or ""), CHAVE_RELEASE_UNICA)
            if not versao and isinstance(ficha, Mapping):
                versao = str(ficha.get("versao") or "").strip()
            return ficha, versao
        if "ficha-inexistente" in _codigos_erro(corpo):
            return None, ""
        raise ErroOlaria(f"falha ao ler {CHAVE_RELEASE_UNICA}: {_resumo_erro(status, corpo)}")

    def criar_release_casa(self, ficha: Mapping[str, Any]) -> tuple[bool, str, str]:
        """Cria `release:casa` via `POST /criar`."""
        texto = _serializar_ficha_yaml(ficha)
        status, corpo = self.post("/criar", {"yaml": texto}, pedido=_novo_uuidv7())
        if status == _HTTP_OK:
            return True, "", ""
        if "ficha-chave-ja-existe" in _codigos_erro(corpo):
            return False, "ficha-chave-ja-existe", _resumo_erro(status, corpo)
        raise ErroOlaria(f"criar {CHAVE_RELEASE_UNICA} recusado: {_resumo_erro(status, corpo)}")

    def trocar_release_casa(self, ficha: Mapping[str, Any], versao: str) -> tuple[bool, str, str]:
        """Atualiza `release:casa` via `POST /trocar` com controle otimista de versão."""
        texto = _serializar_ficha_yaml(ficha)
        status, corpo = self.post(
            "/trocar",
            {"yaml": texto, "versao": versao, "classe": CLASSE_RELEASE, "chave": CHAVE_RELEASE_UNICA},
            pedido=_novo_uuidv7(),
        )
        if status == _HTTP_OK:
            return True, "", ""
        if "versao-diferente" in _codigos_erro(corpo):
            return False, "versao-diferente", _resumo_erro(status, corpo)
        raise ErroOlaria(f"trocar {CHAVE_RELEASE_UNICA} recusado: {_resumo_erro(status, corpo)}")


def _decodificar_json_resposta(bruto: bytes) -> dict[str, Any]:
    try:
        dados = json.loads(bruto or b"{}")
    except ValueError:
        return {"erro": bruto[:300].decode("utf-8", "replace")}
    return dados if isinstance(dados, dict) else {"erro": str(dados)[:300]}


def _serializar_ficha_yaml(ficha: Mapping[str, Any]) -> str:
    return yaml.safe_dump(
        {"fichas": [dict(ficha)]},
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )


def _extrair_ficha_de_yaml(texto_yaml: str, chave_alvo: str) -> dict[str, Any] | None:
    if not texto_yaml.strip():
        return None
    try:
        doc = yaml.safe_load(texto_yaml)
    except yaml.YAMLError as exc:
        raise ErroOlaria(f"YAML ilegível devolvido pela Olaria: {exc}") from exc
    fichas = doc.get("fichas") if isinstance(doc, Mapping) else None
    if not isinstance(fichas, list):
        return None
    for item in fichas:
        if isinstance(item, Mapping) and str(item.get("chave") or "") == chave_alvo:
            return dict(item)
    return None


def _stack_eh_servida(st: Mapping[str, Any]) -> bool:
    reversao = st.get("reversao") if isinstance(st.get("reversao"), Mapping) else {}
    via = str(reversao.get("via") or st.get("via_atualizacao") or "").strip().lower()
    return via != "teste"


def _coletar_estado_host(prod_raiz: Path, env: Mapping[str, str]) -> EstadoHost:
    garantir_lib_no_path()
    try:
        from verificador.sondas_host import ConfigSondasHost, SondasHost
    except ImportError:
        return EstadoHost(_ler_releases_fallback(prod_raiz))
    sondas = SondasHost(ConfigSondasHost(release_raiz=prod_raiz, env=dict(env)))
    try:
        releases = sondas.ler_releases_servidas(5000)
    except Exception:  # noqa: BLE001 -- degrada para leitura direta de current no host
        releases = _ler_releases_fallback(prod_raiz)
    try:
        conteineres = sondas.listar_conteineres(5000)
        digest_por_etiqueta = sondas.digest_por_etiqueta(5000)
    except Exception as exc:  # noqa: BLE001 -- Docker indisponível não impede gravação das revisões
        print(f"Docker sem resposta, linhas sem imagens: {exc}", file=sys.stderr)
        conteineres, digest_por_etiqueta = [], {}
    return EstadoHost(releases, conteineres, digest_por_etiqueta)


def _ler_releases_fallback(prod_raiz: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not prod_raiz.is_dir():
        return out
    for entrada in sorted(prod_raiz.iterdir()):
        if not entrada.name.startswith("platafirma-") or not entrada.is_dir():
            continue
        cur = entrada / "current"
        if not cur.exists():
            continue
        try:
            sha = cur.resolve().name.strip().lower()
        except OSError:
            continue
        if len(sha) == _TAMANHO_SHA:
            reg = {"familia": entrada.name, "sha": sha}
            out[entrada.name] = reg
            out[entrada.name.removeprefix("platafirma-")] = reg
    return out


def _montar_linha(
    slug: str,
    sha: str,
    st: Mapping[str, Any] | None,
    host: EstadoHost,
    topologia: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    revisao = sha.strip().lower()
    linha: dict[str, Any] = {"alvo": f"stack:{slug}", "revisao": revisao}
    digests = [img.digest for img in imagens_da_stack(st or {"slug": slug}, revisao, host, topologia)]
    if digests:
        linha["imagens"] = digests
    return linha


def _extrair_linhas(ficha: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not isinstance(ficha, Mapping):
        return {}
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return {}
    bruto = ligs.get("declara")
    if bruto is None:
        return {}
    itens = bruto if isinstance(bruto, list) else [bruto]
    linhas: dict[str, dict[str, Any]] = {}
    for item in itens:
        if isinstance(item, str) and item.strip():
            linhas[item.strip()] = {"alvo": item.strip()}
        elif isinstance(item, Mapping):
            alvo = str(item.get("alvo") or "").strip()
            if alvo:
                linhas[alvo] = dict(item)
    return linhas


def _montar_ficha_release(
    ficha_atual: Mapping[str, Any] | None,
    linhas: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    dados_atuais = ficha_atual.get("dados") if isinstance(ficha_atual, Mapping) else None
    dados = dict(dados_atuais) if isinstance(dados_atuais, Mapping) else {}
    dados.setdefault("rotulo", "Release da casa")
    ligs_atuais = ficha_atual.get("ligacoes") if isinstance(ficha_atual, Mapping) else None
    ligs = dict(ligs_atuais) if isinstance(ligs_atuais, Mapping) else {}
    ligs["declara"] = [dict(linhas[k]) for k in sorted(linhas)]
    return {
        "classe": CLASSE_RELEASE,
        "chave": CHAVE_RELEASE_UNICA,
        "dados": dados,
        "ligacoes": ligs,
    }


def _carregar_pendentes(caminho: Path) -> dict[str, dict[str, Any]]:
    if not caminho.is_file():
        return {}
    try:
        bruto = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    pend = bruto.get("pendentes") if isinstance(bruto, Mapping) else None
    if not isinstance(pend, Mapping):
        return {}
    return {str(k): dict(v) for k, v in pend.items() if isinstance(v, Mapping) and str(k).strip()}


def _salvar_pendentes(caminho: Path, pendentes: Mapping[str, Mapping[str, Any]]) -> None:
    if not pendentes:
        try:
            caminho.unlink(missing_ok=True)
        except OSError:
            pass
        return
    caminho.parent.mkdir(parents=True, exist_ok=True)
    tmp = caminho.with_name(f".{caminho.name}.{os.getpid()}.tmp")
    payload = {"atualizado_em": _agora_iso(), "pendentes": dict(sorted(pendentes.items()))}
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, caminho)


def _registrar_pendentes_locais(
    caminho: Path,
    repo: str,
    sha: str,
    stacks: Sequence[str],
    motivo: str,
) -> None:
    atuais = _carregar_pendentes(caminho)
    agora = _agora_iso()
    for slug in stacks:
        atuais[slug] = {"repo": repo, "sha": sha, "motivo": motivo, "registrado_em": agora}
    try:
        _salvar_pendentes(caminho, atuais)
    except OSError:
        pass


def _linhas_servidas_no_host(prep: _EstadoPreparado) -> dict[str, dict[str, Any]]:
    linhas: dict[str, dict[str, Any]] = {}
    for st in prep.topo:
        if not _stack_eh_servida(st):
            continue
        slug = str(st.get("slug") or "").strip()
        repo_st = str(st.get("repo") or "").strip()
        if not slug or not repo_st:
            continue
        rel = prep.host.releases.get(repo_st) or prep.host.releases.get(repo_st.removeprefix("platafirma-"))
        sha_st = str((rel or {}).get("sha") or "").strip().lower()
        if not sha_st:
            continue
        linhas[f"stack:{slug}"] = _montar_linha(slug, sha_st, st, prep.host, prep.topo)
    return linhas


def _completar_imagens(
    linhas: Mapping[str, Mapping[str, Any]],
    prep: _EstadoPreparado,
) -> dict[str, dict[str, Any]]:
    """Põe as imagens na linha gravada sem elas; a linha que já as tem não muda."""
    por_chave = {f"stack:{s['slug']}": s for s in prep.topo if s.get("slug")}
    completas: dict[str, dict[str, Any]] = {}
    for chave, linha in linhas.items():
        st = por_chave.get(chave)
        if linha.get("imagens") or st is None:
            completas[chave] = dict(linha)
        else:
            slug = chave.removeprefix("stack:")
            completas[chave] = _montar_linha(slug, str(linha.get("revisao") or ""), st, prep.host, prep.topo)
    return completas


def _imagens_no_ar(
    linhas: Mapping[str, Mapping[str, Any]],
    prep: _EstadoPreparado,
) -> dict[str, list[Imagem]]:
    """As imagens de cada stack da release, ou nada quando o Docker não respondeu."""
    if not prep.host.conteineres:
        return {}
    por_chave = {f"stack:{s['slug']}": s for s in prep.topo if s.get("slug")}
    return {
        chave: imagens_da_stack(por_chave[chave], str(linha.get("revisao") or ""), prep.host, prep.topo)
        for chave, linha in linhas.items()
        if chave in por_chave
    }


def _acertar_imagens(
    cli: ClienteOlaria,
    linhas: Mapping[str, Mapping[str, Any]],
    prep: _EstadoPreparado,
) -> dict[str, Any]:
    """Acerta as fichas de imagem; a falha vai ao aviso, porque a release já está gravada."""
    try:
        return asdict(acertar_fichas_de_imagem(cli, _imagens_no_ar(linhas, prep)))
    except (ErroOlaria, ErroFichasDeImagem) as exc:
        aviso = f"{exc}; a próxima promoção completa"
        print(aviso, file=sys.stderr)
        return {"aviso": aviso}


def _linhas_reconciliacao(
    pendentes: Mapping[str, Mapping[str, Any]],
    stacks_prom: set[str],
    topo: Sequence[Mapping[str, Any]],
    host: EstadoHost,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    por_slug = {str(s["slug"]): s for s in topo if s.get("slug")}
    extras: dict[str, dict[str, Any]] = {}
    reconciliadas: list[str] = []
    for slug, info in sorted(pendentes.items()):
        if slug in stacks_prom:
            continue
        st = por_slug.get(slug)
        repo_st = str((st or {}).get("repo") or info.get("repo") or "").strip()
        rel = host.releases.get(repo_st) or host.releases.get(repo_st.removeprefix("platafirma-"))
        sha_st = str((rel or {}).get("sha") or info.get("sha") or "").strip().lower()
        if not sha_st:
            continue
        extras[f"stack:{slug}"] = _montar_linha(slug, sha_st, st, host, topo)
        reconciliadas.append(slug)
    return extras, reconciliadas


def _preparar_estado(
    repo: str,
    sha: str,
    stacks_explicitas: Sequence[str],
    ctx: ContextoGravacao,
    ambiente: Mapping[str, str],
) -> _EstadoPreparado:
    raiz = ctx.prod_raiz or Path((ambiente.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip())
    inst = ctx.instancia_dir or Path((ambiente.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip())
    arq_pend = ctx.pendentes_arquivo or (inst / "var" / "release" / "release_pendentes.json")
    topo = list(ctx.topologia) if ctx.topologia is not None else carregar_stacks_projecao(raiz, ambiente)
    por_slug = {str(s["slug"]): s for s in topo if s.get("slug")}

    if stacks_explicitas:
        stacks_prom = sorted({s.strip() for s in stacks_explicitas if s.strip()})
    else:
        stacks_prom = sorted(
            str(s["slug"])
            for s in topo
            if str(s.get("repo") or "").strip() == repo and _stack_eh_servida(s)
        )
    pendentes = _carregar_pendentes(arq_pend) if ctx.reconciliar else {}
    # A promoção também recria serviço de stack de outro repositório, como a cópia da Taipa na core: a
    # linha dela leva a imagem nova com a revisão que a própria stack tem no ar.
    pendentes.update({slug: {} for slug in ctx.reconstruidas})
    host = ctx.estado_host if ctx.estado_host is not None else _coletar_estado_host(raiz, ambiente)

    linhas_novas = {
        f"stack:{slug}": _montar_linha(slug, sha, por_slug.get(slug), host, topo) for slug in stacks_prom
    }
    linhas_rec, reconciliadas = _linhas_reconciliacao(pendentes, set(stacks_prom), topo, host)
    return _EstadoPreparado(
        topo=topo,
        stacks_prom=stacks_prom,
        pendentes=pendentes,
        arq_pend=arq_pend,
        host=host,
        linhas_novas=linhas_novas,
        linhas_rec=linhas_rec,
        reconciliadas=reconciliadas,
    )


def _resultado_sucesso(
    repo: str,
    sha: str,
    prep: _EstadoPreparado,
    *,
    criada: bool,
    tentativas: int,
    imagens: Mapping[str, Any],
) -> dict[str, Any]:
    _limpar_pendentes_gravados(prep.arq_pend, prep.pendentes, set(prep.stacks_prom) | set(prep.reconciliadas))
    return {
        "estado": "concluida",
        "chave": CHAVE_RELEASE_UNICA,
        "repo": repo,
        "revisao": sha,
        "stacks": prep.stacks_prom,
        "reconciliadas": prep.reconciliadas,
        "criada": criada,
        "tentativas": tentativas,
        "imagens": dict(imagens),
    }


def _tentar_gravar_uma_vez(
    cli: ClienteOlaria,
    prep: _EstadoPreparado,
) -> _Rodada:
    """Executa uma rodada ler -> criar|trocar de `release:casa`."""
    ficha_atual, versao = cli.ler_release_casa()
    linhas = _linhas_servidas_no_host(prep) if ficha_atual is None else _extrair_linhas(ficha_atual)
    linhas = _completar_imagens({**linhas, **prep.linhas_rec, **prep.linhas_novas}, prep)
    ficha_nova = _montar_ficha_release(ficha_atual, linhas)
    if ficha_atual is None:
        ok, codigo, motivo = cli.criar_release_casa(ficha_nova)
    elif not versao:
        ok, codigo, motivo = False, "", "leitura de release:casa voltou sem versão"
    else:
        ok, codigo, motivo = cli.trocar_release_casa(ficha_nova, versao)
    return _Rodada(ok=ok, criada=ficha_atual is None, codigo=codigo, motivo=motivo, linhas=linhas)


def gravar_release_unica(
    *,
    repo: str,
    sha: str,
    stacks_explicitas: Sequence[str] = (),
    ctx: ContextoGravacao | None = None,
) -> dict[str, Any]:
    """Cria ou atualiza `release:casa` trocando apenas as linhas das stacks promovidas."""
    cfg = ctx or ContextoGravacao()
    ambiente = dict(os.environ if cfg.env is None else cfg.env)
    prep = _preparar_estado(repo, sha, stacks_explicitas, cfg, ambiente)

    if not prep.stacks_prom and not prep.pendentes:
        return {
            "estado": "concluida",
            "chave": CHAVE_RELEASE_UNICA,
            "repo": repo,
            "revisao": sha,
            "stacks": [],
            "reconciliadas": [],
            "criada": False,
            "tentativas": 0,
            "motivo": "nenhuma stack servida para o repositório",
        }

    inst = cfg.instancia_dir or Path((ambiente.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip())
    cli = cfg.cliente or ClienteOlaria(
        url=(ambiente.get("OLARIA_URL") or OLARIA_URL_PADRAO).strip(),
        chave=ler_chave_olaria(ambiente, inst),
        sujeito=(ambiente.get("PF_CADEIRA") or ambiente.get("PF_SUJEITO") or "ti").strip(),
    )

    teto = max(1, int(cfg.max_tentativas))
    ultimo_motivo = ""
    for tentativa in range(1, teto + 1):
        try:
            rodada = _tentar_gravar_uma_vez(cli, prep)
        except ErroOlaria as exc:
            ultimo_motivo = str(exc)
            break
        if rodada.ok:
            imagens = _acertar_imagens(cli, rodada.linhas, prep)
            return _resultado_sucesso(
                repo, sha, prep, criada=rodada.criada, tentativas=tentativa, imagens=imagens
            )
        ultimo_motivo = rodada.motivo
        if rodada.codigo not in ("ficha-chave-ja-existe", "versao-diferente"):
            break

    motivo_final = ultimo_motivo or "conflito de versão esgotou o limite de tentativas"
    _registrar_pendentes_locais(prep.arq_pend, repo, sha, prep.stacks_prom, motivo_final)
    de_outro_repo = [slug for slug in cfg.reconstruidas if slug not in prep.stacks_prom]
    _registrar_pendentes_locais(prep.arq_pend, "", "", de_outro_repo, motivo_final)
    return {
        "estado": "linha-pendente",
        "chave": CHAVE_RELEASE_UNICA,
        "repo": repo,
        "revisao": sha,
        "stacks": prep.stacks_prom,
        "reconciliadas": [],
        "criada": False,
        "tentativas": teto,
        "motivo": motivo_final,
    }


def _limpar_pendentes_gravados(
    caminho: Path,
    pendentes: Mapping[str, Mapping[str, Any]],
    gravadas: set[str],
) -> None:
    if not pendentes:
        return
    restantes = {k: v for k, v in pendentes.items() if k not in gravadas}
    try:
        _salvar_pendentes(caminho, restantes)
    except OSError:
        pass


def _parsear_args(argv: Sequence[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Grava linha a linha a ficha única release:casa na Olaria.")
    p.add_argument("--repo", required=True, help="Repositório/família promovida (ex.: platafirma-harness)")
    p.add_argument("--sha", required=True, help="Revisão promovida (SHA)")
    p.add_argument("--stacks", default="", help="Lista opcional de stacks separadas por vírgula")
    p.add_argument(
        "--reconstruidas",
        default="",
        help="Stacks de outros repositórios recriadas nesta promoção, separadas por vírgula",
    )
    p.add_argument("--pendentes-arquivo", default="", help="Caminho opcional do registro local de pendências")
    p.add_argument("--sem-reconciliar", action="store_true", help="Não reconcilia pendências anteriores")
    p.add_argument("--max-tentativas", type=int, default=MAX_TENTATIVAS_CONFLITO)
    return p.parse_args(list(argv))


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada CLI do gravador da ficha única `release:casa`."""
    args = _parsear_args(sys.argv[1:] if argv is None else argv)
    stacks = [s.strip() for s in args.stacks.split(",") if s.strip()] if args.stacks else []
    ctx = ContextoGravacao(
        reconciliar=not args.sem_reconciliar,
        reconstruidas=sorted({s.strip() for s in args.reconstruidas.split(",") if s.strip()}),
        pendentes_arquivo=Path(args.pendentes_arquivo) if args.pendentes_arquivo else None,
        max_tentativas=args.max_tentativas,
    )
    resultado = gravar_release_unica(
        repo=args.repo.strip(),
        sha=args.sha.strip(),
        stacks_explicitas=stacks,
        ctx=ctx,
    )
    print(json.dumps(resultado, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
