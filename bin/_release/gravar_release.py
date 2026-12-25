#!/usr/bin/env python3
"""Grava o golden de `release:casa` ao fim da promoção e põe o fichário de acordo com ele.

O golden diz a revisão de cada fonte e as imagens de cada stack. A ficha só aponta as stacks,
e por isso só muda quando uma stack entra na release ou sai dela.
"""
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
from pathlib import Path
from typing import Any

import yaml

_PASTA_ATUAL = str(Path(__file__).resolve().parent)
_PASTA_LIB = str(Path(__file__).resolve().parents[2] / "lib")
for _pasta in (_PASTA_LIB, _PASTA_ATUAL):
    if _pasta not in sys.path:
        sys.path.insert(0, _pasta)

from cliente_io.escritor_borda import gerar_uuidv7
from fichas_de_artefato import (
    ErroFichasDeArtefato,
    acertar_fichas_de_artefato,
)
from fichas_de_imagem import (
    ErroFichasDeImagem,
    acertar_fichas_de_imagem,
)
from fontes_da_stack import revisao_dos_conteineres
from golden_da_release import (
    CHAVE_RELEASE_DA_CASA,
    ErroGoldenDaRelease,
    Linhas,
    trocar_linhas,
)
from imagens_da_stack import (
    EstadoHost,
    Imagem,
    conteineres_da_stack,
    imagens_da_stack,
)

OLARIA_URL_PADRAO = "http://127.0.0.1:8103"
CLASSE_RELEASE = "release"
MAX_TENTATIVAS_CONFLITO = 3
TIMEOUT_OLARIA_S = 15.0
_PRAZO_SONDA_MS = 5000
_HTTP_OK = 200
_TAMANHO_SHA = 40


class ErroOlaria(RuntimeError):
    """Falha ao conversar com a Olaria durante a gravação da release."""


@dataclass(frozen=True)
class Promocao:
    """O que acabou de subir: a revisão de um repositório, por inteiro ou só para as stacks pedidas."""

    repo: str
    sha: str
    # Vazio quando a promoção pediu o repositório inteiro.
    stacks: frozenset[str] = frozenset()
    # Stacks feitas de outro repositório que tiveram contêiner recriado: só as imagens delas mudam.
    recriadas: frozenset[str] = frozenset()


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
        return gerar_uuidv7()

    def ler_release_casa(self) -> tuple[dict[str, Any] | None, str]:
        """Lê `release:casa` e sua versão, ou `(None, '')` quando ainda não existe."""
        status, corpo = self.post(
            "/ler",
            {"classe": CLASSE_RELEASE, "chaves": [CHAVE_RELEASE_DA_CASA], "fichas": True},
        )
        if status == _HTTP_OK:
            versao = str(corpo.get("versao") or "").strip()
            ficha = _extrair_ficha_de_yaml(str(corpo.get("yaml") or ""), CHAVE_RELEASE_DA_CASA)
            if not versao and isinstance(ficha, Mapping):
                versao = str(ficha.get("versao") or "").strip()
            return ficha, versao
        if "ficha-inexistente" in _codigos_erro(corpo):
            return None, ""
        raise ErroOlaria(f"falha ao ler {CHAVE_RELEASE_DA_CASA}: {_resumo_erro(status, corpo)}")

    def gravar_release_casa(self, ficha: Mapping[str, Any], versao: str) -> bool:
        """Cria a ficha (sem `versao`) ou a troca; `False` quando outra gravação chegou antes."""
        corpo: dict[str, Any] = {"yaml": _serializar_ficha_yaml(ficha)}
        rota, conflito = "/criar", "ficha-chave-ja-existe"
        if versao:
            rota, conflito = "/trocar", "versao-diferente"
            corpo |= {"versao": versao, "classe": CLASSE_RELEASE, "chave": CHAVE_RELEASE_DA_CASA}
        status, resposta = self.post(rota, corpo, pedido=self.novo_pedido())
        if status == _HTTP_OK:
            return True
        if conflito in _codigos_erro(resposta):
            return False
        raise ErroOlaria(f"{CHAVE_RELEASE_DA_CASA} recusada: {_resumo_erro(status, resposta)}")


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


def _coletar_estado_host(prod_raiz: Path, env: Mapping[str, str]) -> EstadoHost:
    try:
        from verificador.sondas_host import ConfigSondasHost, SondasHost
    except ImportError:
        return EstadoHost(_ler_releases_fallback(prod_raiz))
    sondas = SondasHost(ConfigSondasHost(release_raiz=prod_raiz, env=dict(env)))
    try:
        releases = sondas.ler_releases_servidas(_PRAZO_SONDA_MS)
    except Exception:  # noqa: BLE001 -- degrada para leitura direta de current no host
        releases = _ler_releases_fallback(prod_raiz)
    try:
        conteineres = sondas.listar_conteineres(_PRAZO_SONDA_MS)
        digest_por_etiqueta = sondas.digest_por_etiqueta(_PRAZO_SONDA_MS)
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
            out[entrada.name] = {"familia": entrada.name, "sha": sha}
    return out


def _via(st: Mapping[str, Any]) -> str:
    reversao = st.get("reversao") if isinstance(st.get("reversao"), Mapping) else {}
    return str(reversao.get("via") or st.get("via_atualizacao") or "").strip().lower()


def _le_a_arvore_do_host(st: Mapping[str, Any]) -> bool:
    """A stack fora de contêiner roda da árvore corrente e muda assim que ela troca."""
    return not st.get("compose") or _via(st) == "unit"


def _sobe_a_mao(st: Mapping[str, Any]) -> bool:
    """A promoção não recria os contêineres da stack: só `ops subir` os põe noutra revisão."""
    return bool(st.get("compose")) and _via(st) == "up"


def stacks_da_promocao(promocao: Promocao, topologia: Sequence[Mapping[str, Any]]) -> list[str]:
    """Stacks cuja linha muda: as feitas do repositório que subiu.

    Quando a promoção pediu stacks, ficam elas e as que leem direto a árvore trocada.
    """
    return sorted(
        str(st["slug"])
        for st in topologia
        if promocao.repo in (st.get("fontes") or ())
        and _via(st) != "teste"
        and not _sobe_a_mao(st)
        and (not promocao.stacks or st["slug"] in promocao.stacks or _le_a_arvore_do_host(st))
    )


def _sha_no_host(repo: str, host: EstadoHost) -> str:
    release = host.releases.get(repo) or host.releases.get(repo.removeprefix("platafirma-")) or {}
    return str(release.get("sha") or "").strip().lower()


def _imagens(
    st: Mapping[str, Any],
    linha: Mapping[str, Any],
    host: EstadoHost,
    topologia: Sequence[Mapping[str, Any]],
    *,
    sem_digest: list[str] | None = None,
) -> list[Imagem]:
    revisao = str((linha.get("fontes") or {}).get(st.get("repo")) or "")
    return imagens_da_stack(st, revisao, host, topologia, sem_digest=sem_digest)


def _linhas_trocadas(
    vigentes: Linhas,
    promocao: Promocao,
    topologia: Sequence[Mapping[str, Any]],
    host: EstadoHost,
) -> Linhas:
    """As linhas vigentes com as da promoção trocadas.

    A linha que falta e a da stack que sobe à mão saem do que o host tem de pé.
    """
    promovidas = set(stacks_da_promocao(promocao, topologia))
    linhas: Linhas = {}
    for st in topologia:
        slug = str(st["slug"])
        vigente = vigentes.get(slug)
        if _via(st) == "teste" or not st.get("fontes"):
            continue
        a_mao = _sobe_a_mao(st)
        if vigente is not None and not a_mao and slug not in promovidas | promocao.recriadas:
            linhas[slug] = vigente
            continue
        conteineres = conteineres_da_stack(st, host, topologia) if a_mao or vigente is None else []
        anteriores = (vigente or {}).get("fontes") or {}
        fontes = {
            repo: revisao_dos_conteineres(conteineres, repo)
            or anteriores.get(repo)
            or _sha_no_host(repo, host)
            for repo in st["fontes"]
        }
        if slug in promovidas:
            fontes[promocao.repo] = promocao.sha.strip().lower()
        linha: dict[str, Any] = {"fontes": {repo: sha for repo, sha in fontes.items() if sha}}
        digests = [img.digest for img in _imagens(st, linha, host, topologia)]
        if digests:
            linha["imagens"] = digests
        linhas[slug] = linha
    return linhas


def _apontar_stacks_na_ficha(cli: ClienteOlaria, linhas: Linhas) -> None:
    """Põe na ficha a ligação `declara` para cada stack do golden, e nada além do alvo."""
    apontadas = [f"stack:{slug}" for slug in sorted(linhas)]
    for _ in range(MAX_TENTATIVAS_CONFLITO):
        ficha, versao = cli.ler_release_casa()
        atual = ficha or {}
        ligacoes = dict(atual.get("ligacoes") or {})
        if ligacoes.get("declara") == apontadas:
            return
        nova = {
            "classe": CLASSE_RELEASE,
            "chave": CHAVE_RELEASE_DA_CASA,
            "dados": {"rotulo": "Release da casa", **(atual.get("dados") or {})},
            "ligacoes": {**ligacoes, "declara": apontadas},
        }
        if cli.gravar_release_casa(nova, versao):
            return
    raise ErroOlaria(f"{CHAVE_RELEASE_DA_CASA} mudou a cada tentativa de gravar")


def _acertar_imagens(
    cli: ClienteOlaria,
    linhas: Linhas,
    topologia: Sequence[Mapping[str, Any]],
    host: EstadoHost,
) -> dict[str, Any]:
    # Sem resposta do Docker a lista de imagens vem vazia, e acertar por ela apagaria as fichas.
    if not host.conteineres:
        return asdict(acertar_fichas_de_imagem(cli, {}))
    faltando: list[str] = []
    no_ar = {
        f"stack:{st['slug']}": _imagens(st, linhas[st["slug"]], host, topologia, sem_digest=faltando)
        for st in topologia
        if st["slug"] in linhas
    }
    return asdict(acertar_fichas_de_imagem(cli, no_ar, sem_digest_previos=faltando))


def _acertar_artefatos(cli: ClienteOlaria, prod_raiz: Path) -> dict[str, Any]:
    return asdict(acertar_fichas_de_artefato(cli, prod_raiz))


def gravar_release(promocao: Promocao, env: Mapping[str, str]) -> dict[str, Any]:
    """Grava as linhas da promoção no golden e acerta no fichário a release, as imagens e os artefatos.

    Devolve `estado` `concluida`, ou `linha-pendente` com o `motivo` quando o golden ou a ficha
    não se gravou. A ficha se refaz inteira do golden, e por isso a promoção seguinte completa.
    """
    raiz = Path((env.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip())
    instancia = Path((env.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip())
    topologia = carregar_stacks_projecao(raiz, env)
    host = _coletar_estado_host(raiz, env)
    resultado: dict[str, Any] = {
        "estado": "concluida",
        "chave": CHAVE_RELEASE_DA_CASA,
        "repo": promocao.repo,
        "revisao": promocao.sha,
        "stacks": stacks_da_promocao(promocao, topologia),
    }
    if not topologia:
        return {**resultado, "estado": "linha-pendente", "motivo": "projeção de stacks ilegível"}
    cli = ClienteOlaria(
        url=(env.get("OLARIA_URL") or OLARIA_URL_PADRAO).strip(),
        chave=ler_chave_olaria(env, instancia),
        sujeito=(env.get("PF_CADEIRA") or env.get("PF_SUJEITO") or "ti").strip(),
    )
    try:
        linhas = trocar_linhas(
            lambda vigentes: _linhas_trocadas(vigentes, promocao, topologia, host), raiz=raiz
        )
        _apontar_stacks_na_ficha(cli, linhas)
    except (ErroGoldenDaRelease, ErroOlaria) as exc:
        return {**resultado, "estado": "linha-pendente", "motivo": str(exc)}
    try:
        resultado["imagens"] = _acertar_imagens(cli, linhas, topologia, host)
    except (ErroOlaria, ErroFichasDeImagem) as exc:
        print(f"{exc}; a próxima promoção completa", file=sys.stderr)
    try:
        resultado["artefatos"] = _acertar_artefatos(cli, raiz)
    except (ErroOlaria, ErroFichasDeArtefato) as exc:
        print(f"{exc}; a próxima promoção completa", file=sys.stderr)
    return resultado


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da promoção: imprime em JSON o resultado da gravação."""
    parser = argparse.ArgumentParser(description="Grava o golden e a ficha de release:casa.")
    parser.add_argument("--repo", required=True, help="Repositório promovido (ex.: platafirma-harness)")
    parser.add_argument("--sha", required=True, help="Revisão promovida")
    parser.add_argument(
        "--stacks",
        default="",
        help="Stacks pedidas, separadas por vírgula; vazio quando subiu o repositório inteiro",
    )
    parser.add_argument(
        "--reconstruidas",
        default="",
        help="Stacks de outros repositórios recriadas nesta promoção, separadas por vírgula",
    )
    args = parser.parse_args(argv)
    promocao = Promocao(
        repo=args.repo.strip(),
        sha=args.sha.strip(),
        stacks=frozenset(s.strip() for s in args.stacks.split(",") if s.strip()),
        recriadas=frozenset(s.strip() for s in args.reconstruidas.split(",") if s.strip()),
    )
    print(json.dumps(gravar_release(promocao, os.environ), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
