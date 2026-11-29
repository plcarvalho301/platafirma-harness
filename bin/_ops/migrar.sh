#!/usr/bin/env bash
# migrar.sh — ato `ops migrar` (story #4500).

ops_ato_migrar() {
  local impl="$AQUI/_release/migrar"
  if [ ! -f "$impl" ]; then
    ops_recusar 3 \
      "dependencia-sem-resposta" \
      "ops migrar" \
      "$impl" \
      "implementação de migrar não encontrada em $impl" \
      "verifique a integridade da árvore do harness" \
      "ops migrar --help"
  fi
  if [ $# -ge 1 ] && [[ "$1" == banco:* ]]; then
    local banco="${1#banco:}"
    shift
    # segundo argumento opcional `release:<stack>:<sha>` preservado em ambiente para auditoria
    if [ $# -ge 1 ] && [[ "$1" == release:* ]]; then
      export PF_MIGRAR_RELEASE="$1"
      shift
    fi
    exec "${BASH:-/bin/bash}" "$impl" aplicar "$banco" "$@"
  fi
  exec "${BASH:-/bin/bash}" "$impl" "$@"
}
