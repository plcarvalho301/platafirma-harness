"""regua_front — detector da régua de front da Taipa no serviço de lint (#4847).

Executa `node regua/lint.mjs --portao --sem L15 --json` sobre a árvore limpa de
`platafirma-ui` e traduz os achados bloqueantes em `Apontamento`. Quando o binário
`node` falta, `regua/lint.mjs` não existe, o prazo de 20s estoura, a saída é 5 ou
inesperada ou o JSON é inválido, devolve `inconclusivo=True` com o motivo em
`nao_julgados` para a guarda barrar sem verde falso.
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

from .resultado import Apontamento

REPOSITORIO_UI = "platafirma-ui"
SCRIPT_REGUA_REL = Path("regua") / "lint.mjs"
PRAZO_PADRAO_S = 20.0
_EXIT_OK = 0
_EXIT_ACHADOS = 1
_EXIT_NAO_MEDIU = 5
CURA_PADRAO = "Corrija a violação apontada pela régua de front (stack:taipa) antes de entrar no tronco."


@dataclass(frozen=True, slots=True)
class OpcoesReguaFront:
    """Parâmetros de execução da régua estática de front sobre `platafirma-ui`."""

    sha_base: str | None = None
    sha_alvo: str | None = None
    git_dir: Path | None = None
    vistas: Mapping[str, Sequence[str]] | None = None
    prazo_s: float = PRAZO_PADRAO_S
    curas: Mapping[str, str] = field(default_factory=dict)
    node_bin: str | None = None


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


def _montar_comando(
    node_bin: str,
    raiz: Path,
    opcoes: OpcoesReguaFront,
    vistas_path: Path | None,
) -> list[str]:
    script = raiz / SCRIPT_REGUA_REL
    cmd = [
        node_bin,
        str(script),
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
) -> list[Apontamento]:
    brutos = dados.get("achados")
    if not isinstance(brutos, list):
        return []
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
                severidade="bloqueante",
                id=regra,
            )
        )
    return apontamentos


def _interpretar_saida(
    proc: subprocess.CompletedProcess[str],
    curas: Mapping[str, str],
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
        apontamentos = _traduzir_achados(dados, curas)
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
    script = raiz_res / SCRIPT_REGUA_REL
    if not script.is_file():
        return [], (f"regua-de-front: {SCRIPT_REGUA_REL.as_posix()} ausente na árvore",), True

    node_bin = opts.node_bin or shutil.which("node")
    if not node_bin:
        return [], ("regua-de-front: binário node ausente no ambiente",), True

    with _arquivo_vistas_temporario(opts.vistas) as vistas_path:
        cmd = _montar_comando(node_bin, raiz_res, opts, vistas_path)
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

    return _interpretar_saida(proc, opts.curas)
