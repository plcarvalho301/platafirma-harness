#!/usr/bin/env bash
# infra — OPERA o serviço e a máquina em que ele roda
# capacidade: operacao
# dono: ti
# componente: componente:verbo-ops
# use para: SEMPRE que for subir, reiniciar, derrubar ou remover serviço, «reinicia a unit», «sobe a stack»; construir e baixar imagem; alterar configuração; fazer backup; limpar disco; logs do contêiner, cron, VRAM e disco, «os logs do contêiner», «quanto de VRAM está ocupado?»
# atos: estado (leitura, operacao), saude (leitura, operacao), logs (leitura, operacao), restart (escrita, operacao), remover (escrita, operacao), unit-env (escrita, operacao), cache (escrita, operacao), imagens (leitura, operacao), hardware (leitura, operacao), limites (leitura, operacao), gpu (leitura, operacao), backup (leitura, operacao), up (escrita, operacao), down (escrita, operacao), ps (leitura, operacao), config (leitura, operacao), pull (escrita, operacao), build (escrita, operacao), testar (escrita, operacao), limpeza (escrita, operacao), agenda (escrita, operacao), units (escrita, operacao), ambiente (escrita, operacao), ingress (escrita, operacao), sobreposicao (escrita, operacao), medir (leitura, operacao), pecas (leitura, operacao), rodar (escrita, operacao)
# forma: log
# cauda: sim
# classe: B
# consome: porta@ops-log
# ambiente: DOCKER_HOST[=unix:///run/user/<uid>/docker.sock] porta · XDG_RUNTIME_DIR[=/run/user/<uid>] porta · DBUS_SESSION_BUS_ADDRESS[=unix:path=$XDG_RUNTIME_DIR/bus] porta (os dois só quando ausentes) · INFRA_OPS_HEALTH[=http://127.0.0.1:8010/health] porta · INFRA_RAPL[=/sys/class/powercap/intel-rapl:0/energy_uj] porta · INFRA_CPUINFO[=/proc/cpuinfo] porta · INFRA_MEMINFO[=/proc/meminfo] porta · INFRA_PRESSAO_MEMORIA[=/proc/pressure/memory] porta (medir ram) · INFRA_SLICE_EVENTS[=memory.events do slice da conta] porta (medir ram) · INFRA_FOSSIL_IDADE_H[=24] porta (limpeza fossil: horas de vida do contêiner sem label de projeto) · LONGJOB_LOGDIR[=$PLATAFIRMA_INSTANCIA/var/log/jobs] porta (limpeza fossil: onde o evento de fim do job é gravado) · INFRA_UNIT_AUTO[=porta] porta · INFRA_BACKUPS[=$AQUI/../registro/backups.json] porta · INFRA_CRONTAB_SCRIPT[=$PLATAFIRMA_RELEASE/core/deploy/instala-crontab.sh] porta · INFRA_UNITS_SCRIPT[=$PLATAFIRMA_RELEASE/core/deploy/instala-units.sh] porta · INFRA_INGRESS_FONTE[=$PLATAFIRMA_RELEASE/core/deploy/cloudflared-config.yml] porta · INFRA_INGRESS_COPIA[=$PLATAFIRMA_INSTANCIA/deploy/tuneis/cloudflared.yml] porta · INFRA_INGRESS_CONTEINER[=cloudflared] porta · INFRA_INGRESS_ESPERA[=5] porta (ingress: segundos até conferir o contêiner de pé) · OPS_LOG_DIR[=$PLATAFIRMA_INSTANCIA/var/log/ops] porta (saude: lido por lib/oplog, o bruto contra o teto) · INFRA_PECAS[=$AQUI/../registro/pecas.json] porta (pecas, rodar) · PF_CADEIRA e PF_SESSAO porta (rodar: a bancada da sessão, a mesma escolha de acervo exportar) · PF_SUJEITO[obrigatória em up|down|pull|build|rodar] porta (sem fallback; entra na linha de log do ato quando presente) · PLATAFIRMA_INSTANCIA, PF_RELEASE_RAIZ, PLATAFIRMA_RELEASE (lib/raizes.sh)
# depende: docker · systemctl --user · curl · diff (ingress) · jq (cache, limites) · nvidia-smi (cache ver, hardware, gpu) · ps (limites) · python3 · lib/oplog (saude: `python3 -m oplog teto`, o bruto contra o teto do corte) · bin/_release/stack (ajudante de up/down/ps/config/pull/build, ao lado deste bin) · bin/_infra/limpeza-logs, bin/_infra/limpeza-quarentena, bin/_infra/limpeza-fossil e bin/_infra/imagens (ajudantes de limpeza e imagens) · bin/_infra/medir-rede, bin/_infra/medir-ram, bin/_infra/medir-vram, bin/_infra/medir-cpu e bin/_infra/eixos.py (medir rede, ram, vram e cpu) · journalctl --user (medir ram: a morte por limite das units) · bin/_infra/sinal (medir rede: a medida da porta) · nvidia-smi (medir vram) · o script declarado em INFRA_CRONTAB_SCRIPT (agenda) · o script declarado em INFRA_UNITS_SCRIPT (units) · bin/_infra/rodar-peca.py, bin/_acervo/exportar e git (pecas, rodar: o registro, a bancada, o python do rag, o banco pelo cofre e a comparação com origin/main)
# escreve: ambiente=core.hooksPath dos clones da bancada, symlinks de unit e texto de arranque nao rastreado (aplicar, por deploy-harness/instalar) · restart=contêiner/unit reiniciado (efeito, não arquivo) · remover=contêiner ou rede avulsa removida (a inspeção guardada antes em var/log/infra/removidos), unit transitória tirada da lista (reset-failed) ou unit da conta parada, desabilitada e com o arquivo movido para var/quarentena · unit-env=drop-in systemd ($HOME/.config/systemd/user/<unit>.service.d/zz-infra-env.conf) · cache=VRAM descarregada e cache local podado (vram, disco) · up/down/pull/build=contêineres e imagens da stack, via bin/_release/stack · testar=contêiner efêmero de cada serviço do perfil teste (run --rm) e as dependências dele que não estavam de pé, via bin/_release/stack · limpeza=arquivos de log/quarentena da instância apagados, imagens Docker fora de produção podadas (imagens) e cache de build/uv podado (cache); fossil=contêiner sem label de projeto removido (logs e inspeção guardados antes em var/log/infra/removidos) e unit platafirma-job-* falha tirada da lista (reset-failed) depois do evento de fim gravado no log do job · agenda=crontab do sistema (aplicar) · units=symlink das units da instância em ~/.local/share/systemd/user e daemon-reload (aplicar) · ingress=cópia da instância do ingress do túnel (deploy/tuneis/cloudflared.yml, com a anterior ao lado em .anterior) e reinício do contêiner cloudflared · sobreposicao=compose.override.yaml da instância apagado (deploy/<stack>/, a cópia guardada antes em var/log/infra/removidos; nenhum contêiner tocado) · rodar=o que a peça declarada grava (a peça casa grava no banco do acervo) · estado/saude/logs/ps/config/backup/hardware/limites/gpu/medir=nada · imagens=nada · pecas=nada
# substitui: docker ps/restart/logs direto · systemctl --user status/restart/cat direto · deploy <stack> up|down|ps|config|pull|build · sudo rm da sobreposição compose.override.yaml de uma stack · crontab -e a mão · cp à mão do ingress versionado para deploy/tuneis/cloudflared.yml da instância + docker restart do cloudflared · ops-log-prune e quarentena-prune (movidos para bin/_infra/, atos de infra)
# rotulo: medir=Medir rede
# volta: medir=sim — só lê
# rotulo: limpeza --fossil=Limpar o fóssil do host
# volta: limpeza --fossil=nao
# (face, rotulo e volta. Um ato único, `medir <eixo>`, com `rede`, `ram`, `vram` e
#  `cpu`. A gramática do conferidor aceita um rótulo por ato, não por eixo: a linha acima fica a da rede, e `infra medir
#  <eixo> --help` diz o rótulo de cada eixo (Medir rede, Medir RAM, Medir VRAM, Medir processamento). O `infra` mede e não
#  grava a série: quem a grava é a sonda, pela `metrica`. A limpeza de fóssil declara o texto de controle por modo, porque
#  os modos diferem na volta: ela não volta (o contêiner removido não se recria, e do job tirado da lista fica o evento
#  de fim no log do job, não a unit; decisão do dono, 19/10/2026, #3103). logs, quarentena e jobs não declaram texto.)
# Encapsula as três pegadinhas conhecidas: DOCKER_HOST rootless, restart que
# mata a própria chamada, e alvo que pode ser contêiner ou unit de usuário.
set -euo pipefail

AQUI="${AQUI:-$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/..}"
. "$AQUI/../lib/raizes.sh"
. "$AQUI/_ops/_comum.sh"

STACK_AJUDANTE="$AQUI/_release/stack"
LIMPEZA_LOGS="$AQUI/_infra/limpeza-logs"
LIMPEZA_QUARENTENA="$AQUI/_infra/limpeza-quarentena"
LIMPEZA_FOSSIL="$AQUI/_infra/limpeza-fossil"
IMAGENS_AJUDANTE="$AQUI/_infra/imagens"
MEDIR_REDE="$AQUI/_infra/medir-rede"
MEDIR_RAM="$AQUI/_infra/medir-ram"
MEDIR_VRAM="$AQUI/_infra/medir-vram"
MEDIR_CPU="$AQUI/_infra/medir-cpu"
CRONTAB_SCRIPT="${INFRA_CRONTAB_SCRIPT:-$PLATAFIRMA_RELEASE/core/deploy/instala-crontab.sh}"
UNITS_SCRIPT="${INFRA_UNITS_SCRIPT:-$PLATAFIRMA_RELEASE/core/deploy/instala-units.sh}"
AMBIENTE_SCRIPT="${INFRA_AMBIENTE_SCRIPT:-$PLATAFIRMA_RELEASE/harness/deploy-harness/instalar}"

export DOCKER_HOST="${DOCKER_HOST:-unix:///run/user/$(id -u)/docker.sock}"
# systemctl --user e systemd-run --user falam com o bus da conta. Pelo wrapper, runuser, cron
# ou pelo release, o ambiente chega sem XDG_RUNTIME_DIR: `systemctl --user cat` sai 1 com
# 'Failed to connect to bus', a unit não é achada e o restart não acontece (medido 15/09).
# Os dois só são definidos quando ausentes; valor que já veio no ambiente vence — salvo o
# herdado de OUTRA conta (runuser/su sem -l levam o XDG de quem chamou, ex. /run/user/0, onde
# esta conta não entra): diretório que existe e não é desta conta é trocado, e o DBUS que
# aponta para dentro dele sai junto.
if [ -n "${XDG_RUNTIME_DIR:-}" ] && [ -d "$XDG_RUNTIME_DIR" ] && [ ! -O "$XDG_RUNTIME_DIR" ]; then
  case "${DBUS_SESSION_BUS_ADDRESS:-}" in *"$XDG_RUNTIME_DIR"*) unset DBUS_SESSION_BUS_ADDRESS ;; esac
  unset XDG_RUNTIME_DIR
fi
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
OPS_HEALTH="${INFRA_OPS_HEALTH:-http://127.0.0.1:8010/health}"

. "$AQUI/../lib/ajuda/servir.sh"

VERBO_ATUAL="${VERBO_ATUAL:-ops}"
ATO_ATUAL="${ATO_ATUAL:-estado}"

uso_texto() {
  ( ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-estado}" ) || true
}

uso() {
  uso_texto
  exit 2
}

# `infra medir <eixo> --help`: o ato de eixo declara no cabeçalho e repete aqui a face, o rótulo e a volta (spec
# eixos-do-host R1). Sai 0: pedir ajuda não é erro de uso.
ajuda_medir_rede() {
  cat <<'FIM'
uso: infra medir rede [--json]

Mede a rede do host: as conexões de cada um dos três túneis (ops, recuperacao, wiki) com a borda da Cloudflare, as
reconexões desde a partida do processo e, no ops, a porta pelo endereço público ao lado do tempo que ela mesma registrou.
Sai o JSON do eixo (--json) ou a frase gerada dele. Só lê: não grava série e não reinicia túnel. Medida não reprova: o
número, por alto que seja, sai 0.

face: Operação
rotulo: Medir rede
volta: sim — só lê

exit: 0 lido · 2 uso · 3 dependência ausente · 5 não consegui olhar (a fonte não respondeu; o JSON diz qual)
FIM
}

ajuda_medir_ram() {
  cat <<'FIM'
uso: infra medir ram [--json] [--janela <segundos>] [--sem-mortes]

Mede a memória do host: o uso real (o que o kernel não devolve), o cache que ele devolve e o total da máquina, cada um
em campo próprio e nunca somados, a pressão de memória do kernel (10, 60 e 300 s), os maiores consumidores pela chave de
serviço <stack>/<serviço> (o que não resolve sai como desvio) e as mortes por limite na janela (1 h por padrão). Sai o JSON
do eixo (--json) ou a frase gerada dele. Só lê: não grava série. Medida não reprova: o número, por alto que seja, sai 0.

face: Operação
rotulo: Medir RAM
volta: sim — só lê

exit: 0 lido · 2 uso · 3 dependência ausente · 5 não consegui olhar (a fonte não respondeu; o JSON diz qual)
FIM
}

ajuda_medir_vram() {
  cat <<'FIM'
uso: infra medir vram [--json]

Mede a VRAM do host: a memória em uso e a total da placa e a ocupação de SM dela, e, de cada processo de computação,
a memória que ele reservou e a ocupação de SM dele (uma amostra do nvidia-smi pmon), cada número no seu campo. O processo
é resolvido pelo cgroup para a chave <stack>/<serviço>; o que não resolve sai como desvio com o motivo, com pid e linha
de comando. A soma dos processos não é o total da placa e não se grava como tal. Processo gráfico não aparece: o driver só
lista processo de computação. Só lê: não grava série e não descarrega modelo. Medida não reprova.

face: Operação
rotulo: Medir VRAM
volta: sim — só lê

exit: 0 lido · 2 uso · 3 dependência ausente · 5 não consegui olhar (a fonte não respondeu; o JSON diz qual)
FIM
}

ajuda_medir_cpu() {
  cat <<'FIM'
uso: infra medir cpu [--json]

Mede o processamento do host: as threads em uso (uma amostra de 1 s) contra as threads da máquina, a carga média, a
pressão de CPU do kernel e o consumo por chave de serviço, na mesma régua. Processo que não resolve para uma chave sai
como desvio com o motivo, agrupado, com o pid e a linha de comando do mais pesado. Só lê: não grava série. Medida não
reprova: o número, por alto que seja, sai 0.

face: Operação
rotulo: Medir processamento
volta: sim — só lê

exit: 0 lido · 2 uso · 3 dependência ausente · 5 não consegui olhar (a fonte não respondeu; o JSON diz qual)
FIM
}

# A ajuda do eixo pedido; sem eixo (`infra medir --help`), a de todos.
ajuda_medir() {  # $1=eixo
  case "${1:-}" in
    rede) ajuda_medir_rede ;;
    ram)  ajuda_medir_ram ;;
    vram) ajuda_medir_vram ;;
    cpu)  ajuda_medir_cpu ;;
    *)    ajuda_medir_rede; echo; ajuda_medir_ram; echo; ajuda_medir_vram; echo; ajuda_medir_cpu ;;
  esac
}

# Identidade: só PF_SUJEITO, sem fallback para PF_CADEIRA/USER.
# Exigida em up/down/pull/build; ausente = exit 3 com a cura. Presente, entra na linha
# de status do ato (rastreio de quem pediu a operação).
exigir_sujeito() {  # $1=rótulo do ato, só para a mensagem
  if [ -z "${PF_SUJEITO:-}" ]; then
    printf 'ops: erro: falta PF_SUJEITO; a sessão aberta pela porta o traz; tente de novo (%s)\n' "$1" >&2
    return 3
  fi
  return 0
}

# --- leituras elementares ---------------------------------------------------

conteineres()      { docker ps --format '{{.Names}}\t{{.Status}}' | sort; }
conteineres_doentes() {
  local saida
  saida=$(_doentes_json | python3 -c '
import json, sys
for it in json.load(sys.stdin):
    nome = it.get("nome") or ""
    status = it.get("status") or ""
    print(f"{nome}\t{status}")
') || return $?
  if [ -n "$saida" ]; then
    printf "%s\n" "$saida"
  else
    echo "(nenhum)"
  fi
}
units_vivas() {
  local _u _load _act _sub _rest
  systemctl --user list-units --type=service --state=running,failed \
    --no-pager --no-legend | sed 's/^[●*] *//' | while read -r _u _load _act _sub _rest || [ -n "${_u:-}" ]; do
      [ -n "${_u:-}" ] && printf '%s\t%s\n' "$_u" "${_sub:-}"
    done
}
units_falhadas()   { systemctl --user list-units --state=failed --no-pager --no-legend || true; }
timers() {
  local -a _f=()
  systemctl --user list-timers --no-pager --no-legend | while read -r -a _f || [ "${#_f[@]}" -gt 0 ]; do
    [ "${#_f[@]}" -gt 0 ] && printf '%s\t%s %s %s\n' "${_f[${#_f[@]}-1]}" "${_f[0]:-}" "${_f[1]:-}" "${_f[2]:-}"
  done
}
e_conteiner() {
  local nomes
  nomes="$(docker ps -a --format '{{.Names}}' 2>/dev/null || true)"
  [ -n "$nomes" ] && grep -Fxe "$1" >/dev/null <<<"$nomes"
}
e_rede()           { docker network ls --format '{{.Name}}' 2>/dev/null | grep -qx "$1"; }
e_volume()         { docker volume ls --format '{{.Name}}' 2>/dev/null | grep -qx "$1"; }
e_unit()           { systemctl --user cat -- "$1" >/dev/null 2>&1; }

# --- apoio a --json -----------------------------------------------------
#
# `estado`/`saude` ganham --json sem mudar a saida de texto.
# Regra: stdout so leva o JSON quando --json esta presente, diagnostico vai
# para stderr, e falha de coleta vira {"erro": motivo} em vez de estourar --
# a chamada preserva o exit code que a coleta ja tinha (nunca stdout vazio,
# nunca sucesso com zero fake). Escolha deliberada: systemctl e lido sempre
# pela saida tabular (a mesma fonte que o modo texto ja usa e ja confere) --
# nao tentamos `--output=json` do systemd aqui porque esta maquina de
# desenvolvimento nao tem systemd nenhum para validar o esquema de campos, e
# arriscar um nome de campo errado sem forma de testar e pior que a saida
# tabular, que ja e o dado provado. Fica registrado como fallback declarado,
# nao omissao (ver NOTAS-390.md, secao "ambiente de desenvolvimento local").

# Roda $1 (uma das funcoes _*_json abaixo) capturando o stdout dela (que ja
# e o JSON pronto) e o stderr (diagnostico, sempre repassado). Se a funcao
# falhar de verdade (docker/systemctl fora do ar, saida ilegivel mesmo depois
# do fallback tabular) imprime {"erro": motivo} em vez de deixar o script
# estourar, com o mesmo exit code que a coleta teria dado.
_json_ou_erro() {
  local fn="$1"; shift
  local tmp_err saida rc=0
  tmp_err=$(mktemp)
  if saida=$("$fn" "$@" 2>"$tmp_err"); then
    rc=0
  else
    rc=$?
  fi
  cat "$tmp_err" >&2
  if [ "$rc" -ne 0 ]; then
    local motivo
    motivo=$(tail -n 1 "$tmp_err")
    [ -n "$motivo" ] || motivo="$fn falhou (exit $rc)"
    rm -f "$tmp_err"
    python3 -c 'import json, sys; print(json.dumps({"erro": sys.argv[1]}))' "$motivo"
    return "$rc"
  fi
  rm -f "$tmp_err"
  printf '%s\n' "$saida"
}

# Contêineres estruturados a partir de `docker ps -a --format {{json .}}`
# (uma linha JSON por contêiner) — separa o campo Status do docker em
# "desde" (o "Up 3 days"/"Exited (0) 2 hours ago") e "saude" (o parêntese
# final, só quando ele é mesmo saúde — "Exited (0) ..." não tem parêntese no
# fim da string, então não vira saude por engano). $1 opcional filtra por nome.
_conteineres_json() {
  local alvo="${1:-}"
  docker ps -a --format '{{json .}}' | python3 -c '
import json, re, sys

alvo = sys.argv[1]

def separa(status):
    status = status or ""
    m = re.search(r"\(([^()]*)\)\s*$", status)
    if not m:
        return (status.strip() or None), None
    return (status[:m.start()].strip() or None), m.group(1)

itens = []
for linha in sys.stdin:
    linha = linha.strip()
    if not linha:
        continue
    d = json.loads(linha)
    nome = d.get("Names")
    if alvo and nome != alvo:
        continue
    desde, saude = separa(d.get("Status"))
    itens.append({"nome": nome, "estado_docker": d.get("State"), "saude": saude, "desde": desde})
print(json.dumps(itens))
' "$alvo"
}

# Contêiner parado ou não-saudável — fonte única usada por _doentes_json() e
# conteineres_doentes(). Stacks sob demanda (como conversor) só entram quando
# unhealthy ou restarting, porque desligadas fora de pipeline é o estado normal.
# Lista vazia é o "nenhum" honesto (nunca a sentinela de texto "(nenhum)").
_doentes_json() {
  docker ps -a --format '{{json .}}' | python3 -c '
import json, os, re, sys
from pathlib import Path

def _stacks_sob_demanda():
    stacks = {"conversor"}
    nomes_fixos = set()
    for item in os.environ.get("PF_STACKS_SOB_DEMANDA", "").split(","):
        s = item.strip()
        if s:
            stacks.add(s)
    raiz = Path(os.environ.get("PLATAFIRMA_RELEASE_RAIZ", "/opt/platafirma")) / "current"
    if raiz.is_dir():
        aspas = "\"" + chr(39)
        for pat in ("*/deploy/*/compose*.y*ml", "*/deploy/*/docker-compose*.y*ml"):
            for comp in raiz.glob(pat):
                try:
                    txt = comp.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if "sob_demanda" not in txt or not re.search(r"sob_demanda\s*:\s*true", txt, re.IGNORECASE):
                    continue
                m_nome = re.search(r"^\s*name\s*:\s*([^\s#]+)", txt, re.MULTILINE)
                proj = m_nome.group(1).strip(aspas) if m_nome else comp.parent.name
                if proj:
                    stacks.add(proj)
                for m_cn in re.finditer(r"^\s*container_name\s*:\s*([^\s#]+)", txt, re.MULTILINE):
                    cn = m_cn.group(1).strip(aspas)
                    if cn:
                        nomes_fixos.add(cn)
    return stacks, nomes_fixos

def _projeto_compose(labels):
    for par in (labels or "").split(","):
        k, sep, v = par.partition("=")
        if sep and k.strip() == "com.docker.compose.project":
            return v.strip()
    return ""

def _eh_sob_demanda(d, stacks, nomes_fixos):
    proj = _projeto_compose(d.get("Labels"))
    if proj and proj in stacks:
        return True
    nome = (d.get("Names") or "").strip()
    if nome in nomes_fixos:
        return True
    return any(nome == s or nome.startswith(f"{s}-") for s in stacks)

stacks_sd, nomes_sd = _stacks_sob_demanda()
itens = []
for linha in sys.stdin:
    linha = linha.strip()
    if not linha:
        continue
    d = json.loads(linha)
    status = d.get("Status") or ""
    st = status.lower()
    if _eh_sob_demanda(d, stacks_sd, nomes_sd):
        doente = any(p in st for p in ("unhealthy", "restarting"))
    else:
        doente = any(p in st for p in ("exited", "unhealthy", "restarting"))
    if doente:
        itens.append({"nome": d.get("Names"), "status": status})
print(json.dumps(itens))
'
}

# units_vivas() já devolve "nome\testado" (UNIT / SUB de systemctl list-units);
# aqui só embrulha em JSON. $1 opcional filtra por nome.
_units_json() {
  local alvo="${1:-}"
  units_vivas | python3 -c '
import json, sys

alvo = sys.argv[1]
itens = []
for l in sys.stdin:
    l = l.rstrip("\n")
    if not l:
        continue
    p = l.split("\t")
    nome = p[0] if p else None
    if alvo and nome != alvo:
        continue
    itens.append({"nome": nome, "estado": p[1] if len(p) > 1 else None})
print(json.dumps(itens))
' "$alvo"
}

# units_falhadas() é tabular "cru" (UNIT LOAD ACTIVE SUB DESCRIPTION) e já
# engole falha do systemctl com `|| true` — herdado, não é desta mudança.
_falhadas_json() {
  units_falhadas | python3 -c '
import json, sys

itens = []
for l in sys.stdin:
    l = l.rstrip("\n")
    if not l.strip():
        continue
    p = l.split()
    itens.append({"nome": p[0] if len(p) > 0 else None, "estado": p[3] if len(p) > 3 else None})
print(json.dumps(itens))
'
}

# timers() já devolve "nome\tproxima_execucao" (ACTIVATES / NEXT de systemctl
# list-timers); aqui só embrulha em JSON. $1 opcional filtra por nome.
_timers_json() {
  local alvo="${1:-}"
  timers | python3 -c '
import json, sys

alvo = sys.argv[1]
itens = []
for l in sys.stdin:
    l = l.rstrip("\n")
    if not l:
        continue
    p = l.split("\t")
    nome = p[0] if p else None
    if alvo and nome != alvo:
        continue
    itens.append({"nome": nome, "proxima_execucao": p[1] if len(p) > 1 else None})
print(json.dumps(itens))
' "$alvo"
}

# /health do ops: indisponibilidade é dado (motivo preenchido), não erro de
# execução do infra — por isso curl que falha aqui NÃO vira {"erro":...}.
_ops_health_json() {
  local rc=0
  curl -sf --max-time 5 "$OPS_HEALTH" >/dev/null 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    python3 -c 'import json; print(json.dumps({"ok": True, "motivo": None}))'
  else
    python3 -c 'import json, sys; print(json.dumps({"ok": False, "motivo": "sem resposta de " + sys.argv[1]}))' "$OPS_HEALTH"
  fi
}

# `df -h /` tem 6 colunas na linha de dado (Mounted on conta como uma só,
# o caminho não tem espaço). Estrutura crua — sem converter unidade humana.
_disco_json() {
  df -h / | tail -1 | python3 -c '
import json, sys

chaves = ["sistema_arquivos", "tamanho", "usado", "disponivel", "uso_pct", "montado_em"]
partes = sys.stdin.read().split()
print(json.dumps(dict(zip(chaves, partes))))
'
}

# `free -h` linha 2 é "Mem:" + 6 valores — descarta o rótulo, mantém a
# unidade humana (a mesma fonte que o texto já usa, só estruturada).
_memoria_json() {
  free -h | sed -n 2p | python3 -c '
import json, sys

chaves = ["total", "usado", "livre", "compartilhado", "buffer_cache", "disponivel"]
partes = sys.stdin.read().split()[1:]
print(json.dumps(dict(zip(chaves, partes))))
'
}

# O bruto da porta contra o teto: a mediana de bytes por dia das quatro semanas
# anteriores x 35 x 1,5. Quem le o bruto e o lib/oplog (`python3 -m oplog teto`); aqui so se pergunta. Estado:
# dentro, acima, sem_base (poucos dias para medir) ou indeterminavel. Sondagem que falha nao derruba a saude: vira
# estado, dado e nao erro de execucao, como o /health do ops. Acima do teto vira CARD, nao incidente.
_bruto_json() {
  local saida rc=0 motivo
  saida=$(PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" python3 -m oplog teto 2>/dev/null) || rc=$?
  if [ "$rc" -eq 0 ]; then
    if saida=$(python3 -c 'import json, sys; print(json.dumps(json.loads(sys.argv[1])))' "$saida" 2>/dev/null); then
      printf '%s\n' "$saida"
      return 0
    fi
    motivo="oplog teto devolveu resposta ilegível"
  else
    motivo="oplog teto saiu $rc"
  fi
  python3 -c 'import json, sys; print(json.dumps({"estado": "indeterminavel", "motivo": sys.argv[1]}))' "$motivo"
}

_bruto_texto() {
  _bruto_json | python3 -c '
import json, sys


def mb(n):
    return "-" if n is None else "%.1f MB" % (n / 1048576)


def texto(d):
    if d.get("estado") == "indeterminavel":
        return "bruto: não medido (%s)" % d.get("motivo", "?")
    if d["estado"] == "sem_base":
        return ("bruto: %s em %d dia(s); sem base para o teto (%d dia(s) nas quatro semanas anteriores)"
                % (mb(d["bytes"]), d["dias_no_disco"], d["dias_na_base"]))
    base = "bruto: %s em %d dia(s) · teto %s (mediana %s/dia x 35 x 1,5)" % (
        mb(d["bytes"]), d["dias_no_disco"], mb(d["teto_bytes"]), mb(d["mediana_bytes_dia"]))
    if d["estado"] == "acima":
        return ("ACIMA DO TETO — " + base + " — o corte está atrasado ou não corta: abra card (não é incidente) "
                "e leia `infra logs corte-bruto`")
    return base + " — dentro"


# resposta torta da sondagem e dado, nao erro: a saude segue inteira
try:
    print(texto(json.load(sys.stdin)))
except (AttributeError, KeyError, TypeError, ValueError):
    print("bruto: não medido (resposta fora do formato)")
'
}

# --- verbos -----------------------------------------------------------------

# Resolve os contêineres de uma stack: primeiro pelo projeto compose (stack_conteineres),
# depois pela projeção de topologia (lib/topologia.py). Emite "nome estado saude" ordenado.
_conteineres_da_stack() {  # $1=slug
  local slug="$1" linhas ps_json py
  linhas="$(stack_conteineres "$slug" | sort || true)"
  if [ -n "$linhas" ]; then
    printf '%s\n' "$linhas"
    return 0
  fi
  ps_json="$(docker ps -a --format '{{json .}}' 2>/dev/null || true)"
  [ -n "$ps_json" ] || return 0
  py="$(_ops_python 2>/dev/null || command -v python3 2>/dev/null || true)"
  [ -n "$py" ] || return 0
  PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" "$py" -c '
import json, re, sys
from topologia import carregar_topologia_projecao, stack_do_container

slug = sys.argv[1].strip()
try:
    topologia = carregar_topologia_projecao()
except Exception:
    sys.exit(0)
achados = []
for linha in sys.stdin:
    linha = linha.strip()
    if not linha:
        continue
    d = json.loads(linha)
    labels = {}
    for par in re.split(r",(?=[A-Za-z0-9_.-]+=)", d.get("Labels") or ""):
        k, sep, v = par.partition("=")
        if sep:
            labels[k.strip()] = v.strip()
    if stack_do_container(labels, topologia) != slug:
        continue
    nome = (d.get("Names") or "").strip()
    estado = (d.get("State") or "-").strip()
    status = d.get("Status") or ""
    m = re.search(r"\(([^()]*)\)\s*$", status)
    saude = m.group(1).strip() if m else "-"
    if nome:
        achados.append((nome, estado, saude))
for nome, estado, saude in sorted(achados):
    print(f"{nome} {estado} {saude}")
' "$slug" <<<"$ps_json"
}

_estado_da_stack_texto() {  # $1=slug -> uma linha por contêiner; 1 quando a stack não tem contêiner
  local linhas nome est saude
  linhas="$(_conteineres_da_stack "$1" || true)"
  [ -n "$linhas" ] || return 1
  while read -r nome est saude; do
    [ -n "$nome" ] || continue
    if [ "$saude" = "-" ] || [ -z "$saude" ]; then
      printf '%s\t%s\n' "$nome" "$est"
    else
      printf '%s\t%s (%s)\n' "$nome" "$est" "$saude"
    fi
  done <<< "$linhas"
}

# `stack:<slug>` pede a stack inteira: os contêineres dela vêm antes do contêiner ou da unit que tenha o
# mesmo nome. A stack sem contêiner, como a que só tem unit, segue pelo nome.
_estado_texto() {
  local alvo="${1:-}"
  if [[ "$alvo" == stack:* ]]; then
    alvo="${alvo#stack:}"
    if _estado_da_stack_texto "$alvo"; then return; fi
  fi
  if [ -n "$alvo" ]; then
    if e_conteiner "$alvo"; then
      docker ps -a --format '{{.Names}}\t{{.Status}}' | grep -E "^$alvo\\s" || echo "$alvo: não está em execução"
      return
    fi
    if e_unit "$alvo"; then
      systemctl --user status "$alvo" --no-pager -n 0 || true
      return
    fi
    if _estado_da_stack_texto "$alvo"; then return; fi
    if declare -F ops_recusar >/dev/null 2>&1; then
      ops_recusar 1 "alvo-inexistente" "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-ler}" "$alvo" \
        "interface-de-verbo:ops#codigos-de-saida" \
        "Confira a chave do alvo antes de repetir." \
        "ops listar instancia" "alvo=$alvo"
    fi
    echo "$alvo: sem contêiner (parado ou removido) e sem unit de usuário com esse nome"
    return 1
  fi
  echo "== contêineres";                        conteineres
  echo; echo "== units de usuário (ativas e falhadas)"; units_vivas
  echo; echo "== timers";                       timers
}

# {"conteineres":[...], "units":[...], "timers":[...]} — mesmas três seções
# do texto, só estruturadas. Com alvo, filtra as três listas por nome (0 ou 1
# item cada); é uma forma diferente do alvo em modo texto (que faz uma
# consulta pontual via `docker ps`/`systemctl status`), mas o card não define
# um formato próprio para essa combinação e o agregador (lote 2) só chama
# `infra estado --json` sem alvo — suposição registrada no relatório da tarefa.
#
# Nota sobre o `|| return $?` em cada passo: `_json_ou_erro` testa esta função
# num `if saida=$(...); then` — e bash suspende `errexit` para toda a árvore
# de chamadas dentro do comando testado por `if`/`&&`/`||`, não só para o
# comando testado em si (é comportamento documentado do bash, não bug desta
# implementação). Sem o `|| return $?` explícito aqui, uma falha do docker no
# primeiro passo passaria despercebida e a função terminaria "com sucesso"
# no último passo, escondendo a falha real — por isso cada passo se checa na
# mão em vez de confiar em `set -e` propagar sozinho por este caminho.
#
# Com `stack:<slug>`, a lista de contêineres é a da stack inteira, mesmo quando um deles tem o nome dela.
_estado_json_corpo() {
  local alvo="${1:-}" da_stack=0
  local c u t
  if [[ "$alvo" == stack:* ]]; then alvo="${alvo#stack:}"; da_stack=1; fi
  c=$(_conteineres_json "$alvo") || return $?
  if [ "$da_stack" = 1 ]; then c="[]"; fi
  if [ -n "$alvo" ] && [ "$c" = "[]" ] && { [ "$da_stack" = 1 ] || ! e_unit "$alvo"; }; then
    local st_linhas
    st_linhas="$(_conteineres_da_stack "$alvo")"
    if [ -n "$st_linhas" ]; then
      c=$(_conteineres_json "" | python3 -c '
import json, sys
nomes = {ln.split()[0] for ln in sys.argv[1].splitlines() if ln.strip()}
print(json.dumps([it for it in json.load(sys.stdin) if it.get("nome") in nomes]))
' "$st_linhas") || return $?
    fi
  fi
  u=$(_units_json "$alvo") || return $?
  t=$(_timers_json "$alvo") || return $?
  python3 -c '
import json, sys

c, u, t = (json.loads(a) for a in sys.argv[1:4])
print(json.dumps({"conteineres": c, "units": u, "timers": t}))
' "$c" "$u" "$t" || return $?
}

_estado_json() { _json_ou_erro _estado_json_corpo "${1:-}"; }

_e_unidade_coleta() {
  [[ "${1:-}" =~ ^pf-coleta-[a-z0-9][a-z0-9-]*(\.service)?$ ]]
}

_recusar_unidade_coleta() {
  printf 'ops: erro: unidade recusada (%s) — este caminho alcança apenas unidades pf-coleta-*\n' "${1:-}" >&2
  return 2
}

_executar_coleta_ops() {
  COLETA_OPS_JSON=""
  local -a cmd_ops=()
  if [ -n "${INFRA_COLETA_OPS_CMD:-}" ]; then
    read -r -a cmd_ops <<<"$INFRA_COLETA_OPS_CMD"
  else
    local bin_ops="/usr/local/libexec/platafirma/coleta-ops"
    if [ ! -x "$bin_ops" ]; then
      printf 'ops: erro: ajudante %s ausente — execute setup-coleta.sh no host (/opt/platafirma/current/core/deploy/coleta/setup-coleta.sh)\n' "$bin_ops" >&2
      return 3
    fi
    cmd_ops=(sudo -n "$bin_ops")
  fi
  local tmp_out tmp_err rc=0
  tmp_out=$(mktemp) || return 3
  tmp_err=$(mktemp) || { rm -f "$tmp_out"; return 3; }
  "${cmd_ops[@]}" "$@" >"$tmp_out" 2>"$tmp_err" || rc=$?
  local out_txt err_txt
  out_txt=$(cat "$tmp_out")
  err_txt=$(cat "$tmp_err")
  rm -f "$tmp_out" "$tmp_err"
  if [ -n "$out_txt" ] && python3 -c 'import json, sys; d = json.loads(sys.stdin.read()); sys.exit(0 if isinstance(d, dict) and "ok" in d else 1)' <<<"$out_txt" 2>/dev/null; then
    COLETA_OPS_JSON="$out_txt"
    return "$rc"
  fi
  local det
  det="$(printf '%s\n%s\n' "$err_txt" "$out_txt" | sed '/^$/d' | head -n 1)"
  printf 'ops: erro: ajudante coleta-ops indisponível ou recusado pelo sudo (exit %s): %s — execute setup-coleta.sh no host\n' "$rc" "${det:-sem saída}" >&2
  return 3
}

_coleta_extrair_motivo() {
  python3 -c 'import json, sys
try:
    d = json.loads(sys.stdin.read())
except Exception:
    print("falha inesperada")
    sys.exit(0)
print(d.get("motivo") or d.get("erro") or "falha ao operar unidade da conta isolada")
' <<<"$1"
}

_coleta_estado_cmd() {
  local explicito="$1"; shift
  local unidade="" json=0 sem_log=0 linhas=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --json) json=1; shift ;;
      --sem-log) sem_log=1; shift ;;
      --linhas)
        [ $# -ge 2 ] || ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-ler}" --regra "--linhas exige um inteiro positivo"
        linhas="$2"; shift 2 ;;
      --linhas=*)
        linhas="${1#--linhas=}"; shift ;;
      -*) ajuda_recusar_flag "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-ler}" "$1" ;;
      *)
        if [ -z "$unidade" ]; then
          unidade="$1"; shift
        else
          ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-ler}" --recebido "$1"
        fi ;;
    esac
  done
  if [ -n "$unidade" ] && ! _e_unidade_coleta "$unidade"; then
    _recusar_unidade_coleta "$unidade"
    return 2
  fi
  local -a args_ops=(estado)
  [ -n "$unidade" ] && args_ops+=("$unidade")
  [ -n "$linhas" ] && args_ops+=(--linhas "$linhas")
  [ "$sem_log" = 1 ] && args_ops+=(--sem-log)
  local rc=0
  _executar_coleta_ops "${args_ops[@]}" || rc=$?
  if [ "$rc" -eq 3 ]; then return 3; fi
  if [ "$rc" -ne 0 ]; then
    printf 'ops: erro: %s\n' "$(_coleta_extrair_motivo "$COLETA_OPS_JSON")" >&2
    return "$rc"
  fi
  if [ "$json" = 1 ]; then
    printf '%s\n' "$COLETA_OPS_JSON"
    return 0
  fi
  COLETA_OPS_JSON="$COLETA_OPS_JSON" python3 - <<'PY'
import json, os, sys
d = json.loads(os.environ["COLETA_OPS_JSON"])
for u in d.get("unidades") or []:
    nome = u.get("unidade", "?")
    print(f"unidade: {nome}")
    print(
        f"  estado: {u.get('active_state', '?')} ({u.get('sub_state', '?')})"
        f" · load={u.get('load_state', '?')} · boot={u.get('unit_file_state', '?')} · result={u.get('result', '?')}"
        f" · pid={u.get('exec_main_pid', '?')} · exit={u.get('exec_main_status', '?')}"
    )
    if u.get("active_enter_timestamp"):
        print(f"  ativo desde: {u['active_enter_timestamp']}")
    j = u.get("journal")
    if isinstance(j, dict):
        trunc = str(bool(j.get("truncado"))).lower()
        print(
            f"--- DADO EXTERNO (journal de {nome}; bytes={j.get('bytes_servidos', 0)}/{j.get('bytes_total', 0)}; truncado={trunc}) ---"
        )
        log = j.get("log") or ""
        if log:
            sys.stdout.write(log if log.endswith("\n") else log + "\n")
        else:
            print("(sem linhas no journal)")
        print("--- FIM DADO EXTERNO ---")
PY
}

_coleta_logs_cmd() {
  local explicito="$1"; shift
  local unidade="" json=0 linhas=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --json) json=1; shift ;;
      --linhas|-n)
        [ $# -ge 2 ] || ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-ler}" --regra "$1 exige um inteiro positivo"
        linhas="$2"; [[ "$linhas" == *-* ]] && linhas="${linhas##*-}"; shift 2 ;;
      --linhas=*)
        linhas="${1#--linhas=}"; [[ "$linhas" == *-* ]] && linhas="${linhas##*-}"; shift ;;
      -*) ajuda_recusar_flag "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-ler}" "$1" ;;
      *)
        if [ -z "$unidade" ]; then
          unidade="$1"; shift
        elif [ -z "$linhas" ] && [[ "$1" =~ ^[0-9]+$ ]]; then
          linhas="$1"; shift
        else
          ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-ler}" --recebido "$1"
        fi ;;
    esac
  done
  if [ -z "$unidade" ]; then
    _recusar_unidade_coleta "(ausente)"
    return 2
  fi
  if ! _e_unidade_coleta "$unidade"; then
    _recusar_unidade_coleta "$unidade"
    return 2
  fi
  local -a args_ops=(logs "$unidade")
  [ -n "$linhas" ] && args_ops+=("$linhas")
  local rc=0
  _executar_coleta_ops "${args_ops[@]}" || rc=$?
  if [ "$rc" -eq 3 ]; then return 3; fi
  if [ "$rc" -ne 0 ]; then
    printf 'ops: erro: %s\n' "$(_coleta_extrair_motivo "$COLETA_OPS_JSON")" >&2
    return "$rc"
  fi
  if [ "$json" = 1 ]; then
    printf '%s\n' "$COLETA_OPS_JSON"
    return 0
  fi
  COLETA_OPS_JSON="$COLETA_OPS_JSON" python3 - <<'PY'
import json, os, sys
d = json.loads(os.environ["COLETA_OPS_JSON"])
nome = d.get("unidade", "?")
trunc = str(bool(d.get("truncado"))).lower()
print(
    f"--- DADO EXTERNO (journal de {nome}; bytes={d.get('bytes_servidos', 0)}/{d.get('bytes_total', 0)}; truncado={trunc}) ---"
)
log = d.get("log") or ""
if log:
    sys.stdout.write(log if log.endswith("\n") else log + "\n")
else:
    print("(sem linhas no journal)")
print("--- FIM DADO EXTERNO ---")
PY
}

_coleta_reiniciar_cmd() {
  local explicito="$1"; shift
  local unidade=""
  while [ $# -gt 0 ]; do
    case "$1" in
      -*) ajuda_recusar_flag "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-reiniciar}" "$1" ;;
      *)
        if [ -z "$unidade" ]; then
          unidade="$1"; shift
        else
          ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-reiniciar}" --recebido "$1"
        fi ;;
    esac
  done
  if [ -z "$unidade" ]; then
    _recusar_unidade_coleta "(ausente)"
    return 2
  fi
  if ! _e_unidade_coleta "$unidade"; then
    _recusar_unidade_coleta "$unidade"
    return 2
  fi
  exigir_sujeito "ops reiniciar" || return $?
  local rc=0
  _executar_coleta_ops reiniciar "$unidade" || rc=$?
  if [ "$rc" -eq 3 ]; then return 3; fi
  if [ "$rc" -eq 2 ]; then
    printf 'ops: erro: %s\n' "$(_coleta_extrair_motivo "$COLETA_OPS_JSON")" >&2
    return 2
  fi
  local resumo="" rc_est=0
  resumo="$(COLETA_OPS_JSON="$COLETA_OPS_JSON" python3 - <<'PY'
import json, os, sys
d = json.loads(os.environ["COLETA_OPS_JSON"])
ok = bool(d.get("ok"))
est = d.get("estado") or {}
ativo = est.get("active_state") or ""
sub = est.get("sub_state") or "?"
pid = est.get("exec_main_pid") or "?"
nome = d.get("unidade") or est.get("unidade") or "?"
if ok and ativo in ("active", "activating"):
    print(f"unit {nome} reiniciada: {ativo} ({sub}, pid={pid})")
    sys.exit(0)
motivo = d.get("motivo") or f"estado resultante {ativo or 'desconhecido'}/{sub}"
print(motivo)
sys.exit(1)
PY
)" || rc_est=$?
  if [ "$rc" -ne 0 ] || [ "$rc_est" -ne 0 ]; then
    printf 'ops: erro: falha ao reiniciar %s: %s — confira com: ops ler telemetria %s\n' "$unidade" "${resumo:-falha desconhecida}" "${unidade%.service}" >&2
    return 1
  fi
  printf '%s\n' "$resumo"
  return 0
}

estado() {
  if [ "${1:-}" = "coleta" ]; then shift; _coleta_estado_cmd 1 "$@"; return $?; fi
  if _e_unidade_coleta "${1:-}"; then _coleta_estado_cmd 0 "$@"; return $?; fi
  local alvo="" json=0 a
  local -a resto=()
  for a in "$@"; do
    case "$a" in
      --json) json=1 ;;
      -*) ajuda_recusar_flag "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-estado}" "$a" ;;
      *)
        if [ -z "$alvo" ]; then alvo="$a"; else resto+=("$a"); fi ;;
    esac
  done
  if [ "$alvo" = "coleta" ]; then
    local -a args_c=("${resto[@]}")
    [ "$json" = 1 ] && args_c+=(--json)
    _coleta_estado_cmd 1 "${args_c[@]}"
    return $?
  fi
  if _e_unidade_coleta "$alvo"; then
    local -a args_c=("$alvo" "${resto[@]}")
    [ "$json" = 1 ] && args_c+=(--json)
    _coleta_estado_cmd 0 "${args_c[@]}"
    return $?
  fi
  if [ "$json" = 1 ]; then
    _estado_json "$alvo"
  else
    _estado_texto "$alvo"
  fi
}

_saude_texto() {
  echo -n "porta /health: "
  curl -sf --max-time 5 "$OPS_HEALTH" || echo "SEM RESPOSTA"
  echo; echo "== contêiner parado ou não-saudável"; conteineres_doentes
  echo; echo "== unit falhada";                     units_falhadas
  echo; echo "== disco e memória"
  df -h / | tail -1
  free -h | sed -n 2p
  echo; echo "== bruto da porta (teto do corte)"
  _bruto_texto
}

# {"ops_health":{"ok","motivo"}, "doentes":[...], "falhadas":[...],
#  "disco":{...}, "memoria":{...}} — mesmas cinco seções do texto. `|| return
# $?` em cada passo pelo mesmo motivo do comentário em _estado_json_corpo.
_saude_json_corpo() {
  local oh do_ fa di me br
  oh=$(_ops_health_json) || return $?
  do_=$(_doentes_json) || return $?
  fa=$(_falhadas_json) || return $?
  di=$(_disco_json) || return $?
  me=$(_memoria_json) || return $?
  br=$(_bruto_json) || return $?
  python3 -c '
import json, sys

oh, do_, fa, di, me, br = (json.loads(a) for a in sys.argv[1:7])
print(json.dumps({"ops_health": oh, "doentes": do_, "falhadas": fa, "disco": di, "memoria": me, "bruto": br}))
' "$oh" "$do_" "$fa" "$di" "$me" "$br" || return $?
}

_saude_json() { _json_ou_erro _saude_json_corpo; }

saude() {
  local json=0 a
  for a in "$@"; do
    case "$a" in
      --json) json=1 ;;
      -*) ajuda_recusar_flag "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-saude}" "$a" ;;
    esac
  done
  if [ "$json" = 1 ]; then
    _saude_json
  else
    _saude_texto
  fi
}

_logs_conteiner() {  # $1=nome $2=n $3=desde $4=ate $5=filtro $6=janela
  local nome="$1" n="$2" desde="$3" ate="$4" filtro="$5" janela="$6"
  local tmp rc=0
  tmp=$(mktemp) || return 3
  local -a opcoes=()
  [ -n "$desde" ] && opcoes+=(--since "$desde")
  [ -n "$ate" ] && opcoes+=(--until "$ate")
  if [ "$janela" = 1 ]; then opcoes+=(--tail all); else opcoes+=(--tail "$n"); fi
  docker logs "${opcoes[@]}" "$nome" >"$tmp" 2>&1 || rc=$?
  if [ "$rc" != 0 ]; then cat "$tmp"; rm -f "$tmp"; return 3; fi
  if [ -n "$filtro" ]; then
    # Texto literal: não interpreta expressão ou opção fornecida pelo chamador.
    grep -F -- "$filtro" "$tmp" | tail -n "$n" || true
  else
    tail -n "$n" "$tmp"
  fi
  rm -f "$tmp"
}

logs() {
  [ $# -ge 1 ] || ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-logs}"
  if [ "$1" = "coleta" ]; then shift; _coleta_logs_cmd 1 "$@"; return $?; fi
  if _e_unidade_coleta "$1"; then _coleta_logs_cmd 0 "$@"; return $?; fi
  local alvo="$1" n=50 desde="" ate="" filtro="" janela=0
  shift
  if [ $# -gt 0 ] && [[ "$1" =~ ^[0-9]+$ ]]; then n="$1"; shift; fi
  while [ $# -gt 0 ]; do
    case "$1" in
      --desde|--since|--ate|--until|--grep)
        [ $# -ge 2 ] && [ -n "$2" ] || { echo "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-logs}: $1 exige valor" >&2; return 2; }
        case "$1" in
          --desde|--since) desde="$2"; janela=1 ;;
          --ate|--until) ate="$2"; janela=1 ;;
          --grep) filtro="$2"; janela=1 ;;
        esac
        shift 2 ;;
      -*) ajuda_recusar_flag "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-logs}" "$1" ;;
      *) ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-logs}" --recebido "$1" ;;
    esac
  done
  local tmp rc=0
  tmp=$(mktemp) || return 3
  local -a opcoes=()
  if [ "$alvo" = "leitor" ] || [ "$alvo" = "leitor.service" ]; then
    if [ -n "${INFRA_LEITOR_LOGS_CMD:-}" ]; then
      # Override só para testes automatizados sem root.
      "$INFRA_LEITOR_LOGS_CMD" "$n" >"$tmp" 2>&1 || rc=$?
    else
      sudo -n /usr/local/libexec/platafirma/leitor-logs "$n" >"$tmp" 2>&1 || rc=$?
    fi
  elif e_conteiner "$alvo"; then
    rm -f "$tmp"
    _logs_conteiner "$alvo" "$n" "$desde" "$ate" "$filtro" "$janela"
    return $?
  else
    if ! e_unit "$alvo"; then
      local st_linhas nome _est _saude
      st_linhas="$(_conteineres_da_stack "$alvo")"
      if [ -n "$st_linhas" ]; then
        rm -f "$tmp"
        local primeiro=1
        while read -r nome _est _saude; do
          [ -n "$nome" ] || continue
          [ "$primeiro" = 1 ] || echo
          primeiro=0
          printf '== %s\n' "$nome"
          _logs_conteiner "$nome" "$n" "$desde" "$ate" "$filtro" "$janela" || return $?
        done <<< "$st_linhas"
        return 0
      fi
    fi
    [ -n "$desde" ] && opcoes+=(--since "$desde")
    [ -n "$ate" ] && opcoes+=(--until "$ate")
    if [ "$janela" = 0 ]; then opcoes+=(-n "$n"); fi
    journalctl --user -u "$alvo" --no-pager "${opcoes[@]}" >"$tmp" 2>&1 || rc=$?
  fi
  if [ "$rc" != 0 ]; then cat "$tmp"; rm -f "$tmp"; return 3; fi
  if [ -n "$filtro" ]; then
    # Texto literal: não interpreta expressão ou opção fornecida pelo chamador.
    grep -F -- "$filtro" "$tmp" | tail -n "$n" || true
  else
    tail -n "$n" "$tmp"
  fi
  rm -f "$tmp"
}

# Cache de modelo: revisao e digest dos pesos nos volumes locais, so leitura.
# Percorre os volumes de pesos da casa (conversor_pesos e sintonia_pesos, montados em /models nos
# conteineres); no docker rootless eles moram na conta, e o ato le os diretorios direto, sem docker.
# Raiz inexistente e pulada; saida 3 fica para quando nenhuma se le. INFRA_HF_CACHE, quando dado,
# vale como raiz unica. No cache Hugging Face, revisao = refs/main e digest vem do blob; nos pesos
# do Docling (docling/*--*), revisao = manifesto e digest vem do sha256sum de cada .safetensors.
# Nunca baixa, move nem apaga: rebaixar custa GiB.
# Exit: 0 todos lidos · 1 algum sem revisao, sem pesos ou sem digest · 2 uso · 3 cache que nao se le.
cache_modelos() {
  local json=0
  case "${1:-}" in
    "") ;;
    --json) json=1 ;;
    *) echo "uso: infra cache modelos [--json]" >&2; exit 2 ;;
  esac
  local -a raizes=()
  if [ -n "${INFRA_HF_CACHE:-}" ]; then
    raizes=("$INFRA_HF_CACHE")
  else
    raizes=(
      "$HOME/.local/share/docker/volumes/conversor_pesos/_data"
      "$HOME/.local/share/docker/volumes/sintonia_pesos/_data"
    )
  fi
  local raiz hub docling d nome rev snap f alvo dig rel pesos tam lidas=0 falta=0 achou=0 linhas=""
  for raiz in "${raizes[@]}"; do
    hub="$raiz/hub"
    [ -d "$hub" ] || hub="$raiz"
    if [ ! -d "$hub" ] || [ ! -r "$hub" ] || [ ! -x "$hub" ]; then
      continue
    fi
    lidas=$(( lidas + 1 ))
    for d in "$hub"/models--*; do
      [ -d "$d" ] || continue
      achou=1
      nome="${d##*/models--}"; nome="${nome/--//}"
      rev=""; [ -r "$d/refs/main" ] && rev="$(tr -d '[:space:]' < "$d/refs/main")"
      pesos=""; tam=0
      if [ -n "$rev" ] && [ -d "$d/snapshots/$rev" ]; then
        snap="$d/snapshots/$rev"
        while IFS= read -r -d '' f; do
          rel="${f#"$snap"/}"
          if [ -L "$f" ]; then alvo="$(readlink "$f")"; dig="${alvo##*/}"
          else dig="$(sha256sum "$f" | cut -c1-64)"; fi
          [[ "$dig" =~ ^[0-9a-f]{64}$ ]] || dig="nao lido"
          tam=$(( tam + $(stat -L -c %s "$f" 2>/dev/null || echo 0) ))
          pesos="${pesos:+$pesos,}$rel=$dig"
        done < <(find "$snap" -name '*.safetensors' -print0 | sort -z)
      fi
      [ -n "$rev" ] || { rev="sem revisao"; falta=1; }
      [ -n "$pesos" ] || { pesos="sem pesos"; falta=1; }
      case "$pesos" in *"nao lido"*) falta=1 ;; esac
      linhas+="$nome"$'\t'"$rev"$'\t'"$pesos"$'\t'"$tam"$'\n'
    done
    docling="$raiz/docling"
    if [ -d "$docling" ] && [ -r "$docling" ] && [ -x "$docling" ]; then
      for d in "$docling"/*--*; do
        [ -d "$d" ] || continue
        achou=1
        nome="${d##*/}"; nome="${nome/--//}"
        rev="manifesto"
        pesos=""; tam=0
        while IFS= read -r -d '' f; do
          rel="${f#"$d"/}"
          dig="$(sha256sum "$f" | cut -c1-64)"
          [[ "$dig" =~ ^[0-9a-f]{64}$ ]] || dig="nao lido"
          tam=$(( tam + $(stat -L -c %s "$f" 2>/dev/null || echo 0) ))
          pesos="${pesos:+$pesos,}$rel=$dig"
        done < <(find "$d" -name '*.safetensors' -print0 | sort -z)
        [ -n "$pesos" ] || { pesos="sem pesos"; falta=1; }
        case "$pesos" in *"nao lido"*) falta=1 ;; esac
        linhas+="$nome"$'\t'"$rev"$'\t'"$pesos"$'\t'"$tam"$'\n'
      done
    fi
  done
  if [ "$lidas" -eq 0 ]; then
    echo "infra cache modelos: nao lido — nenhuma raiz existe ou se le (${raizes[*]})" >&2; exit 3
  fi
  [ "$achou" -eq 1 ] || { echo "infra cache modelos: nenhum modelo nas raizes lidas (${raizes[*]})" >&2; exit 1; }
  if [ "$json" -eq 1 ]; then
    printf '%s' "$linhas" | jq -R -s -c 'split("\n") | map(select(length > 0) | split("\t")
      | {modelo: .[0], revisao: .[1],
         pesos: (if .[2] == "sem pesos" then [] else (.[2] | split(",") | map(split("=") | {arquivo: .[0], digest: .[1]})) end),
         bytes: (.[3] | tonumber)})'
  else
    printf '%s' "$linhas" | while IFS=$'\t' read -r nome rev pesos tam; do
      printf '%s | %s | %s | %s\n' "$nome" "$rev" "$pesos" "$(numfmt --to=iec "$tam" 2>/dev/null || echo "$tam")"
    done
  fi
  [ "$falta" -eq 0 ] || exit 1
}

# `cache disco`: poda o cache de build, as imagens fora de produção e o cache do uv. Volume nunca sai por aqui.
# A subida segura `var/release/.promocao.lock` compartilhada do começo ao fim; a limpeza a toma exclusiva, porque imagem
# recém-montada ainda sem contêiner parece sobra. Com subida em curso, espera INFRA_CACHE_ESPERA_SUBIDA_S segundos
# (padrão 0) e recusa com 4; a subida que chega no meio da limpeza espera a vez na fila dela.
cache_disco() {
  local pontos="$PLATAFIRMA_INSTANCIA/var/release" marca="$PLATAFIRMA_INSTANCIA/var/log/poda.log" rc=0 raiz antes depois resumo
  mkdir -p "$pontos" "${marca%/*}"
  exec 8>>"$pontos/.promocao.lock"
  if ! flock -x -w "${INFRA_CACHE_ESPERA_SUBIDA_S:-0}" 8; then
    resumo="RECUSADO: subida em andamento ($(cat "$pontos/.promocao.dono" 2>/dev/null || echo 'dono desconhecido')) — nada limpo"
    printf '%s limpeza-cache: %s\n' "$(date -Is)" "$resumo" >> "$marca"
    echo "infra cache disco: $resumo" >&2
    exit 4
  fi
  raiz="$(docker info -f '{{.DockerRootDir}}')" || { echo "infra cache disco: o docker não respondeu — nada limpo" >&2; exit 5; }
  antes="$(df -B1 --output=avail "$raiz" | tail -n 1)"
  docker builder prune -a -f --keep-storage "${INFRA_BUILD_CACHE_KEEP_STORAGE:-25GB}" || rc=1
  if [ -x "$IMAGENS_AJUDANTE" ]; then
    "$IMAGENS_AJUDANTE" limpar || rc=1
  else
    docker image prune -a -f || rc=1
  fi
  uv cache prune 2>/dev/null || true
  depois="$(df -B1 --output=avail "$raiz" | tail -n 1)"
  resumo="disco do Docker com $(numfmt --to=iec "$antes") livres antes e $(numfmt --to=iec "$depois") depois, $(numfmt --to=iec -- "$((depois - antes))") liberados"
  [ "$rc" -eq 0 ] || resumo="$resumo; uma das podas falhou"
  printf '%s limpeza-cache: %s\n' "$(date -Is)" "$resumo" >> "$marca"
  echo "limpeza-cache: $resumo"
  echo "volumes Docker nao sao podados aqui: volume de stack parada guarda dado; inspecione com docker volume ls."
  echo "cache de modelo (huggingface, ollama) nao e apagado aqui: rebaixar custa GiB de re-download."
  return "$rc"
}

# Cache: o que ocupa VRAM e o que ocupa disco. Leitura por default; liberar e explicito.
cache() {
  local ato="${1:-ver}"
  case "$ato" in
    ver)
      echo "== modelo residente em VRAM (ollama)"
      local ps modelos
      if ps="$(curl -sf --max-time 5 127.0.0.1:11434/api/ps)"; then
        if ! modelos="$(printf '%s' "$ps" | jq -r '.models[]? | "  \(.name)  vram=\(.size_vram/1073741824*100|round/100)GiB  ate=\(.expires_at[0:19])"' 2>/dev/null)"; then
          echo "  (indisponivel: resposta invalida do ollama em 127.0.0.1:11434)"
        elif [ -n "$modelos" ]; then
          printf '%s\n' "$modelos"
        else
          echo "  (nenhum)"
        fi
      else
        echo "  (indisponivel: ollama nao respondeu em 127.0.0.1:11434)"
      fi
      echo; echo "== VRAM total"
      nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader
      echo; echo "== cache em disco"
      local dir_cache
      local -a dirs_cache=()
      for dir_cache in "$HOME/.cache/huggingface" "$HOME/.cache/uv"; do
        [ -e "$dir_cache" ] && dirs_cache+=("$dir_cache")
      done
      if [ "${#dirs_cache[@]}" -gt 0 ]; then
        du -sh "${dirs_cache[@]}" 2>/dev/null || true
      else
        echo "  (nenhum)"
      fi
      docker system df 2>/dev/null | sed -n '1,5p'
      if [ -x "$IMAGENS_AJUDANTE" ]; then
        echo; echo "== imagens docker"
        "$IMAGENS_AJUDANTE" listar
      fi
      ;;
    vram)
      exigir_sujeito "infra cache vram" || exit $?
      # #2856 linha 142: `vram` DESCARREGA o modelo residente (nao mede; medir e `cache ver`) e
      # saia 0 sem uma linha quando nao havia nada ou o ollama nao respondia.
      local ps nomes m falhou=0
      ps="$(curl -sf --max-time 5 127.0.0.1:11434/api/ps)" \
        || { echo "infra cache vram: o ollama nao respondeu em 127.0.0.1:11434 — nada descarregado" >&2; exit 3; }
      nomes="$(printf '%s' "$ps" | jq -r '.models[]?.name')"
      if [ -z "$nomes" ]; then
        echo "nada residente em VRAM (ollama): nada a descarregar; para medir a VRAM, infra cache ver"
        return 0
      fi
      while read -r m; do
        if curl -sf --max-time 30 127.0.0.1:11434/api/generate -d "{\"model\":\"$m\",\"keep_alive\":0}" >/dev/null; then
          echo "descarregado: $m"
        else
          echo "infra cache vram: nao consegui descarregar $m" >&2; falhou=1
        fi
      done <<< "$nomes"
      [ "$falhou" -eq 0 ] || exit 3
      ;;
    disco)
      exigir_sujeito "infra cache disco" || exit $?
      cache_disco
      ;;
    modelos) shift; cache_modelos "$@" ;;
    *) echo "uso: infra cache [ver|vram|disco|modelos [--json]]" >&2; exit 2 ;;
  esac
}

# Hardware e GPU: leitura, nunca mutação. nvidia-smi é a fonte da GPU; CPU e RAM vêm de
# /proc. A potência da CPU vem do RAPL (amostra de 1 s), que desde o CVE-2020-8694 costuma
# ser só do root: ilegível sai dito, nunca como 0 W. A fonte de alimentação (PSU) não se
# informa ao sistema; o ato diz isso em vez de calar, porque é a pergunta que o traz aqui
# (dimensionar nobreak, 03/10/2026). Sem nvidia-smi: exit 3; nvidia-smi que falha: exit 5.
exigir_nvidia_smi() {
  command -v nvidia-smi >/dev/null 2>&1 && return 0
  echo "infra: erro: dependência nvidia-smi: ausente — sem leitura de GPU" >&2
  return 3
}

_rapl_watts() {  # potência do pacote da CPU em W inteiros; vazio quando ilegível
  local f="${INFRA_RAPL:-/sys/class/powercap/intel-rapl:0/energy_uj}" a b
  a=$(cat "$f" 2>/dev/null) || return 0
  sleep 1
  b=$(cat "$f" 2>/dev/null) || return 0
  case "$a$b" in *[!0-9]*|"") return 0 ;; esac
  [ "$b" -ge "$a" ] || return 0   # contador deu a volta: sem leitura honesta nesta amostra
  echo $(( (b - a) / 1000000 ))
}

hardware() {
  local json=0 a gpus cpu_w
  for a in "$@"; do
    case "$a" in
      --json) json=1 ;;
      *) echo "uso: infra hardware [--json]" >&2; exit 2 ;;
    esac
  done
  exigir_nvidia_smi || exit 3
  gpus=$(nvidia-smi --query-gpu=name,memory.total,power.draw,power.limit,power.max_limit,driver_version \
           --format=csv,noheader,nounits) \
    || { echo "infra: erro: nvidia-smi falhou — GPU não lida" >&2; exit 5; }
  cpu_w=$(_rapl_watts)
  INFRA_HW_GPUS="$gpus" INFRA_HW_CPUW="$cpu_w" INFRA_HW_JSON="$json" \
  INFRA_HW_CPUINFO="${INFRA_CPUINFO:-/proc/cpuinfo}" INFRA_HW_MEMINFO="${INFRA_MEMINFO:-/proc/meminfo}" \
  python3 - <<'PY'
import csv, io, json, os

def num(s):
    try:
        return round(float(s), 1)
    except (TypeError, ValueError):
        return None

def cpu():
    modelo, nucleos, threads, bloco = None, set(), 0, {}
    def fecha(b):
        nonlocal modelo, threads
        if b.get("processor") is None:
            return
        threads += 1
        nucleos.add((b.get("physical id"), b.get("core id")))
        modelo = modelo or b.get("model name")
    try:
        for l in open(os.environ["INFRA_HW_CPUINFO"]):
            if not l.strip():
                fecha(bloco); bloco = {}; continue
            k, _, v = l.partition(":")
            bloco[k.strip()] = v.strip()
        fecha(bloco)
    except OSError:
        pass
    n = len(nucleos) if nucleos and (None, None) not in nucleos else None
    return {"modelo": modelo, "nucleos": n, "threads": threads or None}

def ram_gib():
    try:
        for l in open(os.environ["INFRA_HW_MEMINFO"]):
            if l.startswith("MemTotal:"):
                return round(int(l.split()[1]) / 1048576, 1)
    except (OSError, ValueError, IndexError):
        pass
    return None

gpus = []
for r in csv.reader(io.StringIO(os.environ["INFRA_HW_GPUS"]), skipinitialspace=True):
    if not r:
        continue
    r += [None] * (6 - len(r))
    gpus.append({"nome": r[0], "vram_mib": num(r[1]), "watts": num(r[2]),
                 "teto_w": num(r[3]), "teto_max_w": num(r[4]), "driver": r[5]})

c = cpu()
c["watts"] = int(os.environ["INFRA_HW_CPUW"]) if os.environ["INFRA_HW_CPUW"] else None
psu = {"legivel": False, "motivo": "a fonte não se informa ao sistema; a potência está na etiqueta dela"}
soma = None
if c["watts"] is not None and gpus and all(g["watts"] is not None for g in gpus):
    soma = round(c["watts"] + sum(g["watts"] for g in gpus))

if os.environ["INFRA_HW_JSON"] == "1":
    print(json.dumps({"cpu": c, "ram_gib": ram_gib(), "gpus": gpus, "psu": psu,
                      "soma_cpu_gpu_w": soma}, ensure_ascii=False))
    raise SystemExit(0)

def w(v):
    return "—" if v is None else f"{v:g} W"

print("== CPU")
nuc = f"{c['nucleos']} núcleos / " if c["nucleos"] else ""
thr = f"{c['threads']} threads" if c["threads"] else "threads não lidas"
print(f"  {c['modelo'] or 'modelo não lido'} · {nuc}{thr}")
if c["watts"] is None:
    print("  consumo agora: não legível desta conta (RAPL é do root)")
else:
    print(f"  consumo agora: {c['watts']} W (pacote, amostra de 1 s)")
print(); print("== RAM")
r = ram_gib()
print(f"  {r:g} GiB" if r is not None else "  não lida")
for i, g in enumerate(gpus):
    print(); print(f"== GPU {i}")
    vram = f"{g['vram_mib'] / 1024:.0f} GiB" if g["vram_mib"] else "VRAM não lida"
    print(f"  {g['nome']} · {vram} · driver {g['driver']}")
    print(f"  consumo agora: {w(g['watts'])} · teto configurado: {w(g['teto_w'])} · teto máximo da placa: {w(g['teto_max_w'])}")
if not gpus:
    print(); print("== GPU"); print("  nenhuma listada pelo nvidia-smi")
print(); print("== fonte de alimentação (PSU)")
print(f"  não lida: {psu['motivo']}")
if soma is not None:
    print(); print("== soma medida agora")
    print(f"  CPU + GPU = {soma} W (fora placa-mãe, discos, ventoinhas e monitor)")
PY
}

gpu() {
  local json=0 a q p apps_ok=1
  for a in "$@"; do
    case "$a" in
      --json) json=1 ;;
      *) echo "uso: infra gpu [--json]" >&2; exit 2 ;;
    esac
  done
  exigir_nvidia_smi || exit 3
  q=$(nvidia-smi --query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit,clocks.sm,pstate \
        --format=csv,noheader,nounits) \
    || { echo "infra: erro: nvidia-smi falhou — GPU não lida" >&2; exit 5; }
  p=$(nvidia-smi --query-compute-apps=gpu_bus_id,pid,process_name,used_memory --format=csv,noheader,nounits 2>/dev/null) \
    || { p=""; apps_ok=0; }
  INFRA_GPU_Q="$q" INFRA_GPU_P="$p" INFRA_GPU_APPS_OK="$apps_ok" INFRA_GPU_JSON="$json" python3 - <<'PY'
import csv, io, json, os

def num(s):
    try:
        return round(float(s), 1)
    except (TypeError, ValueError):
        return None

def linhas(var):
    return [r for r in csv.reader(io.StringIO(os.environ[var]), skipinitialspace=True) if r]

gpus = []
for r in linhas("INFRA_GPU_Q"):
    r += [None] * (10 - len(r))
    gpus.append({"indice": r[0], "nome": r[1], "uso_pct": num(r[2]), "vram_usada_mib": num(r[3]),
                 "vram_total_mib": num(r[4]), "temp_c": num(r[5]), "watts": num(r[6]),
                 "teto_w": num(r[7]), "clock_mhz": num(r[8]), "pstate": r[9]})
apps_ok = os.environ["INFRA_GPU_APPS_OK"] == "1"
procs = []
for r in linhas("INFRA_GPU_P"):
    r += [None] * (4 - len(r))
    procs.append({"pid": r[1], "processo": r[2], "vram_mib": num(r[3])})

if os.environ["INFRA_GPU_JSON"] == "1":
    print(json.dumps({"gpus": gpus, "processos": procs if apps_ok else None,
                      "processos_motivo": None if apps_ok else "nvidia-smi não listou processos"},
                     ensure_ascii=False))
    raise SystemExit(0)

def f(v, u):
    return "—" if v is None else f"{v:g}{u}"

for g in gpus:
    print(f"== GPU {g['indice']}: {g['nome']} ({g['pstate'] or '—'})")
    print(f"  uso {f(g['uso_pct'], '%')} · VRAM {f(g['vram_usada_mib'], '')} / {f(g['vram_total_mib'], ' MiB')}"
          f" · {f(g['temp_c'], ' °C')} · {f(g['watts'], '')} / {f(g['teto_w'], ' W')} · {f(g['clock_mhz'], ' MHz')}")
if not gpus:
    print("== GPU"); print("  nenhuma listada pelo nvidia-smi")
print(); print("== processos na GPU")
if not apps_ok:
    print("  não listados: nvidia-smi recusou a consulta de processos")
elif not procs:
    print("  (nenhum)")
for p in procs:
    print(f"  {p['pid']}  {p['processo']}  {f(p['vram_mib'], ' MiB')}")
PY
}

# Das linhas «nome estado saude» de uma stack, as do serviço pedido, pelo nome do contêiner ou da composição.
_conteineres_do_servico() {  # $1=linhas $2=serviço
  local nome est saude rotulo
  while read -r nome est saude; do
    [ -n "$nome" ] || continue
    rotulo="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.service"}}' "$nome" 2>/dev/null || true)"
    if [ "$nome" = "$2" ] || [ "$rotulo" = "$2" ]; then
      printf '%s %s %s\n' "$nome" "$est" "$saude"
    fi
  done <<<"$1"
}

# Reinicia contêineres de uma stack. Com algum em execução, o parado fica como está, porque pode ser de
# uso único; com todos parados, todos se iniciam, como no reinício de um contêiner ou de uma unit parada.
_reiniciar_conteineres_da_stack() {  # $1=slug $2=linhas «nome estado saude» ; resto: opções
  local slug="$1" linhas="$2" esperar=1 nome est _saude
  shift 2
  while [ $# -gt 0 ]; do
    case "$1" in
      --nao-esperar) esperar=0 ;;
      -*) ajuda_recusar_flag ops reiniciar "$1" ;;
      *) ajuda_recusar_uso ops reiniciar --recebido "$1" ;;
    esac
    shift
  done
  exigir_sujeito "ops reiniciar" || return $?

  local -a alvos=() parados=()
  while read -r nome est _saude; do
    [ -n "$nome" ] || continue
    case "$est" in
      running|restarting|paused) alvos+=("$nome") ;;
      *) parados+=("$nome") ;;
    esac
  done <<<"$linhas"
  if [ "${#alvos[@]}" -eq 0 ]; then
    alvos=("${parados[@]}")
    parados=()
  fi

  if [ "$esperar" = 1 ]; then
    if ! docker restart "${alvos[@]}" >/dev/null; then
      printf 'ops: erro: docker restart falhou na stack %s — confira com: ops ler instancia stack:%s\n' "$slug" "$slug" >&2
      return 3
    fi
    for nome in "${alvos[@]}"; do
      printf 'contêiner %s reiniciado: %s\n' "$nome" "$(docker ps -a --filter "name=^${nome}\$" --format '{{.Status}}')"
    done
  else
    if ! systemd-run --user --collect --quiet --unit="infra-restart-$$" docker restart "${alvos[@]}"; then
      printf 'ops: erro: não consegui despachar o reinício da stack %s\n' "$slug" >&2
      return 3
    fi
    printf 'reinício despachado destacado: %s; conferir com: ops ler instancia stack:%s\n' "${alvos[*]}" "$slug"
  fi
  if [ "${#parados[@]}" -gt 0 ]; then
    printf 'parado, não reiniciado: %s; para subir: ops subir instancia stack:%s\n' "${parados[*]}" "$slug"
  fi
}

# Alvo pode ser contêiner OU unit --user, e o ato ramifica: nome de contêiner
# passado a `systemctl --user restart` falha DENTRO da unit destacada, o
# --collect recolhe a falha e o echo de sucesso já saiu no processo de fora,
# que nunca vê o código de saída.
# Por isso: síncrono e conferido por padrão; destacado só onde o restart mata a
# própria chamada — o porta — ou sob --nao-esperar explícito.
INFRA_UNIT_AUTO="${INFRA_UNIT_AUTO:-porta}"

restart() {
  if [ "${1:-}" = "coleta" ]; then shift; _coleta_reiniciar_cmd 1 "$@"; return $?; fi
  if _e_unidade_coleta "${1:-}"; then _coleta_reiniciar_cmd 0 "$@"; return $?; fi
  local esperar=1 alvo=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --nao-esperar) esperar=0 ;;
      --) shift; alvo="${1:-}" ;;
      -*) echo "erro: opção desconhecida em restart: $1" >&2; exit 2 ;;
      *)  alvo="$1" ;;
    esac
    shift
  done
  [ -n "$alvo" ] || { echo "erro: restart exige alvo explícito — não reinicia tudo" >&2; exit 2; }
  exigir_sujeito "infra restart" || exit $?

  if [ "$alvo" = "leitor" ] || [ "$alvo" = "leitor.service" ]; then
    if [ -n "${INFRA_LEITOR_RESTART_CMD:-}" ]; then
      "$INFRA_LEITOR_RESTART_CMD" leitor.service >/dev/null \
        || { echo "erro: restart de leitor.service falhou — ver: infra logs leitor.service" >&2; exit 1; }
    else
      sudo -n /usr/bin/systemctl restart leitor.service >/dev/null \
        || { echo "erro: sudo systemctl restart leitor.service falhou — ver: infra logs leitor.service" >&2; exit 1; }
    fi
    echo "unit leitor.service reiniciada"
    return
  fi

  if e_conteiner "$alvo"; then
    if [ "$esperar" = 1 ]; then
      docker restart "$alvo" >/dev/null \
        || { echo "erro: docker restart falhou em $alvo — nada garantido." >&2; exit 1; }
      echo "contêiner $alvo reiniciado: $(docker ps -a --format '{{.Names}}\t{{.Status}}' | grep -P "^$alvo\t" | cut -f2)"
    else
      systemd-run --user --collect --quiet --unit="infra-restart-$$" docker restart "$alvo" \
        || { echo "erro: não consegui despachar o restart de $alvo." >&2; exit 1; }
      echo "restart do contêiner $alvo despachado destacado; conferir com: infra estado $alvo"
    fi
    return
  fi

  if e_unit "$alvo"; then
    if [ "$(systemctl --user show -p NeedDaemonReload --value -- "$alvo" 2>/dev/null || true)" = "yes" ]; then
      systemctl --user daemon-reload \
        || { echo "erro: systemctl --user daemon-reload falhou antes de reiniciar $alvo." >&2; exit 1; }
    fi
    if [ "$esperar" = 1 ] && [ "${alvo%.service}" != "${INFRA_UNIT_AUTO%.service}" ]; then
      systemctl --user restart "$alvo" \
        || { echo "erro: systemctl --user restart falhou em $alvo — ver: infra logs $alvo" >&2; exit 1; }
      echo "unit $alvo reiniciada: $(systemctl --user is-active -- "$alvo" || true)"
    else
      # destacar a execucao nao adia o restart. A porta precisa devolver o
      # resultado de release antes que o systemd encerre seu cgroup.
      local atraso=() nota="" comando=(systemctl --user restart "$alvo")
      if [ "${alvo%.service}" = "${INFRA_UNIT_AUTO%.service}" ]; then
        atraso=(--on-active=5s --timer-property=AccuracySec=100ms)
        nota="; agendado para daqui a 5 s"
        # Quem está no meio de uma chamada pela porta recebe o desfecho antes de ela sair do ar.
        comando=(/bin/bash "$(readlink -f "$AQUI/_ops/_reiniciar_drenando.sh")" "$alvo")
      fi
      systemd-run --user --collect --quiet --unit="infra-restart-$$" "${atraso[@]}" "${comando[@]}" \
        || { echo "erro: não consegui despachar o restart de $alvo." >&2; exit 1; }
      echo "restart da unit $alvo despachado destacado$nota; conferir com: infra estado $alvo"
    fi
    return
  fi

  # sem bus o `systemctl --user cat` também falha: dizer "não é unit" esconderia a causa
  if ! systemctl --user show-environment >/dev/null 2>&1; then
    if declare -F ops_recusar >/dev/null 2>&1; then
      ops_recusar 3 "dependencia-sem-resposta" "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-reiniciar}" "$alvo" \
        "interface-de-verbo:ops#codigos-de-saida" \
        "Sessão systemd --user indisponível; confira a saúde do host antes de repetir." \
        "ops ler instancia estado"
    fi
    echo "erro: sem bus do systemd --user (XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR, DBUS_SESSION_BUS_ADDRESS=$DBUS_SESSION_BUS_ADDRESS)." >&2
    echo "       '$alvo' não foi achado nem reiniciado; rode como a conta dona das units, com a sessão de usuário viva (loginctl enable-linger)." >&2
    exit 3
  fi
  if declare -F ops_recusar >/dev/null 2>&1; then
    ops_recusar 1 "alvo-inexistente" "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-reiniciar}" "$alvo" \
      "interface-de-verbo:ops#codigos-de-saida" \
      "Confira a chave do alvo antes de repetir." \
      "ops listar instancia" "alvo=$alvo"
  fi
  echo "erro: '$alvo' não é contêiner conhecido (docker ps -a) nem unit --user (systemctl --user cat)." >&2
  echo "       nada foi reiniciado; confira o nome com: ops ler instancia estado" >&2
  exit 1
}

# `infra remover <alvo> [--ver]` — tira o que ficou de pé fora do declarado (balde #2856 linha 17):
# contêiner avulso (sem stack compose, subido à mão: kind_gould, 15/10/2026), unit transitória que
# falhou e unit da conta que ninguém declara (jaiminho-server, 27/09/2026). Não havia verbo, e o
# resíduo virava ato do dono no host. O declarado não sai por aqui: contêiner de stack é `infra
# down`, unit declarada no core ou no harness sai por PR no repositório que a declara. Cada ramo
# deixa a volta antes do ato: a inspeção do contêiner (imagem, montagens, portas, comando) é
# gravada antes do rm e a imagem fica no disco; o arquivo da unit vai para uma leva da quarentena
# e volta com mv enquanto a leva viver; a transitória só sai da lista, e o registro dela segue no
# journal. --ver mostra o que se sabe e o que aconteceria, sem efeito e sem identidade. O que a casa
# ainda declara é recusado com saída 1, com ou sem --ver.
INFRA_REMOVIDOS="${INFRA_REMOVIDOS:-$PLATAFIRMA_INSTANCIA/var/log/infra/removidos}"
INFRA_QUARENTENA="${INFRA_QUARENTENA:-$PLATAFIRMA_INSTANCIA/var/quarentena}"
INFRA_UNITS_DIR="${INFRA_UNITS_DIR:-$HOME/.config/systemd/user}"
INFRA_DECLARADOS="${INFRA_DECLARADOS:-$PLATAFIRMA_RELEASE/core/deploy:$PLATAFIRMA_RELEASE/harness/deploy-harness:$AQUI/../registro}"

_declarado_em() {  # $1=nome sem .service; imprime o primeiro arquivo declarado que o cita
  local d f IFS=:
  for d in $INFRA_DECLARADOS; do
    [ -e "$d" ] || continue
    f=$(grep -rlwF -- "$1" "$d" 2>/dev/null | head -n 1)
    [ -n "$f" ] && { printf '%s\n' "$f"; return 0; }
  done
  return 1
}

_inspecao_campo() {  # stdin=docker inspect; $1=resumo|projeto|servico|imagem
  python3 -c '
import json, sys
d = json.load(sys.stdin)[0]
cfg, st = d.get("Config") or {}, d.get("State") or {}
proj = (cfg.get("Labels") or {}).get("com.docker.compose.project") or ""
if sys.argv[1] == "projeto":
    print(proj); raise SystemExit(0)
if sys.argv[1] == "servico":
    print((cfg.get("Labels") or {}).get("com.docker.compose.service") or ""); raise SystemExit(0)
if sys.argv[1] == "imagem":
    print(cfg.get("Image") or ""); raise SystemExit(0)
mont = ["%s -> %s (%s)" % (m.get("Source"), m.get("Destination"), "rw" if m.get("RW") else "ro")
        for m in d.get("Mounts") or []]
portas = []
for p, b in ((d.get("NetworkSettings") or {}).get("Ports") or {}).items():
    if b:
        portas += ["%s -> %s:%s" % (p, x.get("HostIp"), x.get("HostPort")) for x in b]
    else:
        portas.append("%s (não publicada)" % p)
cmd = " ".join((cfg.get("Entrypoint") or []) + (cfg.get("Cmd") or []))
print("contêiner: %s" % (d.get("Name") or "").lstrip("/"))
print("imagem:    %s" % (cfg.get("Image") or "-"))
print("criado:    %s" % (d.get("Created") or "-"))
print("estado:    %s" % (st.get("Status") or "-"))
print("comando:   %s" % (cmd or "-"))
print("montagens: %s" % ("; ".join(mont) or "nenhuma"))
print("portas:    %s" % ("; ".join(portas) or "nenhuma"))
print("stack:     %s" % (proj or "nenhuma (avulso)"))
' "$1"
}

# Confere se o projeto compose `$1` pertence a uma stack declarada na projeção de stacks
# (DEPLOY_TOPO_ARQUIVO em testes ou $PF_PROJECOES_DIR/current/stacks.json no ar).
# Imprime o slug da stack e sai 0 quando registrada — ou quando a projeção está ausente/ilegível
# (fail-closed: nunca remove contêiner de stack se não puder provar que o projeto não é declarado).
# Sai 1 somente quando a projeção é lida com sucesso e nenhuma stack declara esse projeto.
_stack_do_projeto_compose() {  # $1=projeto compose
  local proj="$1" arq
  arq="${DEPLOY_TOPO_ARQUIVO:-${PF_PROJECOES_DIR:-$PF_RELEASE_RAIZ/projecoes}/current/stacks.json}"
  python3 - "$proj" "$arq" <<'PY'
import json, pathlib, re, sys

proj = sys.argv[1].strip()
arq = pathlib.Path(sys.argv[2])
if not proj:
    raise SystemExit(1)
try:
    dados = json.loads(arq.read_text(encoding="utf-8"))
except Exception:
    print(proj)
    raise SystemExit(0)

bruto = dados.get("stacks") if isinstance(dados, dict) and "stacks" in dados else dados
itens = []
if isinstance(bruto, list):
    for s in bruto:
        if isinstance(s, dict):
            slug = str(s.get("slug") or "").strip()
            if slug:
                itens.append((slug, s))
elif isinstance(bruto, dict):
    for k, s in bruto.items():
        if isinstance(s, dict):
            slug = str(s.get("slug") or k).strip()
            if slug:
                itens.append((slug, s))
else:
    print(proj)
    raise SystemExit(0)

if not itens and not (isinstance(bruto, (list, dict)) and "stacks" in dados):
    print(proj)
    raise SystemExit(0)

def _compose_lista(val):
    if isinstance(val, str):
        s = val.strip()
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if str(x).strip()]
            except Exception:
                pass
        return [s] if s else []
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    return []

def _nome_topo_compose(caminho: pathlib.Path) -> str:
    try:
        texto = caminho.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for ln in texto.splitlines():
        m = re.match(r'^name\s*:\s*["\']?([A-Za-z0-9_.-]+)["\']?\s*(?:#.*)?$', ln)
        if m:
            return m.group(1)
    return ""

for slug, info in itens:
    if proj == slug:
        print(slug)
        raise SystemExit(0)
    proj_decl = str(info.get("projeto") or "").strip()
    if proj_decl and proj == proj_decl:
        print(slug)
        raise SystemExit(0)
    for c in _compose_lista(info.get("compose")):
        cp = pathlib.Path(c)
        if cp.is_file() and _nome_topo_compose(cp) == proj:
            print(slug)
            raise SystemExit(0)

raise SystemExit(1)
PY
}

# Diz se a composição atual da stack ainda declara o serviço ou o volume, em qualquer perfil.
# Sai 0 quando declara e 1 quando já não declara. Composição ilegível sai 0, porque sem ela não se
# prova que o alvo é sobra. Volume externo e volume renomeado sobre a mesma chave contam como declarados.
_composicao_declara() {  # $1=stack $2=services|volumes $3=chave na composição $4=nome no docker
  local composicao rc=0
  exigir_stack_ajudante || return 0
  composicao="$("$STACK_AJUDANTE" compose "$1" config --profile '*' --format json 2>/dev/null)" || return 0
  python3 -c '
import json, sys
parte, chave, nome = sys.argv[1:4]
try:
    composicao = json.load(sys.stdin)
    if not composicao["services"]:
        raise ValueError("composição sem serviço")
    declarados = composicao.get(parte) or {}
    campo = "container_name" if parte == "services" else "name"
    nomes = {(item or {}).get(campo) for item in declarados.values()}
except (ValueError, KeyError, TypeError, AttributeError):
    raise SystemExit(0)
raise SystemExit(0 if chave in declarados or nome in nomes else 10)
' "$2" "$3" "$4" <<<"$composicao" || rc=$?
  [ "$rc" -ne 10 ]
}

# A recusa afirma que nada foi tocado, e por isso só vale antes da primeira remoção da chamada
# (`removidos`, de `remover`); depois dela, a saída fica indeterminada.
_recusar_limpeza() {  # $1=saída $2=código $3=alvo $4=texto curto; resto: fatos do molde (nome=valor)
  local saida="$1" codigo="$2" alvo="$3" texto="$4"
  shift 4
  if [ "${removidos:-0}" -gt 0 ]; then
    echo "ops: $texto" >&2
    exit 5
  fi
  ops_recusar "$saida" "$codigo" "ops limpar" "$alvo" "interface-de-verbo:ops#obrigacoes" \
    "$texto" "ops limpar --help" "$@"
}

# Recusa o alvo que a casa ainda declara.
_recusar_declarado() {  # $1=alvo $2=texto curto; resto: fatos do molde (nome=valor)
  local alvo="$1" texto="$2"
  shift 2
  _recusar_limpeza 1 "recurso-declarado" "$alvo" "$texto" "recurso=$alvo" "$@"
}

_remover_conteiner() {  # $1=contêiner $2=ver
  local c="$1" ver="$2" j proj img arq stack_reg servico sobra=""
  j=$(docker inspect -- "$c" 2>/dev/null) || { echo "infra: erro: docker inspect falhou em $c — nada removido" >&2; exit 5; }
  printf '%s' "$j" | _inspecao_campo resumo \
    || { echo "infra: erro: inspeção de $c ilegível — nada removido" >&2; exit 5; }
  proj=$(printf '%s' "$j" | _inspecao_campo projeto)
  img=$(printf '%s' "$j" | _inspecao_campo imagem)
  if [ -n "$proj" ]; then
    sobra="o projeto compose '$proj' não é de stack declarada"
    if stack_reg=$(_stack_do_projeto_compose "$proj"); then
      servico=$(printf '%s' "$j" | _inspecao_campo servico)
      if _composicao_declara "$stack_reg" services "$servico" "$c"; then
        _recusar_declarado "$c" "$c é da stack $stack_reg; derrube a stack antes de remover" "stack=$stack_reg"
      fi
      sobra="a stack $stack_reg já não declara este contêiner"
    fi
  fi
  if [ "$ver" = 1 ]; then
    if [ -n "$proj" ]; then
      echo "removível: sim — $sobra; sem --ver, a inspeção vai para $INFRA_REMOVIDOS e o contêiner e eventuais volumes anônimos saem (a imagem e volumes nomeados ficam)"
    else
      echo "removível: sim — sem --ver, a inspeção vai para $INFRA_REMOVIDOS e o contêiner e eventuais volumes anônimos saem (a imagem fica)"
    fi
    return 0
  fi
  mkdir -p "$INFRA_REMOVIDOS" 2>/dev/null || { echo "infra: erro: não consegui criar $INFRA_REMOVIDOS — nada removido" >&2; exit 3; }
  arq="$INFRA_REMOVIDOS/$c-$(date +%Y%m%dT%H%M%S).json"
  printf '%s\n' "$j" > "$arq" 2>/dev/null || { echo "infra: erro: não consegui gravar a inspeção em $arq — nada removido" >&2; exit 3; }
  docker rm -f -v -- "$c" >/dev/null || { echo "infra: erro: docker rm falhou em $c — a inspeção ficou em $arq" >&2; exit 1; }
  if e_conteiner "$c"; then
    echo "infra: erro: $c ainda aparece em docker ps -a depois do rm" >&2
    exit 1
  fi
  echo "removido: $c · inspeção guardada em $arq · a imagem ${img:-?} segue no disco"
}

_inspecao_rede_campo() {  # stdin=docker network inspect; $1=resumo|projeto|endpoints
  python3 -c '
import json, sys
d = json.load(sys.stdin)[0]
labels = d.get("Labels") or {}
proj = labels.get("com.docker.compose.project") or ""
if sys.argv[1] == "projeto":
    print(proj); raise SystemExit(0)
conts = d.get("Containers") or {}
nomes = sorted((v.get("Name") or k) for k, v in conts.items())
if sys.argv[1] == "endpoints":
    print(", ".join(nomes)); raise SystemExit(0)
print("rede:      %s" % (d.get("Name") or "-"))
print("driver:    %s (%s)" % (d.get("Driver") or "-", d.get("Scope") or "-"))
print("criada:    %s" % (d.get("Created") or "-"))
print("endpoints: %s" % (", ".join(nomes) or "nenhum (vazia)"))
print("stack:     %s" % (proj or "nenhuma (avulsa)"))
' "$1"
}

_remover_rede() {  # $1=rede $2=ver
  local r="$1" ver="$2" j proj endpoints arq stack_reg
  j=$(docker network inspect -- "$r" 2>/dev/null) || { echo "infra: erro: docker network inspect falhou em $r — nada removido" >&2; exit 5; }
  printf '%s' "$j" | _inspecao_rede_campo resumo \
    || { echo "infra: erro: inspeção da rede $r ilegível — nada removido" >&2; exit 5; }
  proj=$(printf '%s' "$j" | _inspecao_rede_campo projeto)
  endpoints=$(printf '%s' "$j" | _inspecao_rede_campo endpoints)
  if [ -n "$proj" ]; then
    if stack_reg=$(_stack_do_projeto_compose "$proj"); then
      _recusar_declarado "$r" "$r é da stack $stack_reg; derrube a stack antes de remover" "stack=$stack_reg"
    fi
  fi
  if [ "$ver" = 1 ]; then
    if [ -n "$proj" ]; then
      echo "removível: sim — projeto compose '$proj' não está em stacks.yaml; sem --ver, a inspeção vai para $INFRA_REMOVIDOS e a rede sai"
    else
      echo "removível: sim — sem --ver, a inspeção vai para $INFRA_REMOVIDOS e a rede sai"
    fi
    return 0
  fi
  mkdir -p "$INFRA_REMOVIDOS" 2>/dev/null || { echo "infra: erro: não consegui criar $INFRA_REMOVIDOS — nada removido" >&2; exit 3; }
  arq="$INFRA_REMOVIDOS/rede-$r-$(date +%Y%m%dT%H%M%S).json"
  printf '%s\n' "$j" > "$arq" 2>/dev/null || { echo "infra: erro: não consegui gravar a inspeção em $arq — nada removido" >&2; exit 3; }
  docker network rm -- "$r" || { echo "infra: erro: docker network rm falhou em $r — a inspeção ficou em $arq" >&2; exit 1; }
  if e_rede "$r"; then
    echo "infra: erro: $r ainda aparece em docker network ls depois do rm" >&2
    exit 1
  fi
  echo "removida: rede $r · inspeção guardada em $arq"
}

_inspecao_volume_campo() {  # stdin=docker volume inspect; $1=resumo|projeto|chave|anonimo
  python3 -c '
import json, re, sys
d = json.load(sys.stdin)[0]
nome = str(d.get("Name") or "")
labels = d.get("Labels") or {}
proj = labels.get("com.docker.compose.project") or ""
eh_anonimo = ("com.docker.volume.anonymous" in labels) or (
    bool(re.fullmatch(r"[0-9a-f]{64}", nome)) and not labels.get("com.docker.compose.volume")
)
if sys.argv[1] == "projeto":
    print(proj); raise SystemExit(0)
if sys.argv[1] == "chave":
    print(labels.get("com.docker.compose.volume") or ""); raise SystemExit(0)
if sys.argv[1] == "anonimo":
    print("sim" if eh_anonimo else "nao"); raise SystemExit(0)
print("volume:    %s" % (nome or "-"))
print("driver:    %s" % (d.get("Driver") or "-"))
print("criado:    %s" % (d.get("CreatedAt") or "-"))
print("tipo:      %s" % ("anônimo" if eh_anonimo else "nomeado"))
print("stack:     %s" % (proj or "nenhuma (avulso)"))
' "$1"
}

_remover_volume() {  # $1=volume $2=ver $3=confirmar
  local v="$1" ver="$2" confirmar="${3:-0}" j proj anonimo arq stack_reg em_uso chave sobra=""
  j=$(docker volume inspect -- "$v" 2>/dev/null) || { echo "infra: erro: docker volume inspect falhou em $v — nada removido" >&2; exit 5; }
  printf '%s' "$j" | _inspecao_volume_campo resumo \
    || { echo "infra: erro: inspeção do volume $v ilegível — nada removido" >&2; exit 5; }
  proj=$(printf '%s' "$j" | _inspecao_volume_campo projeto)
  anonimo=$(printf '%s' "$j" | _inspecao_volume_campo anonimo)
  if [ -n "$proj" ]; then
    sobra="o projeto compose '$proj' não é de stack declarada"
    if stack_reg=$(_stack_do_projeto_compose "$proj"); then
      chave=$(printf '%s' "$j" | _inspecao_volume_campo chave)
      if _composicao_declara "$stack_reg" volumes "$chave" "$v"; then
        _recusar_declarado "$v" "$v é da stack $stack_reg, que ainda o declara; tire-o da composição e suba a stack antes de remover" \
          "stack=$stack_reg" "volume=$v"
      fi
      sobra="a stack $stack_reg já não declara este volume"
    fi
  fi
  em_uso=$(docker ps -a --filter "volume=$v" --format '{{.Names}}' 2>/dev/null | paste -sd ',' -)
  if [ -n "$em_uso" ]; then
    _recusar_limpeza 1 "volume-em-uso" "$v" "$v está montado em contêiner ($em_uso); desmonte antes de remover" \
      "volume=$v" "conteineres=$em_uso"
  fi
  if [ "$anonimo" != "sim" ]; then
    if [ "$ver" = 1 ]; then
      echo "removível: com --confirmar — volume nomeado sem contêiner${sobra:+, e $sobra}; repita com --confirmar para apagar sem volta"
      return 0
    fi
    if [ "$confirmar" != 1 ]; then
      _recusar_limpeza 2 "volume-sem-confirmacao" "$v" \
        "$v é volume nomeado; volumes nomeados guardam dado e exigem --confirmar para sair por ops limpar instancia" \
        "volume=$v"
    fi
  elif [ "$ver" = 1 ]; then
    if [ -n "$proj" ]; then
      echo "removível: sim — volume anônimo, e $sobra; sem --ver, a inspeção vai para $INFRA_REMOVIDOS e o volume sai"
    else
      echo "removível: sim — volume anônimo avulso; sem --ver, a inspeção vai para $INFRA_REMOVIDOS e o volume sai"
    fi
    return 0
  fi
  mkdir -p "$INFRA_REMOVIDOS" 2>/dev/null || { echo "infra: erro: não consegui criar $INFRA_REMOVIDOS — nada removido" >&2; exit 3; }
  arq="$INFRA_REMOVIDOS/volume-$v-$(date +%Y%m%dT%H%M%S).json"
  printf '%s\n' "$j" > "$arq" 2>/dev/null || { echo "infra: erro: não consegui gravar a inspeção em $arq — nada removido" >&2; exit 3; }
  docker volume rm -- "$v" >/dev/null || { echo "infra: erro: docker volume rm falhou em $v — a inspeção ficou em $arq" >&2; exit 1; }
  if e_volume "$v"; then
    echo "infra: erro: $v ainda aparece em docker volume ls depois do rm" >&2
    exit 1
  fi
  echo "removido: volume $v · inspeção guardada em $arq"
}

_remover_unit() {  # $1=unit (.service) $2=ver
  local u="$1" ver="$2" transit ativo frag dir dono decl leva
  transit=$(systemctl --user show -p Transient --value -- "$u" 2>/dev/null || true)
  ativo=$(systemctl --user show -p ActiveState --value -- "$u" 2>/dev/null || true)
  frag=$(systemctl --user show -p FragmentPath --value -- "$u" 2>/dev/null || true)
  printf 'unit:        %s\ntransitória: %s\nestado:      %s\narquivo:     %s\n' \
    "$u" "${transit:-?}" "${ativo:-?}" "${frag:-nenhum}"

  if [ "$transit" = yes ]; then
    if [ "$ver" = 1 ]; then
      echo "removível: sim — sem --ver, sai da lista de units (reset-failed); o registro segue no journal: ops ler telemetria $u"
      return 0
    fi
    systemctl --user stop -- "$u" 2>/dev/null || true
    systemctl --user reset-failed -- "$u" 2>/dev/null || { echo "ops: erro: reset-failed recusado em $u" >&2; exit 1; }
    echo "removida: $u saiu da lista de units · o registro segue no journal: ops ler telemetria $u"
    return 0
  fi

  if [ "${u%.service}" = "${INFRA_UNIT_AUTO%.service}" ]; then
    _recusar_declarado "$u" "$u é declarada; tire da declaração e suba de novo" \
      "unidade=$u" "declaracao=platafirma-porta@deploy/setup-ops.sh"
  fi
  if decl=$(_declarado_em "${u%.service}"); then
    _recusar_declarado "$u" "$u é declarada ($decl); tire da declaração e suba de novo" \
      "unidade=$u" "declaracao=$decl"
  fi
  case "$frag" in
    "$INFRA_UNITS_DIR"/*) ;;
    *) _recusar_limpeza 1 "unidade-fora-da-conta" "$u" \
         "o arquivo de $u (${frag:-nenhum}) não está em $INFRA_UNITS_DIR; a unidade é do sistema ou de pacote" \
         "unidade=$u" "motivo=o arquivo dela, ${frag:-que não existe}, é do sistema ou de pacote" ;;
  esac
  dir="$(dirname "$frag")"
  if [ ! -w "$dir" ]; then
    dono=$(stat -c %U -- "$dir" 2>/dev/null || echo "?")
    _recusar_limpeza 1 "unidade-fora-da-conta" "$u" \
      "$dir é de $dono, sem escrita desta conta; a unidade veio de um instalador rodado com sudo" \
      "unidade=$u" "motivo=a pasta dela, $dir, é de $dono, e esta conta não escreve lá"
  fi
  if [ "$ver" = 1 ]; then
    echo "removível: sim — sem --ver, a unit para, sai do boot (disable) e o arquivo vai para uma leva de $INFRA_QUARENTENA, de onde volta com mv"
    return 0
  fi
  leva="$INFRA_QUARENTENA/$(date +%Y%m%dT%H%M%S)-infra-remover"
  mkdir -p "$leva" 2>/dev/null || { echo "infra: erro: não consegui criar $leva — nada removido" >&2; exit 3; }
  systemctl --user stop -- "$u" 2>/dev/null || { echo "infra: erro: systemctl --user stop falhou em $u — nada movido" >&2; exit 1; }
  systemctl --user disable -- "$u" >/dev/null 2>&1 || true
  mv -- "$frag" "$leva/" || { echo "infra: erro: não consegui mover $frag — a unit está parada e desabilitada, o arquivo ficou" >&2; exit 1; }
  if [ -d "$INFRA_UNITS_DIR/$u.d" ]; then mv -- "$INFRA_UNITS_DIR/$u.d" "$leva/" || true; fi
  systemctl --user daemon-reload 2>/dev/null || true
  systemctl --user reset-failed -- "$u" >/dev/null 2>&1 || true
  echo "removida: $u parada e desabilitada · arquivo em $leva (volta: mv para $dir e daemon-reload)"
}

# Unit que segue rodando depois que o arquivo dela saiu da release: o link ficou sem destino,
# `systemctl cat` não a acha, e ela só para por nome.
_unit_sem_arquivo() {  # $1=unit (.service)
  ! e_unit "$1" && [ "$(systemctl --user show -p ActiveState --value -- "$1" 2>/dev/null)" = active ]
}

# Links de unit da conta cujo arquivo saiu da release, um por linha.
_links_sem_destino() {  # $@=units
  local u l
  for u in "$@"; do
    for l in "$HOME/.local/share/systemd/user/$u" "$HOME"/.local/share/systemd/user/*.wants/"$u" \
      "$INFRA_UNITS_DIR/$u" "$INFRA_UNITS_DIR"/*.wants/"$u"; do
      if [ -L "$l" ] && [ ! -e "$l" ]; then printf '%s\n' "$l"; fi
    done
  done
}

# Temporizador que saiu da release e deixou links na conta: o systemd segue tentando abrir o arquivo,
# e a conferência dos temporizadores não tem o que ler.
_remover_temporizador_sem_arquivo() {  # $1=nome sem sufixo $2=ver
  local nome="$1" ver="$2" decl l ficou=0
  local -a links=()
  mapfile -t links < <(_links_sem_destino "$nome.timer" "$nome.service")
  printf 'temporizador: %s\narquivo:      nenhum (saiu da release)\n' "$nome.timer"
  printf 'link:         %s\n' "${links[@]}"
  if decl=$(_declarado_em "$nome"); then
    _recusar_declarado "$nome.timer" "$nome é declarado ($decl); tire da declaração e suba de novo" \
      "unidade=$nome.timer" "declaracao=$decl"
  fi
  if [ "$ver" = 1 ]; then
    echo "removível: sim — sem --ver, o temporizador para e os links sem destino dele saem"
    return 0
  fi
  e_unit "$nome.timer" || systemctl --user stop -- "$nome.timer" >/dev/null 2>&1 || true
  for l in "${links[@]}"; do
    rm -f -- "$l" 2>/dev/null || { echo "infra: o link $l ficou: sem escrita desta conta" >&2; ficou=1; }
  done
  systemctl --user daemon-reload 2>/dev/null || true
  systemctl --user reset-failed -- "$nome.timer" "$nome.service" >/dev/null 2>&1 || true
  [ "$ficou" = 0 ] || exit 4
  echo "removido: $nome.timer e os links sem destino dele; o registro segue no journal"
}

_remover_unit_sem_arquivo() {  # $1=unit (.service) $2=ver
  local u="$1" ver="$2" decl l
  printf 'unit:        %s\nestado:      active\narquivo:     nenhum (saiu da release)\n' "$u"
  if decl=$(_declarado_em "${u%.service}"); then
    _recusar_declarado "$u" "$u é declarada ($decl); tire da declaração e suba de novo" \
      "unidade=$u" "declaracao=$decl"
  fi
  if [ "$ver" = 1 ]; then
    echo "removível: sim — sem --ver, a unit para e os links sem destino dela saem"
    return 0
  fi
  systemctl --user stop -- "$u" 2>/dev/null || { echo "infra: erro: systemctl --user stop falhou em $u — nada removido" >&2; exit 1; }
  while IFS= read -r l; do
    rm -f -- "$l" 2>/dev/null || echo "infra: AVISO — o link $l ficou: sem escrita desta conta" >&2
  done < <(_links_sem_destino "$u")
  systemctl --user daemon-reload 2>/dev/null || true
  systemctl --user reset-failed -- "$u" >/dev/null 2>&1 || true
  echo "removida: $u parada; o registro segue no journal"
}

_remover_um_alvo() {
  local alvo="$1" ver="$2" confirmar="${3:-0}" nome
  nome="${alvo%.service}"
  nome="${nome%.timer}"
  if e_conteiner "$alvo"; then _remover_conteiner "$alvo" "$ver"; return; fi
  if e_rede "$alvo"; then _remover_rede "$alvo" "$ver"; return; fi
  if e_volume "$alvo"; then _remover_volume "$alvo" "$ver" "$confirmar"; return; fi
  if e_unit "${alvo%.service}.service"; then _remover_unit "${alvo%.service}.service" "$ver"; return; fi
  if _unit_sem_arquivo "${alvo%.service}.service"; then _remover_unit_sem_arquivo "${alvo%.service}.service" "$ver"; return; fi
  if [ -n "$(_links_sem_destino "$nome.timer" "$nome.service")" ]; then _remover_temporizador_sem_arquivo "$nome" "$ver"; return; fi
  if ! systemctl --user show-environment >/dev/null 2>&1; then
    echo "erro: sem bus do systemd --user (XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR) — '$alvo' não foi achado nem removido" >&2
    exit 3
  fi
  _recusar_limpeza 1 "alvo-inexistente" "$alvo" \
    "$alvo não é contêiner, rede, volume nem unidade da conta; nada removido" "alvo=$alvo"
}

remover() {
  local ver=0 confirmar=0 removidos=0 a
  local -a alvos=()
  for a in "$@"; do
    case "$a" in
      --ver) ver=1 ;;
      --confirmar) confirmar=1 ;;
      -*) echo "erro: opção desconhecida em remover: $a (uso: ops limpar instancia <alvo>... [--ver] [--confirmar])" >&2; exit 2 ;;
      *) alvos+=("$a") ;;
    esac
  done
  [ "${#alvos[@]}" -gt 0 ] || { echo "erro: remover exige ao menos um alvo explícito" >&2; exit 2; }
  [ "$ver" = 1 ] || exigir_sujeito "ops limpar instancia" || exit 3
  for a in "${alvos[@]}"; do
    _remover_um_alvo "$a" "$ver" "$confirmar"
    if [ "$ver" = 0 ]; then removidos=$((removidos + 1)); fi
  done
}

# Ambiente de unit --user por drop-in (spec_porta-so-verbo §9: o shell saiu da porta, e
# editar ~/.config/systemd/user/<unit>.service.d/ e operacao de unit — capacidade infra).
# Escreve SO o drop-in 90-infra-env.conf (nunca a unit nem outros drop-ins), chave por
# chave, merge com o que ja esta nele; `systemctl daemon-reload` no fim. Nao reinicia:
# `infra restart <unit>` e ato separado, para a janela ser dita antes.
unit_env() {
  local unit="${1:-}"; shift || true
  [ -n "$unit" ] || { echo "uso: infra unit-env <unit> [--ver | CHAVE=VALOR...]" >&2; exit 2; }
  unit="${unit%.service}.service"
  e_unit "$unit" || { echo "erro: unit --user '$unit' nao existe (systemctl --user cat)" >&2; exit 2; }
  # DTs 390 e 479: ~/.config/systemd/user tem dono root de propósito; units da conta
  # moram em ~/.local/share/systemd/user, onde o systemd --user também lê drop-ins
  # <unit>.d/*.conf. Unit de root continua recusada (exit 4) abaixo.
  _dir_gravavel() { [ -w "$1" ] && [[ "$(stat -c %A -- "$1" 2>/dev/null)" == ??w* ]]; }
  local cfg_dir="${INFRA_UNITS_CONFIG_DIR:-}"
  if [ -z "$cfg_dir" ]; then
    local frag
    frag="$(systemctl --user show -p FragmentPath --value -- "$unit" 2>/dev/null || true)"
    if [[ "$frag" == "$HOME/.config/systemd/user/"* ]] || _dir_gravavel "$HOME/.config/systemd/user"; then
      cfg_dir="$HOME/.config/systemd/user"
    else
      cfg_dir="${XDG_DATA_HOME:-$HOME/.local/share}/systemd/user"
    fi
  fi
  local dir="$cfg_dir/$unit.d" arq
  # drop-in vence por ordem lexica (o ultimo ganha); `zz-` para passar por cima de
  # drop-in sem numero (capsula.conf), senao a chave gravada aqui perde calada.
  arq="$dir/zz-infra-env.conf"
  if [ $# -eq 0 ] || [ "${1:-}" = "--ver" ]; then
    echo "== ambiente efetivo de $unit (unit + drop-ins)"
    local ef
    ef="$(systemctl --user show -p Environment --value -- "$unit" | tr ' ' '\n' | grep . || true)"
    if [ -n "$ef" ]; then
      printf '%s\n' "$ef" | python3 - <<'PY'
import re, sys
SENS = re.compile(r"(?i)(?:^|_)(?:PASSWORD|PASSWD|PASS|PWD|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY|SIGNING_?KEY|AUTH_?KEY|CREDENTIAL|CLIENT_SECRET|DSN)(?:$|_)|^PGPASSWORD$")
for line in sys.stdin:
    s = line.rstrip("\n")
    if "=" in s:
        k, v = s.split("=", 1)
        if SENS.search(k) or "-----BEGIN " in v:
            print(f"{k}=<mascarado>")
            continue
    print(s)
PY
    else
      echo "(vazio)"
    fi
    echo; echo "== drop-in gerido por infra: $arq"
    if [ -f "$arq" ]; then
      python3 - "$arq" <<'PY'
import re, sys
SENS = re.compile(r"(?i)(?:^|_)(?:PASSWORD|PASSWD|PASS|PWD|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY|SIGNING_?KEY|AUTH_?KEY|CREDENTIAL|CLIENT_SECRET|DSN)(?:$|_)|^PGPASSWORD$")
with open(sys.argv[1], encoding="utf-8") as f:
    for line in f:
        s = line.rstrip("\n")
        if s.startswith("Environment=") and "=" in s[12:]:
            k, v = s[12:].split("=", 1)
            if SENS.search(k) or "-----BEGIN " in v:
                print(f"Environment={k}=<mascarado>")
                continue
        print(s)
PY
    else
      echo "(ainda nao existe)"
    fi
    return
  fi
  exigir_sujeito "ops trocar instancia configuracao:${unit%.service}" || exit $?
  _unit_env_validar "$unit" "$cfg_dir" "$dir" "$@" || exit $?
  mkdir -p "$dir"
  python3 - "$arq" "$@" <<'PY'
import os, sys, tempfile
from pathlib import Path

arq, novos = sys.argv[1], sys.argv[2:]
env = {}
creds = {}
segredos_dir = Path(
    os.environ.get("SEG_SECRETS_DIR")
    or os.path.join(os.environ.get("PLATAFIRMA_INSTANCIA", "/srv/platafirma/casa"), "segredos")
).resolve()

legado = os.path.join(os.path.dirname(arq), "90-infra-env.conf")  # nome antigo, perdia para capsula.conf
for fonte in (legado, arq):
    if os.path.exists(fonte):
        with open(fonte, encoding="utf-8") as fh:
            for l in fh:
                l = l.strip()
                if l.startswith("Environment=") and "=" in l[12:]:
                    k, v = l[12:].split("=", 1)
                    env[k] = v
                elif l.startswith("LoadCredential=") and ":" in l[15:]:
                    c, p = l[15:].split(":", 1)
                    creds[c] = p
if os.path.exists(legado):
    os.unlink(legado)

i = 0
while i < len(novos):
    a = novos[i]
    if a == "--credencial" or a.startswith("--credencial="):
        spec = novos[i + 1] if a == "--credencial" else a.split("=", 1)[1]
        i += 2 if a == "--credencial" else 1
        nome, ref = spec.split("=", 1)
        if ref == "":
            creds.pop(nome, None)
        else:
            stack, seg = ref.split("/", 1)
            creds[nome] = str((segredos_dir / stack / seg).resolve())
    else:
        k, v = a.split("=", 1)
        env[k] = v
        i += 1

linhas = ["[Service]\n"]
linhas.extend(f"Environment={k}={v}\n" for k, v in sorted(env.items()))
linhas.extend(f"LoadCredential={c}:{p}\n" for c, p in sorted(creds.items()))
corpo = "".join(linhas)
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(arq), prefix=".90-infra-env.")
with os.fdopen(fd, "w", encoding="utf-8") as f:
    f.write(corpo)
    f.flush()
    os.fsync(f.fileno())
os.chmod(tmp, 0o600)
os.rename(tmp, arq)
print(corpo, end="")
PY
  systemctl --user daemon-reload
  echo "daemon-reload feito; vale apos: ops reiniciar instancia ${unit%.service}"
}

_unit_env_dir_gravavel() { [ -w "$1" ] && [[ "$(stat -c %A -- "$1" 2>/dev/null)" == ??w* ]]; }

_unit_env_validar() {
  local unit="$1" cfg_dir="$2" dir="$3"
  shift 3
  python3 - "$unit" "$@" <<'PY'
import os, re, stat, sys
from pathlib import Path

unit, args = sys.argv[1], sys.argv[2:]
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
CRED_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
SEG_PART_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
SENS_RE = re.compile(
    r"(?i)(?:^|_)(?:PASSWORD|PASSWD|PASS|PWD|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|"
    r"ACCESS_?KEY|SIGNING_?KEY|AUTH_?KEY|CREDENTIAL|CLIENT_SECRET|DSN)(?:$|_)|^PGPASSWORD$"
)

def tem_controle(s: str) -> bool:
    return any(ord(c) < 0x20 or ord(c) == 0x7F for c in s)

segredos_dir = Path(
    os.environ.get("SEG_SECRETS_DIR")
    or os.path.join(os.environ.get("PLATAFIRMA_INSTANCIA", "/srv/platafirma/casa"), "segredos")
).resolve()

i = 0
while i < len(args):
    a = args[i]
    if a == "--credencial" or a.startswith("--credencial="):
        if a == "--credencial":
            i += 1
            if i >= len(args):
                print("erro: --credencial exige NOME=stack/segredo (ou NOME= para remover).", file=sys.stderr)
                sys.exit(2)
            spec = args[i]
        else:
            spec = a.split("=", 1)[1]
        if "=" not in spec or tem_controle(spec):
            print(f"erro: credencial invalida '{spec}' (use NOME=stack/segredo, sem caracteres de controle).", file=sys.stderr)
            sys.exit(2)
        nome, ref = spec.split("=", 1)
        if not CRED_NAME_RE.match(nome):
            print(f"erro: nome de credencial invalido '{nome}' (esperado ^[A-Za-z_][A-Za-z0-9_.-]*$).", file=sys.stderr)
            sys.exit(2)
        if ref != "":
            partes = ref.split("/")
            if len(partes) != 2 or any(p in ("", ".", "..") or not SEG_PART_RE.match(p) for p in partes):
                print(f"erro: referencia de segredo invalida '{ref}' (use <stack>/<segredo>).", file=sys.stderr)
                sys.exit(2)
            candidato = segredos_dir / partes[0] / partes[1]
            try:
                real = candidato.resolve()
                dentro = real.is_relative_to(segredos_dir)
            except OSError:
                dentro = False
            if not dentro:
                print(f"recusa: segredo '{ref}' escapa do cofre {segredos_dir}.", file=sys.stderr)
                sys.exit(4)
            if not real.is_file():
                print(
                    f"erro: segredo '{ref}' nao encontrado no cofre ({candidato}); "
                    f"grave antes com: seg segredo gravar {ref}",
                    file=sys.stderr,
                )
                sys.exit(3)
            modo = stat.S_IMODE(real.stat().st_mode)
            if modo & 0o077:
                print(
                    f"recusa: permissao aberta ({oct(modo)}) em {real}; "
                    f"segredo no cofre deve ser 0600/0400.",
                    file=sys.stderr,
                )
                sys.exit(4)
        i += 1
        continue
    if "=" not in a:
        print(f"erro: '{a}' nao e CHAVE=VALOR.", file=sys.stderr)
        sys.exit(2)
    k, v = a.split("=", 1)
    if tem_controle(k) or tem_controle(v):
        print(f"erro: caractere de controle ou quebra de linha recusado em '{k}'.", file=sys.stderr)
        sys.exit(2)
    if not KEY_RE.match(k):
        print(f"erro: chave invalida '{k}' (esperado ^[A-Za-z_][A-Za-z0-9_]*$).", file=sys.stderr)
        sys.exit(2)
    if SENS_RE.search(k) or "-----BEGIN " in v:
        print(
            f"recusa: '{k}' parece segredo — segredo nao vai em Environment= (variavel solta). "
            f"Guarde no cofre com 'seg segredo gravar <stack>/<nome>' (0600) e vincule a unit com "
            f"'ops trocar instancia configuracao:{unit.removesuffix('.service')} --credencial {k}=<stack>/<nome>' (LoadCredential=, entregue em $CREDENTIALS_DIRECTORY).",
            file=sys.stderr,
        )
        sys.exit(4)
    i += 1
PY
  if [ -d "$dir" ] && ! _unit_env_dir_gravavel "$dir"; then
    local dono
    dono="$(stat -c %U -- "$dir" 2>/dev/null || echo root)"
    echo "recusa: diretorio '$dir' pertence a '$dono' e nao e gravavel pelo usuario atual; unit de root exige rodar o setup da unit como root (sudo bash de deploy/units-da-instancia.json)." >&2
    return 4
  fi
  if [ ! -d "$dir" ] && [ -e "$cfg_dir" ] && ! _unit_env_dir_gravavel "$cfg_dir"; then
    local dono
    dono="$(stat -c %U -- "$cfg_dir" 2>/dev/null || echo root)"
    echo "recusa: diretorio '$cfg_dir' pertence a '$dono' e nao permite criar '$unit.d'; unit de root exige rodar o setup da unit como root (sudo bash de deploy/units-da-instancia.json)." >&2
    return 4
  fi
  return 0
}

unit_env_ensaiar() {
  local unit="${1:-}"; shift || true
  [ -n "$unit" ] || { echo "uso: ops ensaiar instancia configuracao:<unit> CHAVE=VALOR..." >&2; exit 2; }
  [ $# -gt 0 ] || { echo "uso: ops ensaiar instancia configuracao:<unit> CHAVE=VALOR... | --credencial NOME=stack/segredo" >&2; exit 2; }
  unit="${unit%.service}.service"
  e_unit "$unit" || { echo "erro: unit --user '$unit' nao existe (systemctl --user cat)" >&2; exit 2; }
  local cfg_dir="${INFRA_UNITS_CONFIG_DIR:-}"
  if [ -z "$cfg_dir" ]; then
    local frag
    frag="$(systemctl --user show -p FragmentPath --value -- "$unit" 2>/dev/null || true)"
    if [[ "$frag" == "$HOME/.config/systemd/user/"* ]] || _unit_env_dir_gravavel "$HOME/.config/systemd/user"; then
      cfg_dir="$HOME/.config/systemd/user"
    else
      cfg_dir="${XDG_DATA_HOME:-$HOME/.local/share}/systemd/user"
    fi
  fi
  local dir="$cfg_dir/$unit.d"
  _unit_env_validar "$unit" "$cfg_dir" "$dir" "$@" || exit $?
  echo "ensaio-ok: ${unit%.service} ($# item(ns) validado(s), sem gravar drop-in)"
}

# Mede backup, nao faz backup e nao propoe rotina. Le o DECLARADO em
# registro/backups.json: alvo sem cobertura fica na lista de proposito, porque alvo que
# some da lista deixa de ser medido e reaparece como surpresa. Alvo cujo backup roda em
# conta que o claudinho nao alcanca sai como `nao medivel daqui`, nunca como zero.
backup() {
  # registro e corpo do sub-ato vem da propria arvore deste verbo (a release no ar), nunca de clone
  local reg="${INFRA_BACKUPS:-$AQUI/../registro/backups.json}"
  [ -r "$reg" ] || { echo "registro nao legivel: $reg" >&2; exit 1; }
  INFRA_BACKUPS_REG="$reg" python3 "$AQUI/_infra/backup.py" "$@"
}

# Ato de compose de stack: `infra up|down|ps|config|pull|build <stack> [args…] [<serviço>…]`
# repassa para `bin/_release/stack compose <stack> <acao> [args…] [<serviço>…]`. O ajudante
# mora ao lado deste bin (nunca pelo PATH); identidade só nos atos de mutação (up/down/
# pull/build).
exigir_stack_ajudante() {
  if [ ! -x "$STACK_AJUDANTE" ]; then
    printf 'infra: erro: dependência bin/_release/stack: ausente (%s) — ajudante de compose não encontrado\n' "$STACK_AJUDANTE" >&2
    return 3
  fi
  return 0
}

_stack_registrada() {  # $1=slug -> 0 quando registrada ou projeção ausente; 1 quando ausente da projeção
  local slug="$1" arq
  arq="${DEPLOY_TOPO_ARQUIVO:-${PF_PROJECOES_DIR:-$PF_RELEASE_RAIZ/projecoes}/current/stacks.json}"
  [ -r "$arq" ] || return 0
  python3 - "$slug" "$arq" <<'PY'
import json, pathlib, sys

slug = sys.argv[1].strip()
arq = pathlib.Path(sys.argv[2])
try:
    dados = json.loads(arq.read_text(encoding="utf-8"))
except Exception:
    raise SystemExit(0)
bruto = dados.get("stacks") if isinstance(dados, dict) and "stacks" in dados else dados
if isinstance(bruto, list):
    slugs = {str(s.get("slug") or "").strip() for s in bruto if isinstance(s, dict)}
elif isinstance(bruto, dict):
    slugs = {str(s.get("slug") or k).strip() for k, s in bruto.items() if isinstance(s, dict)}
else:
    raise SystemExit(0)
raise SystemExit(0 if (not slugs or slug in slugs) else 1)
PY
}

_stack_exigir_segredos_antes_subir() {
  local stack="$1" arq faltando=""
  declare -F ops_recusar >/dev/null 2>&1 || return 0
  arq="${DEPLOY_TOPO_ARQUIVO:-${PF_PROJECOES_DIR:-$PF_RELEASE_RAIZ/projecoes}/current/stacks.json}"
  [ -r "$arq" ] || return 0
  faltando="$(python3 - "$stack" "$arq" "${PLATAFIRMA_INSTANCIA:-}" "${PF_RELEASE_RAIZ:-}" "${PLATAFIRMA_RELEASE:-}" <<'PY'
import json, os, pathlib, sys

stack, arq_path, inst, rel_raiz, rel = sys.argv[1:6]
try:
    dados = json.loads(pathlib.Path(arq_path).read_text(encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit(0)
stacks = dados.get("stacks") if isinstance(dados, dict) else None
info = None
if isinstance(stacks, dict):
    info = stacks.get(stack)
elif isinstance(stacks, list):
    info = next((s for s in stacks if isinstance(s, dict) and str(s.get("slug") or "").strip() == stack), None)
if not isinstance(info, dict):
    raise SystemExit(0)
segredos = info.get("segredos") or []
if isinstance(segredos, str):
    segredos = [segredos]
base = os.path.join(inst, "segredos", stack)
prefixos = tuple(f"{p.rstrip('/')}/" for p in (inst, rel_raiz, rel) if p)
ausentes = []
for item in segredos:
    nome = str(item or "").strip()
    if not nome or nome.startswith("~") or ".." in nome:
        continue
    if nome.startswith("/"):
        if not any(nome.startswith(p) for p in prefixos):
            continue
        alvo = nome
    else:
        alvo = os.path.join(base, nome)
    if not os.path.exists(alvo):
        ausentes.append(nome)
if ausentes:
    print(", ".join(ausentes))
PY
)" || return 0
  if [ -n "$faltando" ]; then
    ops_recusar 1 "segredo-exigido-ausente" "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-subir}" "$stack" \
      "a stack '$stack' exige segredos ausentes no cofre antes de subir" \
      "Faltam segredos exigidos para a stack '$stack' ($faltando). Nada subiu." \
      "seg segredo exigidos $stack" \
      "stack=$stack" "segredos=$faltando"
  fi
  return 0
}

cmd_stack() {  # $1=acao ; resto: <stack> [args compose…] [<serviço>…]
  local acao="$1"; shift
  case "$acao" in
    up|down|stop|pull|build) exigir_sujeito "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-$acao}" || return $? ;;
  esac
  exigir_stack_ajudante || return $?
  local stack="${1:-}"
  [ -n "$stack" ] || ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-$acao}" --regra "$acao exige <stack>"
  shift
  if ! _stack_registrada "$stack"; then
    if declare -F ops_recusar >/dev/null 2>&1; then
      ops_recusar 1 "stack-inexistente" "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-$acao}" "$stack" \
        "a stack '$stack' não consta na projeção de stacks" \
        "Liste as stacks declaradas e informe um slug existente." \
        "ops listar instancia" "stack=$stack"
    fi
    "$STACK_AJUDANTE" compose "$stack" "$acao" "$@"
    return $?
  fi
  local suf=""
  [ -n "${PF_SUJEITO:-}" ] && suf=" sujeito=$PF_SUJEITO"
  printf 'stack:     %s → %s compose %s %s%s\n' "$stack" "$(basename "$STACK_AJUDANTE")" "$stack" "$acao" "$suf"
  if [ "$acao" = "up" ] && declare -F ops_recusar >/dev/null 2>&1; then
    _stack_up_capturando_segredos "$stack" "$@"
    return $?
  fi
  "$STACK_AJUDANTE" compose "$stack" "$acao" "$@"
}

_stack_up_capturando_segredos() {  # $1=stack ; resto: args compose
  local stack="$1"; shift
  local err_arq rc=0 segredos_faltando=""
  err_arq="$(mktemp)" || return 3
  "$STACK_AJUDANTE" compose "$stack" up "$@" 2>"$err_arq" || rc=$?
  if [ "$rc" -eq 1 ] && grep -qE '^  AUSENTE : ' "$err_arq" && grep -qF 'recusa: faltam ' "$err_arq"; then
    segredos_faltando="$(sed -n 's/^  AUSENTE : //p' "$err_arq" | paste -sd, - | sed 's/,/, /g')"
    rm -f "$err_arq"
    ops_recusar 1 "segredo-exigido-ausente" "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-subir}" "$stack" \
      "a stack '$stack' exige segredos ausentes no cofre antes de subir" \
      "Faltam segredos exigidos para a stack '$stack' ($segredos_faltando). Nada subiu." \
      "seg segredo exigidos $stack" \
      "stack=$stack" "segredos=$segredos_faltando"
  fi
  if [ -s "$err_arq" ]; then
    cat "$err_arq" >&2
  fi
  rm -f "$err_arq"
  return "$rc"
}

STACK_TRAVA_DIR="${PF_STACK_TRAVA_DIR:-$PLATAFIRMA_INSTANCIA/var/stack-trava}"

stack_trava_arquivo() {
  printf '%s/%s.lock\n' "$STACK_TRAVA_DIR" "$1"
}

stack_acordado_arquivo() {
  printf '%s/%s.acordado-em\n' "$STACK_TRAVA_DIR" "$1"
}

stack_travar() {  # $1=slug $2=espera_s (0: não espera)
  local slug="$1" espera="${2:-0}"
  mkdir -p "$STACK_TRAVA_DIR"
  exec 9>"$(stack_trava_arquivo "$slug")"
  if [ "$espera" -gt 0 ]; then
    flock -w "$espera" 9
  else
    flock -n 9
  fi
}

stack_marcar_acordado() {  # $1=slug
  mkdir -p "$STACK_TRAVA_DIR"
  touch "$(stack_acordado_arquivo "$1")"
}

stack_conteineres() {  # $1=slug -> linhas: nome estado saude
  local projeto="$1" ids
  ids="$(docker ps -aq --filter "label=com.docker.compose.project=$projeto" \
           --filter "label=com.docker.compose.oneoff=False" 2>/dev/null)" || return 0
  [ -n "$ids" ] || return 0
  # shellcheck disable=SC2086
  docker inspect -f '{{.Name}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}-{{end}}' $ids \
    2>/dev/null | sed 's#^/##'
}

# Compara o declarado com o que está de pé. Conta o que a composição declara, e não o que por acaso tem
# contêiner: com só o banco de pé, a stack parecia pronta (2026.0216.iface).
# stdin: a saída de `stack servicos`. stdout: um serviço por linha com o que falta; vazio é tudo pronto.
stack_servicos_pendentes() {  # [<serviço>...] : só estes
  local tipo nome n projeto="" ids linhas="" serv est saude bons ruim
  local -A replicas=()
  while IFS=$'\t' read -r tipo nome n; do
    case "$tipo" in
      projeto) projeto="$nome" ;;
      servico) replicas["$nome"]="${n:-1}" ;;
    esac
  done
  [ "$#" -gt 0 ] || set -- $(printf '%s\n' "${!replicas[@]}" | sort)
  if ids="$(docker ps -aq --filter "label=com.docker.compose.project=$projeto" \
              --filter "label=com.docker.compose.oneoff=False" 2>/dev/null)" && [ -n "$ids" ]; then
    # shellcheck disable=SC2086
    linhas="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.service"}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}-{{end}}' $ids 2>/dev/null || true)"
  fi
  for nome in "$@"; do
    bons=0 ruim=""
    while read -r serv est saude; do
      [ "$serv" = "$nome" ] || continue
      if [ "$est" = "running" ] && { [ "$saude" = "healthy" ] || [ "$saude" = "-" ]; }; then
        bons=$((bons + 1))
      elif [ "$est" = "running" ]; then ruim="$saude"
      else ruim="$est"; fi
    done <<<"$linhas"
    if [ -n "$ruim" ]; then printf '%s (%s)\n' "$nome" "$ruim"
    elif [ "$bons" -lt "${replicas[$nome]:-1}" ]; then
      if [ "$bons" -eq 0 ]; then printf '%s (ausente)\n' "$nome"
      else printf '%s (%s de %s réplicas)\n' "$nome" "$bons" "${replicas[$nome]}"; fi
    fi
  done
}

stack_replica_livre() {  # $1=nome_conteiner -> 0 somente quando /saude responde ocupado=false
  local conteiner="$1" porta="${PF_STACK_SAUDE_PORTA:-8080}"
  docker exec "$conteiner" python -c '
import json, sys, urllib.request
porta = sys.argv[1]
d = json.load(urllib.request.urlopen(f"http://127.0.0.1:{porta}/saude", timeout=10))
sys.exit(0 if d.get("ocupado") is False else 1)
' "$porta" 2>/dev/null
}

cmd_stack_subir_dev() {  # $1=stack $2=revisao [$3=--manter]
  exigir_sujeito "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-subir}" || return $?
  exigir_stack_ajudante || return $?
  local stack="${1:-}" rev="${2:-}"
  shift 2 2>/dev/null || true
  [ -n "$stack" ] || ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-subir}" --regra "subir exige <stack>"
  [ -n "$rev" ] || ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-subir}" --regra "ops subir --desenvolvimento exige <revisão>"
  local suf=""
  [ -n "${PF_SUJEITO:-}" ] && suf=" sujeito=$PF_SUJEITO"
  printf 'stack:     %s → %s subir-dev %s %s%s\n' "$stack" "$(basename "$STACK_AJUDANTE")" "$stack" "$rev" "$suf"
  "$STACK_AJUDANTE" subir-dev "$stack" "$rev" "$@"
}

cmd_stack_derrubar_dev() {  # $1=stack
  exigir_sujeito "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-derrubar}" || return $?
  exigir_stack_ajudante || return $?
  local stack="${1:-}"
  [ -n "$stack" ] || ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-derrubar}" --regra "derrubar exige <stack>"
  local suf=""
  [ -n "${PF_SUJEITO:-}" ] && suf=" sujeito=$PF_SUJEITO"
  printf 'stack:     %s → %s derrubar-dev %s%s\n' "$stack" "$(basename "$STACK_AJUDANTE")" "$stack" "$suf"
  "$STACK_AJUDANTE" derrubar-dev "$stack"
}

# `infra medir <eixo> [--json]` — os eixos do host lidos por ato. Cada
# eixo é um sub-ato de bin/_infra/, chamado por exec, como a limpeza; hoje `rede`, `ram`, `vram` e `cpu`. O ato só lê (não grava
# série, não reinicia túnel) e não exige PF_SUJEITO. O código de saída é o do eixo: 0 lido, 5 não consegui olhar.
_validar_args_medir() {
  local eixo="$1"; shift
  local regra="telemetria $eixo aceita apenas --json"
  [ "$eixo" = "ram" ] && regra="telemetria ram aceita apenas --json, --janela <segundos> e --sem-mortes"
  while [ $# -gt 0 ]; do
    case "$1" in
      --json) shift ;;
      --sem-mortes)
        [ "$eixo" = "ram" ] && { shift; continue; }
        ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-ler}" --recebido "$1" --regra "$regra"
        ;;
      --janela)
        [ "$eixo" = "ram" ] || ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-ler}" --recebido "$1" --regra "$regra"
        [ $# -ge 2 ] || ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-ler}" --recebido "$1" --regra "--janela exige um número de segundos"
        shift 2
        ;;
      --janela=*)
        [ "$eixo" = "ram" ] && { shift; continue; }
        ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-ler}" --recebido "$1" --regra "$regra"
        ;;
      *)
        ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-ler}" --recebido "$1" --regra "$regra"
        ;;
    esac
  done
}

cmd_medir() {
  local eixo="${1:-}"; shift || true
  case "$eixo" in
    rede)
      _validar_args_medir rede "$@"
      [ -x "$MEDIR_REDE" ] || { printf 'infra: erro: dependência bin/_infra/medir-rede: ausente (%s)\n' "$MEDIR_REDE" >&2; exit 3; }
      exec "$MEDIR_REDE" "$@"
      ;;
    ram)
      _validar_args_medir ram "$@"
      [ -x "$MEDIR_RAM" ] || { printf 'infra: erro: dependência bin/_infra/medir-ram: ausente (%s)\n' "$MEDIR_RAM" >&2; exit 3; }
      exec "$MEDIR_RAM" "$@"
      ;;
    vram)
      _validar_args_medir vram "$@"
      [ -x "$MEDIR_VRAM" ] || { printf 'infra: erro: dependência bin/_infra/medir-vram: ausente (%s)\n' "$MEDIR_VRAM" >&2; exit 3; }
      exec "$MEDIR_VRAM" "$@"
      ;;
    cpu)
      _validar_args_medir cpu "$@"
      [ -x "$MEDIR_CPU" ] || { printf 'infra: erro: dependência bin/_infra/medir-cpu: ausente (%s)\n' "$MEDIR_CPU" >&2; exit 3; }
      exec "$MEDIR_CPU" "$@"
      ;;
    "")
      ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-medir}" --regra "medir exige o eixo: rede, ram, vram ou cpu" ;;
    -*)
      ajuda_recusar_flag "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-medir}" "$eixo" ;;
    *)
      ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-medir}" --recebido "$eixo" --regra "eixo desconhecido: $eixo — valores válidos: rede, ram, vram, cpu" ;;
  esac
}

# `ops limpar logs|quarentena [args…]` — mutação exige PF_SUJEITO (o cron declara
# PF_SUJEITO=rotina:cron); --ver só lê e não exige PF_SUJEITO.
_tem_ver() {
  local _a
  for _a in "$@"; do
    [ "$_a" = "--ver" ] && return 0
  done
  return 1
}

cmd_limpeza() {
  local alvo="${1:-}"; shift || true
  case "$alvo" in
    logs)
      _tem_ver "$@" || exigir_sujeito "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-limpeza} logs" || exit $?
      [ -x "$LIMPEZA_LOGS" ] || { printf 'infra: erro: dependência bin/_infra/limpeza-logs: ausente (%s)\n' "$LIMPEZA_LOGS" >&2; exit 3; }
      exec "$LIMPEZA_LOGS" "$@"
      ;;
    quarentena)
      _tem_ver "$@" || exigir_sujeito "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-limpeza} quarentena" || exit $?
      [ -x "$LIMPEZA_QUARENTENA" ] || { printf 'infra: erro: dependência bin/_infra/limpeza-quarentena: ausente (%s)\n' "$LIMPEZA_QUARENTENA" >&2; exit 3; }
      exec "$LIMPEZA_QUARENTENA" "$@"
      ;;
    fossil)
      # mutação exige PF_SUJEITO
      # (o timer limpeza-fossil.service declara PF_SUJEITO=rotina:limpeza-fossil); --ver só lista.
      _tem_ver "$@" || exigir_sujeito "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-limpeza} fossil" || exit $?
      [ -x "$LIMPEZA_FOSSIL" ] || { printf 'infra: erro: dependência bin/_infra/limpeza-fossil: ausente (%s)\n' "$LIMPEZA_FOSSIL" >&2; exit 3; }
      exec "$LIMPEZA_FOSSIL" "$@"
      ;;
    jobs)
      _tem_ver "$@" || exigir_sujeito "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-limpeza} jobs" || exit $?
      [ -x "$LIMPEZA_FOSSIL" ] || { printf 'infra: erro: dependência bin/_infra/limpeza-fossil: ausente (%s)\n' "$LIMPEZA_FOSSIL" >&2; exit 3; }
      exec "$LIMPEZA_FOSSIL" --so-jobs "$@"
      ;;
    imagens)
      _tem_ver "$@" || exigir_sujeito "${VERBO_ATUAL:-ops} ${ATO_ATUAL:-limpeza} imagens" || exit $?
      [ -x "$IMAGENS_AJUDANTE" ] || { printf 'infra: erro: dependência bin/_infra/imagens: ausente (%s)\n' "$IMAGENS_AJUDANTE" >&2; exit 3; }
      exec "$IMAGENS_AJUDANTE" limpar "$@"
      ;;
    cache)
      [ $# -eq 0 ] || ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-limpeza}" --recebido "cache $*" --regra "limpeza cache não aceita argumentos"
      cache disco
      ;;
    "")
      ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-limpeza}" --regra "limpeza exige logs, quarentena, jobs, fossil, imagens ou cache" ;;
    -*)
      ajuda_recusar_flag "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-limpeza}" "$alvo" ;;
    *)
      ajuda_recusar_uso "${VERBO_ATUAL:-ops}" "${ATO_ATUAL:-limpeza}" --recebido "$alvo" --regra "limpeza desconhecida: $alvo — valores válidos: logs, quarentena, jobs, fossil, imagens, cache" ;;
  esac
}

# `infra agenda|units|ambiente conferir|aplicar` (#1356): conferir só lê (sem PF_SUJEITO);
# aplicar muta o host e exige PF_SUJEITO.
cmd_units() {
  local sub="${1:-}"; shift || true
  case "$sub" in
    conferir)
      [ -x "$UNITS_SCRIPT" ] || { printf 'infra: erro: dependência %s: ausente\n' "$UNITS_SCRIPT" >&2; exit 3; }
      exec "$UNITS_SCRIPT" --check "$@" ;;
    aplicar)
      exigir_sujeito "infra units aplicar" || exit $?
      [ -x "$UNITS_SCRIPT" ] || { printf 'infra: erro: dependência %s: ausente\n' "$UNITS_SCRIPT" >&2; exit 3; }
      exec "$UNITS_SCRIPT" "$@" ;;
    "")
      ajuda_recusar_uso "${VERBO_ATUAL:-ops}" units --regra "units exige conferir ou aplicar" ;;
    -*)
      ajuda_recusar_flag "${VERBO_ATUAL:-ops}" units "$sub" ;;
    *)
      ajuda_recusar_uso "${VERBO_ATUAL:-ops}" units --recebido "$sub" --regra "units desconhecido: $sub — valores válidos: conferir, aplicar" ;;
  esac
}

cmd_ambiente() {
  local sub="${1:-}"; shift || true
  case "$sub" in
    conferir)
      [ -x "$AMBIENTE_SCRIPT" ] || { printf 'infra: erro: dependência %s: ausente\n' "$AMBIENTE_SCRIPT" >&2; exit 3; }
      exec "$AMBIENTE_SCRIPT" --check "$@" ;;
    aplicar)
      exigir_sujeito "infra ambiente aplicar" || exit $?
      [ -x "$AMBIENTE_SCRIPT" ] || { printf 'infra: erro: dependência %s: ausente\n' "$AMBIENTE_SCRIPT" >&2; exit 3; }
      exec "$AMBIENTE_SCRIPT" "$@" ;;
    "")
      ajuda_recusar_uso "${VERBO_ATUAL:-ops}" ambiente --regra "ambiente exige conferir ou aplicar" ;;
    -*)
      ajuda_recusar_flag "${VERBO_ATUAL:-ops}" ambiente "$sub" ;;
    *)
      ajuda_recusar_uso "${VERBO_ATUAL:-ops}" ambiente --recebido "$sub" --regra "ambiente desconhecido: $sub — valores válidos: conferir, aplicar" ;;
  esac
}

cmd_agenda() {
  local sub="${1:-}"; shift || true
  case "$sub" in
    conferir)
      [ -x "$CRONTAB_SCRIPT" ] || { printf 'infra: erro: dependência %s: ausente\n' "$CRONTAB_SCRIPT" >&2; exit 3; }
      exec "$CRONTAB_SCRIPT" --check "$@" ;;
    aplicar)
      exigir_sujeito "infra agenda aplicar" || exit $?
      [ -x "$CRONTAB_SCRIPT" ] || { printf 'infra: erro: dependência %s: ausente\n' "$CRONTAB_SCRIPT" >&2; exit 3; }
      exec "$CRONTAB_SCRIPT" "$@" ;;
    "")
      ajuda_recusar_uso "${VERBO_ATUAL:-ops}" agenda --regra "agenda exige conferir ou aplicar" ;;
    -*)
      ajuda_recusar_flag "${VERBO_ATUAL:-ops}" agenda "$sub" ;;
    *)
      ajuda_recusar_uso "${VERBO_ATUAL:-ops}" agenda --recebido "$sub" --regra "agenda desconhecida: $sub — valores válidos: conferir, aplicar" ;;
  esac
}

# `infra instalar` saiu: nao existe mais bin servido
# por copia nem diretorio de symlinks de verbos. O PATH e a release no ar,
# $PLATAFIRMA_RELEASE/harness/bin, e verbo novo chega ao ar por `release promover platafirma-harness <rev>`.
instalar() {
  echo "erro: \`infra instalar\` saiu — nao ha bin servido por copia." >&2
  echo "       o PATH e a release no ar: $PLATAFIRMA_RELEASE/harness/bin" >&2
  echo "       verbo novo vai ao ar por: ops promover platafirma-harness <rev>" >&2
  exit 2
}

# `infra ingress [--ver]` — o ingress do túnel `wiki`. O contêiner lê a CÓPIA da instância
# (deploy/tuneis/cloudflared.yml, montada pelo override), não o arquivo versionado, e nenhum
# ato a escrevia: a rota decomissionada seguiu viva até a mão do dono copiar (#3271, #3473). O ato
# copia o versionado da release no ar para a cópia, mostra a diferença antes e reinicia o contêiner.
# A cópia nova entra por rename no mesmo diretório (inteira ou nada) e a anterior fica em
# <cópia>.anterior; se o contêiner não ficar de pé, a anterior volta e ele reinicia de novo (exit 1).
# Fonte que o cloudflared recusaria (sem túnel, sem `ingress:` ou sem a regra final http_status) não
# se grava: o contêiner cairia em laço no restart.
ingress() {
  local ver=0 a
  for a in "$@"; do
    case "$a" in
      --ver) ver=1 ;;
      *) echo "erro: opção desconhecida em ingress: $a (uso: infra ingress [--ver])" >&2; exit 2 ;;
    esac
  done
  [ "$ver" = 1 ] || exigir_sujeito "infra ingress" || exit $?
  local fonte="${INFRA_INGRESS_FONTE:-$PLATAFIRMA_RELEASE/core/deploy/cloudflared-config.yml}"
  local copia="${INFRA_INGRESS_COPIA:-$PLATAFIRMA_INSTANCIA/deploy/tuneis/cloudflared.yml}"
  local conteiner="${INFRA_INGRESS_CONTEINER:-cloudflared}"
  local espera="${INFRA_INGRESS_ESPERA:-5}"
  [ -r "$fonte" ] || {
    printf 'infra: erro: dependência %s: ausente — o ingress versionado vem da release no ar (ops promover platafirma-core)\n' "$fonte" >&2
    exit 3
  }
  command -v diff >/dev/null 2>&1 || { echo "infra: erro: dependência diff: ausente" >&2; exit 3; }

  local ultima
  ultima="$(grep -Ev '^[[:space:]]*(#|$)' "$fonte" | tail -n 1 || true)"
  if ! grep -Eq '^tunnel:[[:space:]]*[0-9a-f-]{36}[[:space:]]*$' "$fonte" \
     || ! grep -Eq '^ingress:[[:space:]]*$' "$fonte" \
     || ! [[ "$ultima" =~ ^[[:space:]]*-[[:space:]]+service:[[:space:]]+http_status:[0-9]+ ]]; then
    printf 'infra: ingress versionado reprovado em %s: precisa de `tunnel:`, de `ingress:` e da regra final `- service: http_status:<n>` — nada gravado, nada reiniciado\n' "$fonte" >&2
    exit 1
  fi

  local dif rc=0
  if [ -e "$copia" ]; then
    dif="$(diff -u --label "instancia:$copia" --label "versionado:$fonte" -- "$copia" "$fonte")" || rc=$?
    if [ "$rc" -gt 1 ]; then
      printf 'infra: erro: diff não conseguiu ler %s ou %s (exit %s) — nada gravado\n' "$copia" "$fonte" "$rc" >&2
      exit 5
    fi
  else
    rc=1
    dif="(a cópia ainda não existe; o arquivo versionado inteiro é a diferença)"
  fi

  echo "versionado: $fonte"
  echo "instância:  $copia"
  if [ "$rc" -eq 0 ]; then
    echo "igual: a cópia da instância já é o ingress versionado — nada gravado, nada reiniciado"
    return 0
  fi
  echo "== diferença (instância → versionado)"
  printf '%s\n' "$dif"
  if [ "$ver" = 1 ]; then
    echo "divergente: ops trocar instancia configuracao:ingress grava a cópia e reinicia $conteiner"
    return 1
  fi

  local dir tmp
  dir="$(dirname "$copia")"
  if [ ! -d "$dir" ]; then
    mkdir -p -- "$dir" || {
      printf 'infra: erro: diretório %s: não foi possível criar — nada gravado, nada reiniciado\n' "$dir" >&2
      exit 3
    }
  fi
  if [ ! -w "$dir" ]; then
    printf 'infra: erro: diretório %s: sem escrita — nada gravado, nada reiniciado\n' "$dir" >&2
    exit 3
  fi
  tmp="$(mktemp "$dir/.cloudflared.XXXXXX")" || { echo "infra: erro: mktemp em $dir falhou" >&2; exit 3; }
  local tinha_anterior=0
  if [ -e "$copia" ]; then
    { cp -- "$fonte" "$tmp" && chmod --reference="$copia" "$tmp" && cp -p -- "$copia" "$copia.anterior"; } \
      || { rm -f -- "$tmp"; echo "infra: erro: não consegui preparar a cópia nova em $dir — nada gravado, nada reiniciado" >&2; exit 3; }
    tinha_anterior=1
  else
    { cp -- "$fonte" "$tmp" && chmod 0644 "$tmp"; } \
      || { rm -f -- "$tmp"; echo "infra: erro: não consegui preparar a cópia nova em $dir — nada gravado, nada reiniciado" >&2; exit 3; }
  fi
  sync -- "$tmp" 2>/dev/null || true
  mv -f -- "$tmp" "$copia"
  echo "gravada: $copia$([ "$tinha_anterior" = 1 ] && echo " (a anterior ficou em $copia.anterior)")"

  if ! e_conteiner "$conteiner"; then
    printf 'aviso: contêiner %s ausente (stack parada); cópia gravada sem reinício\n' "$conteiner"
    return 0
  fi

  # restart sai do processo na falha; em subshell, a volta da cópia ainda roda.
  local de_pe=""
  if ( restart "$conteiner" ); then
    [ "$espera" -gt 0 ] && sleep "$espera"
    de_pe="$(docker ps --filter "name=^${conteiner}\$" --format '{{.Status}}' 2>/dev/null || true)"
  fi
  case "$de_pe" in
    Up*) echo "ok: $conteiner de pé ($de_pe) com a cópia nova"; return 0 ;;
  esac
  printf 'infra: erro: %s não ficou de pé com a cópia nova (%s)\n' "$conteiner" "${de_pe:-sem status}" >&2
  if [ "$tinha_anterior" = 1 ]; then
    cp -p -- "$copia.anterior" "$copia.volta" && mv -f -- "$copia.volta" "$copia"
    echo "voltou a cópia anterior em $copia; reiniciando $conteiner de novo" >&2
    docker restart "$conteiner" >/dev/null || echo "ops: erro: o restart da cópia anterior também falhou — ver: ops ler telemetria $conteiner" >&2
  else
    echo "não havia cópia anterior para voltar — ver: ops ler telemetria $conteiner" >&2
  fi
  exit 1
}

# sobreposicao remover <stack> [--ver]: tira a sobreposição da instância de uma stack
# ($PLATAFIRMA_INSTANCIA/deploy/<stack>/compose.override.yaml). Débito #2856 linha 351: nenhum verbo da
# conta apagava arquivo de deploy/<stack> da instância (write_file recusa a morada, malote não tem rm), e a
# sobreposição de stack que perdeu o serviço (rag-api tirado da base) travava o `release promover` até o dono
# dar `sudo rm`. A volta fica antes do ato: a cópia do arquivo é guardada em $INFRA_REMOVIDOS e conferida
# byte a byte antes do rm; nenhum contêiner é tocado, o efeito entra no próximo `infra up <stack>`. Idempotente:
# arquivo já ausente é "nada a remover", exit 0 (repetir depois de queda não dá erro). Só apaga o arquivo
# regular com esse nome sob deploy/<stack>/: slug com caminho, link simbólico e diretório saem 4, com ou sem
# --ver. --ver só mostra, sem efeito e sem identidade; sem --ver exige PF_SUJEITO (exit 3).
sobreposicao() {
  local acao="${1:-}" stack="" ver=0 a
  [ -n "$acao" ] || { echo "uso: infra sobreposicao remover <stack> [--ver]" >&2; exit 2; }
  shift
  [ "$acao" = remover ] || { printf 'infra: erro: sobreposicao: ato desconhecido: %s (só remover)\n' "$acao" >&2; exit 2; }
  for a in "$@"; do
    case "$a" in
      --ver) ver=1 ;;
      -*) printf 'infra: erro: opção desconhecida em sobreposicao remover: %s\n' "$a" >&2; exit 2 ;;
      *) [ -z "$stack" ] || { echo "uso: infra sobreposicao remover <stack> [--ver]" >&2; exit 2; }
         stack="$a" ;;
    esac
  done
  [ -n "$stack" ] || { echo "uso: infra sobreposicao remover <stack> [--ver]" >&2; exit 2; }
  [[ "$stack" =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ ]] || {
    printf 'infra: erro: "%s" não é slug de stack (é caminho?) — recusado, nada removido\n' "$stack" >&2; exit 4; }

  local base arq copia
  base="${PLATAFIRMA_INSTANCIA:?}/deploy/$stack"
  arq="$base/compose.override.yaml"
  if [ -L "$arq" ]; then
    printf 'infra: erro: %s é link simbólico — recusado, nada removido\n' "$arq" >&2; exit 4
  fi
  if [ ! -e "$arq" ]; then
    printf 'ausente: %s — nada a remover\n' "$arq"
    return 0
  fi
  if [ ! -f "$arq" ]; then
    printf 'infra: erro: %s não é arquivo regular — recusado, nada removido\n' "$arq" >&2; exit 4
  fi
  printf 'sobreposição: %s (%s bytes)\n' "$arq" "$(stat -c %s -- "$arq")"
  if [ "$ver" = 1 ]; then
    printf 'ver: removeria o arquivo, guardando a cópia em %s; o efeito entra no próximo: ops subir instancia stack:%s -d\n' "$INFRA_REMOVIDOS" "$stack"
    return 0
  fi
  exigir_sujeito "infra sobreposicao remover" || exit 3
  if [ ! -w "$base" ]; then
    printf 'infra: erro: diretório %s sem escrita para esta conta — nada removido\n' "$base" >&2; exit 3
  fi
  mkdir -p -- "$INFRA_REMOVIDOS" || { printf 'infra: erro: não criei %s — nada removido\n' "$INFRA_REMOVIDOS" >&2; exit 3; }
  copia="$INFRA_REMOVIDOS/sobreposicao-$stack-$(date +%Y%m%dT%H%M%S).yaml"
  if ! { cp -p -- "$arq" "$copia" && cmp -s -- "$arq" "$copia"; }; then
    rm -f -- "$copia"
    printf 'infra: erro: não consegui guardar a cópia de %s — nada removido\n' "$arq" >&2; exit 3
  fi
  rm -f -- "$arq" || { printf 'infra: erro: rm de %s falhou (a cópia ficou em %s)\n' "$arq" "$copia" >&2; exit 3; }
  printf 'removida: %s (cópia guardada em %s, pedida por %s)\n' "$arq" "$copia" "$PF_SUJEITO"
  printf 'a stack no ar não foi tocada; o efeito entra no próximo: ops subir %s -d\n' "$stack"
}

# _remover_deploy_stack <stack> [--ver]: remove a pasta de deploy de instância
# ($PLATAFIRMA_INSTANCIA/deploy/<stack>) de uma stack não mais declarada na projeção,
# guardando cópia em $INFRA_REMOVIDOS antes da remoção.
_remover_deploy_stack() {
  local stack="${1:-}" ver=0 a base copia stack_reg
  shift || true
  for a in "$@"; do
    case "$a" in
      --ver) ver=1 ;;
      -*) printf 'infra: erro: opção desconhecida em deploy:<stack>: %s\n' "$a" >&2; exit 2 ;;
      *) printf 'infra: erro: argumento extra em deploy:<stack>: %s\n' "$a" >&2; exit 2 ;;
    esac
  done
  [[ "$stack" =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ ]] || {
    printf 'infra: erro: "%s" não é slug de stack — recusado, nada removido\n' "$stack" >&2; exit 4; }
  if stack_reg=$(_stack_do_projeto_compose "$stack"); then
    printf 'ops: deploy/%s pertence à stack declarada %s — nada removido\n' "$stack" "$stack_reg" >&2
    exit 2
  fi
  base="${PLATAFIRMA_INSTANCIA:?}/deploy/$stack"
  if [ -L "$base" ]; then
    printf 'infra: erro: %s é link simbólico — recusado, nada removido\n' "$base" >&2; exit 4
  fi
  if [ ! -e "$base" ]; then
    printf 'ausente: %s — nada a remover\n' "$base"
    return 0
  fi
  if [ ! -d "$base" ]; then
    printf 'infra: erro: %s não é diretório — recusado, nada removido\n' "$base" >&2; exit 4
  fi
  printf 'deploy: %s\n' "$base"
  find "$base" -maxdepth 3 -mindepth 1 -printf '  %P\n' 2>/dev/null || true
  if [ "$ver" = 1 ]; then
    printf 'ver: removeria %s, guardando cópia em %s\n' "$base" "$INFRA_REMOVIDOS"
    return 0
  fi
  exigir_sujeito "ops limpar instancia deploy:$stack" || exit 3
  mkdir -p -- "$INFRA_REMOVIDOS" || { printf 'infra: erro: não criei %s — nada removido\n' "$INFRA_REMOVIDOS" >&2; exit 3; }
  copia="$INFRA_REMOVIDOS/deploy-$stack-$(date +%Y%m%dT%H%M%S)"
  cp -a -- "$base" "$copia" || { rm -rf -- "$copia"; printf 'infra: erro: não consegui guardar cópia de %s — nada removido\n' "$base" >&2; exit 3; }
  rm -rf -- "$base" || { printf 'infra: erro: falha ao remover %s (cópia em %s)\n' "$base" "$copia" >&2; exit 3; }
  printf 'removido: %s (cópia guardada em %s, pedida por %s)\n' "$base" "$copia" "$PF_SUJEITO"
}

# limites: o teto de processos e threads da conta e a memória, lidos juntos, para medir
# `fork: retry: Resource temporarily unavailable` (#3496). Só leitura. fork(2) devolve EAGAIN
# no teto de processos (RLIMIT_NPROC, pids do cgroup, threads-max) e ENOMEM na falta de
# memória; ler os dois na mesma hora separa as causas. --amostrar <s> lê a cada 0,5 s por <s>
# segundos e devolve o pico de threads e de memória do slice e o vale do MemAvailable.
# --json escreve os mesmos valores: nulo é o que não se leu, e "max" ou "unlimited", o que o sistema deixa sem teto.
meminfo_kb() {  # $1=campo do /proc/meminfo; imprime o valor em kB, vazio se ausente
  local _k _v _rest _arq="${INFRA_MEMINFO:-/proc/meminfo}"
  [ -r "$_arq" ] || return 0
  while read -r _k _v _rest; do
    if [ "$_k" = "$1:" ]; then
      printf '%s\n' "$_v"
      return 0
    fi
  done < "$_arq"
}

_ler_se_da() {  # $1=arquivo; imprime o conteúdo, nada se não dá para ler
  if [ -r "$1" ]; then cat "$1"; fi
}

_threads_da_conta() {  # $1=uid; imprime quantas estão vivas, nada se o ps falhar
  local vivas
  if vivas="$(ps -L -u "$1" --no-headers 2>/dev/null)"; then wc -l <<<"$vivas"; fi
}

# Períodos em que o teto de processamento conteve a conta e períodos contados, em duas palavras; linha vazia sem leitura.
_contencao_do_slice() {  # $1=pasta do slice
  local campo valor contidos="" contados=""
  if [ -r "$1/cpu.stat" ]; then
    while read -r campo valor; do
      case "$campo" in
        nr_periods) contados="$valor" ;;
        nr_throttled) contidos="$valor" ;;
      esac
    done < "$1/cpu.stat"
  fi
  printf '%s %s\n' "$contidos" "$contados"
}

_ler_limites() {  # $1=pasta do slice $2=vetor que recebe os valores; fica vazio o que não se leu
  local -n destino="$2"
  local arquivo campo quota periodo contidos contados
  destino[conta]="$(id -un)"
  destino[ulimit_u]="$(ulimit -u)"
  for arquivo in pids.max pids.current memory.max memory.high memory.current; do
    destino[$arquivo]="$(_ler_se_da "$1/$arquivo")"
  done
  for arquivo in pids.events memory.events; do
    destino[$arquivo]="$(_ler_se_da "$1/$arquivo" | tr '\n' ' ')"
  done
  destino[threads_da_maquina]="$(nproc --all)"
  read -r quota periodo <<<"$(_ler_se_da "$1/cpu.max")"
  read -r contidos contados < <(_contencao_do_slice "$1")
  destino[quota_us]="$quota"
  destino[periodo_us]="$periodo"
  destino[periodos_contidos]="$contidos"
  destino[periodos_contados]="$contados"
  destino[contida_s]=""
  if [ -n "$contidos" ] && [ -n "$periodo" ]; then destino[contida_s]=$((contidos * periodo / 1000000)); fi
  destino[threads_vivas]="$(_threads_da_conta "${destino[uid]}")"
  for campo in MemTotal MemAvailable SwapFree SwapTotal Committed_AS CommitLimit; do
    destino[$campo]="$(meminfo_kb "$campo")"
  done
  for arquivo in kernel/threads-max kernel/pid_max vm/overcommit_memory; do
    destino[${arquivo##*/}]="$(_ler_se_da "/proc/sys/$arquivo")"
  done
}

_amostrar_limites() {  # $1=pasta do slice $2=vetor que recebe a amostra $3=segundos
  local -n destino="$2"
  local fim agora leituras=0 contidos_antes contados_antes contidos contados
  read -r contidos_antes contados_antes < <(_contencao_do_slice "$1")
  fim=$(( $(date +%s) + $3 ))
  while [ "$(date +%s)" -lt "$fim" ]; do
    agora="$(_threads_da_conta "${destino[uid]}")"
    if [ -n "$agora" ] && [ "$agora" -gt "${destino[pico_threads]:-0}" ]; then destino[pico_threads]="$agora"; fi
    agora="$(_ler_se_da "$1/memory.current")"
    if [ -n "$agora" ] && [ "$agora" -gt "${destino[pico_memoria]:-0}" ]; then destino[pico_memoria]="$agora"; fi
    agora="$(meminfo_kb MemAvailable)"
    if [ -n "$agora" ] && [ "$agora" -lt "${destino[vale_memoria]:-$((agora + 1))}" ]; then destino[vale_memoria]="$agora"; fi
    leituras=$((leituras + 1))
    sleep 0.5
  done
  destino[leituras]="$leituras"
  read -r contidos contados < <(_contencao_do_slice "$1")
  if [ -n "$contados_antes" ] && [ -n "$contados" ]; then
    destino[amostra_contidos]=$((contidos - contidos_antes))
    destino[amostra_contados]=$((contados - contados_antes))
  fi
}

# O teto de processamento da conta e por quanto tempo ele a conteve. O tempo é de relógio: períodos contidos vezes a
# duração do período. `throttled_usec` não serve, porque soma a espera de cada processador.
_limite_de_processamento() {  # $1=vetor dos valores lidos
  local -n lidos="$1"
  local quota="${lidos[quota_us]}" periodo="${lidos[periodo_us]}"
  local contidos="${lidos[periodos_contidos]:-0}" contados="${lidos[periodos_contados]:-0}"
  local segundos="${lidos[contida_s]:-0}" decimos partes
  if [ -z "$quota" ]; then
    printf 'slice %s cpu.max: ilegivel\n' "${lidos[slice]}"
    return 0
  fi
  if [ "$quota" = max ]; then
    printf 'teto de processamento da conta: sem teto, nas %s threads da máquina (slice %s cpu.max: max)\n' \
      "${lidos[threads_da_maquina]}" "${lidos[slice]}"
  else
    decimos=$((quota * 10 / periodo))
    printf 'teto de processamento da conta: %s,%s de %s threads (slice %s cpu.max: %s %s)\n' \
      "$((decimos / 10))" "$((decimos % 10))" "${lidos[threads_da_maquina]}" "${lidos[slice]}" "$quota" "$periodo"
  fi
  [ "$contados" -gt 0 ] || return 0
  partes=$((contidos * 1000 / contados))
  printf 'contida pelo teto: %s h %s min %s s desde que a conta subiu, em %s de %s períodos de %s ms (%s,%s%%)\n' \
    "$((segundos / 3600))" "$((segundos % 3600 / 60))" "$((segundos % 60))" "$contidos" "$contados" \
    "$((periodo / 1000))" "$((partes / 10))" "$((partes % 10))"
}

_limites_em_texto() {  # $1=vetor dos valores lidos
  local -n lidos="$1"
  local arquivo
  printf 'conta: %s (uid %s)\n' "${lidos[conta]}" "${lidos[uid]}"
  printf 'ulimit -u (processos+threads da conta): %s\n' "${lidos[ulimit_u]}"
  for arquivo in pids.max pids.current memory.max memory.high memory.current; do
    printf 'slice %s %s: %s\n' "${lidos[slice]}" "$arquivo" "${lidos[$arquivo]:-ilegivel}"
  done
  _limite_de_processamento "$1"
  if [ -n "${lidos[pids.events]}" ]; then
    printf 'slice pids.events (max = fork recusado pelo teto de pids): %s\n' "${lidos[pids.events]}"
  fi
  if [ -n "${lidos[memory.events]}" ]; then
    printf 'slice memory.events (oom/oom_kill = falta de memória no slice): %s\n' "${lidos[memory.events]}"
  fi
  printf 'threads vivas da conta agora: %s\n' "${lidos[threads_vivas]:-ilegivel}"
  printf 'memória (kB): MemTotal %s · MemAvailable %s · SwapFree %s de %s · Committed_AS %s · CommitLimit %s\n' \
    "${lidos[MemTotal]}" "${lidos[MemAvailable]}" "${lidos[SwapFree]}" "${lidos[SwapTotal]}" \
    "${lidos[Committed_AS]}" "${lidos[CommitLimit]}"
  for arquivo in threads-max pid_max overcommit_memory; do
    if [ -n "${lidos[$arquivo]}" ]; then printf 'kernel %s: %s\n' "$arquivo" "${lidos[$arquivo]}"; fi
  done
  [ "${lidos[amostra_s]}" -gt 0 ] || return 0
  printf 'amostra (%s s, %s leituras): pico de threads da conta %s · pico de memory.current do slice %s B · vale de MemAvailable %s kB\n' \
    "${lidos[amostra_s]}" "${lidos[leituras]}" "${lidos[pico_threads]:-ilegivel}" "${lidos[pico_memoria]:-ilegivel}" \
    "${lidos[vale_memoria]:-ilegivel}"
  printf 'contida pelo teto na amostra: %s de %s períodos\n' \
    "${lidos[amostra_contidos]:-ilegivel}" "${lidos[amostra_contados]:-ilegivel}"
}

_limites_em_json() {  # $1=vetor dos valores lidos
  local -n lidos="$1"
  local nome
  for nome in "${!lidos[@]}"; do printf '%s\t%s\n' "$nome" "${lidos[$nome]}"; done | jq -R -s -c '
    def valor: if . == null or . == "" then null else (tonumber? // .) end;
    def contagens: if . == null or . == "" then null else
      (split(" ") | map(select(length > 0))) as $p | [range(0; $p | length; 2) | {($p[.]): ($p[. + 1] | valor)}] | add end;
    split("\n") | map(select(length > 0) | split("\t") | {(.[0]): .[1]}) | add
    | {conta, uid: (.uid | valor), ulimit_u: (.ulimit_u | valor), slice,
       pids: {max: (.["pids.max"] | valor), current: (.["pids.current"] | valor), events: (.["pids.events"] | contagens)},
       memory: {max: (.["memory.max"] | valor), high: (.["memory.high"] | valor),
                current: (.["memory.current"] | valor), events: (.["memory.events"] | contagens)},
       cpu: {quota_us: (.quota_us | valor), periodo_us: (.periodo_us | valor),
             threads_da_maquina: (.threads_da_maquina | valor), contida_s: (.contida_s | valor),
             periodos_contidos: (.periodos_contidos | valor), periodos_contados: (.periodos_contados | valor)},
       threads_vivas: (.threads_vivas | valor),
       memoria_kb: {MemTotal: (.MemTotal | valor), MemAvailable: (.MemAvailable | valor), SwapFree: (.SwapFree | valor),
                    SwapTotal: (.SwapTotal | valor), Committed_AS: (.Committed_AS | valor), CommitLimit: (.CommitLimit | valor)},
       kernel: {threads_max: (.["threads-max"] | valor), pid_max: (.pid_max | valor),
                overcommit_memory: (.overcommit_memory | valor)},
       amostra: (if .amostra_s == "0" then null else
         {segundos: (.amostra_s | valor), leituras: (.leituras | valor), pico_threads: (.pico_threads | valor),
          pico_memory_current: (.pico_memoria | valor), vale_mem_available_kb: (.vale_memoria | valor),
          periodos_contidos: (.amostra_contidos | valor), periodos_contados: (.amostra_contados | valor)} end)}'
}

limites() {
  local json=0 amostrar=0 pasta uso='uso: infra limites [--amostrar <segundos>] [--json]'
  while [ $# -gt 0 ]; do
    case "$1" in
      --json) json=1; shift ;;
      --amostrar) amostrar="${2:?$uso}"; shift 2 ;;
      *) echo "$uso" >&2; exit 2 ;;
    esac
  done
  case "$amostrar" in *[!0-9]*) echo "infra: erro: --amostrar pede segundos inteiros" >&2; exit 2 ;; esac
  local -A valores=([uid]="$(id -u)" [amostra_s]=$((10#$amostrar)))
  valores[slice]="user-${valores[uid]}.slice"
  pasta="/sys/fs/cgroup/user.slice/${valores[slice]}"
  _ler_limites "$pasta" valores
  if [ "${valores[amostra_s]}" -gt 0 ]; then _amostrar_limites "$pasta" valores "${valores[amostra_s]}"; fi
  if [ "$json" = 1 ]; then _limites_em_json valores; else _limites_em_texto valores; fi
}

_infra_imagens() {
  [ -x "$IMAGENS_AJUDANTE" ] || { printf 'infra: erro: dependência bin/_infra/imagens: ausente (%s)\n' "$IMAGENS_AJUDANTE" >&2; exit 3; }
  exec "$IMAGENS_AJUDANTE" listar "$@"
}

_infra_cache() {
  if [ $# -eq 0 ]; then cache ver; else cache "$@"; fi
}

_infra_rodar() {
  exigir_sujeito "infra rodar" || exit $?
  exec python3 "$AQUI/_infra/rodar-peca.py" rodar "$@"
}

# Fim da biblioteca compartilhada de infra (carregada por bin/ops).
