#!/usr/bin/env bash
# trocar.sh — ato `ops trocar` sobre instancia configuracao:<slug> e fichario automacao|job (story #4762).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

_ops_trocar_configuracao() {
  local slug="$1"; shift
  [ -n "$slug" ] || ajuda_recusar_uso ops trocar --recebido "configuracao:" \
    --regra "ops trocar instancia configuracao:<slug> exige slug não vazio (unit, ingress, agenda ou units)"
  case "$slug" in
    ingress) ingress "$@" ;;
    agenda) cmd_agenda aplicar "$@" ;;
    units) cmd_units aplicar "$@" ;;
    *)
      [ $# -gt 0 ] || ajuda_recusar_uso ops trocar --recebido "configuracao:$slug" \
        --regra "ops trocar instancia configuracao:<unit> exige CHAVE=VALOR ou --credencial NOME=stack/segredo"
      unit_env "$slug" "$@"
      ;;
  esac
}

ops_ato_trocar() {
  ATO_ATUAL="trocar"
  [ $# -gt 0 ] || ajuda_recusar_uso ops trocar --regra "ops trocar exige instancia configuracao:<slug> ou fichario automacao:<slug>|job:<slug>"
  local sub="$1"; shift
  case "$sub" in
    -*) ajuda_recusar_flag ops trocar "$sub" ;;
    instancia)
      [ $# -gt 0 ] || ajuda_recusar_uso ops trocar --regra "ops trocar instancia exige configuracao:<slug>"
      case "$1" in
        -*) ajuda_recusar_flag ops trocar "$1" ;;
        configuracao:*) local s="${1#configuracao:}"; shift; _ops_trocar_configuracao "$s" "$@" ;;
        configuracao)
          shift
          [ $# -gt 0 ] || ajuda_recusar_uso ops trocar --recebido "configuracao" --regra "ops trocar instancia configuracao exige <slug>"
          local s="$1"; shift; _ops_trocar_configuracao "$s" "$@" ;;
        *) ajuda_recusar_uso ops trocar --recebido "$1" --regra "ops trocar instancia aceita apenas configuracao:<unit|ingress|agenda|units>" ;;
      esac
      ;;
    fichario)
      [ $# -gt 0 ] || ajuda_recusar_uso ops trocar --regra "ops trocar fichario exige automacao:<slug> ou job:<slug>"
      local classe="" slug=""
      case "$1" in
        -*) ajuda_recusar_flag ops trocar "$1" ;;
        automacao:*|job:*) classe="${1%%:*}"; slug="${1#*:}"; shift ;;
        automacao|job)
          classe="$1"; shift
          [ $# -gt 0 ] || ajuda_recusar_uso ops trocar --recebido "$classe" --regra "ops trocar fichario $classe exige <slug>"
          slug="$1"; shift ;;
        *) ajuda_recusar_uso ops trocar --recebido "$1" --regra "ops trocar fichario aceita apenas automacao:<slug> ou job:<slug>" ;;
      esac
      [ -n "$slug" ] || ajuda_recusar_uso ops trocar --recebido "${classe}:" --regra "ops trocar fichario ${classe}:<slug> exige slug não vazio"
      local py
      py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops trocar fichario" "python" \
        "troca de automação exige interpretador Python" "verifique o venv do harness ou PF_OPS_PYTHON" "ops trocar --help"
      PYTHONPATH="$AQUI:$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" exec "$py" -m _ops.automacao_cli trocar "$slug" "$@"
      ;;
    *) ajuda_recusar_uso ops trocar --recebido "$sub" --regra "substrato inválido em ops trocar: $sub — use instancia ou fichario" ;;
  esac
}
