#!/opt/platafirma/current/venv/harness/bin/python
# recusas-de-conta-nova — leva ao balde achado, um item por dia, quem o Keycloak recusou por não ter cadastro.
# capacidade: acesso
# dono: seguranca
#
# Chamado pela unit recusas-de-conta-nova, nunca direto. O realm recusa, no primeiro login, a conta sem
# cadastro (fluxo «primeiro login de cadastrado», platafirma-core@deploy/identidade/provisiona-realm.sh) e
# guarda o evento por 90 dias. Aqui só se conta: o e-mail não é lido do Keycloak nem vai ao balde, que guarda
# para sempre (politica:0005).
#
# Olha os últimos dias fechados e registra o que ainda não está no balde: o dia em que o Keycloak ou a fila
# não responderam entra na rodada seguinte, e o dia já registrado não entra de novo.
#
# ambiente: PF_BIN[=bin/ da própria árvore]
# depende: seg keycloak · fila listar balde · fila enviar balde
# saída: 0 feito (inclui nenhum dia com recusa) · 3 o Keycloak ou a fila não respondeu
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Sequence
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

FUSO = ZoneInfo("America/Sao_Paulo")
DIAS_OLHADOS = 7
# O tipo que o Keycloak grava quando a conta do provedor externo não casa com nenhum cadastro.
TIPO_DO_EVENTO = "IDENTITY_PROVIDER_FIRST_LOGIN_ERROR"
ERRO_SEM_CADASTRO = "user_not_found"
TETO_DE_EVENTOS = 1000
TETO_DE_HORARIOS = 20
PRAZO_S = 90
TETO_DO_MOTIVO = 300
ESPERADO = (
    "O dono diz se conhece quem tentou. Conhecido que deve entrar ganha cadastro no Keycloak; "
    "desconhecido fica recusado, e o item se encerra."
)


class SemResposta(RuntimeError):
    """O Keycloak ou a fila não respondeu, ou respondeu fora do formato."""


def chamar(verbo: str, args: Sequence[str]) -> str:
    """Saída do verbo da casa; levanta `SemResposta` com a causa quando ele não sai zero."""
    raiz = Path(os.environ.get("PF_BIN") or Path(__file__).resolve().parents[1])
    try:
        feito = subprocess.run(
            [str(raiz / verbo), *args], capture_output=True, text=True, timeout=PRAZO_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SemResposta(f"{verbo} não respondeu: {exc}") from exc
    if feito.returncode != 0:
        motivo = " ".join((feito.stderr or feito.stdout).split())[:TETO_DO_MOTIVO]
        raise SemResposta(f"{verbo} saiu {feito.returncode}: {motivo}")
    return feito.stdout


def ler_recusas(inicio: datetime, fim: datetime) -> list[datetime]:
    """Momentos das recusas por falta de cadastro em [inicio, fim), do mais antigo ao mais novo."""
    saida = chamar(
        "seg",
        [
            "keycloak", "--", "get", "events", "-r", "platafirma",
            "-q", f"type={TIPO_DO_EVENTO}",
            "-q", f"dateFrom={int(inicio.timestamp() * 1000)}",
            "-q", f"dateTo={int(fim.timestamp() * 1000) - 1}",
            "-q", f"max={TETO_DE_EVENTOS}",
            "--fields", "time,error",
        ],
    )  # fmt: skip
    try:
        momentos = [
            datetime.fromtimestamp(evento["time"] / 1000, FUSO)
            for evento in json.loads(saida)
            if evento.get("error") == ERRO_SEM_CADASTRO
        ]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SemResposta("a lista de eventos do Keycloak veio fora do formato") from exc
    return sorted(momentos)


def ler_lugares_registrados() -> list[str]:
    """Campo `onde` de todo achado da stack core, aberto ou encerrado."""
    saida = chamar("fila", ["listar", "balde", "achado", "--situacao", "todas", "--filtro", "stack=core", "--json"])
    try:
        return [str(item["onde"]) for item in json.loads(saida)["itens"]]
    except (ValueError, KeyError, TypeError) as exc:
        raise SemResposta("a listagem do balde veio fora do formato") from exc


def registrar_dia(lugar: str, recusas: Sequence[datetime]) -> str:
    """Admite no balde o item do dia e devolve a chave dele."""
    dia = recusas[0]
    quantas = f"{len(recusas)} ou mais" if len(recusas) >= TETO_DE_EVENTOS else str(len(recusas))
    vezes = "vez" if len(recusas) == 1 else "vezes"
    horarios = ", ".join(m.strftime("%H:%M") for m in recusas[:TETO_DE_HORARIOS])
    sobra = len(recusas) - TETO_DE_HORARIOS
    resto = f" e mais {sobra}" if sobra > 0 else ""
    texto = (
        f"Conta do Google sem cadastro tentou entrar na casa {quantas} {vezes} em {dia:%d/%m/%Y}, "
        f"e o Keycloak recusou. Horários: {horarios}{resto}."
    )
    return chamar(
        "fila",
        [
            "enviar", "balde", "achado",
            f"--texto={texto}",
            f"--medido-em={dia:%Y-%m-%d}",
            f"--onde={lugar}",
            f"--esperado={ESPERADO}",
            "--dado=raio=platafirma-core@deploy/identidade/provisiona-realm.sh",
            "--dado=stack=core",
            "--dado=gravidade=baixa",
            "--dado=controle=controle-de-seguranca:autenticacao",
            "--dado=capacidade=capacidade:acesso",
            "--dado=produto=produto:core",
            "--dado=conserto=ficha-ou-documento",
        ],
    ).strip()  # fmt: skip


def main() -> int:
    """Percorre os dias olhados, do mais antigo ao de ontem, e registra os que faltam no balde."""
    hoje = datetime.now(FUSO).date()
    registrados: list[str] | None = None
    try:
        for atras in range(DIAS_OLHADOS, 0, -1):
            dia = hoje - timedelta(days=atras)
            inicio = datetime.combine(dia, time.min, FUSO)
            fim = datetime.combine(dia + timedelta(days=1), time.min, FUSO)
            recusas = ler_recusas(inicio, fim)
            if not recusas:
                continue
            if registrados is None:
                registrados = ler_lugares_registrados()
            lugar = f"eventos do Keycloak, realm platafirma, {TIPO_DO_EVENTO} de {dia:%Y-%m-%d}"
            if lugar in registrados:
                continue
            print(f"{dia}: {len(recusas)} recusa(s) · {registrar_dia(lugar, recusas)}")
    except SemResposta as exc:
        print(f"recusas-de-conta-nova: {exc}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
