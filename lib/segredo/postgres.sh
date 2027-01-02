# lib/segredo/postgres.sh — senha de papel de banco da casa (débito 1343).
#
# Dono: seguranca (chapéu cripto). O ciclo da senha de um papel do Postgres é do verbo `seg`:
# `seg segredo rotacionar <stack>/<nome>... --postgres <banco> <papel>` cunha a primeira senha e
# faz cada troca seguinte pela mesma chamada. `release migrar senha` repassa a esta
# função com aviso de deprecação até sair.
#
# O valor não passa pelo chamador nem pela tela: nasce aqui, vai ao psql por stdin e a cada
# arquivo 0600 por rename atômico. A ordem protege o par: o banco aceita primeiro; recusou, os
# temporários somem e nada muda. Uma geração, um ALTER ROLE, N cópias (a mãe e cada `deriva-de`
# do armário de chaves), e por isso a troca nunca descasa as cópias entre si.
#
# O banco vem da allowlist registro/bancos.json (a mesma do `release migrar` e do `analise`); o
# papel é só [a-z0-9_]; o alvo é <stack>/<nome>, sem barra extra nem `..`.
#
# Uso (sourced):  pg_senha_trocar <banco> <papel> <stack>/<nome> [<stack>/<nome>...]
# Ambiente:       PG_SENHA_VERBO (rótulo da confirmação) · PLATAFIRMA_INSTANCIA · PF_SUJEITO (obrigatório)
# Saída:          0 ok · 2 uso, papel, alvo ou banco fora da allowlist · 3 dependência, ou o banco recusou ·
#                 5 senha trocada no banco e cópia não gravada (rode de novo)
# Recusa:         por `_recusar_segredo`, de bin/seg, que leva o código declarado até a porta

# Uso: _pg_senha_recusar <saida> <codigo> <recebido> [fato=valor...]
_pg_senha_recusar() { _recusar_segredo "$1" "$2" rotacionar "${@:3}"; }

# Uso: _pg_senha_sem_dependencia <o que faltou>
_pg_senha_sem_dependencia() { _pg_senha_recusar 3 "dependencia-indisponivel" "" "dependencia=$1" "ato=segredo"; }

# Allowlist slug -> "contêiner:dono:base". Bash puro: o verbo roda com PATH mínimo, e o
# registro tem uma chave por linha.
_pg_senha_bancos_arquivo() {
  local reg="$1" _l _s="" _c="" _b="" _d="" _k="" _v=""
  [ -r "$reg" ] || return 1
  while IFS= read -r _l || [ -n "$_l" ]; do
    if [[ "$_l" =~ \"versao_formato\":[[:space:]]*([0-9]+) ]]; then
      _v="${BASH_REMATCH[1]}"
      [ "$_v" = "1" ] || return 1
    elif [[ "$_l" =~ ^[[:space:]]{2,4}\"([a-z_][a-z0-9_-]*)\":[[:space:]]*\{ ]]; then
      _k="${BASH_REMATCH[1]}"
      if [ "$_k" != "bancos" ] && [ "$_k" != "procedencia" ]; then
        _s="$_k" _c="" _b="" _d=""
      fi
    elif [[ "$_l" =~ \"conteiner\":[[:space:]]*\"([^\"]+)\" ]]; then _c="${BASH_REMATCH[1]}"
    elif [[ "$_l" =~ \"base\":[[:space:]]*\"([^\"]+)\" ]]; then _b="${BASH_REMATCH[1]}"
    elif [[ "$_l" =~ \"dono\":[[:space:]]*\"([^\"]+)\" ]]; then _d="${BASH_REMATCH[1]}"
    elif [[ "$_l" =~ ^[[:space:]]{2,4}\} ]] && [ -n "$_s" ] && [ -n "$_c" ] && [ -n "$_b" ] && [ -n "$_d" ]; then
      PG_SENHA_BANCOS[$_s]="$_c:$_d:$_b"; _s=""
    fi
  done <"$reg"
  return 0
}

_pg_senha_bancos() {
  local reg="$1" reg_res="${2:-}"
  declare -gA PG_SENHA_BANCOS=()
  _pg_senha_bancos_arquivo "$reg" || return 1
  if [ -n "$reg_res" ] && [ -r "$reg_res" ]; then
    _pg_senha_bancos_arquivo "$reg_res" || return 1
  fi
  [ "${#PG_SENHA_BANCOS[@]}" -gt 0 ]
}

pg_senha_trocar() {
  local banco="${1:-}" role="${2:-}"
  shift 2 2>/dev/null || true
  local alvos=("$@")
  [ -n "$banco" ] && [ -n "$role" ] && [ "${#alvos[@]}" -gt 0 ] \
    || _pg_senha_recusar 2 "argumento-ausente" "" "argumento=<stack>/<nome> --postgres <banco> <papel>"

  local reg reg_res validos
  reg="${PF_BANCOS_JSON:-${PF_PROJECOES_DIR:-${PF_RELEASE_RAIZ:-/opt/platafirma}/projecoes}/current/bancos.json}"
  reg_res="${PF_BANCOS_RESERVADOS_JSON:-$(dirname "$reg")/bancos-reservados.json}"
  _pg_senha_bancos "$reg" "$reg_res" || _pg_senha_sem_dependencia "registro de bancos em $reg"
  validos="${!PG_SENHA_BANCOS[*]}"
  [ -n "${PG_SENHA_BANCOS[$banco]:-}" ] \
    || _pg_senha_recusar 2 "valor-fora-da-lista" "$banco" \
      "campo=<banco> de --postgres" "valor=$banco" "validos=${validos// /,}"
  [[ "$role" =~ ^[a-z_][a-z0-9_]{0,62}$ ]] \
    || _pg_senha_recusar 2 "alvo-invalido" "$role" "alvo=$role" \
      "forma=um papel só com letras minúsculas, algarismos e sublinhado, sem começar por algarismo"

  local raiz_seg="${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}/segredos" alvo destinos=()
  for alvo in "${alvos[@]}"; do
    if [[ ! "$alvo" =~ ^([A-Za-z0-9][A-Za-z0-9_.-]*)/([A-Za-z0-9][A-Za-z0-9_.-]*)$ ]] || [[ "$alvo" == *..* ]]; then
      _pg_senha_recusar 2 "alvo-invalido" "$alvo" "alvo=$alvo" \
        "forma=<stack>/<nome>, só com letras, números, ponto, hífen e sublinhado, sem dois pontos seguidos"
    fi
    destinos+=("$raiz_seg/$alvo")
  done

  [ -n "${PF_SUJEITO:-}" ] || _pg_senha_recusar 3 "sem-sujeito" ""

  local ctr usr base
  IFS=: read -r ctr usr base <<<"${PG_SENHA_BANCOS[$banco]}"
  command -v docker >/dev/null 2>&1 || _pg_senha_sem_dependencia "programa docker no host"
  docker inspect -f '{{.State.Running}}' "$ctr" 2>/dev/null | grep -qx true \
    || _pg_senha_sem_dependencia "contêiner $ctr, que não está de pé"

  umask 077
  PG_SENHA_TMPS=()
  PG_SENHA_ERRLOG="$(mktemp)"
  trap 'rm -f "${PG_SENHA_TMPS[@]}" "$PG_SENHA_ERRLOG"' EXIT
  local senha destino dir t i
  senha="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  [ "${#senha}" -eq 48 ] || _pg_senha_sem_dependencia "sorteio da senha em /dev/urandom"
  for destino in "${destinos[@]}"; do
    dir="$(dirname "$destino")"
    mkdir -p "$dir" || _pg_senha_sem_dependencia "pasta do cofre $dir"
    chmod 700 "$dir" 2>/dev/null || true
    t="$(mktemp "$dir/.$(basename "$destino").XXXXXX")" || _pg_senha_sem_dependencia "escrita na pasta do cofre $dir"
    PG_SENHA_TMPS+=("$t")
    printf '%s' "$senha" >"$t"
  done

  # -q -X: sem eco, sem psqlrc. stderr filtrado: a linha LINE de erro de sintaxe traria o valor.
  if ! printf "ALTER ROLE %s LOGIN PASSWORD '%s';\n" "$role" "$senha" \
      | docker exec -i "$ctr" psql -U "$usr" -d "$base" -X -q -v ON_ERROR_STOP=1 -1 -f - >/dev/null 2>"$PG_SENHA_ERRLOG"; then
    grep -v '^LINE' "$PG_SENHA_ERRLOG" | sed "s/$senha/***/g" >&2
    unset senha
    _pg_senha_sem_dependencia "banco $banco, que recusou a troca da senha do papel $role"
  fi
  unset senha
  i=0
  for destino in "${destinos[@]}"; do
    chmod 600 "${PG_SENHA_TMPS[$i]}" && mv -f "${PG_SENHA_TMPS[$i]}" "$destino" \
      || _pg_senha_recusar 5 "cofre-desatualizado" "$banco" "alvo=${alvos[$i]}" "servico=banco $banco" "efeito=parcial"
    i=$((i + 1))
  done
  trap 'rm -f "$PG_SENHA_ERRLOG"' EXIT
  printf '%s: role %s em %s com senha nova; segredo em segredos/%s (0600) — o valor nao se imprime%s\n' \
    "${PG_SENHA_VERBO:-seg segredo rotacionar}" "$role" "$banco" "$(IFS=,; echo "${alvos[*]}")" \
    "${PF_SUJEITO:+ (sujeito=$PF_SUJEITO)}"
}
