# componente: componente:leitura
"""Contrato de cobertura da régua da ajuda sobre `registro/porta.yaml` (#4485.t10).

Prova que todo verbo declarado em `registro/porta.yaml` (salvo `ontologia`) possui declaração em
`registro/verbos/<verbo>.yaml`, passa pelo ensaio do compilador sem erro, liga seu executável ao
despachante comum (`ajuda.servir` ou `lib/ajuda/servir.sh`), e que `lib/uso.py` e `lib/uso.sh`
saíram sem deixar importações órfãs.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[2]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from ajuda.degraus import gravar_texto_atomico
from ajuda.gerar import DadosFicharioAjuda, compilar_ajuda

VERBOS_FORA_DA_REGUA = frozenset({"ontologia"})
PADRAO_USO_LEGADO = re.compile(r"(?:from\s+uso\s+import|^\s*import\s+uso\b|lib/uso\.(?:py|sh))", re.MULTILINE)
MARCADORES_DESPACHANTE = (
    "ajuda.servir",
    "from ajuda import",
    "lib/ajuda/servir.sh",
    "ajuda_atender_se_pedida",
)


def _arquivos_da_pasta(pasta: Path) -> list[Path]:
    saida: list[Path] = []
    for raiz_atual, subpastas, nomes in os.walk(pasta):
        subpastas[:] = sorted(s for s in subpastas if s != "__pycache__")
        for nome in sorted(nomes):
            arq = Path(raiz_atual) / nome
            if arq.suffix not in {".pyc", ".so"}:
                saida.append(arq)
    return saida


def verbos_sem_declaracao(arvore: Path) -> list[str]:
    """Devolve em ordem alfabética os verbos de `porta.yaml` (fora a exceção) sem YAML em `registro/verbos/`."""
    porta_dados = yaml.safe_load((arvore / "registro" / "porta.yaml").read_text(encoding="utf-8")) or {}
    verbos_porta = set((porta_dados.get("verbos") or {}).keys()) - VERBOS_FORA_DA_REGUA
    pasta_verbos = arvore / "registro" / "verbos"
    declarados = {p.stem for p in pasta_verbos.glob("*.yaml")} if pasta_verbos.is_dir() else set()
    return sorted(verbos_porta - declarados)


def _texto_executavel_e_ajudantes(arvore: Path, verbo: str) -> str:
    alvos: list[Path] = [arvore / "bin" / verbo, *_arquivos_da_pasta(arvore / "bin" / f"_{verbo}")]
    if verbo == "casa":
        alvos.append(arvore / "bin" / "_olaria" / "__main__.py")
    if verbo == "analise":
        alvos.append(arvore / "lib" / "analise" / "atos.py")
    return "\n".join(arq.read_text(encoding="utf-8", errors="replace") for arq in alvos)


def _caminhos_com_uso_legado(arvore: Path) -> list[str]:
    ocorrencias: list[str] = []
    for pasta in (arvore / "bin", arvore / "lib"):
        for arq in _arquivos_da_pasta(pasta):
            texto = arq.read_text(encoding="utf-8", errors="replace")
            if PADRAO_USO_LEGADO.search(texto):
                ocorrencias.append(str(arq.relative_to(arvore)))
    return ocorrencias


def test_todo_verbo_da_porta_salvo_ontologia_tem_declaracao_e_despachante() -> None:
    porta_dados = yaml.safe_load((RAIZ / "registro" / "porta.yaml").read_text(encoding="utf-8")) or {}
    verbos_porta = sorted(set((porta_dados.get("verbos") or {}).keys()) - VERBOS_FORA_DA_REGUA)
    assert verbos_porta, "nenhum verbo encontrado em registro/porta.yaml"

    faltando = verbos_sem_declaracao(RAIZ)
    assert not faltando, f"verbo(s) da porta sem arquivo em registro/verbos/: {', '.join(faltando)}"
    assert not (RAIZ / "registro" / "verbos" / "ontologia.yaml").exists()

    sem_despachante = [
        verbo
        for verbo in verbos_porta
        if not any(m in _texto_executavel_e_ajudantes(RAIZ, verbo) for m in MARCADORES_DESPACHANTE)
    ]
    assert not sem_despachante, f"verbo(s) sem ligação com o despachante comum: {', '.join(sem_despachante)}"


def test_detector_nomeia_verbo_faltante_quando_porta_ganha_verbo_sem_yaml(tmp_path: Path) -> None:
    gravar_texto_atomico(
        tmp_path / "registro" / "porta.yaml",
        yaml.safe_dump(
            {
                "verbos": {
                    "release": {"descricao": "opera release"},
                    "ontologia": {"descricao": "fora da régua"},
                    "verbo-fantasma": {"descricao": "sem declaração"},
                }
            },
            allow_unicode=True,
        ),
    )
    gravar_texto_atomico(tmp_path / "registro" / "verbos" / "release.yaml", "verbo: release\n")
    assert verbos_sem_declaracao(tmp_path) == ["verbo-fantasma"]


def test_compilador_ensaia_todos_os_verbos_declarados_sem_erros(tmp_path: Path) -> None:
    fichario_vazio = DadosFicharioAjuda(fornada="ensaio-cobertura", verbos={}, atos={}, gatilhos={})
    res = compilar_ajuda(
        arvore=RAIZ,
        sha="ensaio-4485",
        saida_dir=tmp_path / "ajuda",
        ensaio=True,
        consultar_fichario=lambda: fichario_vazio,
    )
    assert res.saida == 0, f"compilador reprovou no ensaio: {res.erros}"
    assert not res.erros


def test_uso_manual_aposentado_sem_referencias_remanescentes() -> None:
    assert not (RAIZ / "lib" / "uso.py").exists(), "lib/uso.py ainda existe na árvore"
    assert not (RAIZ / "lib" / "uso.sh").exists(), "lib/uso.sh ainda existe na árvore"
    ocorrencias = _caminhos_com_uso_legado(RAIZ)
    assert not ocorrencias, f"referências legadas a lib/uso encontradas em: {', '.join(ocorrencias)}"
