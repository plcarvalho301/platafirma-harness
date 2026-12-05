#!/usr/bin/env bash
# listar-telemetria.sh — listagem de eixos, cache e recortes de telemetria em `ops listar telemetria` (stories #4500 e #4762).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_listar_telemetria() {
  ATO_ATUAL="listar"
  if [ $# -eq 0 ]; then
    printf 'rede\nram\nvram\ncpu\nhardware\ngpu\nlimites\nlogs\ncache\neventos\ndia\nate-acerto\ntateio\ncasos\nverbos\ncomportamento\nturnos\nabertura\ntokens\nfitas\ndocumentos\ninvestigar\n'
    return 0
  fi
  local sub="$1"
  case "$sub" in
    --json)
      printf '{"eixos":["rede","ram","vram","cpu","hardware","gpu","limites","logs","cache","eventos","dia","ate-acerto","tateio","casos","verbos","comportamento","turnos","abertura","tokens","fitas","documentos","investigar"]}\n'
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
