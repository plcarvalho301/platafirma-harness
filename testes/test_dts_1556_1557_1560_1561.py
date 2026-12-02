# componente: componente:busca-api
"""Contratos dos DTs 1556, 1557, 1560 e 1561 em busca, cliente_io, ajuda e ops."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

HARNESS_ROOT = Path(__file__).resolve().parents[1]
LIB_DIR = HARNESS_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

from ajuda.degraus import (  # noqa: E402
    TETO_ATO_BYTES,
    TETO_VERBO_BYTES,
    carregar_especificacao_fontes,
    montar_ajuda_ato,
    montar_ajuda_verbo,
)
from ajuda.servir import avaliar_pedido_ajuda  # noqa: E402
from busca import catalogo_db, nome, pedido, retorno  # noqa: E402
from cliente_io import leitor as cliente_leitor  # noqa: E402
from cliente_io import retrato as cliente_retrato  # noqa: E402
from cliente_io.recusa import Recusa  # noqa: E402


def _carregar_bin_busca() -> Any:
    caminho = HARNESS_ROOT / "bin" / "busca"
    loader = importlib.machinery.SourceFileLoader("bin_busca_dts_1556", str(caminho))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ DT 1560
def test_dt_1560_bin_busca_reusa_ler_config_leitura_com_layout_real_da_release(
    tmp_path: Path,
) -> None:
    busca_mod = _carregar_bin_busca()
    assert busca_mod.ler_config_leitura is cliente_leitor.ler_config_leitura

    # Layout real da release: <raiz>/current/leitor-escritor/registro/leitura.yaml
    cfg_arq = tmp_path / "current" / "leitor-escritor" / "registro" / "leitura.yaml"
    cfg_arq.parent.mkdir(parents=True)
    cfg_arq.write_text(
        "leitor_unico: true\nsocket: /tmp/pf-dt1560.sock\nprazo_ms: 9000\n",
        encoding="utf-8",
    )

    cfg = busca_mod.ler_config_leitura(env={"PF_RELEASE_RAIZ": str(tmp_path)})
    assert cfg["leitor_unico"] is True
    assert cfg["socket"] == "/tmp/pf-dt1560.sock"
    assert cfg["prazo_ms"] == 9000

    cfg_cur = busca_mod.ler_config_leitura(env={"PLATAFIRMA_RELEASE": str(tmp_path / "current")})
    assert cfg_cur["leitor_unico"] is True
    assert cfg_cur["socket"] == "/tmp/pf-dt1560.sock"


def test_dt_1560_busca_listar_nunca_cai_em_ato_desconhecido_do_motor() -> None:
    busca_mod = _carregar_bin_busca()
    out, err = io.StringIO(), io.StringIO()
    rc = busca_mod.main(
        ["listar", "verbo"],
        saida=out,
        erro=err,
        env={"PF_LEITOR_UNICO": "false"},
    )
    assert rc == 3
    dados = json.loads(err.getvalue().strip())
    assert dados["codigo"] == "leitor-indisponivel"
    assert "motor" not in dados.get("proximo", "")


# ------------------------------------------------------------------ DT 1556
def test_dt_1556_paridade_ajuda_porta_e_flags_do_leitor() -> None:
    espec, verbo_dados, _ = carregar_especificacao_fontes("busca", HARNESS_ROOT)
    nomes_atos = {op["nome"] for op in verbo_dados["operacoes"]}
    assert nomes_atos == {"buscar", "consultar", "ler", "listar"}

    texto_v = montar_ajuda_verbo(espec)
    assert len(texto_v.encode("utf-8")) <= TETO_VERBO_BYTES
    for ato in ("buscar", "consultar", "ler", "listar"):
        texto_a = montar_ajuda_ato(espec, ato)
        assert texto_a is not None
        assert len(texto_a.encode("utf-8")) <= TETO_ATO_BYTES, f"{ato} estourou teto de 2048 B"

    porta = yaml.safe_load((HARNESS_ROOT / "registro" / "porta.yaml").read_text(encoding="utf-8"))
    desc_busca = porta["verbos"]["busca"]["descricao"]
    assert "listar (leitura, ficha)" in desc_busca
    assert "referencia:verbo" in desc_busca

    # Todas as flags declaradas em `ler` são aceitas pelo parser da borda
    op_ler = next(op for op in verbo_dados["operacoes"] if op["nome"] == "ler")
    flags_yaml = {f["flag"].split()[0] for f in op_ler["flags"]}
    flags_parser = cliente_leitor._FLAGS_VALOR_LER | cliente_leitor._FLAGS_BOOL_LER
    assert flags_yaml == flags_parser

    _, ped_termo = cliente_leitor.parsear_chamada_ler(
        ["ler", "referencia:verbo", "--termo", "códigos de saída", "--com-decisoes-ancestrais"],
        {},
        verbo="busca",
    )
    assert isinstance(ped_termo, cliente_leitor.PedidoLer)
    assert ped_termo.seletor.termo == "códigos de saída"
    assert ped_termo.seletor.com_decisoes_ancestrais is True


def test_dt_1556_buscar_particao_e_renderizacao_sumario(tmp_path: Path) -> None:
    busca_mod = _carregar_bin_busca()

    # --particao biblioteca traduz para posicional biblioteca
    norm, rec = busca_mod._normalizar_args_buscar(["--particao", "biblioteca", "--necessidade", "erro"])
    assert rec is None
    assert norm == ["biblioteca", "--necessidade", "erro"]

    # --particao casa recusa de forma estruturada (saída 2) apontando busca consultar
    norm_casa, rec_casa = busca_mod._normalizar_args_buscar(["--particao", "casa", "--necessidade", "verbo"])
    assert norm_casa is None
    assert rec_casa is not None
    assert rec_casa.saida == 2
    assert rec_casa.codigo == "flag-invalida"
    assert "busca consultar" in rec_casa.proximo

    # --modo sumario sem conteudo renderiza sumario em texto
    buf = io.StringIO()
    busca_mod._renderizar_item_ler_texto(
        {
            "chave": "referencia:verbo",
            "versao": "abc123",
            "parte": "sumario",
            "conteudo": None,
            "sumario": {"linhas": 120, "bytes": 4200},
            "parcial": False,
            "avisos": [],
        },
        buf,
    )
    assert "referencia:verbo" in buf.getvalue()
    assert '"linhas": 120' in buf.getvalue()


# ------------------------------------------------------------------ DT 1557
def test_dt_1557_sql_ficha_inclui_referencia_e_busca_consultar_acha_referencias(
    tmp_path: Path,
) -> None:
    assert "'referencia'" in catalogo_db._SQL_DECLARACAO_E_FROM
    assert "'golden'" in catalogo_db._SQL_DECLARACAO_E_FROM
    assert "busca ler referencia:" in catalogo_db._SQL_DECLARACAO_E_FROM

    casa_ref = tmp_path / "casa" / "referencias" / "classes" / "verbo.md"
    casa_ref.parent.mkdir(parents=True)
    casa_ref.write_text(
        "# Classe: verbo\n\n## Padrão do verbo\n\nTodo verbo devolve códigos de saída 0 a 5.\n",
        encoding="utf-8",
    )

    refs = catalogo_db.buscar_referencias_na_release("padrão do verbo", release=tmp_path)
    assert refs
    assert refs[0]["chave"] == "referencia:verbo"
    assert refs[0]["endereco"] == "referencias/classes/verbo.md"
    assert refs[0]["ler"].startswith("busca ler referencia:verbo")

    # Integração com montar_retorno_nome + renderizar_texto + schema JSON
    ped = pedido.receber_pedido(["padrão do verbo"])
    reg = retorno.montar_retorno_nome(
        ped,
        {
            "tipo_resultado": "termo-nao-casou",
            "termo": "padrão do verbo",
            "candidatos": None,
            "disponiveis": {"classes": ["verbo"], "filtros": []},
            "referencias": refs,
            "proximo": [{"tipo": "busca", "chamada": 'busca buscar biblioteca "padrão do verbo"'}],
        },
    )
    esquema = json.loads((LIB_DIR / "busca" / "retorno.schema.json").read_text(encoding="utf-8"))
    assert set(esquema["required"]).issubset(reg.keys())
    assert set(reg.keys()).issubset(esquema["properties"].keys())
    assert "referencias" in esquema["properties"]
    for item_ref in reg["referencias"]:
        assert set(item_ref.keys()) == {"chave", "endereco", "titulo", "linha", "ler"}
        assert isinstance(item_ref["linha"], int) and item_ref["linha"] >= 1
    texto = retorno.renderizar_texto(reg)
    assert "referencia: referencia:verbo" in texto
    assert "busca ler referencia:verbo" in texto

    # No ler, _recusa_nao_casou_no_ler inclui a referência encontrada na cura preservando proximo
    busca_mod = _carregar_bin_busca()
    rec_ler = busca_mod._recusa_nao_casou_no_ler("padrão do verbo", reg)
    assert rec_ler.saida == 1
    assert "referencia:verbo" in rec_ler.cura
    assert "busca ler referencia:verbo" in rec_ler.cura


# ------------------------------------------------------------------ DT 1561
def test_dt_1561_retrato_separa_falhas_de_projecao(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ausente = tmp_path / "nao-existe" / "bancos.json"
    monkeypatch.setenv("PF_BUSCA_BANCOS", str(ausente))
    with pytest.raises(Recusa) as exc_aus:
        cliente_retrato.registro_do_banco("casa")
    assert exc_aus.value.saida == 3
    assert exc_aus.value.codigo == "projecao-ausente"
    assert exc_aus.value.proximo == "ops promover --reconstruir"

    invalido = tmp_path / "bancos.json"
    invalido.write_text("{json quebrado", encoding="utf-8")
    monkeypatch.setenv("PF_BUSCA_BANCOS", str(invalido))
    with pytest.raises(Recusa) as exc_inv:
        cliente_retrato.registro_do_banco("casa")
    assert exc_inv.value.saida == 3
    assert exc_inv.value.codigo == "projecao-invalida"
    assert exc_inv.value.proximo == "ops promover --reconstruir"

    if os.geteuid() != 0:
        invalido.chmod(0)
        try:
            with pytest.raises(Recusa) as exc_perm:
                cliente_retrato.registro_do_banco("casa")
            assert exc_perm.value.saida == 3
            assert exc_perm.value.codigo == "projecao-sem-permissao"
            assert exc_perm.value.proximo == "ops verificar instancia release"
        finally:
            invalido.chmod(stat.S_IRUSR | stat.S_IWUSR)


def test_dt_1561_ops_listar_fichario_recusa_saida_3_sem_projecao(tmp_path: Path) -> None:
    proj_vazia = tmp_path / "projecoes-vazias"
    harness_sem_pipe = tmp_path / "harness-vazio"
    harness_sem_pipe.mkdir()
    env = {
        **os.environ,
        "PF_PROJECOES_DIR": str(proj_vazia),
        "PF_HARNESS_DIR": str(harness_sem_pipe),
    }
    proc = subprocess.run(
        [str(HARNESS_ROOT / "bin" / "ops"), "listar", "fichario"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 3
    assert "projecao-ausente" in proc.stderr
    assert "ops promover --reconstruir" in proc.stderr


def test_dt_1561_ajuda_aviso_offline_aponta_projecoes_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PF_PROJECOES_DIR", str(tmp_path / "sem-proj"))
    arvore = tmp_path / "arvore"
    (arvore / "registro" / "verbos").mkdir(parents=True)
    (arvore / "registro" / "atos.yaml").write_text(
        (HARNESS_ROOT / "registro" / "atos.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (arvore / "registro" / "porta.yaml").write_text(
        yaml.safe_dump({"verbos": {"prova": {"descricao": "verbo de prova"}}}),
        encoding="utf-8",
    )
    (arvore / "registro" / "verbos" / "prova.yaml").write_text(
        yaml.safe_dump(
            {
                "verbo": "prova",
                "operacoes": [
                    {
                        "nome": "listar",
                        "ato_catalogo": "ler",
                        "escrita": False,
                        "resumo": "lista itens",
                        "uso": ["prova listar"],
                        "flags": [],
                        "exemplo": "prova listar",
                    }
                ],
                "exemplos": ["prova listar"],
            }
        ),
        encoding="utf-8",
    )
    resp = avaliar_pedido_ajuda("prova", ["--help"], arvore=arvore)
    assert resp.atendido and resp.saida == 0
    assert "projecoes/current/ajuda/prova.yaml" in resp.stderr
    assert "registro/ajuda/" not in resp.stderr


# ------------------------------------------------------------------ DT 1657
def _iterar_literais_executaveis(arvore: Any) -> list[str]:
    import ast

    docstrings: set[int] = set()
    for no in ast.walk(arvore):
        if isinstance(no, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and no.body:
            prim = no.body[0]
            if isinstance(prim, ast.Expr) and isinstance(prim.value, ast.Constant) and isinstance(prim.value.value, str):
                docstrings.add(id(prim.value))
    return [
        no.value
        for no in ast.walk(arvore)
        if isinstance(no, ast.Constant) and isinstance(no.value, str) and id(no) not in docstrings
    ]


def test_dt_1657_retrato_sem_docker_psql_subprocess_nem_analise_leitura() -> None:
    """DT 1657: cliente_io.retrato não abre subprocesso docker/psql nem usa analise_leitura."""
    import ast
    import inspect

    fonte = inspect.getsource(cliente_retrato)
    arvore = ast.parse(fonte)
    imports = {
        alias.name.split(".", 1)[0]
        for no in ast.walk(arvore)
        if isinstance(no, ast.Import)
        for alias in no.names
    } | {
        no.module.split(".", 1)[0]
        for no in ast.walk(arvore)
        if isinstance(no, ast.ImportFrom) and no.module
    }
    literais = "\n".join(_iterar_literais_executaveis(arvore)).lower()

    assert cliente_retrato.ROLE_LEITURA == "pf_leitor_ro"
    assert "subprocess" not in imports
    assert "selectors" not in imports
    assert "analise_leitura" not in literais
    assert "docker" not in literais
    assert "psql" not in literais
    assert not hasattr(cliente_retrato, "comando_padrao")


def test_dt_1657_retrato_sessao_af_unix_e_falha_fechada(tmp_path: Path) -> None:
    """DT 1657: Retrato conversa sobre AF_UNIX na forma retrato e falha fechado sem leitor."""
    import socket as mod_socket
    import threading

    from cliente_io.quadro import enviar_quadro_json, receber_quadro_json

    sock_path = tmp_path / "leitor.sock"
    recebidos: list[dict[str, Any]] = []
    srv = mod_socket.socket(mod_socket.AF_UNIX, mod_socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(2)

    def _atender() -> None:
        conn, _ = srv.accept()
        try:
            recebidos.append(receber_quadro_json(conn))
            enviar_quadro_json(conn, {"ok": True, "exit_code": 0, "operacao": "abrir"})
            while True:
                msg = receber_quadro_json(conn)
                recebidos.append(msg)
                if msg.get("operacao") == "fechar":
                    enviar_quadro_json(conn, {"ok": True, "exit_code": 0, "operacao": "fechar"})
                    break
                enviar_quadro_json(
                    conn,
                    {"ok": True, "exit_code": 0, "linhas": [{"n": len(recebidos) - 1, "params": msg["parametros"]}]},
                )
        finally:
            conn.close()

    t = threading.Thread(target=_atender, daemon=True)
    t.start()
    try:
        with cliente_retrato.Retrato(prazo=5.0, socket_path=sock_path) as ret:
            r1 = ret.consultar("SELECT $1, $2", "verbo:busca", None)
            r2 = ret.consultar("SELECT $1", ["a", "b"])
    finally:
        t.join(timeout=2)
        srv.close()

    assert r1 == [{"n": 1, "params": ["verbo:busca", None]}]
    assert r2 == [{"n": 2, "params": [["a", "b"]]}]
    assert recebidos[0]["forma"] == "retrato"
    assert recebidos[0]["operacao"] == "abrir"
    assert recebidos[-1]["operacao"] == "fechar"

    ausente = tmp_path / "sem-leitor.sock"
    with pytest.raises(Recusa) as exc_off, cliente_retrato.Retrato(prazo=1.0, socket_path=ausente):
        pass
    assert exc_off.value.saida == 3
    assert exc_off.value.codigo == "banco-indisponivel"
    assert "leitor" in exc_off.value.cura.lower()
