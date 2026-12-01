"""ontologia — adaptador determinístico do verificador para a Olaria (card #4398)."""
from __future__ import annotations

import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from cliente_io.recusa import Recusa

from ..tipos import (
    CHAVE_GABARITO_ONTOLOGIA,
    SERVICO_OLARIA,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    ReguaCasada,
    VereditoItem,
)

_REGRA_ONTOLOGIA = "ato:verificar §Contra que régua e como ocorre o casamento?"
_REGRA_ALVO = "ato:verificar §Como o veredito se forma?"
_ANCORA_PARENTESES_RE = re.compile(r"\(([^()\s]+#[^()\s]+)\)\s*$")


def _importar_cliente_olaria() -> Any:
    bin_dir = str(Path(__file__).resolve().parents[3] / "bin")
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    from _olaria import cliente

    return cliente


def _extrair_ancora(erro: Mapping[str, Any]) -> str:
    """Devolve apenas a âncora `<arquivo>#<ancora>` da regra, nunca o texto da regra."""
    ancora = str(erro.get("ancora") or "").strip()
    if ancora:
        return ancora
    regra = str(erro.get("regra") or "").strip()
    match = _ANCORA_PARENTESES_RE.search(regra)
    if match:
        return match.group(1)
    return str(erro.get("codigo") or "").strip()


def _consultar_olaria(
    alvo: AlvoVerificado,
    ambiente: AmbienteVerificacao,
) -> tuple[int, Mapping[str, Any]]:
    if ambiente.executor_olaria is not None:
        try:
            bruto = ambiente.executor_olaria(alvo.chave, prazo_s=ambiente.prazo_s)
        except Recusa:
            raise
        except (OSError, TimeoutError) as exc:
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="olaria",
                recebido=alvo.chave,
                regra=_REGRA_ONTOLOGIA,
                cura=f"a Olaria não respondeu durante a conferência: {exc}",
            ) from exc
        if isinstance(bruto, tuple) and len(bruto) == 2:
            status, corpo = bruto
            return int(status), corpo if isinstance(corpo, Mapping) else {}
        status = int(getattr(bruto, "status", 503))
        corpo = getattr(bruto, "corpo", {})
        return status, corpo if isinstance(corpo, Mapping) else {}

    cliente = _importar_cliente_olaria()
    try:
        amb_olaria = cliente.Ambiente.do_ambiente()
        cli = cliente.Cliente(amb_olaria, prazo_s=ambiente.prazo_s)
        resp = cli.raciocinar(alvo.chave, origem="casa verificar")
    except (
        cliente.AmbienteIncompleto,
        cliente.SemConexao,
        cliente.SemResposta,
        cliente.PrazoAcabou,
        OSError,
        TimeoutError,
    ) as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="olaria",
            recebido=alvo.chave,
            regra=_REGRA_ONTOLOGIA,
            cura=f"a Olaria não respondeu durante a conferência: {exc}",
        ) from exc
    return int(resp.status), resp.corpo if isinstance(resp.corpo, Mapping) else {}


def executar_ontologia(
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    ambiente: AmbienteVerificacao,
) -> tuple[VereditoItem, ...]:
    """Aciona POST /raciocinar na Olaria em modo leitura sem gravar fornada e traduz o retorno."""
    if regua_casada.servico != SERVICO_OLARIA:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="servico",
            recebido=regua_casada.servico,
            regra=_REGRA_ONTOLOGIA,
            cura=f"o adaptador da ontologia atende apenas '{SERVICO_OLARIA}'",
        )
    if regua_casada.chaves != (CHAVE_GABARITO_ONTOLOGIA,):
        raise Recusa(
            5,
            "sem-motor-deterministico",
            onde="regua",
            recebido=", ".join(regua_casada.chaves),
            regra=_REGRA_ONTOLOGIA,
            cura=f"a Olaria confere apenas '{CHAVE_GABARITO_ONTOLOGIA}'",
        )

    quesito_str = ", ".join(regua_casada.chaves)
    versao_regua = "+".join(f"{r.chave}@{r.versao}" for r in regua_casada.reguas)
    itens: list[VereditoItem] = []

    for alvo in alvos:
        status, corpo = _consultar_olaria(alvo, ambiente)
        estado = str(corpo.get("estado") or "").strip()

        if status == 503 or status >= 500 or estado == "fora-do-ar":
            motivos = corpo.get("motivos")
            detalhe = "; ".join(str(m) for m in motivos) if isinstance(motivos, list) and motivos else f"HTTP {status}"
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="olaria",
                recebido=alvo.chave,
                regra=_REGRA_ONTOLOGIA,
                cura=f"a Olaria está fora do ar ou indisponível ({detalhe})",
            )

        if status not in (200, 422):
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="olaria",
                recebido=f"HTTP {status}",
                regra=_REGRA_ONTOLOGIA,
                cura=f"a Olaria devolveu resposta inesperada (HTTP {status})",
            )

        erros_brutos = corpo.get("erros")
        lista_erros = list(erros_brutos) if isinstance(erros_brutos, list) else []
        if status == 422 and any(
            isinstance(e, Mapping) and e.get("codigo") == "classe-inexistente" for e in lista_erros
        ):
            raise Recusa(
                1,
                "alvo-inexistente",
                onde="alvo",
                recebido=alvo.chave,
                regra=_REGRA_ALVO,
                cura=f"a classe '{alvo.chave}' não existe no fichário",
                proximo="busca listar shape",
            )

        versao_servico = str(corpo.get("versao") or "vigente").strip() or "vigente"

        if status == 200 and estado == "conforme" and not lista_erros:
            itens.append(
                VereditoItem(
                    alvo=alvo.chave,
                    resultado="sim",
                    constatacao="conforme",
                    apontamentos=(),
                    modo="enquadrou",
                    quesito=quesito_str,
                    motor=SERVICO_OLARIA,
                    versao_servico=versao_servico,
                    versao_regua=versao_regua,
                    contexto="gravado",
                    metodo="deterministico",
                    reutilizavel=True,
                )
            )
            continue

        apontamentos = tuple(
            Apontamento(
                item=str(err.get("codigo") or "divergencia"),
                alvo=alvo.chave,
                lugar=str(err.get("onde") or alvo.chave),
                exigencia=_extrair_ancora(err),
                severidade="bloqueante",
                cura=str(err.get("cura") or ""),
            )
            for err in lista_erros
            if isinstance(err, Mapping)
        )
        itens.append(
            VereditoItem(
                alvo=alvo.chave,
                resultado="nao",
                constatacao="divergente",
                apontamentos=apontamentos,
                modo="enquadrou",
                quesito=quesito_str,
                motor=SERVICO_OLARIA,
                versao_servico=versao_servico,
                versao_regua=versao_regua,
                contexto="gravado",
                metodo="deterministico",
                reutilizavel=True,
            )
        )

    return tuple(itens)
