"""coleta_visual — coleta nos dois planos para a conferência visual de telas (card #5200).

Plano `producao` (`gabarito:conferir-telas-producao`):
- localiza os contêineres ativos pelos rótulos `com.docker.compose.project` e
  `com.docker.compose.service` (com fallback por nome), extrai os ativos empacotados via
  HTTP GET somente leitura em `/containers/<id>/archive` sob `ExitStack` e registra o
  digest imutável `sha256:...` da imagem em serviço;
- para exemplos `pf-*`, `layout` e `index` em `tela:hub`, monta o HTML e os arquivos
  auxiliares da árvore imutável da release de `platafirma-ui` ao lado do pacote extraído
  do contêiner `taipa` (mantendo a regra 4696.r8 intacta).

Plano `construcao` (`gabarito:conferir-telas-bancada`):
- resolve `<bancada>/wt/<repo>/<card>`, usa a Taipa de `dist/` ou, sem ela, compila a da
  bancada numa pasta temporária, exige os artefatos compilados (`pf-ui.css`, `pf-ui.js`,
  `versao.txt` e o pacote da tela) e calcula o hash da compilação.

Em ambos os planos, valida a carga do servidor das telas quando aplicável e sonda em modo
somente leitura os verbos ou API do estado cheio quando `cheio` está no recorte, falhando
sempre na saída `3` antes do julgamento quando faltar artefato ou dependência.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

from cliente_io.leitor import sanitizar_recebido
from cliente_io.recusa import Recusa

from .sondas_host import ConfigSondasHost, SondasHost, derivar_docker_socket
from .tipos import (
    PRAZO_PADRAO_S,
    REGUA_CONFERIR_TELAS_PRODUCAO,
    TELAS_VISUAIS_COBERTAS,
    AlvoVerificado,
    PacoteVisualColhido,
    PedidoVerificacao,
    PlanoVerificacao,
    RecorteVisual,
)

_REGRA_COLETA_VISUAL = "ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?"
_ATIVOS_TAIPA_OBRIGATORIOS = ("pf-ui.css", "pf-ui.js", "versao.txt")
_TELAS_SERVIDOR = frozenset({"tela:hub", "tela:lousa", "tela:fichario", "tela:figuras"})
_VERBOS_PADRAO_VISTA: Mapping[str, tuple[str, ...]] = {
    "hub": ("ops", "tarefas"),
    "lousa": ("expediente", "busca"),
    "fichario": ("busca", "tarefas"),
    "figuras": ("busca",),
}
_VERBOS_LEITOR = frozenset({"busca", "expediente", "ops"})
_EXTENSOES_AUXILIARES_EXEMPLO = frozenset({".html", ".css", ".js", ".mjs", ".svg", ".json"})
_ARQUIVOS_TAIPA_RESERVADOS = frozenset({"pf-ui.css", "pf-ui.js", "versao.txt"})
_CANDIDATOS_BUNDLE_RASTREADOR = ("dist-tela", "app/rastreador/dist", "dist/rastreador")
_CANDIDATOS_SITE_CASA = ("casa-site/site", "site", "dist-site", "dist")
_REGRA_SUJEITO_VISUAL = "politica:0004 · 2026.5180.r3"


def exigir_sujeito_visual(
    env: Mapping[str, str] | None = None,
    *,
    recebido: str = "",
) -> str:
    """Exige sujeito humano autenticado em `PF_SUJEITO` ou `PLATAFIRMA_SUJEITO` (saída 4)."""
    fonte = os.environ if env is None else env
    for var in ("PF_SUJEITO", "PLATAFIRMA_SUJEITO"):
        val = (fonte.get(var) or "").strip()
        if val and val.lower() != "anonimo":
            return val
    raise Recusa(
        saida=4,
        codigo="acesso-negado",
        onde="sujeito",
        recebido=sanitizar_recebido(recebido),
        regra=_REGRA_SUJEITO_VISUAL,
        cura=(
            "conferência visual de telas exige sujeito humano autenticado em PF_SUJEITO "
            "(ou PLATAFIRMA_SUJEITO); nunca aceita valor vazio, anonimo, PF_CADEIRA ou USER"
        ),
    )


def _recusa_coleta(
    recebido: str,
    cura: str,
    *,
    saida: int = 3,
    codigo: str = "dependencia-sem-resposta",
    onde: str = "coleta-visual",
    proximo: str = "",
) -> Recusa:
    return Recusa(
        saida=saida,
        codigo=codigo,
        onde=onde,
        recebido=sanitizar_recebido(recebido),
        regra=_REGRA_COLETA_VISUAL,
        cura=cura,
        proximo=proximo,
    )


def _prazo_restante_ms(deadline: float, recebido: str) -> int:
    restante = deadline - time.monotonic()
    if restante <= 0:
        raise _recusa_coleta(
            recebido,
            "o prazo monotônico esgotou durante a coleta visual",
            saida=5,
            codigo="tempo-esgotado",
        )
    return max(500, int(restante * 1000))


def _resolver_release_raiz(release_raiz: Path | None, env: Mapping[str, str]) -> Path:
    if release_raiz is not None:
        return Path(release_raiz)
    bruto = (
        env.get("PF_RELEASE_RAIZ") or env.get("PLATAFIRMA_RELEASE_RAIZ") or "/opt/platafirma"
    ).strip()
    return Path(bruto or "/opt/platafirma")


def _resolver_bancada_raiz(bancada_raiz: Path | None, env: Mapping[str, str]) -> Path | None:
    if bancada_raiz is not None:
        p = Path(bancada_raiz)
        return p if p.is_dir() else None
    env_b = (env.get("PLATAFIRMA_BANCADA") or "").strip()
    if env_b:
        p = Path(env_b)
        if p.is_dir():
            return p
    cfg = Path(
        env.get("PLATAFIRMA_ARQUIVO_BANCADA")
        or (Path.home() / ".config" / "platafirma" / "bancada")
    )
    try:
        linhas = cfg.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if linhas and linhas[0].strip():
        p = Path(linhas[0].strip())
        if p.is_dir():
            return p
    return None


def _digest_curto(digest: str) -> str:
    return digest.removeprefix("sha256:")[:12]


def _head_git_curto(pasta: Path) -> str:
    if not (pasta / ".git").exists():
        return "sem-git"
    try:
        proc = subprocess.run(
            ["git", "-C", str(pasta), "rev-parse", "--short=12", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "sem-git"
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else "sem-git"


def _hash_arquivos(caminhos: Sequence[Path]) -> str:
    h = hashlib.sha256()
    for arq in sorted(caminhos, key=lambda p: str(p)):
        if not arq.is_file():
            continue
        h.update(arq.name.encode("utf-8"))
        h.update(b"\x00")
        h.update(arq.read_bytes())
        h.update(b"\x00")
    return h.hexdigest()[:12]


def _exigir_ativos_taipa(dir_taipa: Path, origem: str) -> None:
    faltando = [nome for nome in _ATIVOS_TAIPA_OBRIGATORIOS if not (dir_taipa / nome).is_file()]
    if faltando:
        raise _recusa_coleta(
            origem,
            f"pacote da Taipa incompleto em {origem}: faltam {', '.join(faltando)}",
        )


def _localizar_conteiner_ativo(
    conteineres: Sequence[Mapping[str, Any]],
    *,
    projeto: str,
    servico: str,
    fallback_nome: str,
) -> Mapping[str, Any]:
    for item in conteineres:
        if (
            item.get("ativo")
            and item.get("projeto") == projeto
            and item.get("servico_compose") == servico
        ):
            return item
    for item in conteineres:
        if item.get("ativo") and item.get("nome") == fallback_nome:
            return item
    raise _recusa_coleta(
        f"{projeto}/{servico}",
        (
            f"contêiner ativo '{projeto}/{servico}' (fallback '{fallback_nome}') "
            "não encontrado no Docker rootless"
        ),
    )


def _exigir_digest_conteiner(conteiner: Mapping[str, Any], rotulo: str) -> str:
    digest = str(conteiner.get("digest") or conteiner.get("imagem_id") or "").strip().lower()
    if not digest or not digest.startswith("sha256:"):
        raise _recusa_coleta(
            rotulo,
            f"contêiner '{rotulo}' em serviço sem digest imutável sha256 da imagem",
        )
    return digest


def _montar_diretorio_exemplo(
    dir_origem_exemplo: Path,
    dir_taipa: Path,
    destino: Path,
    exemplos: Sequence[str],
) -> dict[str, Path]:
    if not dir_origem_exemplo.is_dir():
        raise _recusa_coleta(
            str(dir_origem_exemplo),
            f"diretório de exemplos ausente em {dir_origem_exemplo}",
        )
    faltando = [ex for ex in exemplos if not (dir_origem_exemplo / f"{ex}.html").is_file()]
    if faltando:
        raise _recusa_coleta(
            ",".join(faltando),
            f"arquivo(s) de exemplo ausente(s) em {dir_origem_exemplo}: {', '.join(f'{x}.html' for x in faltando)}",
        )

    destino.mkdir(parents=True, exist_ok=True)
    for item in sorted(dir_origem_exemplo.iterdir()):
        if not item.is_file():
            continue
        if item.name in _ARQUIVOS_TAIPA_RESERVADOS:
            continue
        if item.suffix.lower() in _EXTENSOES_AUXILIARES_EXEMPLO:
            shutil.copy2(item, destino / item.name)

    dir_taipa_sub = destino / "taipa"
    dir_taipa_sub.mkdir(parents=True, exist_ok=True)
    for item in sorted(dir_taipa.iterdir()):
        alvo_raiz = destino / item.name
        alvo_sub = dir_taipa_sub / item.name
        if item.is_file():
            shutil.copy2(item, alvo_raiz)
            shutil.copy2(item, alvo_sub)
        elif item.is_dir():
            if alvo_raiz.exists():
                shutil.rmtree(alvo_raiz)
            shutil.copytree(item, alvo_raiz)
            if alvo_sub.exists():
                shutil.rmtree(alvo_sub)
            shutil.copytree(item, alvo_sub)

    return {ex: destino / f"{ex}.html" for ex in exemplos}


def _validar_arquivo_python_ast(caminho: Path, *, exigir_funcao: str | None = None) -> None:
    if not caminho.is_file():
        raise _recusa_coleta(
            str(caminho),
            f"módulo obrigatório do servidor das telas ausente: {caminho.name}",
        )
    try:
        fonte = caminho.read_text(encoding="utf-8")
        arvore = ast.parse(fonte, filename=str(caminho))
        compile(arvore, str(caminho), "exec")
    except (OSError, SyntaxError, ValueError) as exc:
        raise _recusa_coleta(
            str(caminho),
            f"falha ao compilar módulo do servidor das telas ({caminho.name}): {exc}",
        ) from exc
    if exigir_funcao:
        tem_fn = any(
            isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef)) and no.name == exigir_funcao
            for no in arvore.body
        )
        if not tem_fn:
            raise _recusa_coleta(
                str(caminho),
                f"módulo do servidor das telas ({caminho.name}) não declara '{exigir_funcao}'",
            )


@contextmanager
def pasta_importavel(pasta: Path) -> Iterator[None]:
    """Deixa a pasta do servidor das telas importável durante a carga, como `/app` no contêiner.

    O módulo vizinho de `app.py` sai de `sys.modules` no fim: cada colheita extrai outra pasta,
    e o que ficasse ali faria a próxima conferir o módulo da anterior.
    """
    raiz = str(pasta)
    antes = set(sys.modules)
    sys.path.insert(0, raiz)
    try:
        yield
    finally:
        if raiz in sys.path:
            sys.path.remove(raiz)
        for nome in set(sys.modules) - antes:
            modulo = sys.modules.get(nome)
            arquivo = getattr(modulo, "__file__", None)
            if arquivo and Path(arquivo).parent == pasta:
                sys.modules.pop(nome, None)


def _validar_carga_servidor_telas(
    dir_servidor: Path,
    *,
    alvo_chave: str,
    env: Mapping[str, str],
) -> str:
    arq_app = dir_servidor / "app.py"
    _validar_arquivo_python_ast(arq_app, exigir_funcao="criar_app")
    slug = alvo_chave.split(":", 1)[-1]
    if slug in ("lousa", "fichario", "figuras"):
        pasta_app = dir_servidor / "app" / slug
        if not pasta_app.is_dir():
            pasta_app = dir_servidor.parent.parent / "app" / slug
        _validar_arquivo_python_ast(pasta_app / "rotas.py")

    forcar_asgi = (env.get("PF_VERIFICADOR_CARREGAR_ASGI") or "").strip().lower() in {
        "1",
        "true",
        "sim",
    }
    tem_starlette = importlib.util.find_spec("starlette") is not None
    if not tem_starlette and not forcar_asgi:
        return "ast-verificado-sem-starlette"

    nome_mod = f"_pf_servidor_telas_{hashlib.sha256(str(arq_app).encode()).hexdigest()[:10]}"
    spec = importlib.util.spec_from_file_location(nome_mod, str(arq_app))
    if spec is None or spec.loader is None:
        raise _recusa_coleta(str(arq_app), "não foi possível preparar a carga de servidor-das-telas/app.py")
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[nome_mod] = modulo
    try:
        with pasta_importavel(dir_servidor):
            spec.loader.exec_module(modulo)
    except Exception as exc:  # noqa: BLE001 -- falha de import/carga do app vira coleta na saída 3
        sys.modules.pop(nome_mod, None)
        raise _recusa_coleta(
            str(arq_app),
            f"falha ao carregar servidor-das-telas/app.py: {type(exc).__name__}: {exc}",
        ) from exc
    if not callable(getattr(modulo, "criar_app", None)):
        raise _recusa_coleta(
            str(arq_app),
            "servidor-das-telas/app.py carregado sem função 'criar_app'",
        )
    return "importado"


def _verbos_leitura_vista(
    vista: str,
    *,
    release_raiz: Path,
    env: Mapping[str, str],
) -> tuple[str, ...]:
    override = (env.get("PF_PROJECOES_DIR") or "").strip()
    proj_dir = Path(override) if override else (release_raiz / "projecoes")
    arq = proj_dir / "current" / "vistas-canal.json"
    if not arq.is_file():
        return _VERBOS_PADRAO_VISTA.get(vista, ())
    try:
        dados = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _recusa_coleta(
            str(arq),
            f"projeção vistas-canal.json ilegível para sondar o estado cheio: {exc}",
        ) from exc
    vistas = dados.get("vistas") if isinstance(dados, Mapping) else None
    def_vista = vistas.get(vista) if isinstance(vistas, Mapping) else None
    atos = def_vista.get("atos") if isinstance(def_vista, Mapping) else None
    if not isinstance(atos, list):
        return _VERBOS_PADRAO_VISTA.get(vista, ())
    verbos: list[str] = []
    for item in atos:
        if not isinstance(item, Mapping) or item.get("escrita"):
            continue
        verbo = str(item.get("verbo") or "").strip().lower()
        if verbo and verbo not in verbos:
            verbos.append(verbo)
    return tuple(verbos) or _VERBOS_PADRAO_VISTA.get(vista, ())


def _resolver_binario_verbo(verbo: str, *, release_raiz: Path, env: Mapping[str, str]) -> Path | None:
    candidatos: list[Path] = []
    harness_dir = (env.get("PF_HARNESS_DIR") or "").strip()
    if harness_dir:
        candidatos.append(Path(harness_dir) / "bin" / verbo)
    candidatos.append(Path(__file__).resolve().parents[2] / "bin" / verbo)
    candidatos.append(release_raiz / "platafirma-harness" / "current" / "bin" / verbo)
    for cand in candidatos:
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
    return None


def _sondar_rastreador_cheio(sondas: SondasHost, deadline: float, alvo_chave: str) -> dict[str, Any]:
    prazo_ms = _prazo_restante_ms(deadline, alvo_chave)
    rotas = sondas.sondar_rotas_rastreador(("/health",), prazo_ms=prazo_ms)
    saude = rotas[0] if rotas else {"disponivel": False, "status": None, "erro": "sem resposta"}
    if not saude.get("disponivel") or saude.get("status") != 200 or not saude.get("json_valido"):
        detalhe = saude.get("erro") or f"HTTP {saude.get('status')}"
        raise _recusa_coleta(
            alvo_chave,
            f"API do rastreador indisponível para o estado cheio de {alvo_chave}: {detalhe}",
        )
    return {"rastreador_health": {"ok": True, "status": saude.get("status")}}


def _sondar_estado_cheio(
    alvo_chave: str,
    recorte: RecorteVisual | None,
    *,
    sondas: SondasHost,
    release_raiz: Path,
    env: Mapping[str, str],
    deadline: float,
) -> dict[str, Any]:
    if recorte is None or "cheio" not in recorte.estados:
        return {}
    if alvo_chave == "tela:casa" or (alvo_chave == "tela:hub" and recorte.exemplos):
        return {"modo": "estatico"}
    if alvo_chave == "tela:rastreador":
        return _sondar_rastreador_cheio(sondas, deadline, alvo_chave)

    vista = alvo_chave.split(":", 1)[-1]
    verbos = _verbos_leitura_vista(vista, release_raiz=release_raiz, env=env)
    ausentes = [
        v for v in verbos if _resolver_binario_verbo(v, release_raiz=release_raiz, env=env) is None
    ]
    if ausentes:
        raise _recusa_coleta(
            ",".join(ausentes),
            f"verbo(s) obrigatório(s) para o estado cheio de {alvo_chave} ausente(s): {', '.join(ausentes)}",
        )
    resumo: dict[str, Any] = {"vista": vista, "verbos": list(verbos)}
    if any(v in _VERBOS_LEITOR for v in verbos):
        prazo_ms = _prazo_restante_ms(deadline, alvo_chave)
        daemons = sondas.sondar_daemons_leitor_escritor(("leitor",), prazo_ms=prazo_ms)
        leitor = daemons.get("leitor") or {}
        if not leitor.get("ok"):
            erro = leitor.get("erro") or "daemon leitor indisponível"
            raise _recusa_coleta(
                "leitor.service",
                f"verbo de leitura fora do ar para o estado cheio de {alvo_chave}: {erro}",
            )
        resumo["leitor_ok"] = True
    if "tarefas" in verbos:
        resumo.update(_sondar_rastreador_cheio(sondas, deadline, alvo_chave))
    return resumo


def _colher_taipa_producao(
    sondas: SondasHost,
    conteineres: Sequence[Mapping[str, Any]],
    tmp_dir: Path,
    deadline: float,
) -> tuple[Path, Path, str]:
    cont_taipa = _localizar_conteiner_ativo(
        conteineres, projeto="taipa", servico="taipa", fallback_nome="taipa"
    )
    digest_taipa = _exigir_digest_conteiner(cont_taipa, "taipa/taipa")
    id_taipa = str(cont_taipa.get("id") or cont_taipa.get("nome") or "taipa")
    dir_taipa = sondas.extrair_arquivo_conteiner(
        id_taipa,
        "/usr/share/nginx/html/taipa",
        tmp_dir / "taipa",
        _prazo_restante_ms(deadline, "taipa:/usr/share/nginx/html/taipa"),
    )
    _exigir_ativos_taipa(dir_taipa, "conteiner:taipa")
    arq_cab = sondas.extrair_arquivo_conteiner(
        id_taipa,
        "/etc/nginx/pf/cabecalhos.conf",
        tmp_dir / "cabecalhos",
        _prazo_restante_ms(deadline, "taipa:/etc/nginx/pf/cabecalhos.conf"),
    )
    if not arq_cab.is_file():
        raise _recusa_coleta(
            "taipa:/etc/nginx/pf/cabecalhos.conf",
            "arquivo cabecalhos.conf ausente na imagem do contêiner taipa",
        )
    return dir_taipa, arq_cab, digest_taipa


def _colher_producao(
    pedido: PedidoVerificacao,
    alvo: AlvoVerificado,
    *,
    sondas: SondasHost,
    pilha: ExitStack,
    release_raiz: Path,
    env: Mapping[str, str],
    deadline: float,
    sujeito: str = "",
) -> PacoteVisualColhido:
    tmp_dir = Path(pilha.enter_context(tempfile.TemporaryDirectory(prefix="pf-visual-prod-")))
    conteineres = sondas.listar_conteineres(_prazo_restante_ms(deadline, alvo.chave))
    dir_taipa, arq_cab, digest_taipa = _colher_taipa_producao(sondas, conteineres, tmp_dir, deadline)
    digests: dict[str, str] = {"taipa": digest_taipa}
    recorte = pedido.recorte or alvo.recorte
    sondas_cheio = _sondar_estado_cheio(
        alvo.chave,
        recorte,
        sondas=sondas,
        release_raiz=release_raiz,
        env=env,
        deadline=deadline,
    )

    if alvo.chave == "tela:hub" and recorte is not None and recorte.exemplos:
        ui_current = release_raiz / "platafirma-ui" / "current"
        sha_ui = ui_current.resolve().name if ui_current.exists() else ""
        dir_exemplo = tmp_dir / "exemplo-montado"
        exemplos_html = _montar_diretorio_exemplo(
            ui_current / "exemplo",
            dir_taipa,
            dir_exemplo,
            recorte.exemplos,
        )
        retrato_base = (
            f"{digest_taipa}+ui:{sha_ui[:12]}"
            if sha_ui and sha_ui != "current"
            else digest_taipa
        )
        return PacoteVisualColhido(
            plano="producao",
            alvo=alvo.chave,
            retrato_base=retrato_base,
            dir_taipa=dir_taipa,
            cabecalhos_conf=arq_cab,
            dir_exemplo=dir_exemplo,
            exemplos_html=exemplos_html,
            digests=digests,
            origem="conteiner:taipa+release:platafirma-ui",
            sujeito=sujeito,
            sondas_estado_cheio=sondas_cheio,
        )

    if alvo.chave in _TELAS_SERVIDOR:
        cont_srv = _localizar_conteiner_ativo(
            conteineres,
            projeto="taipa",
            servico="servidor-das-telas",
            fallback_nome="taipa-servidor-das-telas",
        )
        digest_srv = _exigir_digest_conteiner(cont_srv, "taipa/servidor-das-telas")
        digests["servidor-das-telas"] = digest_srv
        id_srv = str(cont_srv.get("id") or cont_srv.get("nome") or "taipa-servidor-das-telas")
        dir_srv = sondas.extrair_arquivo_conteiner(
            id_srv,
            "/app",
            tmp_dir / "servidor-das-telas",
            _prazo_restante_ms(deadline, "taipa-servidor-das-telas:/app"),
        )
        estado_app = _validar_carga_servidor_telas(dir_srv, alvo_chave=alvo.chave, env=env)
        arq_hub: Path | None = None
        if alvo.chave == "tela:hub":
            cand_hub = release_raiz / "platafirma-ui" / "current" / "registro" / "telas" / "hub.html"
            if not cand_hub.is_file():
                raise _recusa_coleta(
                    str(cand_hub),
                    f"documento de contrato de tela:hub ausente em {cand_hub}",
                )
            arq_hub = cand_hub
        sondas_cheio = {**sondas_cheio, "servidor_das_telas": estado_app}
        return PacoteVisualColhido(
            plano="producao",
            alvo=alvo.chave,
            retrato_base=f"{digest_srv}+taipa:{_digest_curto(digest_taipa)}",
            dir_taipa=dir_taipa,
            cabecalhos_conf=arq_cab,
            dir_servidor_telas=dir_srv,
            arq_hub_html=arq_hub,
            digests=digests,
            origem="conteiner:taipa-servidor-das-telas",
            sujeito=sujeito,
            sondas_estado_cheio=sondas_cheio,
        )

    if alvo.chave == "tela:rastreador":
        cont_rast = _localizar_conteiner_ativo(
            conteineres,
            projeto="rastreador-tela",
            servico="rastreador-tela",
            fallback_nome="rastreador-tela",
        )
        digest_rast = _exigir_digest_conteiner(cont_rast, "rastreador-tela/rastreador-tela")
        digests["rastreador-tela"] = digest_rast
        id_rast = str(cont_rast.get("id") or cont_rast.get("nome") or "rastreador-tela")
        dir_tela = sondas.extrair_arquivo_conteiner(
            id_rast,
            "/usr/share/nginx/html",
            tmp_dir / "rastreador-tela",
            _prazo_restante_ms(deadline, "rastreador-tela:/usr/share/nginx/html"),
        )
        if not any(dir_tela.glob("*.html")):
            raise _recusa_coleta(
                "rastreador-tela:/usr/share/nginx/html",
                "nenhum arquivo HTML encontrado na imagem de rastreador-tela",
            )
        return PacoteVisualColhido(
            plano="producao",
            alvo=alvo.chave,
            retrato_base=f"{digest_rast}+taipa:{_digest_curto(digest_taipa)}",
            dir_taipa=dir_taipa,
            cabecalhos_conf=arq_cab,
            dir_tela=dir_tela,
            digests=digests,
            origem="conteiner:rastreador-tela",
            sujeito=sujeito,
            sondas_estado_cheio=sondas_cheio,
        )

    cont_casa = _localizar_conteiner_ativo(
        conteineres,
        projeto="casa-site",
        servico="site-casa",
        fallback_nome="casa-site-site-casa-1",
    )
    digest_casa = _exigir_digest_conteiner(cont_casa, "casa-site/site-casa")
    digests["site-casa"] = digest_casa
    id_casa = str(cont_casa.get("id") or cont_casa.get("nome") or "casa-site-site-casa-1")
    dir_site = sondas.extrair_arquivo_conteiner(
        id_casa,
        "/usr/share/nginx/html",
        tmp_dir / "casa-site",
        _prazo_restante_ms(deadline, "casa-site:/usr/share/nginx/html"),
    )
    if not (dir_site / "index.html").is_file():
        raise _recusa_coleta(
            "casa-site:/usr/share/nginx/html",
            "index.html ausente na imagem do site da casa (casa-site/site-casa)",
        )
    return PacoteVisualColhido(
        plano="producao",
        alvo=alvo.chave,
        retrato_base=f"{digest_casa}+taipa:{_digest_curto(digest_taipa)}",
        dir_taipa=dir_taipa,
        cabecalhos_conf=arq_cab,
        dir_tela=dir_site,
        digests=digests,
        origem="conteiner:casa-site-site-casa",
        sujeito=sujeito,
        sondas_estado_cheio=sondas_cheio,
    )


def _achar_dir_compilado(raiz: Path, candidatos: Sequence[str], *, exige_index: bool) -> Path | None:
    for rel in candidatos:
        pasta = raiz / rel
        if not pasta.is_dir():
            continue
        if exige_index and (pasta / "index.html").is_file():
            return pasta
        if not exige_index and any(pasta.glob("*.html")):
            return pasta
    return None


def _colher_bancada_casa(
    *,
    card: str,
    bancada_base: Path,
    sondas: SondasHost,
    pilha: ExitStack,
    deadline: float,
    sujeito: str = "",
) -> PacoteVisualColhido:
    wt_casa = bancada_base / "wt" / "platafirma-conhecimento" / card
    if not wt_casa.is_dir():
        raise _recusa_coleta(
            f"platafirma-conhecimento/{card}",
            f"bancada do card '{card}' ausente em {wt_casa}",
        )
    dir_site = _achar_dir_compilado(wt_casa, _CANDIDATOS_SITE_CASA, exige_index=True)
    if dir_site is None:
        raise _recusa_coleta(
            f"platafirma-conhecimento/{card}",
            f"bancada do card '{card}' sem site da casa compilado (esperado index.html em casa-site/site ou dist)",
        )
    wt_ui = bancada_base / "wt" / "platafirma-ui" / card
    dir_taipa_ui = wt_ui / "dist"
    cab_conf: Path | None = None
    digests: dict[str, str] = {}
    if dir_taipa_ui.is_dir():
        _exigir_ativos_taipa(dir_taipa_ui, f"bancada:platafirma-ui/{card}/dist")
        dir_taipa = dir_taipa_ui
        cand_cab = wt_ui / "cabecalhos.conf"
        cab_conf = cand_cab if cand_cab.is_file() else None
    else:
        tmp_dir = Path(pilha.enter_context(tempfile.TemporaryDirectory(prefix="pf-visual-bc-")))
        conteineres = sondas.listar_conteineres(_prazo_restante_ms(deadline, "tela:casa"))
        dir_taipa, cab_conf, digest_taipa = _colher_taipa_producao(sondas, conteineres, tmp_dir, deadline)
        digests["taipa"] = digest_taipa
    sha = _head_git_curto(wt_casa)
    h_comp = _hash_arquivos([dir_site / "index.html", *(dir_taipa / n for n in _ATIVOS_TAIPA_OBRIGATORIOS)])
    return PacoteVisualColhido(
        plano="construcao",
        alvo="tela:casa",
        retrato_base=f"bancada:{card}@{sha}-{h_comp}",
        dir_taipa=dir_taipa,
        cabecalhos_conf=cab_conf,
        dir_tela=dir_site,
        digests=digests,
        origem=f"bancada:platafirma-conhecimento/{card}",
        card=card,
        sujeito=sujeito,
        raiz_bancada=wt_casa,
        sondas_estado_cheio={"modo": "estatico"},
    )


def _obter_taipa_bancada(
    wt_ui: Path,
    card: str,
    *,
    pilha: ExitStack,
    env: Mapping[str, str],
    deadline: float,
) -> Path:
    """Devolve a Taipa de `dist/` ou, sem ela, compila a da bancada numa pasta temporária.

    Não escreve na bancada. Usa o Dockerfile da biblioteca, que não roda o contrato nem a régua de front: a conferência
    visual abre a tela também com o ajuste pela metade. O que não mudou sai do cache do Docker.
    """
    compilada = wt_ui / "dist"
    if compilada.is_dir():
        return compilada
    recebido = f"platafirma-ui/{card}"
    destino = Path(pilha.enter_context(tempfile.TemporaryDirectory(prefix="pf-visual-taipa-")))
    prazo_s = _prazo_restante_ms(deadline, recebido) / 1000.0
    try:
        proc = subprocess.run(
            ["docker", "build", "--progress=plain", f"--output=type=local,dest={destino}", str(wt_ui)],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=prazo_s,
            check=False,
            env={**os.environ, "DOCKER_HOST": f"unix://{derivar_docker_socket(env)}"},
        )
    except subprocess.TimeoutExpired as exc:
        raise _recusa_coleta(
            recebido,
            f"a compilação da Taipa da bancada '{card}' passou do prazo de {prazo_s:.0f} s; repita a mesma chamada",
            saida=5,
            codigo="tempo-esgotado",
        ) from exc
    except OSError as exc:
        raise _recusa_coleta(
            recebido, f"não foi possível chamar o Docker para compilar a Taipa da bancada '{card}': {exc}"
        ) from exc
    if proc.returncode != 0:
        fim = "\n".join(proc.stderr.strip().splitlines()[-15:])
        raise _recusa_coleta(
            recebido,
            f"a Taipa da bancada '{card}' não compila; corrija na bancada e repita a chamada. Fim da saída:\n{fim}",
        )
    dir_taipa = destino / "usr" / "share" / "nginx" / "html"
    # As páginas de exemplo saem do build citando os ativos pelo nome com hash; a conferência usa as
    # da fonte, que citam `pf-ui.css` e `pf-ui.js` como o serviço no ar.
    for pagina in dir_taipa.glob("*.html"):
        pagina.unlink()
    return dir_taipa


def _montar_servidor_telas_bancada(wt_ui: Path, dir_taipa: Path, destino: Path) -> Path:
    """Monta o servidor das telas da bancada como a imagem dele: módulos, telas e envelope de diagramas.

    A carga do servidor grava bytecode ao lado do módulo; na pasta temporária, a bancada fica limpa.
    """
    (destino / "ativos").mkdir(parents=True)
    for modulo in (wt_ui / "taipa" / "servidor-das-telas").glob("*.py"):
        shutil.copy2(modulo, destino / modulo.name)
    if (wt_ui / "app").is_dir():
        shutil.copytree(wt_ui / "app", destino / "app", ignore=shutil.ignore_patterns("__pycache__"))
    envelope = dir_taipa / "pf-ui.diagrama.json"
    if envelope.is_file():
        shutil.copy2(envelope, destino / "ativos" / "envelope-diagrama.json")
    return destino


def _colher_bancada(
    pedido: PedidoVerificacao,
    alvo: AlvoVerificado,
    *,
    sondas: SondasHost,
    pilha: ExitStack,
    release_raiz: Path,
    bancada_raiz: Path | None,
    env: Mapping[str, str],
    deadline: float,
    sujeito: str = "",
) -> PacoteVisualColhido:
    card = (pedido.card or alvo.card or "").strip()
    if not card:
        raise _recusa_coleta(
            alvo.chave,
            "card não informado para coleta visual em bancada (use --card <chave>)",
        )
    bancada_base = _resolver_bancada_raiz(bancada_raiz, env)
    if bancada_base is None:
        raise _recusa_coleta(
            card,
            "raiz da bancada não configurada ou inacessível (PLATAFIRMA_BANCADA / ~/.config/platafirma/bancada)",
        )
    if alvo.chave == "tela:casa":
        return _colher_bancada_casa(
            card=card,
            bancada_base=bancada_base,
            sondas=sondas,
            pilha=pilha,
            deadline=deadline,
            sujeito=sujeito,
        )

    wt_ui = bancada_base / "wt" / "platafirma-ui" / card
    if not wt_ui.is_dir():
        raise _recusa_coleta(
            f"platafirma-ui/{card}",
            f"bancada do card '{card}' ausente em {wt_ui}",
        )
    dir_taipa = _obter_taipa_bancada(wt_ui, card, pilha=pilha, env=env, deadline=deadline)
    _exigir_ativos_taipa(dir_taipa, f"bancada:platafirma-ui/{card}")
    cab_cand = wt_ui / "cabecalhos.conf"
    arq_cab = cab_cand if cab_cand.is_file() else None
    recorte = pedido.recorte or alvo.recorte
    sondas_cheio = _sondar_estado_cheio(
        alvo.chave,
        recorte,
        sondas=sondas,
        release_raiz=release_raiz,
        env=env,
        deadline=deadline,
    )
    sha = _head_git_curto(wt_ui)
    arqs_hash = [dir_taipa / n for n in _ATIVOS_TAIPA_OBRIGATORIOS]

    if alvo.chave == "tela:hub" and recorte is not None and recorte.exemplos:
        tmp_dir = Path(pilha.enter_context(tempfile.TemporaryDirectory(prefix="pf-visual-bc-ex-")))
        dir_exemplo = tmp_dir / "exemplo-montado"
        exemplos_html = _montar_diretorio_exemplo(
            wt_ui / "exemplo",
            dir_taipa,
            dir_exemplo,
            recorte.exemplos,
        )
        arqs_hash.extend(exemplos_html.values())
        return PacoteVisualColhido(
            plano="construcao",
            alvo=alvo.chave,
            retrato_base=f"bancada:{card}@{sha}-{_hash_arquivos(arqs_hash)}",
            dir_taipa=dir_taipa,
            cabecalhos_conf=arq_cab,
            dir_exemplo=dir_exemplo,
            exemplos_html=exemplos_html,
            origem=f"bancada:platafirma-ui/{card}",
            card=card,
            sujeito=sujeito,
            raiz_bancada=wt_ui,
            sondas_estado_cheio=sondas_cheio,
        )

    if alvo.chave in _TELAS_SERVIDOR:
        tmp_srv = Path(pilha.enter_context(tempfile.TemporaryDirectory(prefix="pf-visual-srv-")))
        dir_srv = _montar_servidor_telas_bancada(wt_ui, dir_taipa, tmp_srv / "servidor-das-telas")
        estado_app = _validar_carga_servidor_telas(dir_srv, alvo_chave=alvo.chave, env=env)
        arqs_hash.append(dir_srv / "app.py")
        arq_hub: Path | None = None
        if alvo.chave == "tela:hub":
            cand_hub = wt_ui / "registro" / "telas" / "hub.html"
            if not cand_hub.is_file():
                raise _recusa_coleta(
                    str(cand_hub),
                    f"documento de contrato de tela:hub ausente na bancada em {cand_hub}",
                )
            arq_hub = cand_hub
            arqs_hash.append(arq_hub)
        sondas_cheio = {**sondas_cheio, "servidor_das_telas": estado_app}
        return PacoteVisualColhido(
            plano="construcao",
            alvo=alvo.chave,
            retrato_base=f"bancada:{card}@{sha}-{_hash_arquivos(arqs_hash)}",
            dir_taipa=dir_taipa,
            cabecalhos_conf=arq_cab,
            dir_servidor_telas=dir_srv,
            arq_hub_html=arq_hub,
            origem=f"bancada:platafirma-ui/{card}",
            card=card,
            sujeito=sujeito,
            raiz_bancada=wt_ui,
            sondas_estado_cheio=sondas_cheio,
        )

    dir_tela = _achar_dir_compilado(wt_ui, _CANDIDATOS_BUNDLE_RASTREADOR, exige_index=False)
    if dir_tela is None:
        raise _recusa_coleta(
            f"platafirma-ui/{card}",
            f"bancada do card '{card}' sem bundle compilado de tela:rastreador (esperado em dist-tela/)",
        )
    arqs_hash.extend(sorted(dir_tela.glob("*.html")))
    return PacoteVisualColhido(
        plano="construcao",
        alvo=alvo.chave,
        retrato_base=f"bancada:{card}@{sha}-{_hash_arquivos(arqs_hash)}",
        dir_taipa=dir_taipa,
        cabecalhos_conf=arq_cab,
        dir_tela=dir_tela,
        origem=f"bancada:platafirma-ui/{card}",
        card=card,
        sujeito=sujeito,
        raiz_bancada=wt_ui,
        sondas_estado_cheio=sondas_cheio,
    )


def colher_pacote_visual(
    pedido: PedidoVerificacao,
    alvo: AlvoVerificado,
    *,
    sondas: SondasHost | None = None,
    pilha: ExitStack,
    prazo_s: float = PRAZO_PADRAO_S,
    plano: PlanoVerificacao | None = None,
    release_raiz: Path | None = None,
    bancada_raiz: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> PacoteVisualColhido:
    """Colhe o pacote visual da bancada compilada ou do contêiner em serviço (passo 4)."""
    if alvo.chave not in TELAS_VISUAIS_COBERTAS:
        raise _recusa_coleta(
            alvo.chave,
            (
                f"alvo '{alvo.chave}' fora do recorte visual coberto; "
                f"telas aceitas: {', '.join(sorted(TELAS_VISUAIS_COBERTAS))}"
            ),
            saida=2,
            codigo="alvo-fora-do-recorte",
        )
    amb_env = os.environ if env is None else env
    sujeito = exigir_sujeito_visual(amb_env, recebido=alvo.chave)
    rel_raiz = _resolver_release_raiz(release_raiz, amb_env)
    sondas_ef = (
        sondas
        if sondas is not None
        else SondasHost(ConfigSondasHost(release_raiz=rel_raiz, env=amb_env))
    )
    plano_ef: PlanoVerificacao = (
        plano
        if plano is not None
        else ("producao" if REGUA_CONFERIR_TELAS_PRODUCAO in pedido.reguas else "construcao")
    )
    deadline = time.monotonic() + max(0.5, float(prazo_s))
    if plano_ef == "producao":
        return _colher_producao(
            pedido,
            alvo,
            sondas=sondas_ef,
            pilha=pilha,
            release_raiz=rel_raiz,
            env=amb_env,
            deadline=deadline,
            sujeito=sujeito,
        )
    return _colher_bancada(
        pedido,
        alvo,
        sondas=sondas_ef,
        pilha=pilha,
        release_raiz=rel_raiz,
        bancada_raiz=bancada_raiz,
        env=amb_env,
        deadline=deadline,
        sujeito=sujeito,
    )
