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
_MAX_LINHAS_COMENTARIO = 400
_LIMITE_SHA_CURTO = 12
_TIMEOUT_CMD_S = 30
_TIMEOUT_SETUP_S = 60
_TIMEOUT_OLARIA_S = 15
_PARTES_LOG_GIT = 4

_MECANISMOS_DA_CASCA: Mapping[tuple[str, str], str] = {
    ("preferencia", "ler"): "casca",
    ("preferencia", "escrever"): "casca",
    ("ops", "listar"): "casca",
    ("tarefas", "espera-dono"): "casca",
}
_RE_LINHA_DE_ATO = re.compile(
    r"^#\s*(face|rotulo|volta|atalho)\s*:\s*([A-Za-z0-9_-]+(?:\s+--[A-Za-z0-9_-]+)?)\s*=\s*(.*?)\s*$"
)
_RE_MECANISMO = re.compile(r"^#\s*(face|mecanismo|rotulo|atalho)\s*:\s*([A-Za-z0-9_-]+)\s*=\s*(.*?)\s*$")
_CLASSES_EXCECAO_PROCEDENCIA = frozenset({"binario-de-terceiro"})
_PAPEIS_FORA_DA_PORTA = frozenset({"especialista", "interno"})
_SETUPS_UNIT_CHECK: Mapping[str, tuple[str, str]] = {
    "leitor": ("leitor-escritor", "deploy/setup-leitor.sh"),
    "prior-secao": ("conhecimento", "rag/deploy/setup-prior-secao.sh"),
}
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


def _iterar_bloco_comentario(caminho: str) -> list[str]:
    if not os.path.isfile(caminho):
        return []
    linhas_com: list[str] = []
    with open(caminho, encoding="utf-8", errors="replace") as fh:
        for idx, linha in enumerate(fh):
            if idx >= _MAX_LINHAS_COMENTARIO:
                break
            if idx == 0 and linha.startswith("#!"):
                continue
            limpa = linha.strip()
            if limpa.startswith("#"):
                linhas_com.append(limpa)
            elif limpa:
                break
    return linhas_com


def _atos_de_face_sem_texto(caminho: str) -> list[tuple[str, list[str]]]:
    campos_por_tipo: dict[str, dict[str, str]] = {"face": {}, "rotulo": {}, "volta": {}}
    for linha in _iterar_bloco_comentario(caminho):
        m = _RE_LINHA_DE_ATO.match(linha)
        if m and m.group(1) in campos_por_tipo:
            campos_por_tipo[m.group(1)][m.group(2)] = m.group(3)
    faces = campos_por_tipo["face"]
    rotulos = campos_por_tipo["rotulo"]
    voltas = campos_por_tipo["volta"]
    saida: list[tuple[str, list[str]]] = []
    for ato, face in faces.items():
        if not face:
            continue
        modos = sorted({k for d in (rotulos, voltas) for k in d if k.startswith(f"{ato} --")})
        for chave in modos or [ato]:
            faltam = [c for c, d in (("rotulo:", rotulos), ("volta:", voltas)) if not d.get(chave)]
            if faltam:
                saida.append((chave, faltam))
    return saida


def _mecanismo_fora_da_regra(nome: str, caminho: str) -> list[str]:
    motivos: list[str] = []
    mecanismos: dict[str, str] = {}
    for linha in _iterar_bloco_comentario(caminho):
        m = _RE_MECANISMO.match(linha)
        if not m:
            continue
        campo, ato, valor = m.groups()
        if campo == "face" and valor.strip().lower() == "casca":
            motivos.append(
                f"face: {ato}=casca — casca é componente, não face; o ato da casca vai em mecanismo:"
            )
        elif campo == "mecanismo":
            mecanismos[ato] = valor
    for ato, valor in mecanismos.items():
        if _MECANISMOS_DA_CASCA.get((nome, ato)) != valor:
            motivos.append(f"mecanismo: {ato}={valor} fora dos pares permitidos")
    return motivos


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
        with urllib.request.urlopen(req, timeout=_TIMEOUT_OLARIA_S) as resp:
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
) -> tuple[dict[str, dict[str, str | None]] | None, str | None]:
    if retrato is not None:
        caps_db, _erro_db = _carregar_capacidades_retrato(retrato)
        if caps_db is not None:
            return caps_db, None
    return _carregar_capacidades_http(instancia)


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
    if os.environ.get("PF_CONFERIR_ORIGEM", "1") == "0":
        classe, onde = "rev", caminho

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

    for motivo_mec in _mecanismo_fora_da_regra(nome, caminho):
        aponts.append(
            Apontamento(
                item="V4",
                alvo=alvo_chave,
                lugar=caminho,
                exigencia=motivo_mec,
                severidade="bloqueante",
                cura="ajuste as linhas face:/mecanismo: conforme os pares permitidos da casca",
            )
        )
    for ato_face, faltam in _atos_de_face_sem_texto(caminho):
        aponts.append(
            Apontamento(
                item="V5",
                alvo=alvo_chave,
                lugar=caminho,
                exigencia=f"ato de face '{ato_face}' sem {' nem '.join(faltam)}",
                severidade="aviso",
                cura="declare rotulo: e volta: para o ato de face",
            )
        )

    chave_cap, servido = _chave_e_servido_verbo(nome, classe, onde, cab, ctx.retirados)
    bloqueantes = [a for a in aponts if a.severidade == "bloqueante"]
    res = "nao" if bloqueantes and not indeterminavel else ("nao-sei" if indeterminavel else "sim")
    return (
        VereditoItem(
            alvo=alvo_chave,
            resultado=res,
            constatacao=_CONSTATACAO_POR_RESULTADO[res],
            apontamentos=tuple(aponts),
            motor=ctx.motor,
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
    _ambiente: AmbienteVerificacao,
    *,
    retrato: Any | None = None,
) -> list[VereditoItem]:
    """Confere os verbos no host: origem, cabeçalho, capacidade na Olaria e 1 verbo por capacidade."""
    paths = caminhos_operacao()
    bin_dir = paths["bin"]
    alvo = slug_alvo_unico(pedido, "verbo")
    if not os.path.isdir(bin_dir):
        raise parcial_nao_olhado(
            "bin",
            bin_dir,
            f"diretório de binários inacessível: {bin_dir}",
            [],
            proximo="ops verificar instancia verbo",
        )

    entradas_lista = sorted(os.listdir(bin_dir))
    caps, erro_caps = _carregar_capacidades(retrato, paths["instancia"])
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
    vistos = 0
    houve_nao_olhado = False

    for nome in entradas_lista:
        if nome.startswith("_") or (alvo and alvo != nome):
            continue
        caminho = os.path.join(bin_dir, nome)
        if _origem_verbo(nome, caminho, paths)[0] == "terceiro":
            continue
        vistos += 1
        item, chave_cap, indet = _avaliar_binario_verbo(nome, caminho, ctx)
        itens.append(item)
        houve_nao_olhado = houve_nao_olhado or indet
        if chave_cap is not None:
            por_capacidade.setdefault(chave_cap, []).append(nome)

    if alvo and vistos == 0:
        raise Recusa(
            1,
            "alvo-inexistente",
            onde="alvo",
            recebido=f"verbo:{alvo}",
            regra=_REGRA_PRODUCAO,
            cura=f"'{alvo}' não é verbo da plataforma em {bin_dir}",
            proximo="ops verificar instancia verbo",
        )

    if not alvo:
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
) -> tuple[str | None, int | None, str | None]:
    """Percorre o histórico git com `-z` e `--format` para medir commits atrás do servido."""
    rc_log, hist, err_log = _rodar_cmd(
        ["git", "-C", harness_git, "log", "-z", "--format=%H\x1f%h\x1f%ci\x1f%s", "--", caminho]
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
        sha_c, curto_c, data_c, assunto = partes[0], partes[1], partes[2], partes[3]
        rc_b, blob, _ = _rodar_cmd(["git", "-C", harness_git, "rev-parse", f"{sha_c}:{caminho}"])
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


def verificar_skill(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    _ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Compara o blob servido (`--servido`) com `HEAD:skills/<nome>/SKILL.md`."""
    paths = caminhos_operacao()
    nome = slug_alvo_unico(pedido, "skill")
    harness_git = _resolver_harness_git(paths)
    harness_dir = harness_git or paths["harness"]

    if not nome:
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
                            "`ops verificar instancia skill:<nome> --servido <blob>`"
                        ),
                        severidade="aviso",
                        cura="leia o campo origem: em /mnt/skills/user/<nome>/SKILL.md e passe em --servido",
                    ),
                ),
                motor=regua_casada.servico,
                servido={"skills_disponiveis": disponiveis},
            )
        ]

    if not harness_git:
        raise parcial_nao_olhado(
            "git",
            f"skill:{nome}",
            f"repositório git do harness inacessível em {harness_dir}",
            [],
            proximo=f"ops verificar instancia skill:{nome} --servido <blob>",
        )

    caminho = f"skills/{nome}/SKILL.md"
    rc, fonte, err = _rodar_cmd(["git", "-C", harness_git, "rev-parse", f"HEAD:{caminho}"])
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
            [],
        )

    servido = (pedido.servido or "").strip()
    if not servido:
        return [
            VereditoItem(
                alvo=f"skill:{nome}",
                resultado="nao-sei",
                constatacao="inconclusivo",
                apontamentos=(
                    Apontamento(
                        item="SK1",
                        alvo=f"skill:{nome}",
                        lugar="servido",
                        exigencia=(
                            "servido não informado — leia o campo `origem:` do front-matter em "
                            f"/mnt/skills/user/{nome}/SKILL.md e repasse em --servido"
                        ),
                        severidade="aviso",
                        cura=f"ops verificar instancia skill:{nome} --servido <blob>",
                    ),
                ),
                motor=regua_casada.servico,
                servido={"fonte": fonte, "caminho": caminho},
            )
        ]

    if fonte.startswith(servido) or servido.startswith(fonte[:_LIMITE_SHA_CURTO]):
        return [
            item_veredito(
                f"skill:{nome}",
                "sim",
                regua_casada.servico,
                servido={"fonte": fonte, "servido": servido[:_LIMITE_SHA_CURTO]},
            )
        ]

    detalhe, atraso, erro_hist = _calcular_atraso_skill(harness_git, caminho, servido)
    if erro_hist is not None:
        parcial = item_veredito(
            f"skill:{nome}",
            "nao-sei",
            regua_casada.servico,
            servido={"fonte": fonte, "servido": servido[:_LIMITE_SHA_CURTO]},
        )
        raise parcial_nao_olhado("git", f"skill:{nome}", erro_hist, [parcial])

    return [
        item_veredito(
            f"skill:{nome}",
            "nao",
            regua_casada.servico,
            apontamento=(
                "SK2",
                caminho,
                detalhe or "blob servido diverge da fonte",
                f"atualize a skill '{nome}' na superfície a partir de {caminho}",
            ),
            servido={
                "fonte": fonte,
                "servido": servido[:_LIMITE_SHA_CURTO],
                "atraso_commits": atraso,
            },
        )
    ]


def _listar_timers_usuario() -> tuple[list[str] | None, str | None]:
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
            "nem unit de automação com ficha ativa, nem pacote do sistema"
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
    if dt.get("UnitFileState") != "enabled":
        faltou.append(f"{timer} {dt.get('UnitFileState') or 'sem estado'}: não sobe no boot")
    if ds.get("Result", "success") != "success":
        faltou.append(f"{svc}: última execução {ds.get('Result')}")
    return quem, faltou


def _avaliar_timer_job(timer: str, ctx: _CtxJobs) -> tuple[VereditoItem, bool]:
    dt, e1 = units.systemctl_show(timer, ["Unit", "FragmentPath", "UnitFileState", "ActiveState"])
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
            ap = ("JB0", timer, f"não li as fichas de automação: {e_fichas}", "restabeleça acesso às fichas")
            return item_veredito(f"jobs:{timer}", "nao-sei", ctx.motor, apontamento=ap), True
        for nome_u, eh in geradas:
            slug = nome_u.rsplit(".", 1)[0]
            if eh and slug in fichas:
                ctx.decl.setdefault(nome_u, f"automacao@{slug}")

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
) -> list[VereditoItem]:
    itens: list[VereditoItem] = []
    conjunto = set(timers)
    ausentes: list[tuple[str, str, str]] = [
        (t, f"declarado por {ctx.decl[t]} e não agendado nesta conta", "instale e habilite o timer pela release")
        for t in sorted(esperados - conjunto)
    ]
    fichas, _e_fichas = ctx.fichas_fn()
    for slug, ficha in sorted(fichas.items()):
        if ficha.get("trigger_tipo") == "timer" and f"{slug}.timer" not in conjunto:
            ausentes.append(
                (
                    f"{slug}.timer",
                    f"declarado por automacao@{slug} e não agendado nesta conta",
                    "habilite a unit da automação no systemd de usuário",
                )
            )
    for nome_t, exig, cura in ausentes:
        itens.append(item_veredito(f"jobs:{nome_t}", "nao", ctx.motor, apontamento=("JB2", "systemd-user", exig, cura)))
    return itens


def verificar_jobs(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    _ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Confere os timers do systemd --user contra declarantes, release e último resultado."""
    paths = caminhos_operacao()
    release = paths["release"]
    alvo = slug_alvo_unico(pedido, "jobs")
    decl, esperados, faltas = units.declarantes_de_jobs(release)

    lidas: list[tuple[dict[str, Any], str | None]] = []

    def _fichas_ativas() -> tuple[dict[str, Any], str | None]:
        if not lidas:
            lidas.append(units.fichas_de_automacao(paths["bin_irmaos"]))
        return lidas[0]

    timers, erro_timers = _listar_timers_usuario()
    if timers is None:
        raise parcial_nao_olhado(
            "systemd",
            ",".join(pedido.alvos),
            erro_timers or "systemd --user indisponível",
            [],
            proximo="ops verificar instancia jobs",
        )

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
    houve_nao_olhado = bool(faltas)

    vistos = 0
    for timer in timers:
        if alvo and alvo not in (timer, timer.removesuffix(".timer")):
            continue
        vistos += 1
        item, nao_olhado = _avaliar_timer_job(timer, ctx)
        itens.append(item)
        houve_nao_olhado = houve_nao_olhado or nao_olhado

    if alvo and vistos == 0:
        nome_timer = alvo if alvo.endswith(".timer") else f"{alvo}.timer"
        if nome_timer not in esperados:
            raise Recusa(
                1,
                "alvo-inexistente",
                onde="alvo",
                recebido=f"jobs:{alvo}",
                regra=_REGRA_PRODUCAO,
                cura=f"timer '{alvo}' não encontrado no systemd --user nem nos declarantes",
                proximo="ops verificar instancia jobs",
            )
        ap = ("JB2", "systemd-user", f"declarado por {decl[nome_timer]} e não agendado nesta conta", "habilite o timer")
        itens.append(item_veredito(f"jobs:{nome_timer}", "nao", ctx.motor, apontamento=ap))

    if not alvo:
        itens.extend(_checar_esperados_jobs(timers, esperados, ctx))

    if houve_nao_olhado:
        raise parcial_nao_olhado(
            "systemd",
            ",".join(pedido.alvos),
            "uma ou mais fontes de jobs não puderam ser lidas",
            itens,
            proximo="ops verificar instancia jobs",
        )
    return itens


def verificar_unit(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    _ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Executa `setup-<nome>.sh --check` sem root para as units declaradas."""
    paths = caminhos_operacao()
    release = paths["release"]
    alvo = slug_alvo_unico(pedido, "unit")
    norm = alvo
    if norm:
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

    alvos = [norm] if norm else sorted(_SETUPS_UNIT_CHECK)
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

        rc, out, err = _rodar_cmd(["bash", script, "--check"], timeout=_TIMEOUT_SETUP_S)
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

    alvo = slug_alvo_unico(pedido, "procedencia")
    vistos = 0
    houve_quebrado = False
    for nome in sorted(os.listdir(bin_dir)):
        if alvo and alvo != nome:
            continue
        vistos += 1
        item, quebrado = _avaliar_entrada_procedencia(nome, ctx)
        itens.append(item)
        houve_quebrado = houve_quebrado or quebrado

    if alvo and vistos == 0:
        raise Recusa(
            1,
            "alvo-inexistente",
            onde="alvo",
            recebido=f"procedencia:{alvo}",
            regra=_REGRA_PRODUCAO,
            cura=f"'{alvo}' não é entrada de {bin_dir}",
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


def verificar_ferramental(
    pedido: PedidoVerificacao,
    regua_casada: ReguaCasada,
    _ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Confere se todo verbo declarado em `registro/porta.yaml` resolve executável em `bin/`."""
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

    alvo = slug_alvo_unico(pedido, "ferramental")
    if alvo and alvo not in verbos:
        raise Recusa(
            1,
            "alvo-inexistente",
            onde="alvo",
            recebido=f"ferramental:{alvo}",
            regra=_REGRA_PRODUCAO,
            cura=f"verbo '{alvo}' não está declarado em registro/porta.yaml",
            proximo="ops verificar instancia ferramental",
        )

    slugs = [alvo] if alvo else sorted(str(k) for k in verbos)
    itens: list[VereditoItem] = []
    for slug in slugs:
        em_harness = os.path.exists(os.path.join(paths["harness"], "bin", slug))
        em_bin = os.path.exists(os.path.join(paths["bin"], slug))
        alvo_chave = f"ferramental:{slug}"
        if em_harness or em_bin:
            itens.append(
                item_veredito(
                    alvo_chave,
                    "sim",
                    regua_casada.servico,
                    servido={"em_harness": em_harness, "em_bin": em_bin},
                )
            )
        else:
            ap = (
                "FE2",
                arq,
                f"verbo '{slug}' declarado em registro/porta.yaml não existe em bin/",
                f"publique bin/{slug} ou retire o verbo de registro/porta.yaml",
            )
            itens.append(
                item_veredito(
                    alvo_chave,
                    "nao",
                    regua_casada.servico,
                    apontamento=ap,
                    servido={"em_harness": False, "em_bin": False},
                )
            )
    return itens
