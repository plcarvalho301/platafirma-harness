#!/usr/bin/env bash
# listar.sh — despachante de `ops listar <substrato> [args]` (story #4500).

ops_ato_listar() {
  if [ $# -eq 0 ]; then
    ajuda_recusar_uso ops listar --regra "listar exige substrato: arvore-da-release, instancia, telemetria ou fichario"
  fi
  local sub="$1"
  shift
  case "$sub" in
    -*)
      ajuda_recusar_flag ops listar "$sub"
      ;;
    arvore-da-release|instancia|telemetria|fichario)
      local peca="$AQUI/_ops/listar-$sub.sh"
      if [ ! -r "$peca" ]; then
        ops_recusar 3 \
          "ato-nao-servido" \
          "ops listar $sub" \
          "$sub" \
          "substrato '$sub' ainda sem peça em bin/_ops/listar-$sub.sh" \
          "aguarde a task correspondente ou consulte a ajuda" \
          "ops listar --help"
      fi
      # shellcheck disable=SC1090
      . "$peca"
      local fn="ops_listar_${sub//-/_}"
      "$fn" "$@"
      ;;
    *)
      ajuda_recusar_uso ops listar --recebido "$sub" \
        --regra "substrato desconhecido em ops listar: $sub — valores válidos: arvore-da-release, instancia, telemetria, fichario"
      ;;
  esac
}
