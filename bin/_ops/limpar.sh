#!/usr/bin/env bash
# limpar.sh — ato `ops limpar` (arvore-da-release, instancia e sobreposicao, stories #4500 e #4762).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

_ops_limpar_arvore() {
  # shellcheck disable=SC1091
  . "$AQUI/_ops/_release_lib.sh"
  local ver=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --ver) ver=1; shift ;;
      -*) ajuda_recusar_flag ops limpar "$1" ;;
      *) ajuda_recusar_uso ops limpar --recebido "$1" ;;
    esac
  done
  expurgar_fosseis "$ver"
}

ops_ato_limpar() {
  ATO_ATUAL="limpar"
  [ $# -gt 0 ] || ajuda_recusar_uso ops limpar --regra "limpar exige arvore-da-release ou instancia <alvo>"
  local sub="$1"; shift
  case "$sub" in
    -*) ajuda_recusar_flag ops limpar "$sub" ;;
    arvore-da-release) _ops_limpar_arvore "$@" ;;
    instancia)
      [ $# -gt 0 ] || ajuda_recusar_uso ops limpar --regra "ops limpar instancia exige <alvo> [--ver]"
      case "$1" in
        logs|quarentena|jobs|fossil|imagens|cache)
          local alvo_l="$1"; shift
          cmd_limpeza "$alvo_l" "$@" ;;
        sobreposicao:*)
          local stk="${1#sobreposicao:}"; shift
          [ -n "$stk" ] || ajuda_recusar_uso ops limpar --recebido "sobreposicao:" --regra "sobreposicao:<stack> exige slug da stack"
          sobreposicao remover "$stk" "$@" ;;
        sobreposicao)
          shift
          [ "${1:-}" = "remover" ] && shift
          sobreposicao remover "$@" ;;
        deploy:*)
          local stk="${1#deploy:}"; shift
          [ -n "$stk" ] || ajuda_recusar_uso ops limpar --recebido "deploy:" --regra "deploy:<stack> exige slug da stack"
          _remover_deploy_stack "$stk" "$@" ;;
        *) remover "$@" ;;
      esac ;;
    logs|quarentena|jobs|fossil|imagens|cache)
      printf 'ops limpar %s: aviso — forma curta transitória (dt-1792); prefira ops limpar instancia %s\n' "$sub" "$sub" >&2
      cmd_limpeza "$sub" "$@" ;;
    *)
      ajuda_recusar_uso ops limpar --recebido "$sub" \
        --regra "alvo desconhecido em ops limpar: $sub — use arvore-da-release ou instancia <alvo>" ;;
  esac
}
