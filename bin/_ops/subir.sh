#!/usr/bin/env bash
# subir.sh — ato `ops subir` (convergência de stack, units, agenda, ingress e dev, stories #4500 e #4762).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_ato_subir() {
  ATO_ATUAL="subir"
  local modo_dev=0 rev_dev="" manter_dev=0 alvo="" apos_duplo_hifen=0
  local -a extras=()
  [ "${1:-}" = "instancia" ] && shift
  while [ $# -gt 0 ]; do
    if [ "$apos_duplo_hifen" -eq 1 ]; then extras+=("$1"); shift; continue; fi
    case "$1" in
      --) apos_duplo_hifen=1; shift ;;
      --desenvolvimento)
        modo_dev=1; shift
        if [ $# -gt 0 ] && [[ "$1" != -* ]]; then
          [ -z "$rev_dev" ] || ajuda_recusar_uso ops subir --recebido="$1" --regra "ops subir --desenvolvimento aceita uma revisão só"
          rev_dev="$1"; shift
        fi ;;
      --desenvolvimento=*)
        modo_dev=1
        local val="${1#--desenvolvimento=}"
        [ -n "$val" ] || ajuda_recusar_uso ops subir --recebido="$1" --regra "ops subir --desenvolvimento exige <revisão>"
        [ -z "$rev_dev" ] || ajuda_recusar_uso ops subir --recebido="$val" --regra "ops subir --desenvolvimento aceita uma revisão só"
        rev_dev="$val"; shift ;;
      --manter) manter_dev=1; shift ;;
      -*)
        if [ -z "$alvo" ] || [ "$modo_dev" -eq 1 ]; then ajuda_recusar_flag ops subir "$1"; fi
        extras+=("$1"); shift ;;
      *)
        if [ -z "$alvo" ]; then alvo="$1"
        elif [ "$modo_dev" -eq 1 ] && [ -z "$rev_dev" ]; then rev_dev="$1"
        else extras+=("$1"); fi
        shift ;;
    esac
  done
  [ -n "$alvo" ] || ajuda_recusar_uso ops subir --regra "subir exige instancia stack:<slug>, units, agenda ou ingress"
  [[ "$alvo" == stack:* ]] && alvo="${alvo#stack:}"

  case "$alvo" in
    units|agenda|ingress)
      if [ "$modo_dev" -eq 1 ] || [ "$manter_dev" -eq 1 ]; then
        ajuda_recusar_uso ops subir --recebido="$alvo" --regra "ops subir instancia $alvo não aceita --desenvolvimento nem --manter"
      fi
      case "$alvo" in
        units) cmd_units aplicar "${extras[@]+"${extras[@]}"}" ;;
        agenda) cmd_agenda aplicar "${extras[@]+"${extras[@]}"}" ;;
        ingress) ingress "${extras[@]+"${extras[@]}"}" ;;
      esac
      return $? ;;
  esac

  if [ "$modo_dev" -eq 1 ]; then
    [ -n "$rev_dev" ] || ajuda_recusar_uso ops subir --recebido=--desenvolvimento --regra "ops subir --desenvolvimento exige <revisão>"
    [ "${#extras[@]}" -eq 0 ] || ajuda_recusar_uso ops subir --recebido="${extras[*]}" --regra "ops subir --desenvolvimento não aceita argumentos extras"
    local -a manter_args=()
    [ "$manter_dev" -eq 1 ] && manter_args=(--manter)
    cmd_stack_subir_dev "$alvo" "$rev_dev" "${manter_args[@]+"${manter_args[@]}"}"
    return $?
  fi
  [ "$manter_dev" -eq 0 ] || ajuda_recusar_uso ops subir --recebido=--manter --regra "--manter só vale com --desenvolvimento"
  cmd_stack up "$alvo" "${extras[@]+"${extras[@]}"}"
}
