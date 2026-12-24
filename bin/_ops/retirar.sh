#!/usr/bin/env bash
# retirar.sh — ato `ops retirar` sobre declarações de rotina e job em fichario (story #4762).

ops_ato_retirar() {
  ATO_ATUAL="retirar"
  [ $# -gt 0 ] || ajuda_recusar_uso ops retirar --regra "ops retirar exige fichario rotina:<slug> ou job:<slug>"
  local sub="$1"; shift
  case "$sub" in
    -*) ajuda_recusar_flag ops retirar "$sub" ;;
    fichario) ;;
    *) ajuda_recusar_uso ops retirar --recebido "$sub" --regra "ops retirar opera sobre o substrato fichario (rotina:<slug> ou job:<slug>)" ;;
  esac
  [ $# -gt 0 ] || ajuda_recusar_uso ops retirar --regra "ops retirar fichario exige rotina:<slug> ou job:<slug>"
  local classe="" slug=""
  case "$1" in
    -*) ajuda_recusar_flag ops retirar "$1" ;;
    rotina:*|job:*) classe="${1%%:*}"; slug="${1#*:}"; shift ;;
    rotina|job)
      classe="$1"; shift
      [ $# -gt 0 ] || ajuda_recusar_uso ops retirar --recebido "$classe" --regra "ops retirar fichario $classe exige <slug>"
      slug="$1"; shift ;;
    *) ajuda_recusar_uso ops retirar --recebido "$1" --regra "ops retirar fichario aceita apenas rotina:<slug> ou job:<slug>" ;;
  esac
  [ -n "$slug" ] || ajuda_recusar_uso ops retirar --recebido "${classe}:" --regra "ops retirar fichario ${classe}:<slug> exige slug não vazio"
  local py
  py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops retirar fichario" "python" \
    "retirada de rotina exige interpretador Python" "verifique o venv do harness ou PF_OPS_PYTHON" "ops retirar --help"
  PYTHONPATH="$AQUI:$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" exec "$py" -m _ops.rotina_cli desligar "$slug" "$@"
}
