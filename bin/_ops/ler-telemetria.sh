#!/usr/bin/env bash
# ler-telemetria.sh — leitura de logs, medição, cache e telemetria da porta em `ops ler telemetria` (stories #4500 e #4762).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

_ops_ler_log_publicado() {
  local py
  py="$(_ops_python 2>/dev/null || command -v python3)"
  "$py" "$AQUI/_ops/ler_log_publicado.py" "$@"
}

_ops_ler_metrica_porta() {
  local py
  py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops ler telemetria $1" "python" \
    "leitura de telemetria da porta exige interpretador Python" "verifique o venv do harness ou PF_OPS_PYTHON" "ops ler --help"
  PYTHONPATH="$AQUI:$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" exec "$py" -m _metrica.cli "$@"
}

_ops_logs_com_flags() {
  local alvo="$1"
  if [[ "$alvo" == log:* ]]; then _ops_ler_log_publicado "$@"; return $?; fi
  if [[ "$alvo" == *var/log/seg* ]]; then
    ops_recusar 4 \
      "leitura-reservada-ao-seg" \
      "ops ler telemetria" \
      "$alvo" \
      "politica:0007" \
      "A leitura da trilha de segurança é reservada ao verbo seg; use 'seg ler trilha'." \
      "seg ler trilha" \
      "caminho=$alvo" "chamada=seg ler trilha" "morada=trilha"
  fi
  if [ "$alvo" = "coleta" ]; then shift; _coleta_logs_cmd 1 "$@"; return $?; fi
  if _e_unidade_coleta "$alvo"; then _coleta_logs_cmd 0 "$@"; return $?; fi
  shift
  [[ "$alvo" == stack:* ]] && alvo="${alvo#stack:}"
  local n=""
  local -a resto=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --linhas)
        [ $# -ge 2 ] || ajuda_recusar_uso ops ler --regra "--linhas exige um número de linhas"
        n="$2"; [[ "$n" == *-* ]] && n="${n##*-}"; shift 2 ;;
      *) resto+=("$1"); shift ;;
    esac
  done
  if [ -n "$n" ]; then logs "$alvo" "$n" "${resto[@]}"; else logs "$alvo" "${resto[@]}"; fi
}

ops_ler_telemetria() {
  ATO_ATUAL="ler"
  [ $# -gt 0 ] || ajuda_recusar_uso ops ler --regra "ler telemetria exige <alvo> [--linhas <n>], cache, <recorte-da-porta> ou hardware|gpu|limites|medir <eixo>"
  local sub="$1"
  case "$sub" in
    -*) ajuda_recusar_flag ops "ler telemetria" "$sub" ;;
    hardware) shift; hardware "$@" ;;
    gpu) shift; gpu "$@" ;;
    limites) shift; limites "$@" ;;
    medir) shift; cmd_medir "$@" ;;
    rede|ram|vram|cpu) cmd_medir "$@" ;;
    cache)
      shift
      if [ $# -gt 0 ]; then
        case "$1" in
          ver) shift; [ $# -eq 0 ] || ajuda_recusar_uso ops ler --recebido "$1" --regra "ler telemetria cache não aceita argumentos extras" ;;
          -*) ajuda_recusar_flag ops "ler telemetria" "$1" ;;
          *) ajuda_recusar_uso ops ler --recebido "$1" --regra "ler telemetria cache só aceita leitura (sem argumentos)" ;;
        esac
      fi
      cache ver
      ;;
    eventos|dia|ate-acerto|tateio|casos|verbos|comportamento|turnos|abertura|tokens|fitas|documentos|investigar)
      _ops_ler_metrica_porta "$@"
      ;;
    log:*) _ops_ler_log_publicado "$@" ;;
    coleta)
      shift
      _coleta_logs_cmd 1 "$@"
      ;;
    pf-coleta-*)
      _coleta_logs_cmd 0 "$@"
      ;;
    logs)
      shift
      [ $# -ge 1 ] || ajuda_recusar_uso ops ler --regra "ler telemetria logs exige <alvo>"
      _ops_logs_com_flags "$@"
      ;;
    *) _ops_logs_com_flags "$@" ;;
  esac
}
