#!/usr/bin/env bash
# migrar.sh — ato `ops migrar` (stories #4500, #4736 e #4746).

_ops_migrar_resolver_release() {
  local bruto="$1" resto="${1#release:}" resolvido fam sha
  [ -n "$resto" ] || ops_recusar 2 "alvo-invalido" "ops migrar" "$bruto" \
    "alvo release:<stack>[:<sha>] sem stack ou família" "informe release:<stack> ou release:<stack>:<sha>" "ops migrar --help"
  resolvido="$(ops_resolver_alvo_release "$bruto")"
  fam="${resolvido%%|*}"; sha="${resolvido#*|}"
  if [ -z "$fam" ] || [[ "$fam" == */* ]] || [[ "$fam" == *..* ]] || [[ "$fam" == *:* ]]; then
    ops_recusar 2 "alvo-invalido" "ops migrar" "$bruto" \
      "família inválida no alvo '$bruto'" "informe release:<stack>[:<sha>] sem barras nem '..'" "ops migrar --help"
  fi
  if [ -n "$sha" ] && { [[ "$sha" == */* ]] || [[ "$sha" == *..* ]] || [[ "$sha" == *:* ]]; }; then
    ops_recusar 2 "alvo-invalido" "ops migrar" "$bruto" \
      "revisão inválida no alvo '$bruto'" "informe release:<stack> ou release:<stack>:<sha> válido" "ops migrar --help"
  fi
  export PF_MIGRAR_RELEASE="$bruto" PF_MIGRAR_FAMILIA="$fam" PF_MIGRAR_SHA="$sha"
}

_ops_migrar_extrair_release() {
  _MIGRAR_REST=()
  local arg
  for arg in "$@"; do
    if [[ "$arg" == release:* ]]; then
      _ops_migrar_resolver_release "$arg"
    else
      _MIGRAR_REST+=("$arg")
    fi
  done
}

ops_ato_migrar() {
  local impl="$AQUI/_release/migrar"
  if [ ! -f "$impl" ]; then
    ops_recusar 3 "dependencia-sem-resposta" "ops migrar" "$impl" \
      "implementação de migrar não encontrada em $impl" "verifique a integridade da árvore do harness" \
      "ops migrar --help" "dependencia=$impl"
  fi

  export VERBO_ATUAL="${VERBO_ATUAL:-ops}" ATO_ATUAL="migrar" PF_VERBO_NOME="ops migrar"

  if [ $# -ge 1 ] && [ "$1" = "senha" ]; then
    ops_recusar 2 "ato-sem-sucessor" "ops migrar senha" "ops migrar senha" \
      "verbo:ops: rotação de senha não pertence a ops migrar; use o verbo seg." \
      "use o destino canônico em seg segredo rotacionar <stack>/<nome> --postgres <banco> <papel>" \
      "seg segredo rotacionar <stack>/<nome> --postgres <banco> <papel>"
  fi

  if [ $# -ge 1 ] && [[ "$1" == banco:* ]]; then
    local banco="${1#banco:}" sub="aplicar" sql_buf=""
    shift
    [ -n "$banco" ] || ops_recusar 2 "uso-invalido" "ops migrar" "banco:" \
      "slug do banco ausente em banco:<slug>" "informe o slug de um banco declarado (ex: ops migrar banco:casa)" "ops listar instancia bancos"
    if [ $# -ge 1 ] && [ "$1" = "senha" ]; then
      ops_recusar 2 "ato-sem-sucessor" "ops migrar senha" "ops migrar senha" \
        "verbo:ops: rotação de senha não pertence a ops migrar; use o verbo seg." \
        "use o destino canônico em seg segredo rotacionar <stack>/<nome> --postgres $banco <papel>" \
        "seg segredo rotacionar <stack>/<nome> --postgres $banco <papel>"
    fi
    if [ $# -ge 1 ]; then
      case "$1" in
        aplicar|marcar-base|estado|ensaiar|subir-major) sub="$1"; shift ;;
      esac
    fi
    _ops_migrar_extrair_release "$@"
    if [ "$sub" = "aplicar" ]; then
      if [ ! -t 0 ]; then
        sql_buf="$(cat)"
        if [ -n "${sql_buf//[[:space:]]/}" ]; then
          ops_recusar 2 "uso-invalido" "ops migrar" "banco:$banco" \
            "a forma banco:<slug> opera exclusivamente sobre a pasta da release e não aceita SQL em stdin" \
            "remova o SQL de stdin ao chamar ops migrar banco:<slug>" "ops migrar --help"
        fi
      fi
      export PF_MIGRAR_MODO="pasta"
    fi
    exec "${BASH:-/bin/bash}" "$impl" "$sub" "$banco" "${_MIGRAR_REST[@]}" </dev/null
  fi

  if [ $# -ge 1 ]; then
    case "$1" in
      aplicar|marcar-base|estado|ensaiar|subir-major)
        local sub="$1"; shift
        _ops_migrar_extrair_release "$@"
        exec "${BASH:-/bin/bash}" "$impl" "$sub" "${_MIGRAR_REST[@]}"
        ;;
    esac
  fi

  exec "${BASH:-/bin/bash}" "$impl" "$@"
}
