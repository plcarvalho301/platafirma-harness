# componente: componente:busca-api
"""Provas de contrato dos DTs 1574, 1576 e 1578 em `platafirma-harness`."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parents[1]
LIB = RAIZ / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from cliente_io import leitor as cliente_leitor  # noqa: E402
from seg_fichas import main as seg_fichas_main  # noqa: E402

_UUID7 = "01a222dd-6b2f-7fd9-967b-1a1f8495ad41"


def _carregar_modulo(nome: str, caminho: Path) -> Any:
    loader = importlib.machinery.SourceFileLoader(nome, str(caminho))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


BIN_BUSCA = _carregar_modulo("bin_busca_dts_1574_1576_1578", RAIZ / "bin" / "busca")


# ==================================================================== DT 1578
def test_dt1578_busca_listar_aceita_cursor_assinado_por_outro_processo() -> None:
    segredo_daemon = b"segredo-exclusivo-do-daemon-leitor!"
    qhash = cliente_leitor.calcular_query_hash("busca", "tipo-de-ligacao", (), None)
    cursor_daemon = cliente_leitor.assinar_cursor(
        cliente_leitor.CursorDecodificado(
            versao_token="v1",
            sujeito="busca",
            verbo="busca",
            classe="tipo-de-ligacao",
            query_hash=qhash,
            versao_retrato=_UUID7,
            ultima_ordem=0,
            ultima_chave="traz",
        ),
        segredo=segredo_daemon,
    )

    recebido_no_cliente: list[str | None] = []

    class _ClienteFalso:
        def listar(
            self,
            ctx: Any,
            classe: str,
            *,
            filtros: Any = (),
            termo: Any = None,
            limite: int = 100,
            cursor: str | None = None,
        ) -> dict[str, Any]:
            del filtros, termo, limite
            recebido_no_cliente.append(cursor)
            assert cursor is not None
            validado = cliente_leitor.validar_cursor(
                cursor,
                sujeito=ctx.sujeito,
                verbo=ctx.verbo,
                classe=classe,
                query_hash=qhash,
                segredo=segredo_daemon,
            )
            if isinstance(validado, cliente_leitor.Recusa):
                return {"ok": False, "exit_code": validado.saida, "recusa": validado.campos()}
            return {
                "ok": True,
                "exit_code": 0,
                "resultado": {
                    "cabecalho": f"tipo-de-ligacao · versão {_UUID7} · 101-108 de 108",
                    "classe": classe,
                    "versao": _UUID7,
                    "total": 108,
                    "itens": [{"chave": "usa", "rotulo": ""}],
                    "parcial": False,
                    "avisos": [],
                    "mudou": None,
                    "proximo": None,
                    "cursor": None,
                },
            }

    out, err = io.StringIO(), io.StringIO()
    rc = BIN_BUSCA.ato_listar(
        ["tipo-de-ligacao", "--cursor", cursor_daemon],
        saida=out,
        erro=err,
        env={"PF_SUJEITO": "busca"},
        cliente_leitor=_ClienteFalso(),
    )
    assert rc == 0, err.getvalue()
    assert recebido_no_cliente == [cursor_daemon]
    assert "101-108 de 108" in out.getvalue()
    assert "usa" in out.getvalue()

    out_bad, err_bad = io.StringIO(), io.StringIO()
    rc_bad = BIN_BUSCA.ato_listar(
        ["tipo-de-ligacao", "--cursor", cursor_daemon + "adulterado"],
        saida=out_bad,
        erro=err_bad,
        env={"PF_SUJEITO": "busca"},
        cliente_leitor=_ClienteFalso(),
    )
    assert rc_bad == 2
    assert json.loads(err_bad.getvalue())["codigo"] == "continuacao-ilegivel"


# ==================================================================== DT 1576
def test_dt1576_seg_segredo_fichas_e_ficha_leem_fichario_sem_valor() -> None:
    class _RetratoFalso:
        def __enter__(self) -> _RetratoFalso:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def consultar(self, sql: str, *params: Any) -> list[dict[str, Any]]:
            if "f.chave_humana = $1" in sql:
                if params == ("segredo:core:cloudflared-credencial-do-tunel",):
                    return [
                        {
                            "versao": _UUID7,
                            "corpo": {
                                "chave": "segredo:core:cloudflared-credencial-do-tunel",
                                "classe": "segredo",
                                "dados": {"estado": ["vigente"], "valor": ["NUNCA-VAZAR"]},
                                "ligacoes": {"saida": {"pertence-a": ["stack:core"]}, "chegada": {}},
                                "referencia": None,
                                "golden": {"tipo": "servido", "endereco": "instancia/segredos/core/TUNNEL_TOKEN"},
                            },
                        }
                    ]
                return []
            return [
                {
                    "chave": "segredo:core:cloudflared-credencial-do-tunel",
                    "rotulo": "",
                    "versao": _UUID7,
                }
            ]

    out_l, err_l = io.StringIO(), io.StringIO()
    rc_l = seg_fichas_main(["fichas"], saida=out_l, erro=err_l, abrir_retrato=_RetratoFalso)
    assert rc_l == 0, err_l.getvalue()
    assert "segredo · versão" in out_l.getvalue()
    assert "segredo:core:cloudflared-credencial-do-tunel" in out_l.getvalue()

    out_f, err_f = io.StringIO(), io.StringIO()
    rc_f = seg_fichas_main(
        ["ficha", "core:cloudflared-credencial-do-tunel", "--json"],
        saida=out_f,
        erro=err_f,
        abrir_retrato=_RetratoFalso,
    )
    assert rc_f == 0, err_f.getvalue()
    doc = json.loads(out_f.getvalue())
    assert doc["chave"] == "segredo:core:cloudflared-credencial-do-tunel"
    assert doc["ficha"]["ligacoes"]["saida"]["pertence-a"] == ["stack:core"]
    assert "valor" not in doc["ficha"]["dados"]
    assert "NUNCA-VAZAR" not in out_f.getvalue()

    out_404, err_404 = io.StringIO(), io.StringIO()
    rc_404 = seg_fichas_main(
        ["ficha", "core:inexistente"],
        saida=out_404,
        erro=err_404,
        abrir_retrato=_RetratoFalso,
    )
    assert rc_404 == 1
    rec = json.loads(err_404.getvalue())
    assert rec["codigo"] == "chave-inexistente"
    assert rec["proximo"] == "seg segredo fichas"


# ==================================================================== DT 1574
def test_dt1574_preparar_ensaiar_recompor_preserva_versao_e_chave(tmp_path: Path) -> None:
    bin_dir = str(RAIZ / "bin")
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    import _olaria.__main__ as olaria_main

    arq = tmp_path / "chapeu.yaml"
    arq.write_text(
        f"classe: chapeu\nfichas:\n- chave: chapeu:acervo\n  versao: {_UUID7}\n",
        encoding="utf-8",
    )
    argv, _stdin_bytes = olaria_main._preparar_ensaiar_escritor(
        ["recompor", "chapeu", _UUID7, str(arq)],
        ["recompor", "chapeu", _UUID7],
        [str(arq)],
        verbo="casa",
    )
    assert argv == ["ensaiar", "recompor", "chapeu", "chapeu:acervo", _UUID7]
