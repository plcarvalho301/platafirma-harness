#!/usr/bin/env bash
# despachar.sh — ato `ops despachar` para pipelines compilados, rotinas e pipelines operacionais locais (stories #4500 e #4762).

_ops_slug_operacional_local() {
  case "$1" in
    backup|restaurar-backup|copiar-lousas|dependencias-coleta|compilar-projecoes|reverter-projecoes|diagrama|despejo-caderno|carga-baldes-legados|posto-gerador|rodador-de-bateria) return 0 ;;
    *) return 1 ;;
  esac
}

ops_ato_despachar() {
  local py
  py="$(_ops_python)" || ops_recusar 3 \
    "dependencia-sem-resposta" \
    "ops despachar" \
    "python" \
    "o ato despachar exige interpretador Python da release" \
    "verifique o venv do harness ou PF_OPS_PYTHON" \
    "ops despachar --help"

  if [ $# -ge 1 ]; then
    local prim="$1"
    # «automacao» é o nome antigo, no ExecStart dos temporizadores já instalados: sai quando os temporizadores forem gerados de novo
    if [ "$prim" = "rotina" ] || [[ "$prim" == rotina:* ]] || [ "$prim" = "automacao" ] || [[ "$prim" == automacao:* ]]; then
      local slug=""
      shift
      if [[ "$prim" != *:* ]]; then
        [ $# -ge 1 ] || ajuda_recusar_uso ops despachar --regra "ops despachar rotina exige <slug>"
        slug="$1"
        shift
      else
        slug="${prim#*:}"
      fi
      [ -n "$slug" ] || ajuda_recusar_uso ops despachar --recebido "rotina:" --regra "ops despachar rotina:<slug> exige um slug não vazio"
      PYTHONPATH="$AQUI:$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" exec "$py" -m _ops.rotina_cli rodar "$slug" "$@"
    fi

    local cand=""
    local -a resto_op=()
    if [ "$prim" = "pipeline" ] && [ $# -ge 2 ]; then
      cand="$2"
      resto_op=("${@:3}")
    elif [[ "$prim" == pipeline:* ]]; then
      cand="${prim#pipeline:}"
      resto_op=("${@:2}")
    elif _ops_slug_operacional_local "$prim"; then
      cand="$prim"
      resto_op=("${@:2}")
    fi

    if [ -n "$cand" ] && _ops_slug_operacional_local "$cand"; then
      local proj_pipes="${PF_PROJECOES_DIR:-${PF_RELEASE_RAIZ:-/opt/platafirma}/projecoes}/current/pipelines"
      if [ ! -f "$proj_pipes/$cand.yaml" ]; then
        PYTHONPATH="$AQUI:$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
          exec "$py" -m _ops.despachar_operacao "$cand" "${resto_op[@]}"
      fi
    fi
  fi

  (
    cd "$AQUI/.." || exit 3
    PF_HARNESS_DIR="${PF_HARNESS_DIR:-$AQUI/..}" \
    PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
      "$py" -m despacho.borda ops despachar "$@"
  )
}
