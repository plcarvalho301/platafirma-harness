#!/usr/bin/env python3
# _acesso-desligar — motor dos sub-atos `desligar` e `orfaos` do verbo `acesso`.
# capacidade: acesso
# dono: seguranca
#
# Sem camada de autorizacao, quem tem conta ativa no provedor de login entra pela porta com
# alcance total. Desligar um sujeito e desabilitar a conta dele no realm, e orfao e quem atuou pela
# porta com conta que o realm ja nao tem habilitada. Nenhum dos dois le lista de sujeitos
# nem regra de acesso.
import json
import os
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

HARNESS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HARNESS / "lib"))
import oplog  # o unico que le o bruto da porta
from raizes import release

SEG = Path(os.environ.get("PF_BIN", HARNESS / "bin")) / "seg"
if not SEG.exists():
    SEG = release() / "harness" / "bin" / "seg"
# Trilha de auditoria da porta: onde mora e como se le e do lib/oplog; aqui so para o teste apontar.
LOG_OPS = oplog.diretorio()
REALM = "platafirma"


def kcadm(*args: str) -> tuple[int, str]:
    """kcadm por `seg keycloak`. Credencial nao configurada NAO vira medida — vira
    'nao medido', que e diferente de 'nada encontrado'."""
    try:
        r = subprocess.run([str(SEG), "keycloak", "--", *args],
                           capture_output=True, text=True, timeout=60)
        saida = (r.stdout or r.stderr).strip()
        if r.returncode != 0 and any(x in saida.lower() for x in ["session has expired", "login again", "token expired", "unauthorized"]):
            subprocess.run([str(SEG), "keycloak", "entrar"], capture_output=True, timeout=30)
            r = subprocess.run([str(SEG), "keycloak", "--", *args],
                               capture_output=True, text=True, timeout=60)
            saida = (r.stdout or r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, f"{type(e).__name__}: {e}"
    return r.returncode, saida


def contas_do_realm() -> list[dict] | None:
    """Contas do realm com id, username e enabled; None quando o realm nao responde."""
    rc, saida = kcadm("get", "users", "-r", REALM, "--fields", "id,username,enabled")
    if rc != 0:
        return None
    try:
        contas = json.loads(saida)
    except ValueError:
        return None
    return contas if isinstance(contas, list) else None


# --------------------------------------------------------------------------- órfãos
_REPROVADO_SEM_REALM = ("\nREPROVADO: realm NAO medido — resultado INCOMPLETO, nao vale como "
                        "'sem orfaos'. exit 5 (medicao incompleta), distinto de 0/1.")


def _indexar_contas(contas: list[dict]) -> dict[str, dict]:
    """Conta do realm por id e por username, em caixa baixa."""
    por_chave: dict[str, dict] = {}
    for c in contas:
        for chave in (c.get("id"), c.get("username")):
            if chave:
                por_chave[str(chave).lower()] = c
    return por_chave


def _vistos_na_porta(leitura: oplog.Leitura) -> dict[str, list]:
    """Quem atuou pela porta, com o rastro: primeiro e ultimo registro, quantas vezes e por onde.

    Achado sem evidencia obriga quem o recebe a garimpar o log de novo.
    """
    vistos: dict[str, list] = {}
    for d in leitura:
        if not d.get("sujeito"):
            continue
        ts = str(d.get("ts") or "?")
        v = vistos.setdefault(str(d["sujeito"]).lower(), [ts, ts, 0, None])
        v[1] = ts
        v[2] += 1
        if v[3] is None:
            v[3] = ", ".join(f"{c}={d[c]}" for c in ("via", "azp", "username", "usuario", "tool", "path")
                             if d.get(c) not in (None, "-", ""))
    return vistos


def _classificar(vistos: dict[str, list], por_chave: dict[str, dict], n_dias: int) -> tuple[list, list]:
    """Separa quem atuou com conta desabilitada (achado) de quem o realm ja nao tem (nota)."""
    achados: list[tuple[str, str]] = []
    notas: list[tuple[str, str]] = []
    for quem in sorted(set(vistos) - {"-", "desconhecido"}):
        primeiro, ultimo, n, amostra = vistos[quem]
        rastro = f"{n} evento(s), de {primeiro[:16]} a {ultimo[:16]}; {amostra or 'sem campo de origem'}"
        conta = por_chave.get(quem)
        if conta is None:
            # Identidade que o realm ja nao tem e rastro de quem foi desligado, e sai da
            # janela sozinho.
            notas.append(("identidade ja removida",
                          f"{quem} nao existe mais no realm; so rastro no log ({rastro})"))
        elif not conta.get("enabled", True):
            achados.append(("conta desabilitada atuou",
                            f"{quem} atuou nos ultimos {n_dias} dia(s) com a conta desabilitada no realm ({rastro})"))
    return achados, notas


def cmd_orfaos(argv: list[str]) -> int:
    contas = None if "--sem-realm" in argv else contas_do_realm()
    if contas is None:
        motivo = "--sem-realm" if "--sem-realm" in argv else "kcadm nao listou as contas nesta sessao"
        print(f"realm: NAO MEDIDO — {motivo}")
        print(_REPROVADO_SEM_REALM)
        return 5

    janela = max(1, int(os.environ.get("ACESSO_DIAS", 7)))
    hoje = date.today()
    leitura = oplog.ler(hoje - timedelta(days=janela - 1), hoje, diretorio_=LOG_OPS)
    n_dias = sum(1 for dia in leitura.dias.values() if dia.estado == "presente")
    achados, notas = _classificar(_vistos_na_porta(leitura), _indexar_contas(contas), n_dias)

    if achados:
        largura = max(len(c) for c, _ in achados)
        for classe, texto in achados:
            print(f"{classe.ljust(largura)}  {texto}")
        print(f"\n{len(achados)} achado(s) — cada um e ato pendente, nao aviso")
    for classe, texto in notas:
        print(f"nota: {classe}  {texto}")
    if not achados:
        print("nenhum residuo: quem atuou pela porta tem conta habilitada no realm")
        return 0
    return 1


# --------------------------------------------------------------------------- desligar
def cmd_desligar(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-"):
        print("uso: acesso desligar <sujeito> [--executar]", file=sys.stderr)
        return 2
    nome, executar = argv[0], "--executar" in argv
    contas = contas_do_realm()
    if contas is None:
        print("acesso: realm NAO medido — kcadm nao listou as contas nesta sessao", file=sys.stderr)
        return 3
    alvo = next((c for c in contas
                 if nome.lower() in {str(c.get("id") or "").lower(), str(c.get("username") or "").lower()}),
                None)
    if alvo is None:
        print(f"acesso: {nome} nao e conta do realm {REALM}", file=sys.stderr)
        return 1
    uname, cid = str(alvo.get("username") or ""), str(alvo.get("id") or "")
    habilitada = alvo.get("enabled", True)

    print(f"desligamento de {uname or cid} ({cid[:8]})")
    print(f"  {'realm'.ljust(14)} " + ("desabilitar a conta" if habilitada else "NADA A FAZER — conta ja desabilitada"))
    if not executar:
        print("\nplano medido, nada executado. Repita com --executar.")
        return 0
    if not habilitada:
        print(f"\n{datetime.now(UTC):%Y-%m-%d %H:%M} UTC — {uname or cid} ja estava desabilitada")
        return 0

    rc, saida = kcadm("update", f"users/{cid}", "-r", REALM, "-s", "enabled=false")
    print(f"  realm          conta {uname or cid} desabilitada" if rc == 0
          else f"  realm          FALHOU: {saida[:160]}")
    print(f"\n{datetime.now(UTC):%Y-%m-%d %H:%M} UTC — desligamento de {uname or cid}")
    if rc != 0:
        print(f"  PENDENTE  realm: {saida[:120]}")
        return 1
    print("  Falta o ato do dono: conta de SO e custodia de segredo fora do host.")
    return 0


if __name__ == "__main__":
    sub = sys.argv[1] if len(sys.argv) > 1 else ""
    if sub == "orfaos":
        sys.exit(cmd_orfaos(sys.argv[2:]))
    if sub == "desligar":
        sys.exit(cmd_desligar(sys.argv[2:]))
    print("uso: acesso {orfaos|desligar <sujeito> [--executar]}  (corpo em bin/_acesso/desligar.py)", file=sys.stderr)
    sys.exit(2)
