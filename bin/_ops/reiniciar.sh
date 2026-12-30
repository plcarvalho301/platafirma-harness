#!/usr/bin/env bash
# reiniciar.sh — ato `ops reiniciar` (reinício de serviço/unit, vindo de `infra restart`, story #4500).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_ato_reiniciar() {
  ATO_ATUAL="reiniciar"
  if [ "${1:-}" = "instancia" ]; then
    shift
  fi
  if [ $# -eq 0 ]; then
    ajuda_recusar_uso ops reiniciar --regra "reiniciar exige alvo explícito — não reinicia tudo"
  fi
  if [[ "$1" == -* ]]; then
    ajuda_recusar_flag ops reiniciar "$1"
  fi
  if [ "$1" = "coleta" ]; then
    shift
    _coleta_reiniciar_cmd 1 "$@"
    return $?
  fi
  if _e_unidade_coleta "$1"; then
    _coleta_reiniciar_cmd 0 "$@"
    return $?
  fi
  local alvo="$1"
  shift
  if [[ "$alvo" == stack:* ]]; then
    local _st_slug="${alvo#stack:}"
    if [ -z "$_st_slug" ]; then
      ajuda_recusar_uso ops reiniciar --codigo argumento-ausente --onde "ops reiniciar instancia" --recebido "stack:" --argumento "<stack>"
    fi
    if ! _stack_registrada "$_st_slug"; then
      ops_recusar 1 "stack-inexistente" "ops reiniciar instancia" "stack:$_st_slug" \
        "interface-de-verbo:ops#codigos-de-saida" \
        "Liste as stacks declaradas e informe um slug existente." \
        "ops listar instancia" "stack=$_st_slug"
    fi
    local _st_linhas
    _st_linhas="$(_conteineres_da_stack "$_st_slug")"
    alvo="$_st_slug"
    if [ $# -ge 1 ] && [[ "$1" != -* ]]; then
      alvo="$1"
      shift
      _st_linhas="$(_conteineres_do_servico "$_st_linhas" "$alvo")"
    fi
    if [ -n "$_st_linhas" ]; then
      _reiniciar_conteineres_da_stack "$_st_slug" "$_st_linhas" "$@"
      return $?
    fi
    # Sem contêiner que case, o alvo é unit do host, como em stack:porta.
  fi
  restart "$alvo" "$@"
}
