#!/usr/bin/env bash
# ler-instancia.sh — leitura de estado, saúde, configuração, backup e compose em `ops ler instancia` (stories #4500 e #4762).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

_ops_ler_instancia_configuracao() {
  local slug="$1"; shift
  [ -n "$slug" ] || ajuda_recusar_uso ops ler --recebido "configuracao:" --regra "configuracao:<slug> exige um slug não vazio (ingress, unit ou stack)"
  if [ "$slug" = "ingress" ]; then ingress --ver "$@"; return $?; fi
  if e_unit "$slug" || e_unit "${slug%.service}.service"; then unit_env "$slug" --ver "$@"; return $?; fi
  cmd_stack config "$slug" "$@"
}

_ops_ler_instancia_backup() {
  local alvo="$1"; shift
  [ -n "$alvo" ] || ajuda_recusar_uso ops ler --recebido "backup:" --regra "backup:<alvo> exige um alvo não vazio"
  local reg="${INFRA_BACKUPS:-$AQUI/../registro/backups.json}"
  [ -r "$reg" ] || ops_recusar 3 "dependencia-sem-resposta" "ops ler instancia backup:$alvo" "$reg" \
    "registro de backups ausente ou ilegível" "verifique a release do harness" "ops ler --help"
  local py
  py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops ler instancia backup:$alvo" "python" \
    "leitura de backup exige interpretador Python" "verifique o venv do harness ou PF_OPS_PYTHON" "ops ler --help"
  INFRA_BACKUPS_REG="$reg" exec "$py" "$AQUI/_infra/backup.py" --alvo "$alvo" "$@"
}

ops_ler_instancia() {
  ATO_ATUAL="ler"
  if [ $# -eq 0 ]; then estado; return $?; fi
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
    configuracao:*) shift; _ops_ler_instancia_configuracao "${sub#configuracao:}" "$@" ;;
    configuracao)
      shift
      [ $# -ge 1 ] || ajuda_recusar_uso ops ler --recebido "configuracao" --regra "ops ler instancia configuracao exige <slug> ou configuracao:<slug>"
      local slug="$1"; shift; _ops_ler_instancia_configuracao "$slug" "$@"
      ;;
    backup:*) shift; _ops_ler_instancia_backup "${sub#backup:}" "$@" ;;
    backup)
      shift
      [ $# -ge 1 ] || ajuda_recusar_uso ops ler --recebido "backup" --regra "ops ler instancia backup exige <alvo> ou backup:<alvo>"
      local alvo="$1"; shift; _ops_ler_instancia_backup "$alvo" "$@"
      ;;
    coleta) shift; _coleta_estado_cmd 1 "$@" ;;
    pf-coleta-*) _coleta_estado_cmd 0 "$@" ;;
    stack:*)
      shift
      local _st_slug="${sub#stack:}"
      if [ -z "$_st_slug" ]; then
        ajuda_recusar_uso ops ler --codigo argumento-ausente --onde "ops ler instancia" --recebido "stack:" --argumento "<stack>"
      fi
      if ! _stack_registrada "$_st_slug"; then
        ops_recusar 1 "stack-inexistente" "ops ler instancia" "stack:$_st_slug" \
          "interface-de-verbo:ops#codigos-de-saida" \
          "Liste as stacks declaradas e informe um slug existente." \
          "ops listar instancia" "stack=$_st_slug"
      fi
      estado "$_st_slug" "$@" ;;

    *) estado "$@" ;;
  esac
}
