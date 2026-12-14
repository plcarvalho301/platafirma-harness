#!/usr/bin/env bash
# ensaiar.sh — ato `ops ensaiar` sem efeito sobre fichario automacao|job e instancia configuracao:<unit|ingress> (story #4762).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

_ops_ensaiar_configuracao() {
  local slug="$1"; shift
  [ -n "$slug" ] || ajuda_recusar_uso ops ensaiar --recebido "configuracao:" \
    --regra "ops ensaiar instancia configuracao:<slug> exige slug não vazio (unit ou ingress)"
  if [ "$slug" = "ingress" ]; then
    ingress --ver "$@"
    return $?
  fi
  unit_env_ensaiar "$slug" "$@"
}

_ops_ensaiar_stack() {
  local slug="$1"; shift
  [ -n "$slug" ] || ajuda_recusar_uso ops ensaiar --recebido "stack:" \
    --regra "ops ensaiar instancia stack:<slug> exige slug não vazio"
  local py
  py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops ensaiar instancia" "python" \
    "ensaio de stack exige interpretador Python" "verifique o venv do harness ou PF_OPS_PYTHON" "ops ensaiar --help"
  PYTHONPATH="$AQUI:$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" exec "$py" -m _ops.ensaiar_stack "$slug" "$@"
}

ops_ato_ensaiar() {
  ATO_ATUAL="ensaiar"
  [ $# -gt 0 ] || ajuda_recusar_uso ops ensaiar --regra "ops ensaiar exige fichario automacao:<slug>|job:<slug> ou instancia configuracao:<unit|ingress>|stack:<slug>"
  local sub="$1"; shift
  case "$sub" in
    -*) ajuda_recusar_flag ops ensaiar "$sub" ;;
    instancia)
      [ $# -gt 0 ] || ajuda_recusar_uso ops ensaiar --regra "ops ensaiar instancia exige configuracao:<unit|ingress> ou stack:<slug>"
      case "$1" in
        -*) ajuda_recusar_flag ops ensaiar "$1" ;;
        configuracao:*) local s="${1#configuracao:}"; shift; _ops_ensaiar_configuracao "$s" "$@" ;;
        configuracao)
          shift
          [ $# -gt 0 ] || ajuda_recusar_uso ops ensaiar --recebido "configuracao" --regra "ops ensaiar instancia configuracao exige <unit|ingress>"
          local s="$1"; shift; _ops_ensaiar_configuracao "$s" "$@" ;;
        stack:*) local s="${1#stack:}"; shift; _ops_ensaiar_stack "$s" "$@" ;;
        stack)
          shift
          [ $# -gt 0 ] || ajuda_recusar_uso ops ensaiar --recebido "stack" --regra "ops ensaiar instancia stack exige <slug>"
          local s="$1"; shift; _ops_ensaiar_stack "$s" "$@" ;;
        *) ajuda_recusar_uso ops ensaiar --recebido "$1" --regra "ops ensaiar instancia aceita configuracao:<unit|ingress> ou stack:<slug>" ;;
      esac
      ;;
    fichario)
      [ $# -gt 0 ] || ajuda_recusar_uso ops ensaiar --regra "ops ensaiar fichario exige automacao:<slug> ou job:<slug>"
      local classe="" slug=""
      case "$1" in
        -*) ajuda_recusar_flag ops ensaiar "$1" ;;
        automacao:*|job:*) classe="${1%%:*}"; slug="${1#*:}"; shift ;;
        automacao|job)
          classe="$1"; shift
          [ $# -gt 0 ] || ajuda_recusar_uso ops ensaiar --recebido "$classe" --regra "ops ensaiar fichario $classe exige <slug>"
          slug="$1"; shift ;;
        *) ajuda_recusar_uso ops ensaiar --recebido "$1" --regra "ops ensaiar fichario aceita apenas automacao:<slug> ou job:<slug>" ;;
      esac
      [ -n "$slug" ] || ajuda_recusar_uso ops ensaiar --recebido "${classe}:" --regra "ops ensaiar fichario ${classe}:<slug> exige slug não vazio"
      local py
      py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops ensaiar fichario" "python" \
        "ensaio de automação exige interpretador Python" "verifique o venv do harness ou PF_OPS_PYTHON" "ops ensaiar --help"
      PYTHONPATH="$AQUI:$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" exec "$py" -m _ops.automacao_cli ensaiar "$slug" "$@"
      ;;
    *) ajuda_recusar_uso ops ensaiar --recebido "$sub" --regra "substrato inválido em ops ensaiar: $sub — use fichario ou instancia" ;;
  esac
}
