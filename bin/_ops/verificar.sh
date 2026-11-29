#!/usr/bin/env bash
# verificar.sh — ato `ops verificar` via `lib/verificador`, sem cache e sem gravar veredito (story #4500).

ops_ato_verificar() {
  local py
  py="$(_ops_python)" || ops_recusar 3 \
    "dependencia-sem-resposta" \
    "ops verificar" \
    "python" \
    "o ato verificar exige interpretador Python da release" \
    "verifique o venv do harness ou PF_OPS_PYTHON" \
    "ops verificar --help"
  (
    cd "$AQUI/.."
    PF_HARNESS_DIR="${PF_HARNESS_DIR:-$AQUI/..}" \
    PYTHONPATH="$AQUI/../lib:$AQUI${PYTHONPATH:+:$PYTHONPATH}" \
      "$py" -m verificador ops verificar "$@"
  )
}
