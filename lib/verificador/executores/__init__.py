"""executores — adaptadores determinísticos por família de régua (card #4454, #4941)."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ..tipos import Apontamento


def traduzir_apontamentos(itens: Iterable[Any]) -> tuple[Apontamento, ...]:
    """Converte apontamentos de serviço para o registro imutável da fronteira do verificador."""
    return tuple(
        Apontamento(
            item=a.item,
            alvo=a.alvo,
            lugar=a.lugar,
            exigencia=a.exigencia,
            severidade=a.severidade,
            cura=a.cura,
            bloco=getattr(a, "bloco", "") or "",
        )
        for a in itens
    )


from .bateria import JulgadorBateria  # noqa: E402
from .gabarito import JulgadorGabarito, executar_gabarito  # noqa: E402
from .motor_frases import (  # noqa: E402
    MotorFrasesSemResposta,
    TransporteMotorFrases,
    executar_laudo_motor_frases,
    formatar_laudo_json,
    formatar_laudo_texto,
)
from .ontologia import JulgadorOntologia, executar_ontologia  # noqa: E402
from .producao import JulgadorProducao, executar_producao  # noqa: E402
from .producao_acervo import JulgadorProducaoAcervo, executar_producao_acervo  # noqa: E402
from .producao_host import JulgadorProducaoHost, executar_verificacao_host  # noqa: E402
from .producao_seguranca import (  # noqa: E402
    JulgadorProducaoSeguranca,
    executar_verificacao_seguranca,
)
from .teste import (  # noqa: E402
    JulgadorTeste,
    executar_promocao_suite,
    executar_suite_repositorio,
    executar_teste,
)
from .visual import JulgadorVisual, executar_visual  # noqa: E402

__all__ = [
    "JulgadorBateria",
    "JulgadorGabarito",
    "JulgadorOntologia",
    "JulgadorProducao",
    "JulgadorProducaoAcervo",
    "JulgadorProducaoHost",
    "JulgadorProducaoSeguranca",
    "JulgadorTeste",
    "JulgadorVisual",
    "MotorFrasesSemResposta",
    "TransporteMotorFrases",
    "executar_gabarito",
    "executar_laudo_motor_frases",
    "executar_ontologia",
    "executar_producao",
    "executar_producao_acervo",
    "executar_promocao_suite",
    "executar_suite_repositorio",
    "executar_teste",
    "executar_verificacao_host",
    "executar_verificacao_seguranca",
    "executar_visual",
    "formatar_laudo_json",
    "formatar_laudo_texto",
    "traduzir_apontamentos",
]
