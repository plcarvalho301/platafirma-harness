# componente: componente:verbo-repo
"""Trava de testes no verbo `dev`: separa ramos de código (`fabrica/*`) de ramos de teste.

Regras impostas:
- Em ramo de código (`fabrica/*`, aberto por card ou por item da lousa) e no regime direto (`platafirma-casa`), é proibido
  criar, alterar, remover, renomear ou copiar arquivos de teste, listas de portão e configs
  dedicadas de runner em qualquer ato de escrita do verbo `dev`.
- Abertura e uso de branch de teste (`teste/<card>` via `dev abrir --teste`) exigem:
  (1) trava global aberta no host (`testes-liberados.ativo`), pertencente a `root` e sem
      escrita para grupo/outros;
  (2) selo individual do dono no host (`testes-aprovados/<card>.aprovado`), pertencente a
      `root` e sem escrita para grupo/outros, apontando o card de teste e a story pronta;
  (3) no rastreador, o card de teste como story (`nivel=2`) em `em-execucao` dedicado a
      teste, e a story de código vinculada no selo como story (`nivel=2`) em `entregue`;
  (4) exclusão mútua com bancadas de código (`fabrica/*`).
"""
from __future__ import annotations

import json
import re
import subprocess
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .portas import DetalheErro, ErroDev

_SAIDA_ACESSO = 4
_SAIDA_INDETERMINAVEL = 5
_NIVEL_STORY = 2
_UID_ROOT = 0
_MASCARA_ESCRITA_TERCEIROS = 0o022
_COLUNAS_MINIMAS_STATUS = 2
_COLUNAS_RENOMEACAO = 3
_ARQUIVO_LIBERACAO_PADRAO = Path("/srv/platafirma/casa/var/run/pontos/testes-liberados.ativo")
_DIR_APROVACOES_PADRAO = Path("/srv/platafirma/casa/var/run/pontos/testes-aprovados")
_TAREFAS_BASE_PADRAO = "http://127.0.0.1:8120/api"
_RE_CARD_SEGURO = re.compile(r"^[A-Za-z0-9._-]+$")
_DIRS_TESTE = frozenset({
    "testes",
    "tests",
    "__tests__",
    "test",
    "spec",
    "specs",
    "e2e",
    "provas",
    "suites",
})
_NOMES_PORTAO = frozenset({
    "verdes",
    "autotestes",
    "conftest.py",
    "pytest.ini",
    ".pytest.ini",
    "tox.ini",
})
_NOMES_TESTE_GENERICOS = frozenset({
    "tests.py",
    "test.py",
    "testes.py",
})
_PREFIXOS_PRODUCAO_ISENTOS = (
    ("bin", "_lint"),
)
_PREFIXOS_CONFIG_TESTE = ("jest.config.", "vitest.config.", "playwright.config.")
_PREFIXOS_TESTE = ("test_", "tests_", "prova_", "spec_")
_SUFIXOS_TESTE = (
    "_test.py",
    "_tests.py",
    "_spec.py",
    ".test.py",
    ".spec.py",
    "_test.go",
    "_test.ts",
    "_test.tsx",
    "_test.js",
    "_test.jsx",
    "_test.mjs",
    ".test.ts",
    ".test.tsx",
    ".test.js",
    ".test.jsx",
    ".test.mjs",
    ".spec.ts",
    ".spec.tsx",
    ".spec.js",
    ".spec.jsx",
    ".spec.mjs",
    "_test.sh",
    ".bats",
    "_test.rs",
)
_ESTADO_CARD_TESTE = "em-execucao"
_ESTADO_STORY_PRONTA = "entregue"


def eh_ramo_teste(ramo: str) -> bool:
    """Indica se o ramo git é uma branch dedicada de criação de testes."""
    return ramo.startswith("teste/")


def eh_caminho_de_teste(caminho: str) -> bool:
    """Indica se o caminho pertence a testes, listas de portão ou configs de runner."""
    norm = caminho.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm:
        return False
    partes = [p.lower() for p in norm.split("/") if p and p != "."]
    if not partes:
        return False
    nome = partes[-1]
    if any(p in _DIRS_TESTE for p in partes[:-1]):
        return True
    if nome in _NOMES_PORTAO:
        return True
    if nome in _NOMES_TESTE_GENERICOS:
        eh_prod_isento = any(
            tuple(partes[: len(pref)]) == pref for pref in _PREFIXOS_PRODUCAO_ISENTOS
        )
        if not eh_prod_isento:
            return True
    if any(nome.startswith(pref) for pref in _PREFIXOS_CONFIG_TESTE):
        return True
    if any(nome.startswith(pref) for pref in _PREFIXOS_TESTE):
        return True
    return any(nome.endswith(suf) for suf in _SUFIXOS_TESTE)


def _validar_selo_host(caminho: Path, *, exigir_root: bool, onde: str) -> None:
    """Confirma que o arquivo de selo no host não é symlink e pertence a root sem escrita aberta."""
    if caminho.is_symlink():
        raise ErroDev(
            _SAIDA_ACESSO,
            "aprovacao-dono-invalida",
            DetalheErro(
                onde=onde,
                recebido=str(caminho),
                regra="O selo do dono no host não pode ser link simbólico.",
                cura="Solicite ao dono a gravação direta do arquivo de selo no host como root.",
                proximo="dev estado bancada",
            ),
        )
    if not exigir_root:
        return
    try:
        st = caminho.stat()
    except OSError as exc:
        raise ErroDev(
            _SAIDA_ACESSO,
            "aprovacao-dono-invalida",
            DetalheErro(
                onde=onde,
                recebido=str(caminho),
                regra="Não foi possível conferir a propriedade do selo do dono no host.",
                cura="Verifique o arquivo de selo no host.",
                proximo="dev estado bancada",
            ),
        ) from exc
    if st.st_uid != _UID_ROOT or (st.st_mode & _MASCARA_ESCRITA_TERCEIROS) != 0:
        raise ErroDev(
            _SAIDA_ACESSO,
            "aprovacao-dono-invalida",
            DetalheErro(
                onde=onde,
                recebido=str(caminho),
                regra="O selo do dono precisa pertencer a root sem permissão de escrita para grupo ou outros.",
                cura="O selo deve ser gravado pelo dono como root com modo 0644 ou 0444.",
                proximo="dev estado bancada",
            ),
        )


def testes_suspensos(
    *,
    arquivo_liberacao: Path | None = None,
    exigir_root: bool = True,
) -> bool:
    """Retorna True enquanto a criação de testes estiver suspensa por decisão do dono."""
    alvo = arquivo_liberacao if arquivo_liberacao is not None else _ARQUIVO_LIBERACAO_PADRAO
    if not alvo.exists() and not alvo.is_symlink():
        return True
    _validar_selo_host(alvo, exigir_root=exigir_root, onde="dev trava-testes")
    return not alvo.is_file()


def _parsear_selo_kv(texto: str) -> dict[str, str]:
    campos: dict[str, str] = {}
    for bruta in texto.splitlines():
        linha = bruta.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        chave_limpa = chave.strip().lower()
        valor_limpo = valor.strip()
        if chave_limpa and valor_limpo:
            campos[chave_limpa] = valor_limpo
    return campos


def ler_selo_aprovacao_dono(
    card: str,
    *,
    dir_aprovacoes: Path | None = None,
    exigir_root: bool = True,
) -> dict[str, str]:
    """Lê e valida o selo individual de aprovação do dono no host para o card de teste."""
    limpo = card.strip().lstrip("#")
    if not limpo or not _RE_CARD_SEGURO.match(limpo):
        raise ErroDev(
            _SAIDA_ACESSO,
            "aprovacao-dono-invalida",
            DetalheErro(
                onde="dev trava-testes",
                recebido=card,
                regra="Identificador de card inválido para verificação do selo do dono.",
                cura="Informe um número de card válido.",
                proximo="dev estado bancada",
            ),
        )
    pasta = dir_aprovacoes if dir_aprovacoes is not None else _DIR_APROVACOES_PADRAO
    alvo = pasta / f"{limpo}.aprovado"
    if not alvo.exists() and not alvo.is_symlink():
        raise ErroDev(
            _SAIDA_ACESSO,
            "aprovacao-dono-ausente",
            DetalheErro(
                onde="dev trava-testes",
                recebido=limpo,
                regra="Branch de teste exige selo individual de aprovação explícita do dono no host.",
                cura=f"Aguarde o dono gravar {alvo} vinculando o card de teste a uma story entregue.",
                proximo=f"tarefas ler {limpo}",
            ),
        )
    _validar_selo_host(alvo, exigir_root=exigir_root, onde="dev trava-testes")
    try:
        campos = _parsear_selo_kv(alvo.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ErroDev(
            _SAIDA_ACESSO,
            "aprovacao-dono-invalida",
            DetalheErro(
                onde="dev trava-testes",
                recebido=str(alvo),
                regra="Não foi possível ler o arquivo de selo de aprovação do dono.",
                cura="Confira as permissões de leitura do selo no host.",
                proximo="dev estado bancada",
            ),
        ) from exc
    card_selo = campos.get("card", "").lstrip("#")
    story_pronta = campos.get("story_pronta", "").lstrip("#")
    dono = campos.get("dono", "")
    if card_selo != limpo or not story_pronta or not _RE_CARD_SEGURO.match(story_pronta) or not dono:
        raise ErroDev(
            _SAIDA_ACESSO,
            "aprovacao-dono-invalida",
            DetalheErro(
                onde="dev trava-testes",
                recebido=limpo,
                regra="Selo do dono precisa declarar card=<card>, story_pronta=<story> e dono=<nome>.",
                cura="Peça ao dono para gravar o selo completo no host.",
                proximo=f"tarefas ler {limpo}",
            ),
        )
    return {"card": card_selo, "story_pronta": story_pronta, "dono": dono}


def _ramo_de_wt(wt: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(wt), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def listar_bancadas_por_modo(raiz: Path) -> tuple[list[str], list[str]]:
    """Retorna `(stories_abertas, testes_abertos)` sob `raiz/wt`."""
    stories: list[str] = []
    testes: list[str] = []
    wt_root = raiz / "wt"
    if not wt_root.is_dir():
        return stories, testes
    for repo_dir in sorted(wt_root.iterdir()):
        if not repo_dir.is_dir() or repo_dir.name.startswith("."):
            continue
        for wt in sorted(repo_dir.iterdir()):
            if not wt.is_dir() or not (wt / ".git").exists():
                continue
            ramo = _ramo_de_wt(wt)
            rotulo = f"{repo_dir.name} {wt.name} ({ramo or '?'})"
            if eh_ramo_teste(ramo):
                testes.append(rotulo)
            elif ramo.startswith("fabrica/"):
                stories.append(rotulo)
    return stories, testes


def _card_eh_dedicado_a_teste(dados: Mapping[str, Any]) -> bool:
    if str(dados.get("tipo_demanda") or "").strip().lower() == "teste":
        return True
    if str(dados.get("origem") or "").strip().lower() == "teste":
        return True
    titulo = str(dados.get("titulo") or "").lower()
    descricao = str(dados.get("descricao") or "").lower()
    return "[teste]" in titulo or "modo: teste" in descricao


def _buscar_item_rastreador(item_id: str, base: str) -> dict[str, Any]:
    url = f"{base.rstrip('/')}/itens/{item_id}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ErroDev(
            _SAIDA_ACESSO,
            "card-nao-autorizado-para-teste",
            DetalheErro(
                onde="dev trava-testes",
                recebido=item_id,
                regra="Branch de teste exige conferência no rastreador em falha fechada.",
                cura="Confirme o número do card e a disponibilidade do rastreador.",
                proximo=f"tarefas ler {item_id}",
            ),
        ) from exc
    if not isinstance(dados, dict):
        raise ErroDev(
            _SAIDA_ACESSO,
            "card-nao-autorizado-para-teste",
            DetalheErro(
                onde="dev trava-testes",
                recebido=item_id,
                regra="Resposta inválida do rastreador ao conferir card de teste.",
                cura="Confira o card no rastreador.",
                proximo=f"tarefas ler {item_id}",
            ),
        )
    return dados


def verificar_card_de_teste(
    card: str,
    *,
    dir_aprovacoes: Path | None = None,
    tarefas_base: str | None = None,
    exigir_root: bool = True,
) -> None:
    """Confere selo do dono no host, card dedicado de teste em execução e story pronta entregue."""
    selo = ler_selo_aprovacao_dono(card, dir_aprovacoes=dir_aprovacoes, exigir_root=exigir_root)
    base = tarefas_base if tarefas_base is not None else _TAREFAS_BASE_PADRAO

    dados_teste = _buscar_item_rastreador(selo["card"], base)
    nivel_teste = dados_teste.get("nivel")
    estado_teste = str(dados_teste.get("estado") or "").strip().lower()
    if nivel_teste != _NIVEL_STORY or estado_teste != _ESTADO_CARD_TESTE or not _card_eh_dedicado_a_teste(dados_teste):
        raise ErroDev(
            _SAIDA_ACESSO,
            "card-nao-autorizado-para-teste",
            DetalheErro(
                onde="dev trava-testes",
                recebido=f"card {selo['card']} (nivel={nivel_teste}, estado={estado_teste or '?'})",
                regra="Branch de teste exige story dedicada de teste (nivel=2) em estado em-execucao.",
                cura="Use uma story dedicada de teste em execução aprovada pelo dono.",
                proximo=f"tarefas ler {selo['card']}",
            ),
        )

    dados_story = _buscar_item_rastreador(selo["story_pronta"], base)
    nivel_story = dados_story.get("nivel")
    estado_story = str(dados_story.get("estado") or "").strip().lower()
    if nivel_story != _NIVEL_STORY or estado_story != _ESTADO_STORY_PRONTA:
        raise ErroDev(
            _SAIDA_ACESSO,
            "story-nao-pronta-para-teste",
            DetalheErro(
                onde="dev trava-testes",
                recebido=f"story {selo['story_pronta']} (nivel={nivel_story}, estado={estado_story or '?'})",
                regra="Nenhum teste novo pode ser criado sem a story de código vinculada em estado entregue.",
                cura="Conclua e entregue a story de código antes de abrir ou alterar branch de teste.",
                proximo=f"tarefas ler {selo['story_pronta']}",
            ),
        )


def validar_abertura_modo(
    raiz: Path,
    card: str,
    *,
    modo_teste: bool,
    ramo_existente: str | None = None,
    arquivo_liberacao: Path | None = None,
    dir_aprovacoes: Path | None = None,
    tarefas_base: str | None = None,
    exigir_root: bool = True,
) -> None:
    """Valida abertura ou reabertura de bancada contra trava global, selo, story pronta e exclusão mútua."""
    if modo_teste and testes_suspensos(arquivo_liberacao=arquivo_liberacao, exigir_root=exigir_root):
        raise ErroDev(
            _SAIDA_ACESSO,
            "testes-suspensos",
            DetalheErro(
                onde="dev abrir",
                recebido=f"--teste {card}",
                regra="A criação de testes está suspensa por decisão do dono; nenhuma cadeira pode abrir branch de teste.",
                cura="Trabalhe sem criar testes até liberação expressa do dono.",
                proximo="dev estado bancada",
            ),
        )

    if ramo_existente is not None and eh_ramo_teste(ramo_existente) != modo_teste:
        raise ErroDev(
            _SAIDA_ACESSO,
            "modo-bancada-divergente",
            DetalheErro(
                onde="dev abrir",
                recebido=f"{ramo_existente} (modo_teste={modo_teste})",
                regra="A bancada já está aberta em outro modo (código ou teste) e não pode ser reaberta com flag divergente.",
                cura="Feche ou descarte a bancada existente antes de trocar de modo.",
                proximo="dev estado bancada",
            ),
        )

    limpo = card.strip().lstrip("#")
    stories, testes = listar_bancadas_por_modo(raiz)
    if limpo:
        stories = [item for item in stories if item.endswith(f"(fabrica/{limpo})")]
        testes = [item for item in testes if item.endswith(f"(teste/{limpo})")]
    if modo_teste:
        if stories:
            raise ErroDev(
                _SAIDA_ACESSO,
                "bancada-story-aberta",
                DetalheErro(
                    onde="dev abrir",
                    recebido=", ".join(stories[:5]),
                    regra="Não é permitido abrir ramo de teste enquanto houver bancada de código aberta para o mesmo card.",
                    cura="Mescle ou descarte a bancada de código do card antes de abrir ramo de teste.",
                    proximo="dev estado bancada",
                ),
            )
        verificar_card_de_teste(
            card,
            dir_aprovacoes=dir_aprovacoes,
            tarefas_base=tarefas_base,
            exigir_root=exigir_root,
        )
        return

    if testes:
        raise ErroDev(
            _SAIDA_ACESSO,
            "bancada-teste-aberta",
            DetalheErro(
                onde="dev abrir",
                recebido=", ".join(testes[:5]),
                regra="Não é permitido abrir ramo de código enquanto houver bancada de teste aberta para o mesmo card.",
                cura="Mescle ou descarte a bancada de teste do card antes de abrir a bancada de código.",
                proximo="dev estado bancada",
            ),
        )


def validar_escrita_caminho(
    ramo: str,
    caminho: str,
    ato: str,
    *,
    card: str | None = None,
    arquivo_liberacao: Path | None = None,
    dir_aprovacoes: Path | None = None,
    tarefas_base: str | None = None,
    exigir_root: bool = True,
) -> None:
    """Impede mutar teste em ramo de código ou na main e impede mutar código de produção em branch de teste."""
    eh_teste = eh_caminho_de_teste(caminho)
    if eh_ramo_teste(ramo):
        if testes_suspensos(arquivo_liberacao=arquivo_liberacao, exigir_root=exigir_root):
            raise ErroDev(
                _SAIDA_ACESSO,
                "testes-suspensos",
                DetalheErro(
                    onde=f"dev {ato}",
                    recebido=caminho,
                    regra="A criação de testes está suspensa por decisão do dono.",
                    cura="Aguarde liberação expressa do dono antes de alterar branch de teste.",
                    proximo="dev estado bancada",
                ),
            )
        if card:
            verificar_card_de_teste(
                card,
                dir_aprovacoes=dir_aprovacoes,
                tarefas_base=tarefas_base,
                exigir_root=exigir_root,
            )
        if not eh_teste:
            raise ErroDev(
                _SAIDA_ACESSO,
                "codigo-proibido-em-branch-de-teste",
                DetalheErro(
                    onde=f"dev {ato}",
                    recebido=caminho,
                    regra="Branch de teste (teste/*) só pode alterar arquivos de teste, listas de portão e configs de runner.",
                    cura="Mantenha mudanças de código de produção num ramo de código (fabrica/*).",
                    proximo="dev estado bancada",
                ),
            )
        return

    if eh_teste:
        raise ErroDev(
            _SAIDA_ACESSO,
            "teste-proibido-em-story",
            DetalheErro(
                onde=f"dev {ato}",
                recebido=caminho,
                regra="É proibido criar, alterar ou remover arquivos de teste, listas de portão e configs de runner fora de branch de teste aprovada.",
                cura="Remova qualquer alteração em testes/portão deste ramo de código.",
                proximo="dev estado bancada",
            ),
        )


def validar_mudancas_ramo(
    ramo: str,
    mudancas: Sequence[tuple[str, str]],
    ato: str,
    *,
    card: str | None = None,
    arquivo_liberacao: Path | None = None,
    dir_aprovacoes: Path | None = None,
    tarefas_base: str | None = None,
    exigir_root: bool = True,
) -> None:
    """Valida a lista `(status, caminho)` em `commitar`, `sincronizar`, `empurrar` e `mesclar`."""
    if eh_ramo_teste(ramo):
        if testes_suspensos(arquivo_liberacao=arquivo_liberacao, exigir_root=exigir_root):
            raise ErroDev(
                _SAIDA_ACESSO,
                "testes-suspensos",
                DetalheErro(
                    onde=f"dev {ato}",
                    recebido=ramo,
                    regra="A criação de testes está suspensa por decisão do dono.",
                    cura="Aguarde liberação expressa do dono antes de operar branch de teste.",
                    proximo="dev estado bancada",
                ),
            )
        if card:
            verificar_card_de_teste(
                card,
                dir_aprovacoes=dir_aprovacoes,
                tarefas_base=tarefas_base,
                exigir_root=exigir_root,
            )
        fora = [cam for _st, cam in mudancas if not eh_caminho_de_teste(cam)]
        if fora:
            raise ErroDev(
                _SAIDA_ACESSO,
                "codigo-proibido-em-branch-de-teste",
                DetalheErro(
                    onde=f"dev {ato}",
                    recebido=", ".join(fora[:5]),
                    regra="Branch de teste (teste/*) só pode conter arquivos de teste, listas de portão e configs de runner.",
                    cura="Remova arquivos fora de testes/portão desta branch antes de prosseguir.",
                    proximo="dev estado bancada",
                ),
            )
        return

    proibidos = [cam for _st, cam in mudancas if eh_caminho_de_teste(cam)]
    if proibidos:
        raise ErroDev(
            _SAIDA_ACESSO,
            "teste-proibido-em-story",
            DetalheErro(
                onde=f"dev {ato}",
                recebido=", ".join(proibidos[:5]),
                regra="É proibido criar, alterar, remover ou renomear arquivos de teste, listas de portão ou configs de runner fora de branch de teste aprovada.",
                cura="Remova os arquivos de teste deste ramo de código antes de prosseguir.",
                proximo="dev estado bancada",
            ),
        )


def parsear_name_status(saida_git: str) -> list[tuple[str, str]]:
    """Converte saída de `git diff --name-status` em pares `(status, caminho)` cobrindo renomeações e cópias."""
    pares: list[tuple[str, str]] = []
    for linha in saida_git.splitlines():
        partes = linha.strip().split("\t")
        if len(partes) < _COLUNAS_MINIMAS_STATUS:
            continue
        status = partes[0].strip()
        if len(partes) >= _COLUNAS_RENOMEACAO and (status.startswith("R") or status.startswith("C")):
            origem = partes[1].strip()
            destino = partes[2].strip()
            if origem:
                pares.append((status, origem))
            if destino:
                pares.append((status, destino))
            continue
        caminho = partes[-1].strip()
        if caminho:
            pares.append((status, caminho))
    return pares


def exigir_diff_ok(
    proc: subprocess.CompletedProcess[str],
    ato: str,
    alvo: str,
) -> list[tuple[str, str]]:
    """Falha fechado quando `git diff --name-status` retorna erro, devolvendo os pares quando bem-sucedido."""
    if proc.returncode != 0:
        raise ErroDev(
            _SAIDA_INDETERMINAVEL,
            "indeterminavel",
            DetalheErro(
                onde=f"dev {ato}",
                recebido=(proc.stderr or alvo).strip(),
                regra="Falha ao inspecionar arquivos alterados para a trava de testes; operação recusada em falha fechada.",
                cura="Verifique o estado git da bancada antes de repetir.",
                proximo="dev estado bancada",
            ),
        )
    return parsear_name_status(proc.stdout)
