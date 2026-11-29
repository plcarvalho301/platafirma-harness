"""Compilador da vista de alcance (`registro/vista-alcance.yaml`) na promoção (incidente #4498).

Deriva `casa.capacidades` e `casa.classes_legadas_escrita` diretamente da fonte única
de verdade — o catálogo vivo de `shape` na Olaria (`127.0.0.1:8103`) — mantendo intactos
os contratos estáticos declarados em `registro/vista-alcance.yaml` (`versao`, metadados de
`casa`, `outros_verbos` e `verificar`), conforme Política 0001 e Política 0003.

Regras de derivação:
1. Classes reservadas a outros verbos cuja morada não é `git` (hoje `tarefas` no rastreador
   e `seg` no cofre) e `segredo` nunca entram no alcance de escrita de `casa`.
2. Cada capacidade já declarada em `casa.capacidades` recebe as classes da Olaria ligadas
   a ela, preservando o recorte de leitura da variante `ontologia`.
3. Toda outra classe da Olaria que seja instanciável (`instanciavel != false`), não seja
   calculada de eventos (`calculada_de_eventos != true`) e não esteja reservada em
   `outros_verbos` entra em `casa.classes_legadas_escrita`, eliminando bloqueios classe a
   classe enquanto a capacidade dona não liga seu próprio escritor.
4. O artefato grava metadados de procedência (`fornada`, `sha`, `compilado_em`, `digest`)
   e troca o arquivo atomicamente; em falha, não altera o arquivo existente.

Códigos de saída:
- 0: vista compilada e gravada (ou validada em `--ensaio`)
- 2: erro de argumentos de linha de comando
- 3: Olaria indisponível, segredo ausente ou resposta sem catálogo
- 4: `registro/vista-alcance.yaml` base inválido ou capacidade declarada sem classes
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Auto-reexec no Python do venv harness quando chamado pelo python3 do sistema sem PyYAML.
try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover
    _VENV_PY = (
        Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
        / "venv"
        / "harness"
        / "bin"
        / "python"
    )
    if _VENV_PY.is_file() and Path(sys.executable).resolve() != _VENV_PY.resolve():
        os.execv(str(_VENV_PY), [str(_VENV_PY), *sys.argv])
    raise

import terceiros_olaria

SAIDA_OK = 0
SAIDA_USO = 2
SAIDA_DEPENDENCIA = 3
SAIDA_COMPILACAO = 4

OLARIA_URL_PADRAO = "http://127.0.0.1:8103"
PRAZO_OLARIA_S = 10.0
HTTP_OK = 200
_CABECALHO_YAML = (
    "# registro/vista-alcance.yaml — espelho derivado da vista de alcance na release (Política 0001).\n"
    "#\n"
    "# Fonte única lida por platafirma-leitor-escritor@escrita/portao.py e @leitura/resolvedor.py e por lib/verificador/portoes.py\n"
    "# sem chamada de rede no arranque. Compilado do catálogo vivo de shapes da Olaria na promoção\n"
    "# (`python -m vista_alcance.gerar`); não remende classes à mão sem recompilar.\n"
)


class ErroOlariaIndisponivel(RuntimeError):
    """Olaria inacessível, sem credencial ou devolveu resposta inválida."""


class ErroCompilacaoVista(RuntimeError):
    """Base de vista-alcance inválida ou catálogo inconsistente (saída 4)."""


@dataclass(frozen=True, slots=True)
class DadosCatalogoShapes:
    """Recorte do catálogo de `shape` lido da Olaria."""

    fornada: str
    shapes: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True, slots=True)
class OpcoesCompilacaoVista:
    """Opções de execução da compilação de `registro/vista-alcance.yaml`."""

    saida: Path | None = None
    ensaio: bool = False
    consultar_shapes: Callable[[], DadosCatalogoShapes] | None = None
    compilado_em: str | None = None


@dataclass(frozen=True, slots=True)
class ResultadoCompilacaoVista:
    """Resumo imutável da compilação da vista de alcance."""

    fornada: str
    digest: str
    caminho: Path
    total_capacidades: int
    total_legadas: int
    total_classes_casa: int


def _digest_canonico(dados: Mapping[str, Any]) -> str:
    serializado = json.dumps(dados, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serializado.encode("utf-8")).hexdigest()


def _gravar_texto_atomico(destino: Path, texto: str) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_nome = tempfile.mkstemp(
        prefix=f".{destino.name}.",
        suffix=".tmp",
        dir=str(destino.parent),
    )
    tmp_path = Path(tmp_nome)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as arq:
            arq.write(texto)
            arq.flush()
            os.fsync(arq.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, destino)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _extrair_shapes_yaml(texto_yaml: str) -> tuple[str, tuple[dict[str, Any], ...]]:
    try:
        carregado = yaml.safe_load(texto_yaml) if texto_yaml else {}
    except yaml.YAMLError as exc:
        raise ErroOlariaIndisponivel(f"YAML inválido devolvido pela Olaria para shape: {exc}") from exc

    if isinstance(carregado, Mapping):
        brutos = carregado.get("classes") or carregado.get("fichas") or ()
    elif isinstance(carregado, list):
        brutos = carregado
    else:
        brutos = ()

    if not isinstance(brutos, Sequence) or isinstance(brutos, (str, bytes)):
        raise ErroOlariaIndisponivel("resposta da Olaria para shape não trouxe lista de classes")

    shapes: list[dict[str, Any]] = []
    fornada = ""
    for item in brutos:
        if not isinstance(item, Mapping):
            continue
        slug = str(item.get("slug") or item.get("chave") or "").strip().removeprefix("shape:")
        if not slug:
            continue
        normalizado = dict(item)
        normalizado["slug"] = slug
        shapes.append(normalizado)
        if not fornada and item.get("versao"):
            fornada = str(item["versao"]).strip()
    if not shapes:
        raise ErroOlariaIndisponivel("catálogo de shape na Olaria veio vazio")
    return fornada, tuple(shapes)


def _requisitar_envelope_shapes(base_url: str, segredo: str, prazo: float) -> Mapping[str, Any]:
    payload = json.dumps({"classe": "shape", "chaves": [], "fichas": True}).encode()
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Olaria-Chave": segredo,
    }
    req = urllib.request.Request(f"{base_url.rstrip('/')}/ler", data=payload, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=prazo) as resp:
            if resp.status != HTTP_OK:
                raise ErroOlariaIndisponivel(f"Olaria respondeu status {resp.status} ao ler shape")
            bruto = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detalhe = exc.read().decode("utf-8", errors="replace")
        raise ErroOlariaIndisponivel(f"Olaria HTTP {exc.code} ao ler shape: {detalhe[:200]}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ErroOlariaIndisponivel(f"Olaria sem resposta em {base_url} ({exc})") from exc

    try:
        envelope = json.loads(bruto)
    except json.JSONDecodeError as exc:
        raise ErroOlariaIndisponivel(f"JSON inválido da Olaria ao ler shape: {exc}") from exc
    if not isinstance(envelope, Mapping):
        raise ErroOlariaIndisponivel("envelope JSON inválido da Olaria ao ler shape")
    return envelope


def consultar_shapes_olaria(env: Mapping[str, str] | None = None) -> DadosCatalogoShapes:
    """Consulta todas as `shape` do catálogo vivo na Olaria."""
    ambiente = dict(env) if env is not None else dict(os.environ)
    segredo = terceiros_olaria._ler_segredo("OLARIA_CHAVE", ambiente)
    if not segredo:
        raise ErroOlariaIndisponivel("segredo OLARIA_CHAVE ausente no ambiente e no cofre da instância")
    base_url = str(terceiros_olaria._ler_segredo("OLARIA_URL", ambiente) or OLARIA_URL_PADRAO).strip()
    prazo = float(ambiente.get("PF_VISTA_OLARIA_TIMEOUT_S") or PRAZO_OLARIA_S)

    envelope = _requisitar_envelope_shapes(base_url, segredo, prazo)
    fornada_yaml, shapes = _extrair_shapes_yaml(str(envelope.get("yaml") or ""))
    fornada = str(envelope.get("fornada") or fornada_yaml or "desconhecida").strip()
    return DadosCatalogoShapes(fornada=fornada, shapes=shapes)


def _classes_reservadas(outros_verbos: Mapping[str, Any]) -> frozenset[str]:
    """Classes reservadas a verbos de morada não-git (ex.: rastreador, cofre) + `segredo`."""
    reservadas: set[str] = {"segredo"}
    for nome_verbo, spec in outros_verbos.items():
        if not isinstance(spec, Mapping):
            raise ErroCompilacaoVista(f"outros_verbos.{nome_verbo} deve ser um objeto")
        if str(spec.get("morada") or "").strip() == "git":
            continue
        classes = spec.get("classes")
        if not isinstance(classes, list) or not all(isinstance(c, str) and c.strip() for c in classes):
            raise ErroCompilacaoVista(f"outros_verbos.{nome_verbo}.classes deve ser lista de nomes")
        reservadas.update(c.strip() for c in classes)
    return frozenset(reservadas)


def _validar_base_vista(
    base: Mapping[str, Any],
) -> tuple[int, Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]]:
    versao = base.get("versao")
    if isinstance(versao, bool) or not isinstance(versao, int) or versao <= 0:
        raise ErroCompilacaoVista(f"versao inválida na base: {versao!r}")
    casa_base = base.get("casa")
    outros_base = base.get("outros_verbos")
    if not isinstance(casa_base, Mapping) or not isinstance(outros_base, Mapping):
        raise ErroCompilacaoVista("base de vista-alcance deve declarar as seções `casa` e `outros_verbos`")
    caps_base = casa_base.get("capacidades")
    if not isinstance(caps_base, Mapping) or not caps_base:
        raise ErroCompilacaoVista("base de vista-alcance deve declarar `casa.capacidades` não vazio")
    return versao, casa_base, caps_base, outros_base


def _classificar_shapes(
    shapes: Sequence[Mapping[str, Any]],
    caps_declaradas: Sequence[str],
    reservadas: frozenset[str],
) -> tuple[dict[str, list[str]], list[str]]:
    por_capacidade: dict[str, set[str]] = {cap: set() for cap in caps_declaradas}
    elegiveis_legadas: set[str] = set()

    for shape in shapes:
        slug = str(shape.get("slug") or "").strip()
        if not slug or slug in reservadas:
            continue
        cap = str(shape.get("capacidade") or "").strip().removeprefix("capacidade:").strip()
        if cap in por_capacidade:
            por_capacidade[cap].add(slug)
        elif shape.get("instanciavel") is not False and shape.get("calculada_de_eventos") is not True:
            elegiveis_legadas.add(slug)

    capacidades_out: dict[str, list[str]] = {}
    em_capacidades: set[str] = set()
    for cap in caps_declaradas:
        itens = sorted(por_capacidade[cap])
        if not itens:
            raise ErroCompilacaoVista(
                f"capacidade declarada `casa.capacidades.{cap}` ficou sem nenhuma classe na Olaria"
            )
        capacidades_out[cap] = itens
        em_capacidades.update(itens)

    return capacidades_out, sorted(elegiveis_legadas - em_capacidades - reservadas)


def derivar_vista_alcance(
    base: Mapping[str, Any],
    catalogo: DadosCatalogoShapes,
    *,
    sha: str,
    compilado_em: str | None = None,
) -> dict[str, Any]:
    """Deriva o documento completo de `vista-alcance.yaml` preservando contratos estáticos."""
    versao, casa_base, caps_base, outros_base = _validar_base_vista(base)
    reservadas = _classes_reservadas(outros_base)
    caps_nomes = [str(c) for c in caps_base]
    capacidades_out, legadas_out = _classificar_shapes(catalogo.shapes, caps_nomes, reservadas)

    casa_out: dict[str, Any] = {
        "verbo_dono": str(casa_base.get("verbo_dono") or "").strip(),
        "variantes": list(casa_base.get("variantes") or []),
        "regime": str(casa_base.get("regime") or "").strip(),
        "morada": str(casa_base.get("morada") or "").strip(),
        "formas_suportadas": list(casa_base.get("formas_suportadas") or []),
        "capacidades": capacidades_out,
        "classes_legadas_escrita": legadas_out,
    }
    if not casa_out["verbo_dono"] or not casa_out["regime"] or not casa_out["morada"]:
        raise ErroCompilacaoVista("seção `casa` incompleta na base de vista-alcance")

    verificar_base = base.get("verificar")
    corpo_sem_proc: dict[str, Any] = {
        "versao": versao,
        "casa": casa_out,
        "outros_verbos": dict(outros_base),
    }
    if isinstance(verificar_base, Mapping):
        corpo_sem_proc["verificar"] = dict(verificar_base)

    digest = _digest_canonico(corpo_sem_proc)
    agora = compilado_em or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    resultado: dict[str, Any] = {
        "versao": versao,
        "procedencia": {
            "fonte": "olaria:shape",
            "fornada": catalogo.fornada,
            "sha": sha,
            "compilado_em": agora,
            "digest": digest,
        },
        "casa": casa_out,
        "outros_verbos": dict(outros_base),
    }
    if isinstance(verificar_base, Mapping):
        resultado["verificar"] = dict(verificar_base)
    return resultado


def compilar_vista_alcance(
    *,
    arvore: Path,
    sha: str,
    opcoes: OpcoesCompilacaoVista | None = None,
) -> ResultadoCompilacaoVista:
    """Lê a base em `<arvore>/registro/vista-alcance.yaml`, deriva da Olaria e grava atomicamente."""
    cfg = opcoes or OpcoesCompilacaoVista()
    origem = arvore / "registro" / "vista-alcance.yaml"
    destino = origem if cfg.saida is None else cfg.saida

    try:
        bruto = origem.read_text(encoding="utf-8")
    except OSError as exc:
        raise ErroCompilacaoVista(f"não foi possível ler {origem}: {exc}") from exc

    try:
        base = yaml.safe_load(bruto)
    except yaml.YAMLError as exc:
        raise ErroCompilacaoVista(f"YAML inválido em {origem}: {exc}") from exc

    if not isinstance(base, Mapping):
        raise ErroCompilacaoVista(f"topo de {origem} deve ser um objeto YAML")

    leitor = cfg.consultar_shapes or consultar_shapes_olaria
    catalogo = leitor()
    derivado = derivar_vista_alcance(base, catalogo, sha=sha, compilado_em=cfg.compilado_em)

    if not cfg.ensaio:
        texto = _CABECALHO_YAML + yaml.safe_dump(
            derivado,
            allow_unicode=True,
            sort_keys=False,
        )
        _gravar_texto_atomico(destino, texto)

    caps = derivado["casa"]["capacidades"]
    legadas = derivado["casa"]["classes_legadas_escrita"]
    total_caps = sum(len(v) for v in caps.values())
    return ResultadoCompilacaoVista(
        fornada=catalogo.fornada,
        digest=str(derivado["procedencia"]["digest"]),
        caminho=destino,
        total_capacidades=total_caps,
        total_legadas=len(legadas),
        total_classes_casa=total_caps + len(legadas),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vista_alcance.gerar",
        description="Compila registro/vista-alcance.yaml a partir do catálogo de shapes da Olaria.",
    )
    parser.add_argument("--arvore", required=True, help="Raiz da árvore do harness.")
    parser.add_argument("--sha", required=True, help="SHA do commit sendo promovido.")
    parser.add_argument(
        "--saida",
        default=None,
        help="Caminho alternativo de saída (default: <arvore>/registro/vista-alcance.yaml).",
    )
    parser.add_argument("--ensaio", action="store_true", help="Valida e deriva sem gravar no disco.")
    try:
        ns = parser.parse_args(argv)
    except SystemExit as exc:
        return SAIDA_USO if exc.code != 0 else SAIDA_OK

    try:
        res = compilar_vista_alcance(
            arvore=Path(ns.arvore),
            sha=str(ns.sha),
            opcoes=OpcoesCompilacaoVista(
                saida=Path(ns.saida) if ns.saida else None,
                ensaio=bool(ns.ensaio),
            ),
        )
    except ErroOlariaIndisponivel as exc:
        sys.stderr.write(f"vista-alcance: dependência indisponível: {exc}\n")
        return SAIDA_DEPENDENCIA
    except ErroCompilacaoVista as exc:
        sys.stderr.write(f"vista-alcance: recusa: {exc}\n")
        return SAIDA_COMPILACAO

    prefixo = "ensaio" if ns.ensaio else "compilada"
    sys.stdout.write(
        f"vista-alcance: {prefixo} · {res.total_classes_casa} classes "
        f"({res.total_capacidades} capacidades, {res.total_legadas} legadas) "
        f"· fornada {res.fornada}\n"
    )
    return SAIDA_OK


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
