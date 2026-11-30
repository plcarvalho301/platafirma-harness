#!/usr/bin/env bash
# promover.sh — ato `ops promover` e ganchos internos `_medir-suite` / `_medir-imagem` (story #4500).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_release_lib.sh"

# Chave do pipeline da promoção (story #4506, Políticas 0004 e 0007):
# arquivo de estado no diretório de pontos do host, ausente por padrão, que a conta do agente
# cria e apaga. PF_PIPELINE_PROMOCAO=0 força desligado mesmo com o arquivo presente.
_promover_arquivo_chave_pipeline() {
  printf '%s' "${PF_PIPELINE_PROMOCAO_ARQUIVO:-$PONTOS/pipeline-promocao.ativo}"
}

_promover_flag_exclui_pipeline() {
  local arg
  for arg in "$@"; do
    case "$arg" in
      --etapa|--etapa=*|--reconstruir) return 0 ;;
    esac
  done
  return 1
}

_promover_pipeline_ativo() {
  [ "${PF_PIPELINE_PROMOCAO:-}" != "0" ] || return 1
  [ "${PF_PROMOCAO_NO_PIPELINE:-0}" != "1" ] || return 1
  ! _promover_flag_exclui_pipeline "$@" || return 1
  [ -f "$(_promover_arquivo_chave_pipeline)" ]
}

_promover_despachar_pipeline() {
  local stack_param="" sha_param="" como_json=0 repo_res=""
  if [ "${1:-}" = "arvore-da-release" ]; then
    shift
  fi
  while [ $# -gt 0 ]; do
    case "$1" in
      --json) como_json=1; shift ;;
      --confirmar-lotes|--aceitar-suite-indisponivel|--manter) shift ;;
      -*) ajuda_recusar_flag ops promover "$1" ;;
      *)
        if [ -z "$stack_param" ]; then
          if [[ "$1" == release:* ]]; then
            local resto="${1#release:}"
            if [[ "$resto" == *:* ]]; then
              stack_param="${resto%%:*}"
              sha_param="${resto#*:}"
            else
              stack_param="$resto"
            fi
          else
            stack_param="$1"
          fi
        elif [ -z "$sha_param" ]; then
          sha_param="$1"
        else
          printf 'ops: erro: argumento extra: %s\n' "$1" >&2; uso_texto; exit 2
        fi
        shift ;;
    esac
  done
  [ -n "$stack_param" ] || { printf 'ops: erro: alvo obrigatório para promover\n' >&2; uso_texto; exit 2; }
  if [ -z "$sha_param" ]; then
    local resolvido
    resolvido="$(ops_resolver_alvo_release "release:${stack_param}")"
    repo_res="${resolvido%%|*}"
    garantir_espelho "$repo_res" 0 || exit $?
    sha_param="$(resolver_rev "$repo_res" "")" || exit 1
  fi
  local sha7="${sha_param:0:7}" pedido_base pedido
  pedido_base="${PF_PROMOCAO_PEDIDO:-promocao-${stack_param}-${sha7}}"
  pedido="$(printf '%s' "$pedido_base" | tr -c 'A-Za-z0-9._:-' '-')"
  # shellcheck disable=SC1091
  . "$AQUI/_ops/despachar.sh"
  local -a desp_args=(pipeline promocao --param "stack=${stack_param}" --param "sha=${sha_param}" --pedido "$pedido")
  [ "$como_json" -eq 0 ] || desp_args+=(--json)
  ops_ato_despachar "${desp_args[@]}"
}

ops_ato_promover() {
  ATO_ATUAL="promover"
  if _promover_pipeline_ativo "$@"; then
    _promover_despachar_pipeline "$@"
    return $?
  fi
  entrar_na_fila_de_promocao promover "$@"
  cmd_promover "$@"
}

ops_interno_promover() {
  local sub="$1"
  shift
  case "$sub" in
    _medir-suite)
      [ $# -eq 2 ] || [ $# -eq 3 ] || { printf 'ops: _medir-suite <repo> <sha> [<base>]\n' >&2; exit 2; }
      GATE_MARCA=""; local rc_m=0
      PF_GATE_SINCRONO=1 gate_suite_verdes "$1" "$2" "${3:-}" || rc_m=$?
      gravar_ultimo_gate "$1" "$2"
      if [ "$rc_m" -eq 5 ] && [ -n "$GATE_MARCA" ]; then
        printf '%s\n' "$GATE_SUITE_DETALHE" > "$GATE_MARCA" 2>/dev/null || true
      fi
      printf 'suite: %s %s\n' "$GATE_SUITE_STATUS" "$GATE_SUITE_DETALHE"
      exit "$rc_m"
      ;;
    _medir-imagem)
      [ $# -eq 3 ] || { printf 'ops: _medir-imagem <repo> <sha> <stack>\n' >&2; exit 2; }
      local rc_i=0 ajud_i
      ajud_i="$(achar_deploy)"
      [ -n "$ajud_i" ] || { printf 'ops: dependência ausente: ajudante bin/_release/stack\n' >&2; rc_i=3; }
      [ "$rc_i" -ne 0 ] || "$ajud_i" testar "$3" "$2" || rc_i=$?
      mkdir -p "$(dirname "$(imagem_marca "$1" "$2" "$3")")" 2>/dev/null || true
      printf '%s\n' "$rc_i" > "$(imagem_marca "$1" "$2" "$3")" 2>/dev/null || true
      exit "$rc_i"
      ;;
    *)
      ajuda_recusar_ato ops "$sub"
      ;;
  esac
}
