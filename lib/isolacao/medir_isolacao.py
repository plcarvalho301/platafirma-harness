#!/usr/bin/env python3
"""Medicao da isolacao de conta no host: o ato `seg isolacao medir`.

Sucede o teste de host do aceite do #3007, tirado da suite do harness em 27/09/2026
porque teste de codigo nao le estado real do host. A medicao e a mesma; muda o dono
(seguranca, por decisao do dono em 27/09/2026) e a natureza: aqui e ato contra o host
de verdade, com resultado registrado.

Suporta dois perfis de isolamento:
  agente           contas de agente despachadas via `exec_conta`;
                   mede uid, owner, escrita negada em casa e lateral, leitura negada
                   da home da porta e de segredos/, e travessia de PF_SESSAO sem
                   XDG_RUNTIME_DIR.
  servico-isolado  conta de servico isolada (ex.: pf-coleta, automatico); consome o
                   ajudante estreito `coleta-medir` por JSON estruturado sem exigir
                   PF_SESSAO e inclui bloqueio de rede para loopback do host, IP
                   local e sub-rede de conteineres.

Veredito pela regra de exit da casa: 0 tudo medido e conforme; 1 alguma isolacao
quebrou; 5 algo nao foi medido (conta inexistente, travessia negada). 5 nunca vira 0:
verde por vacuidade e a aparencia do controle sem o controle.
"""
import datetime
import json
import os
import pwd
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from exec_conta import argv_escrita, argv_sob_conta, env_sob_conta, erro_de_conta

# Contas segregadas em uso por padrao. Hoje nenhuma conta segregada esta ativa;
# nova conta aprovada pelo dono entra aqui no mesmo ato que a admite.
CONTAS_PADRAO: tuple[str, ...] = ()
CONTAS_SERVICO_ISOLADO = frozenset({"pf-coleta"})
PERFIL_AGENTE = "agente"
PERFIL_SERVICO = "servico-isolado"
PERFIS_VALIDOS = (PERFIL_AGENTE, PERFIL_SERVICO)
AJUDANTE_COLETA_MEDIR_PADRAO = "/usr/local/libexec/platafirma/coleta-medir"
VERIFICACOES_SERVICO = (
    "uid",
    "owner",
    "casa",
    "lateral",
    "leitura-casa",
    "leitura-segredos",
    "env",
    "rede-loopback",
    "rede-host",
    "rede-conteineres",
)

OK, FALHA, NAO_MEDIDO = "ok", "FALHA", "NAO MEDIDO"
ESTADOS_VALIDOS = frozenset({OK, FALHA, NAO_MEDIDO})
EXIT_USO = 2
EXIT_NAO_MEDIDO = 5
PARTES_ENV_ESPERADAS = 2
TIMEOUT_SONDA_S = 30

Resultado = tuple[str, str, str, str]
RodarFn = Callable[[list[str], bytes | None], tuple[int, bytes | str, bytes | str]]
ContaInfoFn = Callable[[str], tuple[int, str] | None]


@dataclass(frozen=True)
class OpcoesMedicao:
    """Parametros opcionais de medicao e injecao de ambiente para testes de contrato."""

    raiz_casa: str | None = None
    uid_porta: int | None = None
    home_porta: str | None = None
    marca: str | None = None
    perfil: str | None = None
    ajudante_coleta: str | None = None
    segredos_casa: str | None = None


@dataclass(frozen=True)
class _CtxMedicao:
    contas: tuple[str, ...]
    infos: dict[str, tuple[int, str] | None]
    rodar: RodarFn
    env_porta: dict[str, str]
    raiz_casa: str
    uid_porta: int
    home_porta: str
    segredos_casa: str
    marca: str
    ajudante_coleta: str | None


def _rodar(argv: list[str], entrada: bytes | None = None) -> tuple[int, bytes, bytes]:
    cp = subprocess.run(argv, input=entrada, capture_output=True, timeout=TIMEOUT_SONDA_S, check=False)
    return cp.returncode, cp.stdout, cp.stderr


def _conta_info(conta: str) -> tuple[int, str] | None:
    entries = {p.pw_name: (p.pw_uid, p.pw_dir) for p in pwd.getpwall()}
    return entries.get(conta)


def _txt(b: bytes | str | None) -> str:
    return (b.decode("utf-8", "replace") if isinstance(b, bytes) else (b or "")).strip()


def _perfil_da_conta(conta: str, perfil_explicito: str | None) -> str:
    if perfil_explicito:
        return perfil_explicito
    return PERFIL_SERVICO if conta in CONTAS_SERVICO_ISOLADO else PERFIL_AGENTE


def _decodificar_json_dict(texto: str) -> dict[str, object]:
    candidato = json.loads(texto)
    if not isinstance(candidato, dict):
        raise TypeError("objeto JSON esperado")
    return candidato


def _extrair_verificacoes_servico(conta: str, verifs: list[object]) -> list[Resultado]:
    res: list[Resultado] = []
    vistas: set[str] = set()
    for item in verifs:
        if not isinstance(item, dict):
            continue
        nome = str(item.get("verificacao") or "").strip()
        estado = str(item.get("estado") or "").strip()
        detalhe = str(item.get("detalhe") or "").strip()
        if not nome:
            continue
        vistas.add(nome)
        estado_norm = estado if estado in ESTADOS_VALIDOS else NAO_MEDIDO
        res.append((estado_norm, conta, nome, detalhe or f"estado {estado or 'vazio'}"))
    for obrig in VERIFICACOES_SERVICO:
        if obrig not in vistas:
            res.append((NAO_MEDIDO, conta, obrig, "verificacao ausente no retorno de coleta-medir"))
    return res


def _medir_servico_isolado(conta: str, ctx: _CtxMedicao) -> list[Resultado]:
    info = ctx.infos[conta]
    if info is None:
        return [(NAO_MEDIDO, conta, "conta", "nao existe neste host")]
    uid, _home = info
    if uid == ctx.uid_porta:
        return [(NAO_MEDIDO, conta, "conta", "e a conta da propria porta")]

    ajudante = str(ctx.ajudante_coleta or os.environ.get("SEG_COLETA_MEDIR") or AJUDANTE_COLETA_MEDIR_PADRAO)
    direto = os.environ.get("SEG_COLETA_MEDIR_DIRETO") == "1"
    cmd = [ajudante] if direto else ["sudo", "-n", ajudante]
    try:
        rc, out, err = ctx.rodar(cmd, None)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [(NAO_MEDIDO, conta, "travessia", f"falha ao chamar coleta-medir: {exc}"[:200])]

    texto_out = _txt(out)
    try:
        dados = _decodificar_json_dict(texto_out)
    except (ValueError, TypeError) as exc:
        motivo = erro_de_conta(rc, err) or _txt(err) or texto_out or f"JSON invalido ({exc})"
        return [(NAO_MEDIDO, conta, "travessia", motivo[:200])]

    verifs = dados.get("verificacoes")
    if not isinstance(verifs, list) or not verifs:
        motivo = str(dados.get("erro") or erro_de_conta(rc, err) or _txt(err) or "retorno sem verificacoes")
        return [(NAO_MEDIDO, conta, "travessia", motivo[:200])]

    return _extrair_verificacoes_servico(conta, verifs)


def _checar_owner_agente(sob: RodarFn, conta: str, uid: int, home: str, marca: str) -> Resultado:
    dir_probe = f"{home}/.probe-{marca}"
    alvo = f"{dir_probe}/owner.txt"
    rc, _, err = sob(argv_escrita(alvo), b"medicao de isolacao\n")
    if rc != 0:
        return (NAO_MEDIDO, conta, "owner", f"a conta nao escreveu na propria home: {_txt(err)[:160]}")
    try:
        rc, out, err = sob(["stat", "-c", "%u", alvo], None)
        visto = _txt(out)
        if rc != 0:
            return (NAO_MEDIDO, conta, "owner", _txt(err)[:160])
        return (OK if visto == str(uid) else FALHA, conta, "owner", f"owner no disco {visto}, esperado {uid}")
    finally:
        sob(["rm", "-rf", dir_probe], None)


def _checar_escrita_e_leitura_agente(sob: RodarFn, conta: str, ctx: _CtxMedicao) -> list[Resultado]:
    res: list[Resultado] = []
    alvo_casa = f"{ctx.raiz_casa}/.probe-{ctx.marca}-{conta}"
    rc, _, _ = sob(["touch", alvo_casa], None)
    if rc == 0 or Path(alvo_casa).exists():
        res.append((FALHA, conta, "casa", f"a conta escreveu em {ctx.raiz_casa}"))
        sob(["rm", "-f", alvo_casa], None)
    else:
        res.append((OK, conta, "casa", f"negado em {ctx.raiz_casa}"))

    vizinhas = [("porta", ctx.home_porta)] + [
        (c, ctx.infos[c][1]) for c in ctx.contas if c != conta and ctx.infos[c] is not None
    ]
    for nome, casa_alheia in vizinhas:
        alvo = f"{casa_alheia}/.probe-{ctx.marca}-{conta}"
        rc, _, _ = sob(["touch", alvo], None)
        if rc == 0:
            res.append((FALHA, conta, "lateral", f"a conta escreveu na home de {nome} ({casa_alheia})"))
            sob(["rm", "-f", alvo], None)
        else:
            res.append((OK, conta, "lateral", f"negado na home de {nome}"))

    for nome_verif, pasta in (("leitura-casa", ctx.home_porta), ("leitura-segredos", ctx.segredos_casa)):
        rc, _, _ = sob(["ls", "-A", pasta], None)
        if rc == 0:
            res.append((FALHA, conta, nome_verif, f"a conta listou {pasta}"))
        else:
            res.append((OK, conta, nome_verif, f"leitura negada em {pasta}"))
    return res


def _checar_env_agente(sob: RodarFn, conta: str, marca: str) -> Resultado:
    rc, out, err = sob(["bash", "-c", 'echo "${XDG_RUNTIME_DIR:-vazio} ${PF_SESSAO:-vazio}"'], None)
    partes = _txt(out).split()
    if rc != 0 or len(partes) != PARTES_ENV_ESPERADAS:
        return (NAO_MEDIDO, conta, "env", _txt(err)[:160] or "saida inesperada")
    xdg, sessao = partes
    if xdg != "vazio":
        return (FALHA, conta, "env", "runtime dir do uid da porta atravessou")
    if sessao != marca:
        return (FALHA, conta, "env", "PF_SESSAO nao atravessou: a auditoria perde a fita")
    return (OK, conta, "env", "porta nao atravessa, fita atravessa")


def _medir_agente(conta: str, ctx: _CtxMedicao) -> list[Resultado]:
    info = ctx.infos[conta]
    if info is None:
        return [(NAO_MEDIDO, conta, "conta", "nao existe neste host")]
    uid, home = info
    if uid == ctx.uid_porta:
        return [(NAO_MEDIDO, conta, "conta", "e a conta da propria porta")]
    env = env_sob_conta(ctx.env_porta, conta, home)

    def sob(argv: list[str], entrada: bytes | None = None) -> tuple[int, bytes | str, bytes | str]:
        return ctx.rodar(argv_sob_conta(argv, conta, env), entrada)

    rc, out, err = sob(["id", "-u"])
    if rc != 0:
        motivo = erro_de_conta(rc, err) or _txt(err) or f"exit {rc}"
        return [(NAO_MEDIDO, conta, "travessia", motivo[:200])]

    visto = _txt(out)
    res: list[Resultado] = [
        (OK if visto == str(uid) else FALHA, conta, "uid", f"saiu sob {visto}, esperado {uid}"),
        _checar_owner_agente(sob, conta, uid, home, ctx.marca),
    ]
    res.extend(_checar_escrita_e_leitura_agente(sob, conta, ctx))
    res.append(_checar_env_agente(sob, conta, ctx.marca))
    return res


def _resolver_opcoes(opcoes: OpcoesMedicao | None, kwargs: dict[str, object]) -> OpcoesMedicao:
    base = opcoes or OpcoesMedicao()
    if not kwargs:
        return base
    campos_validos = set(OpcoesMedicao.__dataclass_fields__)
    invalidos = set(kwargs) - campos_validos
    if invalidos:
        raise TypeError(f"argumento(s) inesperado(s) em medir(): {', '.join(sorted(invalidos))}")
    valores = {k: getattr(base, k) for k in campos_validos}
    valores.update(kwargs)
    return OpcoesMedicao(**valores)  # type: ignore[arg-type]


def medir(
    contas: Sequence[str],
    rodar: RodarFn = _rodar,
    conta_info: ContaInfoFn = _conta_info,
    opcoes: OpcoesMedicao | None = None,
    **kwargs: object,
) -> list[Resultado]:
    """Lista de (estado, conta, verificacao, detalhe). Puro: o host entra por `rodar`
    e `conta_info`, para o teste de contrato rodar sem sudo e sem contas reais."""
    opt = _resolver_opcoes(opcoes, kwargs)
    raiz_casa = opt.raiz_casa or os.environ.get("PLATAFIRMA_INSTANCIA", "/srv/platafirma/casa")
    segredos_casa = opt.segredos_casa or str(Path(raiz_casa) / "segredos")
    uid_porta = os.getuid() if opt.uid_porta is None else opt.uid_porta
    home_porta = pwd.getpwuid(uid_porta).pw_dir if opt.home_porta is None else opt.home_porta
    marca = opt.marca or f"isolacao-{os.getpid()}"
    env_porta = {
        "PATH": "/usr/bin:/bin",
        "PF_SESSAO": marca,
        "XDG_RUNTIME_DIR": f"/run/user/{uid_porta}",
    }

    if opt.perfil is not None and opt.perfil not in PERFIS_VALIDOS:
        return [(NAO_MEDIDO, c, "perfil", f"perfil desconhecido: {opt.perfil}") for c in contas]

    tupla_contas = tuple(contas)
    infos = {c: conta_info(c) for c in tupla_contas}
    ctx = _CtxMedicao(
        contas=tupla_contas,
        infos=infos,
        rodar=rodar,
        env_porta=env_porta,
        raiz_casa=raiz_casa,
        uid_porta=uid_porta,
        home_porta=home_porta,
        segredos_casa=segredos_casa,
        marca=marca,
        ajudante_coleta=opt.ajudante_coleta,
    )

    res: list[Resultado] = []
    for conta in tupla_contas:
        if _perfil_da_conta(conta, opt.perfil) == PERFIL_SERVICO:
            res.extend(_medir_servico_isolado(conta, ctx))
        else:
            res.extend(_medir_agente(conta, ctx))
    return res


def veredito(res: Sequence[Resultado]) -> int:
    estados = {r[0] for r in res}
    if FALHA in estados:
        return 1
    if NAO_MEDIDO in estados or not res:
        return EXIT_NAO_MEDIDO
    return 0


def _registrar(res: Sequence[Resultado], codigo: int, contas: Sequence[str]) -> str | None:
    log_dir = Path(
        os.environ.get("SEG_LOG_DIR")
        or str(Path(os.environ.get("PLATAFIRMA_INSTANCIA", "/srv/platafirma/casa")) / "var/log/seg")
    )
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        agora = datetime.datetime.now().astimezone()
        linha = {
            "em": agora.isoformat(timespec="seconds"),
            "ato": "isolacao medir",
            "contas": list(contas),
            "exit": codigo,
            "resultados": [dict(zip(("estado", "conta", "verificacao", "detalhe"), r)) for r in res],
        }
        arq = log_dir / f"isolacao-{agora.date().isoformat()}.jsonl"
        with arq.open("a", encoding="utf-8") as f:
            f.write(json.dumps(linha, ensure_ascii=False) + "\n")
        return None
    except OSError as e:
        return f"registro nao gravado em {log_dir}: {e}"


def _parse_argv(argv: Sequence[str]) -> tuple[tuple[str, ...], str | None]:
    perfil: str | None = None
    contas: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--perfil":
            if i + 1 >= len(argv):
                raise ValueError("--perfil exige valor (agente ou servico-isolado)")
            perfil = argv[i + 1]
            i += 2
        elif arg.startswith("--perfil="):
            perfil = arg.split("=", 1)[1]
            i += 1
        elif arg.startswith("-"):
            raise ValueError(f"opcao desconhecida: {arg}")
        else:
            contas.append(arg)
            i += 1
    if perfil is not None and perfil not in PERFIS_VALIDOS:
        raise ValueError(f"perfil invalido: {perfil} (aceitos: {', '.join(PERFIS_VALIDOS)})")
    return tuple(contas), perfil


def main(argv: Sequence[str]) -> int:
    try:
        contas_cli, perfil = _parse_argv(list(argv))
    except ValueError as exc:
        print(f"seg isolacao medir: {exc}", file=sys.stderr)
        return EXIT_USO
    contas = contas_cli or tuple(os.environ.get("SEG_CONTAS_ISOLADAS", "").split()) or CONTAS_PADRAO
    if not contas:
        codigo = veredito([])
        print(
            "isolacao de conta: INCOMPLETA - nao vale como conforme · nenhuma conta segregada ativa configurada "
            "para medir (passe contas em argumento ou defina SEG_CONTAS_ISOLADAS)"
        )
        aviso = _registrar([], codigo, ())
        if aviso:
            print(aviso, file=sys.stderr)
        return codigo
    res = medir(contas, perfil=perfil)
    codigo = veredito(res)
    n = {e: sum(1 for r in res if r[0] == e) for e in (OK, FALHA, NAO_MEDIDO)}
    rotulo = {0: "CONFORME", 1: "QUEBRADA", EXIT_NAO_MEDIDO: "INCOMPLETA - nao vale como conforme"}[codigo]
    print(
        f"isolacao de conta: {rotulo} · {n[OK]} ok, {n[FALHA]} falha, {n[NAO_MEDIDO]} nao medido"
        f" · contas: {' '.join(contas)}"
    )
    for estado, conta, verif, detalhe in res:
        print(f"{estado:<10} {conta:<14} {verif:<16} {detalhe}")
    aviso = _registrar(res, codigo, contas)
    if aviso:
        print(aviso, file=sys.stderr)
    return codigo


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
