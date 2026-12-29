"""Executor de produção de host: agenda, units, ambiente, ingress e rotina (story #4762).

Todas as verificações deste módulo são estritamente somente-leitura, devolvem
`VereditoItem` para emissão sob saída 0 pelo agregador e nunca abrem incidente.
Falha de dependência levanta `ErroVerificacaoParcial` (saída 5, `parte-nao-olhada`).
"""
from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import units
from cliente_io.recusa import Recusa

from ..emissao import resolver_versao_servico_real
from ..sondas_host import derivar_ambiente_systemd
from ..tipos import (
    AlvoColhido,
    AmbienteVerificacao,
    Apontamento,
    ErroVerificacaoParcial,
    NaoJulgado,
    PedidoVerificacao,
    QuesitoResolvido,
    ReguaCasada,
    ReguaFicha,
    ResultadoJulgamento,
    VereditoItem,
)

_REGRA_HOST = "ato:verificar §Como o veredito se forma?"
_PRAZO_SCRIPT_S = 60.0
_LIMITE_LINHAS_DIFF = 40
_RE_TUNNEL = re.compile(r"^tunnel:\s*[0-9a-f-]{36}\s*$")
_RE_INGRESS = re.compile(r"^ingress:\s*$")
_RE_HTTP_STATUS = re.compile(r"^\s*-\s+service:\s+http_status:[0-9]+")


@dataclass(frozen=True, slots=True)
class _AlvoScript:
    script: Path
    frase_conforme: str
    cura_divergente: str


def _release_raiz() -> Path:
    return Path(os.environ.get("PLATAFIRMA_RELEASE") or "/opt/platafirma/current")


def _instancia_raiz() -> Path:
    return Path(os.environ.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa")


def _falha_parcial(
    chave: str,
    lugar: str,
    motivo: str,
    motor: str,
    cura: str,
    parciais: Sequence[VereditoItem] = (),
) -> ErroVerificacaoParcial:
    item = VereditoItem(
        alvo=chave,
        resultado="nao-sei",
        constatacao="inconclusivo",
        apontamentos=(
            Apontamento(
                item="H0",
                alvo=chave,
                lugar=lugar,
                exigencia=motivo,
                severidade="bloqueante",
                cura=cura,
            ),
        ),
        motor=motor,
        versao_servico=resolver_versao_servico_real(),
    )
    return ErroVerificacaoParcial(
        Recusa(
            5,
            "parte-nao-olhada",
            onde=lugar,
            recebido=chave,
            regra=_REGRA_HOST,
            cura=f"{motivo}; {cura}",
        ),
        (*parciais, item),
    )


def _veredito_divergente(
    chave: str,
    motor: str,
    apontamento: Apontamento,
    servido: dict[str, Any],
    contexto: str = "",
) -> VereditoItem:
    return VereditoItem(
        alvo=chave,
        resultado="nao",
        constatacao="divergente",
        apontamentos=(apontamento,),
        motor=motor,
        versao_servico=resolver_versao_servico_real(),
        contexto=contexto,
        servido=servido,
    )


def _executar_script_check(
    chave: str,
    alvo: _AlvoScript,
    motor: str,
    prazo_s: float,
    parciais: Sequence[VereditoItem] = (),
) -> VereditoItem:
    script = alvo.script
    if not script.is_file() or not os.access(script, os.X_OK):
        raise _falha_parcial(
            chave,
            str(script),
            f"script de conferência ausente ou sem execução: {script}",
            motor,
            "confira a release promovida no host e repita a verificação",
            parciais=parciais,
        )
    try:
        proc = subprocess.run(
            [str(script), "--check"],
            capture_output=True,
            text=True,
            timeout=max(0.5, min(prazo_s, _PRAZO_SCRIPT_S)),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _falha_parcial(
            chave,
            str(script),
            f"erro ao executar {script} --check: {exc}",
            motor,
            "confira o ambiente do host e repita a verificação",
            parciais=parciais,
        ) from exc

    saida = (proc.stdout or "").strip()
    erro = (proc.stderr or "").strip()
    if proc.returncode == 0:
        return VereditoItem(
            alvo=chave,
            resultado="sim",
            constatacao="conforme",
            apontamentos=(),
            motor=motor,
            versao_servico=resolver_versao_servico_real(),
            contexto=saida or alvo.frase_conforme,
            servido={"script": str(script), "saida": saida or alvo.frase_conforme},
        )
    if proc.returncode == 1:
        detalhe = saida or erro or f"{script.name} --check apontou divergência"
        return _veredito_divergente(
            chave,
            motor,
            Apontamento(
                item="H1",
                alvo=chave,
                lugar=str(script),
                exigencia=detalhe,
                severidade="bloqueante",
                cura=alvo.cura_divergente,
            ),
            {"script": str(script), "saida": detalhe},
            contexto=detalhe,
        )
    detalhe = erro or saida or f"saída inesperada {proc.returncode}"
    raise _falha_parcial(
        chave,
        str(script),
        f"{script.name} --check retornou saída {proc.returncode}: {detalhe}",
        motor,
        "confira as dependências do script no host e repita a verificação",
        parciais=parciais,
    )


_RESULTADOS_TIMER_OK = frozenset({"", "success"})


def _inspecionar_rotinas_timers(
    prazo_s: float,
) -> tuple[int, list[dict[str, str]], str | None]:
    """Verifica se algum serviço disparado por timer do systemd --user falhou."""
    env_sd = derivar_ambiente_systemd()
    timeout_s = max(0.5, min(prazo_s, _PRAZO_SCRIPT_S))
    try:
        proc = subprocess.run(
            [
                "systemctl",
                "--user",
                "list-units",
                "--type=timer",
                "--all",
                "--no-pager",
                "--no-legend",
                "--plain",
                "--output=json",
            ],
            capture_output=True,
            text=True,
            env=env_sd,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 0, [], f"erro ao listar timers do systemd --user: {exc}"
    if proc.returncode != 0:
        detalhe = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip().splitlines()[0]
        return 0, [], f"systemctl --user list-units falhou: {detalhe}"
    try:
        bruto = json.loads(proc.stdout or "[]")
    except ValueError as exc:
        return 0, [], f"saída JSON inválida ao listar timers: {exc}"
    if not isinstance(bruto, list):
        return 0, [], "saída inesperada ao listar timers do systemd --user"

    timers = [str(u["unit"]) for u in bruto if isinstance(u, Mapping) and u.get("unit")]
    falhas: list[dict[str, str]] = []
    for timer in sorted(timers):
        dt, e1 = units.systemctl_show(timer, ["Unit", "ActiveState"])
        if e1 or dt is None:
            return len(timers), falhas, f"systemctl show falhou em {timer}: {e1}"
        svc = (dt.get("Unit") or "").strip()
        if not svc:
            continue
        ds, e2 = units.systemctl_show(svc, ["ActiveState", "SubState", "Result", "FragmentPath"])
        if e2 or ds is None:
            return len(timers), falhas, f"systemctl show falhou em {svc}: {e2}"
        active = (ds.get("ActiveState") or "").strip()
        result = (ds.get("Result") or "").strip()
        if active == "failed" or result not in _RESULTADOS_TIMER_OK:
            falhas.append(
                {
                    "timer": timer,
                    "unidade": svc,
                    "active_state": active or "desconhecido",
                    "result": result or "desconhecido",
                    "fragment_path": (ds.get("FragmentPath") or "").strip(),
                }
            )
    return len(timers), falhas, None


def _verificar_agenda(
    chave: str,
    motor: str,
    prazo_s: float,
    parciais: Sequence[VereditoItem] = (),
) -> VereditoItem:
    script = Path(
        os.environ.get("INFRA_CRONTAB_SCRIPT")
        or (_release_raiz() / "core" / "deploy" / "instala-crontab.sh")
    )
    item_cron = _executar_script_check(
        chave,
        _AlvoScript(script, "crontab conforme o declarado", "converja o crontab com `ops subir instancia agenda`"),
        motor,
        prazo_s,
        parciais=parciais,
    )
    total_timers, falhas, erro_timers = _inspecionar_rotinas_timers(prazo_s)
    if erro_timers:
        raise _falha_parcial(
            chave,
            "systemd-user",
            erro_timers,
            motor,
            "verifique o systemd --user desta conta e repita `ops verificar agenda`",
            parciais=parciais,
        )

    servido = dict(item_cron.servido or {})
    servido["timers_verificados"] = total_timers
    servido["rotinas_em_falha"] = falhas

    apontamentos = list(item_cron.apontamentos)
    for falha in falhas:
        unidade = falha["unidade"]
        alvo_log = unidade.removesuffix(".service")
        apontamentos.append(
            Apontamento(
                item="H1",
                alvo=chave,
                lugar=falha["fragment_path"] or unidade,
                exigencia=(
                    f"{unidade} (timer {falha['timer']}) em falha: "
                    f"active={falha['active_state']}, result={falha['result']}"
                ),
                severidade="bloqueante",
                cura=f"inspecione o log com `ops ler telemetria {alvo_log}` e corrija a unidade",
            )
        )

    if apontamentos:
        resumo_falhas = "; ".join(ap.exigencia for ap in apontamentos)
        return VereditoItem(
            alvo=chave,
            resultado="nao",
            constatacao="divergente",
            apontamentos=tuple(apontamentos),
            motor=motor,
            versao_servico=resolver_versao_servico_real(),
            contexto=resumo_falhas,
            servido=servido,
        )
    return VereditoItem(
        alvo=chave,
        resultado="sim",
        constatacao="conforme",
        apontamentos=(),
        motor=motor,
        versao_servico=resolver_versao_servico_real(),
        contexto=f"{item_cron.contexto}; {total_timers} rotina(s) de timer sem falha",
        servido=servido,
    )


def _ler_units_fora_do_instalador(script: Path) -> dict[str, str]:
    manifesto = script.parent / "units-da-instancia.json"
    try:
        dados = json.loads(manifesto.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    fora = dados.get("_fora_deste_instalador")
    if not isinstance(fora, Mapping):
        return {}
    return {str(k): str(v) for k, v in fora.items()}


def _verificar_units(
    chave: str,
    motor: str,
    prazo_s: float,
    parciais: Sequence[VereditoItem] = (),
) -> VereditoItem:
    script = Path(
        os.environ.get("INFRA_UNITS_SCRIPT")
        or (_release_raiz() / "core" / "deploy" / "instala-units.sh")
    )
    item = _executar_script_check(
        chave,
        _AlvoScript(script, "units conforme o declarado", "converja as units com `ops subir instancia units`"),
        motor,
        prazo_s,
        parciais=parciais,
    )
    fora = _ler_units_fora_do_instalador(script)
    if not fora:
        return item
    servido = dict(item.servido or {})
    servido["fora_deste_instalador"] = fora
    nota = (
        "unidades fora deste instalador (conferidas nas respectivas stacks, "
        "como `ops verificar instancia stack:porta`): " + "; ".join(sorted(fora))
    )
    contexto = f"{item.contexto}\n{nota}" if item.contexto else nota
    return VereditoItem(
        alvo=item.alvo,
        resultado=item.resultado,
        constatacao=item.constatacao,
        apontamentos=item.apontamentos,
        motor=item.motor,
        versao_servico=item.versao_servico,
        contexto=contexto,
        servido=servido,
    )


def _verificar_ambiente(
    chave: str,
    motor: str,
    prazo_s: float,
    parciais: Sequence[VereditoItem] = (),
) -> VereditoItem:
    script = Path(
        os.environ.get("INFRA_AMBIENTE_SCRIPT")
        or (_release_raiz() / "harness" / "deploy-harness" / "instalar")
    )
    return _executar_script_check(
        chave,
        _AlvoScript(
            script,
            "ambiente conforme o declarado",
            "promova o harness com `ops promover arvore-da-release release:harness:<sha>`",
        ),
        motor,
        prazo_s,
        parciais=parciais,
    )


def _validar_estrutura_ingress(texto: str) -> str | None:
    linhas = texto.splitlines()
    tem_tunnel = any(_RE_TUNNEL.match(ln) for ln in linhas)
    tem_ingress = any(_RE_INGRESS.match(ln) for ln in linhas)
    nao_vazias = [ln for ln in linhas if ln.strip() and not ln.lstrip().startswith("#")]
    ultima = nao_vazias[-1] if nao_vazias else ""
    if not tem_tunnel or not tem_ingress or not _RE_HTTP_STATUS.match(ultima):
        return (
            "ingress versionado inválido: precisa de `tunnel:`, `ingress:` e regra final "
            "`- service: http_status:<n>`"
        )
    return None


def _verificar_ingress(
    chave: str,
    motor: str,
    parciais: Sequence[VereditoItem] = (),
) -> VereditoItem:
    fonte = Path(
        os.environ.get("INFRA_INGRESS_FONTE")
        or (_release_raiz() / "core" / "deploy" / "cloudflared-config.yml")
    )
    copia = Path(
        os.environ.get("INFRA_INGRESS_COPIA")
        or (_instancia_raiz() / "deploy" / "core" / "cloudflared.yml")
    )
    try:
        txt_fonte = fonte.read_text(encoding="utf-8")
    except OSError as exc:
        raise _falha_parcial(
            chave,
            str(fonte),
            f"ingress versionado ilegível em {fonte}: {exc}",
            motor,
            "confira a release promovida de platafirma-core e repita",
            parciais=parciais,
        ) from exc

    erro_estrut = _validar_estrutura_ingress(txt_fonte)
    if erro_estrut:
        return _veredito_divergente(
            chave,
            motor,
            Apontamento(
                item="H2",
                alvo=chave,
                lugar=str(fonte),
                exigencia=erro_estrut,
                severidade="bloqueante",
                cura="corrija cloudflared-config.yml em platafirma-core e promova nova release",
            ),
            {"fonte": str(fonte), "copia": str(copia), "existe_copia": copia.exists()},
        )

    if not copia.exists():
        return _veredito_divergente(
            chave,
            motor,
            Apontamento(
                item="H2",
                alvo=chave,
                lugar=str(copia),
                exigencia=f"cópia da instância ausente em {copia}",
                severidade="bloqueante",
                cura="converja o ingress com `ops trocar instancia configuracao:ingress`",
            ),
            {"fonte": str(fonte), "copia": str(copia), "existe_copia": False},
        )

    try:
        txt_copia = copia.read_text(encoding="utf-8")
    except OSError as exc:
        raise _falha_parcial(
            chave,
            str(copia),
            f"cópia da instância ilegível em {copia}: {exc}",
            motor,
            "confira as permissões de deploy/core/cloudflared.yml e repita",
            parciais=parciais,
        ) from exc

    if txt_copia == txt_fonte:
        return VereditoItem(
            alvo=chave,
            resultado="sim",
            constatacao="conforme",
            apontamentos=(),
            motor=motor,
            versao_servico=resolver_versao_servico_real(),
            contexto=f"versionado={fonte} igual a instancia={copia}",
            servido={"fonte": str(fonte), "copia": str(copia), "igual": True},
        )

    diff_linhas = list(
        difflib.unified_diff(
            txt_copia.splitlines(),
            txt_fonte.splitlines(),
            fromfile=f"instancia:{copia}",
            tofile=f"versionado:{fonte}",
            lineterm="",
        )
    )
    resumo = "\n".join(diff_linhas[:_LIMITE_LINHAS_DIFF])
    return _veredito_divergente(
        chave,
        motor,
        Apontamento(
            item="H2",
            alvo=chave,
            lugar=str(copia),
            exigencia=f"ingress da instância diverge do versionado:\n{resumo}",
            severidade="bloqueante",
            cura="converja com `ops trocar instancia configuracao:ingress`",
        ),
        {"fonte": str(fonte), "copia": str(copia), "igual": False},
    )


def _carregar_rotina_cli() -> Any:
    bin_dir = str(Path(__file__).resolve().parents[3] / "bin")
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    from _ops import rotina_cli

    return rotina_cli


def _verificar_rotina(
    chave: str,
    motor: str,
    parciais: Sequence[VereditoItem] = (),
) -> VereditoItem:
    try:
        mod = _carregar_rotina_cli()
        achados, informativas, n_fichas = mod.inspecionar_caidas()
    except (OSError, RuntimeError, ValueError, ImportError, Recusa) as exc:
        msg = getattr(exc, "msg", str(exc))
        raise _falha_parcial(
            chave,
            "rotina",
            f"não foi possível inspecionar rotinas no host: {msg}",
            motor,
            "confira systemctl --user e a API do acervo e repita",
            parciais=parciais,
        ) from exc

    if not achados:
        resumo = f"{n_fichas} ficha(s) ativa(s), nenhuma unit caída ou sem declarante"
        return VereditoItem(
            alvo=chave,
            resultado="sim",
            constatacao="conforme",
            apontamentos=(),
            motor=motor,
            versao_servico=resolver_versao_servico_real(),
            contexto="\n".join(informativas) if informativas else resumo,
            servido={"fichas_ativas": n_fichas, "achados": 0, "informativas": informativas},
        )

    apontamentos = tuple(
        Apontamento(
            item="H3",
            alvo=chave,
            lugar=titulo,
            exigencia=f"{titulo} — {motivo}",
            severidade="bloqueante",
            cura=f"cadeira {cadeira}: inspecione com `ops ler telemetria` e `ops listar fichario rotina`",
        )
        for titulo, (cadeira, motivo) in sorted(achados.items())
    )
    return VereditoItem(
        alvo=chave,
        resultado="nao",
        constatacao="divergente",
        apontamentos=apontamentos,
        motor=motor,
        versao_servico=resolver_versao_servico_real(),
        contexto="\n".join(informativas) if informativas else "",
        servido={"fichas_ativas": n_fichas, "achados": len(achados), "informativas": informativas},
    )


def executar_verificacao_host(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    regua_casada: ReguaCasada,
    ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Executa uma das cinco verificações somente-leitura de host (agenda, units, ambiente, ingress, rotina)."""
    motor = regua_casada.servico
    limite_mono = time.monotonic() + max(0.5, float(ambiente.prazo_s))
    itens: list[VereditoItem] = []
    for chave in pedido.alvos:
        restante = limite_mono - time.monotonic()
        if restante <= 0.0:
            raise _falha_parcial(
                chave,
                "host",
                "prazo monotônico esgotado na verificação de host",
                motor,
                "repita a verificação com prazo suficiente",
                parciais=itens,
            )
        if classe_alvo == "agenda":
            itens.append(_verificar_agenda(chave, motor, restante, parciais=itens))
        elif classe_alvo == "units":
            itens.append(_verificar_units(chave, motor, restante, parciais=itens))
        elif classe_alvo == "ambiente":
            itens.append(_verificar_ambiente(chave, motor, restante, parciais=itens))
        elif classe_alvo == "ingress":
            itens.append(_verificar_ingress(chave, motor, parciais=itens))
        elif classe_alvo == "rotina":
            itens.append(_verificar_rotina(chave, motor, parciais=itens))
        else:
            raise Recusa(
                2,
                "regua-incompativel",
                onde="alvo",
                recebido=chave,
                regra=_REGRA_HOST,
                cura=f"classe de host desconhecida: '{classe_alvo}'",
            )
    return itens


class JulgadorProducaoHost:
    """Adaptador `JulgadorProtocol` para verificações somente-leitura de host."""

    def __init__(self, ambiente: AmbienteVerificacao) -> None:
        self._ambiente = ambiente

    def julgar(self, quesito: QuesitoResolvido, alvo: AlvoColhido) -> ResultadoJulgamento:
        regua = ReguaFicha(
            chave=quesito.chave,
            forma=quesito.forma,
            sobre=quesito.trata_de,
            contra_o_que=quesito.contra_o_que,
            garantido_por=quesito.apoia_se_em,
            versao=quesito.versao,
            itens=quesito.itens,
        )
        rc = ReguaCasada(
            forma=quesito.forma,
            servico=quesito.apoia_se_em,
            reguas=(regua,),
            contra_o_que=quesito.contra_o_que,
        )
        pedido = PedidoVerificacao(alvos=(alvo.chave_canonica,), reguas=(quesito.chave,))
        itens = executar_verificacao_host(pedido, alvo.classe, rc, self._ambiente)
        primeiro = itens[0]
        abst = tuple(primeiro.nao_julgados) or ("inconclusivo",) if primeiro.resultado == "nao-sei" else ()
        return ResultadoJulgamento(
            servico=primeiro.motor or quesito.apoia_se_em,
            versao_servico=resolver_versao_servico_real(primeiro.versao_servico),
            apontamentos=primeiro.apontamentos,
            nao_julgados=tuple(NaoJulgado(item=nj) for nj in primeiro.nao_julgados),
            abstencoes_bloqueantes=abst,
            modo="enquadrou",
            metodo="deterministico",
        )
