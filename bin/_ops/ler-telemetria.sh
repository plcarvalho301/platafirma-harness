#!/usr/bin/env bash
# ler-telemetria.sh — leitura de logs, medição e telemetria do host em `ops ler telemetria` (story #4500).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

_ops_ler_log_publicado() {
  local py
  py="$(_ops_python 2>/dev/null || command -v python3)"
  "$py" "$AQUI/_ops/ler_log_publicado.py" "$@"
}

_ops_logs_com_flags() {
  local alvo="$1"
  if [[ "$alvo" == log:* ]]; then
    _ops_ler_log_publicado "$@"
    return $?
  fi
  shift
  if [[ "$alvo" == stack:* ]]; then
    alvo="${alvo#stack:}"
  fi
  local n=""
  local -a resto=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --linhas)
        [ $# -ge 2 ] || ajuda_recusar_uso ops ler --regra "--linhas exige um número de linhas"
        n="$2"
        if [[ "$n" == *-* ]]; then
          n="${n##*-}"
        fi
        shift 2
        ;;
      *)
        resto+=("$1")
        shift
        ;;
    esac
  done
  if [ -n "$n" ]; then
    logs "$alvo" "$n" "${resto[@]}"
  else
    logs "$alvo" "${resto[@]}"
  fi
}

ops_ler_telemetria() {
  ATO_ATUAL="ler"
  if [ $# -eq 0 ]; then
    ajuda_recusar_uso ops ler --regra "ler telemetria exige <alvo> [--linhas <n>] ou hardware|gpu|limites|medir <eixo>"
  fi
  local sub="$1"
  case "$sub" in
    -*)
      ajuda_recusar_flag ops ler "$sub"
      ;;
    hardware)
      shift
      hardware "$@"
      ;;
    gpu)
      shift
      gpu "$@"
      ;;
    limites)
      shift
      limites "$@"
      ;;
    medir)
      shift
      cmd_medir "$@"
      ;;
    rede|ram|vram|cpu)
      cmd_medir "$@"
      ;;
    log:*)
      _ops_ler_log_publicado "$@"
      ;;
    logs)
      shift
      [ $# -ge 1 ] || ajuda_recusar_uso ops ler --regra "ler telemetria logs exige <alvo>"
      _ops_logs_com_flags "$@"
      ;;
    *)
      _ops_logs_com_flags "$@"
      ;;
  esac
}
