# raizes.sh — as duas raizes de producao e a bancada declarada.
#
# Producao mora em duas raizes e so nelas: a release (codigo imutavel) e a instancia
# (segredos, dados, estado, logs). Todo caminho de producao deriva delas. A bancada
# (onde se escreve codigo) nunca e lida por producao; so os verbos de bancada chamam
# pf_bancada, que falha alto quando a conta nao declarou onde ela fica.
#
# Uso: . "$(dirname "$(readlink -f "$0")")/../lib/raizes.sh"
# As variaveis de ambiente existem para teste apontar tudo para um diretorio temporario.

PF_RELEASE_RAIZ="${PF_RELEASE_RAIZ:-/opt/platafirma}"
PLATAFIRMA_RELEASE="${PLATAFIRMA_RELEASE:-$PF_RELEASE_RAIZ/current}"
PLATAFIRMA_INSTANCIA="${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}"
PLATAFIRMA_ARQUIVO_BANCADA="${PLATAFIRMA_ARQUIVO_BANCADA:-$HOME/.config/platafirma/bancada}"

# Recusa (saida 4) bancada que cai dentro da release (/opt, PF_RELEASE_RAIZ) ou
# da instancia (/srv, PLATAFIRMA_INSTANCIA), conferindo caminho lexical e canonico.
pf_bancada_validar() {
  local b="${1%/}" b_real="" proibida p_real
  [ -n "$b" ] || b="$1"
  if command -v readlink >/dev/null 2>&1; then
    b_real="$(readlink -m -- "$b" 2>/dev/null || true)"
    b_real="${b_real%/}"
  fi
  for proibida in /opt /srv "${PF_RELEASE_RAIZ%/}" "${PLATAFIRMA_INSTANCIA%/}"; do
    [ -n "$proibida" ] || continue
    case "$b/" in
      "$proibida"/*)
        printf 'recusa: bancada %s dentro de %s — a bancada fica fora da release e da instancia\n' "$1" "$proibida" >&2
        return 4 ;;
    esac
    if [ -n "$b_real" ]; then
      p_real="$(readlink -m -- "$proibida" 2>/dev/null || true)"
      p_real="${p_real%/}"
      if [ -n "$p_real" ]; then
        case "$b_real/" in
          "$p_real"/*)
            printf 'recusa: bancada %s dentro de %s — a bancada fica fora da release e da instancia\n' "$1" "$proibida" >&2
            return 4 ;;
        esac
      fi
    fi
  done
  return 0
}

# Imprime a raiz da bancada declarada pela conta; sem declaracao, avisa e devolve 3.
# Recusa (4) bancada dentro da release ou da instancia.
pf_bancada() {
  local b="${PLATAFIRMA_BANCADA:-}"
  if [ -z "$b" ] && [ -r "$PLATAFIRMA_ARQUIVO_BANCADA" ]; then
    IFS= read -r b < "$PLATAFIRMA_ARQUIVO_BANCADA" || true
  fi
  if [ -z "$b" ]; then
    printf 'bancada nao declarada: defina PLATAFIRMA_BANCADA ou escreva a raiz em %s\n' "$PLATAFIRMA_ARQUIVO_BANCADA" >&2
    return 3
  fi
  pf_bancada_validar "$b" || return 4
  printf '%s' "$b"
}
