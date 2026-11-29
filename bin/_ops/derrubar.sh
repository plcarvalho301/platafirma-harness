#!/usr/bin/env bash
# derrubar.sh — ato `ops derrubar` (parada de stack e implantação de desenvolvimento, stories #4500 e #4504).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_ato_derrubar() {
  ATO_ATUAL="derrubar"
  local modo_dev=0 alvo=""
  local -a extras=()
  if [ "${1:-}" = "instancia" ]; then
    shift
  fi
  while [ $# -gt 0 ]; do
    case "$1" in
      --desenvolvimento)
        modo_dev=1
        shift
        ;;
      -*)
        if [ -z "$alvo" ]; then
          ajuda_recusar_flag ops derrubar "$1"
        fi
        extras+=("$1")
        shift
        ;;
      *)
        if [ -z "$alvo" ]; then
          alvo="$1"
        else
          extras+=("$1")
        fi
        shift
        ;;
    esac
  done
  if [ -z "$alvo" ]; then
    ajuda_recusar_uso ops derrubar --regra "derrubar exige instancia stack:<slug> ou <stack>"
  fi
  if [[ "$alvo" == stack:* ]]; then
    alvo="${alvo#stack:}"
  fi
  if [ "$modo_dev" -eq 1 ]; then
    if [ "${#extras[@]}" -gt 0 ]; then
      ajuda_recusar_uso ops derrubar --recebido "${extras[*]}" --regra "ops derrubar --desenvolvimento não aceita argumentos extras"
    fi
    cmd_stack_derrubar_dev "$alvo"
    return $?
  fi
  cmd_stack down "$alvo" "${extras[@]+"${extras[@]}"}"
}
