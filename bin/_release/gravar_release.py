#!/usr/bin/env python3
"""Grava linha a linha a ficha única `release:casa` na Olaria ao fim da promoção (regra 5231.r3)."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import secrets
import socket
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

OLARIA_URL_PADRAO = "http://127.0.0.1:8103"
CHAVE_RELEASE_UNICA = "release:casa"
CLASSE_RELEASE = "release"
MAX_TENTATIVAS_CONFLITO = 3
TIMEOUT_OLARIA_S = 15.0
_HTTP_OK = 200


class ErroOlaria(RuntimeError):
    """Falha ao conversar com a Olaria durante a gravação da release única."""


def _garantir_lib_no_path() -> None:
    lib_dir = str(Path(__file__).resolve().parents[2] / "lib")
    if lib_dir not in sys.path:
        sys.path.insert(0, lib_dir)


def _novo_uuidv7() -> str:
    ms = time.time_ns() // 1_000_000
    acaso = int.from_bytes(secrets.token_bytes(10), "big")
    valor = (ms & ((1 << 48) - 1)) << 80
    valor |= 0x7 << 76
    valor |= ((acaso >> 68) & 0xFFF) << 64
    valor |= 0b10 << 62
    valor |= acaso & ((1 << 62) - 1)
    h = f"{valor:032x}"
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def _agora_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ler_chave_olaria(env: Mapping[str, str], instancia_dir: Path) -> str:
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

    def _post(self, rota: str, corpo: Mapping[str, Any], pedido: str = "") -> tuple[int, dict[str, Any]]:
        if not self.chave:
            raise ErroOlaria("OLARIA_CHAVE ausente no ambiente e no cofre da instância")
        req = urllib.request.Request(
            self.url + rota,
            data=json.dumps(corpo, ensure_ascii=False).encode("utf-8"),
            method="POST",
        )
        req.add_header("X-Olaria-Chave", self.chave)
        req.add_header("X-Olaria-Sujeito", self.sujeito)
        req.add_header("X-Olaria-Origem", "ops promover")
        req.add_header("Content-Type", "application/json; charset=utf-8")
        req.add_header("User-Agent", "platafirma-release")
        if pedido:
            req.add_header("X-Olaria-Pedido", pedido)
            req.add_header("X-Olaria-Fornada", pedido)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                bruto, status = resp.read(), resp.status
        except urllib.error.HTTPError as exc:
            bruto, status = exc.read(), exc.code
        except (urllib.error.URLError, TimeoutError, socket.timeout, http.client.HTTPException, OSError) as exc:
            raise ErroOlaria(f"Olaria indisponível em {self.url}: {exc}") from exc
        try:
            dados = json.loads(bruto or b"{}")
        except ValueError:
            dados = {"erro": bruto[:300].decode("utf-8", "replace")}
        return status, dados if isinstance(dados, dict) else {"erro": str(dados)[:300]}

    def ler_release_casa(self) -> tuple[dict[str, Any] | None, str]:
        status, corpo = self._post(
            "/ler",
            {"classe": CLASSE_RELEASE, "chaves": [CHAVE_RELEASE_UNICA], "fichas": True},
        )
        if status == _HTTP_OK:
            versao = str(corpo.get("versao") or "").strip()
            texto_yaml = str(corpo.get("yaml") or "")
            ficha = _extrair_ficha_de_yaml(texto_yaml, CHAVE_RELEASE_UNICA)
            if not versao and isinstance(ficha, Mapping):
                versao = str(ficha.get("versao") or "").strip()
            return ficha, versao
        if "ficha-inexistente" in _codigos_erro(corpo):
            return None, ""
        raise ErroOlaria(f"falha ao ler {CHAVE_RELEASE_UNICA}: {_resumo_erro(status, corpo)}")

    def criar_release_casa(self, ficha: Mapping[str, Any]) -> tuple[bool, str, str]:
        texto = yaml.safe_dump(
            {"fichas": [dict(ficha)]},
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        )
        status, corpo = self._post("/criar", {"yaml": texto}, pedido=_novo_uuidv7())
        if status == _HTTP_OK:
            return True, "", ""
        codigos = _codigos_erro(corpo)
        if "ficha-chave-ja-existe" in codigos:
            return False, "ficha-chave-ja-existe", _resumo_erro(status, corpo)
        raise ErroOlaria(f"criar {CHAVE_RELEASE_UNICA} recusado: {_resumo_erro(status, corpo)}")

    def trocar_release_casa(self, ficha: Mapping[str, Any], versao: str) -> tuple[bool, str, str]:
        texto = yaml.safe_dump(
            {"fichas": [dict(ficha)]},
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        )
        status, corpo = self._post(
            "/trocar",
            {"yaml": texto, "versao": versao, "classe": CLASSE_RELEASE, "chave": CHAVE_RELEASE_UNICA},
            pedido=_novo_uuidv7(),
        )
        if status == _HTTP_OK:
            return True, "", ""
        codigos = _codigos_erro(corpo)
        if "versao-diferente" in codigos:
            return False, "versao-diferente", _resumo_erro(status, corpo)
        raise ErroOlaria(f"trocar {CHAVE_RELEASE_UNICA} recusado: {_resumo_erro(status, corpo)}")


def _extrair_ficha_de_yaml(texto_yaml: str, chave_alvo: str) -> dict[str, Any] | None:
    if not texto_yaml.strip():
        return None
    try:
        doc = yaml.safe_load(texto_yaml)
    except yaml.YAMLError:
        return None
    if not isinstance(doc, Mapping):
        return None
    fichas = doc.get("fichas")
    if not isinstance(fichas, list):
        return None
    for item in fichas:
        if isinstance(item, Mapping) and str(item.get("chave") or "") == chave_alvo:
            return dict(item)
    return None


def _carregar_stacks_projecao(prod_raiz: Path, env: Mapping[str, str]) -> list[dict[str, Any]]:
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


def _stack_eh_servida(st: Mapping[str, Any]) -> bool:
    reversao = st.get("reversao") if isinstance(st.get("reversao"), Mapping) else {}
    via = str(reversao.get("via") or st.get("via_atualizacao") or "").strip().lower()
    return via != "teste"


def _coletar_estado_host(
    prod_raiz: Path,
    env: Mapping[str, str],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    _garantir_lib_no_path()
    try:
        from verificador.sondas_host import SondasHost  # noqa: PLC0415
    except ImportError:
        return _ler_releases_fallback(prod_raiz), []
    sondas = SondasHost(release_raiz=prod_raiz, env=dict(env))
    try:
        releases = sondas.ler_releases_servidas(5000)
    except Exception:  # noqa: BLE001
        releases = _ler_releases_fallback(prod_raiz)
    try:
        conteineres = sondas.listar_conteineres(5000)
    except Exception:  # noqa: BLE001
        conteineres = []
    return releases, conteineres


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
        if len(sha) == 40:
            reg = {"familia": entrada.name, "sha": sha}
            out[entrada.name] = reg
            out[entrada.name.removeprefix("platafirma-")] = reg
    return out


def _digests_para_stack(
    slug: str,
    st_info: Mapping[str, Any] | None,
    conteineres: Sequence[Mapping[str, Any]],
    topologia: Sequence[Mapping[str, Any]],
    imagens_override: Mapping[str, Sequence[str]] | None = None,
) -> list[str]:
    if imagens_override and slug in imagens_override:
        return sorted({str(d).strip() for d in imagens_override[slug] if str(d).strip()})
    projeto_decl = str((st_info or {}).get("projeto") or "").strip()
    alvos = {slug}
    if projeto_decl:
        alvos.add(projeto_decl)
    stack_do_container_fn = None
    if topologia:
        _garantir_lib_no_path()
        try:
            from topologia import stack_do_container  # noqa: PLC0415

            stack_do_container_fn = stack_do_container
        except ImportError:
            stack_do_container_fn = None
    topo_dicts = [dict(s) for s in topologia] if stack_do_container_fn else []
    digests_ativos: list[str] = []
    for c in conteineres:
        if not c.get("ativo"):
            continue
        proj = str(c.get("projeto") or "").strip()
        st_res = stack_do_container_fn(dict(c), topo_dicts) if stack_do_container_fn else proj
        if st_res in alvos or proj in alvos:
            dig = str(c.get("digest") or "").strip()
            if dig:
                digests_ativos.append(dig)
    return sorted(set(digests_ativos))


def _montar_linha_fixa(slug: str, sha: str, imagens: Sequence[str]) -> dict[str, Any]:
    linha: dict[str, Any] = {
        "alvo": f"stack:{slug}",
        "revisao": sha.strip().lower(),
    }
    imgs = sorted({str(d).strip() for d in imagens if str(d).strip()})
    if imgs:
        linha["imagens"] = imgs
    return linha


def _extrair_linhas_fixa(ficha: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not isinstance(ficha, Mapping):
        return {}
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return {}
    bruto = ligs.get("fixa")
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
    linhas_fixa: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    dados_atuais = ficha_atual.get("dados") if isinstance(ficha_atual, Mapping) else None
    dados = dict(dados_atuais) if isinstance(dados_atuais, Mapping) else {}
    dados.setdefault("rotulo", "Release da casa")
    ligs_atuais = ficha_atual.get("ligacoes") if isinstance(ficha_atual, Mapping) else None
    ligs = {k: v for k, v in ligs_atuais.items() if k != "fixa"} if isinstance(ligs_atuais, Mapping) else {}
    ligs["fixa"] = [dict(linhas_fixa[k]) for k in sorted(linhas_fixa)]
    return {
        "classe": CLASSE_RELEASE,
        "chave": CHAVE_RELEASE_UNICA,
        "dados": dados,
        "ligacoes": ligs,
    }


def _carregar_pendentes(caminho: Path) -> dict[str, dict[str, Any]]:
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
        atuais[slug] = {
            "repo": repo,
            "sha": sha,
            "motivo": motivo,
            "registrado_em": agora,
        }
    try:
        _salvar_pendentes(caminho, atuais)
    except OSError:
        pass


def _linhas_servidas_no_host(
    topologia: Sequence[Mapping[str, Any]],
    releases_servidas: Mapping[str, Mapping[str, Any]],
    conteineres: Sequence[Mapping[str, Any]],
    imagens_override: Mapping[str, Sequence[str]] | None,
) -> dict[str, dict[str, Any]]:
    linhas: dict[str, dict[str, Any]] = {}
    for st in topologia:
        if not _stack_eh_servida(st):
            continue
        slug = str(st.get("slug") or "").strip()
        repo_st = str(st.get("repo") or "").strip()
        if not slug or not repo_st:
            continue
        rel = releases_servidas.get(repo_st) or releases_servidas.get(repo_st.removeprefix("platafirma-"))
        sha_st = str((rel or {}).get("sha") or "").strip().lower()
        if not sha_st:
            continue
        imgs = _digests_para_stack(slug, st, conteineres, topologia, imagens_override)
        linhas[f"stack:{slug}"] = _montar_linha_fixa(slug, sha_st, imgs)
    return linhas


def _linhas_reconciliacao(
    pendentes: Mapping[str, Mapping[str, Any]],
    stacks_promovidas: set[str],
    por_slug: Mapping[str, Mapping[str, Any]],
    releases_servidas: Mapping[str, Mapping[str, Any]],
    conteineres: Sequence[Mapping[str, Any]],
    topologia: Sequence[Mapping[str, Any]],
    imagens_override: Mapping[str, Sequence[str]] | None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    extras: dict[str, dict[str, Any]] = {}
    reconciliadas: list[str] = []
    for slug, info in sorted(pendentes.items()):
        if slug in stacks_promovidas:
            continue
        st = por_slug.get(slug)
        repo_st = str((st or {}).get("repo") or info.get("repo") or "").strip()
        rel = releases_servidas.get(repo_st) or releases_servidas.get(repo_st.removeprefix("platafirma-"))
        sha_st = str((rel or {}).get("sha") or info.get("sha") or "").strip().lower()
        if not sha_st:
            continue
        imgs = _digests_para_stack(slug, st, conteineres, topologia, imagens_override)
        extras[f"stack:{slug}"] = _montar_linha_fixa(slug, sha_st, imgs)
        reconciliadas.append(slug)
    return extras, reconciliadas


def gravar_release_unica(
    *,
    repo: str,
    sha: str,
    stacks_explicitas: Sequence[str] = (),
    imagens_override: Mapping[str, Sequence[str]] | None = None,
    reconciliar: bool = True,
    prod_raiz: Path | None = None,
    instancia_dir: Path | None = None,
    pendentes_arquivo: Path | None = None,
    cliente: ClienteOlaria | None = None,
    topologia: Sequence[Mapping[str, Any]] | None = None,
    estado_host: tuple[dict[str, dict[str, Any]], list[dict[str, Any]]] | None = None,
    max_tentativas: int = MAX_TENTATIVAS_CONFLITO,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Cria ou atualiza `release:casa` trocando apenas as linhas das stacks promovidas."""
    ambiente = dict(os.environ if env is None else env)
    raiz = prod_raiz or Path((ambiente.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip())
    inst = instancia_dir or Path((ambiente.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip())
    arq_pend = pendentes_arquivo or (inst / "var" / "release" / "release_pendentes.json")

    topo = list(topologia) if topologia is not None else _carregar_stacks_projecao(raiz, ambiente)
    por_slug = {str(s["slug"]): s for s in topo if s.get("slug")}

    if stacks_explicitas:
        stacks_prom = sorted({s.strip() for s in stacks_explicitas if s.strip()})
    else:
        stacks_prom = sorted(
            str(s["slug"])
            for s in topo
            if str(s.get("repo") or "").strip() == repo and _stack_eh_servida(s)
        )

    pendentes = _carregar_pendentes(arq_pend) if reconciliar else {}
    if not stacks_prom and not pendentes:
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

    releases_servidas, conteineres = (
        estado_host if estado_host is not None else _coletar_estado_host(raiz, ambiente)
    )
    linhas_novas: dict[str, dict[str, Any]] = {}
    for slug in stacks_prom:
        imgs = _digests_para_stack(slug, por_slug.get(slug), conteineres, topo, imagens_override)
        linhas_novas[f"stack:{slug}"] = _montar_linha_fixa(slug, sha, imgs)

    linhas_rec, reconciliadas = _linhas_reconciliacao(
        pendentes,
        set(stacks_prom),
        por_slug,
        releases_servidas,
        conteineres,
        topo,
        imagens_override,
    )

    cli = cliente or ClienteOlaria(
        url=(ambiente.get("OLARIA_URL") or OLARIA_URL_PADRAO).strip(),
        chave=_ler_chave_olaria(ambiente, inst),
        sujeito=(ambiente.get("PF_CADEIRA") or ambiente.get("PF_SUJEITO") or "ti").strip(),
    )

    teto = max(1, int(max_tentativas))
    ultimo_motivo = ""
    for tentativa in range(1, teto + 1):
        try:
            ficha_atual, versao = cli.ler_release_casa()
            if ficha_atual is None:
                base = _linhas_servidas_no_host(topo, releases_servidas, conteineres, imagens_override)
                base.update(linhas_rec)
                base.update(linhas_novas)
                ficha_enviar = _montar_ficha_release(None, base)
                ok, codigo, motivo = cli.criar_release_casa(ficha_enviar)
                if ok:
                    _limpar_pendentes_gravados(arq_pend, pendentes, set(stacks_prom) | set(reconciliadas))
                    return {
                        "estado": "concluida",
                        "chave": CHAVE_RELEASE_UNICA,
                        "repo": repo,
                        "revisao": sha,
                        "stacks": stacks_prom,
                        "reconciliadas": reconciliadas,
                        "criada": True,
                        "tentativas": tentativa,
                    }
                if codigo == "ficha-chave-ja-existe":
                    ultimo_motivo = motivo
                    continue
                ultimo_motivo = motivo
                break

            linhas = _extrair_linhas_fixa(ficha_atual)
            linhas.update(linhas_rec)
            linhas.update(linhas_novas)
            ficha_enviar = _montar_ficha_release(ficha_atual, linhas)
            if not versao:
                ultimo_motivo = "leitura de release:casa voltou sem versão"
                break
            ok, codigo, motivo = cli.trocar_release_casa(ficha_enviar, versao)
            if ok:
                _limpar_pendentes_gravados(arq_pend, pendentes, set(stacks_prom) | set(reconciliadas))
                return {
                    "estado": "concluida",
                    "chave": CHAVE_RELEASE_UNICA,
                    "repo": repo,
                    "revisao": sha,
                    "stacks": stacks_prom,
                    "reconciliadas": reconciliadas,
                    "criada": False,
                    "tentativas": tentativa,
                }
            if codigo == "versao-diferente":
                ultimo_motivo = motivo
                continue
            ultimo_motivo = motivo
            break
        except ErroOlaria as exc:
            ultimo_motivo = str(exc)
            break

    _registrar_pendentes_locais(arq_pend, repo, sha, stacks_prom, ultimo_motivo or "conflito persistente")
    return {
        "estado": "linha-pendente",
        "chave": CHAVE_RELEASE_UNICA,
        "repo": repo,
        "revisao": sha,
        "stacks": stacks_prom,
        "reconciliadas": [],
        "criada": False,
        "tentativas": teto,
        "motivo": ultimo_motivo or "conflito de versão esgotou o limite de tentativas",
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
    p.add_argument("--imagens-json", default="", help="Mapa JSON opcional {stack: [digests...]}")
    p.add_argument("--pendentes-arquivo", default="", help="Caminho opcional do registro local de pendências")
    p.add_argument("--sem-reconciliar", action="store_true", help="Não reconcilia pendências anteriores")
    p.add_argument("--max-tentativas", type=int, default=MAX_TENTATIVAS_CONFLITO)
    return p.parse_args(list(argv))


def main(argv: Sequence[str] | None = None) -> int:
    args = _parsear_args(sys.argv[1:] if argv is None else argv)
    stacks = [s.strip() for s in args.stacks.split(",") if s.strip()] if args.stacks else []
    imagens_override: dict[str, list[str]] | None = None
    if args.imagens_json:
        bruto = json.loads(args.imagens_json)
        if isinstance(bruto, Mapping):
            imagens_override = {str(k): list(v) for k, v in bruto.items() if isinstance(v, list)}
    pendentes_arq = Path(args.pendentes_arquivo) if args.pendentes_arquivo else None
    resultado = gravar_release_unica(
        repo=args.repo.strip(),
        sha=args.sha.strip(),
        stacks_explicitas=stacks,
        imagens_override=imagens_override,
        reconciliar=not args.sem_reconciliar,
        pendentes_arquivo=pendentes_arq,
        max_tentativas=args.max_tentativas,
    )
    print(json.dumps(resultado, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
