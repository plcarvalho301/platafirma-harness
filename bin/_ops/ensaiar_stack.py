"""Ensaio de stack em bancada descartável (`ops ensaiar instancia stack:<slug>`).

Cria um banco vazio com a receita da própria stack, sobe o serviço sobre ele e confere a saúde que ele
declara. Tudo corre numa rede sem saída, com senhas sorteadas, e some no fim.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

_LIB_DIR = Path(__file__).resolve().parents[2] / "lib"
if str(_LIB_DIR) not in sys.path:
    sys.path.insert(0, str(_LIB_DIR))

from cliente_io.recusa import Recusa, escrever
from desfechante import Fatos, resolver

FAMILIA = "platafirma-rastreador"
PROVA_BANCO = "banco vazio (bancada/init-db.sh)"
PROVA_SERVICO = "serviço no ar (/health)"

_RE_CARD_SEGURO = re.compile(r"^[A-Za-z0-9._-]+$")
_IMAGEM_PG = "postgres:18.7-trixie"
_PRAZO_BANCO_S = 90
_PRAZO_SERVICO_S = 60
_PRAZO_DOCKER_S = 30
_INTERVALO_S = 0.5
_MAX_SAIDA = 2000
_MAX_DETALHE = 600
# Devolve o corpo também no 503, porque é nele que o serviço diz o que falta.
_LER_SAUDE = (
    "import sys, urllib.error, urllib.request\n"
    "try:\n"
    "    r = urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)\n"
    "except urllib.error.HTTPError as e:\n"
    "    r = e\n"
    "print(r.read().decode())\n"
    "sys.exit(0 if r.status == 200 else 1)\n"
)


@dataclass(frozen=True, slots=True)
class ResultadoProva:
    """Resultado de uma prova executada no ensaio."""

    nome: str
    ok: bool
    duracao_s: float
    saida: str


class ErroEnsaioStack(Exception):
    """Recusa ou indisponibilidade controlada durante o ensaio da stack."""

    def __init__(self, saida: int, codigo: str, recebido: str, regra: str, cura: str) -> None:
        super().__init__(regra)
        self.saida = saida
        self.codigo = codigo
        self.recebido = recebido
        self.regra = regra
        self.cura = cura


@dataclass(frozen=True, slots=True)
class Docker:
    """O executável do Docker e o ambiente com que ele fala com o daemon da conta."""

    executavel: str
    env: Mapping[str, str]

    def rodar(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Roda um comando do Docker e devolve o resultado, sem julgar o código de saída."""
        try:
            return subprocess.run(
                [self.executavel, *args],
                env=dict(self.env),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_PRAZO_DOCKER_S,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise _sem_docker(args[0], f"docker {args[0]} passou de {_PRAZO_DOCKER_S}s sem responder") from exc

    def exigir(self, *args: str) -> None:
        """Roda um comando de que o ensaio depende para existir."""
        proc = self.rodar(*args)
        if proc.returncode != 0:
            raise _sem_docker(args[0], f"docker {args[0]} falhou: {_juntar_saida(proc)}")

    def de_pe(self, conteiner: str) -> bool:
        """Diz se o contêiner ainda está rodando."""
        proc = self.rodar("inspect", "-f", "{{.State.Running}}", conteiner)
        return proc.returncode == 0 and proc.stdout.strip() == "true"


def _sem_docker(recebido: str, regra: str) -> ErroEnsaioStack:
    return ErroEnsaioStack(
        3, "dependencia-sem-resposta", recebido, regra, "verifique o Docker da conta antes de repetir o ensaio"
    )


def _juntar_saida(proc: subprocess.CompletedProcess[str]) -> str:
    texto = "\n".join(p.strip() for p in (proc.stdout, proc.stderr) if p and p.strip())
    return texto[-_MAX_SAIDA:]


def _release_raiz(env: Mapping[str, str]) -> Path:
    return Path(env.get("PF_RELEASE_RAIZ") or "/opt/platafirma")


def _arvore_no_ar(env: Mapping[str, str]) -> Path:
    arvore = (_release_raiz(env) / FAMILIA / "current").resolve()
    if not (arvore / "api").is_dir():
        raise ErroEnsaioStack(
            3,
            "dependencia-sem-resposta",
            str(arvore),
            f"release servida de {FAMILIA} ausente",
            "confira a release da família antes de ensaiar",
        )
    return arvore


def _arvore_da_bancada(card: str, env: Mapping[str, str]) -> Path:
    card_limpo = card.strip().lstrip("#")
    if not card_limpo or not _RE_CARD_SEGURO.match(card_limpo) or ".." in card_limpo:
        raise ErroEnsaioStack(
            2,
            "uso-invalido",
            card,
            "identificador de bancada inválido em --bancada",
            "informe o identificador do card sem barras nem '..' (ex.: --bancada dt-2075)",
        )
    raiz_bancadas = Path(env.get("PF_BANCADA") or (Path.home() / "AI"))
    arvore = (raiz_bancadas / "wt" / FAMILIA / card_limpo).resolve()
    if not (arvore / "api").is_dir():
        raise ErroEnsaioStack(
            1,
            "alvo-inexistente",
            f"{FAMILIA}:{card_limpo}",
            f"bancada de {FAMILIA} não encontrada em {arvore}",
            f"abra a bancada com `dev abrir bancada {FAMILIA} {card_limpo}`",
        )
    return arvore


def _exigir_receita(arvore: Path) -> None:
    faltam = [rel for rel in ("bancada/init-db.sh", "sql", "api/rastreador") if not (arvore / rel).exists()]
    if faltam:
        raise ErroEnsaioStack(
            3,
            "dependencia-sem-resposta",
            ", ".join(faltam),
            f"a árvore {arvore} não traz {', '.join(faltam)}",
            "confira a integridade da árvore alvo antes de repetir o ensaio",
        )


def _subir_banco(docker: Docker, arvore: Path, conteiner: str, rede: str) -> None:
    # As senhas vão pelo ambiente do cliente, e não pela linha de comando.
    docker.exigir(
        "run", "-d", "--name", conteiner,
        "--network", rede, "--network-alias", "bancada-db",
        "--tmpfs", "/var/lib/postgresql",
        "-e", "POSTGRES_DB=rastreador",
        "-e", "POSTGRES_USER=postgres",
        "-e", "POSTGRES_PASSWORD",
        "-e", "POSTGRES_APP_PASSWORD",
        "-v", f"{arvore / 'bancada' / 'init-db.sh'}:/docker-entrypoint-initdb.d/00_init.sh:ro",
        "-v", f"{arvore / 'sql'}:/opt/rastreador-sql:ro",
        _IMAGEM_PG,
    )  # fmt: skip


def _subir_servico(docker: Docker, arvore: Path, conteiner: str, rede: str, env: Mapping[str, str]) -> None:
    # A imagem do ar traz as dependências; o código é o da árvore ensaiada.
    imagem = f"platafirma/rastreador-api:{_arvore_no_ar(env).name}"
    projecoes = Path(env.get("PF_PROJECOES_DIR") or (_release_raiz(env) / "projecoes"))
    docker.exigir(
        "run", "-d", "--name", conteiner,
        "--network", rede,
        "--user", "0:0", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges:true",
        "--tmpfs", "/tmp",  # noqa: S108 -- pasta de dentro do contêiner descartável
        "-e", "POSTGRES_HOST=bancada-db",
        "-e", "POSTGRES_DB=rastreador",
        "-e", "POSTGRES_USER=rastreador_app",
        "-e", "POSTGRES_PASSWORD",
        "-v", f"{arvore / 'api' / 'rastreador'}:/app/rastreador:ro",
        "-v", f"{projecoes}:/run/projecoes:ro",
        imagem,
    )  # fmt: skip


def _esperar(docker: Docker, conteiner: str, prazo_s: int, sonda: Sequence[str]) -> tuple[bool, str]:
    """Repete a sonda dentro do contêiner até ela passar, o contêiner cair ou o prazo acabar.

    Devolve se passou e o que mostrar: a resposta da sonda ou, na falha, também o log do contêiner.
    """
    fim = time.monotonic() + prazo_s
    resposta = ""
    while time.monotonic() < fim and docker.de_pe(conteiner):
        proc = docker.rodar("exec", conteiner, *sonda)
        resposta = _juntar_saida(proc)
        if proc.returncode == 0:
            return True, resposta
        time.sleep(_INTERVALO_S)
    log = _juntar_saida(docker.rodar("logs", "--tail", "60", conteiner))
    return False, "\n".join(p for p in (resposta, log) if p)[-_MAX_SAIDA:]


def _provar(nome: str, inicio: float, passou: tuple[bool, str]) -> ResultadoProva:
    ok, saida = passou
    return ResultadoProva(nome, ok, round(time.monotonic() - inicio, 3), saida)


def ensaiar_rastreador(arvore: Path, env: Mapping[str, str]) -> list[ResultadoProva]:
    """Sobe banco e serviço descartáveis da árvore e devolve as provas, parando na primeira que falha."""
    executavel = shutil.which("docker")
    if not executavel:
        raise _sem_docker("docker", "executável docker ausente no PATH")
    _exigir_receita(arvore)

    env_docker = dict(env)
    env_docker.setdefault("DOCKER_HOST", f"unix:///run/user/{os.getuid()}/docker.sock")
    senha_app = secrets.token_urlsafe(24)
    do_banco = Docker(
        executavel,
        {**env_docker, "POSTGRES_PASSWORD": secrets.token_urlsafe(24), "POSTGRES_APP_PASSWORD": senha_app},
    )
    do_servico = Docker(executavel, {**env_docker, "POSTGRES_PASSWORD": senha_app})

    marca = secrets.token_hex(6)
    rede = f"pf-ensaio-rastreador-{marca}"
    banco, servico = f"{rede}-db", f"{rede}-api"
    try:
        do_banco.exigir("network", "create", "--internal", rede)
        inicio = time.monotonic()
        _subir_banco(do_banco, arvore, banco, rede)
        # O `-h` espera o fim da criação: durante ela, o servidor só atende pelo soquete.
        sonda = ("pg_isready", "-h", "127.0.0.1", "-U", "rastreador_app", "-d", "rastreador")
        provas = [_provar(PROVA_BANCO, inicio, _esperar(do_banco, banco, _PRAZO_BANCO_S, sonda))]
        if provas[0].ok:
            inicio = time.monotonic()
            _subir_servico(do_servico, arvore, servico, rede, env)
            sonda = ("python", "-c", _LER_SAUDE)
            provas.append(_provar(PROVA_SERVICO, inicio, _esperar(do_servico, servico, _PRAZO_SERVICO_S, sonda)))
        return provas
    finally:
        do_banco.rodar("rm", "-f", "-v", servico, banco)
        do_banco.rodar("network", "rm", rede)


def _construir_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ops ensaiar instancia stack:<slug>", add_help=False)
    p.add_argument("stack")
    p.add_argument("--bancada", default="")
    p.add_argument("--json", action="store_true", dest="em_json")
    return p


def _imprimir_texto(relatorio: Mapping[str, Any]) -> None:
    print(f"ensaio stack:{relatorio['stack']} ({relatorio['origem']})")
    for prova in relatorio["provas"]:
        print(f"  - {prova['nome']}: {'ok' if prova['ok'] else 'FALHOU'} ({prova['duracao_s']:.2f}s)")
        for linha in prova["saida"].splitlines()[-30:]:
            print(f"      {linha}")
    print(f"resultado: {'VERDE' if relatorio['ok'] else 'VERMELHO'}")


def _falhar(
    *,
    saida: int,
    codigo: str,
    onde: str,
    recebido: str,
    regra: str = "",
    cura: str = "",
    fatos: Mapping[str, Any] | None = None,
) -> int:
    return escrever(
        Recusa(
            saida=saida,
            codigo=codigo,
            onde=onde,
            recebido=recebido,
            regra=regra,
            cura=cura,
            fatos=fatos or {},
        ),
        verbo="ops",
        ato="ensaiar",
    )


def _ensaiar_e_relatar(ns: argparse.Namespace) -> int:
    if ns.bancada:
        arvore, origem = _arvore_da_bancada(ns.bancada, os.environ), f"bancada:{ns.bancada.strip().lstrip('#')}"
    else:
        arvore, origem = _arvore_no_ar(os.environ), "release"
    provas = ensaiar_rastreador(arvore, os.environ)
    ok = all(p.ok for p in provas)
    relatorio: dict[str, Any] = {
        "ok": ok,
        "stack": "rastreador",
        "origem": origem,
        "arvore": str(arvore),
        "provas": [asdict(p) for p in provas],
    }
    if ns.em_json:
        if ok:
            desfecho = resolver(Fatos("ops", "ensaiar", "nenhum", codigo="ok"))
            relatorio = {"desfecho": desfecho.como_dict()["sessao"]["desfecho"], **relatorio}
        print(json.dumps(relatorio, ensure_ascii=False))
    else:
        _imprimir_texto(relatorio)
    if ok:
        return 0
    falha = next(p for p in provas if not p.ok)
    return _falhar(
        saida=1,
        codigo="regra-violada",
        onde="ops ensaiar instancia stack:rastreador",
        recebido=falha.nome,
        regra="o banco do rastreador nasce da receita dele, e o serviço responde saudável sobre esse banco",
        cura="corrija o que a prova que falhou mostra e repita ops ensaiar instancia stack:rastreador",
        fatos={"alvo": "stack:rastreador", "prova": falha.nome, "detalhe": falha.saida[-_MAX_DETALHE:]},
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Lê a chamada, roda o ensaio e devolve o código de saída do verbo."""
    try:
        ns, extras = _construir_parser().parse_known_args(list(argv) if argv is not None else sys.argv[1:])
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    onde = "ops ensaiar instancia stack"
    if extras and extras[0].startswith("-"):
        fatos = {"flag": extras[0], "aceitas": ["--bancada", "--json"]}
        return _falhar(saida=2, codigo="flag-desconhecida", onde=onde, recebido=extras[0], fatos=fatos)
    if extras:
        fatos = {"excedente": extras[0]}
        return _falhar(saida=2, codigo="argumento-excedente", onde=onde, recebido=extras[0], fatos=fatos)

    chave = f"stack:{ns.stack.strip().removeprefix('stack:')}"
    if chave != "stack:rastreador":
        fatos = {"campo": "stack", "valor": chave, "validos": ["stack:rastreador"]}
        return _falhar(saida=2, codigo="valor-fora-da-lista", onde=onde, recebido=chave, fatos=fatos)

    try:
        return _ensaiar_e_relatar(ns)
    except ErroEnsaioStack as exc:
        return _falhar(
            saida=exc.saida,
            codigo=exc.codigo,
            onde=f"{onde}:rastreador",
            recebido=exc.recebido,
            regra=exc.regra,
            cura=exc.cura,
        )


if __name__ == "__main__":
    raise SystemExit(main())
