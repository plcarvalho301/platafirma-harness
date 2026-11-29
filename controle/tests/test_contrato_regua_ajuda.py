# componente: componente:leitura
"""Contrato da régua da ajuda e recusa de uso para cada verbo em `registro/verbos/`."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[2]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from ajuda.degraus import (
    TETO_ATO_BYTES,
    TETO_VERBO_BYTES,
    carregar_especificacao_fontes,
    gravar_texto_atomico,
)
from ajuda.servir import _carregar_artefato_compilado, avaliar_pedido_ajuda

CAMPOS_RECUSA = ("codigo", "onde", "recebido", "regra", "cura", "proximo")
SAIDA_USO = 2


def _descobrir_verbos_migrados() -> list[str]:
    pasta = RAIZ / "registro" / "verbos"
    if not pasta.is_dir():
        return []
    return sorted(p.stem for p in pasta.glob("*.yaml"))


VERBOS_MIGRADOS = _descobrir_verbos_migrados()


def _rodar_verbo(verbo: str, *args: str) -> subprocess.CompletedProcess[str]:
    caminho_bin = RAIZ / "bin" / verbo
    bin_py_dir = str(Path(sys.executable).parent)
    path_atual = os.environ.get("PATH", "")
    env = {
        **os.environ,
        "PATH": f"{bin_py_dir}:{path_atual}" if path_atual else bin_py_dir,
        "PF_HARNESS_DIR": str(RAIZ),
        "PF_AJUDA_PYTHON": sys.executable,
    }
    return subprocess.run(
        [str(caminho_bin), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )


def _conferir_proximo_sem_ajuda_nua(verbo: str, proximo: str) -> None:
    """Garante que nenhum `proximo` apontando para ajuda aponte para `<verbo> --help` sem ato."""
    texto = proximo.strip()
    if not texto:
        return
    proibidos_exatos = {
        f"{verbo} --help",
        f"{verbo} --ajuda",
        f"{verbo} -h",
        f"{verbo} ajuda",
        f"{verbo} help",
    }
    assert texto not in proibidos_exatos, f"proximo aponta para ajuda nua do verbo: {texto!r}"
    if any(tok in texto.split() for tok in ("--help", "--ajuda", "-h")):
        padrao_com_ato = re.compile(rf"^{re.escape(verbo)}\s+[A-Za-z0-9_-]+(?:\s+.*)?\s+(?:--help|--ajuda|-h)$")
        assert padrao_com_ato.match(texto) is not None, f"proximo com flag de ajuda sem ato: {texto!r}"


def _extrair_recusa_ultima_linha(stderr: str) -> dict[str, str]:
    linhas = [ln for ln in stderr.splitlines() if ln.strip()]
    assert linhas, "stderr vazio numa recusa de saída 2"
    envelope = json.loads(linhas[-1])
    assert isinstance(envelope, dict) and isinstance(envelope.get("erro"), dict)
    erro = envelope["erro"]
    for campo in CAMPOS_RECUSA:
        assert campo in erro, f"campo {campo!r} ausente na recusa: {erro!r}"
    return erro


def _afirmar_ponteiro_ficha_coerente(verbo: str, stdout: str) -> None:
    """O ponteiro da ficha segue a ajuda compilada que o servir acha (projeção `ajuda/`); sem ela, as fontes locais.

    O `<verbo> --help` chama o servir sem árvore, que só lê a projeção: o `registro/ajuda/` que outro teste da suíte
    compila na árvore não conta.
    """
    linha_ficha = f"ficha: busca ler verbo:{verbo}"
    compilado = _carregar_artefato_compilado(verbo, None)
    if compilado is not None and "tem_ficha" in compilado:
        assert (linha_ficha in stdout) is bool(compilado["tem_ficha"])
        return
    fonte = yaml.safe_load((RAIZ / "registro" / "verbos" / f"{verbo}.yaml").read_text(encoding="utf-8")) or {}
    assert (linha_ficha in stdout) is bool(fonte.get("tem_ficha", False))


def test_ha_pelo_menos_release_em_registro_verbos() -> None:
    assert "release" in VERBOS_MIGRADOS


def test_release_promover_recusa_flag_sem_linha_texto_duplicada() -> None:
    """Garante que `ops promover --flag-inexistente` emite apenas o JSON estruturado em stderr."""
    res = _rodar_verbo("ops", "promover", "--flag-inexistente-4485")
    assert res.returncode == SAIDA_USO
    assert res.stdout == ""
    linhas = [ln for ln in res.stderr.splitlines() if ln.strip()]
    assert len(linhas) == 1, f"esperada 1 linha JSON em stderr, veio: {res.stderr!r}"
    erro = _extrair_recusa_ultima_linha(res.stderr)
    assert erro["codigo"] == "flag-desconhecida"
    assert erro["proximo"] == "ops promover --help"


@pytest.mark.parametrize(
    ("verbo", "args", "ato_esperado", "recebido_esperado"),
    [
        ("repo", ("historico",), "historico", None),
        ("repo", ("diff",), "diff", None),
        ("repo", ("ler",), "ler", None),
        ("repo", ("pr-ver",), "pr-ver", None),
        ("repo", ("lock",), "lock", None),
        ("infra", ("medir", "banana"), "medir", "banana"),
        ("ops", ("limpar", "corte-bruto"), "limpar", "corte-bruto"),
        ("infra", ("agenda",), "agenda", None),
        ("seg", ("oscap", "falhas"), "oscap", "falhas"),
        ("seg", ("oscap", "banana"), "oscap", "banana"),
        ("acesso", ("conceder",), "conceder", None),
        ("acesso", ("revogar",), "revogar", None),
        ("teste", ("bench",), "bench", None),
        ("agente", ("ler",), "ler", None),
        ("automacao", ("rodar",), "rodar", None),
        ("descansar", ("encerrar", "extra"), "encerrar", "extra"),
        ("expediente", ("montar", "engenharia", "extra"), "montar", "extra"),
        ("expediente", ("montar", "banana"), "montar", "banana"),
        ("fila", ("enviar",), "enviar", None),
        ("fila", ("tratar",), "tratar", None),
        ("lint", ("codigo",), "codigo", None),
        ("mesa", ("ver", "card:1", "extra"), "ver", "extra"),
        ("mesa", ("corpo",), "corpo", None),
        ("mesa", ("fez",), "fez", None),
        ("persona", ("cenario",), "cenario", None),
        ("persona", ("trocar",), "trocar", None),
        ("preferencia", ("ler",), "ler", None),
        ("preferencia", ("ler", "banana"), "ler", "banana"),
        ("sessao", ("ver",), "ver", None),
        ("sessao", ("ver", "banana"), "ver", "banana"),
        ("sessao", ("encerrar", "banana"), "encerrar", "banana"),
        ("sessao", ("longjob",), "longjob", None),
        ("sessao", ("longjob", "banana"), "longjob", "banana"),
    ],
)
def test_recusa_de_forma_errada_sai_2_em_json_limpo_sem_manual(
    verbo: str,
    args: tuple[str, ...],
    ato_esperado: str,
    recebido_esperado: str | None,
) -> None:
    """Argumento ausente ou sub-ato inválido sai 2 com JSON estruturado limpo e próximo do ato."""
    res = _rodar_verbo(verbo, *args)
    assert res.returncode == SAIDA_USO, f"{verbo} {args} saiu {res.returncode}: {res.stderr}"
    assert res.stdout == ""
    linhas = [ln for ln in res.stderr.splitlines() if ln.strip()]
    assert len(linhas) == 1, f"{verbo} {args} imprimiu texto fora do JSON: {res.stderr!r}"
    erro = _extrair_recusa_ultima_linha(res.stderr)
    assert erro["proximo"] == f"{verbo} {ato_esperado} --help"
    _conferir_proximo_sem_ajuda_nua(verbo, erro["proximo"])
    if recebido_esperado is not None:
        assert erro["recebido"] == recebido_esperado
    if verbo == "seg" and args == ("oscap", "falhas"):
        assert "oscap falhas" in erro["cura"]
        assert "oscap avaliar" not in erro["cura"]


def test_repo_estado_repositorio_inexistente_sai_1_com_proximo() -> None:
    """Repositório ausente na bancada sai 1 com próximo que lista as bancadas, sem manual."""
    res = _rodar_verbo("repo", "estado", "repo-inexistente-4485")
    assert res.returncode == 1, f"esperado exit 1, veio {res.returncode}: {res.stderr}"
    assert "próximo: repo estado" in res.stderr
    assert "repo pr-abrir" not in res.stderr


@pytest.mark.parametrize("verbo", VERBOS_MIGRADOS)
def test_degrau_1_verbo_sai_0_em_stdout_abaixo_de_4096_bytes(verbo: str) -> None:
    for marca in ("--help", "--ajuda", "ajuda"):
        res = _rodar_verbo(verbo, marca)
        assert res.returncode == 0, f"{verbo} {marca} saiu {res.returncode}: {res.stderr}"
        assert res.stdout.strip() != ""
        assert len(res.stdout.encode("utf-8")) < TETO_VERBO_BYTES
        _afirmar_ponteiro_ficha_coerente(verbo, res.stdout)


def _afirmar_isolamento_degrau_2(verbo: str) -> None:
    espec, _, _ = carregar_especificacao_fontes(verbo, RAIZ)
    assert espec.atos, f"{verbo} sem atos declarados"
    for ato in espec.atos:
        res = _rodar_verbo(verbo, ato.nome, "--help")
        assert res.returncode == 0, f"{verbo} {ato.nome} --help saiu {res.returncode}: {res.stderr}"
        assert len(res.stdout.encode("utf-8")) < TETO_ATO_BYTES
        assert f"uso: {verbo} {ato.nome}" in res.stdout
        _afirmar_ponteiro_ficha_coerente(verbo, res.stdout)
        for outro in espec.atos:
            if outro.nome != ato.nome:
                padrao_outro = re.compile(rf"uso: {re.escape(verbo)} {re.escape(outro.nome)}(?:\s|$)")
                assert padrao_outro.search(res.stdout) is None


@pytest.mark.parametrize("verbo", VERBOS_MIGRADOS)
def test_degrau_2_cada_ato_sai_0_abaixo_de_2048_bytes_e_isola_ato(verbo: str) -> None:
    _afirmar_isolamento_degrau_2(verbo)


@pytest.mark.parametrize("verbo", VERBOS_MIGRADOS)
def test_ato_e_flag_inexistentes_saem_2_em_seis_campos_sem_ajuda_inteira(verbo: str) -> None:
    espec, _, _ = carregar_especificacao_fontes(verbo, RAIZ)
    marcador_ajuda_inteira = f"detalhe do ato: {verbo} <ato> --help"

    r_ato = _rodar_verbo(verbo, "ato-inexistente-4485")
    assert r_ato.returncode == SAIDA_USO
    assert r_ato.stdout == ""
    assert marcador_ajuda_inteira not in r_ato.stderr
    erro_ato = _extrair_recusa_ultima_linha(r_ato.stderr)
    assert erro_ato["proximo"] == ""
    _conferir_proximo_sem_ajuda_nua(verbo, erro_ato["proximo"])

    primeiro_ato = espec.atos[0].nome
    r_flag = _rodar_verbo(verbo, primeiro_ato, "--flag-inexistente-4485")
    assert r_flag.returncode == SAIDA_USO
    assert r_flag.stdout == ""
    assert marcador_ajuda_inteira not in r_flag.stderr
    erro_flag = _extrair_recusa_ultima_linha(r_flag.stderr)
    assert erro_flag["proximo"] == f"{verbo} {primeiro_ato} --help"
    _conferir_proximo_sem_ajuda_nua(verbo, erro_flag["proximo"])


def test_multiclasse_devolve_apenas_campos_da_classe_nomeada(tmp_path: Path) -> None:
    """Confere o contrato multiclasse para verbos de catálogo quando a classe é nomeada."""
    gravar_texto_atomico(tmp_path / "registro" / "atos.yaml", (RAIZ / "registro" / "atos.yaml").read_text(encoding="utf-8"))
    gravar_texto_atomico(
        tmp_path / "registro" / "porta.yaml",
        yaml.safe_dump({"verbos": {"catalogo": {"descricao": "grava fichas de catálogo"}}}, allow_unicode=True),
    )
    verbo_mc = {
        "verbo": "catalogo",
        "multiclasse": True,
        "classes": ["verbo", "ato"],
        "operacoes": [
            {
                "nome": "criar",
                "escrita": True,
                "resumo": "cria ficha nova",
                "uso": ["catalogo criar <classe> <arquivo.yaml>"],
                "exemplo": "catalogo criar verbo novo.yaml",
            }
        ],
        "exemplos": ["catalogo criar verbo novo.yaml"],
    }
    gravar_texto_atomico(
        tmp_path / "registro" / "verbos" / "catalogo.yaml",
        yaml.safe_dump(verbo_mc, allow_unicode=True, sort_keys=False),
    )
    artefato_mc = {
        "verbo": "catalogo",
        "frase": "grava fichas de catálogo",
        "classes": ["verbo", "ato"],
        "esquema_classes": {
            "envelope": ["classes", "fichas"],
            "classes": {
                "verbo": [{"campo": "forma-de-entrega", "tipo": "texto", "obrigatorio": True, "minimo": 1, "maximo": 1, "exemplo": "servico-na-porta"}],
                "ato": [{"campo": "efeito-exclusivo", "tipo": "texto", "obrigatorio": True, "minimo": 1, "maximo": 1, "exemplo": "leitura"}],
            },
        },
    }
    gravar_texto_atomico(
        tmp_path / "registro" / "ajuda" / "catalogo.yaml",
        yaml.safe_dump(artefato_mc, allow_unicode=True, sort_keys=False),
    )

    resp_classe = avaliar_pedido_ajuda("catalogo", ["--help", "verbo"], arvore=tmp_path)
    assert resp_classe.atendido and resp_classe.saida == 0
    assert "campos da ficha de verbo" in resp_classe.stdout
    assert "forma-de-entrega" in resp_classe.stdout
    assert "campos da ficha de ato" not in resp_classe.stdout
    assert "efeito-exclusivo" not in resp_classe.stdout


def test_casa_multiclasse_compila_esquema_classes_e_responde_por_classe(tmp_path: Path) -> None:
    """DT 1503: `casa --help capacidade` e `casa criar capacidade --help` devolvem só os campos de `capacidade`."""
    from ajuda.gerar import DadosFicharioAjuda, compilar_ajuda

    arvore = tmp_path / "harness"
    for rel in (
        "registro/esquemas/verbo.schema.json",
        "registro/atos.yaml",
        "registro/porta.yaml",
        "registro/verbos/casa.yaml",
    ):
        gravar_texto_atomico(arvore / rel, (RAIZ / rel).read_text(encoding="utf-8"))
    (arvore / "bin").mkdir(parents=True, exist_ok=True)
    (arvore / "bin" / "casa").symlink_to(RAIZ / "bin" / "casa")

    esquema_olaria = {
        "envelope": ["classes", "fichas"],
        "classes": {
            "capacidade": [
                {"campo": "dono", "tipo": "ligacao", "obrigatorio": True, "minimo": 1, "maximo": 1, "exemplo": "cadeira:engenharia"},
            ],
            "processo": [
                {"campo": "gatilho-exclusivo", "tipo": "texto", "obrigatorio": True, "minimo": 1, "maximo": 1, "exemplo": "evento"},
            ],
        },
    }

    def _fichario_casa() -> DadosFicharioAjuda:
        return DadosFicharioAjuda(
            fornada="01a22327-aeb7-77d4-9ab9-438f1db732be",
            verbos={
                "casa": {
                    "chave": "verbo:casa",
                    "ligacoes": {
                        "aceita": ["ato:escrever", "ato:ler", "ato:apagar", "ato:verificar"],
                        "alcanca": ["capacidade", "processo"],
                    },
                }
            },
            atos={"escrever": {"chave": "ato:escrever"}},
            gatilhos={},
            esquema_classes=esquema_olaria,
        )

    compilar_ajuda(arvore=arvore, sha="deadbeef", consultar_fichario=_fichario_casa)
    artefato = yaml.safe_load((arvore / "registro" / "ajuda" / "casa.yaml").read_text(encoding="utf-8"))
    assert "esquema_classes" in artefato

    resp_direto = avaliar_pedido_ajuda("casa", ["--help", "capacidade"], arvore=arvore)
    assert resp_direto.atendido and resp_direto.saida == 0
    assert "campos da ficha de capacidade" in resp_direto.stdout
    assert "dono" in resp_direto.stdout
    assert "gatilho-exclusivo" not in resp_direto.stdout

    resp_ato = avaliar_pedido_ajuda("casa", ["criar", "capacidade", "--help"], arvore=arvore)
    assert resp_ato.atendido and resp_ato.saida == 0
    assert "uso: casa criar" in resp_ato.stdout
    assert "campos da ficha de capacidade" in resp_ato.stdout
    assert "gatilho-exclusivo" not in resp_ato.stdout

    casa_yaml = yaml.safe_load((RAIZ / "registro" / "verbos" / "casa.yaml").read_text(encoding="utf-8"))
    for ex in casa_yaml.get("exemplos") or ():
        assert " verbo" not in ex, f"exemplo de casa.yaml cita classe fora de alcanca: {ex!r}"


def test_metrica_recusa_saida_2_em_json_limpo_e_opcoes_coerentes() -> None:
    """DT 1505: `metrica` sai 2 só com JSON de 6 campos em stderr e `--sessao`/`--azp` constam em `verbos --help`."""
    from datetime import datetime

    hoje = datetime.now().astimezone().date().isoformat()
    res = _rodar_verbo("metrica", "verbos", "--bytes", "--desde", hoje)
    assert res.returncode == SAIDA_USO
    assert res.stdout == ""
    linhas = [ln for ln in res.stderr.splitlines() if ln.strip()]
    assert len(linhas) == 1, f"metrica verbos imprimiu texto fora do JSON: {res.stderr!r}"
    erro = _extrair_recusa_ultima_linha(res.stderr)
    assert erro["proximo"] == "metrica verbos --help"
    assert "--sessao" not in erro["recebido"] and "--azp" not in erro["recebido"]

    res_help = _rodar_verbo("metrica", "verbos", "--help")
    assert res_help.returncode == 0
    assert "--sessao" in res_help.stdout and "--azp" in res_help.stdout


def test_tarefas_listar_flags_declaradas_nao_geram_recusa_de_flag() -> None:
    """Cada flag declarada em `registro/verbos/tarefas.yaml` para `listar` é aceita pelo executável."""
    espec, _, _ = carregar_especificacao_fontes("tarefas", RAIZ)
    ato_listar = next(a for a in espec.atos if a.nome == "listar")
    valores_por_flag = {
        "--cadeira": ["engenharia"],
        "--estado": ["em-execucao"],
        "--nivel": ["story"],
        "--originacao": ["tecnico"],
        "--executor": ["engenharia"],
        "--pai": ["4485"],
        "--paradas": [],
        "--quadro": ["delivery"],
        "--campos": ["id,titulo"],
        "--ultimos": ["3"],
        "--json": [],
    }
    declaradas = [f.flag.split()[0] for f in ato_listar.flags]
    assert "--limite" not in declaradas
    assert "--ultimos" in declaradas
    for flag in declaradas:
        assert flag in valores_por_flag, f"flag declarada sem valor de teste: {flag}"
        res = _rodar_verbo("tarefas", "listar", flag, *valores_por_flag[flag])
        assert "flag-desconhecida" not in res.stderr, f"tarefas listar {flag} recusou flag declarada: {res.stderr}"
        assert "opção desconhecida" not in res.stderr, f"tarefas listar {flag} recusou flag declarada: {res.stderr}"


def test_busca_consultar_flags_declaradas_batem_com_pedido() -> None:
    """DT 1510: registro/verbos/busca.yaml não anuncia --limite nem --onde no consultar e bate com lib/busca/pedido.py."""
    from busca.pedido import FILTROS_DISPONIVEIS, receber_pedido

    espec, _, _ = carregar_especificacao_fontes("busca", RAIZ)
    ato_consultar = next(a for a in espec.atos if a.nome == "consultar")
    declaradas = {f.flag.split()[0] for f in ato_consultar.flags}
    esperadas = set(FILTROS_DISPONIVEIS) | {"--ligacoes", "--cursor", "--json"}

    assert "--limite" not in declaradas
    assert "--onde" not in declaradas
    assert declaradas == esperadas

    res_help = _rodar_verbo("busca", "consultar", "--help")
    assert res_help.returncode == 0
    assert "--limite" not in res_help.stdout
    assert "--onde" not in res_help.stdout
    for flag in sorted(esperadas):
        assert flag in res_help.stdout

    # Toda flag declarada para modo condição é aceita por receber_pedido sem recusa de flag desconhecida.
    ped = receber_pedido([
        "--classe", "peca",
        "--prop", "modulo=harness",
        "--sem-prop", "mae",
        "--ligacao", "confere=capacidade:ontologia",
        "--sem-ligacao", "usa",
        "--estado", "ativa",
        "--filhas",
        "--json",
    ])
    assert ped.modo == "classe"
    assert ped.classe == "peca"
    assert ped.filhas is True
    assert ped.como_json is True

    ped_nome = receber_pedido(["lousa", "--ligacoes", "sem", "--json"])
    assert ped_nome.modo == "nome"
    assert ped_nome.com_ligacoes == "sem"
