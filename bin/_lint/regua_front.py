"""regua_front — detector da régua de front da Taipa no serviço de lint (#4847, #4918).

Executa `node regua/lint.mjs` sobre `platafirma-ui` (perfil `pleno`, regime bloqueante,
na própria árvore candidata) e sobre os diretórios de tela mapeados de `platafirma-core`,
`platafirma-conhecimento` e `platafirma-harness` (perfis `html-proprio` e `ponte-terceiro`,
regime de aviso, invocando `regua/lint.mjs` e `taipa/contrato.json` da release servida de
`platafirma-ui`). Quando a release servida de `platafirma-ui`, o binário `node`, o script
ou o contrato falham, o prazo de 20s estoura, a saída é 5 ou inesperada ou o JSON é
inválido, devolve `inconclusivo=True` com o motivo em `nao_julgados`, sem verde falso.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .front import raizes_release_padrao
from .resultado import Apontamento

REPOSITORIO_UI = "platafirma-ui"
SCRIPT_REGUA_REL = Path("regua") / "lint.mjs"
CONTRATO_TAIPA_REL = Path("taipa") / "contrato.json"
PERFIL_PLENO = "pleno"
PERFIL_HTML_PROPRIO = "html-proprio"
PERFIL_PONTE_TERCEIRO = "ponte-terceiro"
PERFIS_VALIDOS = frozenset({PERFIL_PLENO, PERFIL_HTML_PROPRIO, PERFIL_PONTE_TERCEIRO})
PRAZO_PADRAO_S = 20.0
_EXIT_OK = 0
_EXIT_ACHADOS = 1
_EXIT_NAO_MEDIU = 5
CURA_PADRAO = "Corrija a violação apontada pela régua de front (stack:taipa) antes de entrar no tronco."


@dataclass(frozen=True, slots=True)
class EntradaMapaTela:
    """Associa um diretório de tela de repositório externo ao perfil da régua."""

    diretorio: str
    perfil: str


# Mapa fechado de diretórios de tela fora de platafirma-ui (2026.4910.r1; wiki fora do mapa).
MAPA_TELAS_POR_REPOSITORIO: Mapping[str, tuple[EntradaMapaTela, ...]] = {
    "platafirma-core": (
        EntradaMapaTela("landing", PERFIL_HTML_PROPRIO),
        EntradaMapaTela("keycloak-themes/platafirma/login", PERFIL_PONTE_TERCEIRO),
    ),
    "platafirma-conhecimento": (
        EntradaMapaTela("casa-site", PERFIL_PONTE_TERCEIRO),
    ),
    "platafirma-harness": (
        EntradaMapaTela("controle/harness_controle", PERFIL_HTML_PROPRIO),
    ),
}


@dataclass(frozen=True, slots=True)
class OpcoesReguaFront:
    """Parâmetros de execução da régua estática de front sobre telas da casa."""

    sha_base: str | None = None
    sha_alvo: str | None = None
    git_dir: Path | None = None
    vistas: Mapping[str, Sequence[str]] | None = None
    prazo_s: float = PRAZO_PADRAO_S
    curas: Mapping[str, str] = field(default_factory=dict)
    node_bin: str | None = None
    perfil: str = PERFIL_PLENO
    alvos: Sequence[str] = ()
    severidade: str = "bloqueante"
    raiz_taipa: Path | None = None


def curas_do_gabarito(lista: Mapping[str, Any] | None) -> dict[str, str]:
    """Extrai o mapa `{item_id: cura}` da ficha `gabarito:regua-de-front`."""
    if not lista:
        return {}
    curas: dict[str, str] = {}
    for item in lista.get("itens", ()):
        if not isinstance(item, Mapping):
            continue
        ident = str(item.get("id") or "").strip()
        cura = str(item.get("cura") or "").strip()
        if ident and cura:
            curas[ident] = cura
    return curas


@contextmanager
def _arquivo_vistas_temporario(
    vistas: Mapping[str, Sequence[str]] | None,
) -> Iterator[Path | None]:
    if vistas is None:
        yield None
        return
    caminho: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".json",
            prefix="pf-vistas-",
            encoding="utf-8",
            delete=False,
        ) as arq:
            payload = {str(k): [str(a) for a in v] for k, v in vistas.items()}
            json.dump(payload, arq, ensure_ascii=False)
            caminho = Path(arq.name)
        yield caminho
    finally:
        if caminho is not None:
            caminho.unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class _OrigemRegua:
    script: Path
    contrato: Path | None = None


def _resolver_origem_regua(
    raiz: Path,
    opcoes: OpcoesReguaFront,
) -> tuple[_OrigemRegua | None, str | None]:
    if opcoes.perfil not in PERFIS_VALIDOS:
        return None, f"regua-de-front: perfil desconhecido '{opcoes.perfil}'"

    if opcoes.perfil == PERFIL_PLENO:
        script = raiz / SCRIPT_REGUA_REL
        if not script.is_file():
            return None, f"regua-de-front: {SCRIPT_REGUA_REL.as_posix()} ausente na árvore"
        return _OrigemRegua(script=script), None

    raiz_taipa = (
        Path(opcoes.raiz_taipa).resolve()
        if opcoes.raiz_taipa is not None
        else raizes_release_padrao().get(REPOSITORIO_UI)
    )
    if raiz_taipa is None or not raiz_taipa.is_dir():
        return None, "regua-de-front: release servida de platafirma-ui indisponível"

    script = raiz_taipa / SCRIPT_REGUA_REL
    if not script.is_file():
        return (
            None,
            f"regua-de-front: {SCRIPT_REGUA_REL.as_posix()} ausente na release servida de platafirma-ui",
        )
    contrato = raiz_taipa / CONTRATO_TAIPA_REL
    if not contrato.is_file():
        return (
            None,
            f"regua-de-front: {CONTRATO_TAIPA_REL.as_posix()} ausente na release servida de platafirma-ui",
        )
    return _OrigemRegua(script=script, contrato=contrato), None


def _montar_comando(
    node_bin: str,
    origem: _OrigemRegua,
    raiz: Path,
    opcoes: OpcoesReguaFront,
    vistas_path: Path | None,
) -> list[str]:
    if opcoes.perfil != PERFIL_PLENO:
        cmd = [
            node_bin,
            str(origem.script),
            "--raiz",
            str(raiz),
            "--contrato",
            str(origem.contrato),
            "--perfil",
            opcoes.perfil,
            "--json",
        ]
        cmd.extend(str(a) for a in opcoes.alvos)
        return cmd

    cmd = [
        node_bin,
        str(origem.script),
        "--raiz",
        str(raiz),
        "--portao",
        "--sem",
        "L15",
        "--json",
    ]
    if opcoes.sha_base:
        cmd.extend(["--base", opcoes.sha_base])
    if opcoes.sha_alvo:
        cmd.extend(["--alvo", opcoes.sha_alvo])
    if opcoes.git_dir is not None:
        cmd.extend(["--git-dir", str(opcoes.git_dir)])
    if vistas_path is not None:
        cmd.extend(["--vistas", str(vistas_path)])
    cmd.extend(str(a) for a in opcoes.alvos)
    return cmd


def _extrair_nao_medidas(dados: Mapping[str, Any]) -> tuple[str, ...]:
    brutas = dados.get("naoMedidas")
    if not isinstance(brutas, list):
        return ()
    saida: list[str] = []
    for item in brutas:
        if not isinstance(item, Mapping):
            continue
        regra = str(item.get("regra") or "regua-de-front").strip()
        motivo = str(item.get("motivo") or "não medida").strip()
        saida.append(f"{regra}: {motivo}")
    return tuple(dict.fromkeys(saida))


def _traduzir_achados(
    dados: Mapping[str, Any],
    curas: Mapping[str, str],
    *,
    severidade: str = "bloqueante",
) -> list[Apontamento]:
    brutos = dados.get("achados")
    if not isinstance(brutos, list):
        return []
    sev_final = "bloqueante" if severidade == "bloqueante" else "aviso"
    apontamentos: list[Apontamento] = []
    for item in brutos:
        if not isinstance(item, Mapping):
            continue
        regra = str(item.get("regra") or "regua-de-front").strip()
        arquivo = str(item.get("arquivo") or REPOSITORIO_UI).strip()
        linha_raw = item.get("linha")
        linha = int(linha_raw) if isinstance(linha_raw, int) and linha_raw > 0 else 1
        msg = str(item.get("msg") or regra).strip()
        apontamentos.append(
            Apontamento(
                arquivo=arquivo,
                linha=linha,
                o_que_fere=f"{regra}: {msg}",
                cura=curas.get(regra, CURA_PADRAO),
                severidade=sev_final,
                id=regra,
            )
        )
    return apontamentos


def _interpretar_saida(
    proc: subprocess.CompletedProcess[str],
    curas: Mapping[str, str],
    *,
    severidade: str = "bloqueante",
) -> tuple[list[Apontamento], tuple[str, ...], bool]:
    bruto = (proc.stdout or "").strip()
    try:
        dados = json.loads(bruto) if bruto else None
    except ValueError:
        dados = None

    if not isinstance(dados, Mapping):
        detalhe = (proc.stderr or "").strip() or f"saída {proc.returncode} sem JSON válido"
        return [], (f"regua-de-front: {detalhe}",), True

    nao_medidas = _extrair_nao_medidas(dados)
    if proc.returncode == _EXIT_OK:
        if nao_medidas:
            return [], nao_medidas, True
        return [], (), False

    if proc.returncode == _EXIT_ACHADOS:
        apontamentos = _traduzir_achados(dados, curas, severidade=severidade)
        if not apontamentos:
            return [], ("regua-de-front: saída 1 sem achados no retorno JSON",), True
        return apontamentos, nao_medidas, bool(nao_medidas)

    if proc.returncode == _EXIT_NAO_MEDIU and nao_medidas:
        return [], nao_medidas, True

    detalhe = (proc.stderr or "").strip() or f"saída inesperada {proc.returncode}"
    motivos = nao_medidas or (f"regua-de-front: {detalhe}",)
    return [], motivos, True


def verificar_regua_front(
    raiz: Path,
    *,
    opcoes: OpcoesReguaFront | None = None,
) -> tuple[list[Apontamento], tuple[str, ...], bool]:
    """Executa a régua de front sobre `raiz` e devolve `(apontamentos, nao_julgados, inconclusivo)`."""
    opts = opcoes or OpcoesReguaFront()
    raiz_res = Path(raiz).resolve()
    origem, erro_origem = _resolver_origem_regua(raiz_res, opts)
    if erro_origem is not None or origem is None:
        return [], (erro_origem or "regua-de-front: origem da régua indisponível",), True

    node_bin = opts.node_bin or shutil.which("node")
    if not node_bin:
        return [], ("regua-de-front: binário node ausente no ambiente",), True

    vistas_ef = opts.vistas if opts.perfil == PERFIL_PLENO else None
    with _arquivo_vistas_temporario(vistas_ef) as vistas_path:
        cmd = _montar_comando(node_bin, origem, raiz_res, opts, vistas_path)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=opts.prazo_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return [], (f"regua-de-front: prazo de {opts.prazo_s:.0f}s esgotado",), True
        except OSError as exc:
            return [], (f"regua-de-front: falha ao executar node: {exc}",), True

    return _interpretar_saida(proc, opts.curas, severidade=opts.severidade)
