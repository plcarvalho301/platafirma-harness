# componente: componente:busca-api
"""Contratos da story #4383: nome ambíguo, oplog de termo-nao-casou, universo_fechado e certeza no consultar."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

RAIZ = Path(__file__).resolve().parents[1]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

import oplog
from busca.conceito import normalizar_termo
from busca.nome import registrar_termo_nao_casou
from busca.pedido import receber_pedido

DIGEST_VALIDO = "v1:" + ("a" * 64)


def _carregar_bin_busca() -> Any:
    caminho = RAIZ / "bin" / "busca"
    loader = importlib.machinery.SourceFileLoader("bin_busca_universo_4383", str(caminho))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


BIN_BUSCA = _carregar_bin_busca()


@pytest.fixture
def release_falsa(tmp_path: Path) -> Path:
    arq = tmp_path / "current" / "conhecimento" / "ontologia" / "olaria" / "versao-da-classe.yaml"
    arq.parent.mkdir(parents=True, exist_ok=True)
    arq.write_text(
        "\n".join([
            "versao: 1",
            "fontes:",
            "  - fornada-da-classe",
            "  - iniciou-do-dado-vigente",
            "  - iniciou-da-ligacao-vigente",
            "  - evento-que-cita-a-classe",
            "casos:",
            "  shape:",
            "    - fornada-de-toda-classe",
            "  dicionario:",
            "    - fornada-de-todo-dicionario",
            "    - fornada-de-todo-valor",
            "eventos:",
            "  - fornada-gravada",
            "mais_recente:",
            "  - ocorrido_em desc",
            "  - uuid desc",
            "",
        ]),
        encoding="utf-8",
    )
    return tmp_path


def _validar_esquema_v1(registro: dict[str, Any]) -> None:
    arq = RAIZ / "lib" / "busca" / "retorno.schema.json"
    esquema = json.loads(arq.read_text(encoding="utf-8"))
    obrigatorias = set(esquema["required"])
    assert obrigatorias.issubset(registro.keys())
    permitidas = set(esquema["properties"].keys())
    assert set(registro.keys()).issubset(permitidas)
    if registro.get("universo") is not None:
        assert set(registro["universo"].keys()) == {"modulos", "fechado", "cobertura_integral"}
    if registro.get("certeza") is not None:
        assert set(registro["certeza"].keys()) == {
            "tipo",
            "classe",
            "condicao",
            "digest",
            "varredura",
            "mensagem",
        }
        assert registro["certeza"]["tipo"] in {
            "afirmativa-de-inexistencia",
            "negativa-com-varredura",
        }


class _ConexaoUniversoFalsa:
    """Stub do Retrato para exercitar nome ambíguo, oplog, universo_fechado, parcial e digest."""

    def __init__(
        self,
        *,
        digest: str | None = DIGEST_VALIDO,
        falhar_universo: Exception | None = None,
    ) -> None:
        self.digest = digest
        self.falhar_universo = falhar_universo
        self.chamadas_valores: list[tuple[Any, ...]] = []
        self._shapes: dict[str, dict[str, Any]] = {
            "verbo": {
                "uuid": "00000000-0000-0000-0000-000000000001",
                "modulo": "casa",
                "universo_fechado": True,
                "filhas": [],
            },
            "obra": {
                "uuid": "00000000-0000-0000-0000-000000000002",
                "modulo": "biblioteca",
                "universo_fechado": False,
                "filhas": [],
            },
            "card": {
                "uuid": "00000000-0000-0000-0000-000000000003",
                "modulo": "rastreador",
                "universo_fechado": True,
                "filhas": [],
            },
            "coisa": {
                "uuid": "00000000-0000-0000-0000-000000000004",
                "modulo": "casa",
                "universo_fechado": True,
                "filhas": [("00000000-0000-0000-0000-000000000002", "obra")],
            },
            "motor": {
                "uuid": "00000000-0000-0000-0000-000000000005",
                "modulo": "casa",
                "universo_fechado": True,
                "filhas": [],
            },
            "shape": {
                "uuid": "00000000-0000-0000-0000-000000000006",
                "modulo": "casa",
                "universo_fechado": True,
                "filhas": [],
            },
            "coisa-fechada": {
                "uuid": "00000000-0000-0000-0000-000000000007",
                "modulo": "casa",
                "universo_fechado": True,
                "filhas": [
                    ("00000000-0000-0000-0000-000000000001", "verbo"),
                    ("00000000-0000-0000-0000-000000000005", "motor"),
                ],
            },
        }
        self._por_uuid = {v["uuid"]: (k, v) for k, v in self._shapes.items()}

    def digest_universo(self) -> str | None:
        return self.digest

    def resolver_nomes(self, termos: list[str]) -> list[dict[str, Any]]:
        linhas: list[dict[str, Any]] = []
        for idx, termo in enumerate(termos, start=1):
            norm = normalizar_termo(termo)
            if norm == "gestao estrategica":
                linhas.append({
                    "ord": idx,
                    "norm": norm,
                    "passo": 1,
                    "chave": "capacidade:processos",
                    "classe": "capacidade",
                    "e_classe": False,
                    "rotulo": "gestão estratégica",
                    "definicao": "Capacidade de governar processos e estratégia da firma.",
                    "digest": self.digest,
                })
                linhas.append({
                    "ord": idx,
                    "norm": norm,
                    "passo": 4,
                    "chave": "gestao-estrategica",
                    "classe": "persona",
                    "e_classe": False,
                    "rotulo": "gestão estratégica",
                    "definicao": "Persona responsável pela gestão estratégica da casa.",
                    "digest": self.digest,
                })
            else:
                linhas.append({
                    "ord": idx,
                    "norm": norm,
                    "passo": None,
                    "chave": None,
                    "classe": None,
                    "e_classe": None,
                    "rotulo": None,
                    "definicao": None,
                    "digest": self.digest,
                })
        return linhas

    def candidatos_proximos(self, tokens: list[str]) -> list[dict[str, Any]]:
        if any("motor" in t for t in tokens):
            return [{
                "chave": "verbo:motor",
                "classe": "verbo",
                "e_classe": False,
                "rotulo": "motor",
                "nomes_norm": ["motor"],
                "texto_norm": "verbo do motor de busca",
            }]
        return []

    def consultar(self, sql: str, *parametros: Any) -> list[dict[str, Any]]:
        s = " ".join(sql.split())
        if "WHERE f.chave_humana = $1" in s:
            ch = str(parametros[0])
            if ch == "verbo:busca":
                return [{
                    "uuid": "00000000-0000-0000-0000-000000000101",
                    "chave": "verbo:busca",
                    "classe": "verbo",
                    "classe_uuid": self._shapes["verbo"]["uuid"],
                }]
            return []
        if "SELECT jsonb_build_object(" in s:
            return [{
                "ficha": {
                    "chave": "verbo:busca",
                    "classe": "verbo",
                    "criada_em": "2026-11-30T00:00:00+00:00",
                    "dados": {},
                    "ligacoes": {"saida": {}, "chegada": {}},
                    "declaracao": None,
                }
            }]
        if "FROM casa.shape WHERE slug = $1" in s:
            slug = str(parametros[0])
            info = self._shapes.get(slug)
            return [{"uuid": info["uuid"], "classe": slug}] if info else []
        if "FROM casa_leitura.linhagem_das_classes WHERE ancestral_uuid" in s:
            uid = str(parametros[0])
            slug, info = self._por_uuid[uid]
            return [{"uuid": uid, "classe": slug}, *[{"uuid": u, "classe": c} for u, c in info["filhas"]]]
        if "FROM casa_leitura.linhagem_das_classes ORDER BY classe" in s:
            return [{"classe": c} for c in sorted(self._shapes)]
        if "v.universo_fechado" in s:
            if self.falhar_universo is not None:
                raise self.falhar_universo
            uuids = list(parametros[0])
            res = []
            for uid in uuids:
                slug, info = self._por_uuid[uid]
                res.append({
                    "uuid": uid,
                    "classe": slug,
                    "modulo": info["modulo"],
                    "universo_fechado": info["universo_fechado"],
                })
            return res
        if "FROM casa.valor v JOIN casa.dicionario d" in s:
            dic_slug = str(parametros[0])
            if dic_slug == "modulo":
                return [
                    {"slug": "casa", "rotulo": "casa"},
                    {"slug": "rastreador", "rotulo": "rastreador"},
                    {"slug": "biblioteca", "rotulo": "biblioteca"},
                    {"slug": "inteligencia", "rotulo": "inteligência"},
                    {"slug": "mundo", "rotulo": "mundo"},
                ]
            return []
        if "catalogo_da_classe" in s or "FROM casa.restricao" in s:
            uuids = set(parametros[0])
            if self._shapes["verbo"]["uuid"] in uuids:
                return [{
                    "classe": "verbo",
                    "propriedade": "forma-de-entrega",
                    "propriedade_id": "11111111-1111-1111-1111-111111111111",
                    "restricao": "22222222-2222-2222-2222-222222222222",
                    "tipo_de_valor": "dicionario",
                    "sentido": "saida",
                    "dicionario": "33333333-3333-3333-3333-333333333333",
                    "valores": [
                        {"slug": "ato-do-catalogo", "rotulo": "ato do catálogo"},
                        {"slug": "ciclo", "rotulo": "ciclo"},
                        {"slug": "habilidade", "rotulo": "habilidade"},
                        {"slug": "servico-na-porta", "rotulo": "serviço na porta"},
                    ],
                    "estados": None,
                }]
            return []
        if "consultar_fichas" in s or "FROM cabecalho h LEFT JOIN pagina p" in s:
            return [{
                "total": 0,
                "antes": 0,
                "digest": self.digest,
                "fornada": "01a2290d-9ad2-7942-9f5e-da41c0790409",
                "uuid": None,
                "ordem": None,
                "chave": None,
                "classe": None,
                "rotulo": None,
                "estado": None,
            }]
        if "valores_da_propriedade" in s or "SELECT valor, count(*) AS fichas" in s:
            self.chamadas_valores.append(parametros)
            fonte, _restricoes, coluna, _classes = parametros
            if fonte == "shape" and coluna == "modulo":
                return [
                    {"valor": "casa", "fichas": 120},
                    {"valor": "biblioteca", "fichas": 5},
                ]
            return [
                {"valor": "servico-na-porta", "fichas": 28},
            ]
        return []


def test_nome_ambiguo_devolve_todas_ordenadas_por_passo_e_chave() -> None:
    con = _ConexaoUniversoFalsa()
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "gestão estratégica", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        resolvedor_conceito=lambda _t: [],
    )
    assert rc == 0, err.getvalue()
    reg = json.loads(out.getvalue())
    _validar_esquema_v1(reg)
    assert reg["modo"] == "nome"
    assert reg["digest"] == DIGEST_VALIDO
    assert reg["total"] == 2
    assert [(f["chave"], f["classe"], f["passo"]) for f in reg["fichas"]] == [
        ("capacidade:processos", "capacidade", 1),
        ("gestao-estrategica", "persona", 4),
    ]
    assert all(f["definicao"] for f in reg["fichas"])


def test_termo_nao_casou_grava_oplog_por_cadeira_sem_buscar_sentido(tmp_path: Path) -> None:
    con = _ConexaoUniversoFalsa()
    out, err = io.StringIO(), io.StringIO()
    env = {
        "PF_CADEIRA": "engenharia",
        "PF_SESSAO": "sessao-4383",
        "PF_ORDEM_ID": "ordem-4383",
        "PF_SUJEITO": "engenharia",
        "OPS_LOG_DIR": str(tmp_path),
    }
    rc = BIN_BUSCA.main(
        ["consultar", "motorzinho", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        env=env,
        resolvedor_conceito=lambda _t: [],
    )
    assert rc == 0, err.getvalue()
    reg = json.loads(out.getvalue())
    _validar_esquema_v1(reg)
    assert reg["desfecho"] == "termo-nao-casou"
    assert reg["digest"] == DIGEST_VALIDO
    assert reg["candidatos"] and reg["candidatos"][0]["chave"] == "verbo:motor"

    arquivos = sorted(tmp_path.glob("ops-*.jsonl"))
    assert len(arquivos) == 1
    eventos = [json.loads(ln) for ln in arquivos[0].read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(eventos) == 1
    ev = eventos[0]
    assert ev["evento"] == "termo_nao_casou"
    assert ev["tool"] == "busca"
    assert ev["ato"] == "consultar"
    assert ev["cadeira"] == "engenharia"
    assert ev["sessao_id"] == "sessao-4383"
    assert ev["ordem_id"] == "ordem-4383"
    assert ev["termo"] == "motorzinho"
    assert ev["candidatos_n"] == 1
    assert oplog.validar(ev) == []


def test_termo_nao_casou_nao_aborta_quando_oplog_falha(tmp_path: Path) -> None:
    arquivo_no_lugar_de_dir = tmp_path / "nao-eh-dir"
    arquivo_no_lugar_de_dir.write_text("bloqueio", encoding="utf-8")
    ped = receber_pedido(["motorzinho"], env={"PF_CADEIRA": "engenharia"})
    ok = registrar_termo_nao_casou(
        "motorzinho",
        ped,
        candidatos_n=0,
        diretorio_log=arquivo_no_lugar_de_dir,
    )
    assert ok is False


def test_consulta_vazia_modulo_fechado_integral_emite_afirmativa_com_valores_a_parte(
    release_falsa: Path,
) -> None:
    con = _ConexaoUniversoFalsa()
    out_json, err_json = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "--classe", "verbo", "--prop", "forma-de-entrega=habilidade", "--json"],
        saida=out_json,
        erro=err_json,
        abrir_retrato=lambda: con,
        release=release_falsa,
    )
    assert rc == 0, err_json.getvalue()
    reg = json.loads(out_json.getvalue())
    _validar_esquema_v1(reg)
    assert reg["total"] == 0
    assert reg["universo"] == {"modulos": ["casa"], "fechado": True, "cobertura_integral": True}
    assert reg["certeza"]["tipo"] == "afirmativa-de-inexistencia"
    assert reg["certeza"]["classe"] == "verbo"
    assert "forma-de-entrega=habilidade" in reg["certeza"]["condicao"]
    assert reg["certeza"]["digest"] == DIGEST_VALIDO
    assert reg["valores_existentes"] == [
        {"valor": "servico-na-porta", "contagem": 28},
    ]
    assert len(con.chamadas_valores) == 1
    assert con.chamadas_valores[0][0] == "dado"
    assert con.chamadas_valores[0][1] == ["22222222-2222-2222-2222-222222222222"]

    out_txt, err_txt = io.StringIO(), io.StringIO()
    rc_txt = BIN_BUSCA.main(
        ["consultar", "--classe", "verbo", "--prop", "forma-de-entrega=habilidade"],
        saida=out_txt,
        erro=err_txt,
        abrir_retrato=lambda: con,
        release=release_falsa,
    )
    assert rc_txt == 0, err_txt.getvalue()
    texto = out_txt.getvalue()
    assert "afirmativa de inexistência" in texto
    assert "verbo" in texto
    assert "forma-de-entrega=habilidade" in texto
    assert DIGEST_VALIDO in texto
    assert "valor existente: servico-na-porta (28)" in texto

    out_inv, err_inv = io.StringIO(), io.StringIO()
    rc_inv = BIN_BUSCA.main(
        ["consultar", "--classe", "verbo", "--prop", "forma-de-entrega=inexistente", "--json"],
        saida=out_inv,
        erro=err_inv,
        abrir_retrato=lambda: con,
        release=release_falsa,
    )
    assert rc_inv == 2
    assert json.loads(err_inv.getvalue())["erro"]["codigo"] == "valor-fora-do-dicionario"


def test_consulta_vazia_coluna_fixa_dicionario_popula_valores_existentes(
    release_falsa: Path,
) -> None:
    con = _ConexaoUniversoFalsa()
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "--classe", "shape", "--prop", "modulo=mundo", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        release=release_falsa,
    )
    assert rc == 0, err.getvalue()
    reg = json.loads(out.getvalue())
    _validar_esquema_v1(reg)
    assert reg["total"] == 0
    assert reg["certeza"]["tipo"] == "afirmativa-de-inexistencia"
    assert reg["valores_existentes"] == [
        {"valor": "casa", "contagem": 120},
        {"valor": "biblioteca", "contagem": 5},
    ]
    assert len(con.chamadas_valores) == 1
    assert con.chamadas_valores[0][0] == "shape"
    assert con.chamadas_valores[0][2] == "modulo"


def test_consulta_vazia_com_filhas_parcial_por_acesso_devolve_negativa(
    release_falsa: Path,
) -> None:
    con = _ConexaoUniversoFalsa()
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "--classe", "coisa-fechada", "--filhas", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        autorizador=lambda cls, _s: cls != "motor",
        release=release_falsa,
    )
    assert rc == 0, err.getvalue()
    reg = json.loads(out.getvalue())
    _validar_esquema_v1(reg)
    assert reg["universo"] == {
        "modulos": ["casa"],
        "fechado": True,
        "cobertura_integral": False,
    }
    assert reg["certeza"]["tipo"] == "negativa-com-varredura"
    assert "afirmativa" not in reg["certeza"]["mensagem"]
    assert "acesso" in reg["certeza"]["varredura"]


def test_consulta_vazia_modulo_aberto_devolve_negativa_com_varredura(release_falsa: Path) -> None:
    con = _ConexaoUniversoFalsa()
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "--classe", "obra", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        release=release_falsa,
    )
    assert rc == 0, err.getvalue()
    reg = json.loads(out.getvalue())
    _validar_esquema_v1(reg)
    assert reg["total"] == 0
    assert reg["universo"] == {"modulos": ["biblioteca"], "fechado": False, "cobertura_integral": False}
    assert reg["certeza"]["tipo"] == "negativa-com-varredura"
    assert "afirmativa" not in reg["certeza"]["mensagem"]
    assert "biblioteca" in reg["certeza"]["varredura"]


def test_consulta_vazia_modulo_externo_parcial_rastreador_devolve_negativa(
    release_falsa: Path,
) -> None:
    con = _ConexaoUniversoFalsa()
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "--classe", "card", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        release=release_falsa,
    )
    assert rc == 0, err.getvalue()
    reg = json.loads(out.getvalue())
    _validar_esquema_v1(reg)
    assert reg["total"] == 0
    assert reg["universo"] == {"modulos": ["rastreador"], "fechado": True, "cobertura_integral": False}
    assert reg["certeza"]["tipo"] == "negativa-com-varredura"
    assert "parciais" in reg["certeza"]["varredura"]


def test_consulta_vazia_com_filhas_modulos_mistos_devolve_negativa(release_falsa: Path) -> None:
    con = _ConexaoUniversoFalsa()
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "--classe", "coisa", "--filhas", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        release=release_falsa,
    )
    assert rc == 0, err.getvalue()
    reg = json.loads(out.getvalue())
    _validar_esquema_v1(reg)
    assert reg["universo"] == {
        "modulos": ["biblioteca", "casa"],
        "fechado": False,
        "cobertura_integral": False,
    }
    assert reg["certeza"]["tipo"] == "negativa-com-varredura"
    assert "mistos" in reg["certeza"]["varredura"]


@pytest.mark.parametrize("digest_ruim", ["", None, "v1:invalido", "corrompido"])
def test_digest_ausente_ou_ilegivel_recusa_saida_5_em_seis_campos(
    digest_ruim: str | None,
    release_falsa: Path,
) -> None:
    con = _ConexaoUniversoFalsa(digest=digest_ruim)
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "--classe", "verbo", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        release=release_falsa,
    )
    assert rc == 5
    assert out.getvalue() == ""
    rec = json.loads(err.getvalue())["erro"]
    assert rec["codigo"] == "digest-ilegivel"
    assert set(rec.keys()) >= {"codigo", "onde", "recebido", "regra", "cura", "proximo"}


def test_falha_ao_ler_universo_fechado_recusa_saida_3(release_falsa: Path) -> None:
    con = _ConexaoUniversoFalsa(falhar_universo=RuntimeError("conexao perdida"))
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "--classe", "verbo", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        release=release_falsa,
    )
    assert rc == 3
    assert out.getvalue() == ""
    rec = json.loads(err.getvalue())["erro"]
    assert rec["codigo"] == "banco-indisponivel"
    assert rec["onde"] == "universo_fechado"
    assert set(rec.keys()) >= {"codigo", "onde", "recebido", "regra", "cura", "proximo"}


@pytest.mark.parametrize("termo", ["gestão estratégica", "motorzinho", "verbo:busca"])
@pytest.mark.parametrize("digest_ruim", ["", None, "v1:invalido", "corrompido"])
def test_consultar_modo_nome_digest_ausente_ou_ilegivel_recusa_saida_5(
    termo: str,
    digest_ruim: str | None,
) -> None:
    con = _ConexaoUniversoFalsa(digest=digest_ruim)
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", termo, "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        resolvedor_conceito=lambda _t: [],
    )
    assert rc == 5
    assert out.getvalue() == ""
    rec = json.loads(err.getvalue())["erro"]
    assert rec["codigo"] == "digest-ilegivel"
    assert rec["onde"] == "digest"
    assert set(rec.keys()) >= {"codigo", "onde", "recebido", "regra", "cura", "proximo"}


def test_consultar_chave_humana_exata_e_texto_modo_nome_devolvem_digest() -> None:
    con = _ConexaoUniversoFalsa()
    out_ex, err_ex = io.StringIO(), io.StringIO()
    rc_ex = BIN_BUSCA.main(
        ["consultar", "verbo:busca", "--json"],
        saida=out_ex,
        erro=err_ex,
        abrir_retrato=lambda: con,
        resolvedor_conceito=lambda _t: [],
    )
    assert rc_ex == 0, err_ex.getvalue()
    reg_ex = json.loads(out_ex.getvalue())
    _validar_esquema_v1(reg_ex)
    assert reg_ex["modo"] == "nome"
    assert reg_ex["digest"] == DIGEST_VALIDO
    assert reg_ex["fichas"][0]["chave"] == "verbo:busca"

    for termo in ("gestão estratégica", "motorzinho"):
        out_txt, err_txt = io.StringIO(), io.StringIO()
        rc_txt = BIN_BUSCA.main(
            ["consultar", termo],
            saida=out_txt,
            erro=err_txt,
            abrir_retrato=lambda: con,
            resolvedor_conceito=lambda _t: [],
        )
        assert rc_txt == 0, err_txt.getvalue()
        assert f"digest {DIGEST_VALIDO}" in out_txt.getvalue()


def test_ler_por_nome_termo_nao_casou_grava_oplog_com_ato_ler(tmp_path: Path) -> None:
    con = _ConexaoUniversoFalsa()
    out, err = io.StringIO(), io.StringIO()
    env = {
        "PF_CADEIRA": "engenharia",
        "PF_SESSAO": "sessao-1619",
        "PF_ORDEM_ID": "ordem-1619",
        "PF_SUJEITO": "engenharia",
        "OPS_LOG_DIR": str(tmp_path),
    }
    rc = BIN_BUSCA.main(
        ["ler", "motorzinho", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        env=env,
        resolvedor_conceito=lambda _t: [],
    )
    assert rc == 1
    assert out.getvalue() == ""
    rec = json.loads(err.getvalue())
    assert rec["codigo"] == "termo-nao-casou"

    arquivos = sorted(tmp_path.glob("ops-*.jsonl"))
    assert len(arquivos) == 1
    eventos = [json.loads(ln) for ln in arquivos[0].read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(eventos) == 1
    ev = eventos[0]
    assert ev["evento"] == "termo_nao_casou"
    assert ev["tool"] == "busca"
    assert ev["ato"] == "ler"
    assert ev["cadeira"] == "engenharia"
    assert ev["sessao_id"] == "sessao-1619"
    assert ev["ordem_id"] == "ordem-1619"
    assert ev["termo"] == "motorzinho"
    assert ev["candidatos_n"] == 1
    assert oplog.validar(ev) == []
