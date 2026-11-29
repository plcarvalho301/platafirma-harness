#!/usr/bin/env bash
# limpar.sh — ato `ops limpar` (arvore-da-release, instancia/remover e limpeza de host, story #4500).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_ato_limpar() {
  ATO_ATUAL="limpar"
  if [ $# -eq 0 ]; then
    ajuda_recusar_uso ops limpar --regra "limpar exige arvore-da-release, instancia <alvo> ou logs|quarentena|jobs|fossil|imagens|cache"
  fi
  local sub="$1"
  shift
  case "$sub" in
    -*)
      ajuda_recusar_flag ops limpar "$sub"
      ;;
    arvore-da-release)
      # shellcheck disable=SC1091
      . "$AQUI/_ops/expurgar.sh"
      ops_ato_expurgar "$@"
      ;;
    instancia)
      if [ $# -eq 0 ]; then
        ajuda_recusar_uso ops limpar --regra "ops limpar instancia exige <alvo> [--ver]"
      fi
      remover "$@"
      ;;
    logs|quarentena|jobs|fossil|imagens|cache)
      cmd_limpeza "$sub" "$@"
      ;;
    *)
      ajuda_recusar_uso ops limpar --recebido "$sub" \
        --regra "alvo desconhecido em ops limpar: $sub — valores válidos: arvore-da-release, instancia, logs, quarentena, jobs, fossil, imagens, cache"
      ;;
  esac
}
