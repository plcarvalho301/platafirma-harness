#!/usr/bin/env bash
# listar-instancia.sh — listagem de instâncias, imagens, telas, peças, modelos, backups e bancos em `ops listar instancia` (stories #4500, #4556 e #4762).

VERBO_ATUAL="ops"
# shellcheck disable=SC1091
. "$AQUI/_ops/_infra_lib.sh"

ops_listar_instancia() {
  ATO_ATUAL="listar"
  if [ $# -eq 0 ]; then
    estado
    return $?
  fi
  local sub="$1"
  case "$sub" in
    --json) estado "$@" ;;
    -*) ajuda_recusar_flag ops listar "$sub" ;;
    estado) shift; estado "$@" ;;
    saude) shift; saude "$@" ;;
    telas)
      shift
      local impl="$AQUI/_release/telas/telas.py"
      [ -f "$impl" ] || ops_recusar 3 \
        "dependencia-sem-resposta" \
        "ops listar instancia telas" \
        "$impl" \
        "implementação de telas ausente em bin/_release/telas/telas.py" \
        "verifique a release do harness" \
        "ops listar --help"
      local py
      py="$(_ops_python)" || ops_recusar 3 \
        "dependencia-sem-resposta" \
        "ops listar instancia telas" \
        "python" \
        "listagem de telas exige interpretador Python" \
        "verifique o venv do harness ou PF_OPS_PYTHON" \
        "ops listar --help"
      local acervo_bin=""
      [ -x "$AQUI/acervo" ] && acervo_bin="$AQUI/acervo"
      PF_PROD_RAIZ="${PF_PROD_RAIZ:-$PF_RELEASE_RAIZ}" PF_ACERVO_BIN="${PF_ACERVO_BIN:-$acervo_bin}" exec "$py" "$impl" "$@"
      ;;
    imagens)
      shift
      [ -x "$IMAGENS_AJUDANTE" ] || ops_recusar 3 \
        "dependencia-sem-resposta" \
        "ops listar instancia" \
        "$IMAGENS_AJUDANTE" \
        "ajudante bin/_infra/imagens ausente" \
        "verifique a release do harness" \
        "ops listar --help"
      exec "$IMAGENS_AJUDANTE" listar "$@"
      ;;
    modelos)
      shift
      cache_modelos "$@"
      ;;
    backups)
      shift
      local reg="${INFRA_BACKUPS:-$AQUI/../registro/backups.json}"
      [ -r "$reg" ] || ops_recusar 3 \
        "dependencia-sem-resposta" \
        "ops listar instancia backups" \
        "$reg" \
        "registro de backups ausente ou ilegível" \
        "verifique a release do harness" \
        "ops listar --help"
      local py
      py="$(_ops_python)" || ops_recusar 3 \
        "dependencia-sem-resposta" \
        "ops listar instancia backups" \
        "python" \
        "listagem de backups exige interpretador Python" \
        "verifique o venv do harness ou PF_OPS_PYTHON" \
        "ops listar --help"
      INFRA_BACKUPS_REG="$reg" exec "$py" "$AQUI/_infra/backup.py" "$@"
      ;;
    bancos)
      shift
      local mig="$AQUI/_release/migrar"
      [ -x "$mig" ] || ops_recusar 3 \
        "dependencia-sem-resposta" \
        "ops listar instancia bancos" \
        "$mig" \
        "ajudante bin/_release/migrar ausente" \
        "verifique a release do harness" \
        "ops listar --help"
      exec "$mig" bancos "$@"
      ;;
    ps|config) shift; cmd_stack "$sub" "$@" ;;
    pecas) shift; exec python3 "$AQUI/_infra/rodar-peca.py" pecas "$@" ;;
    stack:*)
      local slug="${sub#stack:}"
      shift
      estado "$slug" "$@"
      ;;
    *)
      estado "$@"
      ;;
  esac
}
