#!/opt/platafirma/current/venv/harness/bin/python
# rotina — delega uma ação para depois, por agenda ou evento
# capacidade: operacao
# dono: ti
# classe: B
# forma: objeto (declarar, desligar) / lista (listar) / fluxo (rodar) / predicado (caidas)
# use para: delegar ação assíncrona ou por cron, «agenda isso toda noite»; «o que está agendado?»; desligar delegação; e sempre que uma execução cair, «o job caiu», rotina parada
# atos: declarar (escrita, agendamento), listar (leitura, agendamento), rodar (escrita, agendamento), desligar (escrita, agendamento), caidas (escrita, agendamento)
# ato: declarar <slug> --roda "<verbo> [args]"|pipeline:<slug> --trigger timer:<calendario>|manual --dono <cadeira> [--slo <duracao>] [--autor <cadeira>] — grava a ficha pelo acervo (idempotente: igual é «já declarada», diferente é 409) e, com timer, escreve <slug>.service e <slug>.timer, habilita e agenda
#  --slo é obrigatório com timer: 1d, 6h, 30m, 90s, 1d12h ou ISO 8601 (P1D); o comando guarda só o quando (gatilho, responsável, SLO)
#  evento:<tipo> sai 4, e agente:<slug> sai 2 com o despacho de delegação na cura; mudar uma declaração é desligar e declarar de novo
# ato: listar [--estado viva|caida|planejada] [--json] — uma linha por declaração (dono, gatilho, último evento, estado, rodando), numa chamada do usuário; o estado vem calculado do serviço
# ato: rodar <slug> — grava inicio, executa o argv da ficha sem shell, grava fim com o exit do que rodou e sai com ele; é o ExecStart da unit gerada
# ato: desligar <slug> [--autor <cadeira>] — para o timer e o service, tira o .wants, apaga as units geradas, reset-failed, daemon-reload e só então retira a ficha; é a volta de declarar e se repete sem dano
# ato: caidas — cruza systemctl --user com as fichas e com os declarantes de `release conferir jobs`; unit de rotina failed ou unit sem declarante abre incidente, sem duplicar
# exit: 0 ok · 1 negativo de mérito (declaração divergente, verbo ou cadeira desconhecidos, slug não declarado, caidas com divergência) · 2 uso · 3 dependência fora ou falha de credencial (acervo 401, sem a rota ou fora do ar, systemctl, .wants sem escrita) · 4 recusa de política (403, evento, unit homônima ou de manifesto, recursão: --roda "ops despachar rotina ...") · 5 indeterminável (não consegui olhar o systemd ou o serviço); rodar sai com o exit do que rodou
# le: declarar=arquivo-local
# le: listar=acervo.registro
# le: rodar=acervo.registro
# le: desligar=acervo.registro,arquivo-local
# le: caidas=acervo.registro,arquivo-local
# escreve: declarar=acervo.registro,arquivo-local
# escreve: listar=nada
# escreve: rodar=acervo.registro
# escreve: desligar=acervo.registro,arquivo-local
# escreve: caidas=rastreador
# consome: motor_acervo@platafirma-conhecimento/rag/motor_acervo/openapi/acervo-escrita.yaml >=1.1.0, tarefas
# ambiente: MOTOR_ACERVO_URL (opcional; endereco do motor do acervo, vale a primeira entre esta, RAG_API_URL e RAG_API_BASE; sem nenhuma, vale enderecos.api_acervo do registro das instancias; verbo) · RAG_API_URL (opcional; idem; verbo) · RAG_API_BASE (opcional; idem; verbo) · RAG_TIMEOUT_S (opcional; segundos por chamada ao acervo, padrao 10; verbo) · RAG_API_TOKEN (opcional; segredo, nunca impresso; vem do EnvironmentFile do ops) · PF_CADEIRA (opcional; autor e ator quando o autor nao vem em --autor; porta) · PF_SESSAO (opcional; vira o sessao_id do evento quando e uuid; porta) · PF_ORDEM_ID (opcional; vira o ordem_id do evento; porta) · PF_SUJEITO (opcional; repassada ao comando disparado; porta) · PF_BIN (opcional; padrao bin/ da propria arvore; so teste com stub) · PF_UNITS_DIR (opcional; pasta das units no lugar da morada real; so teste) · XDG_DATA_HOME (opcional; onde as units caem quando ~/.config/systemd/user nao grava; padrao ~/.local/share) · PLATAFIRMA_RELEASE (opcional; padrao /opt/platafirma/current; de onde saem o sha do evento e os declarantes dos timers) · PF_RELEASE_RAIZ (opcional; raiz das releases no lugar de /opt/platafirma; lida por lib/raizes; porta) · HOME (a morada do usuario; dali saem ~/.config/systemd/user e ~/.local/share; porta) · XDG_RUNTIME_DIR (opcional; pasta do arquivo de trava de declarar, desligar e caidas; sem ela vale o tmp da conta; porta) · PF_ROTINA_SLUGS (lista de slugs separada por virgula que o rodar poe no ambiente do filho; recusa a recursao; verbo)
# escrita: declarar grava a ficha pela API do acervo e <slug>.service e <slug>.timer na morada das units, mais o link no timers.target.wants; desligar desfaz; rodar grava dois eventos pela API; caidas abre incidente por `tarefas criar`; nada em listar
# depende: systemctl --user, systemd-analyze, tarefas, lib/units, lib/raizes, lib/ajuda
# conforme: parcial — evento:<tipo> fica recusado até a ligação na fila; parar e historico são de story nova; o .wants de ~/.config/systemd/user pode exigir o dono da máquina
#
from __future__ import annotations

import argparse
import contextlib
import fcntl
import http.client
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_AQUI = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_AQUI.parent / "lib"))
import acervo_token  # noqa: E402
import motor_enderecos  # noqa: E402
from ajuda.servir import (
    DetalheRecusaUso,
    atender_ajuda_se_pedida,
    recusar_ato,
    recusar_flag,
    recusar_uso,
)
from cliente_io.recusa import Recusa, escrever as _escrever_recusa  # noqa: E402
import raizes  # noqa: E402
import units  # noqa: E402

ESTADOS = ("viva", "caida", "caída", "planejada")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
SHA = re.compile(r"^[0-9a-f]{7,40}$")
REF = re.compile(r"^[a-z0-9][a-z0-9-]*$")
NEGOCIO_404 = ("AutomacaoNaoDeclarada", "EventoNaoEncontrado")           # o 404 que o serviço decide
JOB_DE_SESSAO = "platafirma-job-"                                        # sessao longjob: declarado por construção
CADEIA = "PF_ROTINA_SLUGS"                                            # os slugs que o rodar já atravessou (recursão)
ESTADOS_ABERTOS = ("detectado", "em-mitigacao", "mitigado")             # o incidente ainda não terminou
LIMITE_INCIDENTES = 10                                                   # criados por rodada de caidas (cabe nos 60 s)
ESPERA_TRAVA_S = 30.0
ESPERA_ACERVO_S = 120.0                                                  # quanto o rodar espera o acervo voltar de um reinício
INTERVALO_ACERVO_S = 5.0
ACERVO_URL = (os.environ.get("MOTOR_ACERVO_URL") or os.environ.get("RAG_API_URL")
              or os.environ.get("RAG_API_BASE") or motor_enderecos.api_acervo()).rstrip("/")


def _segundos() -> float:
    try:
        return float(os.environ.get("RAG_TIMEOUT_S") or "10")
    except ValueError:
        return 10.0


TIMEOUT_S = _segundos()

CURA = {
    "DeclaracaoDivergente": "mudar é retirar e criar de novo (ops retirar fichario rotina:<slug>)",
    "TimerSemSlo": "timer pede --slo",
}


class Falha(Exception):
    def __init__(self, codigo: int, msg: str):
        super().__init__(msg)
        self.codigo, self.msg = codigo, msg


def _erro(
    msg: str,
    codigo: int,
    *,
    ato: str = "",
    codigo_desfecho: str = "",
    fatos: dict | None = None,
) -> int:
    padrao = (
        "forma-invalida"
        if codigo == 2
        else "dependencia-sem-resposta"
        if codigo == 3
        else "indeterminavel"
    )
    cod = codigo_desfecho or padrao
    saida_norm = codigo if codigo in (1, 2, 3, 4, 5) else 3
    rec = Recusa(
        saida=saida_norm,
        codigo=cod,
        onde=f"ops {ato}".strip(),
        recebido=msg,
        fatos=fatos or {},
    )
    return _escrever_recusa(rec, verbo="ops", ato=ato)


# Atos daqui que declaram rotina, pelo nome que têm no verbo.
ATOS_DE_DECLARACAO = {"declarar": "criar", "trocar": "trocar", "ensaiar": "ensaiar"}


def _recusar_declaracao(msg: str, ato: str) -> int:
    """Erro do pedido que leva a quem chamou o campo da rotina a corrigir."""
    texto = msg.strip().rstrip(".")
    return _erro(
        msg,
        2,
        ato=ATOS_DE_DECLARACAO[ato],
        codigo_desfecho="rotina-mal-declarada",
        fatos={"orientacao": f"{texto[:1].upper()}{texto[1:]}."},
    )


def _bin() -> Path:
    return Path(os.environ.get("PF_BIN") or _AQUI)


def _roda(argv: list[str], stdin: str | None = None, timeout: int = 120):
    env_filho = {k: v for k, v in os.environ.items() if k != "PF_DESFECHO_ARQUIVO"}
    try:
        return subprocess.run(argv, input=stdin, capture_output=True, text=True, env=env_filho, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise Falha(5, f"{Path(argv[0]).name}: passou de {timeout}s sem resposta") from None
    except OSError as e:
        raise Falha(3, f"{Path(argv[0]).name}: não executou ({e})") from None


@contextlib.contextmanager
def _trava(nome: str):
    """Exclusão mútua leve entre execuções de rotina (flock): declarar e desligar mexem no mesmo .wants, e duas caidas
    leriam a mesma lista de incidentes e abririam dois. O arquivo mora sob XDG_RUNTIME_DIR (senão, o tmp da conta).
    Sem conseguir abrir o arquivo, segue sem trava e avisa; trava presa além de ESPERA_TRAVA_S é indeterminável (5)."""
    base = os.environ.get("XDG_RUNTIME_DIR", "").strip() or tempfile.gettempdir()
    caminho = Path(base) / f"rotina-{nome}.lock"
    try:
        fd = os.open(caminho, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as e:
        print(f"rotina: aviso: sem trava em {caminho} ({e}); sigo sem exclusão mútua", file=sys.stderr)
        yield
        return
    try:
        limite = time.monotonic() + ESPERA_TRAVA_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= limite:
                    raise Falha(5, f"outra execução de rotina segura {caminho} há mais de {ESPERA_TRAVA_S:g}s") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)                                                # fechar solta a trava


# --- o acervo, pela API (rotina não escreve por psql) -----------------------------------------

def _chama(metodo: str, caminho: str, corpo: dict | None = None, params: dict | None = None,
           aceita: tuple = (200,)) -> tuple[int, object]:
    """(status, objeto) de uma chamada ao acervo. O que não está em `aceita` vira Falha com o exit da tabela:
    409/422 e o 404 do serviço = 1 · 401 (credencial), 503, rota ausente e conexão recusada = 3 (com o nome do recurso) ·
    403 = 4 · outro 5xx e conexão que cai = 5 · outro 4xx = 2. HTTPError antes de URLError: é subclasse."""
    recurso = caminho
    url = ACERVO_URL + caminho + ("?" + urllib.parse.urlencode(params) if params else "")
    cab = {"Accept": "application/json"}
    dados = None
    if corpo is not None:
        dados = json.dumps(corpo).encode()
        cab["Content-Type"] = "application/json"
    token = acervo_token.ler_token_acervo()
    if token:
        cab["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=dados, method=metodo, headers=cab)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            status, bruto = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, bruto = e.code, e.read()
    except urllib.error.URLError as e:
        if isinstance(e.reason, TimeoutError):
            raise Falha(5, f"acervo {recurso}: {ACERVO_URL} passou de {TIMEOUT_S:g}s sem resposta") from None
        raise Falha(3, f"acervo {recurso}: {ACERVO_URL} não respondeu ({e.reason})") from None
    except (OSError, http.client.HTTPException) as e:
        raise Falha(5, f"acervo {recurso}: a conexão caiu sem resposta ({type(e).__name__}); "
                       f"não se sabe se o {metodo} valeu") from None
    obj = None
    if bruto:
        try:
            obj = json.loads(bruto)
        except ValueError:
            obj = None
    titulo = obj.get("title") if isinstance(obj, dict) else None
    detalhe = obj.get("detail") if isinstance(obj, dict) else None
    if status in (404, 405) and titulo not in NEGOCIO_404:
        raise Falha(3, f"acervo {recurso}: rota ausente em {ACERVO_URL} (HTTP {status}); "
                       "o contrato acervo-escrita >=1.1.0 não está no ar")
    if status in aceita:
        return status, obj
    msg = f"acervo {metodo} {recurso}: HTTP {status}" + (f" {titulo}" if titulo else "") + (f": {detalhe}" if detalhe else "")
    if titulo in CURA:
        msg += f" — {CURA[titulo]}"
    if status in (401, 503):
        codigo = 3
    elif status >= 500:
        codigo = 5
    elif status == 403:
        codigo = 4
    elif status in (404, 409, 422):
        codigo = 1
    else:
        codigo = 2
    raise Falha(codigo, msg)


def _todas(estado: str | None = None) -> list[dict]:
    """As fichas ativas, seguindo `proximo` até acabar: uma chamada do usuário, N do cliente (§C2)."""
    itens: list[dict] = []
    cursor, vistos = None, set()
    while True:
        params = {k: v for k, v in (("estado", estado), ("cursor", cursor)) if v}
        _, corpo = _chama("GET", "/acervo/automacoes", params=params or None)
        if not isinstance(corpo, dict) or not isinstance(corpo.get("itens"), list):
            raise Falha(5, "acervo /acervo/automacoes devolveu corpo fora do contrato (sem itens)")
        itens += corpo["itens"]
        cursor = corpo.get("proximo")
        if not cursor:
            return itens
        if cursor in vistos:
            raise Falha(5, "acervo /acervo/automacoes: a paginação voltou ao mesmo cursor")
        vistos.add(cursor)


def _sha_no_ar() -> str | None:
    """O sha da release do harness no ar; sem resolver, sem campo (nunca se inventa)."""
    alvo = raizes.release() / "harness"
    nome = Path(os.path.realpath(alvo)).name if alvo.exists() else ""
    return nome if SHA.fullmatch(nome) else None


def _evento(
    slug: str,
    ficha: dict,
    tipo: str,
    exit_code: int | None = None,
    mensagem: str | None = None,
) -> None:
    """inicio ou fim (§C4). O `ts` nunca vai do cliente; falha ao gravar é aviso e não muda o exit de `rodar`."""
    corpo = {"fonte": slug, "tipo": tipo, "unit": f"{slug}.service", "verbo": ficha.get("roda_ref"),
             "ator": os.environ.get("PF_CADEIRA", "").strip() or f"rotina:{slug}"}
    sessao = os.environ.get("PF_SESSAO", "").strip()
    if UUID.fullmatch(sessao):
        corpo["sessao_id"] = sessao
    ordem = os.environ.get("PF_ORDEM_ID", "").strip()
    if ordem:
        corpo["ordem_id"] = ordem
    if tipo == "fim":
        corpo["exit_code"] = exit_code
        sha = _sha_no_ar()
        if sha:
            corpo["sha"] = sha
        if mensagem:
            corpo["mensagem"] = mensagem[:500]
    try:
        _chama("POST", "/acervo/registro/eventos", corpo, aceita=(201,))
    except Falha as f:
        print(f"rotina: aviso: o evento {tipo} de {slug} não foi gravado ({f.msg})", file=sys.stderr)


# --- resultado de mérito -> mesa da cadeira dona do achado (DT 838) ---------------------------------

LIMITE_CORPO_MESA = 8000


def _dir_merito() -> Path:
    forcado = os.environ.get("PF_ROTINA_MERITO_DIR", "").strip()
    if forcado:
        return Path(forcado)
    return raizes.instancia() / "var" / "automacao" / "merito"   # caminho antigo de propósito: há política de mérito gravada ali


def _parse_saidas_merito(bruto: str | None) -> list[int]:
    if not bruto:
        return []
    codigos: set[int] = set()
    for parte in bruto.split(","):
        tok = parte.strip()
        if not tok or not tok.isdigit():
            raise Falha(2, f"--saidas-merito inválido: {bruto!r} (use inteiros de 1 a 255 separados por vírgula)")
        val = int(tok)
        if not 1 <= val <= 255:
            raise Falha(2, f"--saidas-merito fora da faixa 1..255: {val}")
        codigos.add(val)
    return sorted(codigos)


def _ler_merito(slug: str, ficha: dict | None = None) -> dict | None:
    if isinstance(ficha, dict) and ficha.get("saidas_merito"):
        cods = [int(c) for c in ficha["saidas_merito"] if isinstance(c, int) and 1 <= c <= 255]
        if cods:
            destino = str(ficha.get("mesa_para") or ficha.get("dono") or "").strip()
            if destino:
                return {"saidas_merito": sorted(set(cods)), "mesa_para": destino}
    arq = _dir_merito() / f"{slug}.json"
    if not arq.is_file():
        return None
    try:
        dados = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(dados, dict):
        return None
    cods = [int(c) for c in (dados.get("saidas_merito") or []) if isinstance(c, int) and 1 <= c <= 255]
    destino = str(dados.get("mesa_para") or (ficha or {}).get("dono") or "").strip()
    if not cods or not destino:
        return None
    return {"saidas_merito": sorted(set(cods)), "mesa_para": destino}


def _gravar_merito(slug: str, saidas: list[int], mesa_para: str) -> None:
    pasta = _dir_merito()
    pasta.mkdir(parents=True, exist_ok=True)
    _grava(
        pasta / f"{slug}.json",
        json.dumps({"saidas_merito": saidas, "mesa_para": mesa_para}, ensure_ascii=False) + "\n",
    )


def _apagar_merito(slug: str) -> None:
    with contextlib.suppress(OSError):
        (_dir_merito() / f"{slug}.json").unlink()


def _plantar_na_mesa(slug: str, cadeira: str, rc: int, saida: str, ficha: dict) -> tuple[bool, str]:
    from datetime import datetime, timezone

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ref = str(ficha.get("roda_ref") or slug)
    args_txt = " ".join(str(a) for a in (ficha.get("roda_args") or []))
    cmd_txt = f"{ref} {args_txt}".strip()
    corpo_bruto = (saida or "").strip() or "(sem saída)"
    if len(corpo_bruto) > LIMITE_CORPO_MESA:
        corpo_bruto = corpo_bruto[:LIMITE_CORPO_MESA] + "\n[... saída truncada]"
    corpo = f"rotina: {slug}\ncomando: {cmd_txt}\nsaida_merito: {rc}\n\n{corpo_bruto}"
    mesa_bin = str(_bin() / "mesa")
    argv = [
        mesa_bin,
        "item",
        "--cadeira",
        cadeira,
        "--turno",
        f"rotina:{slug}:{ts}",
        "--estagio",
        f"merito:{rc}",
        "--proxima-jogada",
        f"tratar resultado de {slug} (saída {rc})",
        "--corpo",
        corpo,
    ]
    env_mesa = {**os.environ, "PF_CADEIRA": cadeira}
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False, env=env_mesa)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"{type(e).__name__}: {e}"
    if p.returncode != 0:
        motivo = ((p.stderr or p.stdout).strip().splitlines() or [f"exit {p.returncode}"])[0]
        return False, motivo[:200]
    return True, ""


# --- as units, no disco e no systemd --------------------------------------------------------------

def _grava(destino: Path, texto: str) -> None:
    """Escrita atômica: temporário no mesmo diretório, fsync, rename."""
    fd, tmp = tempfile.mkstemp(dir=destino.parent, prefix=f".{destino.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(texto)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, destino)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _ctl(*args: str, tolera: bool = False) -> None:
    """`systemctl --user`. `tolera` deixa passar «not loaded»: parar ou limpar o que já não existe."""
    rc, out, err = units.sh(["systemctl", "--user", *args], timeout=60)
    if rc == 0 or (tolera and re.search(r"not loaded|not found|does not exist", err, re.I)):
        return
    motivo = (err or out or f"saiu {rc}").splitlines()[0]
    raise Falha({124: 5}.get(rc, 3), f"systemctl --user {' '.join(args)}: {motivo}")


def _aponta(link: Path) -> str | None:
    """Para onde o symlink aponta, como foi gravado; None se não é symlink."""
    return os.readlink(link) if link.is_symlink() else None


def _valida_calendario(cal: str) -> None:
    """O gerador só barra injeção; quem diz se o calendário vale é o systemd-analyze. Calendário que ele recusa deixa o
    timer morto sem alarme: recusado = 2 antes do PUT; binário ausente = 3 nomeando-o; sem resposta = 5. Calendário que
    começa com hífen o systemd-analyze leria como opção (`--help` sai 0 sem validar nada): recusado = 2, sem chamá-lo."""
    if cal.startswith("-"):
        raise Falha(2, f"calendário {cal!r} começa com hífen: o systemd-analyze o leria como opção e não o validaria")
    rc, out, err = units.sh(["systemd-analyze", "--user", "calendar", cal], timeout=30)
    if rc == 127:
        raise Falha(3, f"systemd-analyze ausente ou sem executar: não consigo validar o calendário ({err})")
    if rc == 124:
        raise Falha(5, f"systemd-analyze passou de 30s sem resposta ao validar o calendário {cal!r}")
    if rc != 0:
        motivo = (err or out or f"saiu {rc}").splitlines()[0]
        raise Falha(2, f"calendário {cal!r} recusado pelo systemd-analyze: {motivo}")


def _guarda_unit_alheia(slug: str) -> None:
    """Antes do PUT, só com timer: o que já é de outro não vira unit de rotina. Recusa (4) slug de job de sessão,
    nome de declarante de manifesto (em qualquer pasta, nas duas formas) e unit que o systemd já carregou de arquivo
    sem o cabeçalho gerado; not-found é livre; systemctl ilegível ou declarantes ilegíveis = 5."""
    servico, timer = units.nomes_da_unit(slug)
    if slug.startswith(JOB_DE_SESSAO):
        raise Falha(4, f"{slug}: o prefixo {JOB_DE_SESSAO} é dos jobs de sessão (sessao longjob), declarados por construção; "
                       "não declaro")
    decl, _, faltas = units.declarantes_de_jobs(str(raizes.release()))
    if faltas:
        raise Falha(5, "não consegui olhar os declarantes: " + "; ".join(faltas))
    for nome in (timer, servico):
        if nome in decl:
            raise Falha(4, f"unit {slug} já existe e não é gerada por rotina: {nome} é declarada por {decl[nome]}; não declaro")
    for nome in (timer, servico):
        d, e = units.systemctl_show(nome, ["LoadState", "FragmentPath"])
        if e:
            raise Falha(5, f"systemctl --user show {nome}: {e}")
        if d.get("LoadState") == "not-found":
            continue
        frag = d.get("FragmentPath", "")
        if not (frag and units.eh_unit_gerada(units.le_unit(frag))):
            raise Falha(4, f"unit {slug} já existe e não é gerada por rotina: {nome} está carregada de {frag or 'nenhum arquivo'} "
                           "sem o cabeçalho de gerado; não declaro")


def _habilita(pasta: Path, timer: str) -> None:
    """O enable é um symlink no timers.target.wants; onde a pasta é do dono da máquina, nomeia e sai 3."""
    wants = units.dir_wants("timers.target")
    link = wants / timer
    alvo = str(pasta / timer)
    try:
        wants.mkdir(parents=True, exist_ok=True)
        if _aponta(link) == alvo:
            return
        if os.path.lexists(link):
            antigo = _aponta(link)
            if antigo is None or not units.eh_unit_gerada(units.le_unit(wants / antigo)):
                raise Falha(4, f"{link} já existe e não é link para unit gerada ({antigo or 'arquivo comum'}): não troco; "
                               f"a ficha {timer.rsplit('.', 1)[0]} ficou declarada")
            link.unlink(missing_ok=True)
        try:
            link.symlink_to(alvo)
        except FileExistsError:                                     # outra execução chegou antes: relê o link
            if _aponta(link) != alvo:
                raise Falha(4, f"{link} apareceu apontando para {_aponta(link) or 'arquivo comum'}: não troco") from None
    except OSError as e:
        raise Falha(3, f"não habilitei {timer}: {wants} não aceita escrita ({e}); habilitar exige o dono da máquina "
                       "(como deploy-harness/instalar); a ficha e as units ficaram, e criar a rotina de novo retoma") from None


def _escreve_units(slug: str, calendario: str) -> None:
    servico, timer = units.nomes_da_unit(slug)
    texto_s, texto_t = units.gera_unit({"slug": slug, "trigger_tipo": "timer", "trigger_arg": calendario})
    pasta = units.dir_units()
    print(f"morada: {pasta}")
    alvos = ((servico, texto_s), (timer, texto_t))
    for nome, _ in alvos:
        if os.path.lexists(pasta / nome) and not units.eh_unit_gerada(units.le_unit(pasta / nome)):
            raise Falha(4, f"unit {slug} já existe e não é gerada por rotina ({pasta / nome} sem o cabeçalho de gerado): "
                           f"não sobrescrevo; a ficha {slug} ficou declarada, e ops retirar fichario rotina:{slug} a retira")
    try:
        pasta.mkdir(parents=True, exist_ok=True)
        for nome, texto in alvos:
            if units.le_unit(pasta / nome) != texto:
                _grava(pasta / nome, texto)
                print(f"unit: {pasta / nome}")
    except OSError as e:
        raise Falha(3, f"não escrevi a unit de {slug} em {pasta}: {e}") from None
    _habilita(pasta, timer)
    _ctl("daemon-reload")
    _ctl("start", timer)
    print(f"agendada: {timer}")


# --- atos --------------------------------------------------------------------------------------

def _pasta_pipelines() -> Path:
    from projecoes import caminho_projecao

    proj_p = caminho_projecao("pipelines")
    if proj_p.is_dir():
        return proj_p
    h_env = (os.environ.get("PF_HARNESS_DIR") or "").strip()
    if h_env:
        cand = Path(h_env) / "registro" / "pipelines"
        if cand.is_dir():
            return cand
    return proj_p


def _resolver_entra_por_pipeline(slug_pipeline: str) -> str:
    """Resolve `entra_por` do artefato compilado `registro/pipelines/<slug>.yaml`."""
    arq = _pasta_pipelines() / f"{slug_pipeline}.yaml"
    if not arq.is_file():
        raise Falha(
            1,
            f"pipeline {slug_pipeline!r} não tem artefato compilado em {arq}; promova o pipeline antes de declarar a rotina",
        )
    try:
        texto = arq.read_text(encoding="utf-8")
    except OSError as e:
        raise Falha(3, f"não li artefato do pipeline {slug_pipeline!r} ({arq}): {e}") from None
    m = re.search(r"^\s*entra_por\s*:\s*[\"']?([a-z0-9]+(?:-[a-z0-9]+)*)[\"']?\s*$", texto, re.MULTILINE)
    if not m:
        raise Falha(2, f"artefato {arq} não declara entra_por válido")
    return m.group(1)


def _eh_despacho_pipeline(ficha: dict) -> bool:
    if ficha.get("roda_tipo") == "pipeline":
        return True
    args = [str(a) for a in (ficha.get("roda_args") or [])]
    return ficha.get("roda_tipo") == "verbo" and len(args) >= 3 and args[0] == "despachar" and args[1] == "pipeline"


def _eh_despacho_delegacao(ficha: dict) -> bool:
    if ficha.get("roda_tipo") == "delegacao":
        return True
    args = [str(a) for a in (ficha.get("roda_args") or [])]
    return (
        ficha.get("roda_tipo") == "verbo"
        and len(args) >= 3
        and args[0] == "despachar"
        and args[1] == "delegacao"
    )


def _enviar_carta_parada_fallback(slug: str, ficha: dict, rc: int, detalhe: str) -> None:
    destino = str(ficha.get("autor") or ficha.get("dono") or "").strip()
    if not destino:
        return
    fila_bin = _bin() / "fila"
    if not fila_bin.is_file():
        return
    corpo = (
        f"A rotina `{slug}` parou ao disparar o pipeline (exit={rc}).\n\n"
        f"Detalhe: {detalhe}\n"
    )
    env_carta = {**os.environ, "PF_CADEIRA": f"rotina:{slug}"}
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            [
                str(fila_bin),
                "enviar",
                destino,
                "--tipo",
                "recusa",
                "--assunto",
                f"parada da rotina {slug}",
                "--ref",
                f"rotina:{slug}",
            ],
            input=corpo,
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
            env=env_carta,
        )


def _autor(arg: str | None) -> str:
    return (arg or os.environ.get("PF_CADEIRA", "")).strip()


def _validar_declaracao(
    slug: str,
    roda: str,
    trigger: str,
    dono: str,
    slo: str | None,
    autor_arg: str | None,
    saidas_merito: str | None = None,
    mesa_para: str | None = None,
) -> tuple[dict, str, str, dict | None, str]:
    """Valida entrada, calendário e recursão antes de tocar no acervo ou em disco."""
    if not units.SLUG.fullmatch(slug):
        raise Falha(2, f"slug inválido: {slug!r} (minúsculas, dígitos e hífen entre eles)")
    autor = _autor(autor_arg)
    if not autor:
        raise Falha(2, "sem autor: passe --autor <cadeira> ou rode com PF_CADEIRA")
    merito_codigos = _parse_saidas_merito(saidas_merito)
    if mesa_para and not merito_codigos:
        raise Falha(2, "--mesa-para exige --saidas-merito <codigos>")
    destino_mesa = (mesa_para or dono).strip() if merito_codigos else None
    if destino_mesa and not REF.fullmatch(destino_mesa):
        raise Falha(2, f"--mesa-para inválido: {destino_mesa!r}")
    try:
        tokens = shlex.split(roda)
    except ValueError as e:
        raise Falha(2, f"--roda mal formado: {e}") from e
    if not tokens:
        raise Falha(2, '--roda pede "<verbo> [args]" ou pipeline:<slug> [args]')
    if tokens[0].startswith("agente:"):
        raise Falha(
            2,
            "--roda não aceita agente:<slug>; para mandar trabalho a uma cadeirinha, use "
            "ops despachar delegacao <slug>, com os parâmetros que ops listar fichario delegacao mostra",
        )
    if tokens[0].startswith("pipeline:"):
        ref = tokens[0].split(":", 1)[1]
        if not units.SLUG.fullmatch(ref):
            raise Falha(2, f"--roda pipeline:<slug> exige slug em kebab-case: {ref!r}")
        entra_por = _resolver_entra_por_pipeline(ref)
        roda_tipo, roda_ref, roda_args = "verbo", entra_por, ["despachar", "pipeline", ref, *tokens[1:]]
    else:
        roda_tipo, roda_ref, roda_args = "verbo", tokens[0], tokens[1:]
    tipo, _, arg = trigger.partition(":")
    if tipo == "evento":
        raise Falha(2, f"--trigger {trigger!r}: gatilho por evento ainda não liga; use timer:<calendário> ou manual")
    if tipo not in ("timer", "manual") or (tipo == "manual" and ":" in trigger):
        raise Falha(2, f"--trigger {trigger!r}: use timer:<calendário> ou manual")
    slo_iso = None
    if tipo == "timer":
        if not arg.strip():
            raise Falha(2, "--trigger timer pede o calendário: timer:<calendário systemd>")
        if not slo:
            raise Falha(2, "timer pede --slo (a janela máxima sem fim): 1d, 6h, 30m, 90s ou ISO 8601")
        try:
            units.gera_unit({"slug": slug, "trigger_tipo": "timer", "trigger_arg": arg})
        except ValueError as e:
            raise Falha(2, f"--trigger {trigger!r}: {e}") from e
    if slo:
        try:
            slo_iso = units.duracao_para_iso(slo)
        except ValueError as e:
            raise Falha(2, f"--slo {slo!r}: {e}") from e
    base_ref = os.path.basename(roda_ref)
    eh_auto_rodar = base_ref == "rotina" and roda_args[:1] == ["rodar"]
    eh_ops_desp_auto = (
        base_ref == "ops"
        and roda_args[:1] == ["despachar"]
        and len(roda_args) >= 2
        and roda_args[1].partition(":")[0] == "rotina"
    )
    if roda_tipo == "verbo" and (eh_auto_rodar or eh_ops_desp_auto):
        raise Falha(2, "--roda não pode disparar rotina recursivamente; cada disparo subiria outra, sem freio")
    if tipo == "timer":
        _valida_calendario(arg)
    corpo = {
        "autor": autor,
        "roda_tipo": roda_tipo,
        "roda_ref": roda_ref,
        "roda_args": roda_args,
        "trigger_tipo": tipo,
        "dono": dono,
    }
    if tipo == "timer":
        corpo["trigger_arg"] = arg
    if slo_iso:
        corpo["slo_janela_max"] = slo_iso
    merito_desejado = (
        {"saidas_merito": merito_codigos, "mesa_para": destino_mesa}
        if merito_codigos and destino_mesa
        else None
    )
    return corpo, tipo, arg, merito_desejado, autor


def ato_declarar(
    slug: str,
    roda: str,
    trigger: str,
    dono: str,
    slo: str | None,
    autor_arg: str | None,
    saidas_merito: str | None = None,
    mesa_para: str | None = None,
) -> int:
    """Ordem fixa: valida o uso (nada toca o serviço), PUT, e só então a unit."""
    corpo, tipo, arg, merito_desejado, _autor_v = _validar_declaracao(
        slug, roda, trigger, dono, slo, autor_arg, saidas_merito, mesa_para
    )
    with _trava("units"):
        if tipo == "timer":
            _guarda_unit_alheia(slug)
        status, _ = _chama("PUT", f"/acervo/automacoes/{slug}", corpo, aceita=(200, 201))
        if status == 200:
            atual = _ler_merito(slug)
            if atual != merito_desejado:
                return _erro(
                    f"{slug} já está declarada com política de mérito diferente; use ops trocar fichario rotina:{slug}",
                    1,
                )
        elif merito_desejado:
            _gravar_merito(slug, merito_desejado["saidas_merito"], merito_desejado["mesa_para"])
        else:
            _apagar_merito(slug)
        print(f"{'declarada' if status == 201 else 'já declarada'}: {slug}")
        if tipo == "timer":
            _escreve_units(slug, arg)
    return 0


def ato_trocar(
    slug: str,
    roda: str,
    trigger: str,
    dono: str,
    slo: str | None,
    autor_arg: str | None,
    saidas_merito: str | None = None,
    mesa_para: str | None = None,
) -> int:
    """Confere existência e redeclara a rotina sob a trava units."""
    corpo, tipo, arg, merito_desejado, autor = _validar_declaracao(
        slug, roda, trigger, dono, slo, autor_arg, saidas_merito, mesa_para
    )
    with _trava("units"):
        status_get, _ = _chama("GET", f"/acervo/automacoes/{slug}", aceita=(200, 404))
        if status_get == 404:
            return _erro(f"{slug} não está declarada; crie antes com ops criar fichario rotina:{slug}", 1)
        if tipo == "timer":
            _guarda_unit_alheia(slug)
        _desliga(slug, autor)
        _chama("PUT", f"/acervo/automacoes/{slug}", corpo, aceita=(200, 201))
        if merito_desejado:
            _gravar_merito(slug, merito_desejado["saidas_merito"], merito_desejado["mesa_para"])
        else:
            _apagar_merito(slug)
        if tipo == "timer":
            _escreve_units(slug, arg)
        print(f"trocada: {slug}")
    return 0


def ato_ensaiar(
    slug: str,
    roda: str,
    trigger: str,
    dono: str,
    slo: str | None,
    autor_arg: str | None,
    saidas_merito: str | None = None,
    mesa_para: str | None = None,
) -> int:
    """Executa todas as validações, systemd-analyze calendar, guarda de unit alheia e gera_unit sem mutar."""
    corpo, tipo, arg, _merito, _autor_v = _validar_declaracao(
        slug, roda, trigger, dono, slo, autor_arg, saidas_merito, mesa_para
    )
    if tipo == "timer":
        _guarda_unit_alheia(slug)
        units.gera_unit({"slug": slug, "trigger_tipo": "timer", "trigger_arg": arg})
    print(f"ensaio-ok: {slug} (trigger={trigger}, dono={corpo['dono']})")
    return 0


def ato_ler(slug: str, como_json: bool) -> int:
    """Lê uma declaração de rotina em GET /acervo/automacoes/<slug>."""
    if not units.SLUG.fullmatch(slug):
        return _erro(f"slug inválido: {slug!r} (minúsculas, dígitos e hífen entre eles)", 2)
    status, ficha = _chama("GET", f"/acervo/automacoes/{slug}", aceita=(200, 404))
    if status == 404 or not isinstance(ficha, dict):
        return _erro(f"{slug} não está declarada (sem ficha ativa)", 1)
    if como_json:
        print(json.dumps(ficha, ensure_ascii=False))
    else:
        print(_linha(ficha))
    return 0


def _linha(f: dict) -> str:
    gatilho = "manual" if f.get("trigger_tipo") == "manual" else f"{f.get('trigger_tipo')}:{f.get('trigger_arg') or ''}"
    ev = f.get("ultimo_evento")
    if not ev:
        ultimo = "—"
    elif ev.get("tipo") == "fim":
        ultimo = f"fim {ev.get('exit_code')} {ev.get('ts')}"
    else:
        ultimo = f"inicio {ev.get('ts')}"
    return (f"{f.get('slug'):<24} {f.get('dono'):<18} {gatilho:<30} {ultimo:<40} "
            f"{f.get('estado') or '—':<10} {'rodando' if f.get('rodando') else '-'}")


def ato_listar(estado: str | None, como_json: bool) -> int:
    try:
        itens = _todas({"caída": "caida"}.get(estado, estado))
    except Falha as f:
        if como_json:
            print(json.dumps({"erro": f.msg}, ensure_ascii=False))
        return _erro(f.msg, f.codigo)
    if como_json:
        print(json.dumps(itens, ensure_ascii=False))
    else:
        for f in itens:
            print(_linha(f))
    return 0


def _ler_ficha_para_rodar(slug: str) -> tuple[int, object]:
    """(status, ficha) da rotina a rodar, repetindo a leitura enquanto o acervo não responde.

    O timer dispara na hora marcada mesmo com o acervo reiniciando, e a rotina diária que desiste na primeira tentativa
    só volta no dia seguinte. Passada a espera, o journal ganha o serviço e a chamada que não responderam, porque a
    recusa que vai à fita não os traz."""
    limite = time.monotonic() + ESPERA_ACERVO_S
    avisou = False
    while True:
        try:
            return _chama("GET", f"/acervo/automacoes/{slug}", aceita=(200, 404))
        except Falha as f:
            if f.codigo not in (3, 5) or time.monotonic() >= limite:
                print(f"rotina: {slug} não começou: {f.msg}", file=sys.stderr, flush=True)
                raise
            if not avisou:
                print(f"rotina: {slug} espera até {ESPERA_ACERVO_S:g}s: {f.msg}", file=sys.stderr, flush=True)
                avisou = True
        time.sleep(INTERVALO_ACERVO_S)


def ato_rodar(slug: str) -> int:
    if not units.SLUG.fullmatch(slug):
        return _erro(f"slug inválido: {slug!r}", 2)
    cadeia = [s for s in os.environ.get(CADEIA, "").split(",") if s]
    if slug in cadeia:                                              # antes de gravar inicio: nada se toca
        return _erro(f"{slug} já está na cadeia de execução da rotina ({','.join(cadeia)}): recursão; não executo", 4)
    status, ficha = _ler_ficha_para_rodar(slug)
    if status == 404 or not isinstance(ficha, dict):
        print(f"rotina: {slug} não começou: sem ficha ativa no acervo", file=sys.stderr, flush=True)
        return _erro(f"{slug} não está declarada (sem ficha ativa); ops criar fichario rotina:{slug} ...", 1)
    ref = str(ficha.get("roda_ref") or "")
    if not REF.fullmatch(ref):
        return _erro(f"a ficha de {slug} traz roda_ref {ref!r} fora do molde; não executo", 4)
    eh_despacho = _eh_despacho_pipeline(ficha) or _eh_despacho_delegacao(ficha)
    merito = _ler_merito(slug, ficha)
    if ficha.get("roda_tipo") == "pipeline":
        entra_por = _resolver_entra_por_pipeline(ref)
        alvo = _bin() / entra_por
        argv = [
            str(alvo) if alvo.is_file() else entra_por,
            "despachar",
            "pipeline",
            ref,
            *[str(a) for a in ficha.get("roda_args") or []],
        ]
    else:
        alvo = _bin() / ref
        argv = [str(alvo) if alvo.is_file() else ref, *[str(a) for a in ficha.get("roda_args") or []]]
    ambiente = {**os.environ, CADEIA: ",".join([*cadeia, slug])}   # o filho que chamar rotina de novo vê a cadeia
    if eh_despacho:
        declarante = str(ficha.get("autor") or ficha.get("dono") or "").strip()
        ambiente["PF_ROTINA_SLUG"] = slug
        ambiente["PF_ROTINA_ENTE"] = f"rotina:{slug}"
        if declarante:
            ambiente["PF_ROTINA_DECLARANTE"] = declarante
        if ficha.get("dono"):
            ambiente["PF_ROTINA_DONO"] = str(ficha.get("dono"))
        if not (ambiente.get("PF_SESSAO") or "").strip() or ambiente.get("PF_SESSAO") == "-":
            ambiente["PF_SESSAO"] = ""
            ambiente.setdefault("PF_CADEIRA", f"rotina:{slug}")
            ambiente.setdefault("PF_SUJEITO", f"rotina:{slug}")
    recebidos: list[int] = []
    filhos: list[subprocess.Popen] = []

    def repassa(signum, _quadro):
        """SIGTERM (systemctl stop, timeout, reboot): o filho recebe o sinal, e o fim ainda se grava."""
        recebidos.append(signum)
        for f in filhos:
            if f.poll() is None:
                with contextlib.suppress(OSError):
                    f.send_signal(signal.SIGTERM)

    try:
        anterior = signal.signal(signal.SIGTERM, repassa)
        instalado = True
    except ValueError:                                              # fora da thread principal: sem handler
        anterior, instalado = None, False
    saida_capturada = ""
    try:
        _evento(slug, ficha, "inicio")
        sys.stdout.flush()
        try:
            if merito:
                filho = subprocess.Popen(
                    argv, env=ambiente, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
                )
                filhos.append(filho)
                if recebidos:
                    repassa(recebidos[0], None)
                out_txt, err_txt = filho.communicate()
                if out_txt:
                    sys.stdout.write(out_txt)
                    sys.stdout.flush()
                if err_txt:
                    sys.stderr.write(err_txt)
                    sys.stderr.flush()
                saida_capturada = "\n".join(p for p in (out_txt.strip(), err_txt.strip()) if p)
                rc = filho.returncode
            else:
                filho = subprocess.Popen(argv, env=ambiente)         # sem shell; stdin herdado
                filhos.append(filho)
                if recebidos:                                       # o sinal chegou antes de o filho existir
                    repassa(recebidos[0], None)
                rc = filho.wait()
        except OSError as e:
            print(f"rotina: {Path(argv[0]).name}: não executou ({e})", file=sys.stderr)
            rc = 127
            if eh_despacho:
                _enviar_carta_parada_fallback(slug, ficha, rc, f"{Path(argv[0]).name}: {e}")
        if recebidos:
            rc = 128 + signal.SIGTERM                               # 143
        elif rc < 0:
            rc = 128 - rc
        if merito and not recebidos and rc in merito["saidas_merito"]:
            destino = merito["mesa_para"]
            ok_mesa, motivo_mesa = _plantar_na_mesa(slug, destino, rc, saida_capturada, ficha)
            if ok_mesa:
                _evento(
                    slug,
                    ficha,
                    "fim",
                    0,
                    mensagem=f"resultado de mérito (saída {rc}) plantado na mesa de {destino}",
                )
                return 0
            print(
                f"rotina: resultado de mérito (saída {rc}) de {slug} não foi plantado na mesa de {destino}: {motivo_mesa}",
                file=sys.stderr,
            )
            _evento(slug, ficha, "fim", 3, mensagem=f"merito:{rc} falha ao plantar na mesa de {destino}: {motivo_mesa}")
            return 3
        _evento(slug, ficha, "fim", rc)
    finally:
        if instalado:
            signal.signal(signal.SIGTERM, anterior if anterior is not None else signal.SIG_DFL)
    return rc


def _desfaz_units(slug: str) -> list[str]:
    """Para, desabilita e apaga as units GERADAS; a que não tem o cabeçalho não se toca. Devolve o que removeu."""
    servico, timer = units.nomes_da_unit(slug)
    pastas = units.dirs_candidatas()                                # a morada mudou se o ~/.config passou a gravar
    achadas = [p / n for p in pastas for n in (servico, timer) if os.path.lexists(p / n)]
    geradas = [a for a in achadas if units.eh_unit_gerada(units.le_unit(a))]
    for a in achadas:
        if a not in geradas:
            print(f"rotina: aviso: {a} não é unit gerada (sem o cabeçalho de gerado): não toquei", file=sys.stderr)
    if not geradas:
        return []
    nomes = {a.name for a in geradas}
    for n in (timer, servico):                                      # o service em curso também para (o job não fica órfão)
        if n in nomes:
            _ctl("stop", n, tolera=True)
    alvos_do_timer = {str(a) for a in geradas if a.name == timer}
    try:
        for p in pastas:
            link = p / "timers.target.wants" / timer
            if link.is_symlink() and os.readlink(link) in alvos_do_timer:
                link.unlink()
        for a in geradas:
            a.unlink()
    except OSError as e:
        raise Falha(3, f"não desfiz as units de {slug} em {', '.join(str(p) for p in pastas)}: {e}") from None
    _ctl("reset-failed", servico, timer, tolera=True)
    _ctl("daemon-reload")
    return [n for n in (servico, timer) if n in nomes]


def ato_desligar(slug: str, autor_arg: str | None) -> int:
    if not units.SLUG.fullmatch(slug):
        return _erro(f"slug inválido: {slug!r}", 2)
    autor = _autor(autor_arg)
    if not autor:
        return _erro("sem autor: passe --autor <cadeira> ou rode com PF_CADEIRA", 2)
    with _trava("units"):
        return _desliga(slug, autor)


def _desliga(slug: str, autor: str) -> int:
    caminho = f"/acervo/automacoes/{slug}"
    status, _ = _chama("GET", caminho, aceita=(200, 404))
    removidas = _desfaz_units(slug)
    _apagar_merito(slug)
    if status == 404:
        if removidas:
            print(f"{slug}: sem ficha ativa; unit removida ({', '.join(removidas)})")
            return 0
        # sem ficha ativa e sem unit: a retirada anterior responde 204 (já desligada); slug nunca visto, 404
        resposta, _ = _chama("DELETE", caminho, params={"autor": autor}, aceita=(204, 404))
        if resposta == 404:
            return _erro(f"{slug} nunca foi declarada", 1)
        print(f"{slug}: já desligada")
        return 0
    _chama("DELETE", caminho, params={"autor": autor}, aceita=(204, 404))
    print(f"desligada: {slug}" + (f" (units removidas: {', '.join(removidas)})" if removidas else ""))
    return 0


def _na_pasta_do_usuario(frag: str) -> bool:
    """O arquivo da unit está numa das pastas de unit da conta (~/.config e $XDG_DATA_HOME, em systemd/user)."""
    return any(frag == str(p) or frag.startswith(f"{p}/") for p in units.dirs_candidatas())


def _lista_units(filtros: list[str]) -> list[str]:
    rc, out, err = units.sh(["systemctl", "--user", "list-units", *filtros, "--plain", "--no-legend"], timeout=30)
    if rc != 0:
        raise Falha(5, f"systemctl --user list-units {' '.join(filtros)} saiu {rc}: "
                       f"{(err or out or 'sem saída').splitlines()[0]}")
    nomes = []
    for linha in out.splitlines():
        achado = re.sub(r"^[^0-9A-Za-z]+", "", linha).split()          # o glifo «●» das falhadas
        if achado:
            nomes.append(achado[0])
    return nomes


def _incidentes_abertos() -> set[str]:
    """Títulos dos incidentes abertos (detectado, em-mitigacao, mitigado), sem `--cadeira`: a lista do bin diverge da API.
    União de uma chamada por estado."""
    titulos: set[str] = set()
    for estado in ESTADOS_ABERTOS:                                  # uma chamada por estado: `--estado` repetido pode ser last-wins
        p = _roda([str(_bin() / "tarefas"), "listar", "--estado", estado, "--json"], timeout=60)
        if p.returncode != 0:
            motivo = (p.stderr.strip().splitlines() or ["sem retorno"])[0]
            raise Falha(5, f"tarefas listar --estado {estado} --json saiu {p.returncode}: {motivo}")
        try:
            dados = json.loads(p.stdout)
        except json.JSONDecodeError as e:
            raise Falha(5, f"tarefas listar --estado {estado} --json devolveu JSON inválido: {e}") from None
        itens = dados.get("itens") if isinstance(dados, dict) else None
        if not isinstance(itens, list):
            raise Falha(5, f"tarefas listar --estado {estado} --json sem lista 'itens'")
        titulos |= {item["titulo"] for item in itens if isinstance(item, dict) and isinstance(item.get("titulo"), str)}
    return titulos


def _olha_caidas() -> tuple[dict, list[str], int]:
    """(achados {título: (cadeira, motivo)}, linhas informativas, nº de fichas). Falha de olhar = Falha 5."""
    fichas = {f["slug"]: f for f in _todas() if f.get("slug")}
    decl, _, faltas = units.declarantes_de_jobs(str(raizes.release()))
    if faltas:
        raise Falha(5, "não consegui olhar os declarantes: " + "; ".join(faltas))
    falhadas = _lista_units(["--type=service,timer", "--state=failed"])
    timers = _lista_units(["--type=timer", "--all"])

    def quem(unit: str):
        d, e = units.systemctl_show(unit, ["FragmentPath"])
        if e:
            raise Falha(5, f"systemctl show {unit}: {e}")
        frag = d.get("FragmentPath", "")
        slug = unit.rsplit(".", 1)[0]
        if unit in decl:
            return "manifesto", None
        if frag and units.eh_unit_gerada(units.le_unit(frag)):
            return ("rotina", fichas[slug]) if slug in fichas else ("orfa", None)
        if frag and _na_pasta_do_usuario(frag):                  # unit solta na conta, sem declarante
            return "orfa", None
        return "fora", frag                                      # pacote do SO, /etc, /run ou transiente: não é de rotina

    achados: dict[str, tuple[str, str]] = {}
    informativas: list[str] = []
    orfas: set[str] = set()

    def orfa(unit: str, motivo: str) -> None:
        stem = unit.rsplit(".", 1)[0]
        if stem not in orfas:                                   # timer e service da mesma unit são um achado só
            orfas.add(stem)
            achados[f"{unit}: caída"] = ("ti", motivo)

    for t in timers:
        if quem(t)[0] == "orfa":
            orfa(t, f"timer {t} sem declarante: nem manifesto, nem ficha ativa de rotina")
    for u in falhadas:
        if u.startswith(JOB_DE_SESSAO):
            continue                                            # a falha é da sessão que disparou o job
        q, extra = quem(u)
        if q == "rotina":
            achados.setdefault(f"{u.rsplit('.', 1)[0]}: caída", (extra.get("dono") or "ti", f"unit {u} failed"))
        elif q == "orfa":
            orfa(u, f"unit {u} failed e sem declarante: nem manifesto, nem ficha ativa de rotina")
        elif q == "manifesto":
            informativas.append(f"fora de rotina: {u} failed (release conferir jobs mede)")
        else:
            informativas.append(f"fora de rotina: {u} failed (FragmentPath {extra or 'vazio, transiente'}: "
                                "nem unit de rotina nem unit solta na pasta do usuário)")
    for slug, f in fichas.items():
        if f.get("estado") == "caida":                          # rotina lê o estado, não o recalcula
            achados.setdefault(f"{slug}: caída", (f.get("dono") or "ti", "estado caida no acervo (último fim != 0 ou SLO vencido)"))
    return achados, informativas, len(fichas)


def inspecionar_caidas() -> tuple[dict[str, tuple[str, str]], list[str], int]:
    """Inspeciona units e fichas de rotina em modo somente-leitura, sem abrir incidente."""
    return _olha_caidas()


def ato_caidas() -> int:
    with _trava("caidas"):                                          # duas rodadas juntas abririam o mesmo incidente duas vezes
        return _caidas()


def _caidas() -> int:
    try:
        achados, informativas, n_fichas = _olha_caidas()
        for linha in informativas:
            print(linha)
        if not achados:
            print(f"conforme: {n_fichas} ficha(s) ativa(s), nenhuma unit caída ou sem declarante")
            return 0
        abertos = _incidentes_abertos()
    except Falha as f:
        return _erro(f"não consegui olhar: {f.msg}", 5)
    criados, sobra = 0, []
    for titulo, (cadeira, motivo) in sorted(achados.items()):
        if titulo in abertos:
            print(f"divergente: {titulo} — {motivo}; incidente já aberto")
            continue
        if criados >= LIMITE_INCIDENTES:                            # `tarefas criar` leva até 60 s: a rodada tem de caber no conector
            print(f"divergente: {titulo} — {motivo}; incidente fica para a próxima rodada (limite)")
            sobra.append(titulo)
            continue
        criados += 1
        corpo = f"{motivo}.\n\nAberto pelo ato caidas das rotinas. Ver: `infra logs <unit>` e `ops listar fichario rotina`."
        try:
            p = _roda([str(_bin() / "tarefas"), "criar", titulo, "--incidente", "--cadeira", cadeira, "--desc-stdin"],
                      stdin=corpo, timeout=60)
        except Falha as f:
            print(f"divergente: {titulo} — {motivo}; incidente não aberto", file=sys.stderr)
            _erro(f.msg, f.codigo)
            continue
        if p.returncode == 0:
            print(f"divergente: {titulo} — {motivo}; {p.stdout.strip() or 'incidente aberto'}")
        else:
            print(f"divergente: {titulo} — {motivo}; incidente não aberto", file=sys.stderr)
            _erro(f"tarefas criar saiu {p.returncode}: {(p.stderr.strip().splitlines() or ['sem retorno'])[0]}", 5)
    if sobra:
        print(f"limite: {len(sobra)} achado(s) sem incidente nesta rodada (máximo {LIMITE_INCIDENTES} criados por rodada): "
              + ", ".join(sobra))
    return 1


# --- a linha de comando ----------------------------------------------------------------------

ATOS_ROTINA = ("declarar", "trocar", "ensaiar", "listar", "ler", "rodar", "desligar", "caidas")


class _ErroParseRotina(Exception):
    """Erro de sintaxe de argparse capturado sem despejar uso manual."""


class _ParserRotina(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _ErroParseRotina(message)


def _flag_desconhecida_auto(parser: argparse.ArgumentParser, tokens: list[str]) -> str | None:
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--":
            break
        if tok.startswith("-") and tok != "-":
            opt = tok.split("=", 1)[0]
            acao = parser._option_string_actions.get(opt)
            if acao is None:
                return tok
            if "=" not in tok and acao.nargs != 0:
                salto = acao.nargs if isinstance(acao.nargs, int) else 1
                idx += 1 + salto
                continue
        idx += 1
    return None


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("--help", "-h", "--ajuda", "ajuda", "help"):
        rc_ajuda = atender_ajuda_se_pedida("ops", ["--help"])
        return 0 if rc_ajuda is None else rc_ajuda

    ato = argv[0]
    if ato.startswith("-"):
        return recusar_flag("ops", "ler", ato)
    if ato not in ATOS_ROTINA:
        return _erro(f"subato desconhecido de rotina_cli: {ato}", 2)

    p = _ParserRotina(prog=f"ops rotina {ato}", add_help=False)
    if ato in ("declarar", "trocar", "ensaiar"):
        p.add_argument("slug")
        p.add_argument("--roda", required=True)
        p.add_argument("--trigger", required=True)
        p.add_argument("--dono", required=True)
        p.add_argument("--slo", default=None)
        p.add_argument("--autor", default=None)
        p.add_argument("--saidas-merito", default=None)
        p.add_argument("--mesa-para", default=None)
    elif ato == "listar":
        p.add_argument("--estado", choices=ESTADOS, default=None)
        p.add_argument("--json", action="store_true")
    elif ato == "ler":
        p.add_argument("slug")
        p.add_argument("--json", action="store_true")
    elif ato == "rodar":
        p.add_argument("slug")
    elif ato == "desligar":
        p.add_argument("slug")
        p.add_argument("--autor", default=None)

    resto = argv[1:]
    flag_desc = _flag_desconhecida_auto(p, resto)
    if flag_desc is not None:
        return _erro(f"opção desconhecida em rotina ({ato}): {flag_desc}", 2)
    try:
        ns, sobra = p.parse_known_args(resto)
    except _ErroParseRotina as exc:
        if ato in ATOS_DE_DECLARACAO:
            faltam = str(exc).removeprefix("the following arguments are required: ")
            return _recusar_declaracao(f"opção que falta ou está incompleta: {faltam}", ato)
        return _erro(str(exc), 2)
    if sobra:
        return _erro(f"argumento inesperado em rotina ({ato}): {sobra[0]}", 2)

    try:
        if ato == "declarar":
            return ato_declarar(
                ns.slug, ns.roda, ns.trigger, ns.dono, ns.slo, ns.autor, ns.saidas_merito, ns.mesa_para
            )
        if ato == "trocar":
            return ato_trocar(
                ns.slug, ns.roda, ns.trigger, ns.dono, ns.slo, ns.autor, ns.saidas_merito, ns.mesa_para
            )
        if ato == "ensaiar":
            return ato_ensaiar(
                ns.slug, ns.roda, ns.trigger, ns.dono, ns.slo, ns.autor, ns.saidas_merito, ns.mesa_para
            )
        if ato == "listar":
            return ato_listar(ns.estado, ns.json)
        if ato == "ler":
            return ato_ler(ns.slug, ns.json)
        if ato == "rodar":
            return ato_rodar(ns.slug)
        if ato == "desligar":
            return ato_desligar(ns.slug, ns.autor)
        return ato_caidas()
    except Falha as f:
        if f.codigo == 2 and ato in ATOS_DE_DECLARACAO:
            return _recusar_declaracao(f.msg, ato)
        return _erro(f.msg, f.codigo)


if __name__ == "__main__":
    sys.exit(main())
