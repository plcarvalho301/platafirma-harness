#!/usr/bin/env bash
# expurgar.sh — ato `ops expurgar` (story #4500).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_release_lib.sh"

ops_ato_expurgar() {
  ATO_ATUAL="expurgar"
  local ver=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --ver) ver=1; shift ;;
      -*) ajuda_recusar_flag ops expurgar "$1" ;;
      *) ajuda_recusar_uso ops expurgar --recebido "$1" ;;
    esac
  done
  expurgar_fosseis "$ver"
}
