# componente: componente:verificador
# verifica: ato:verificar
"""Suíte do executor de produção do verificador (story #4397)."""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

HARNESS_ROOT = Path(__file__).resolve().parents[1]
for _pasta in (HARNESS_ROOT / "lib", HARNESS_ROOT / "bin"):
    if str(_pasta) not in sys.path:
        sys.path.insert(0, str(_pasta))

import verificador
from cliente_io.recusa import Recusa
from verificador import (
    VERSAO_CONTRATO,
    AmbienteVerificacao,
    VistaVerificar,
    executar,
)
from verificador.tipos import REGUA_DECLARADO, SERVICO_OPS

_SHA_LEITOR = "639fb7267e159dff31759b3da23e9412d0b769df"
_DIGEST_OLARIA = "sha256:e44ec04754b90000000000000000000000000000000000000000000000000001"
_DIGEST_BUSCA_DECL = "sha256:4a42dd0408730000000000000000000000000000000000000000000000000010"
_DIGEST_BUSCA_OUTRO = "sha256:deadbeef99990000000000000000000000000000000000000000000000000099"


class _AdaptadorServidoDuble:
    """Dublê contratual de `AdaptadorMorada` para a morada `servido`."""

    def __init__(
        self,
        *,
        retrato_host: dict[str, Any],
        unidades: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._retrato_host = retrato_host
        self._unidades = dict(unidades or {})
        self.chamadas: list[tuple[str, str]] = []

    def ler_objeto(self, alvo: Any, seletor: Any, prazo_ms: int) -> Any:
        del seletor, prazo_ms
        self.chamadas.append((alvo.classe, alvo.chave_canonica))
        if alvo.classe == "host":
            payload = self._retrato_host
        elif alvo.classe in ("unidade", "unit"):
            nome = alvo.endereco or alvo.chave_canonica.removeprefix("unidade:")
            if nome not in self._unidades:
                err = Exception("alvo-inexistente")
                err.recusa = Recusa(1, "alvo-inexistente", onde="morada:servido", recebido=nome)  # type: ignore[attr-defined]
                raise err
            payload = self._unidades[nome]
        else:
            err = Exception("alvo-inexistente")
            err.recusa = Recusa(1, "alvo-inexistente", onde="morada:servido", recebido=alvo.chave_canonica)  # type: ignore[attr-defined]
            raise err
        dados = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return SimpleNamespace(alvo=alvo, versao="0123456789abcdef", dados=dados)


def _vista_ops() -> VistaVerificar:
    return VistaVerificar(
        verbos_aceitam=frozenset({"ops"}),
        alcance_por_verbo={"ops": frozenset({"servico", "stack", "release", "componente", "repositorio"})},
    )


def _fichario_producao_base() -> dict[str, dict[str, dict[str, Any]]]:
    return {
        "stack": {
            "stack:leitor-escritor": {
                "chave": "stack:leitor-escritor",
                "classe": "stack",
                "dados": {"forma": ["host"], "familia-de-release": ["platafirma-leitor-escritor"]},
                "ligacoes": {
                    "chegada": {"faz-parte-de": ["servico:leitor-escritor:leitor"]},
                    "saida": {},
                },
            },
            "stack:olaria": {
                "chave": "stack:olaria",
                "classe": "stack",
                "dados": {
                    "forma": ["conteiner"],
                    "compose": ["/srv/rel/current/conhecimento/olaria/docker-compose.yml"],
                    "familia-de-release": ["platafirma-conhecimento"],
                },
                "ligacoes": {"chegada": {}, "saida": {}},
            },
            "stack:busca": {
                "chave": "stack:busca",
                "classe": "stack",
                "dados": {
                    "forma": ["conteiner"],
                    "compose": ["/srv/rel/current/motor/busca/docker-compose.yml"],
                    "familia-de-release": ["platafirma-motor"],
                },
                "ligacoes": {"chegada": {"faz-parte-de": ["servico:busca:motor-busca"]}, "saida": {}},
            },
        },
        "servico": {
            "servico:leitor-escritor:leitor": {
                "chave": "servico:leitor-escritor:leitor",
                "classe": "servico",
                "dados": {
                    "unidade": ["leitor.service"],
                    "soquete": ["/run/platafirma/leitor/leitor.sock"],
                },
                "ligacoes": {"chegada": {}, "saida": {"faz-parte-de": ["stack:leitor-escritor"]}},
            },
            "olaria:olaria": {
                "chave": "olaria:olaria",
                "classe": "servico",
                "dados": {},
                "ligacoes": {"chegada": {}, "saida": {}},
            },
            "servico:busca:motor-busca": {
                "chave": "servico:busca:motor-busca",
                "classe": "servico",
                "dados": {"conteiner": ["motor-busca"]},
                "ligacoes": {"chegada": {}, "saida": {"faz-parte-de": ["stack:busca"]}},
            },
        },
        "imagem": {
            "imagem:platafirma-busca-4a42dd040873": {
                "chave": "imagem:platafirma-busca-4a42dd040873",
                "classe": "imagem",
                "dados": {"digest": [_DIGEST_BUSCA_DECL]},
                "ligacoes": {"chegada": {}, "saida": {}},
            },
        },
        "release": {
            "release:busca:bd9420c": {
                "chave": "release:busca:bd9420c",
                "classe": "release",
                "dados": {},
                "ligacoes": {
                    "chegada": {},
                    "saida": {
                        "release-de": ["stack:busca"],
                        "mapeia": ["imagem:platafirma-busca-4a42dd040873"],
                    },
                },
            },
        },
    }


def _topologia_base() -> list[dict[str, Any]]:
    return [
        {"slug": "olaria", "compose": "/srv/rel/current/conhecimento/olaria/docker-compose.yml"},
        {"slug": "busca", "compose": "/srv/rel/current/motor/busca/docker-compose.yml"},
    ]


def _rodar(argv: list[str], ambiente: AmbienteVerificacao) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    rc = executar("ops", argv, ambiente=ambiente, stdout=out, stderr=err)
    return rc, out.getvalue(), err.getvalue()


def test_producao_servico_e_stack_conforme() -> None:
    adaptador = _AdaptadorServidoDuble(
        retrato_host={
            "conteineres": [
                {
                    "nome": "olaria",
                    "projeto": "olaria",
                    "servico_compose": "olaria",
                    "config_files": "/srv/rel/current/conhecimento/olaria/docker-compose.yml",
                    "estado": "running",
                    "ativo": True,
                    "saude": "healthy",
                    "digest": _DIGEST_OLARIA,
                    "imagem": "platafirma-olaria:latest",
                }
            ],
            "units_usuario": [],
            "releases": {
                "platafirma-leitor-escritor": {"familia": "platafirma-leitor-escritor", "sha": _SHA_LEITOR}
            },
        },
        unidades={
            "leitor.service": {
                "unidade": "leitor.service",
                "escopo": "system",
                "ativo": True,
                "active_state": "active",
                "sub_state": "running",
                "saude_soquete": {"ok": True, "sha": _SHA_LEITOR},
                "sha_servido": _SHA_LEITOR,
            }
        },
    )
    amb = AmbienteVerificacao(
        vista=_vista_ops(),
        adaptador_servido=adaptador,
        fichario_producao=_fichario_producao_base(),
        topologia=_topologia_base(),
    )

    rc_svc, out_svc, err_svc = _rodar(
        ["instancia", "servico:leitor-escritor:leitor", "--regua", "declarado", "--json"],
        amb,
    )
    assert rc_svc == 0
    assert err_svc == ""
    d_svc = json.loads(out_svc)
    assert d_svc["versao_contrato"] == VERSAO_CONTRATO
    assert d_svc["veredito"]["resultado"] == "sim"
    assert d_svc["veredito"]["constatacao"] == "conforme"
    assert d_svc["veredito"]["quesito"] == REGUA_DECLARADO
    assert d_svc["veredito"]["motor"] == SERVICO_OPS

    rc_st, out_st, err_st = _rodar(
        ["instancia", "stack:olaria", "--regua", "declarado", "--json"],
        amb,
    )
    assert rc_st == 0
    assert err_st == ""
    d_st = json.loads(out_st)
    assert d_st["veredito"]["resultado"] == "sim"
    assert d_st["veredito"]["constatacao"] == "conforme"
    assert all(ap["severidade"] == "aviso" for ap in d_st["apontamentos"])


def test_producao_banco_fora_le_servido_e_devolve_nao_sei(monkeypatch: pytest.MonkeyPatch) -> None:
    class _RetratoFora:
        def __init__(self, *, prazo: float = 60.0) -> None:
            del prazo

        def __enter__(self) -> _RetratoFora:
            raise Recusa(
                3,
                "banco-indisponivel",
                onde="leitor",
                recebido="casa-db",
                regra="casa-db",
                cura="casa-db fora do ar",
            )

        def __exit__(self, *_exc: object) -> None:
            return None

    monkeypatch.setattr(verificador, "Retrato", _RetratoFora)
    adaptador = _AdaptadorServidoDuble(
        retrato_host={
            "conteineres": [
                {
                    "nome": "olaria",
                    "projeto": "olaria",
                    "servico_compose": "olaria",
                    "estado": "running",
                    "ativo": True,
                    "digest": _DIGEST_OLARIA,
                }
            ],
            "units_usuario": [],
            "releases": {},
        }
    )
    amb = AmbienteVerificacao(
        vista=_vista_ops(),
        adaptador_servido=adaptador,
        topologia=_topologia_base(),
    )

    rc, out, err = _rodar(
        ["instancia", "stack:olaria", "--regua", "declarado", "--json"],
        amb,
    )
    assert rc == 5
    recusa = json.loads(err.strip().splitlines()[-1])
    assert recusa["codigo"] == "parte-nao-olhada"
    parcial = json.loads(out)
    assert parcial["versao_contrato"] == VERSAO_CONTRATO
    assert "veredito" not in parcial
    assert len(parcial["itens"]) == 1
    item = parcial["itens"][0]
    assert item["alvo"] == "stack:olaria"
    assert item["resultado"] == "nao-sei"
    assert item["constatacao"] == "inconclusivo"
    assert item["servido"]["conteineres"][0]["nome"] == "olaria"


def test_producao_sem_ficha_devolve_divergente() -> None:
    adaptador = _AdaptadorServidoDuble(
        retrato_host={
            "conteineres": [
                {
                    "nome": "olaria",
                    "projeto": "olaria",
                    "servico_compose": "olaria",
                    "config_files": "/srv/rel/current/conhecimento/olaria/docker-compose.yml",
                    "estado": "running",
                    "ativo": True,
                    "digest": _DIGEST_OLARIA,
                },
                {
                    "nome": "olaria-intruso",
                    "projeto": "olaria",
                    "servico_compose": "intruso",
                    "config_files": "/srv/rel/current/conhecimento/olaria/docker-compose.yml",
                    "estado": "running",
                    "ativo": True,
                    "digest": _DIGEST_OLARIA,
                },
            ],
            "units_usuario": [],
            "releases": {},
        }
    )
    amb = AmbienteVerificacao(
        vista=_vista_ops(),
        adaptador_servido=adaptador,
        fichario_producao=_fichario_producao_base(),
        topologia=_topologia_base(),
    )

    rc, out, err = _rodar(
        ["instancia", "stack:olaria", "--regua", "declarado", "--json"],
        amb,
    )
    assert rc == 0
    assert err == ""
    dados = json.loads(out)
    assert dados["veredito"]["resultado"] == "nao"
    assert dados["veredito"]["constatacao"] == "divergente"
    assert any(
        ap["severidade"] == "bloqueante" and "achado sem ficha" in ap["exigencia"]
        for ap in dados["apontamentos"]
    )


def test_producao_digest_divergente_devolve_divergente() -> None:
    adaptador = _AdaptadorServidoDuble(
        retrato_host={
            "conteineres": [
                {
                    "nome": "motor-busca",
                    "projeto": "busca",
                    "servico_compose": "motor-busca",
                    "config_files": "/srv/rel/current/motor/busca/docker-compose.yml",
                    "estado": "running",
                    "ativo": True,
                    "saude": "healthy",
                    "digest": _DIGEST_BUSCA_OUTRO,
                }
            ],
            "units_usuario": [],
            "releases": {"platafirma-motor": {"familia": "platafirma-motor", "sha": "bd9420c00000"}},
        }
    )
    amb = AmbienteVerificacao(
        vista=_vista_ops(),
        adaptador_servido=adaptador,
        fichario_producao=_fichario_producao_base(),
        topologia=_topologia_base(),
    )

    rc, out, err = _rodar(
        ["instancia", "release:busca:bd9420c", "--regua", "declarado", "--json"],
        amb,
    )
    assert rc == 0
    assert err == ""
    dados = json.loads(out)
    assert dados["veredito"]["resultado"] == "nao"
    assert dados["veredito"]["constatacao"] == "divergente"
    ap_digest = [
        ap
        for ap in dados["apontamentos"]
        if ap["severidade"] == "bloqueante" and "digest divergente" in ap["exigencia"]
    ]
    assert len(ap_digest) == 1
    assert _DIGEST_BUSCA_OUTRO in ap_digest[0]["exigencia"]
    assert "4a42dd040873" in ap_digest[0]["exigencia"]
