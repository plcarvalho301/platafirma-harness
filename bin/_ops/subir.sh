#!/usr/bin/env bash
# subir.sh — ato `ops subir` (convergência de stack, vindo de `infra up`, story #4500).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_ato_subir() {
  ATO_ATUAL="subir"
  if [ "${1:-}" = "instancia" ]; then
    shift
  fi
  if [ $# -eq 0 ]; then
    ajuda_recusar_uso ops subir --regra "subir exige instancia stack:<slug> ou <stack>"
  fi
  if [[ "$1" == -* ]]; then
    ajuda_recusar_flag ops subir "$1"
  fi
  local alvo="$1"
  shift
  if [[ "$alvo" == stack:* ]]; then
    alvo="${alvo#stack:}"
  fi
  cmd_stack up "$alvo" "$@"
}
