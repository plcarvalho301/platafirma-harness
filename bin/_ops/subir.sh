#!/usr/bin/env bash
# subir.sh — ato `ops subir` (convergência de stack, units, agenda, ingress e dev, stories #4500, #4762 e #4882).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_ato_subir() {
  ATO_ATUAL="subir"
  local modo_dev=0 rev_dev="" manter_dev=0 esperar_saude=0 tem_prazo=0 prazo="" alvo="" apos_duplo_hifen=0
  local -a extras=()
  [ "${1:-}" = "instancia" ] && shift
  while [ $# -gt 0 ]; do
    if [ "$apos_duplo_hifen" -eq 1 ]; then extras+=("$1"); shift; continue; fi
    case "$1" in
      --) apos_duplo_hifen=1; shift ;;
      --desenvolvimento)
        modo_dev=1; shift
        if [ $# -gt 0 ] && [[ "$1" != -* ]]; then
          [ -z "$rev_dev" ] || ajuda_recusar_uso ops subir --recebido="$1" --regra "ops subir --desenvolvimento aceita uma revisão só"
          rev_dev="$1"; shift
        fi ;;
      --desenvolvimento=*)
        modo_dev=1
        local val="${1#--desenvolvimento=}"
        [ -n "$val" ] || ajuda_recusar_uso ops subir --recebido="$1" --regra "ops subir --desenvolvimento exige <revisão>"
        [ -z "$rev_dev" ] || ajuda_recusar_uso ops subir --recebido="$val" --regra "ops subir --desenvolvimento aceita uma revisão só"
        rev_dev="$val"; shift ;;
      --manter) manter_dev=1; shift ;;
      --esperar-saude) esperar_saude=1; shift ;;
      --prazo)
        tem_prazo=1; shift
        if [ $# -eq 0 ] || [[ "$1" == -* ]]; then
          ajuda_recusar_uso ops subir --recebido="--prazo" --regra "--prazo exige inteiro maior ou igual a 1"
        fi
        prazo="$1"; shift ;;
      --prazo=*)
        tem_prazo=1
        prazo="${1#--prazo=}"; shift ;;
      -*)
        if [ -z "$alvo" ] || [ "$modo_dev" -eq 1 ]; then ajuda_recusar_flag ops subir "$1"; fi
        extras+=("$1"); shift ;;
      *)
        if [ -z "$alvo" ]; then alvo="$1"
        elif [ "$modo_dev" -eq 1 ] && [ -z "$rev_dev" ]; then rev_dev="$1"
        else extras+=("$1"); fi
        shift ;;
    esac
  done
  [ -n "$alvo" ] || ajuda_recusar_uso ops subir --regra "subir exige instancia stack:<slug>, units, agenda ou ingress"
  [[ "$alvo" == stack:* ]] && alvo="${alvo#stack:}"

  if [ "$tem_prazo" -eq 1 ]; then
    [ "$esperar_saude" -eq 1 ] || ajuda_recusar_uso ops subir --recebido="--prazo" --regra "--prazo só vale com --esperar-saude"
    if ! [[ "$prazo" =~ ^[0-9]+$ ]] || [ "$prazo" -lt 1 ]; then
      ajuda_recusar_uso ops subir --recebido="$prazo" --regra "--prazo exige inteiro maior ou igual a 1"
    fi
  fi

  case "$alvo" in
    units|agenda|ingress)
      if [ "$modo_dev" -eq 1 ] || [ "$manter_dev" -eq 1 ] || [ "$esperar_saude" -eq 1 ] || [ "$tem_prazo" -eq 1 ]; then
        ajuda_recusar_uso ops subir --recebido="$alvo" --regra "ops subir instancia $alvo não aceita --desenvolvimento, --manter, --esperar-saude nem --prazo"
      fi
      case "$alvo" in
        units) cmd_units aplicar "${extras[@]+"${extras[@]}"}" ;;
        agenda) cmd_agenda aplicar "${extras[@]+"${extras[@]}"}" ;;
        ingress) ingress "${extras[@]+"${extras[@]}"}" ;;
      esac
      return $? ;;
  esac

  if [ "$modo_dev" -eq 1 ]; then
    if [ "$esperar_saude" -eq 1 ] || [ "$tem_prazo" -eq 1 ]; then
      ajuda_recusar_uso ops subir --recebido="--desenvolvimento" --regra "ops subir --desenvolvimento não aceita --esperar-saude nem --prazo"
    fi
    [ -n "$rev_dev" ] || ajuda_recusar_uso ops subir --recebido=--desenvolvimento --regra "ops subir --desenvolvimento exige <revisão>"
    [ "${#extras[@]}" -eq 0 ] || ajuda_recusar_uso ops subir --recebido="${extras[*]}" --regra "ops subir --desenvolvimento não aceita argumentos extras"
    local -a manter_args=()
    [ "$manter_dev" -eq 1 ] && manter_args=(--manter)
    cmd_stack_subir_dev "$alvo" "$rev_dev" "${manter_args[@]+"${manter_args[@]}"}"
    return $?
  fi
  [ "$manter_dev" -eq 0 ] || ajuda_recusar_uso ops subir --recebido=--manter --regra "--manter só vale com --desenvolvimento"

  if [ "$esperar_saude" -eq 1 ]; then
    exigir_sujeito "ops subir" || return $?
    exigir_stack_ajudante || return $?
    local prazo_efetivo="${prazo:-180}"
    local passo_s="${PF_STACK_ESPERA_PASSO_S:-2}"
    (
      inicio="$(date +%s)"
      fim=$(( inicio + prazo_efetivo ))
      if ! stack_travar "$alvo" "$prazo_efetivo"; then
        printf 'ops: erro: trava da stack '\''%s'\'' ocupada por %ss — outra operação em curso\n' "$alvo" "$prazo_efetivo" >&2
        exit 3
      fi
      stack_marcar_acordado "$alvo"
      if [ "${#extras[@]}" -eq 0 ] && stack_todos_saudaveis "$alvo"; then
        printf 'stack:     %s pronta (todas as réplicas saudáveis)\n' "$alvo"
        exit 0
      fi
      if ! cmd_stack up "$alvo" -d "${extras[@]+"${extras[@]}"}"; then
        printf 'ops: erro: falha ao subir stack '\''%s'\''\n' "$alvo" >&2
        exit 3
      fi
      until stack_todos_saudaveis "$alvo"; do
        agora="$(date +%s)"
        if [ "$agora" -ge "$fim" ]; then
          if [ "$alvo" = "conversor" ]; then
            printf 'ops: erro: conversor-nao-saudavel: stack '\''%s'\'' não ficou saudável em %ss\n' "$alvo" "$prazo_efetivo" >&2
          else
            printf 'ops: erro: stack '\''%s'\'' não ficou saudável em %ss\n' "$alvo" "$prazo_efetivo" >&2
          fi
          exit 3
        fi
        restante=$(( fim - agora ))
        if [ "$restante" -lt "$passo_s" ]; then
          sleep "$restante"
        else
          sleep "$passo_s"
        fi
      done
      stack_marcar_acordado "$alvo"
      printf 'stack:     %s pronta (todas as réplicas saudáveis)\n' "$alvo"
      exit 0
    )
    return $?
  fi

  cmd_stack up "$alvo" "${extras[@]+"${extras[@]}"}"
}
