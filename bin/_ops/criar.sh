#!/usr/bin/env bash
# criar.sh — ato `ops criar` sobre declarações de automacao e job em fichario (story #4762).

ops_ato_criar() {
  ATO_ATUAL="criar"
  [ $# -gt 0 ] || ajuda_recusar_uso ops criar --regra "ops criar exige fichario automacao:<slug> ou job:<slug> [opções]"
  local sub="$1"; shift
  case "$sub" in
    -*) ajuda_recusar_flag ops criar "$sub" ;;
    fichario) ;;
    *) ajuda_recusar_uso ops criar --recebido "$sub" --regra "ops criar opera sobre o substrato fichario (automacao:<slug> ou job:<slug>)" ;;
  esac
  [ $# -gt 0 ] || ajuda_recusar_uso ops criar --regra "ops criar fichario exige automacao:<slug> ou job:<slug>"
  local classe="" slug=""
  case "$1" in
    -*) ajuda_recusar_flag ops criar "$1" ;;
    automacao:*|job:*)
      classe="${1%%:*}"; slug="${1#*:}"; shift ;;
    automacao|job)
      classe="$1"; shift
      [ $# -gt 0 ] || ajuda_recusar_uso ops criar --recebido "$classe" --regra "ops criar fichario $classe exige <slug>"
      slug="$1"; shift ;;
    *)
      ajuda_recusar_uso ops criar --recebido "$1" --regra "ops criar fichario aceita apenas automacao:<slug> ou job:<slug>" ;;
  esac
  [ -n "$slug" ] || ajuda_recusar_uso ops criar --recebido "${classe}:" --regra "ops criar fichario ${classe}:<slug> exige slug não vazio"
  local py
  py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops criar fichario" "python" \
    "criação de automação exige interpretador Python" "verifique o venv do harness ou PF_OPS_PYTHON" "ops criar --help"
  PYTHONPATH="$AQUI:$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" exec "$py" -m _ops.automacao_cli declarar "$slug" "$@"
}
