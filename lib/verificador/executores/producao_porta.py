"""Verificação em produção da stack `porta` e de todas as suas unidades declaradas (DT 2256).

Descobre as unidades da stack diretamente nos instaladores da release (`deploy/setup-ops.sh` e
`deploy/setup-ops-healthcheck.sh`, via `--mostra-units`), confronta cada arquivo instalado e seu
estado no systemd (usuário ou sistema) e valida o token do túnel (em root) e os arquivos de
configuração declarados da porta.
"""
from __future__ import annotations

import os
import shlex
import stat
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..sondas_host import SondasHost
from ..tipos import VereditoItem
from .producao_operacao import item_veredito

_TIMEOUT_PORTA_VALIDADOR_S = 15
_TIMEOUT_SETUP_MOSTRA_S = 15
_CABECALHO_UNIT = "### "
_RESULTADOS_ONESHOT_OK = frozenset({"", "success"})


@dataclass(frozen=True, slots=True)
class _UnidadeDeclarada:
    nome: str
    caminho: Path
    linhas: tuple[str, ...]
    instalador: Path

    @property
    def eh_sistema(self) -> bool:
        return str(self.caminho).startswith("/etc/systemd/system/")

    @property
    def eh_oneshot(self) -> bool:
        return any(ln.strip() == "Type=oneshot" for ln in self.linhas)


def _resolver_arvore_porta(prod: Path) -> Path:
    env_dir = (os.environ.get("PF_PORTA_DIR") or os.environ.get("PF_CORE_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    cand_porta = prod / "current" / "porta"
    return cand_porta if (cand_porta / "porta").is_dir() else prod / "current" / "core"


def _extrair_execstart_uvicorn(linhas: Sequence[str]) -> tuple[bool, str] | None:
    for raw in linhas:
        limpa = raw.strip()
        if not limpa or limpa.startswith(("#", ";")) or not limpa.startswith("ExecStart="):
            continue
        val = limpa.split("=", 1)[1].strip()
        if "uvicorn" not in val:
            continue
        tokens = shlex.split(val)
        eh_factory = "--factory" in tokens
        alvo = next((t for t in tokens[1:] if ":" in t and not t.startswith("-")), None)
        if alvo:
            return eh_factory, alvo
    return None


def _parsear_blocos_units(texto: str, instalador: Path) -> list[_UnidadeDeclarada]:
    blocos: list[_UnidadeDeclarada] = []
    caminho_atual: Path | None = None
    linhas_atuais: list[str] = []
    for raw in texto.splitlines():
        if raw.startswith(_CABECALHO_UNIT):
            if caminho_atual is not None:
                blocos.append(
                    _UnidadeDeclarada(
                        nome=caminho_atual.name,
                        caminho=caminho_atual,
                        linhas=tuple(linhas_atuais),
                        instalador=instalador,
                    )
                )
            caminho_atual = Path(raw.removeprefix(_CABECALHO_UNIT).strip())
            linhas_atuais = []
        elif caminho_atual is not None:
            linhas_atuais.append(raw)
    if caminho_atual is not None:
        blocos.append(
            _UnidadeDeclarada(
                nome=caminho_atual.name,
                caminho=caminho_atual,
                linhas=tuple(linhas_atuais),
                instalador=instalador,
            )
        )
    return blocos


def _descobrir_unidades_porta(
    arvore: Path, motor: str
) -> tuple[list[_UnidadeDeclarada], list[VereditoItem], bool]:
    setup_principal = arvore / "deploy" / "setup-porta.sh"
    if not setup_principal.is_file():
        setup_principal = arvore / "deploy" / "setup-ops.sh"
    setup_saude = arvore / "deploy" / "setup-ops-healthcheck.sh"

    env_setup = dict(os.environ)
    env_setup.setdefault("PLATAFIRMA_CONTA_HOME", str(Path.home()))
    unidades: list[_UnidadeDeclarada] = []
    erros: list[VereditoItem] = []
    nao_olhado = False
    for script, alvo_erro in (
        (setup_principal, "servico:porta:instalador-principal"),
        (setup_saude, "servico:porta:instalador-saude"),
    ):
        if not script.is_file():
            nao_olhado = True
            ap = ("PR0", str(script), f"instalador da porta ausente na release: {script}", "verifique a release")
            erros.append(item_veredito(alvo_erro, "nao-sei", motor, apontamento=ap))
            continue
        try:
            proc = subprocess.run(
                ["bash", str(script), "--mostra-units"],
                capture_output=True,
                text=True,
                env=env_setup,
                timeout=_TIMEOUT_SETUP_MOSTRA_S,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            nao_olhado = True
            ap = ("PR0", str(script), f"falha ao ler unidades de {script.name}: {exc}", "verifique a release")
            erros.append(item_veredito(alvo_erro, "nao-sei", motor, apontamento=ap))
            continue
        if proc.returncode != 0:
            detalhe = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip().splitlines()[0]
            nao_olhado = True
            ap = ("PR0", str(script), f"{script.name} --mostra-units falhou: {detalhe}", "verifique o instalador")
            erros.append(item_veredito(alvo_erro, "nao-sei", motor, apontamento=ap))
            continue
        achadas = _parsear_blocos_units(proc.stdout, script)
        if not achadas:
            nao_olhado = True
            ap = ("PR0", str(script), f"nenhuma unidade encontrada em {script.name} --mostra-units", "verifique o instalador")
            erros.append(item_veredito(alvo_erro, "nao-sei", motor, apontamento=ap))
            continue
        unidades.extend(achadas)
    return unidades, erros, nao_olhado


def _checar_arquivo_unidade(
    uni: _UnidadeDeclarada,
) -> tuple[tuple[str, str, str, str] | None, bool]:
    try:
        inst_linhas = uni.caminho.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return (
            "PR1",
            str(uni.caminho),
            f"unit ausente: {uni.caminho}",
            f"converja com {uni.instalador}",
        ), False
    except OSError as exc:
        return (
            "PR0",
            str(uni.caminho),
            f"não consegui ler {uni.caminho}: {exc}",
            "verifique permissões de leitura",
        ), True

    if uni.nome.endswith(".service") and not uni.eh_sistema:
        tem_env = any(
            ln.strip().startswith("EnvironmentFile=") and ln.strip() != "EnvironmentFile="
            for ln in inst_linhas
            if ln.strip() and not ln.strip().startswith(("#", ";"))
        )
        if tem_env:
            return (
                "PR7",
                str(uni.caminho),
                f"{uni.nome} declara EnvironmentFile (4406.r2)",
                f"remova EnvironmentFile e converja com {uni.instalador}",
            ), False

    decl_ex = _extrair_execstart_uvicorn(uni.linhas)
    if decl_ex is not None:
        inst_ex = _extrair_execstart_uvicorn(inst_linhas)
        if not inst_ex:
            return (
                "PR4",
                str(uni.caminho),
                f"ExecStart uvicorn ausente em {uni.caminho}",
                f"converja com {uni.instalador}",
            ), False
        if inst_ex != decl_ex:
            fmt_i = f"--factory {inst_ex[1]}" if inst_ex[0] else inst_ex[1]
            fmt_d = f"--factory {decl_ex[1]}" if decl_ex[0] else decl_ex[1]
            return (
                "PR4",
                str(uni.caminho),
                f"{uni.nome} chama '{fmt_i}', {uni.instalador.name} declara '{fmt_d}'",
                f"converja com {uni.instalador}",
            ), False
    return None, False


def _avaliar_estado_systemd(
    uni: _UnidadeDeclarada, info: Mapping[str, Any] | None
) -> tuple[str, str, str, str] | None:
    if info is None:
        return (
            "PR1",
            str(uni.caminho),
            f"{uni.nome} não encontrada no systemd",
            f"converja e suba com {uni.instalador}",
        )
    load = str(info.get("load_state") or "")
    active = str(info.get("active_state") or "")
    sub = str(info.get("sub_state") or "")
    result = str(info.get("result") or "")
    if load != "loaded":
        return (
            "PR1",
            str(uni.caminho),
            f"{uni.nome} com LoadState={load or 'desconhecido'}",
            f"recarregue o systemd e converja com {uni.instalador}",
        )
    if uni.eh_oneshot:
        if active == "failed" or result not in _RESULTADOS_ONESHOT_OK:
            return (
                "PR1",
                str(uni.caminho),
                f"{uni.nome} em falha (active={active}, result={result or 'desconhecido'})",
                f"inspecione com ops ler telemetria {uni.nome.removesuffix('.service')}",
            )
        return None
    if active != "active":
        return (
            "PR1",
            str(uni.caminho),
            f"{uni.nome} inativa no systemd (active={active or 'desconhecido'}, sub={sub or '?'})",
            f"suba ou reinicie {uni.nome}",
        )
    return None


def _verificar_uma_unidade(
    uni: _UnidadeDeclarada,
    inspecionar_fn: Any,
    prazo_ms: int,
    motor: str,
) -> tuple[VereditoItem, bool]:
    alvo = f"servico:porta:unit:{uni.nome}"
    info: Mapping[str, Any] | None = None
    try:
        info = inspecionar_fn(uni.nome, prazo_ms=prazo_ms)
    except Exception as exc:  # noqa: BLE001 — sonda externa pode recusar ou falhar por timeout
        ap = ("PR0", str(uni.caminho), f"não consegui sondar {uni.nome} no systemd: {exc}", "verifique o systemd")
        return item_veredito(alvo, "nao-sei", motor, apontamento=ap, servido={"caminho": str(uni.caminho)}), True

    servido: dict[str, Any] = {
        "unidade": uni.nome,
        "caminho": str(uni.caminho),
        "instalador": uni.instalador.name,
        "escopo": "system" if uni.eh_sistema else "user",
    }
    if info is not None:
        servido.update(
            {
                "load_state": info.get("load_state", ""),
                "active_state": info.get("active_state", ""),
                "sub_state": info.get("sub_state", ""),
                "unit_file_state": info.get("unit_file_state", ""),
                "result": info.get("result", ""),
                "main_pid": info.get("main_pid", ""),
                "ativo": bool(info.get("ativo")),
            }
        )

    ap_arq, no_arq = _checar_arquivo_unidade(uni)
    if ap_arq is not None:
        return item_veredito(alvo, "nao-sei" if no_arq else "nao", motor, apontamento=ap_arq, servido=servido), no_arq

    ap_sd = _avaliar_estado_systemd(uni, info)
    if ap_sd is not None:
        return item_veredito(alvo, "nao", motor, apontamento=ap_sd, servido=servido), False

    return item_veredito(alvo, "sim", motor, servido=servido), False


def _verificar_tunel_token_root(s_path: Path, motor: str) -> tuple[list[VereditoItem], bool]:
    if os.geteuid() != 0:
        # A conta dos agentes não toca segredo da casa: a recusa de alcance é o esperado (incidente 5016).
        return [], False
    try:
        st = s_path.stat()
    except PermissionError as exc:
        ap = (
            "PR0",
            str(s_path),
            f"sem permissão para inspecionar {s_path}: {exc} (existência, dono e modo 0600 root:root não comprovados)",
            "rode a conferência do token pela conta root, nunca pela conta dos agentes (incidente 5016)",
        )
        return [item_veredito("servico:porta:tunnel-token", "nao-sei", motor, apontamento=ap)], True
    except FileNotFoundError:
        ap = ("PR7", str(s_path), f"segredo ausente: {s_path} (4406.r2)", "provisione TUNNEL_TOKEN root:root 0600")
        return [item_veredito("servico:porta:tunnel-token", "nao", motor, apontamento=ap)], False
    except OSError as exc:
        ap = ("PR0", str(s_path), f"não consegui inspecionar {s_path}: {exc}", "verifique acesso ao diretório do segredo")
        return [item_veredito("servico:porta:tunnel-token", "nao-sei", motor, apontamento=ap)], True

    modo = stat.S_IMODE(st.st_mode)
    legivel = st.st_uid != 0 or (modo & 0o077) != 0
    if legivel:
        msg = f"porta/TUNNEL_TOKEN legível pela conta claudinho (uid={st.st_uid} modo={oct(modo)}; 4406.r2)"
        ap = ("PR7", str(s_path), msg, "ajuste TUNNEL_TOKEN para root:root 0600")
        return [item_veredito("servico:porta:tunnel-token", "nao", motor, apontamento=ap)], False
    return [item_veredito("servico:porta:tunnel-token", "sim", motor)], False


def _verificar_config_porta(prod: Path, arvore: Path, motor: str) -> tuple[list[VereditoItem], bool]:
    validador = arvore / "porta" / "configuracao.py"
    if not validador.is_file():
        ap = ("PR0", str(arvore), f"validador porta.configuracao ausente em {arvore}", "verifique a release")
        itens_aus = [
            item_veredito(cfg, "nao-sei", motor, apontamento=ap)
            for cfg in ("servico:porta:armario-de-chaves", "servico:porta:conector-do-tunel")
        ]
        return itens_aus, True

    py_cand = prod / "current" / "venv" / "porta" / "bin" / "python"
    py = str(py_cand) if py_cand.is_file() else sys.executable
    env_val = dict(os.environ)
    env_val["PYTHONPATH"] = str(arvore)

    conector_arq = arvore / "deploy" / "conector-do-tunel.yaml"
    if not conector_arq.is_file():
        conector_arq = arvore / "deploy" / "porta" / "conector-do-tunel.yaml"
    armario_arq = arvore / "deploy" / "armario-de-chaves.yaml"
    if not armario_arq.is_file():
        armario_arq = prod / "current" / "core" / "deploy" / "armario-de-chaves.yaml"

    itens: list[VereditoItem] = []
    nao_olhado = False
    for tipo, arq, alvo_cfg in (
        ("armario", armario_arq, "servico:porta:armario-de-chaves"),
        ("conector", conector_arq, "servico:porta:conector-do-tunel"),
    ):
        try:
            proc = subprocess.run(
                [py, "-m", "porta.configuracao", "validar", tipo, str(arq)],
                capture_output=True,
                text=True,
                env=env_val,
                timeout=_TIMEOUT_PORTA_VALIDADOR_S,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            nao_olhado = True
            ap = ("PR0", str(arq), f"falha ao chamar validador de {tipo}: {exc}", "verifique o venv da porta")
            itens.append(item_veredito(alvo_cfg, "nao-sei", motor, apontamento=ap))
            continue
        if proc.returncode == 0:
            itens.append(item_veredito(alvo_cfg, "sim", motor))
        else:
            detalhe = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip().splitlines()[0]
            ap = ("PR7", str(arq), detalhe, f"corrija o esquema de {arq.name}")
            itens.append(item_veredito(alvo_cfg, "nao", motor, apontamento=ap))
    return itens, nao_olhado


def verificar_stack_porta(ctx: Any) -> tuple[list[VereditoItem], bool]:
    """Confere todas as unidades declaradas pelos instaladores da porta, o túnel e a configuração.

    Usa os instaladores `deploy/setup-ops.sh --mostra-units` e `deploy/setup-ops-healthcheck.sh
    --mostra-units` da release servida como lista única de unidades da stack.
    """
    prod = Path(
        (os.environ.get("PF_PROD_RAIZ") or os.environ.get("PF_RELEASE_RAIZ") or "/opt/platafirma").strip()
    )
    instancia = Path((os.environ.get("PF_INSTANCIA_DIR") or "/srv/platafirma/casa").strip())
    arvore = _resolver_arvore_porta(prod)
    motor = ctx.regua.servico

    unidades, itens_erros, no_desc = _descobrir_unidades_porta(arvore, motor)
    inspecionar_fn = (
        ctx.adaptador.inspecionar_unit
        if hasattr(ctx.adaptador, "inspecionar_unit")
        else SondasHost().inspecionar_unit
    )

    itens: list[VereditoItem] = list(itens_erros)
    nao_olhado = no_desc
    for uni in unidades:
        prazo_ms = int(max(500.0, (ctx.limite_mono - time.monotonic()) * 1000.0))
        item, no_u = _verificar_uma_unidade(uni, inspecionar_fn, prazo_ms, motor)
        itens.append(item)
        nao_olhado = nao_olhado or no_u

    s_path = instancia / "segredos" / "porta" / "TUNNEL_TOKEN"
    itens_tok, no_tok = _verificar_tunel_token_root(s_path, motor)
    itens_cfg, no_cfg = _verificar_config_porta(prod, arvore, motor)
    itens.extend(itens_tok)
    itens.extend(itens_cfg)
    return itens, (nao_olhado or no_tok or no_cfg)
