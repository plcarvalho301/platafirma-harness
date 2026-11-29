#!/usr/bin/env bash
# ler.sh — despachante de `ops ler <substrato> [args]` (story #4500).

ops_ato_ler() {
  if [ $# -eq 0 ]; then
    ajuda_recusar_uso ops ler --regra "ler exige substrato: arvore-da-release, instancia, telemetria, fichario ou execucao"
  fi
  local sub="$1"
  shift
  case "$sub" in
    -*)
      ajuda_recusar_flag ops ler "$sub"
      ;;
    execucao)
      local py
      py="$(_ops_python)" || ops_recusar 3 \
        "dependencia-sem-resposta" \
        "ops ler execucao" \
        "python" \
        "ler execucao exige interpretador Python da release" \
        "verifique o venv do harness ou PF_OPS_PYTHON" \
        "ops ler --help"
      (
        cd "$AQUI/.."
        PF_HARNESS_DIR="${PF_HARNESS_DIR:-$AQUI/..}" \
        PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
          "$py" -m despacho.borda ops ler execucao "$@"
      )
      ;;
    arvore-da-release|instancia|telemetria|fichario)
      local peca="$AQUI/_ops/ler-$sub.sh"
      if [ ! -r "$peca" ]; then
        ops_recusar 1 \
          "ato-nao-servido" \
          "ops ler $sub" \
          "$sub" \
          "substrato '$sub' ainda sem peça em bin/_ops/ler-$sub.sh" \
          "aguarde a task correspondente ou consulte a ajuda" \
          "ops ler --help"
      fi
      # shellcheck disable=SC1090
      . "$peca"
      local fn="ops_ler_${sub//-/_}"
      "$fn" "$@"
      ;;
    *)
      ajuda_recusar_uso ops ler --recebido "$sub" \
        --regra "substrato desconhecido em ops ler: $sub — valores válidos: arvore-da-release, instancia, telemetria, fichario, execucao"
      ;;
  esac
}
