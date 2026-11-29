#!/usr/bin/env bash
# promover.sh — ato `ops promover` e ganchos internos `_medir-suite` / `_medir-imagem` (story #4500).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_release_lib.sh"

ops_ato_promover() {
  ATO_ATUAL="promover"
  entrar_na_fila_de_promocao promover "$@"
  cmd_promover "$@"
}

ops_interno_promover() {
  local sub="$1"
  shift
  case "$sub" in
    _medir-suite)
      [ $# -eq 2 ] || [ $# -eq 3 ] || { printf 'ops: _medir-suite <repo> <sha> [<base>]\n' >&2; exit 2; }
      GATE_MARCA=""; local rc_m=0
      PF_GATE_SINCRONO=1 gate_suite_verdes "$1" "$2" "${3:-}" || rc_m=$?
      gravar_ultimo_gate "$1" "$2"
      if [ "$rc_m" -eq 5 ] && [ -n "$GATE_MARCA" ]; then
        printf '%s\n' "$GATE_SUITE_DETALHE" > "$GATE_MARCA" 2>/dev/null || true
      fi
      printf 'suite: %s %s\n' "$GATE_SUITE_STATUS" "$GATE_SUITE_DETALHE"
      exit "$rc_m"
      ;;
    _medir-imagem)
      [ $# -eq 3 ] || { printf 'ops: _medir-imagem <repo> <sha> <stack>\n' >&2; exit 2; }
      local rc_i=0 ajud_i
      ajud_i="$(achar_deploy)"
      [ -n "$ajud_i" ] || { printf 'ops: dependência ausente: ajudante bin/_release/stack\n' >&2; rc_i=3; }
      [ "$rc_i" -ne 0 ] || "$ajud_i" testar "$3" "$2" || rc_i=$?
      mkdir -p "$(dirname "$(imagem_marca "$1" "$2" "$3")")" 2>/dev/null || true
      printf '%s\n' "$rc_i" > "$(imagem_marca "$1" "$2" "$3")" 2>/dev/null || true
      exit "$rc_i"
      ;;
    *)
      ajuda_recusar_ato ops "$sub"
      ;;
  esac
}
