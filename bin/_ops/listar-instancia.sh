#!/usr/bin/env bash
# listar-instancia.sh — listagem de instâncias, imagens e peças em `ops listar instancia` (story #4500).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_listar_instancia() {
  ATO_ATUAL="listar"
  if [ $# -eq 0 ]; then
    estado
    return $?
  fi
  local sub="$1"
  case "$sub" in
    --json) estado "$@" ;;
    -*) ajuda_recusar_flag ops listar "$sub" ;;
    estado) shift; estado "$@" ;;
    saude) shift; saude "$@" ;;
    imagens)
      shift
      [ -x "$IMAGENS_AJUDANTE" ] || ops_recusar 3 \
        "dependencia-sem-resposta" \
        "ops listar instancia" \
        "$IMAGENS_AJUDANTE" \
        "ajudante bin/_infra/imagens ausente" \
        "verifique a release do harness" \
        "ops listar --help"
      exec "$IMAGENS_AJUDANTE" listar "$@"
      ;;
    ps|config) shift; cmd_stack "$sub" "$@" ;;
    pecas) shift; exec python3 "$AQUI/_infra/rodar-peca.py" pecas "$@" ;;
    stack:*)
      local slug="${sub#stack:}"
      shift
      estado "$slug" "$@"
      ;;
    *)
      estado "$@"
      ;;
  esac
}
