# componente: componente:verbo-acervo
# Contrato de `acervo exportar` e da limpeza do `acervo extrato` (pedido 20260922T220127-dados)
import importlib.machinery
import importlib.util
import os
import subprocess

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BIN = os.path.join(REPO, "bin", "acervo")


def _carrega(nome):
    caminho = os.path.join(REPO, "bin", "_acervo", nome)
    loader = importlib.machinery.SourceFileLoader(f"_acervo_{nome}", caminho)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _ficha_do_motor(monkeypatch, enderecos, banco=None):
    """Leitor falso: a ficha motor:rag que o leitor unico serviria (um valor por atributo)."""
    import fichas_operacionais

    dados = {"enderecos": [enderecos]}
    if banco is not None:
        dados["bancos"] = [{"banco": banco}]
    ficha = {"chave": "motor:rag", "classe": "motor", "dados": dados, "ligacoes": {"saida": {}, "chegada": {}}}
    monkeypatch.setattr(fichas_operacionais, "ler_ficha", lambda chave, leitor=None: ficha)


def test_exportar_leitor_fora_sai_3_nomeando_o_leitor(tmp_path, monkeypatch):
    env = {**os.environ, "PF_LEITOR_SOCKET": str(tmp_path / "sem-leitor.sock"), "PLATAFIRMA_INSTANCIA": str(tmp_path)}
    r = subprocess.run([BIN, "exportar"], capture_output=True, text=True, env=env)
    assert r.returncode == 3


def test_exportar_recusa_argumento():
    r = subprocess.run([BIN, "exportar", "obra"], capture_output=True, text=True)
    assert r.returncode == 2
    assert "acervo exportar" in r.stderr


def test_exportar_sem_bancada_aponta_o_caminho(tmp_path):
    env = {**os.environ, "PLATAFIRMA_BANCADA": str(tmp_path), "PF_SESSAO": "x", "PF_CADEIRA": "y"}
    r = subprocess.run([BIN, "exportar"], capture_output=True, text=True, env=env)
    assert r.returncode == 3
    assert "repo abrir platafirma-conhecimento" in r.stderr


def test_exportar_prefere_a_bancada_da_sessao(tmp_path, monkeypatch):
    for chave in ("sessao-1", "engenharia"):
        (tmp_path / "wt" / "platafirma-conhecimento" / chave / ".git").mkdir(parents=True)
    (tmp_path / "platafirma-conhecimento" / ".git").mkdir(parents=True)
    monkeypatch.setenv("PLATAFIRMA_BANCADA", str(tmp_path))
    monkeypatch.setenv("PF_CADEIRA", "claudinho-engenharia")
    mod = _carrega("exportar")
    monkeypatch.setenv("PF_SESSAO", "sessao-1")
    assert mod.bancada_do_repo().name == "sessao-1"
    monkeypatch.setenv("PF_SESSAO", "outra")
    assert mod.bancada_do_repo().name == "engenharia"


def test_exportar_ambiente_cai_no_cofre_so_com_o_do_banco(tmp_path, monkeypatch):
    cofre = tmp_path / "segredos" / "rag"
    cofre.mkdir(parents=True)
    for nome, valor in (("POSTGRES_PASSWORD", "x"), ("EMBED_MODEL", "m"), ("ANTHROPIC_API_KEY", "k")):
        (cofre / nome).write_text(valor + "\n")
    monkeypatch.setenv("PLATAFIRMA_INSTANCIA", str(tmp_path))
    mod = _carrega("exportar")
    _ficha_do_motor(monkeypatch, {"stack": "rag", "container": "",
                                  "env_da_ingestao": "/srv/platafirma/casa/deploy/rag/ausente.env"})
    env = mod.ambiente_da_ingestao()
    assert env == {"POSTGRES_PASSWORD": "x", "EMBED_MODEL": "m"}


def test_exportar_cofre_e_o_da_stack_do_banco(tmp_path, monkeypatch):
    # a busca mora na stack `busca`, o banco na stack `rag`: o cofre certo e o do banco
    for stack, nome, valor in (("busca", "BUSCA_PG_PASSWORD", "b"), ("rag", "POSTGRES_PASSWORD", "x"),
                               ("rag", "EMBED_MODEL", "m")):
        (tmp_path / "segredos" / stack).mkdir(parents=True, exist_ok=True)
        (tmp_path / "segredos" / stack / nome).write_text(valor + "\n")
    monkeypatch.setenv("PLATAFIRMA_INSTANCIA", str(tmp_path))
    mod = _carrega("exportar")
    _ficha_do_motor(monkeypatch, {"stack": "busca", "container": "",
                                  "env_da_ingestao": "/srv/platafirma/casa/deploy/rag/ausente.env"},
                    banco={"stack": "rag"})
    env = mod.ambiente_da_ingestao()
    assert env == {"POSTGRES_PASSWORD": "x", "EMBED_MODEL": "m"}


def test_extrato_limpa_caractere_de_controle():
    mod = _carrega("extrato")
    assert mod.limpa("a\x01b\x1fc\td\ne") == "abc\td\ne"
    assert mod.limpa(None) is None
