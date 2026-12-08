#!/usr/bin/env bash
# derrubar.sh — ato `ops derrubar` (parada de stack e implantação de desenvolvimento, stories #4500, #4504 e #4882).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_ato_derrubar() {
  ATO_ATUAL="derrubar"
  local modo_dev=0 preservar_rede=0 se_ocioso=0 alvo="" apos_duplo_hifen=0
  local -a extras=()
  if [ "${1:-}" = "instancia" ]; then
    shift
  fi
  while [ $# -gt 0 ]; do
    if [ "$apos_duplo_hifen" -eq 1 ]; then extras+=("$1"); shift; continue; fi
    case "$1" in
      --)
        apos_duplo_hifen=1
        shift
        ;;
      --desenvolvimento)
        modo_dev=1
        shift
        ;;
      --preservar-rede)
        preservar_rede=1
        shift
        ;;
      --se-ocioso)
        se_ocioso=1
        preservar_rede=1
        shift
        ;;
      -*)
        if [ -z "$alvo" ]; then
          ajuda_recusar_flag ops derrubar "$1"
        fi
        extras+=("$1")
        shift
        ;;
      *)
        if [ -z "$alvo" ]; then
          alvo="$1"
        else
          extras+=("$1")
        fi
        shift
        ;;
    esac
  done
  if [ -z "$alvo" ]; then
    ajuda_recusar_uso ops derrubar --regra "derrubar exige instancia stack:<slug> ou <stack>"
  fi
  if [[ "$alvo" == stack:* ]]; then
    alvo="${alvo#stack:}"
  fi
  if [ "$modo_dev" -eq 1 ]; then
    if [ "$preservar_rede" -eq 1 ] || [ "$se_ocioso" -eq 1 ]; then
      ajuda_recusar_uso ops derrubar --recebido "--desenvolvimento" --regra "ops derrubar --desenvolvimento não aceita --preservar-rede nem --se-ocioso"
    fi
    if [ "${#extras[@]}" -gt 0 ]; then
      ajuda_recusar_uso ops derrubar --recebido "${extras[*]}" --regra "ops derrubar --desenvolvimento não aceita argumentos extras"
    fi
    cmd_stack_derrubar_dev "$alvo"
    return $?
  fi
  if [ "$preservar_rede" -eq 1 ]; then
    exigir_sujeito "ops derrubar" || return $?
    exigir_stack_ajudante || return $?
    (
      if [ "$se_ocioso" -eq 1 ]; then
        if ! stack_travar "$alvo" 0; then
          printf 'stack:     %s preservada (trava ocupada por outra operação)\n' "$alvo"
          exit 0
        fi
      else
        if ! stack_travar "$alvo" 30; then
          printf 'ops: erro: trava da stack '\''%s'\'' ocupada por 30s — outra operação em curso\n' "$alvo" >&2
          exit 3
        fi
      fi
      vivos=()
      while read -r nome est _saude; do
        [ -n "$nome" ] || continue
        [ "$est" = "running" ] && vivos+=("$nome")
      done < <(stack_conteineres "$alvo")
      if [ "${#vivos[@]}" -eq 0 ]; then
        printf 'stack:     %s já parada (rede preservada)\n' "$alvo"
        exit 0
      fi
      if [ "$se_ocioso" -eq 1 ]; then
        for c in "${vivos[@]}"; do
          if ! stack_replica_livre "$c"; then
            printf 'stack:     %s preservada (réplica %s ocupada ou sem resposta em /saude)\n' "$alvo" "$c"
            exit 0
          fi
        done
      fi
      if ! cmd_stack stop "$alvo" "${extras[@]+"${extras[@]}"}"; then
        printf 'ops: erro: falha ao parar stack '\''%s'\'' preservando rede\n' "$alvo" >&2
        exit 3
      fi
      exit 0
    )
    return $?
  fi
  cmd_stack down "$alvo" "${extras[@]+"${extras[@]}"}"
}
