# componente: componente:busca-api
"""Contratos dos DTs 1554 e 1555 no verbo `busca` (`consultar` e `ler`).

DT 1554: sem casamento por nome, `busca` devolve classes e fichas mais próximas em ordem de
proximidade (sem despejar ~170 classes) e aponta `proximo` para busca na casa quando o termo
é da casa, reservando a biblioteca para pergunta de literatura.

DT 1555: conceito declarado no tesauro (`verbo:acervo`) resolve por `busca ler` (chave ou nome)
e `busca consultar`, mantendo autorização por classe, falha alta em saída 3 quando o tesauro
está indisponível e compatibilidade com o esquema v1.
"""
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

from busca.conceito import (  # noqa: E402
    ConceitoDeclarado,
    ErroDependenciaConceito,
    buscar_conceitos_por_nome,
    ler_conceito,
    normalizar_termo,
)
from busca.nome import (  # noqa: E402
    TETO_CANDIDATOS,
    TETO_CLASSES_DISPONIVEIS,
    chamada_busca_na_casa,
    chamada_busca_pelo_sentido,
    rankear_classes_proximas,
)


def _carregar_bin_busca() -> Any:
    caminho = RAIZ / "bin" / "busca"
    loader = importlib.machinery.SourceFileLoader("bin_busca_dts_1554_1555", str(caminho))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


BIN_BUSCA = _carregar_bin_busca()

CONCEITO_CODIGO_DE_SAIDA = ConceitoDeclarado(
    id="d76a5ca9-9b69-4ccd-84af-cbe25a2ea9b2",
    slug="codigo-de-saida",
    rotulo="Código de saída",
    definicao="Inteiro padronizado retornado ao encerrar um comando ou verbo para classificar o desfecho.",
    versao="f15074ed363e",
    outros_rotulos=("exit code",),
    natureza="modelo",
    estatuto="instituido",
    mais_amplo="contratos-de-interface",
    mais_amplo_tipo="partitiva",
    obras_vivas=5,
    passo=2,
)

CONCEITO_SO_TESAURO = ConceitoDeclarado(
    id="11111111-2222-3333-4444-555555555555",
    slug="idempotencia-de-consumo",
    rotulo="Idempotência de consumo",
    definicao="Propriedade de repetir o consumo da mesma mensagem sem duplicar efeito.",
    versao="abcd1234ef56",
    outros_rotulos=(),
    natureza="disposicao",
    estatuto="doutrinario",
    obras_vivas=2,
    passo=2,
)


class _ConexaoCasaFalsa:
    """Stub de conexão do `Retrato` com ~170 classes para exercitar DTs 1554 e 1555 sem Postgres."""

    def __init__(self, *, incluir_ficha_conceito: bool = True) -> None:
        self._classes_extras = [f"classe-extra-{i:03d}" for i in range(1, 166)]
        self._shapes: dict[str, dict[str, Any]] = {
            "desfecho": {
                "rotulo": "desfecho",
                "definicao": "Evento pontual que marca o fim com a classe de saida da tabela unica da casa e codigo do erro.",
            },
            "interface-de-verbo": {
                "rotulo": "interface de verbo",
                "definicao": "Acordo dos atos de um verbo: entrada, saida e codigos de saida de cada ato.",
            },
            "verbo": {
                "rotulo": "verbo",
                "definicao": "Comando que oferece uma capacidade da casa com atos e operacoes proprias.",
            },
            "ato": {
                "rotulo": "ato",
                "definicao": "Servico tecnico do catalogo fechado executado na camada comum de verbos.",
            },
            "gabarito": {
                "rotulo": "gabarito",
                "definicao": "Regua de verificacao usada pela esteira e pelo lint.",
            },
            "conceito": {
                "rotulo": "conceito",
                "definicao": "Unidade de pensamento do tesauro na biblioteca.",
            },
            "shape": {
                "rotulo": "shape",
                "definicao": "Definicao estrutural de uma classe do fichario.",
            },
        }
        self._fichas: dict[str, dict[str, Any]] = {}
        for slug, info in self._shapes.items():
            uid = f"00000000-0000-7000-8000-{abs(hash(slug)) % 10**12:012d}"
            self._fichas[slug] = {
                "uuid": uid,
                "chave": slug,
                "classe": "shape",
                "classe_uuid": "00000000-0000-7000-8000-000000000001",
                "rotulo": info["rotulo"],
                "definicao": info["definicao"],
                "ligacoes": {"saida": {}, "chegada": {}},
            }
        self._fichas["dicionario:classe-de-saida"] = {
            "uuid": "00000000-0000-7000-8000-000000000901",
            "chave": "dicionario:classe-de-saida",
            "classe": "dicionario",
            "classe_uuid": "00000000-0000-7000-8000-000000000002",
            "rotulo": "Classe de saída",
            "definicao": "Valores da tabela de classe de saida de desfecho.",
            "ligacoes": {"saida": {}, "chegada": {}},
        }
        if incluir_ficha_conceito:
            self._fichas[f"conceito:{CONCEITO_CODIGO_DE_SAIDA.id}"] = {
                "uuid": CONCEITO_CODIGO_DE_SAIDA.id,
                "chave": f"conceito:{CONCEITO_CODIGO_DE_SAIDA.id}",
                "classe": "conceito",
                "classe_uuid": self._fichas["conceito"]["uuid"],
                "rotulo": None,
                "definicao": None,
                "ligacoes": {
                    "saida": {
                        "identifica-se-por": [f"identidade:{CONCEITO_CODIGO_DE_SAIDA.id}"],
                        "lastreia": ["ato", "instrucao", "interface-de-verbo", "laco", "pipeline"],
                    },
                    "chegada": {},
                },
            }

    def __enter__(self) -> _ConexaoCasaFalsa:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def resta(self) -> float:
        return 5.0

    def digest_universo(self) -> str:
        return "v1:" + ("b" * 64)

    def resolver_nomes(self, termos: list[str]) -> list[dict[str, Any]]:
        digest = self.digest_universo()
        saida: list[dict[str, Any]] = []
        for idx, cru in enumerate(termos, start=1):
            norm = normalizar_termo(cru)
            achados = []
            for ch, meta in self._fichas.items():
                nomes = {normalizar_termo(ch.split(":", 1)[-1])}
                if meta.get("rotulo"):
                    nomes.add(normalizar_termo(str(meta["rotulo"])))
                if norm and norm in nomes:
                    achados.append(meta)
            if not achados:
                saida.append({
                    "ord": idx, "norm": norm, "passo": None, "chave": None,
                    "classe": None, "e_classe": None, "rotulo": None, "definicao": None,
                    "digest": digest,
                })
            else:
                for meta in achados:
                    saida.append({
                        "ord": idx, "norm": norm, "passo": 2,
                        "chave": meta["chave"], "classe": meta["classe"],
                        "e_classe": meta["classe"] == "shape",
                        "rotulo": meta.get("rotulo"), "definicao": meta.get("definicao"),
                        "digest": digest,
                    })
        return saida

    def candidatos_proximos(self, tokens: list[str]) -> list[dict[str, Any]]:
        linhas: list[dict[str, Any]] = []
        for slug, info in self._shapes.items():
            linhas.append({
                "chave": slug,
                "classe": "shape",
                "e_classe": True,
                "rotulo": info["rotulo"],
                "nomes_norm": [normalizar_termo(slug), normalizar_termo(info["rotulo"])],
                "texto_norm": normalizar_termo(info["definicao"]),
            })
        for extra in self._classes_extras:
            linhas.append({
                "chave": extra,
                "classe": "shape",
                "e_classe": True,
                "rotulo": extra,
                "nomes_norm": [normalizar_termo(extra)],
                "texto_norm": "",
            })
        toks_norm = [normalizar_termo(t) for t in tokens if len(normalizar_termo(t)) >= 2]
        for ch, meta in self._fichas.items():
            if meta["classe"] == "shape":
                continue
            nomes = [normalizar_termo(ch.split(":", 1)[-1])]
            if meta.get("rotulo"):
                nomes.append(normalizar_termo(str(meta["rotulo"])))
            texto = normalizar_termo(str(meta.get("definicao") or ""))
            if any(tk in nm or tk in texto for tk in toks_norm for nm in nomes):
                linhas.append({
                    "chave": ch,
                    "classe": meta["classe"],
                    "e_classe": False,
                    "rotulo": meta.get("rotulo"),
                    "nomes_norm": nomes,
                    "texto_norm": texto,
                })
        return linhas

    def consultar(self, sql: str, *parametros: Any) -> list[dict[str, Any]]:
        s = " ".join(sql.split())
        if "FROM casa_leitura.linhagem_das_classes ORDER BY classe" in s:
            todas = sorted([*self._shapes.keys(), *self._classes_extras])
            return [{"classe": c} for c in todas]
        if "FROM casa.shape WHERE slug = $1" in s:
            slug = str(parametros[0])
            meta = self._fichas.get(slug)
            if meta and meta["classe"] == "shape":
                return [{"uuid": meta["uuid"], "classe": slug}]
            return []
        if "WHERE f.chave_humana = $1" in s:
            ch = str(parametros[0])
            meta = self._fichas.get(ch)
            if meta is None:
                return []
            return [{
                "uuid": meta["uuid"],
                "chave": meta["chave"],
                "classe": meta["classe"],
                "classe_uuid": meta["classe_uuid"],
            }]
        if "SELECT jsonb_build_object(" in s:
            uid = str(parametros[0])
            for meta in self._fichas.values():
                if meta["uuid"] == uid:
                    corpo: dict[str, Any] = {
                        "chave": meta["chave"],
                        "classe": meta["classe"],
                        "criada_em": "2026-11-30T00:00:00+00:00",
                        "dados": {},
                        "declaracao": None,
                    }
                    if "'ligacoes'" in s:
                        corpo["ligacoes"] = meta["ligacoes"]
                    return [{"ficha": corpo}]
            return []
        if "FROM casa.golden" in s:
            return []
        return []


def _resolvedor_conceitos_fixo(termo: str) -> list[ConceitoDeclarado]:
    limpo = termo.strip()
    sem_pref = limpo[len("conceito:") :].strip() if limpo.lower().startswith("conceito:") else limpo
    norm = normalizar_termo(sem_pref)
    achados: list[ConceitoDeclarado] = []
    for c in (CONCEITO_CODIGO_DE_SAIDA, CONCEITO_SO_TESAURO):
        if norm in {normalizar_termo(c.slug), normalizar_termo(c.rotulo), *(normalizar_termo(a) for a in c.outros_rotulos)}:
            achados.append(c)
    return achados


def _validar_esquema_v1(registro: dict[str, Any]) -> None:
    arq = RAIZ / "lib" / "busca" / "retorno.schema.json"
    esquema = json.loads(arq.read_text(encoding="utf-8"))
    obrigatorias = set(esquema["required"])
    assert obrigatorias.issubset(registro.keys()), "faltam chaves obrigatórias no retorno"
    permitidas = set(esquema["properties"].keys())
    assert set(registro.keys()).issubset(permitidas), "chaves extras fora de retorno.schema.json"
    assert registro["versao"] == 1
    assert registro["modo"] in esquema["properties"]["modo"]["enum"]
    assert registro["desfecho"] in esquema["properties"]["desfecho"]["enum"]
    if registro["candidatos"] is not None:
        for c in registro["candidatos"]:
            assert set(c.keys()) == {"chave", "classe", "rotulo"}
    if registro["disponiveis"] is not None:
        assert set(registro["disponiveis"].keys()) == {"classes", "filtros"}
    if registro["proximo"] is not None:
        tipos_ok = set(esquema["properties"]["proximo"]["oneOf"][1]["items"]["properties"]["tipo"]["enum"])
        for p in registro["proximo"]:
            assert p["tipo"] in tipos_ok


def test_compatibilidade_aditiva_retorno_schema_contra_v1() -> None:
    atual = json.loads((RAIZ / "lib" / "busca" / "retorno.schema.json").read_text(encoding="utf-8"))
    v1 = json.loads((RAIZ / "testes" / "fixtures" / "retorno.schema.v1.json").read_text(encoding="utf-8"))
    assert set(v1["required"]).issubset(set(atual["required"]))
    assert set(v1["properties"]).issubset(set(atual["properties"]))
    enum_v1 = set(v1["properties"]["proximo"]["oneOf"][1]["items"]["properties"]["tipo"]["enum"])
    enum_atual = set(atual["properties"]["proximo"]["oneOf"][1]["items"]["properties"]["tipo"]["enum"])
    assert enum_v1.issubset(enum_atual)


# ============================================================ DT 1554
# DT 1658: os testes passam `release=tmp_path` para não varrer
# `/opt/platafirma/current/casa/referencias` no disco do host (o que estourava
# o teto de 1.000s por caso em `suite:sincronizacao`).

def test_dt1554_consultar_termo_da_casa_nao_despeja_170_classes_e_aponta_casa(tmp_path: Path) -> None:
    con = _ConexaoCasaFalsa()
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "tabela de saída", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        resolvedor_conceito=lambda _t: [],
        release=tmp_path,
    )
    assert rc == 0, err.getvalue()
    reg = json.loads(out.getvalue())
    _validar_esquema_v1(reg)
    assert reg["desfecho"] == "termo-nao-casou"
    assert reg["disponiveis"] is None
    assert reg["candidatos"] is not None
    assert 1 <= len(reg["candidatos"]) <= TETO_CANDIDATOS
    chaves = [c["chave"] for c in reg["candidatos"]]
    assert "desfecho" in chaves
    assert "dicionario:classe-de-saida" in chaves
    assert reg["proximo"][0] == {
        "tipo": "busca",
        "chamada": chamada_busca_na_casa("tabela de saída"),
    }
    assert "biblioteca" not in reg["proximo"][0]["chamada"]
    assert reg["proximo"][1] == {"tipo": "nome-candidato", "termo": "tabela de saída"}


def test_dt1554_consultar_literatura_limita_classes_e_aponta_biblioteca(tmp_path: Path) -> None:
    con = _ConexaoCasaFalsa()
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "teoria dos custos de transação", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        resolvedor_conceito=lambda _t: [],
        release=tmp_path,
    )
    assert rc == 0, err.getvalue()
    reg = json.loads(out.getvalue())
    _validar_esquema_v1(reg)
    assert reg["desfecho"] == "termo-nao-casou"
    assert reg["candidatos"] is None
    assert reg["disponiveis"] is not None
    assert len(reg["disponiveis"]["classes"]) <= TETO_CLASSES_DISPONIVEIS
    assert len(reg["disponiveis"]["classes"]) < 20
    assert reg["proximo"][0] == {
        "tipo": "busca",
        "chamada": chamada_busca_pelo_sentido("teoria dos custos de transação"),
    }


def test_dt1554_consultar_texto_nao_despeja_170_classes_e_ordena_typo(tmp_path: Path) -> None:
    con = _ConexaoCasaFalsa()
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "gabrito"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        resolvedor_conceito=lambda _t: [],
        release=tmp_path,
    )
    assert rc == 0, err.getvalue()
    texto = out.getvalue()
    assert "nome «gabrito» não casou · 0 fichas" in texto
    assert "candidato: gabarito (shape)" in texto
    assert "classe-extra-001" not in texto
    assert chamada_busca_na_casa("gabrito") in texto


def test_dt1554_ler_recusa_saida_1_com_proximos_e_proximo_da_casa_ou_biblioteca(tmp_path: Path) -> None:
    con = _ConexaoCasaFalsa()

    out_casa, err_casa = io.StringIO(), io.StringIO()
    rc_casa = BIN_BUSCA.main(
        ["ler", "tabela de saída", "--json"],
        saida=out_casa,
        erro=err_casa,
        abrir_retrato=lambda: con,
        resolvedor_conceito=lambda _t: [],
        release=tmp_path,
    )
    assert rc_casa == 1
    rec_casa = json.loads(err_casa.getvalue())
    assert rec_casa["codigo"] == "termo-nao-casou"
    assert "corrija e tente novamente" in rec_casa["cura"]
    assert "desfecho" in rec_casa["cura"]
    assert "classe-extra-001" not in rec_casa["cura"]
    assert rec_casa["proximo"] == chamada_busca_na_casa("tabela de saída")

    out_lit, err_lit = io.StringIO(), io.StringIO()
    rc_lit = BIN_BUSCA.main(
        ["ler", "teoria dos custos de transação", "--json"],
        saida=out_lit,
        erro=err_lit,
        abrir_retrato=lambda: con,
        resolvedor_conceito=lambda _t: [],
        release=tmp_path,
    )
    assert rc_lit == 1
    rec_lit = json.loads(err_lit.getvalue())
    assert rec_lit["codigo"] == "termo-nao-casou"
    assert "corrija e tente novamente" in rec_lit["cura"]
    assert rec_lit["proximo"] == chamada_busca_pelo_sentido("teoria dos custos de transação")
    assert len(rec_lit["cura"]) < 600


def test_dt1554_classe_desconhecida_ordena_por_proximidade(tmp_path: Path) -> None:
    con = _ConexaoCasaFalsa()
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "--classe", "gabrito"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        release=tmp_path,
    )
    assert rc == 2
    rec = json.loads(err.getvalue())["erro"]
    assert rec["codigo"] == "classe-desconhecida"
    assert "corrija e tente novamente" in rec["cura"]
    assert "classes mais próximas: gabarito" in rec["cura"]
    assert rec["proximo"] == "busca consultar --classe gabarito"


def test_dt1554_autorizacao_filtra_candidatos_proximos(tmp_path: Path) -> None:
    con = _ConexaoCasaFalsa()
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "tabela de saída", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        autorizador=lambda cls, _suj: cls not in {"desfecho", "dicionario"},
        resolvedor_conceito=lambda _t: [],
        release=tmp_path,
    )
    assert rc == 0, err.getvalue()
    reg = json.loads(out.getvalue())
    chaves = [c["chave"] for c in (reg["candidatos"] or ())]
    assert "desfecho" not in chaves
    assert "dicionario:classe-de-saida" not in chaves


def test_dt1554_rankear_classes_proximas_respeita_teto_e_ordem() -> None:
    classes = [f"classe-{i:03d}" for i in range(170)] + ["verbo", "interface-de-verbo", "gabarito"]
    top = rankear_classes_proximas("verboo", classes)
    assert len(top) == TETO_CLASSES_DISPONIVEIS
    assert top[0] == "verbo"


# ============================================================ DT 1555

@pytest.mark.parametrize("alvo", ["conceito:codigo-de-saida", "codigo-de-saida", "código de saída"])
def test_dt1555_ler_resolve_conceito_declarado_por_chave_ou_nome(alvo: str) -> None:
    con = _ConexaoCasaFalsa(incluir_ficha_conceito=True)
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["ler", alvo, "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        resolvedor_conceito=_resolvedor_conceitos_fixo,
    )
    assert rc == 0, err.getvalue()
    resp = json.loads(out.getvalue())
    assert resp["chave"] == "conceito:codigo-de-saida"
    assert resp["classe"] == "conceito"
    assert resp["versao"] == CONCEITO_CODIGO_DE_SAIDA.versao
    assert resp["cabecalho"].startswith("conceito:codigo-de-saida · versão f15074ed363e · inteiro")
    corpo = json.loads(resp["conteudo"])
    assert corpo["id"] == CONCEITO_CODIGO_DE_SAIDA.id
    assert corpo["slug"] == "codigo-de-saida"
    assert corpo["chave_casa"] == f"conceito:{CONCEITO_CODIGO_DE_SAIDA.id}"
    assert "interface-de-verbo" in corpo["ligacoes"]["saida"]["lastreia"]


@pytest.mark.parametrize("termo", ["código de saída", "codigo-de-saida", "conceito:codigo-de-saida"])
def test_dt1555_consultar_resolve_conceito_declarado_e_cumpre_esquema_v1(termo: str) -> None:
    con = _ConexaoCasaFalsa(incluir_ficha_conceito=True)
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", termo, "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        resolvedor_conceito=_resolvedor_conceitos_fixo,
    )
    assert rc == 0, err.getvalue()
    reg = json.loads(out.getvalue())
    _validar_esquema_v1(reg)
    assert reg["modo"] == "nome"
    assert reg["desfecho"] is None
    assert reg["total"] == 1
    assert reg["fichas"][0]["chave"] == "conceito:codigo-de-saida"
    assert reg["fichas"][0]["classe"] == "conceito"
    assert reg["fichas"][0]["rotulo"] == "Código de saída"
    assert reg["ficha"]["chave_casa"] == f"conceito:{CONCEITO_CODIGO_DE_SAIDA.id}"
    assert "interface-de-verbo" in reg["ficha"]["ligacoes"]["saida"]["lastreia"]


def test_dt1555_consultar_respeita_ligacoes_sem_e_conceito_sem_ficha_na_casa() -> None:
    con = _ConexaoCasaFalsa(incluir_ficha_conceito=False)
    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.main(
        ["consultar", "idempotência de consumo", "--ligacoes", "sem", "--json"],
        saida=out,
        erro=err,
        abrir_retrato=lambda: con,
        resolvedor_conceito=_resolvedor_conceitos_fixo,
    )
    assert rc == 0, err.getvalue()
    reg = json.loads(out.getvalue())
    _validar_esquema_v1(reg)
    assert reg["total"] == 1
    assert reg["fichas"][0]["chave"] == "conceito:idempotencia-de-consumo"
    assert "ligacoes" not in reg["ficha"]


def test_dt1555_autorizacao_negada_para_conceito_sai_4() -> None:
    con = _ConexaoCasaFalsa()
    for argv in (["ler", "conceito:codigo-de-saida", "--json"], ["consultar", "código de saída", "--json"]):
        out, err = io.StringIO(), io.StringIO()
        rc = BIN_BUSCA.main(
            argv,
            saida=out,
            erro=err,
            abrir_retrato=lambda: con,
            autorizador=lambda cls, _suj: cls != "conceito",
            resolvedor_conceito=_resolvedor_conceitos_fixo,
        )
        assert rc == 4, (argv, err.getvalue())
        assert "acesso-negado" in err.getvalue()


def test_dt1555_dependencia_acervo_indisponivel_em_chave_conceito_sai_3() -> None:
    con = _ConexaoCasaFalsa()

    def _fora_do_ar(_termo: str) -> list[ConceitoDeclarado]:
        raise ErroDependenciaConceito(3, "dependencia-indisponivel", "acervo fora do ar")

    for argv in (["ler", "conceito:codigo-de-saida", "--json"], ["consultar", "conceito:codigo-de-saida", "--json"]):
        out, err = io.StringIO(), io.StringIO()
        rc = BIN_BUSCA.main(
            argv,
            saida=out,
            erro=err,
            abrir_retrato=lambda: con,
            resolvedor_conceito=_fora_do_ar,
        )
        assert rc == 3, (argv, err.getvalue())
        assert "dependencia-indisponivel" in err.getvalue()


def test_dt1555_adaptador_subprocesso_acervo_casamento_estrito_e_falha_alta(tmp_path: Path) -> None:
    stub = tmp_path / "acervo"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        "if args[:3] == ['ler', 'biblioteca', 'conceito']:\n"
        "    alvo = args[3]\n"
        "    if alvo == 'codigo-de-saida':\n"
        "        print(json.dumps({\n"
        "            'id': 'd76a5ca9-9b69-4ccd-84af-cbe25a2ea9b2',\n"
        "            'slug': 'codigo-de-saida',\n"
        "            'rotulo': 'Código de saída',\n"
        "            'definicao': 'Inteiro padronizado.',\n"
        "            'versao': 'f15074ed363e',\n"
        "            'obras_vivas': 5,\n"
        "        }))\n"
        "        sys.exit(0)\n"
        "    if alvo == 'fora-do-ar':\n"
        "        sys.exit(3)\n"
        "    sys.exit(1)\n"
        "if args[:3] == ['listar', 'biblioteca', 'conceito']:\n"
        "    termo = args[args.index('--termo') + 1] if '--termo' in args else ''\n"
        "    if termo == 'codigo de saida':\n"
        "        print(json.dumps({'versao': '1', 'total': 0, 'itens': []}))\n"
        "        sys.exit(0)\n"
        "    print(json.dumps({'versao': '1', 'total': 2, 'itens': [\n"
        "        {'slug': 'codigo-de-saida', 'id': 'd76a5ca9-9b69-4ccd-84af-cbe25a2ea9b2', 'rotulo': 'Código de saída', 'outros_rotulos': ['exit code']},\n"
        "        {'slug': 'codigo-de-saida-estendido', 'id': '00000000-0000-0000-0000-000000000009', 'rotulo': 'Código de saída estendido', 'outros_rotulos': None},\n"
        "    ]}))\n"
        "    sys.exit(0)\n"
        "sys.exit(2)\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)

    c = ler_conceito("conceito:codigo-de-saida", bin_acervo=stub)
    assert c is not None
    assert c.slug == "codigo-de-saida"
    assert ler_conceito("conceito:inexistente", bin_acervo=stub) is None

    with pytest.raises(ErroDependenciaConceito) as exc_info:
        ler_conceito("conceito:fora-do-ar", bin_acervo=stub)
    assert exc_info.value.saida == 3

    achados = buscar_conceitos_por_nome("código de saída", bin_acervo=stub)
    assert [a.slug for a in achados] == ["codigo-de-saida"]
    sem_acento = buscar_conceitos_por_nome("codigo de saida", bin_acervo=stub)
    assert [a.slug for a in sem_acento] == ["codigo-de-saida"]
    variante = buscar_conceitos_por_nome("exit code", bin_acervo=stub)
    assert [a.slug for a in variante] == ["codigo-de-saida"]
    assert buscar_conceitos_por_nome("código de", bin_acervo=stub) == []
