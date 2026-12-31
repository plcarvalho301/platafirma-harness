"""Verificadores de produção de operação no host: verbo, skill, jobs, unit, procedencia e ferramental.

Opera exclusivamente em modo leitura, sem importar nada de `bin/_release/conferir/` e sem imprimir
em stdout. Falhas de sonda externa encerram com `ErroVerificacaoParcial` (saída 5) preservando
os itens já coletados, nunca devolvendo veredito `conforme`.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import raizes
import units
import yaml
from busca.catalogo_db import SQL_FICHA_INTEIRA
from cliente_io.recusa import Recusa

from ..emissao import resolver_versao_servico_real
from ..sondas_host import derivar_ambiente_systemd
from ..tipos import (
    AmbienteVerificacao,
    Apontamento,
    ErroVerificacaoParcial,
    PedidoVerificacao,
    ReguaCasada,
    VereditoItem,
)

_REGRA_PRODUCAO = "ato:verificar §Como o veredito se forma?"
_MAX_LINHAS_CABECALHO = 12
_LIMITE_SHA_CURTO = 12
_TIMEOUT_CMD_S = 30
_TIMEOUT_SETUP_S = 60
_TIMEOUT_OLARIA_S = 15
_PARTES_LOG_GIT = 4
_PREFIXO_CARIMBO_POSTO = "posto-v1-"
_PREFIXO_SKILL_MANIFESTO = "gerado/skills/"
_SUFIXO_SKILL_MANIFESTO = "/SKILL.md"
_RE_FRONTMATTER_SKILL = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)
_RE_RODAPE_CARIMBO_SKILL = re.compile(r"\n<!-- carimbo: posto-v1-[0-9a-f]+ -->\s*\Z")

_CLASSES_EXCECAO_PROCEDENCIA = frozenset({"binario-de-terceiro"})
_PAPEIS_FORA_DA_PORTA = frozenset({"especialista", "interno"})
_SETUPS_UNIT_CHECK: Mapping[str, tuple[str, str]] = {
    "leitor": ("leitor-escritor", "deploy/setup-leitor.sh"),
    "prior-secao": ("conhecimento", "rag/deploy/setup-prior-secao.sh"),
}
_PREFIXO_DEPENDENCIA_HOST = "dependencia-externa:host:"
_ORIGEM_APT = "apt:"
_SUFIXOS_UNIT = (".service", ".timer", ".path", ".socket")
_CONSTATACAO_POR_RESULTADO: Mapping[str, str] = {
    "sim": "conforme",
    "nao": "divergente",
    "nao-sei": "inconclusivo",
}

_SQL_LISTAR_CAPACIDADES = """
SELECT f.uuid::text AS uuid, f.chave_humana AS chave
  FROM casa.ficha f
  JOIN casa.shape c ON c.uuid = f.classe
 WHERE c.slug = 'capacidade'
 ORDER BY f.chave_humana
"""


@dataclass(frozen=True, slots=True)
class _CtxVerbo:
    paths: Mapping[str, str]
    entradas_bin: frozenset[str]
    caps: Mapping[str, Mapping[str, str | None]] | None
    erro_caps: str | None
    motor: str
    retirados: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class _CtxJobs:
    decl: dict[str, str]
    release: str
    raiz: str
    fichas_fn: Callable[[], tuple[dict[str, Any], str | None]]
    motor: str


@dataclass(frozen=True, slots=True)
class _CtxProcedencia:
    bin_dir: str
    raiz_harness: str
    fam_bin: str
    por_nome: Mapping[str, tuple[str, str]]
    por_classe: Mapping[str, tuple[str, str]]
    motor: str


def item_veredito(
    alvo: str,
    resultado: str,
    motor: str,
    *,
    apontamento: tuple[str, str, str, str] | None = None,
    servido: Mapping[str, Any] | None = None,
) -> VereditoItem:
    """Constrói um `VereditoItem` enxuto a partir de resultado e apontamento opcional."""
    aponts: tuple[Apontamento, ...] = ()
    if apontamento is not None:
        codigo, lugar, exigencia, cura = apontamento
        aponts = (
            Apontamento(
                item=codigo,
                alvo=alvo,
                lugar=lugar,
                exigencia=exigencia,
                severidade="bloqueante",
                cura=cura,
            ),
        )
    return VereditoItem(
        alvo=alvo,
        resultado=resultado,
        constatacao=_CONSTATACAO_POR_RESULTADO.get(resultado, "inconclusivo"),
        apontamentos=aponts,
        motor=motor,
        versao_servico=resolver_versao_servico_real(),
        servido=servido,
    )


def parcial_nao_olhado(
    onde: str,
    recebido: str,
    cura: str,
    itens: Sequence[VereditoItem],
    proximo: str = "",
) -> ErroVerificacaoParcial:
    """Empacota falha de sonda externa na saída 5 preservando parciais já coletados."""
    return ErroVerificacaoParcial(
        Recusa(
            5,
            "parte-nao-olhada",
            onde=onde,
            recebido=recebido,
            regra=_REGRA_PRODUCAO,
            cura=cura,
            proximo=proximo,
        ),
        itens,
    )


def _raiz_bancada() -> str:
    env_ai = (os.environ.get("PF_AI_DIR") or "").strip()
    if env_ai:
        return env_ai
    try:
        return str(raizes.bancada())
    except raizes.BancadaNaoDeclarada:
        return os.path.expanduser("~/AI")


def caminhos_operacao() -> dict[str, str]:
    """Resolve diretórios de release, harness, binários e instância para sondas de operação."""
    raiz = _raiz_bancada()
    release = (os.environ.get("PLATAFIRMA_RELEASE") or "/opt/platafirma/current").rstrip(os.sep)
    prod_raiz = (
        os.environ.get("PF_PROD_RAIZ")
        or os.environ.get("PF_RELEASE_RAIZ")
        or "/opt/platafirma"
    ).rstrip(os.sep)
    harness_rel = os.path.join(release, "harness")
    harness = (os.environ.get("PF_HARNESS_DIR") or "").strip()
    if not harness:
        cand_ai = os.path.join(raiz, "platafirma-harness")
        harness = harness_rel if os.path.isdir(harness_rel) else cand_ai
    bin_irmaos = os.path.join(release, "harness", "bin")
    cand_bin = os.path.join(raiz, "bin")
    bin_padrao = cand_bin if os.path.isdir(cand_bin) or not os.path.isdir(bin_irmaos) else bin_irmaos
    bin_dir = (os.environ.get("PF_BIN_DIR") or "").strip() or bin_padrao
    instancia = (os.environ.get("PF_INSTANCIA_DIR") or "/srv/platafirma/casa").rstrip(os.sep)
    return {
        "raiz": raiz,
        "release": release,
        "prod_raiz": prod_raiz,
        "harness": harness,
        "bin": bin_dir,
        "bin_irmaos": bin_irmaos,
        "instancia": instancia,
    }


def _rodar_cmd(
    args: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    timeout: float = _TIMEOUT_CMD_S,
) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            list(args),
            capture_output=True,
            text=True,
            env=dict(env) if env is not None else None,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, "", str(exc)


def slug_alvo_unico(pedido: PedidoVerificacao, classe: str) -> str | None:
    """Extrai o slug específico quando a chamada aponta alvo único (ou None para coleção)."""
    if not pedido.alvos:
        return None
    chave = pedido.alvos[0]
    slug = chave.split(":", 1)[1].strip() if ":" in chave else chave.strip()
    if not slug or slug in ("*", classe):
        return None
    return slug


def slugs_alvos(pedido: PedidoVerificacao, classe: str) -> list[str] | None:
    """Extrai todos os slugs específicos pedidos (ou None para coleção)."""
    if not pedido.alvos:
        return None
    slugs: list[str] = []
    for chave in pedido.alvos:
        slug = chave.split(":", 1)[1].strip() if ":" in chave else chave.strip()
        if not slug or slug in ("*", classe):
            return None
        if slug not in slugs:
            slugs.append(slug)
    return slugs or None


def _e_script(caminho: str) -> bool:
    if not os.path.isfile(caminho) or not os.access(caminho, os.R_OK):
        return False
    with open(caminho, "rb") as fh:
        return fh.read(2) == b"#!"


def _ler_cabecalho_verbo(caminho: str) -> dict[str, str | None]:
    campos: dict[str, str | None] = {
        "proposito": None,
        "capacidade": None,
        "dono": None,
        "componente": None,
        "estado": None,
        "papel": None,
    }
    if not os.path.isfile(caminho):
        return campos
    with open(caminho, encoding="utf-8", errors="replace") as fh:
        linhas = [next(fh, "") for _ in range(_MAX_LINHAS_CABECALHO)]
    for idx, linha in enumerate(linhas):
        limpa = linha.strip()
        if not limpa.startswith("#"):
            continue
        corpo = limpa.lstrip("#").strip()
        baixo = corpo.lower()
        if baixo.startswith("capacidade:"):
            campos["capacidade"] = corpo.split(":", 1)[1].strip()
        elif baixo.startswith("componente:"):
            campos["componente"] = corpo.split(":", 1)[1].strip()
        elif baixo.startswith("dono:"):
            campos["dono"] = corpo.split(":", 1)[1].strip()
        elif baixo.startswith("estado:"):
            campos["estado"] = corpo.split(":", 1)[1].strip().lower()
        elif baixo.startswith("papel:"):
            campos["papel"] = corpo.split(":", 1)[1].strip().lower()
        elif idx == 1 and ("—" in corpo or " - " in corpo):
            campos["proposito"] = corpo
    return campos


def _carregar_retirados_porta(paths: Mapping[str, str]) -> frozenset[str]:
    candidatos = [
        os.path.join(paths["harness"], "registro", "porta.yaml"),
        os.path.join(paths["release"], "harness", "registro", "porta.yaml"),
        os.path.join(os.path.dirname(paths["bin"]), "registro", "porta.yaml"),
    ]
    arq = next((c for c in candidatos if c and os.path.isfile(c)), "")
    if not arq:
        return frozenset()
    doc = yaml.safe_load(Path(arq).read_text(encoding="utf-8")) or {}
    retirados = doc.get("retirados") if isinstance(doc, Mapping) else None
    if not isinstance(retirados, Mapping):
        return frozenset()
    return frozenset(str(k) for k in retirados)


def _papel_fora_da_contagem(
    nome: str,
    cab: Mapping[str, str | None],
    retirados: frozenset[str],
) -> str | None:
    if cab.get("estado") == "encerrado" or nome in retirados:
        return "encerrado"
    papel = cab.get("papel")
    if papel in _PAPEIS_FORA_DA_PORTA:
        return papel
    return None


def _chave_e_servido_verbo(
    nome: str,
    classe: str,
    onde: str,
    cab: Mapping[str, str | None],
    retirados: frozenset[str],
) -> tuple[str | None, dict[str, str]]:
    cap = cab["capacidade"]
    papel_fora = _papel_fora_da_contagem(nome, cab, retirados)
    chave_cap: str | None = (
        None
        if papel_fora is not None
        else (_capacidade_do_mapa(cap) if cap and cap != "orfa" else (cap or "(nao declarada)"))
    )
    servido: dict[str, str] = {
        "origem": classe,
        "onde": onde,
        "capacidade": cap or "",
        "dono": cab["dono"] or "",
    }
    if papel_fora is not None:
        servido["papel"] = papel_fora
    return chave_cap, servido


def _origem_verbo(nome: str, caminho: str, paths: Mapping[str, str]) -> tuple[str, str]:
    if not _e_script(caminho):
        return "terceiro", "binario instalado"

    fam_bin = os.path.join(paths["prod_raiz"], "platafirma-harness")
    opt_dir = "/opt/platafirma"
    cand_release = os.path.join(fam_bin, "current", "bin", nome)
    release_raiz = paths["release"]
    caminho_real = os.path.realpath(caminho)

    if caminho_real.startswith((release_raiz + os.sep, fam_bin + os.sep)) or (
        caminho_real == os.path.realpath(cand_release)
    ):
        return "release", caminho_real

    if os.path.islink(caminho):
        destino = os.path.realpath(caminho)
        if destino == os.path.realpath(cand_release) or destino.startswith(
            (fam_bin + os.sep, opt_dir + os.sep)
        ):
            return "symlink-release", destino
        nome_dest = os.path.basename(destino)
        if nome_dest != nome and (
            os.path.exists(os.path.join(paths["bin"], nome_dest))
            or os.path.exists(os.path.join(paths["harness"], "bin", nome_dest))
        ):
            return "symlink-alias", destino

    cand_repo = os.path.join(paths["harness"], "bin", nome)
    if os.path.exists(cand_repo):
        if os.path.realpath(caminho) == os.path.realpath(cand_repo):
            return "copia-identica-ao-repo", cand_repo
        rc, _, _ = _rodar_cmd(["diff", "-q", caminho, cand_repo])
        return ("copia-identica-ao-repo", cand_repo) if rc == 0 else ("divergente-do-repo", cand_repo)

    return "so-no-host", "sem contraparte em repo"


def _slug_olaria(valor: object, prefixo: str) -> str | None:
    if isinstance(valor, list):
        valor = valor[0] if valor else None
    if not isinstance(valor, str) or not valor.strip():
        return None
    return valor.strip().removeprefix(prefixo)


def _carregar_capacidades_retrato(
    retrato: Any,
) -> tuple[dict[str, dict[str, str | None]] | None, str | None]:
    try:
        linhas = retrato.consultar(_SQL_LISTAR_CAPACIDADES)
    except Recusa as exc:
        return None, exc.cura
    caps: dict[str, dict[str, str | None]] = {}
    for linha in linhas:
        uuid_f = str(linha.get("uuid") or "")
        chave = str(linha.get("chave") or "").strip()
        if not uuid_f or not chave:
            continue
        slug = chave.removeprefix("capacidade:")
        mae: str | None = None
        persona: str | None = None
        try:
            det = retrato.consultar(SQL_FICHA_INTEIRA, uuid_f)
        except Recusa as exc:
            return None, exc.cura
        if det and isinstance(det[0].get("ficha"), Mapping):
            ficha = det[0]["ficha"]
            ligs = ficha.get("ligacoes") if isinstance(ficha.get("ligacoes"), Mapping) else {}
            saida = ligs.get("saida") if isinstance(ligs.get("saida"), Mapping) else {}
            mae = _slug_olaria(saida.get("componente-de"), "capacidade:")
            persona = _slug_olaria(saida.get("sob-autoridade-de"), "persona:")
        caps[slug] = {"chave": chave, "mae": mae, "persona": persona}
    return (caps, None) if caps else (None, "nenhuma capacidade encontrada no fichário")


def _olaria_chave(instancia: str) -> tuple[str, str | None]:
    env_chave = (os.environ.get("OLARIA_CHAVE") or "").strip()
    if env_chave:
        return env_chave, None
    caminho = Path(instancia) / "segredos" / "olaria" / "OLARIA_CHAVE"
    try:
        return caminho.read_text(encoding="utf-8").strip(), None
    except OSError as exc:
        return "", f"chave de serviço da Olaria indisponível ({exc})"


def _carregar_capacidades_http(
    instancia: str,
    *,
    timeout_s: float = _TIMEOUT_OLARIA_S,
) -> tuple[dict[str, dict[str, str | None]] | None, str | None]:
    url = (os.environ.get("OLARIA_URL") or "http://127.0.0.1:8103").rstrip("/")
    chave, erro_ch = _olaria_chave(instancia)
    if not chave:
        return None, erro_ch or "chave de serviço da Olaria ausente (OLARIA_CHAVE)"
    req = urllib.request.Request(
        f"{url}/ler",
        data=json.dumps({"classe": "capacidade", "chaves": [], "fichas": True}).encode("utf-8"),
        method="POST",
        headers={
            "X-Olaria-Chave": chave,
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "verificador-ops",
        },
    )
    try:
        with urllib.request.urlopen(
            req, timeout=max(0.5, min(float(timeout_s), float(_TIMEOUT_OLARIA_S)))
        ) as resp:
            corpo = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return None, f"Olaria indisponível ({url}): {exc}"

    fichas = corpo.get("fichas") if isinstance(corpo, Mapping) else None
    if not isinstance(fichas, list) and isinstance(corpo, Mapping) and isinstance(corpo.get("yaml"), str):
        doc = yaml.safe_load(corpo["yaml"])
        fichas = doc.get("fichas") if isinstance(doc, Mapping) else None
    caps: dict[str, dict[str, str | None]] = {}
    if isinstance(fichas, list):
        for f in fichas:
            if not isinstance(f, Mapping):
                continue
            ch = str(f.get("chave") or "").strip()
            if not ch:
                continue
            slug = ch.removeprefix("capacidade:")
            lig = f.get("ligacoes") if isinstance(f.get("ligacoes"), Mapping) else {}
            caps[slug] = {
                "chave": ch,
                "mae": _slug_olaria(lig.get("componente-de") or f.get("componente-de"), "capacidade:"),
                "persona": _slug_olaria(
                    lig.get("sob-autoridade-de") or f.get("sob-autoridade-de"), "persona:"
                ),
            }
    return (caps, None) if caps else (None, "Olaria não retornou capacidades")


def _carregar_capacidades(
    retrato: Any | None,
    instancia: str,
    *,
    timeout_s: float = _TIMEOUT_OLARIA_S,
) -> tuple[dict[str, dict[str, str | None]] | None, str | None]:
    if retrato is not None:
        caps_db, _erro_db = _carregar_capacidades_retrato(retrato)
        if caps_db is not None:
            return caps_db, None
    return _carregar_capacidades_http(instancia, timeout_s=timeout_s)


def _capacidade_do_mapa(cap: str | None) -> str:
    alvo = (cap or "").strip().lower().removeprefix("capacidade:")
    return alvo.split("/")[-1]


def _avaliar_capacidade(
    cap: str,
    caps: Mapping[str, Mapping[str, str | None]],
) -> str | None:
    limpo = cap.strip().lower().removeprefix("capacidade:")
    slug = _capacidade_do_mapa(limpo)
    if slug not in caps:
        return f"capacidade '{cap}' não existe na Olaria"
    if "/" in limpo:
        mae = limpo.rsplit("/", 1)[0]
        if caps[slug].get("mae") != mae:
            return f"na Olaria, a mãe de '{slug}' é {caps[slug].get('mae') or 'nenhuma'}, não '{mae}'"
    return None


def _apontamentos_origem_e_cabecalho(
    alvo_chave: str,
    classe: str,
    caminho: str,
    cab: Mapping[str, str | None],
) -> list[Apontamento]:
    aponts: list[Apontamento] = []
    if classe in ("so-no-host", "divergente", "divergente-do-repo"):
        msg = (
            "divergente do repo"
            if classe == "divergente-do-repo"
            else "sem origem única — cópia não é forma válida de instalação"
        )
        aponts.append(
            Apontamento(
                item="V1",
                alvo=alvo_chave,
                lugar=caminho,
                exigencia=msg,
                severidade="bloqueante",
                cura="instale o verbo via release promovida ou symlink para a release",
            )
        )
    elif classe in ("copia", "copia-identica-ao-repo"):
        aponts.append(
            Apontamento(
                item="V1",
                alvo=alvo_chave,
                lugar=caminho,
                exigencia="cópia idêntica por sorte, não por mecanismo — trocar por symlink",
                severidade="bloqueante",
                cura="substitua a cópia pelo symlink da release",
            )
        )
    faltando = [k for k in ("proposito", "capacidade", "dono") if not cab[k]]
    if faltando:
        aponts.append(
            Apontamento(
                item="V2",
                alvo=alvo_chave,
                lugar=caminho,
                exigencia=f"cabeçalho incompleto: faltam {', '.join(faltando)}",
                severidade="bloqueante",
                cura="preencha propósito, capacidade e dono nas primeiras 12 linhas do script",
            )
        )
    return aponts


def _avaliar_binario_verbo(
    nome: str,
    caminho: str,
    ctx: _CtxVerbo,
) -> tuple[VereditoItem, str | None, bool]:
    classe, onde = _origem_verbo(nome, caminho, ctx.paths)

    destino_alias = os.path.realpath(caminho) if os.path.islink(caminho) else onde
    nome_dest = os.path.basename(destino_alias)
    if (
        (classe.startswith("symlink") or os.path.islink(caminho))
        and nome_dest != nome
        and nome_dest in ctx.entradas_bin
    ):
        return (
            item_veredito(
                f"verbo:{nome}", "sim", ctx.motor, servido={"origem": "alias", "destino": nome_dest}
            ),
            None,
            False,
        )

    alvo_chave = f"verbo:{nome}"
    cab = _ler_cabecalho_verbo(caminho)
    aponts = _apontamentos_origem_e_cabecalho(alvo_chave, classe, caminho, cab)
    indeterminavel = False

    cap = cab["capacidade"]
    if cap and cap != "orfa":
        if ctx.caps is None:
            indeterminavel = True
            aponts.append(
                Apontamento(
                    item="V3",
                    alvo=alvo_chave,
                    lugar="olaria",
                    exigencia=f"capacidade '{cap}': {ctx.erro_caps or 'Olaria indisponível'}",
                    severidade="bloqueante",
                    cura="restabeleça a Olaria ou casa-db e repita a verificação",
                )
            )
        else:
            erro_cap = _avaliar_capacidade(cap, ctx.caps)
            if erro_cap:
                aponts.append(
                    Apontamento(
                        item="V3",
                        alvo=alvo_chave,
                        lugar=caminho,
                        exigencia=erro_cap,
                        severidade="bloqueante",
                        cura="declare uma capacidade existente na Olaria no cabeçalho do verbo",
                    )
                )

    chave_cap, servido = _chave_e_servido_verbo(nome, classe, onde, cab, ctx.retirados)
    bloqueantes_confirmados = [
        a for a in aponts if a.severidade == "bloqueante" and not (indeterminavel and a.item == "V3")
    ]
    res = "nao" if bloqueantes_confirmados else ("nao-sei" if indeterminavel else "sim")
    return (
        VereditoItem(
            alvo=alvo_chave,
            resultado=res,
            constatacao=_CONSTATACAO_POR_RESULTADO[res],
            apontamentos=tuple(aponts),
            motor=ctx.motor,
            versao_servico=resolver_versao_servico_real(),
            servido=servido,
        ),
        chave_cap,
        indeterminavel,
    )


def _avaliar_um_verbo_por_capacidade(
    por_capacidade: Mapping[str, list[str]],
    ctx: _CtxVerbo,
) -> tuple[list[VereditoItem], bool]:
    itens: list[VereditoItem] = []
    nao_olhado = False
    bin_dir = ctx.paths["bin"]
    for cap, verbos in sorted(por_capacidade.items()):
        alvo_cap = f"capacidade:{cap}"
        verbos_txt = " ".join(verbos)
        if cap in ("(nao declarada)", "orfa"):
            ap = ("V6", bin_dir, f"{len(verbos)} verbo(s) sem capacidade válida: {verbos_txt}", "declare a capacidade válida")
            itens.append(item_veredito(alvo_cap, "nao", ctx.motor, apontamento=ap))
        elif ctx.caps is None:
            nao_olhado = True
            ap = ("V3", "olaria", ctx.erro_caps or "Olaria indisponível", "restabeleça a Olaria ou casa-db")
            itens.append(item_veredito(alvo_cap, "nao-sei", ctx.motor, apontamento=ap))
        elif cap not in ctx.caps:
            ap = ("V3", bin_dir, f"capacidade '{cap}' não existe na Olaria ({verbos_txt})", "alinhe com capacidade na Olaria")
            itens.append(item_veredito(alvo_cap, "nao", ctx.motor, apontamento=ap))
        elif len(verbos) != 1:
            ap = ("V6", bin_dir, f"{len(verbos)} verbos para a mesma capacidade: {verbos_txt}", "mantenha um único verbo ativo")
            itens.append(item_veredito(alvo_cap, "nao", ctx.motor, apontamento=ap))
        else:
            itens.append(item_veredito(alvo_cap, "sim", ctx.motor, servido={"verbos": verbos}))
    return itens, nao_olhado


def verificar_verbo(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    ambiente: AmbienteVerificacao,
    *,
    retrato: Any | None = None,
) -> list[VereditoItem]:
    """Confere os verbos no host: origem, cabeçalho, capacidade na Olaria e 1 verbo por capacidade."""
    paths = caminhos_operacao()
    bin_dir = paths["bin"]
    alvos_slugs = slugs_alvos(pedido, "verbo")
    alvos_set = set(alvos_slugs) if alvos_slugs else None
    if not os.path.isdir(bin_dir):
        raise parcial_nao_olhado(
            "bin",
            bin_dir,
            f"diretório de binários inacessível: {bin_dir}",
            [],
            proximo="ops verificar instancia verbo",
        )

    entradas_lista = sorted(os.listdir(bin_dir))
    caps, erro_caps = _carregar_capacidades(
        retrato, paths["instancia"], timeout_s=float(ambiente.prazo_s)
    )
    retirados = _carregar_retirados_porta(paths)
    ctx = _CtxVerbo(
        paths,
        frozenset(entradas_lista),
        caps,
        erro_caps,
        regua_casada.servico,
        retirados=retirados,
    )

    itens: list[VereditoItem] = []
    por_capacidade: dict[str, list[str]] = {}
    vistos_nomes: set[str] = set()
    houve_nao_olhado = False

    for nome in entradas_lista:
        if nome.startswith("_") or (alvos_set is not None and nome not in alvos_set):
            continue
        caminho = os.path.join(bin_dir, nome)
        if _origem_verbo(nome, caminho, paths)[0] == "terceiro":
            continue
        vistos_nomes.add(nome)
        item, chave_cap, indet = _avaliar_binario_verbo(nome, caminho, ctx)
        itens.append(item)
        houve_nao_olhado = houve_nao_olhado or indet
        if chave_cap is not None:
            por_capacidade.setdefault(chave_cap, []).append(nome)

    if alvos_slugs:
        for slug_req in alvos_slugs:
            if slug_req not in vistos_nomes:
                raise Recusa(
                    1,
                    "alvo-inexistente",
                    onde="alvo",
                    recebido=f"verbo:{slug_req}",
                    regra=_REGRA_PRODUCAO,
                    cura=f"'{slug_req}' não é verbo da plataforma em {bin_dir}",
                    proximo="ops verificar instancia verbo",
                )

    if not alvos_slugs:
        itens_cap, cap_nao_olhado = _avaliar_um_verbo_por_capacidade(por_capacidade, ctx)
        itens.extend(itens_cap)
        houve_nao_olhado = houve_nao_olhado or cap_nao_olhado

    if houve_nao_olhado:
        raise parcial_nao_olhado(
            "olaria",
            ",".join(pedido.alvos),
            erro_caps or "Olaria indisponível para conferir capacidades de verbos",
            itens,
            proximo="ops verificar instancia verbo",
        )
    return itens


def _resolver_harness_git(paths: Mapping[str, str]) -> str | None:
    for cand in (
        paths["harness"],
        os.path.join(paths["raiz"], "platafirma-harness"),
        os.path.join(paths["release"], "harness"),
    ):
        if cand and os.path.isdir(cand) and os.path.exists(os.path.join(cand, ".git")):
            return cand
    return None


def _calcular_atraso_skill(
    harness_git: str,
    caminho: str,
    servido: str,
    *,
    limite_mono: float | None = None,
) -> tuple[str | None, int | None, str | None]:
    """Percorre o histórico git com `-z` e `--format` para medir commits atrás do servido."""
    def _prazo() -> float | None:
        if limite_mono is None:
            return float(_TIMEOUT_CMD_S)
        restante = limite_mono - time.monotonic()
        return None if restante <= 0.0 else max(0.5, min(float(_TIMEOUT_CMD_S), restante))

    t_log = _prazo()
    if t_log is None:
        return None, None, f"tempo esgotado ao listar o histórico de {caminho}"
    rc_log, hist, err_log = _rodar_cmd(
        ["git", "-C", harness_git, "log", "-z", "--format=%H\x1f%h\x1f%ci\x1f%s", "--", caminho],
        timeout=t_log,
    )
    if rc_log != 0:
        return None, None, f"não consegui listar o histórico de {caminho}: {err_log or f'rc={rc_log}'}"
    desde: str | None = None
    depois: list[str] = []
    prefixo = servido[:_LIMITE_SHA_CURTO]
    for registro in hist.split("\x00"):
        partes = registro.split("\x1f")
        if len(partes) < _PARTES_LOG_GIT:
            continue
        t_blob = _prazo()
        if t_blob is None:
            return None, None, f"tempo esgotado ao inspecionar commits de {caminho}"
        sha_c, curto_c, data_c, assunto = partes[0], partes[1], partes[2], partes[3]
        rc_b, blob, _ = _rodar_cmd(
            ["git", "-C", harness_git, "rev-parse", f"{sha_c}:{caminho}"], timeout=t_blob
        )
        if rc_b == 0 and blob.startswith(prefixo):
            desde = f"{curto_c} {data_c} {assunto}"
            break
        depois.append(f"{curto_c} {data_c} {assunto}")
    if desde:
        return (
            f"{len(depois)} commit(s) desde que o servido subiu; servido corresponde a: {desde}",
            len(depois),
            None,
        )
    return (
        "o blob servido não existe na história da fonte (cópia editada à mão ou história reescrita)",
        None,
        None,
    )


def _resolver_manifesto_posto(paths: Mapping[str, str]) -> Path | None:
    env_manifesto = (os.environ.get("PF_POSTO_MANIFESTO") or "").strip()
    if env_manifesto:
        return Path(env_manifesto)
    for cand in (
        Path(paths["release"]) / "posto" / "gerado" / "manifesto.json",
        Path(paths["raiz"]) / "platafirma-posto" / "gerado" / "manifesto.json",
    ):
        if cand.is_file():
            return cand
    return None


def _ler_carimbos_skills_posto(
    paths: Mapping[str, str],
) -> tuple[dict[str, str] | None, Path | None, str | None]:
    manifesto = _resolver_manifesto_posto(paths)
    if manifesto is None:
        return None, None, "manifesto do posto (gerado/manifesto.json) não encontrado na release"
    try:
        dados = json.loads(manifesto.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, None, f"manifesto do posto ilegível em {manifesto}: {exc}"
    artefatos = dados.get("artefatos") if isinstance(dados, Mapping) else None
    if not isinstance(artefatos, Mapping):
        return None, None, f"manifesto do posto sem mapa 'artefatos' em {manifesto}"
    mapa: dict[str, str] = {}
    for chave, valor in artefatos.items():
        if (
            isinstance(chave, str)
            and chave.startswith(_PREFIXO_SKILL_MANIFESTO)
            and chave.endswith(_SUFIXO_SKILL_MANIFESTO)
            and isinstance(valor, str)
            and valor.strip()
        ):
            slug = chave.removeprefix(_PREFIXO_SKILL_MANIFESTO).removesuffix(_SUFIXO_SKILL_MANIFESTO)
            if slug and "/" not in slug:
                mapa[slug] = valor.strip()
    return mapa, manifesto.parent.parent, None


def _corpo_skill_normalizado(texto: str) -> str:
    normalizado = texto.replace("\r\n", "\n").replace("\r", "\n")
    sem_cabecalho = _RE_FRONTMATTER_SKILL.sub("", normalizado, count=1)
    sem_rodape = _RE_RODAPE_CARIMBO_SKILL.sub("", sem_cabecalho)
    return sem_rodape.rstrip("\n")


def _posto_diverge_do_harness(
    nome: str,
    harness_dir: str,
    posto_dir: Path | None,
) -> tuple[bool, str | None]:
    if posto_dir is None:
        return False, None
    arq_posto = posto_dir / "gerado" / "skills" / nome / "SKILL.md"
    arq_harness = Path(harness_dir) / "skills" / nome / "SKILL.md"
    if not arq_posto.is_file() or not arq_harness.is_file():
        return False, None
    try:
        corpo_posto = _corpo_skill_normalizado(arq_posto.read_text(encoding="utf-8"))
        corpo_harness = _corpo_skill_normalizado(arq_harness.read_text(encoding="utf-8"))
    except OSError as exc:
        return False, f"falha ao ler cópia da skill '{nome}' para confronto: {exc}"
    return corpo_posto != corpo_harness, None


def _extrair_blob_servido(servido: str) -> str:
    if "@" in servido:
        _, _, depois = servido.rpartition("@")
        if depois.strip():
            return depois.strip()
    return servido


@dataclass(frozen=True, slots=True)
class _CtxSkillPosto:
    harness_dir: str
    paths: Mapping[str, str]
    motor: str


def _verificar_skill_por_carimbo(
    nome: str,
    servido: str,
    fonte_blob: str,
    ctx: _CtxSkillPosto,
    itens_previos: Sequence[VereditoItem],
) -> VereditoItem:
    carimbos_posto, posto_dir, erro_posto = _ler_carimbos_skills_posto(ctx.paths)
    caminho_posto = f"gerado/skills/{nome}/SKILL.md"
    if carimbos_posto is None:
        raise parcial_nao_olhado(
            "posto",
            f"skill:{nome}",
            erro_posto or "manifesto do posto indisponível",
            itens_previos,
            proximo=f"ops verificar instancia skill:{nome} --servido {servido}",
        )
    esperado = carimbos_posto.get(nome)
    if not esperado:
        return item_veredito(
            f"skill:{nome}",
            "nao",
            ctx.motor,
            apontamento=(
                "SK2",
                caminho_posto,
                f"skill '{nome}' não consta em gerado/manifesto.json do posto",
                f"regere e promova platafirma-posto para publicar {caminho_posto}",
            ),
            servido={"fonte": fonte_blob, "servido": servido, "caminho": caminho_posto},
        )
    posto_defasado, erro_leitura = _posto_diverge_do_harness(nome, ctx.harness_dir, posto_dir)
    if erro_leitura is not None:
        raise parcial_nao_olhado(
            "posto",
            f"skill:{nome}",
            erro_leitura,
            itens_previos,
            proximo=f"ops verificar instancia skill:{nome} --servido {servido}",
        )
    servido_info = {
        "fonte": esperado,
        "servido": servido,
        "blob_fonte": fonte_blob,
        "caminho": caminho_posto,
    }
    if servido == esperado and not posto_defasado:
        return item_veredito(f"skill:{nome}", "sim", ctx.motor, servido=servido_info)
    if servido == esperado:
        return item_veredito(
            f"skill:{nome}",
            "nao",
            ctx.motor,
            apontamento=(
                "SK2",
                caminho_posto,
                f"carimbo servido ({servido}) bate com o posto, mas {caminho_posto} diverge de skills/{nome}/SKILL.md no harness",
                f"regere e promova platafirma-posto e atualize a skill '{nome}' na superfície",
            ),
            servido=servido_info,
        )
    detalhe = f"carimbo servido ({servido}) diverge da cópia vigente do posto ({esperado})"
    if posto_defasado:
        detalhe += f"; {caminho_posto} no posto também diverge de skills/{nome}/SKILL.md no harness"
    return item_veredito(
        f"skill:{nome}",
        "nao",
        ctx.motor,
        apontamento=(
            "SK2",
            caminho_posto,
            detalhe,
            f"atualize a skill '{nome}' na superfície a partir de {caminho_posto}",
        ),
        servido=servido_info,
    )


def _ler_blob_fonte_skill(
    nome: str,
    harness_git: str,
    limite_mono: float,
    itens_previos: Sequence[VereditoItem],
) -> tuple[str, str]:
    restante = limite_mono - time.monotonic()
    if restante <= 0.0:
        raise parcial_nao_olhado(
            "git",
            f"skill:{nome}",
            "tempo esgotado antes de conferir todas as skills pedidas",
            itens_previos,
        )
    caminho = f"skills/{nome}/SKILL.md"
    rc, fonte, err = _rodar_cmd(
        ["git", "-C", harness_git, "rev-parse", f"HEAD:{caminho}"],
        timeout=max(0.5, min(float(_TIMEOUT_CMD_S), restante)),
    )
    if rc != 0:
        if any(m in err for m in ("does not exist", "exists on disk, but not in", "Not a valid object")):
            raise Recusa(
                1,
                "alvo-inexistente",
                onde="alvo",
                recebido=f"skill:{nome}",
                regra=_REGRA_PRODUCAO,
                cura=f"skill '{nome}' não existe na fonte ({caminho})",
                proximo="ops verificar instancia skill",
            )
        raise parcial_nao_olhado(
            "git",
            f"skill:{nome}",
            f"falha ao ler {caminho} no git do harness: {err or f'rc={rc}'}",
            itens_previos,
        )
    return caminho, fonte


def _item_skill_sem_servido(
    nome: str,
    caminho: str,
    fonte: str,
    ctx: _CtxSkillPosto,
) -> VereditoItem:
    carimbos_posto, _, _ = _ler_carimbos_skills_posto(ctx.paths)
    info_servido: dict[str, Any] = {"fonte": fonte, "caminho": caminho}
    if carimbos_posto and nome in carimbos_posto:
        info_servido["carimbo_posto"] = carimbos_posto[nome]
    return VereditoItem(
        alvo=f"skill:{nome}",
        resultado="nao-sei",
        constatacao="inconclusivo",
        apontamentos=(
            Apontamento(
                item="SK1",
                alvo=f"skill:{nome}",
                lugar="servido",
                exigencia=(
                    "servido não informado — leia o carimbo `posto-v1-...` no fim da cópia instalada de "
                    f"{nome}/SKILL.md (ou o campo `origem:` no cabeçalho) e repasse em --servido"
                ),
                severidade="aviso",
                cura=f"ops verificar instancia skill:{nome} --servido <carimbo-ou-blob>",
            ),
        ),
        motor=ctx.motor,
        versao_servico=resolver_versao_servico_real(),
        servido=info_servido,
    )


def _avaliar_uma_skill(  # noqa: PLR0913 -- assinatura de avaliação unitária de skill
    nome: str,
    servido: str,
    harness_git: str,
    ctx: _CtxSkillPosto,
    limite_mono: float,
    itens_previos: Sequence[VereditoItem],
) -> VereditoItem:
    caminho, fonte = _ler_blob_fonte_skill(nome, harness_git, limite_mono, itens_previos)
    if not servido:
        return _item_skill_sem_servido(nome, caminho, fonte, ctx)
    if servido.startswith(_PREFIXO_CARIMBO_POSTO):
        return _verificar_skill_por_carimbo(nome, servido, fonte, ctx, itens_previos)
    blob_servido = _extrair_blob_servido(servido)
    if fonte.startswith(blob_servido) or blob_servido.startswith(fonte[:_LIMITE_SHA_CURTO]):
        return item_veredito(
            f"skill:{nome}",
            "sim",
            ctx.motor,
            servido={"fonte": fonte, "servido": blob_servido[:_LIMITE_SHA_CURTO]},
        )
    detalhe, atraso, erro_hist = _calcular_atraso_skill(
        harness_git, caminho, blob_servido, limite_mono=limite_mono
    )
    if erro_hist is not None:
        parcial = item_veredito(
            f"skill:{nome}",
            "nao-sei",
            ctx.motor,
            servido={"fonte": fonte, "servido": blob_servido[:_LIMITE_SHA_CURTO]},
        )
        raise parcial_nao_olhado("git", f"skill:{nome}", erro_hist, [*itens_previos, parcial])
    return item_veredito(
        f"skill:{nome}",
        "nao",
        ctx.motor,
        apontamento=(
            "SK2",
            caminho,
            detalhe or "blob servido diverge da fonte",
            f"atualize a skill '{nome}' na superfície a partir de {caminho}",
        ),
        servido={
            "fonte": fonte,
            "servido": blob_servido[:_LIMITE_SHA_CURTO],
            "atraso_commits": atraso,
        },
    )


def verificar_skill(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Compara o carimbo do posto ou o blob servido (`--servido`) com a fonte da skill."""
    paths = caminhos_operacao()
    nomes = slugs_alvos(pedido, "skill")
    harness_git = _resolver_harness_git(paths)
    harness_dir = harness_git or paths["harness"]

    if not nomes:
        skills_dir = os.path.join(harness_dir, "skills")
        disponiveis = sorted(os.listdir(skills_dir)) if os.path.isdir(skills_dir) else []
        return [
            VereditoItem(
                alvo="skill:*",
                resultado="nao-sei",
                constatacao="inconclusivo",
                apontamentos=(
                    Apontamento(
                        item="SK0",
                        alvo="skill:*",
                        lugar="servido",
                        exigencia=(
                            "skill e carimbo --servido não informados; informe "
                            "`ops verificar instancia skill:<nome> --servido <carimbo-ou-blob>`"
                        ),
                        severidade="aviso",
                        cura="leia o carimbo posto-v1-... no fim de SKILL.md (ou o campo origem: no cabeçalho) e passe em --servido",
                    ),
                ),
                motor=regua_casada.servico,
                versao_servico=resolver_versao_servico_real(),
                servido={"skills_disponiveis": disponiveis},
            )
        ]

    if not harness_git:
        raise parcial_nao_olhado(
            "git",
            ",".join(f"skill:{n}" for n in nomes),
            f"repositório git do harness inacessível em {harness_dir}",
            [],
            proximo=f"ops verificar instancia skill:{nomes[0]} --servido <carimbo-ou-blob>",
        )

    limite_mono = time.monotonic() + max(0.5, float(ambiente.prazo_s))
    servido = (pedido.servido or "").strip()
    ctx = _CtxSkillPosto(harness_dir=harness_dir, paths=paths, motor=regua_casada.servico)
    itens: list[VereditoItem] = []

    for nome in nomes:
        itens.append(_avaliar_uma_skill(nome, servido, harness_git, ctx, limite_mono, itens))
    return itens


def listar_timers_usuario() -> tuple[list[str] | None, str | None]:
    """Lista os timers do systemd --user instalados na conta."""
    env_sd = derivar_ambiente_systemd()
    rc, out, err = _rodar_cmd(
        [
            "systemctl",
            "--user",
            "list-units",
            "--type=timer",
            "--all",
            "--no-pager",
            "--no-legend",
            "--plain",
            "--output=json",
        ],
        env=env_sd,
    )
    if rc != 0:
        msg = (err or out or f"rc={rc}").splitlines()[0]
        return None, f"não listei os timers do systemd --user: {msg}"
    try:
        bruto = json.loads(out or "[]")
    except ValueError as exc:
        return None, f"saída JSON inválida do systemd --user: {exc}"
    if not isinstance(bruto, list):
        return None, "saída inesperada ao listar timers do systemd --user"
    return [str(u["unit"]) for u in bruto if isinstance(u, Mapping) and u.get("unit")], None


def _checar_regras_timer(
    timer: str,
    svc: str,
    dt: Mapping[str, str],
    ds: Mapping[str, str],
    ctx: _CtxJobs,
) -> tuple[str | None, list[str]]:
    frag_t, frag_s = dt.get("FragmentPath", ""), ds.get("FragmentPath", "")
    de_sistema = frag_t.startswith(units.UNIT_SISTEMA) and frag_s.startswith(units.UNIT_SISTEMA)
    quem = "sistema (pacote do SO)" if de_sistema else ctx.decl.get(timer)
    faltou: list[str] = []
    if not quem:
        faltou.append(
            "sem declarante: nem harness/instalar, nem core/units-da-instancia.json, "
            "nem unit de rotina com ficha ativa, nem pacote do sistema"
        )
    elif svc not in ctx.decl and not de_sistema:
        faltou.append(f"{svc} sem declarante (o timer tem: {quem})")
    if not de_sistema:
        for rot, frag in ((timer, frag_t), (svc, frag_s)):
            if frag and os.path.islink(frag):
                txt = os.readlink(frag)
                if not txt.startswith(ctx.release.rstrip("/") + "/"):
                    faltou.append(f"{rot} é link para {txt}, fora do atalho estável {ctx.release}")
        corpo = " ".join([ds.get("ExecStart", ""), ds.get("WorkingDirectory", "")])
        if ctx.raiz and (ctx.raiz.rstrip("/") + "/") in corpo + "/":
            faltou.append(f"{svc} roda da bancada ({ctx.raiz}), não da release")
    # `disabled` só olha ~/.config; a unit que um alvo puxa pela outra pasta da conta também sobe no boot.
    if dt.get("UnitFileState") != "enabled" and not dt.get("WantedBy"):
        faltou.append(f"{timer} {dt.get('UnitFileState') or 'sem estado'}: não sobe no boot")
    if ds.get("Result", "success") != "success":
        faltou.append(f"{svc}: última execução {ds.get('Result')}")
    return quem, faltou


def _avaliar_timer_job(timer: str, ctx: _CtxJobs) -> tuple[VereditoItem, bool]:
    dt, e1 = units.systemctl_show(timer, ["Unit", "FragmentPath", "UnitFileState", "WantedBy", "ActiveState"])
    svc = (dt or {}).get("Unit", "")
    ds, e2 = (
        units.systemctl_show(
            svc, ["FragmentPath", "ExecStart", "EnvironmentFiles", "WorkingDirectory", "Result"]
        )
        if svc
        else (None, "sem unit alvo")
    )
    if e1 or e2 or dt is None or ds is None:
        ap = ("JB0", timer, f"systemctl show falhou: {e1 or e2}", "verifique o systemd de usuário")
        return item_veredito(f"jobs:{timer}", "nao-sei", ctx.motor, apontamento=ap), True

    frag_t, frag_s = dt.get("FragmentPath", ""), ds.get("FragmentPath", "")
    geradas = [(n, units.eh_unit_gerada(units.le_unit(f))) for n, f in ((timer, frag_t), (svc, frag_s))]
    if any(eh for _, eh in geradas):
        fichas, e_fichas = ctx.fichas_fn()
        if e_fichas:
            ap = ("JB0", timer, f"não li as fichas de rotina: {e_fichas}", "restabeleça acesso às fichas")
            return item_veredito(f"jobs:{timer}", "nao-sei", ctx.motor, apontamento=ap), True
        for nome_u, eh in geradas:
            slug = nome_u.rsplit(".", 1)[0]
            if eh and slug in fichas:
                ctx.decl.setdefault(nome_u, f"rotina@{slug}")

    quem, faltou = _checar_regras_timer(timer, svc, dt, ds, ctx)
    if faltou:
        return (
            VereditoItem(
                alvo=f"jobs:{timer}",
                resultado="nao",
                constatacao="divergente",
                apontamentos=tuple(
                    Apontamento(
                        item="JB1",
                        alvo=f"jobs:{timer}",
                        lugar=frag_t or timer,
                        exigencia=motivo,
                        severidade="bloqueante",
                        cura="converja a unit a partir da release promovida",
                    )
                    for motivo in faltou
                ),
                motor=ctx.motor,
                versao_servico=resolver_versao_servico_real(),
                servido={"declarante": quem or "", "unit_file_state": dt.get("UnitFileState", "")},
            ),
            False,
        )
    return (
        item_veredito(
            f"jobs:{timer}",
            "sim",
            ctx.motor,
            servido={"declarante": quem or "", "unit_file_state": dt.get("UnitFileState", "")},
        ),
        False,
    )


def _checar_esperados_jobs(
    timers: Sequence[str],
    esperados: set[str],
    ctx: _CtxJobs,
) -> tuple[list[VereditoItem], bool]:
    itens: list[VereditoItem] = []
    nao_olhado = False
    conjunto = set(timers)
    ausentes: list[tuple[str, str, str]] = [
        (t, f"declarado por {ctx.decl[t]} e não agendado nesta conta", "instale e habilite o timer pela release")
        for t in sorted(esperados - conjunto)
    ]
    fichas, e_fichas = ctx.fichas_fn()
    if e_fichas:
        nao_olhado = True
        itens.append(
            item_veredito(
                "jobs:rotina",
                "nao-sei",
                ctx.motor,
                apontamento=("JB0", "rotina", f"não li as fichas de rotina: {e_fichas}", "restabeleça acesso às fichas"),
            )
        )
    for slug, ficha in sorted(fichas.items()):
        if ficha.get("trigger_tipo") == "timer" and f"{slug}.timer" not in conjunto:
            ausentes.append(
                (
                    f"{slug}.timer",
                    f"declarado por rotina@{slug} e não agendado nesta conta",
                    "habilite a unit da rotina no systemd de usuário",
                )
            )
    for nome_t, exig, cura in ausentes:
        itens.append(item_veredito(f"jobs:{nome_t}", "nao", ctx.motor, apontamento=("JB2", "systemd-user", exig, cura)))
    return itens, nao_olhado


def verificar_jobs(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    _ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Confere os timers do systemd --user contra declarantes, release e último resultado."""
    paths = caminhos_operacao()
    release = paths["release"]
    alvos_slugs = slugs_alvos(pedido, "jobs")
    alvos_set = set(alvos_slugs) if alvos_slugs else None
    decl, esperados, faltas = units.declarantes_de_jobs(release)

    lidas: list[tuple[dict[str, Any], str | None]] = []

    def _fichas_ativas() -> tuple[dict[str, Any], str | None]:
        if not lidas:
            lidas.append(units.fichas_de_rotina(paths["bin_irmaos"]))
        return lidas[0]

    timers, erro_timers = listar_timers_usuario()
    if timers is None:
        alvo_jobs = pedido.alvos[0] if pedido.alvos else "jobs:*"
        return [
            item_veredito(
                alvo_jobs,
                "nao-sei",
                regua_casada.servico,
                apontamento=(
                    "JB0",
                    "systemd-user",
                    erro_timers or "systemd --user indisponível",
                    "verifique o systemd --user desta conta e repita ops verificar instancia jobs",
                ),
            )
        ]

    ctx = _CtxJobs(decl, release, paths["raiz"], _fichas_ativas, regua_casada.servico)
    itens: list[VereditoItem] = [
        item_veredito(
            f"jobs:{falta}",
            "nao-sei",
            ctx.motor,
            apontamento=("JB0", release, falta, "verifique o manifesto de units na release"),
        )
        for falta in faltas
    ]

    vistos_timers: set[str] = set()
    for timer in timers:
        if alvos_set is not None and timer not in alvos_set and timer.removesuffix(".timer") not in alvos_set:
            continue
        vistos_timers.add(timer)
        vistos_timers.add(timer.removesuffix(".timer"))
        item, _ = _avaliar_timer_job(timer, ctx)
        itens.append(item)

    if alvos_slugs:
        for slug_req in alvos_slugs:
            if slug_req in vistos_timers:
                continue
            nome_timer = slug_req if slug_req.endswith(".timer") else f"{slug_req}.timer"
            if nome_timer not in esperados:
                raise Recusa(
                    1,
                    "alvo-inexistente",
                    onde="alvo",
                    recebido=f"jobs:{slug_req}",
                    regra=_REGRA_PRODUCAO,
                    cura=f"timer '{slug_req}' não encontrado no systemd --user nem nos declarantes",
                    proximo="ops verificar instancia jobs",
                )
            ap = ("JB2", "systemd-user", f"declarado por {decl[nome_timer]} e não agendado nesta conta", "habilite o timer")
            itens.append(item_veredito(f"jobs:{nome_timer}", "nao", ctx.motor, apontamento=ap))

    if not alvos_slugs:
        itens_esp, _ = _checar_esperados_jobs(timers, esperados, ctx)
        itens.extend(itens_esp)

    return itens


def verificar_unit(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Executa `setup-<nome>.sh --check` sem root para as units declaradas."""
    paths = caminhos_operacao()
    release = paths["release"]
    alvos_req = slugs_alvos(pedido, "unit")
    alvos: list[str] = []
    if alvos_req:
        for alvo in alvos_req:
            norm = alvo
            for suf in _SUFIXOS_UNIT:
                if norm.endswith(suf):
                    norm = norm.removesuffix(suf)
                    break
            if norm not in _SETUPS_UNIT_CHECK:
                raise Recusa(
                    1,
                    "alvo-inexistente",
                    onde="alvo",
                    recebido=f"unit:{alvo}",
                    regra=_REGRA_PRODUCAO,
                    cura=(
                        f"unit sem --check declarado: '{alvo}' "
                        f"(válidas: {', '.join(sorted(_SETUPS_UNIT_CHECK))})"
                    ),
                    proximo="ops verificar instancia unit",
                )
            if norm not in alvos:
                alvos.append(norm)
    else:
        alvos = sorted(_SETUPS_UNIT_CHECK)

    limite_mono = time.monotonic() + max(0.5, float(ambiente.prazo_s))
    itens: list[VereditoItem] = []
    houve_nao_olhado = False

    for nome in alvos:
        familia, rel = _SETUPS_UNIT_CHECK[nome]
        script = os.path.join(release, familia, rel)
        alvo_chave = f"unit:{nome}"
        if not os.path.isfile(script):
            houve_nao_olhado = True
            ap = ("UN0", script, f"setup ausente na release: {script}", "promova a release da família")
            itens.append(item_veredito(alvo_chave, "nao-sei", regua_casada.servico, apontamento=ap))
            continue

        restante = limite_mono - time.monotonic()
        if restante <= 0.0:
            houve_nao_olhado = True
            ap = ("UN0", script, "tempo esgotado antes de rodar setup --check", "repita com prazo maior")
            itens.append(item_veredito(alvo_chave, "nao-sei", regua_casada.servico, apontamento=ap))
            continue

        rc, out, err = _rodar_cmd(
            ["bash", script, "--check"],
            timeout=max(0.5, min(float(_TIMEOUT_SETUP_S), restante)),
        )
        serv = {"script": script, "rc": rc}
        if rc == 0:
            itens.append(item_veredito(alvo_chave, "sim", regua_casada.servico, servido=serv))
            continue

        linhas = [ln.strip() for ln in (out + "\n" + err).splitlines() if ln.strip()]
        detalhe = "; ".join(linhas[:5]) or f"setup --check saiu {rc}"
        if rc == 1 and "nao consegui ler" not in detalhe.lower():
            ap = ("UN1", script, detalhe, f"converja a unit com o instalador {script}")
            itens.append(item_veredito(alvo_chave, "nao", regua_casada.servico, apontamento=ap, servido=serv))
        else:
            houve_nao_olhado = True
            ap = ("UN0", script, detalhe, "verifique permissões de leitura do --check e repita")
            itens.append(item_veredito(alvo_chave, "nao-sei", regua_casada.servico, apontamento=ap, servido=serv))

    if houve_nao_olhado:
        raise parcial_nao_olhado(
            "unit",
            ",".join(pedido.alvos),
            "uma ou mais units não puderam ser conferidas por --check",
            itens,
            proximo="ops verificar instancia unit",
        )
    return itens


def _dono_e_motivo(comentario: str) -> tuple[str | None, str | None]:
    baixo = comentario.lower()
    idx_dono = baixo.find("dono:")
    idx_motivo = baixo.find("motivo:")
    if idx_dono < 0 or idx_motivo < 0 or idx_motivo < idx_dono:
        return None, None
    dono = comentario[idx_dono + len("dono:") : idx_motivo].strip().strip("·-—|,;").strip()
    motivo = comentario[idx_motivo + len("motivo:") :].strip()
    return (dono or None), (motivo or None)


def _ler_excecoes_procedencia(
    caminho: str,
) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]], list[str]]:
    texto = Path(caminho).read_text(encoding="utf-8", errors="replace")
    por_nome: dict[str, tuple[str, str]] = {}
    por_classe: dict[str, tuple[str, str]] = {}
    erros: list[str] = []
    for num, linha in enumerate(texto.splitlines(), 1):
        limpa = linha.strip()
        for marca, destino in (("permite-classe:", por_classe), ("permite:", por_nome)):
            if not limpa.startswith(marca):
                continue
            nome, _, comentario = limpa[len(marca) :].partition("#")
            nome = nome.strip()
            if nome.startswith("<") or nome.endswith(">"):
                break
            dono, motivo = _dono_e_motivo(comentario)
            if not nome:
                erros.append(f"linha {num}: `{marca}` sem nome")
            elif not dono or not motivo:
                erros.append(f"linha {num}: exceção '{nome}' sem dono e/ou motivo declarados")
            elif destino is por_classe and nome not in _CLASSES_EXCECAO_PROCEDENCIA:
                erros.append(
                    f"linha {num}: classe '{nome}' não existe — conhecidas: "
                    + ", ".join(sorted(_CLASSES_EXCECAO_PROCEDENCIA))
                )
            else:
                destino[nome] = (dono, motivo)
            break
    return por_nome, por_classe, erros


def _avaliar_entrada_procedencia(
    nome: str,
    ctx: _CtxProcedencia,
) -> tuple[VereditoItem, bool]:
    caminho = os.path.join(ctx.bin_dir, nome)
    destino = os.path.realpath(caminho)
    e_link = os.path.islink(caminho)
    alvo_chave = f"procedencia:{nome}"

    if not os.path.exists(caminho):
        ap = ("PC0", caminho, f"symlink quebrado sem destino: {destino}", "corrija ou remova o symlink")
        return item_veredito(alvo_chave, "nao-sei", ctx.motor, apontamento=ap, servido={"destino": destino, "quebrado": True}), True

    prefixos_rel = (ctx.fam_bin + os.sep, "/opt/platafirma" + os.sep)
    link_rel = e_link and os.readlink(caminho).startswith(prefixos_rel)
    dentro_harness = (
        destino == ctx.raiz_harness
        or destino.startswith((ctx.raiz_harness + os.sep, *prefixos_rel))
        or link_rel
    )
    if dentro_harness:
        return item_veredito(alvo_chave, "sim", ctx.motor, servido={"origem": "harness", "destino": destino}), False
    if nome in ctx.por_nome:
        return (
            item_veredito(
                alvo_chave,
                "sim",
                ctx.motor,
                servido={"origem": "excecao", "dono": ctx.por_nome[nome][0], "destino": destino},
            ),
            False,
        )
    if not e_link and not _e_script(caminho) and "binario-de-terceiro" in ctx.por_classe:
        return (
            item_veredito(
                alvo_chave,
                "sim",
                ctx.motor,
                servido={"origem": "excecao-classe", "dono": ctx.por_classe["binario-de-terceiro"][0]},
            ),
            False,
        )

    detalhe = (
        "arquivo comum em ~/AI/bin — cópia não é forma válida de instalação"
        if not e_link
        else f"link para fora do harness sem exceção: {destino}"
    )
    ap = ("PC2", caminho, detalhe, "mova para o harness ou declare exceção em docs/procedencia-do-harness.md")
    return item_veredito(alvo_chave, "nao", ctx.motor, apontamento=ap, servido={"origem": "fora", "destino": destino}), False


def verificar_procedencia(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    _ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Confere a procedência de cada entrada em `~/AI/bin` contra harness/release e exceções."""
    paths = caminhos_operacao()
    bin_dir = paths["bin"]
    doc_proc = os.path.join(paths["harness"], "docs", "procedencia-do-harness.md")
    if not os.path.isfile(doc_proc):
        cand_rel = os.path.join(paths["release"], "harness", "docs", "procedencia-do-harness.md")
        if os.path.isfile(cand_rel):
            doc_proc = cand_rel

    try:
        por_nome, por_classe, erros_lista = _ler_excecoes_procedencia(doc_proc)
    except OSError as exc:
        raise parcial_nao_olhado(
            "procedencia",
            doc_proc,
            f"lista de exceções inacessível em {doc_proc}: {exc}",
            [],
            proximo="ops verificar instancia procedencia",
        ) from exc

    if not os.path.isdir(bin_dir):
        raise parcial_nao_olhado(
            "bin",
            bin_dir,
            f"diretório de execução inacessível: {bin_dir}",
            [],
            proximo="ops verificar instancia procedencia",
        )

    ctx = _CtxProcedencia(
        bin_dir=bin_dir,
        raiz_harness=os.path.realpath(paths["harness"]),
        fam_bin=os.path.join(paths["prod_raiz"], "platafirma-harness"),
        por_nome=por_nome,
        por_classe=por_classe,
        motor=regua_casada.servico,
    )
    itens: list[VereditoItem] = [
        item_veredito(
            f"procedencia:lista-{idx}",
            "nao",
            ctx.motor,
            apontamento=("PC1", doc_proc, erro, "corrija a linha em docs/procedencia-do-harness.md"),
        )
        for idx, erro in enumerate(erros_lista, 1)
    ]

    alvos_slugs = slugs_alvos(pedido, "procedencia")
    alvos_set = set(alvos_slugs) if alvos_slugs else None
    vistos_nomes: set[str] = set()
    houve_quebrado = False
    for nome in sorted(os.listdir(bin_dir)):
        if alvos_set is not None and nome not in alvos_set:
            continue
        vistos_nomes.add(nome)
        item, quebrado = _avaliar_entrada_procedencia(nome, ctx)
        itens.append(item)
        houve_quebrado = houve_quebrado or quebrado

    if alvos_slugs:
        for slug_req in alvos_slugs:
            if slug_req not in vistos_nomes:
                raise Recusa(
                    1,
                    "alvo-inexistente",
                    onde="alvo",
                    recebido=f"procedencia:{slug_req}",
                    regra=_REGRA_PRODUCAO,
                    cura=f"'{slug_req}' não é entrada de {bin_dir}",
                    proximo="ops verificar instancia procedencia",
                )

    if houve_quebrado:
        raise parcial_nao_olhado(
            "procedencia",
            ",".join(pedido.alvos),
            "há symlink quebrado em ~/AI/bin cujo destino não pôde ser resolvido",
            itens,
            proximo="ops verificar instancia procedencia",
        )
    return itens


def _versao_do_pacote(pacote: str) -> str:
    """Versão instalada do pacote no host, ou vazio quando ele não está instalado."""
    rc, out, err = _rodar_cmd(["dpkg-query", "-W", "-f=${db:Status-Status} ${Version}", pacote])
    if rc not in (0, 1):
        raise OSError(f"dpkg-query saiu {rc}: {err or 'sem saída'}")
    estado, _, versao = out.partition(" ")
    return versao.strip() if rc == 0 and estado == "installed" else ""


def _pino_confere(pino: str, instalada: str) -> bool:
    """Diz se o pacote instalado é o do pino, que pode omitir a época e a revisão do empacotador."""
    fixada = pino.split("+sha256:", 1)[0]
    sem_epoca = instalada.split(":", 1)[-1]
    return bool(fixada) and (
        sem_epoca == fixada or sem_epoca.startswith((f"{fixada}-", f"{fixada}~", f"{fixada}+"))
    )


def _verificar_dependencias_host(
    motor: str,
    chaves: Sequence[str],
    itens_verbos: Sequence[VereditoItem],
) -> list[VereditoItem]:
    """Compara o pino de cada dependência do host vinda de pacote apt com a versão instalada.

    `chaves` vazia confere todas. Binário baixado fora do apt não entra, porque o host não guarda a versão dele.
    """
    from dependencias_gabarito import ErroGabaritoIndisponivel, ler_fichas_dependencia_externa

    itens: list[VereditoItem] = []
    try:
        fichas = {
            f["chave"]: f
            for f in ler_fichas_dependencia_externa()
            if f["chave"].startswith(_PREFIXO_DEPENDENCIA_HOST) and f["origem"].startswith(_ORIGEM_APT)
        }
        for chave in chaves or sorted(fichas):
            ficha = fichas.get(chave)
            if ficha is None:
                raise Recusa(
                    1,
                    "alvo-inexistente",
                    onde="alvo",
                    recebido=f"ferramental:{chave}",
                    regra=_REGRA_PRODUCAO,
                    cura=f"'{chave}' não é dependência do host instalada por pacote apt",
                    proximo="ops verificar instancia ferramental",
                )
            pacote = ficha["origem"].rsplit("/", 1)[-1]
            instalada = _versao_do_pacote(pacote)
            confere = _pino_confere(ficha["pino"], instalada)
            apontamento = (
                "FE3",
                chave,
                f"a ficha fixa {ficha['pino'] or 'nenhuma versão'} e o host tem {instalada or 'nenhum pacote'} ({pacote})",
                f"troque o pino de {chave} pela versão instalada ou instale no host a versão da ficha",
            )
            itens.append(
                item_veredito(
                    f"ferramental:{chave}",
                    "sim" if confere else "nao",
                    motor,
                    apontamento=None if confere else apontamento,
                    servido={"pacote": pacote, "instalada": instalada, "pino": ficha["pino"]},
                )
            )
    except (ErroGabaritoIndisponivel, OSError) as exc:
        raise parcial_nao_olhado(
            "ferramental",
            _PREFIXO_DEPENDENCIA_HOST,
            f"não consegui comparar as dependências do host com as fichas: {exc}",
            [*itens_verbos, *itens],
            proximo="ops verificar instancia ferramental",
        ) from exc
    return itens


def verificar_ferramental(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    _ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Confere se todo verbo da porta executa e se os pacotes do host têm a versão da ficha."""
    paths = caminhos_operacao()
    arq = os.path.join(paths["harness"], "registro", "porta.yaml")
    if not os.path.isfile(arq):
        arq = os.path.join(paths["release"], "harness", "registro", "porta.yaml")
    try:
        doc = yaml.safe_load(Path(arq).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise parcial_nao_olhado(
            "ferramental",
            arq,
            f"não consegui ler registro/porta.yaml em {arq}: {exc}",
            [],
            proximo="ops verificar instancia ferramental",
        ) from exc

    verbos = doc.get("verbos") if isinstance(doc, Mapping) else None
    if not isinstance(verbos, Mapping):
        ap = ("FE1", arq, "registro/porta.yaml sem mapa 'verbos'", "corrija o mapa 'verbos'")
        return [item_veredito("ferramental:porta.yaml", "nao", regua_casada.servico, apontamento=ap)]

    alvos_slugs = slugs_alvos(pedido, "ferramental")
    alvos_host = [s for s in alvos_slugs or [] if s.startswith(_PREFIXO_DEPENDENCIA_HOST)]
    alvos_verbos = [s for s in alvos_slugs or [] if s not in alvos_host]
    if alvos_verbos:
        for slug_req in alvos_verbos:
            if slug_req not in verbos:
                raise Recusa(
                    1,
                    "alvo-inexistente",
                    onde="alvo",
                    recebido=f"ferramental:{slug_req}",
                    regra=_REGRA_PRODUCAO,
                    cura=f"verbo '{slug_req}' não está declarado em registro/porta.yaml",
                    proximo="ops verificar instancia ferramental",
                )

    def _eh_exec(caminho: str) -> bool:
        return os.path.isfile(caminho) and os.access(caminho, os.X_OK)

    slugs = alvos_verbos if alvos_slugs else sorted(str(k) for k in verbos)
    itens: list[VereditoItem] = []
    for slug in slugs:
        em_release = _eh_exec(os.path.join(paths["bin_irmaos"], slug))
        em_bin = _eh_exec(os.path.join(paths["bin"], slug))
        alvo_chave = f"ferramental:{slug}"
        if em_release or em_bin:
            itens.append(
                item_veredito(
                    alvo_chave,
                    "sim",
                    regua_casada.servico,
                    servido={"em_release": em_release, "em_bin": em_bin},
                )
            )
        else:
            ap = (
                "FE2",
                arq,
                f"verbo '{slug}' declarado em registro/porta.yaml não é executável servido em bin/",
                f"publique bin/{slug} na release ou retire o verbo de registro/porta.yaml",
            )
            itens.append(
                item_veredito(
                    alvo_chave,
                    "nao",
                    regua_casada.servico,
                    apontamento=ap,
                    servido={"em_release": False, "em_bin": False},
                )
            )
    if alvos_host or not alvos_slugs:
        itens.extend(_verificar_dependencias_host(regua_casada.servico, alvos_host, itens))
    return itens
