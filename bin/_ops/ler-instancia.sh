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

# Limites efetivos por contêiner de pé: `[stack:<slug>|<contêiner>] --limites [--json]`; sem alvo, todos.
_ops_ler_instancia_limites() {
  local alvo="" a nome est saude linhas="" de_pe py
  local -a nomes=() saida=()
  for a in "$@"; do
    case "$a" in
      --limites) ;;
      --json) saida=(--json) ;;
      -*) ajuda_recusar_flag ops ler "$a" ;;
      *)
        [ -z "$alvo" ] || ajuda_recusar_uso ops ler --recebido "$a" --regra "ops ler instancia --limites aceita um alvo só"
        alvo="$a" ;;
    esac
  done
  # A lista vem antes da resolução do alvo: daemon fora não pode virar «nenhum contêiner de pé».
  de_pe="$(docker ps --format '{{.Names}}' 2>/dev/null)" || ops_recusar 3 "dependencia-sem-resposta" \
    "ops ler instancia --limites" "docker" "o daemon dos contêineres não respondeu" \
    "confira o Docker da conta antes de repetir" "ops ler instancia saude" "dependencia=docker" "ato=ler"
  if [ -z "$alvo" ]; then
    linhas="$(sort <<<"$de_pe")"
  elif [[ "$alvo" != stack:* ]] && e_conteiner "$alvo"; then
    linhas="$alvo"
  else
    local slug="${alvo#stack:}"
    [ -n "$slug" ] || ajuda_recusar_uso ops ler --codigo argumento-ausente --onde "ops ler instancia" --recebido "stack:" --argumento "<stack>"
    if ! _stack_registrada "$slug"; then
      if [[ "$alvo" == stack:* ]]; then
        ops_recusar 1 "stack-inexistente" "ops ler instancia" "$alvo" "interface-de-verbo:ops#codigos-de-saida" \
          "Liste as stacks declaradas e informe um slug existente." "ops listar instancia" "stack=$slug"
      fi
      ops_recusar 1 "alvo-inexistente" "ops ler instancia" "$alvo" "interface-de-verbo:ops#codigos-de-saida" \
        "Confira a chave do alvo antes de repetir." "ops listar instancia" "alvo=$alvo"
    fi
    linhas="$(_conteineres_da_stack "$slug")"
  fi
  while read -r nome est saude; do
    [ -n "$nome" ] || continue
    if grep -Fxq -- "$nome" <<<"$de_pe"; then nomes+=("$nome"); fi
  done <<<"$linhas"
  py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops ler instancia --limites" "python" \
    "leitura de limites exige interpretador Python" "verifique o venv do harness ou PF_OPS_PYTHON" "ops ler --help"
  "$py" "$AQUI/_ops/limites_conteiner.py" "${saida[@]+"${saida[@]}"}" "${nomes[@]+"${nomes[@]}"}"
}

ops_ler_instancia() {
  ATO_ATUAL="ler"
  if [ $# -eq 0 ]; then estado; return $?; fi
  local arg
  for arg in "$@"; do
    if [ "$arg" = "--limites" ]; then
      case "$1" in
        saude|estado|imagens|ps|config|pecas|configuracao|configuracao:*|backup|backup:*|coleta|pf-coleta-*)
          ajuda_recusar_uso ops ler --recebido "$1 --limites" --regra "--limites vale para stack:<slug>, contêiner ou sem alvo" ;;
      esac
      _ops_ler_instancia_limites "$@"
      return $?
    fi
  done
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
      if [ "$_st_slug" = "porta" ]; then
        local py
        py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops ler instancia stack:porta" "python" \
          "leitura da stack porta exige interpretador Python" "verifique o venv do harness ou PF_OPS_PYTHON" "ops ler --help"
        "$py" "$AQUI/_ops/instancia_porta.py" "$@"
        return $?
      fi
      if [ "$_st_slug" = "coleta" ]; then _coleta_estado_cmd 1 "$@"; return $?; fi
      estado "stack:$_st_slug" "$@" ;;

    *) estado "$@" ;;
  esac
}
