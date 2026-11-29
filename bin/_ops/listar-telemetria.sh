#!/usr/bin/env bash
# listar-telemetria.sh — listagem de eixos e medições de telemetria em `ops listar telemetria` (story #4500).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_listar_telemetria() {
  ATO_ATUAL="listar"
  if [ $# -eq 0 ]; then
    printf 'rede\nram\nvram\ncpu\nhardware\ngpu\nlimites\nlogs\n'
    return 0
  fi
  local sub="$1"
  case "$sub" in
    --json)
      printf '{"eixos":["rede","ram","vram","cpu","hardware","gpu","limites","logs"]}\n'
      return 0
      ;;
    -*)
      ajuda_recusar_flag ops listar "$sub"
      ;;
    rede|ram|vram|cpu)
      cmd_medir "$@"
      ;;
    medir)
      shift
      cmd_medir "$@"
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
    *)
      ajuda_recusar_uso ops listar --recebido "$sub" \
        --regra "eixo desconhecido em ops listar telemetria: $sub — valores válidos: rede, ram, vram, cpu, hardware, gpu, limites"
      ;;
  esac
}
