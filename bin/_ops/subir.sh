#!/usr/bin/env bash
# subir.sh — ato `ops subir` (convergência de stack e implantação de desenvolvimento, story #4500 e DT #1587).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_ato_subir() {
  ATO_ATUAL="subir"
  local modo_dev=0 rev_dev="" manter_dev=0 alvo="" apos_duplo_hifen=0
  local -a extras=()
  if [ "${1:-}" = "instancia" ]; then
    shift
  fi
  while [ $# -gt 0 ]; do
    if [ "$apos_duplo_hifen" -eq 1 ]; then
      extras+=("$1")
      shift
      continue
    fi
    case "$1" in
      --)
        apos_duplo_hifen=1
        shift
        ;;
      --desenvolvimento)
        modo_dev=1
        shift
        if [ $# -gt 0 ] && [[ "$1" != -* ]]; then
          if [ -n "$rev_dev" ]; then
            ajuda_recusar_uso ops subir --recebido="$1" --regra "ops subir --desenvolvimento aceita uma revisão só"
          fi
          rev_dev="$1"
          shift
        fi
        ;;
      --desenvolvimento=*)
        modo_dev=1
        local val="${1#--desenvolvimento=}"
        if [ -z "$val" ]; then
<<<<<<< HEAD
          ajuda_recusar_uso ops subir --recebido="$1" --regra "ops subir --desenvolvimento exige <revisão>"
        fi
        if [ -n "$rev_dev" ]; then
          ajuda_recusar_uso ops subir --recebido="$val" --regra "ops subir --desenvolvimento aceita uma revisão só"
=======
          ajuda_recusar_uso ops subir "--recebido=$1" --regra "ops subir --desenvolvimento exige <revisão>"
        fi
        if [ -n "$rev_dev" ]; then
          ajuda_recusar_uso ops subir "--recebido=$val" --regra "ops subir --desenvolvimento aceita uma revisão só"
>>>>>>> e19cb05c (fix(ops): passar --recebido=<valor> com sinal de igual em subir.sh para evitar ambiguidade de argparse (#dt-1581-check))
        fi
        rev_dev="$val"
        shift
        ;;
      --manter)
        manter_dev=1
        shift
        ;;
      -*)
        if [ -z "$alvo" ] || [ "$modo_dev" -eq 1 ]; then
          ajuda_recusar_flag ops subir "$1"
        fi
        extras+=("$1")
        shift
        ;;
      *)
        if [ -z "$alvo" ]; then
          alvo="$1"
        elif [ "$modo_dev" -eq 1 ] && [ -z "$rev_dev" ]; then
          rev_dev="$1"
        else
          extras+=("$1")
        fi
        shift
        ;;
    esac
  done
  if [ -z "$alvo" ]; then
    ajuda_recusar_uso ops subir --regra "subir exige instancia stack:<slug> ou <stack>"
  fi
  if [[ "$alvo" == stack:* ]]; then
    alvo="${alvo#stack:}"
  fi
  if [ "$modo_dev" -eq 1 ]; then
    if [ -z "$rev_dev" ]; then
<<<<<<< HEAD
      ajuda_recusar_uso ops subir --recebido=--desenvolvimento --regra "ops subir --desenvolvimento exige <revisão>"
    fi
    if [ "${#extras[@]}" -gt 0 ]; then
      ajuda_recusar_uso ops subir --recebido="${extras[*]}" --regra "ops subir --desenvolvimento não aceita argumentos extras"
=======
      ajuda_recusar_uso ops subir "--recebido=--desenvolvimento" --regra "ops subir --desenvolvimento exige <revisão>"
    fi
    if [ "${#extras[@]}" -gt 0 ]; then
      ajuda_recusar_uso ops subir "--recebido=${extras[*]}" --regra "ops subir --desenvolvimento não aceita argumentos extras"
>>>>>>> e19cb05c (fix(ops): passar --recebido=<valor> com sinal de igual em subir.sh para evitar ambiguidade de argparse (#dt-1581-check))
    fi
    local -a manter_args=()
    [ "$manter_dev" -eq 1 ] && manter_args=(--manter)
    cmd_stack_subir_dev "$alvo" "$rev_dev" "${manter_args[@]+"${manter_args[@]}"}"
    return $?
  fi
  if [ "$manter_dev" -eq 1 ]; then
<<<<<<< HEAD
    ajuda_recusar_uso ops subir --recebido=--manter --regra "--manter só vale com --desenvolvimento"
=======
    ajuda_recusar_uso ops subir "--recebido=--manter" --regra "--manter só vale com --desenvolvimento"
>>>>>>> e19cb05c (fix(ops): passar --recebido=<valor> com sinal de igual em subir.sh para evitar ambiguidade de argparse (#dt-1581-check))
  fi
  cmd_stack up "$alvo" "${extras[@]+"${extras[@]}"}"
}
