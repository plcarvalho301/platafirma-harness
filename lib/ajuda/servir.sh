#!/usr/bin/env bash
# Ponte mínima para verbos em bash servirem ajuda e recusas de uso via `lib/ajuda/servir.py`.

_pf_ajuda_lib() {
  local dir_lib
  dir_lib="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  printf '%s\n' "$dir_lib"
}

_pf_ajuda_raiz() {
  if [ -n "${PF_HARNESS_DIR:-}" ]; then
    printf '%s\n' "$PF_HARNESS_DIR"
    return 0
  fi
  local dir_raiz
  dir_raiz="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  printf '%s\n' "$dir_raiz"
}

_pf_ajuda_python() {
  if [ -n "${PF_AJUDA_PYTHON:-}" ]; then
    if [ -x "$PF_AJUDA_PYTHON" ]; then
      printf '%s\n' "$PF_AJUDA_PYTHON"
      return 0
    fi
    printf 'ajuda: dependência ausente: interpretador Python não encontrado em %s\n' "$PF_AJUDA_PYTHON" >&2
    return 3
  fi
  local rel_raiz="${PLATAFIRMA_RELEASE:-/opt/platafirma/current}" cand
  for cand in "$rel_raiz/venv/harness/bin/python" "/opt/platafirma/current/venv/harness/bin/python" "/opt/platafirma/current/venv/porta/bin/python"; do
    if [ -x "$cand" ]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  if command -v python3 >/dev/null 2>&1; then
    command -v python3
    return 0
  fi
  printf 'ajuda: dependência ausente: interpretador Python da release (%s/venv/harness/bin/python)\n' "$rel_raiz" >&2
  return 3
}

_pf_ajuda_exec() {
  local py raiz dir_lib
  py="$(_pf_ajuda_python)" || exit $?
  raiz="$(_pf_ajuda_raiz)"
  dir_lib="$(_pf_ajuda_lib)"
  PF_HARNESS_DIR="$raiz" PYTHONPATH="$dir_lib:$raiz/lib${PYTHONPATH:+:$PYTHONPATH}" exec "$py" -m ajuda.servir "$@"
}

ajuda_atender_se_pedida() {
  local verbo="$1" arg
  shift
  if [ "$#" -eq 0 ]; then
    if [ "${PF_AJUDA_VAZIO_PEDE_AJUDA:-1}" = "1" ]; then
      _pf_ajuda_exec mostrar "$verbo" --
    fi
    return 0
  fi
  case "$1" in
    --help|--ajuda|-h|ajuda|help) _pf_ajuda_exec mostrar "$verbo" -- "$@" ;;
  esac
  for arg in "$@"; do
    [ "$arg" != "--" ] || break
    case "$arg" in
      --help|--ajuda|-h) _pf_ajuda_exec mostrar "$verbo" -- "$@" ;;
    esac
  done
  return 0
}

ajuda_recusar_ato() {
  _pf_ajuda_exec recusar-ato "$1" -- "${2:-}"
}

ajuda_recusar_flag() {
  _pf_ajuda_exec recusar-flag "$1" "$2" -- "$3"
}

ajuda_recusar_uso() {
  local verbo="$1" ato="$2"
  shift 2
  _pf_ajuda_exec recusar-uso "$verbo" "$ato" "$@"
}
