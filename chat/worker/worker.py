#!/usr/bin/env python3
"""Worker do chat — o lado VERBO do giro (card 458, fatia B-1).

Roda no HOST, sob systemd --user, porque verbo assume o host inteiro: `claude`
em ~/.local/bin, `monta-sessao`, $PLATAFIRMA_INSTANCIA/var/fitas, o PATH da release. Precedente pago
e medido no mesmo repo: controle/compose.yaml:1-13 conta que por em container o
lado que chama verbo deixou 5 dos 8 blocos indisponiveis.

Ele NUNCA fala Matrix. Le job pendente do journal, chama o verbo, bate heartbeat
e devolve o resultado ao journal. Quem poe qualquer coisa na sala e o receptor.

Contrato do verbo (fixado por claudinho-TI, identico no card 459):
    chamada : chat despachar --cadeira <slug> --fita <id-ou-vazio> [--silencioso]
              [--modelo <alias>] [--esforco <nivel>]
              corpo da mensagem em stdin
    stdout  : UMA linha JSON
              {"estado":"ok|erro|cota|timeout","texto":"...","id_fita":"...",
               "detalhe":"...","reiniciada":true|false}
    stderr  : uma linha JSON por passo do stream — e o que o watchdog observa
    exit    : 0 sempre que houver JSON valido em stdout

Enquanto o card 459 nao mergeia, `CHAT_VERBO` aponta para o duble ao lado.

FILA POR SALA, PARALELISMO ENTRE SALAS: uma thread por sala com giro pendente,
que consome a fila daquela sala em ordem e morre quando ela esvazia. A ordem
dentro da sala e do `reivindica` (um em curso por sala, por transacao); o
paralelismo vem de haver varias salas, nao de haver varias threads por sala.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from comum import giro as giro_db, journal, rituais  # noqa: E402

# Watchdog de SEGUNDA ordem sobre o silencio do stream. O de primeira ordem e do
# proprio verbo: bin/chat tem `SILENCIO_S = 240` e, ao estourar, mata o grupo do
# motor e AINDA IMPRIME o contrato — inclusive o `id_fita`, que na primeira
# mensagem de uma sala e o unico registro da fita recem-aberta.
#
# Por isso 300 e nao 240: iguais, o worker SIGTERMa o verbo antes de ele imprimir,
# e o id da fita nova se perde — a proxima mensagem abriria outra fita e o dono
# perderia o contexto sem nada dizer. A margem e a mesma disciplina que o receptor
# ja aplica sobre o worker (270 contra 240): anel de fora sempre depois do de
# dentro. Medido em 15/08: PF_CHAT_SILENCIO=240 em bin/chat:41.
STREAM_MUDO_S = float(os.environ.get("CHAT_STREAM_MUDO_S", "300"))
# Vigia de ultima instancia, so para o caso de o verbo ignorar o SIGTERM e
# continuar produzindo stream para sempre. Desligado por padrao.
TETO_ABSOLUTO_S = float(os.environ.get("CHAT_TETO_ABSOLUTO_S", "0"))
INTERVALO_RONDA = float(os.environ.get("CHAT_INTERVALO_RONDA", "2"))
VERBO = os.environ.get("CHAT_VERBO", "chat")
# Quantos nomes de tool a nota de progresso lembra. Janela curta de proposito: a
# nota diz o que o giro ESTA fazendo, nao o historico dele.
TOOLS_LEMBRADAS = int(os.environ.get("CHAT_TOOLS_LEMBRADAS", "4"))
GRACA_KILL_S = 10.0
# Fallback deterministico do criterio 17: a cada N giros a fita ancora a mesa,
# tenha ou nao havido compactacao. Existe porque o rotulo do evento de
# compactacao e formato de CLI, e formato de CLI muda; contador nao.
GIROS_POR_ANCORA = int(os.environ.get("CHAT_GIROS_POR_ANCORA", "10"))
# O verbo `mesa` pelo caminho logico (symlink `current/harness`), sem realpath:
# assim acompanha promocoes de `platafirma-harness` sem apontar para arvore expurgada (DT 4695).
MESA = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "bin", "mesa")

log_trava = threading.Lock()


def log(msg: str) -> None:
    with log_trava:
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


class Giro:
    """Uma execucao do verbo, com o watchdog em volta dela."""

    def __init__(self, con, job) -> None:
        self.con = con
        self.job = job
        self.ultimo_sinal = time.monotonic()
        self.saida: list[str] = []
        self.passos = 0
        self.tools: list[str] = []
        self.compactou = False
        self.trava = threading.Lock()

    def _le_stdout(self, fluxo) -> None:
        for linha in fluxo:
            self.saida.append(linha)
        fluxo.close()

    def _le_stderr(self, fluxo) -> None:
        """Cada linha do stream e um sinal de vida, e uma delas e a fronteira de
        compactacao.

        O conteudo do passo continua NAO subindo a sala: o que se le aqui e
        rotulo (`passo`) e NOME de tool, e o que isso produz e uma nota efemera
        de uma linha. Raciocinio intermediario nao atravessa por esta porta —
        texto do modelo, argumento de tool e retorno de tool ficam todos de fora.
        """
        for linha in fluxo:
            with self.trava:
                self.ultimo_sinal = time.monotonic()
                self.passos += 1
            texto = linha.strip()
            if not texto.startswith("{"):
                continue
            try:
                passo = json.loads(texto)
            except json.JSONDecodeError:
                continue
            if not isinstance(passo, dict):
                continue
            if passo.get("passo") == "compactou":
                with self.trava:
                    self.compactou = True
            nomes = [n for n in (passo.get("tools") or []) if isinstance(n, str)]
            if nomes:
                with self.trava:
                    self.tools.extend(nomes)
                    del self.tools[:-TOOLS_LEMBRADAS]
        fluxo.close()

    def instantaneo(self) -> str:
        """O que o receptor tem para mostrar. JSON, e nao frase pronta: quem
        escreve para a sala e o lado que fala Matrix, e so ele."""
        with self.trava:
            return json.dumps(
                {"passos": self.passos, "tools": list(self.tools)},
                ensure_ascii=False,
            )

    def executa(self) -> dict:
        cmd = [
            VERBO, "despachar",
            "--cadeira", self.job["cadeira"],
            "--fita", self.job["id_fita"] or "",
        ]
        if self.job.get("silencioso"):
            cmd.append("--silencioso")
        # Parametro de giro que a sala pediu (comando `pf` da recepcao). Ausente,
        # nao se passa flag nenhuma: o default e do verbo, e mandar o default
        # explicito aqui esconderia no argv uma escolha que ninguem fez.
        pref = journal.preferencias_da_sala(self.con, self.job["sala"])
        if pref.get("modelo"):
            cmd += ["--modelo", pref["modelo"]]
        if pref.get("esforco"):
            cmd += ["--esforco", pref["esforco"]]
        try:
            # start_new_session: o verbo vira lider do proprio grupo de
            # processos. Sem isso, matar o pendurado deixa `claude` vivo — foi
            # a mesma armadilha que o ops-mcp ja pagou com os.killpg.
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
        except FileNotFoundError:
            return {"estado": journal.ERRO,
                    "detalhe": f"o verbo `{VERBO}` nao esta no PATH do worker."}
        except OSError as erro:
            return {"estado": journal.ERRO,
                    "detalhe": f"nao consegui invocar o verbo ({type(erro).__name__})."}

        threading.Thread(target=self._le_stdout, args=(proc.stdout,), daemon=True).start()
        threading.Thread(target=self._le_stderr, args=(proc.stderr,), daemon=True).start()

        try:
            proc.stdin.write(self.job["corpo"])
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

        motivo = self._vigia(proc)
        proc.wait()
        time.sleep(0.2)  # deixa as threads de leitura drenarem o que sobrou

        if motivo:
            return {"estado": journal.TIMEOUT, "detalhe": motivo}
        return self._resultado(proc.returncode)

    def _vigia(self, proc) -> str:
        """Fica de olho enquanto o verbo trabalha. Devolve o motivo da morte,
        ou string vazia se ele terminou sozinho."""
        comeco = time.monotonic()
        timeout_declarado = float(self.job.get("timeout") or os.environ.get("PF_TIMEOUT", 0) or 0)
        limite_mudo = max(STREAM_MUDO_S, timeout_declarado)
        while proc.poll() is None:
            time.sleep(1.0)
            with self.trava:
                mudo = time.monotonic() - self.ultimo_sinal
            if mudo > limite_mudo:
                self._mata(proc)
                return (f"Sem evento no stream do verbo por {int(mudo)}s "
                        f"(teto de {int(limite_mudo)}s).")
            if TETO_ABSOLUTO_S and time.monotonic() - comeco > TETO_ABSOLUTO_S:
                self._mata(proc)
                return f"O giro passou do teto absoluto de {int(TETO_ABSOLUTO_S)}s."
            # Batida no journal: e o que o vigia do receptor observa. Se ela
            # falhar, este giro ja foi condenado la — parar de trabalhar nele e
            # o certo, porque o dono ja leu o erro na sala.
            if not journal.bate(self.con, self.job["id"], self.instantaneo()):
                self._mata(proc)
                return "condenado"
        return ""

    def _mata(self, proc) -> None:
        """Mata o GRUPO, nao o processo: `claude` roda filhos, e SIGTERM so no
        lider deixa neto vivo segurando o pipe."""
        try:
            grupo = os.getpgid(proc.pid)
        except ProcessLookupError:
            return
        for sinal, espera in ((signal.SIGTERM, GRACA_KILL_S), (signal.SIGKILL, 2.0)):
            try:
                os.killpg(grupo, sinal)
            except ProcessLookupError:
                return
            fim = time.monotonic() + espera
            while time.monotonic() < fim:
                if proc.poll() is not None:
                    return
                time.sleep(0.2)

    def _resultado(self, codigo: int | None) -> dict:
        """Ultima linha de stdout que seja JSON com `estado` — o contrato manda
        UMA linha, e ler a ultima valida tolera ruido antes dela sem inventar
        significado nenhum."""
        for linha in reversed(self.saida):
            linha = linha.strip()
            if not linha.startswith("{"):
                continue
            try:
                dado = json.loads(linha)
            except json.JSONDecodeError:
                continue
            if isinstance(dado, dict) and "estado" in dado:
                estado = str(dado.get("estado") or "").lower()
                if estado not in journal.TERMINAIS:
                    return {"estado": journal.ERRO,
                            "detalhe": f"o verbo devolveu estado desconhecido `{estado}`."}
                return {
                    "estado": estado,
                    "texto": str(dado.get("texto") or ""),
                    "detalhe": str(dado.get("detalhe") or ""),
                    "id_fita": str(dado.get("id_fita") or ""),
                    "reiniciada": bool(dado.get("reiniciada")),
                }
        return {"estado": journal.ERRO,
                "detalhe": f"o verbo saiu com codigo {codigo} e sem JSON valido em stdout."}


def fecha_slot(cadeira: str, id_fita: str) -> None:
    """`mesa fita fecha --id <id>` depois do ritual (contrato do slot, passo 4).

    So limpa se o id ainda for o corrente — o proprio verbo faz o compare. Fita
    ja substituida pela nova nao se fecha aqui, e isso e o desejado: fechar
    apagaria o slot da fita VIVA.
    """
    if not id_fita:
        return
    try:
        subprocess.run(
            [MESA, "fita", "fecha", "--id", id_fita],
            env={**os.environ, "PF_CADEIRA": cadeira},
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as erro:
        log(f"nao consegui fechar o slot da fita {id_fita}: {erro!r}")


def depois_do_giro(con, job, giro) -> None:
    """O que o giro deixa para tras: aviso na sala, ancora de mesa, slot fechado.

    Roda DEPOIS de `conclui`, e de proposito fora dele: nada aqui pode derrubar o
    fechamento do giro, que e o que o dono espera na sala.
    """
    sala, cadeira = job["sala"], job["cadeira"]

    if job.get("silencioso"):
        # Ritual de encerramento: a fita morreu, o slot dela sai. Ancora nao
        # fecha slot nenhum — a fita dela continua viva.
        if str(job["event_id"]).startswith(f"pf!{journal.RITUAL}:"):
            fecha_slot(cadeira, job["id_fita"] or "")
        return

    if giro is not None and giro.compactou:
        journal.avisa(con, sala, (
            "**A janela de contexto foi compactada.** O comeco desta conversa saiu "
            "da memoria do motor; o que estava na mesa continua valendo."
        ))
        journal.enfileira_silencioso(
            con, sala=sala, cadeira=cadeira,
            id_fita=journal.fita_da_sala(con, sala),
            corpo=rituais.ANCORA, marca=journal.ANCORA,
        )
        journal.zera_giros(con, sala)
        return

    quantos = journal.conta_giro(con, sala)
    if quantos and GIROS_POR_ANCORA and quantos % GIROS_POR_ANCORA == 0:
        journal.enfileira_silencioso(
            con, sala=sala, cadeira=cadeira,
            id_fita=journal.fita_da_sala(con, sala),
            corpo=rituais.ANCORA_POR_CONTAGEM, marca=journal.ANCORA,
        )
        log(f"sala {sala}: {quantos} giros — ancora de mesa enfileirada")


def _reivindica_proximo(con: object, sala: str, parar: threading.Event | None) -> dict | None:
    if parar is not None and parar.is_set():
        return None
    return journal.reivindica(con, sala)


def atende_sala(
    sala: str,
    vivas: set,
    trava: threading.Lock,
    parar: threading.Event | None = None,
) -> None:
    con = journal.abre()
    try:
        while True:
            job = _reivindica_proximo(con, sala, parar)
            if job is None:
                return
            log(f"giro {job['id']} tomado: sala={sala} cadeira={job['cadeira']}")
            comeco = time.monotonic()
            giro = Giro(con, job)

            silencioso = bool(job.get("silencioso"))
            fita_previa = (job.get("id_fita") or journal.fita_da_sala(con, sala) or "").strip()
            seq = journal.giros_da_sala(con, sala) + 1

            # Evento 1: Prompt do dono — gravado assim que o giro e tomado (se fita ja conhecida)
            if not silencioso and fita_previa:
                giro_db.grava_giro_async(
                    fita_id=fita_previa,
                    seq=seq,
                    prompt_texto=job["corpo"],
                    cadeira=job["cadeira"],
                )

            try:
                fim = giro.executa()
            except Exception as erro:  # nunca deixa o job preso em curso
                fim = {"estado": journal.ERRO,
                       "detalhe": f"o worker falhou no giro ({type(erro).__name__})."}
                log(f"giro {job['id']} estourou no worker: {erro!r}")
            if fim.get("detalhe") == "condenado":
                log(f"giro {job['id']} ja condenado pelo receptor — resultado descartado")
                continue
            venceu = journal.conclui(
                con, job["id"],
                estado=fim["estado"],
                texto=fim.get("texto", ""),
                detalhe=fim.get("detalhe", ""),
                id_fita=fim.get("id_fita", ""),
                reiniciada=fim.get("reiniciada", False),
            )
            log(f"giro {job['id']} fechou como {fim['estado']} em "
                f"{time.monotonic() - comeco:.1f}s ({giro.passos} passos)"
                + ("" if venceu else " — descartado, o vigia chegou antes"))
            if venceu:
                fita_final = (fim.get("id_fita") or fita_previa).strip()
                if not silencioso and fita_final:
                    # Se a fita nao era conhecida antes (giro 1), grava prompt + resposta juntos;
                    # se ja era conhecida, grava a resposta (o prompt ja foi disparado no inicio).
                    if not fita_previa:
                        giro_db.grava_giro_async(
                            fita_id=fita_final,
                            seq=seq,
                            prompt_texto=job["corpo"],
                            resposta_texto=fim.get("texto", ""),
                            cadeira=job["cadeira"],
                        )
                    else:
                        giro_db.grava_giro_async(
                            fita_id=fita_final,
                            seq=seq,
                            resposta_texto=fim.get("texto", ""),
                            cadeira=job["cadeira"],
                        )

                try:
                    depois_do_giro(con, job, giro)
                except Exception as erro:
                    log(f"giro {job['id']}: rastro pos-giro falhou: {erro!r}")
    finally:
        con.close()
        with trava:
            vivas.discard(sala)


def _instalar_sinais_parada(parar: threading.Event) -> None:
    if threading.current_thread() is not threading.main_thread():
        return

    def _tratar_sinal(signum: int, _frame: object) -> None:
        if not parar.is_set():
            log(f"sinal {signum} recebido — drenando giros em voo antes de encerrar")
            parar.set()

    for sig_nome in ("SIGTERM", "SIGHUP", "SIGINT"):
        sig = getattr(signal, sig_nome, None)
        if sig is not None:
            signal.signal(sig, _tratar_sinal)


def _aguardar_vivas(vivas: set[str], trava: threading.Lock) -> None:
    while True:
        with trava:
            if not vivas:
                return
        time.sleep(0.2)


def ronda(uma_volta: bool = False) -> None:
    con = journal.abre()
    vivas: set[str] = set()
    trava = threading.Lock()
    parar = threading.Event()
    _instalar_sinais_parada(parar)
    log(f"worker de pe — verbo `{VERBO}`, stream mudo em {int(STREAM_MUDO_S)}s")
    try:
        while not parar.is_set():
            try:
                for sala in journal.salas_pendentes(con):
                    if parar.is_set():
                        break
                    with trava:
                        if sala in vivas:
                            continue
                        vivas.add(sala)
                    threading.Thread(
                        target=atende_sala, args=(sala, vivas, trava, parar), daemon=False
                    ).start()
            except Exception as erro:
                log(f"falha na ronda: {erro!r}")
            if uma_volta:
                break
            parar.wait(INTERVALO_RONDA)
        _aguardar_vivas(vivas, trava)
    finally:
        con.close()


if __name__ == "__main__":
    ronda(uma_volta="--uma-volta" in sys.argv)
