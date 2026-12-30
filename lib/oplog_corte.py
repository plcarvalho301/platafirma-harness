"""oplog_corte — o corte do bruto da porta em 35 dias, só pelo timer e só com portão.

`bin/_infra/corte-bruto` roda pelo timer `corte-bruto` às 01:20, uma hora depois do `linhagem-ops`, e nunca pela
porta: nenhum verbo servido apaga o bruto. Candidato é o dia que passou de 35 dias PELO NOME do arquivo (nunca pelo
mtime). Para cada um, o portão confere os MESMOS bytes que vai apagar contra a telemetria (`vista.fonte`,
`vista.original` e `api:telemetria-api`):

    1. a fonte do dia em `vista.fonte` tem `conta_fecha = true` e o mesmo `sha256` dos bytes no disco;
    2. `lidas`, `sem_interesse`, `perdidas` e `entraram + repetidas` batem com as linhas dos bytes no disco;
    3. a contagem de posições distintas gravadas em `vista.original` para o endereço do dia bate com as linhas
       legíveis de interesse.

Passou em tudo: apaga por `oplog.remover_dia_conferido` e registra o corte em `POST /fontes/{fonte_id}/apagada`.
Sem fonte fechada ainda: retém, em silêncio, com linha em `poda.log`. Divergência: retém, abre o incidente
«<bruto> <dia>: bruto reprovado no portão» para `seguranca` (sem duplicar) e sai 1. API ou banco fora (3) e token
recusado (4) param a rodada sem apagar nenhum arquivo.

RASTRO. O `poda.log` leva a intenção («cortando») ANTES de a remoção começar — e se ele não grava, o dia não é
cortado — e o resultado («cortado») logo depois, antes de olhar o dia seguinte. Sobras `.corte` de corte interrompido
voltam ao nome do dia na rodada seguinte.

Travas do corte: no máximo `CORTE_MAX_DIAS` (3) cortes por rodada, orçamento de tempo (`CORTE_ORCAMENTO_S`, 1500s) e
relógio coerente com o bruto. `--seco` confere e diz o que faria, sem apagar, sem gravar `poda.log` e sem abrir
incidente; `--mais-velhos-que N` (só com `--seco`) escolhe os dias de ensaio.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Protocol

import oplog
import oplog_extracao
import raizes
import telemetria_porta
from telemetria_porta import ClienteTelemetria, ConfigTelemetria, Falha

APROVADO, RETIDO, REPROVADO, CORTADO = "aprovado", "retido", "reprovado", "cortado"
ESTADOS_ABERTOS = ("detectado", "em-mitigacao", "mitigado")
CADEIRA_DO_INCIDENTE = "seguranca"
MAX_DIAS_POR_RODADA = 3
ORCAMENTO_S = 1500
BRUTO_PARADO_DIAS = 3
FALHAS_GLOBAIS = (3, 4)
FALHAS_SEGUIDAS_MAX = 2
_DB_CONNECT_TIMEOUT_S = 10
_DB_OPTIONS_RO = (
    "-c statement_timeout=30000 "
    "-c idle_in_transaction_session_timeout=30000 "
    "-c default_transaction_read_only=on"
)
_TAREFAS_TIMEOUT_S = 60
_GRAVIDADE = {0: 0, 5: 1, 3: 2, 4: 3, 1: 4}
_CODIGOS_FALHA_VALIDOS = (3, 4, 5)

USO = """uso: corte-bruto [--seco [--mais-velhos-que N]]
sem argumento: corta todo dia com mais de 35 dias (pelo nome do arquivo) que passa no portão da telemetria, no
  máximo 3 por rodada, do mais velho ao mais novo. Roda só pelo timer `corte-bruto`; a porta não o despacha.
  --seco              confere e diz o que faria; não apaga, não grava poda.log e não abre incidente
  --mais-velhos-que N só com --seco: ensaio com os dias de mais de N dias (padrão 35)
exit: 0 ok · 1 dia reprovado no portão (retido, incidente aberto) · 2 uso · 3 API ou banco fora · 4 token recusado ·
      5 indeterminável (relógio fora do bruto, erro de um dia, sobra que não voltou, incidente que não abriu).
      Com mais de um, sai o de maior gravidade: 1, 4, 3, 5."""


def _pior(a: int, b: int) -> int:
    return a if _GRAVIDADE.get(a, 1) >= _GRAVIDADE.get(b, 1) else b


def _erro_stderr(mensagem: str) -> None:
    sys.stderr.write(f"{mensagem}\n")


@dataclass
class Veredito:
    """Resultado do portão para um dia candidato ao corte."""

    dia: str
    acao: str
    motivo: str
    contas: dict[str, Any] = field(default_factory=dict)


class LeitorTelemetria(Protocol):
    """Superfície de leitura do banco da telemetria usada pelo portão de corte."""

    def consultar_fonte(self, endereco: str, sha256_hex: str) -> dict[str, Any] | None: ...
    def contar_originais(self, endereco: str) -> int: ...


class ApiTelemetria(Protocol):
    """Superfície HTTP da `api:telemetria-api` usada pelo portão de corte."""

    def chamar(self, metodo: str, caminho: str, corpo: dict[str, Any] | None = None) -> dict[str, Any]: ...


class BancoTelemetriaLeitura:
    """Leitor somente leitura de `vista.fonte` e `vista.original` pela conta `leitura`."""

    def __init__(self, cfg: ConfigTelemetria) -> None:
        self._cfg = cfg

    def _conectar(self) -> Any:
        try:
            import psycopg
        except ImportError as exc:
            raise Falha(3, f"driver psycopg ausente ao consultar telemetria: {exc}") from None
        if not self._cfg.db_password:
            raise Falha(3, "credencial LEITURA_PASSWORD ausente para consultar telemetria")
        try:
            return psycopg.connect(
                host=self._cfg.db_host,
                port=self._cfg.db_port,
                dbname=self._cfg.db_name,
                user=self._cfg.db_user,
                password=self._cfg.db_password,
                connect_timeout=_DB_CONNECT_TIMEOUT_S,
                options=_DB_OPTIONS_RO,
            )
        except (OSError, ValueError, psycopg.Error) as exc:
            raise Falha(3, f"banco da telemetria indisponível ({type(exc).__name__})") from None

    def consultar_fonte(self, endereco: str, sha256_hex: str) -> dict[str, Any] | None:
        """Lê a fonte exata `(endereco, sha256)` em `vista.fonte` ou a mais recente do endereço."""
        try:
            import psycopg
        except ImportError as exc:
            raise Falha(3, f"driver psycopg ausente ao consultar vista.fonte: {exc}") from None
        sql_exata = """
            SELECT fonte_id, endereco, sha256, lidas, entraram, repetidas,
                   sem_interesse, perdidas, conta_fecha, apagada_em
              FROM vista.fonte
             WHERE endereco = %s AND lower(sha256) = %s
             LIMIT 1
        """
        sql_recente = """
            SELECT fonte_id, endereco, sha256, lidas, entraram, repetidas,
                   sem_interesse, perdidas, conta_fecha, apagada_em
              FROM vista.fonte
             WHERE endereco = %s
             ORDER BY carregada_em DESC NULLS LAST
             LIMIT 1
        """
        try:
            with self._conectar() as conn, conn.cursor() as cur:
                cur.execute(sql_exata, (endereco, sha256_hex.lower()))
                row = cur.fetchone()
                if row is None:
                    cur.execute(sql_recente, (endereco,))
                    row = cur.fetchone()
        except Falha:
            raise
        except (OSError, ValueError, psycopg.Error) as exc:
            raise Falha(3, f"falha ao consultar vista.fonte ({type(exc).__name__})") from None
        if row is None:
            return None
        return {
            "fonte_id": str(row[0]),
            "endereco": str(row[1]),
            "sha256": str(row[2]).lower(),
            "lidas": int(row[3]),
            "entraram": int(row[4]),
            "repetidas": int(row[5]),
            "sem_interesse": int(row[6]),
            "perdidas": int(row[7]),
            "conta_fecha": bool(row[8]),
            "apagada_em": row[9].isoformat() if row[9] is not None else None,
        }

    def contar_originais(self, endereco: str) -> int:
        """Conta quantas linhas originais distintas estão gravadas em `vista.original` para o endereço."""
        try:
            import psycopg
        except ImportError as exc:
            raise Falha(3, f"driver psycopg ausente ao consultar vista.original: {exc}") from None
        sql = """
            SELECT count(DISTINCT posicao)
              FROM vista.original
             WHERE endereco = %s
        """
        try:
            with self._conectar() as conn, conn.cursor() as cur:
                cur.execute(sql, (endereco,))
                row = cur.fetchone()
                return int(row[0]) if row and row[0] is not None else 0
        except Falha:
            raise
        except (OSError, ValueError, psycopg.Error) as exc:
            raise Falha(3, f"falha ao consultar vista.original ({type(exc).__name__})") from None


# --- a conferência de um dia ------------------------------------------------------------------


def contas_do_arquivo(dados: bytes) -> dict[str, Any]:
    """O que os bytes dizem de si: linhas não vazias, legíveis, sem interesse, ilegíveis, tamanho e sha256."""
    lidas = legiveis = ilegiveis = sem_interesse = 0
    for _, _, reg in oplog.linhas_do_dia(dados):
        lidas += 1
        if reg is None:
            ilegiveis += 1
        elif oplog_extracao.fora_da_particao(reg):
            sem_interesse += 1
        else:
            legiveis += 1
    return {
        "lidas": lidas,
        "legiveis": legiveis,
        "sem_interesse": sem_interesse,
        "ilegiveis": ilegiveis,
        "bytes": len(dados),
        "sha256": hashlib.sha256(dados).hexdigest(),
    }


def _verificar_saude_api(api: ApiTelemetria) -> None:
    resp = api.chamar("GET", "/health")
    if not isinstance(resp, dict) or resp.get("estado") != "ok":
        raise Falha(3, "GET /health: API da telemetria não está saudável")


def _avaliar_divergencias(
    arquivo: dict[str, Any],
    fonte: dict[str, Any],
    originais: int,
) -> list[str]:
    falhas: list[str] = []
    if fonte["sha256"] != arquivo["sha256"]:
        falhas.append("sha256")
    contas_ok = (
        arquivo["lidas"] == arquivo["legiveis"] + arquivo["sem_interesse"] + arquivo["ilegiveis"]
        and fonte["lidas"] == arquivo["lidas"]
        and fonte["sem_interesse"] == arquivo["sem_interesse"]
        and fonte["perdidas"] == arquivo["ilegiveis"]
        and (fonte["entraram"] + fonte["repetidas"]) == arquivo["legiveis"]
    )
    if not contas_ok:
        falhas.append("linhas")
    if originais != arquivo["legiveis"]:
        falhas.append("originais")
    return falhas


def portao(
    api: ApiTelemetria,
    banco: LeitorTelemetria,
    dia: str,
    dados: bytes,
) -> Veredito:
    """Confere o arquivo bruto contra `vista.fonte`, `vista.original` e `api:telemetria-api`."""
    _verificar_saude_api(api)
    c = contas_do_arquivo(dados)
    endereco = telemetria_porta.endereco_da_fonte(dia)
    fonte = banco.consultar_fonte(endereco, c["sha256"])
    if fonte is None:
        return Veredito(dia, RETIDO, "sem_fonte", {"arquivo": c})
    if not fonte["conta_fecha"]:
        return Veredito(dia, RETIDO, "conta_aberta", {"arquivo": c, "fonte": fonte})
    originais = banco.contar_originais(endereco)
    contas = {"arquivo": c, "fonte": fonte, "originais_gravadas": originais}
    falhas = _avaliar_divergencias(c, fonte, originais)
    if falhas:
        return Veredito(dia, REPROVADO, ",".join(falhas), contas)
    return Veredito(dia, APROVADO, "conferido", contas)


# --- o rastreador: incidente sem duplicar -----------------------------------------------------


class Tarefas:
    """Cliente local do verbo `tarefas` usado para abrir incidente sem duplicar."""

    def __init__(self, binario: str | os.PathLike[str] | None = None) -> None:
        padrao = Path(os.path.realpath(__file__)).parent.parent / "bin" / "tarefas"
        self.binario = str(binario or os.environ.get("PF_TAREFAS_BIN") or padrao)

    def _roda(self, args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                [self.binario, *args],
                input=stdin,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_TAREFAS_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise Falha(5, "tarefas: passou de 60s sem resposta") from None
        except OSError as exc:
            raise Falha(3, f"tarefas: não executou ({exc})") from None

    def titulos_abertos(self) -> set[str]:
        """Títulos dos incidentes ainda abertos no rastreador."""
        titulos: set[str] = set()
        for estado in ESTADOS_ABERTOS:
            proc = self._roda(["listar", "--estado", estado, "--json"])
            if proc.returncode != 0:
                motivo = (proc.stderr.strip().splitlines() or ["sem retorno"])[0]
                raise Falha(5, f"tarefas listar --estado {estado} --json saiu {proc.returncode}: {motivo}")
            try:
                dados = json.loads(proc.stdout)
            except json.JSONDecodeError as exc:
                raise Falha(5, f"tarefas listar --estado {estado} --json devolveu JSON inválido: {exc}") from None
            itens = dados.get("itens") if isinstance(dados, dict) else None
            if not isinstance(itens, list):
                raise Falha(5, f"tarefas listar --estado {estado} --json sem lista 'itens'")
            titulos |= {
                item["titulo"]
                for item in itens
                if isinstance(item, dict) and isinstance(item.get("titulo"), str)
            }
        return titulos

    def abrir_incidente(self, titulo: str, corpo: str) -> str:
        """Abre incidente para a cadeira responsável quando o portão reprova um dia."""
        proc = self._roda(
            ["criar", titulo, "--incidente", "--cadeira", CADEIRA_DO_INCIDENTE, "--desc-stdin"],
            stdin=corpo,
        )
        if proc.returncode != 0:
            motivo = (proc.stderr.strip().splitlines() or ["sem retorno"])[0]
            raise Falha(5, f"tarefas criar saiu {proc.returncode}: {motivo}")
        return proc.stdout.strip() or "incidente aberto"


def titulo_do_incidente(dia: str) -> str:
    """Título canônico do incidente de reprovação no portão de corte."""
    return f"{oplog.ROTULO_BRUTO} {dia}: bruto reprovado no portão"


def corpo_do_incidente(v: Veredito) -> str:
    """Só contagem e prefixo de hash: o incidente nunca leva conteúdo do bruto."""
    a, f = v.contas["arquivo"], v.contas["fonte"]
    return (
        f"O bruto de {v.dia} não passou no portão do corte: {v.motivo}.\n\n"
        f"Arquivo: lidas={a['lidas']} legíveis={a['legiveis']} sem_interesse={a['sem_interesse']} "
        f"ilegíveis={a['ilegiveis']} bytes={a['bytes']} sha256={a['sha256'][:12]}\n"
        f"Fonte ({f['fonte_id']}): lidas={f['lidas']} entraram={f['entraram']} repetidas={f['repetidas']} "
        f"sem_interesse={f['sem_interesse']} perdidas={f['perdidas']} conta_fecha={f['conta_fecha']} "
        f"sha256={(f['sha256'] or '-')[:12]}\n"
        f"Originais distintas na telemetria: {v.contas['originais_gravadas']}\n\n"
        f"O arquivo fica no disco: só o timer corta, e só o que passa no portão. Ver `ops ler telemetria "
        f"corte-bruto` e `ops ler telemetria linhagem-ops`. Aberto por `corte-bruto` (timer das 01:20)."
    )


# --- a rodada ---------------------------------------------------------------------------------


def _linha(v: Veredito, idade: int, a: dict[str, Any] | None) -> str:
    detalhe = f"idade={idade}d" + (f" bytes={a['bytes']} sha256={a['sha256'][:12]}" if a else "")
    return f"corte-bruto {v.dia}: {v.acao} — {v.motivo} ({detalhe})"


def _grava_poda(caminho: Path, linhas: list[str]) -> bool:
    """Acrescenta ao `poda.log` com fsync; devolve False quando não gravou."""
    try:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        marca = datetime.now().astimezone().isoformat(timespec="seconds")
        with caminho.open("a", encoding="utf-8") as arq:
            arq.writelines(f"{marca} {linha}\n" for linha in linhas)
            arq.flush()
            os.fsync(arq.fileno())
    except OSError as exc:
        _erro_stderr(f"corte-bruto: poda.log não gravou ({exc.strerror})")
        return False
    return True


def _argumentos(argv: list[str]) -> tuple[bool, int | None]:
    seco, idade, args = False, None, list(argv)
    while args:
        arg = args.pop(0)
        if arg == "--seco":
            seco = True
        elif arg == "--mais-velhos-que":
            idade = int(args.pop(0))
        else:
            raise ValueError(arg)
    if idade is not None and not seco:
        raise ValueError("--mais-velhos-que só vale com --seco: o corte tem um prazo só")
    if idade is not None and idade < 0:
        raise ValueError("--mais-velhos-que pede inteiro não negativo")
    return seco, idade


def _relogio_fora_do_bruto(no_disco: dict[str, Any], hoje: date) -> str | None:
    if not no_disco:
        return None
    recente = max(no_disco)
    if 0 <= oplog.idade_em_dias(recente, hoje) <= BRUTO_PARADO_DIAS:
        return None
    return (
        f"o dia mais novo do bruto é {recente} e hoje é {hoje.isoformat()}: "
        "relógio ou porta fora do normal, não se corta sem saber"
    )


@dataclass(frozen=True, slots=True)
class OpcoesRodada:
    """Parâmetros operacionais de uma rodada de corte."""

    seco: bool = False
    maximo: int = MAX_DIAS_POR_RODADA
    diretorio: str | os.PathLike[str] | None = None
    saida: Callable[[str], object] = print
    poda_log: Path | None = None
    orcamento_s: float = ORCAMENTO_S
    hoje: date | None = None


class Rodada:
    """Placar de uma passada do corte e decisões sobre cada veredito do portão."""

    def __init__(
        self,
        api: ApiTelemetria,
        banco: LeitorTelemetria,
        tarefas: Tarefas | None,
        opcoes: OpcoesRodada,
    ) -> None:
        self.api = api
        self.banco = banco
        self.tarefas = tarefas
        self.seco = opcoes.seco
        self.maximo = opcoes.maximo
        self.diretorio = opcoes.diretorio
        self.saida = opcoes.saida
        self.poda_log = opcoes.poda_log
        self.orcamento_s = opcoes.orcamento_s
        self.cortados = self.retidos = self.reprovados = self.adiados = self.pior = self.falhas_seguidas = 0
        self.apagados: set[str] = set()
        self._abertos: set[str] | None = None
        self._inicio = time.monotonic()

    def emite(self, linha: str) -> bool:
        """Grava no `poda.log` primeiro e imprime depois."""
        gravou = True
        if not self.seco and self.poda_log is not None:
            gravou = _grava_poda(self.poda_log, [linha])
        try:
            self.saida(linha)
        except OSError as exc:
            _erro_stderr(f"corte-bruto: a saída falhou ({type(exc).__name__}); o poda.log tem a linha")
        return gravou

    def processa(self, dia: str, idade: int) -> bool:
        """Confere e decide um dia; devolve False quando a rodada deve parar."""
        if self.cortados >= self.maximo or time.monotonic() - self._inicio > self.orcamento_s:
            self.adiados += 1
            return True
        try:
            return self._processa(dia, idade)
        except Exception as exc:  # noqa: BLE001 — erro inesperado num dia não perde o rastro dos demais
            tipo = type(exc).__name__
            self.pior = _pior(self.pior, 5)
            if dia in self.apagados:
                v = Veredito(dia, CORTADO, f"conferido; erro depois da remocao [{tipo}]")
            else:
                self.retidos += 1
                v = Veredito(dia, RETIDO, f"erro_inesperado [{tipo}]")
            _erro_stderr(f"corte-bruto {dia}: {tipo}: {exc}")
            self.emite(_linha(v, idade, None))
            return True

    def _processa(self, dia: str, idade: int) -> bool:
        dados = oplog.conteudo_do_dia(dia, self.diretorio)
        if dados is None:
            return True
        try:
            v = portao(self.api, self.banco, dia, dados)
        except Falha as falha:
            self.retidos += 1
            self.falhas_seguidas += 1
            codigo = falha.codigo if falha.codigo in _CODIGOS_FALHA_VALIDOS else 5
            self.pior = _pior(self.pior, codigo)
            self.emite(_linha(Veredito(dia, RETIDO, f"telemetria_indisponivel [{falha.codigo}]"), idade, None))
            _erro_stderr(f"corte-bruto {dia}: {falha}")
            return falha.codigo not in FALHAS_GLOBAIS and self.falhas_seguidas < FALHAS_SEGUIDAS_MAX
        self.falhas_seguidas = 0
        if v.acao == REPROVADO:
            self._reprovado(v, idade)
            return True
        if v.acao == APROVADO:
            v = self._aprovado(v, idade)
        else:
            self.retidos += 1
        if not self.emite(_linha(v, idade, v.contas.get("arquivo"))):
            self.pior = _pior(self.pior, 5)
        return True

    def _marcar_apagada(self, dia: str, fonte_id: str) -> str:
        try:
            self.api.chamar("POST", f"/fontes/{fonte_id}/apagada")
        except Falha as falha:
            _erro_stderr(f"corte-bruto {dia}: corte feito mas POST /fontes/{fonte_id}/apagada falhou: {falha}")
            self.pior = _pior(self.pior, falha.codigo if falha.codigo in _CODIGOS_FALHA_VALIDOS else 5)
            return f"conferido; apagada_nao_registrada [{falha.codigo}]"
        return "conferido"

    def _aprovado(self, v: Veredito, idade: int) -> Veredito:
        a = v.contas["arquivo"]
        if self.seco:
            return Veredito(v.dia, "cortaria", v.motivo, v.contas)
        if not self.emite(_linha(Veredito(v.dia, "cortando", v.motivo), idade, a)):
            self.retidos += 1
            self.pior = _pior(self.pior, 5)
            return Veredito(v.dia, RETIDO, "poda_log_nao_gravou", v.contas)
        if oplog.remover_dia_conferido(v.dia, a["sha256"], self.diretorio):
            self.apagados.add(v.dia)
            self.cortados += 1
            motivo = self._marcar_apagada(v.dia, v.contas["fonte"]["fonte_id"])
            return Veredito(v.dia, CORTADO, motivo, v.contas)
        self.retidos += 1
        return Veredito(v.dia, RETIDO, "mudou_durante_a_conferencia", v.contas)

    def _reprovado(self, v: Veredito, idade: int) -> None:
        self.reprovados += 1
        self.pior = _pior(self.pior, 1)
        a = v.contas["arquivo"]
        if self.seco:
            self.emite(_linha(Veredito(v.dia, "reprovaria", v.motivo, v.contas), idade, a))
            return
        self.emite(_linha(v, idade, a))
        try:
            self.tarefas = self.tarefas or Tarefas()
            if self._abertos is None:
                self._abertos = self.tarefas.titulos_abertos()
            titulo = titulo_do_incidente(v.dia)
            if titulo in self._abertos:
                situacao = "já aberto"
            else:
                self.tarefas.abrir_incidente(titulo, corpo_do_incidente(v))
                self._abertos.add(titulo)
                situacao = "aberto"
        except Falha as falha:
            _erro_stderr(f"corte-bruto {v.dia}: incidente não aberto: {falha}")
            self.pior = _pior(self.pior, falha.codigo)
            situacao = "NÃO aberto"
        self.emite(f"corte-bruto {v.dia}: incidente {situacao}")


def _ler_parametros_rodada(argv: list[str]) -> tuple[bool, int | None, int, float]:
    seco, idade_de_ensaio = _argumentos(argv)
    maximo = int(os.environ.get("CORTE_MAX_DIAS") or MAX_DIAS_POR_RODADA)
    orcamento = float(os.environ.get("CORTE_ORCAMENTO_S") or ORCAMENTO_S)
    if not (math.isfinite(orcamento) and orcamento >= 0 and maximo >= 0):
        raise ValueError(
            f"CORTE_MAX_DIAS e CORTE_ORCAMENTO_S pedem número finito, não negativo "
            f"(vieram {maximo} e {orcamento:g})"
        )
    return seco, idade_de_ensaio, maximo, orcamento


def _rodar(rodada: Rodada, hoje: date, idade_de_ensaio: int | None, maximo: int, orcamento: float) -> int:
    seco, diretorio_ = rodada.seco, rodada.diretorio
    if not seco:
        voltaram, presas = oplog.devolver_sobras_do_corte(diretorio_)
        for dia in voltaram:
            rodada.emite(
                f"corte-bruto {dia}: devolvido — sobra de corte interrompido, o arquivo voltou ao nome do dia"
            )
        for dia, porque in presas:
            rodada.pior = _pior(rodada.pior, 5)
            rodada.emite(f"corte-bruto {dia}: sobra presa — {porque}")
    no_disco = oplog.dias_no_disco(diretorio_)
    parado = _relogio_fora_do_bruto(no_disco, hoje)
    if parado:
        _erro_stderr(f"corte-bruto: {parado}")
        return _pior(rodada.pior, 5)
    limite = oplog.CORTE_DIAS if idade_de_ensaio is None else idade_de_ensaio
    candidatos = oplog.dias_mais_velhos_que(limite, hoje, diretorio_)
    sem_link = oplog.sondar_hardlink(diretorio_) if candidatos else None
    if sem_link:
        rodada.pior = _pior(rodada.pior, 5)
        rodada.emite(f"corte-bruto: sem hardlink no diretório do bruto ({sem_link}); nenhum dia foi conferido")
        candidatos_a_conferir: list[str] = []
    else:
        candidatos_a_conferir = candidatos
    for dia in candidatos_a_conferir:
        if not rodada.processa(dia, oplog.idade_em_dias(dia, hoje)):
            break
    if rodada.adiados:
        rodada.emite(
            f"corte-bruto: {rodada.adiados} dia(s) ficam para a próxima rodada "
            f"(máximo {maximo} cortes e {orcamento:g}s por rodada)"
        )
    rodada.emite(
        f"corte-bruto {'ensaio' if seco else 'ok'} — candidatos={len(candidatos)} "
        f"cortados={rodada.cortados} retidos={rodada.retidos} reprovados={rodada.reprovados} · "
        f"prazo={limite}d · no disco={len(no_disco)} dias"
    )
    return rodada.pior


def main(
    argv: list[str],
    *,
    api: ApiTelemetria | None = None,
    banco: LeitorTelemetria | None = None,
    tarefas: Tarefas | None = None,
    opcoes: OpcoesRodada | None = None,
) -> int:
    """Ponto de entrada de `bin/_infra/corte-bruto`."""
    base = opcoes or OpcoesRodada()
    if any(a in ("-h", "--help", "--ajuda") for a in argv):
        base.saida(USO)
        return 0
    try:
        seco, idade_de_ensaio, maximo, orcamento = _ler_parametros_rodada(argv)
    except (IndexError, ValueError) as exc:
        _erro_stderr(f"corte-bruto: {exc}\n{USO}" if str(exc) else USO)
        return 2
    try:
        if api is None or banco is None:
            cfg = telemetria_porta.carregar_config()
            api = api or ClienteTelemetria(cfg)
            banco = banco or BancoTelemetriaLeitura(cfg)
    except Falha as falha:
        _erro_stderr(f"corte-bruto: {falha}")
        return falha.codigo
    hoje = base.hoje or oplog.hoje_local()
    efetivas = OpcoesRodada(
        seco=seco,
        maximo=maximo,
        diretorio=base.diretorio,
        saida=base.saida,
        poda_log=base.poda_log or raizes.instancia() / "var" / "log" / "poda.log",
        orcamento_s=orcamento,
        hoje=hoje,
    )
    rodada = Rodada(api, banco, tarefas, efetivas)
    try:
        return _rodar(rodada, hoje, idade_de_ensaio, maximo, orcamento)
    except Exception as exc:  # noqa: BLE001 — traceback sairia 1, que aqui quer dizer dia reprovado
        _erro_stderr(f"corte-bruto: {type(exc).__name__}: {exc}")
        return _pior(rodada.pior, 5)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
