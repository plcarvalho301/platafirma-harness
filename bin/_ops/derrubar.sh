#!/usr/bin/env bash
# derrubar.sh — ato `ops derrubar` (parada de stack, vindo de `infra down`, story #4500).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_ato_derrubar() {
  ATO_ATUAL="derrubar"
  if [ "${1:-}" = "instancia" ]; then
    shift
  fi
  if [ $# -eq 0 ]; then
    ajuda_recusar_uso ops derrubar --regra "derrubar exige instancia stack:<slug> ou <stack>"
  fi
  if [[ "$1" == -* ]]; then
    ajuda_recusar_flag ops derrubar "$1"
  fi
  local alvo="$1"
  shift
  if [[ "$alvo" == stack:* ]]; then
    alvo="${alvo#stack:}"
  fi
  cmd_stack down "$alvo" "$@"
}
