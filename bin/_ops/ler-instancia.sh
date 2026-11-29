#!/usr/bin/env bash
# ler-instancia.sh — leitura de estado/saúde/config/ps de instância em `ops ler instancia` (story #4500).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_ler_instancia() {
  ATO_ATUAL="ler"
  if [ $# -eq 0 ]; then
    estado
    return $?
  fi
  local sub="$1"
  case "$sub" in
    --json) estado "$@" ;;
    -*) ajuda_recusar_flag ops ler "$sub" ;;
    estado) shift; estado "$@" ;;
    saude) shift; saude "$@" ;;
    imagens)
      shift
      [ -x "$IMAGENS_AJUDANTE" ] || ops_recusar 3 "dependencia-sem-resposta" "ops ler instancia" "$IMAGENS_AJUDANTE" "ajudante bin/_infra/imagens ausente" "verifique a release do harness" "ops ler --help"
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
