"""Adaptador de conexão dupla do tesauro novo (acervo R/W e rag R/O) em stdlib pura."""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_RAIZ = Path(__file__).resolve().parents[2]
_LIB = _RAIZ / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from cliente_io.recusa import Recusa

BANCOS_PERMITIDOS = frozenset({"acervo", "rag"})
BANCOS_ESCRITA = frozenset({"acervo"})
VERSAO_FORMATO_BANCOS = 1
TIMEOUT_PSQL_S = 60
REGRA_BANCO = "verbo:acervo §tesauro"

SAIDA_REGRA = 1
SAIDA_FORMA = 2
SAIDA_DEPENDENCIA = 3
SAIDA_BLOQUEIO = 4
SAIDA_PRAZO = 5

_RE_SQLSTATE = re.compile(r"ERROR:\s+([0-9A-Z]{5}):\s*(.+)")
_RE_B64 = re.compile(r"^[A-Za-z0-9+/=]*$")
_SQLSTATES_REGRA = frozenset({"23505", "23514", "23503", "23502", "22P02", "22003", "22023"})
_SQLSTATES_CONEXAO = frozenset({"08000", "08001", "08003", "08004", "08006", "57P01", "57P02", "57P03"})
_TRECHOS_DEPENDENCIA = (
    "no such container",
    "is not running",
    "cannot connect to the docker daemon",
    "could not connect",
    "connection refused",
    "the database system is starting up",
    "permission denied while trying to connect to the docker",
)


@dataclass(frozen=True, slots=True)
class AlvoBanco:
    """Conexão de contêiner e base lida de projecoes/current/bancos.json."""

    slug: str
    conteiner: str
    dono: str
    base: str


@dataclass(frozen=True, slots=True)
class OpcoesExecucao:
    """Opções de execução de consulta ou transação no adaptador."""

    escrita: bool = False
    ensaio: bool = False
    onde: str = "acervo tesauro"
    recebido: str = ""
    timeout_s: int = TIMEOUT_PSQL_S


def caminho_bancos_json(env: Mapping[str, str] | None = None) -> Path:
    """Resolve o caminho de bancos.json respeitando PF_BANCOS_JSON, PF_PROJECOES_DIR e PF_RELEASE_RAIZ."""
    amb = os.environ if env is None else env
    override = (amb.get("PF_BANCOS_JSON") or "").strip()
    if override:
        return Path(override)
    proj_dir = (amb.get("PF_PROJECOES_DIR") or "").strip()
    if proj_dir:
        return Path(proj_dir) / "current" / "bancos.json"
    raiz = (amb.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip()
    return Path(raiz) / "projecoes" / "current" / "bancos.json"


def carregar_bancos_json(
    env: Mapping[str, str] | None = None,
    *,
    onde: str = "acervo tesauro",
) -> dict[str, AlvoBanco]:
    """Lê e valida o mapa de bancos declarados em bancos.json."""
    caminho = caminho_bancos_json(env)
    try:
        bruto = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Recusa(
            saida=SAIDA_DEPENDENCIA,
            codigo="dependencia-indisponivel",
            onde=onde,
            recebido=str(caminho),
            regra=REGRA_BANCO,
            cura=f"projeção de bancos ausente ou ilegível em {caminho} ({type(exc).__name__})",
            proximo="ops listar instancia",
        ) from exc

    if not isinstance(bruto, dict):
        raise Recusa(
            saida=SAIDA_DEPENDENCIA,
            codigo="dependencia-indisponivel",
            onde=onde,
            recebido=str(caminho),
            regra=REGRA_BANCO,
            cura=f"formato inválido na projeção de bancos em {caminho}",
            proximo="ops listar instancia",
        )

    proc = bruto.get("procedencia")
    versao = proc.get("versao_formato") if isinstance(proc, dict) else bruto.get("versao_formato")
    if versao is not None and versao != VERSAO_FORMATO_BANCOS:
        raise Recusa(
            saida=SAIDA_DEPENDENCIA,
            codigo="dependencia-indisponivel",
            onde=onde,
            recebido=str(versao),
            regra=REGRA_BANCO,
            cura=f"versao_formato={versao} incompatível em {caminho}",
            proximo="ops listar instancia",
        )

    bloco = bruto.get("bancos") if isinstance(bruto.get("bancos"), dict) else bruto
    bancos: dict[str, AlvoBanco] = {}
    for slug, entrada in bloco.items():
        if slug in ("versao_formato", "procedencia") or not isinstance(entrada, dict):
            continue
        ctr = str(entrada.get("conteiner") or "").strip()
        dono = str(entrada.get("dono") or "").strip()
        base = str(entrada.get("base") or "").strip()
        if ctr and dono and base:
            bancos[str(slug)] = AlvoBanco(slug=str(slug), conteiner=ctr, dono=dono, base=base)
    return bancos


def resolver_banco(
    slug: str,
    *,
    escrita: bool = False,
    env: Mapping[str, str] | None = None,
    onde: str = "acervo tesauro",
) -> AlvoBanco:
    """Valida se o slug do banco é permitido para o modo pedido e devolve o AlvoBanco."""
    nome = (slug or "").strip()
    if nome not in BANCOS_PERMITIDOS:
        raise Recusa(
            saida=SAIDA_BLOQUEIO,
            codigo="banco-nao-permitido",
            onde=onde,
            recebido=nome,
            regra="2026.4392.r10",
            cura=f"banco '{nome}' não é permitido pelos atos do tesauro; apenas 'acervo' e 'rag' são aceitos",
            proximo="acervo listar banco",
        )
    if escrita and nome not in BANCOS_ESCRITA:
        raise Recusa(
            saida=SAIDA_BLOQUEIO,
            codigo="banco-nao-permitido",
            onde=onde,
            recebido=nome,
            regra="2026.4392.r10",
            cura=f"banco '{nome}' está congelado para escrita; os atos do tesauro só gravam no banco 'acervo'",
            proximo="acervo listar banco",
        )
    bancos = carregar_bancos_json(env, onde=onde)
    alvo = bancos.get(nome)
    if alvo is None:
        raise Recusa(
            saida=SAIDA_DEPENDENCIA,
            codigo="dependencia-indisponivel",
            onde=onde,
            recebido=nome,
            regra=REGRA_BANCO,
            cura=f"banco '{nome}' não encontrado na projeção bancos.json",
            proximo="ops listar instancia",
        )
    return alvo


def _env_docker(env: Mapping[str, str] | None) -> dict[str, str]:
    amb = dict(os.environ if env is None else env)
    if not amb.get("DOCKER_HOST"):
        sock = Path(f"/run/user/{os.getuid()}/docker.sock")
        if sock.exists():
            amb["DOCKER_HOST"] = f"unix://{sock}"
    return amb


def _localizar_docker(onde: str) -> str:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        raise Recusa(
            saida=SAIDA_DEPENDENCIA,
            codigo="dependencia-indisponivel",
            onde=onde,
            recebido="docker",
            regra=REGRA_BANCO,
            cura="executável 'docker' ausente no PATH desta conta",
            proximo="ops listar instancia",
        )
    return docker_bin


def _codificar_payload(params: Mapping[str, Any] | None) -> str:
    bruto = json.dumps({} if params is None else dict(params), ensure_ascii=False).encode("utf-8")
    b64 = base64.b64encode(bruto).decode("ascii")
    if not _RE_B64.fullmatch(b64):
        raise ValueError("codificação base64 inesperada")
    return b64


def _extrair_erro_psql(stderr_texto: str) -> tuple[str | None, str]:
    linhas = [ln.strip() for ln in stderr_texto.splitlines() if ln.strip()]
    for ln in linhas:
        m = _RE_SQLSTATE.search(ln)
        if m:
            return m.group(1), m.group(2).strip()
    primeira = linhas[0] if linhas else "psql falhou sem detalhe"
    return None, primeira


def _sanitizar_mensagem(texto: str) -> str:
    limpa = re.sub(r"(?i)(password|passwd|senha|token|secret)\s*=\s*\S+", r"\1=[oculto]", texto)
    return limpa[:300]


def _cura_para_regra(sqlstate: str, detalhe: str) -> tuple[str, str]:
    baixo = detalhe.lower()
    if "rotulo_preferido_unico_norm_uidx" in baixo:
        return (
            "já existe outro conceito com esse nome preferido nessa língua; escolha outro nome preferido ou crie uma variante/disjunta",
            "acervo listar tesauro conceito --incluir-rascunho",
        )
    if "rotulo_conceito_forma_lingua_uidx" in baixo:
        return (
            "esse conceito já possui esse rótulo nessa língua",
            "acervo ler tesauro conceito <codigo> --incluir-rascunho",
        )
    if "fecha ciclo" in baixo:
        return (
            "a ligação genérica fecharia ciclo na hierarquia; revise o pai ou use ligação lateral",
            "acervo listar tesauro lista tipo_ligacao",
        )
    if "exige frase" in baixo or "não admite frase" in baixo or "nao admite frase" in baixo:
        return (
            "ligações laterais e disjuntas exigem --frase preenchida, e a genérica não admite --frase",
            "acervo listar tesauro lista tipo_ligacao",
        )
    if "lastro_uma_origem_por_conceito_uidx" in baixo:
        return (
            "o conceito já possui outra obra marcada como origem (--origem)",
            "acervo ler tesauro conceito <codigo> --incluir-rascunho",
        )
    if "ligacao_tipo_origem_destino_key" in baixo:
        return (
            "a ligação já existe; relacionar só cria ligação nova — para trocar a frase, remova com acervo desrelacionar tesauro e grave novamente com acervo relacionar tesauro",
            "acervo desrelacionar --help",
        )
    if "não pode ser reusado" in baixo or "nao pode ser reusado" in baixo:
        return (
            "o código informado já foi usado em evento anterior e não pode ser reaproveitado; omita --codigo",
            "acervo criar tesauro conceito --help",
        )
    if sqlstate == "23503":
        return (
            f"referência ausente em tabela ou lista organizadora: {_sanitizar_mensagem(detalhe)}",
            "acervo listar tesauro lista",
        )
    return _sanitizar_mensagem(detalhe), "acervo ler tesauro lista"


def _traduzir_erro_psql(
    alvo: AlvoBanco,
    stderr_texto: str,
    opcoes: OpcoesExecucao,
) -> Recusa:
    sqlstate, detalhe = _extrair_erro_psql(stderr_texto)
    baixo_full = stderr_texto.lower()

    if sqlstate == "P0002" or detalhe.startswith("PF_NAO_ENCONTRADO:"):
        msg = detalhe.removeprefix("PF_NAO_ENCONTRADO:").strip() or "item não encontrado no tesauro"
        return Recusa(
            saida=SAIDA_REGRA,
            codigo="nao-encontrado",
            onde=opcoes.onde,
            recebido=opcoes.recebido,
            regra=REGRA_BANCO,
            cura=_sanitizar_mensagem(msg),
            proximo="acervo listar tesauro conceito --incluir-rascunho",
        )

    if sqlstate == "P0001" and detalhe.startswith("PF_LIGACAO_EXISTE:"):
        partes = detalhe.removeprefix("PF_LIGACAO_EXISTE:").strip().split("|")
        tipo_l, orig_l, dest_l = (partes + ["", "", ""])[:3]
        return Recusa(
            saida=SAIDA_REGRA,
            codigo="ligacao-ja-existe",
            onde=opcoes.onde,
            recebido=opcoes.recebido,
            regra="conjunto-de-dados:tesauro#de-que-e-feito",
            cura=(
                f"A ligação {tipo_l} entre {orig_l} e {dest_l} já existe; relacionar só cria ligação nova. "
                f"Para trocar a frase, remova com acervo desrelacionar tesauro {orig_l} {dest_l} --tipo {tipo_l} "
                "e grave novamente com acervo relacionar tesauro."
            ),
            proximo=f"acervo desrelacionar tesauro {orig_l} {dest_l} --tipo {tipo_l}",
            fatos={"origem": orig_l, "destino": dest_l, "tipo": tipo_l},
        )

    if sqlstate == "P0001" and detalhe.startswith("PF_REGRA:"):
        msg = _sanitizar_mensagem(detalhe.removeprefix("PF_REGRA:").strip())
        return Recusa(
            saida=SAIDA_REGRA,
            codigo="regra-violada",
            onde=opcoes.onde,
            recebido=opcoes.recebido,
            regra=REGRA_BANCO,
            cura=msg,
            proximo="acervo listar tesauro lista",
            fatos={"motivo": msg},
        )

    if sqlstate in _SQLSTATES_CONEXAO or any(t in baixo_full for t in _TRECHOS_DEPENDENCIA):
        return Recusa(
            saida=SAIDA_DEPENDENCIA,
            codigo="dependencia-indisponivel",
            onde=opcoes.onde,
            recebido=f"{alvo.slug} ({alvo.conteiner})",
            regra=REGRA_BANCO,
            cura=f"banco '{alvo.slug}' no contêiner '{alvo.conteiner}' indisponível: {_sanitizar_mensagem(detalhe)}",
            proximo="ops listar instancia",
        )

    if sqlstate in _SQLSTATES_REGRA:
        cura, proximo = _cura_para_regra(sqlstate, detalhe)
        return Recusa(
            saida=SAIDA_REGRA,
            codigo="regra-violada",
            onde=opcoes.onde,
            recebido=opcoes.recebido,
            regra=REGRA_BANCO,
            cura=cura,
            proximo=proximo,
            fatos={"motivo": cura},
        )

    return Recusa(
        saida=SAIDA_DEPENDENCIA,
        codigo="dependencia-indisponivel",
        onde=opcoes.onde,
        recebido=alvo.slug,
        regra=REGRA_BANCO,
        cura=f"falha ao consultar banco '{alvo.slug}': {_sanitizar_mensagem(detalhe)}",
        proximo="ops listar instancia",
    )


def _montar_script(sql: str, params_b64: str, opcoes: OpcoesExecucao, slug: str) -> str:
    partes = [
        f"\\set pf_payload {params_b64}",
        "BEGIN;",
    ]
    if not opcoes.escrita or slug == "rag":
        partes.append("SET TRANSACTION READ ONLY;")
    partes.extend(
        [
            "CREATE TEMP TABLE _pf_in (p jsonb) ON COMMIT DROP;"
            if opcoes.escrita
            else "",
            "INSERT INTO _pf_in (p) VALUES (convert_from(decode(:'pf_payload', 'base64'), 'UTF8')::jsonb);"
            if opcoes.escrita
            else "",
            "CREATE TEMP TABLE _pf_out (r jsonb) ON COMMIT DROP;"
            if opcoes.escrita
            else "",
            sql.strip(),
            "ROLLBACK;" if opcoes.ensaio else "COMMIT;",
        ]
    )
    return "\n".join(p for p in partes if p) + "\n"


def executar_json(
    slug: str,
    sql: str,
    params: Mapping[str, Any] | None = None,
    *,
    opcoes: OpcoesExecucao | None = None,
    env: Mapping[str, str] | None = None,
) -> Any:
    """Executa SQL parametrizado em `acervo` ou `rag` via docker exec psql e retorna o JSON desserializado."""
    cfg = OpcoesExecucao() if opcoes is None else opcoes
    alvo = resolver_banco(slug, escrita=cfg.escrita, env=env, onde=cfg.onde)
    docker_bin = _localizar_docker(cfg.onde)
    params_b64 = _codificar_payload(params)
    script = _montar_script(sql, params_b64, cfg, alvo.slug)

    cmd = [
        docker_bin,
        "exec",
        "-i",
        alvo.conteiner,
        "psql",
        "-U",
        alvo.dono,
        "-d",
        alvo.base,
        "-X",
        "-q",
        "-t",
        "-A",
        "-v",
        "ON_ERROR_STOP=1",
        "-v",
        "VERBOSITY=verbose",
        "-P",
        "pager=off",
        "-f",
        "-",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=script,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=_env_docker(env),
            timeout=cfg.timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise Recusa(
            saida=SAIDA_PRAZO,
            codigo="prazo-esgotado",
            onde=cfg.onde,
            recebido=alvo.slug,
            regra=REGRA_BANCO,
            cura=f"operação no banco '{alvo.slug}' excedeu o limite de {cfg.timeout_s} segundos",
            proximo="ops listar instancia",
        ) from exc
    except OSError as exc:
        raise Recusa(
            saida=SAIDA_DEPENDENCIA,
            codigo="dependencia-indisponivel",
            onde=cfg.onde,
            recebido=alvo.conteiner,
            regra=REGRA_BANCO,
            cura=f"falha ao chamar docker para '{alvo.slug}': {type(exc).__name__}",
            proximo="ops listar instancia",
        ) from exc

    if proc.returncode != 0:
        raise _traduzir_erro_psql(alvo, proc.stderr or proc.stdout or "", cfg)

    linhas = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if not linhas:
        return None
    bruto = linhas[-1]
    try:
        return json.loads(bruto)
    except json.JSONDecodeError as exc:
        raise Recusa(
            saida=SAIDA_DEPENDENCIA,
            codigo="dependencia-indisponivel",
            onde=cfg.onde,
            recebido=alvo.slug,
            regra=REGRA_BANCO,
            cura=f"retorno inesperado do banco '{alvo.slug}' (JSON inválido)",
            proximo="ops listar instancia",
        ) from exc
