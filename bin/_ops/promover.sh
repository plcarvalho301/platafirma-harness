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
  # --reversao (dt-2058) vai pelo caminho direto: o pipeline não carrega a flag, e a troca
  # dele recusaria a revisão ancestral que a flag existe para deixar passar.
  for arg in "$@"; do
    case "$arg" in
      --etapa|--etapa=*|--reconstruir|--reversao) return 0 ;;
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
      --aceitar-suite-indisponivel|--manter) shift ;;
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
          ops_recusar 2 "argumento-excedente" "ops promover" "$1" "" "" "" "excedente=$1"
        fi
        shift ;;
    esac
  done
  [ -n "$stack_param" ] || recusar_promocao "alvo-ausente" "" \
    "Falta o alvo. Informe release:<stack>:<sha> ou o repositório seguido da revisão."
  if [ -z "$sha_param" ]; then
    local resolvido
    resolvido="$(ops_resolver_alvo_release "release:${stack_param}")"
    repo_res="${resolvido%%|*}"
    local rc_esp=0
    garantir_espelho "$repo_res" 0 || rc_esp=$?
    [ "$rc_esp" -ne 2 ] || recusar_promocao "alvo-desconhecido" "$stack_param" \
      "$stack_param não é stack nem repositório da casa. Confira o nome na lista do que está no ar."
    [ "$rc_esp" -eq 0 ] || exit "$rc_esp"
    sha_param="$(resolver_rev "$repo_res" "")" || recusar_promocao "revisao-nao-encontrada" "origin/main" \
      "Não achei a main de $repo_res. Repita informando a revisão." 1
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

_promover_eh_familia_conhecida() {
  local cand="$1"
  [ -n "$cand" ] || return 1
  if [ -r "$FAMILIAS" ] && jq -e --arg f "$cand" '(.familias // .) | has($f)' "$FAMILIAS" >/dev/null 2>&1; then
    return 0
  fi
  [ -d "$PROD_RAIZ/$cand" ] && [ "$cand" != "current" ] && [ "$cand" != "venv" ] && [ "$cand" != "terceiros" ] && [ "$cand" != "projecoes" ] && [ "$cand" != "release" ]
}

_promover_eh_multi_alvo() {
  [ "${PF_PROMOVER_LOTE_FILHO:-0}" != "1" ] || return 1
  local -a pos=()
  local pular_val=0 arg
  for arg in "$@"; do
    if [ "$pular_val" -eq 1 ]; then
      pular_val=0
      continue
    fi
    case "$arg" in
      --etapa|--fase) return 1 ;;
      --etapa=*|--fase=*|--sem-expurgo|--sem-reiniciar-porta) return 1 ;;
      arvore-da-release)
        [ "${#pos[@]}" -eq 0 ] && continue
        pos+=("$arg")
        ;;
      -*) continue ;;
      *) pos+=("$arg") ;;
    esac
  done
  [ "${#pos[@]}" -ge 2 ] || return 1
  if [ "${#pos[@]}" -eq 2 ]; then
    local p1="${pos[0]}" p2="${pos[1]}"
    if [[ "$p1" != *@* ]] && [[ "$p1" != release:* ]] \
      && [[ "$p2" != *@* ]] && [[ "$p2" != release:* ]] \
      && ! _promover_eh_familia_conhecida "$p2"; then
      if [[ "$p2" =~ ^[0-9a-fA-F]{7,40}$ ]] \
        || [[ "$p2" =~ ^(main|HEAD|origin/.+|v[0-9][0-9A-Za-z._-]*)$ ]]; then
        return 1
      fi
    fi
  fi
  return 0
}

_promover_pede_json() {
  [ "${PF_PROMOVER_LOTE_FILHO:-0}" != "1" ] || return 1
  local arg tem_json=0
  for arg in "$@"; do
    case "$arg" in
      --etapa|--etapa=*|--fase|--fase=*|--sem-expurgo|--sem-reiniciar-porta) return 1 ;;
      --json) tem_json=1 ;;
    esac
  done
  [ "$tem_json" -eq 1 ]
}

_promover_rodar_orquestrador_lote() {
  local py pip_ativo=0
  py="$(_ops_python)" || ops_recusar 3 \
    "dependencia-sem-resposta" \
    "ops promover" \
    "python" \
    "a promoção estruturada exige interpretador Python da release" \
    "verifique o venv do harness ou PF_OPS_PYTHON" \
    "ops promover --help"
  _promover_pipeline_ativo "$@" && pip_ativo=1
  PF_HARNESS_DIR="${PF_HARNESS_DIR:-$AQUI/..}" \
  PF_RELEASE_RAIZ="$PROD_RAIZ" \
  PLATAFIRMA_INSTANCIA="$PLATAFIRMA_INSTANCIA" \
  PF_PROJECOES_DIR="$PROJECOES_DIR" \
  PLATAFIRMA_FAMILIAS="$FAMILIAS" \
  PF_PROMOVER_PIPELINE_ATIVO="$pip_ativo" \
  PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
    "$py" -m ops_promover_lote "$@"
}

ops_ato_promover() {
  ATO_ATUAL="promover"
  # A reserva dos programas já pode esperar a limpeza de outra promoção, e essa espera conta como fila.
  tempo_ligar "fila"
  reservar_programas_da_promocao
  if _promover_eh_multi_alvo "$@"; then
    _promover_rodar_orquestrador_lote "$@"
    return $?
  fi
  if _promover_pipeline_ativo "$@"; then
    _promover_despachar_pipeline "$@"
    return $?
  fi
  if _promover_pede_json "$@"; then
    _promover_rodar_orquestrador_lote "$@"
    return $?
  fi
  entrar_na_fila_de_promocao promover "$@"
  cmd_promover "$@"
}

