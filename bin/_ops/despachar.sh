#!/usr/bin/env bash
# despachar.sh — ato `ops despachar` via borda comum `lib/despacho/borda.py` (story #4500).

ops_ato_despachar() {
  local py
  py="$(_ops_python)" || ops_recusar 3 \
    "dependencia-sem-resposta" \
    "ops despachar" \
    "python" \
    "o ato despachar exige interpretador Python da release" \
    "verifique o venv do harness ou PF_OPS_PYTHON" \
    "ops despachar --help"
  (
    cd "$AQUI/.."
    PF_HARNESS_DIR="${PF_HARNESS_DIR:-$AQUI/..}" \
    PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
      "$py" -m despacho.borda ops despachar "$@"
  )
}
