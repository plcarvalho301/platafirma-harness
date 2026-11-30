#!/usr/bin/env bash
# _comum.sh — ajudantes compartilhados do verbo ops e das cascas de variante (story #4500).

_ops_python() {
  if [ -n "${PF_OPS_PYTHON:-}" ]; then
    if [ -x "$PF_OPS_PYTHON" ]; then
      printf '%s\n' "$PF_OPS_PYTHON"
      return 0
    fi
    return 3
  fi
  local rel_raiz="${PLATAFIRMA_RELEASE:-/opt/platafirma/current}" cand
  for cand in \
    "$rel_raiz/venv/harness/bin/python" \
    "/opt/platafirma/current/venv/harness/bin/python" \
    "/opt/platafirma/current/venv/porta/bin/python"; do
    if [ -x "$cand" ]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  if command -v python3 >/dev/null 2>&1; then
    command -v python3
    return 0
  fi
  return 3
}

OPS_FRASE_GATILHO="corrija e tente novamente"

ops_recusar() {
  local saida="$1"
  local codigo="$2"
  local onde="$3"
  local recebido="$4"
  local regra="$5"
  local cura="$6"
  local proximo="${7:-}"
  local py
  # Recusa 1 e 2 é gatilho: a cura fecha com a frase, como no envelope comum (lib/cliente_io/recusa.py).
  case "$saida" in
    1|2)
      case "${cura,,}" in
        *"$OPS_FRASE_GATILHO"*) ;;
        *)
          cura="${cura%.}"
          cura="${cura:+$cura — }$OPS_FRASE_GATILHO"
          ;;
      esac
      ;;
  esac
  py="$(_ops_python 2>/dev/null || command -v python3 2>/dev/null || true)"
  if [ -n "$py" ]; then
    "$py" - "$codigo" "$onde" "$recebido" "$regra" "$cura" "$proximo" <<'PY' >&2
import json, sys
codigo, onde, recebido, regra, cura, proximo = sys.argv[1:7]
erro = {
    "codigo": codigo,
    "onde": onde,
    "recebido": recebido[:200],
    "regra": regra,
    "cura": cura,
    "proximo": proximo,
}
print(json.dumps({"erro": erro, "erros": [erro]}, ensure_ascii=False))
PY
  else
    printf '{"erro":{"codigo":"%s","onde":"%s","recebido":"%s","regra":"%s","cura":"%s","proximo":"%s"},"erros":[{"codigo":"%s","onde":"%s","recebido":"%s","regra":"%s","cura":"%s","proximo":"%s"}]}\n' \
      "$codigo" "$onde" "$recebido" "$regra" "$cura" "$proximo" \
      "$codigo" "$onde" "$recebido" "$regra" "$cura" "$proximo" >&2
  fi
  exit "$saida"
}

ops_variante_avisar_leitura() {
  local variante="$1"
  local ato="$2"
  local sucessor="$3"
  printf '%s %s: aviso — variante de ops; prefira `%s`\n' "$variante" "$ato" "$sucessor" >&2
}

ops_variante_avisar_pendente() {
  local variante="$1"
  local ato="$2"
  printf '%s %s: aviso — sucessor em ops pendente (story própria); executando por %s\n' "$variante" "$ato" "$variante" >&2
}

ops_variante_executar_leitura() {
  local variante="$1"
  local ato="$2"
  local sucessor="$3"
  shift 3
  local rc=0
  ( "$@" ) || rc=$?
  if [ "$rc" -ne 2 ]; then
    ops_variante_avisar_leitura "$variante" "$ato" "$sucessor"
  fi
  return "$rc"
}

ops_variante_executar_pendente() {
  local variante="$1"
  local ato="$2"
  shift 2
  local rc=0
  ( "$@" ) || rc=$?
  if [ "$rc" -ne 2 ]; then
    ops_variante_avisar_pendente "$variante" "$ato"
  fi
  return "$rc"
}

ops_variante_executar_com_destino() {
  local variante="$1"
  local ato="$2"
  local destino="$3"
  shift 3
  local rc=0
  ( "$@" ) || rc=$?
  if [ "$rc" -ne 2 ]; then
    printf '%s %s: aviso — variante de transição; destino canônico futuro: %s; executando por %s\n' "$variante" "$ato" "$destino" "$variante" >&2
  fi
  return "$rc"
}

ops_variante_recusar_escrita() {
  local variante="$1"
  local ato="$2"
  local proximo="$3"
  ops_recusar 2 \
    "variante-em-escrita" \
    "$variante $ato" \
    "$variante $ato" \
    "verbo:ops §variantes: $variante é variante de transição e recusa atos de escrita em saída 2" \
    "use a forma canônica no verbo ops" \
    "$proximo"
}

ops_variante_recusar_desativada() {
  local variante="$1"
  local ato="$2"
  local proximo="$3"
  ops_recusar 2 \
    "variante-desativada" \
    "$variante $ato" \
    "$variante $ato" \
    "verbo:ops §variantes (4420.r31): $variante é variante de transição e o ato $ato já está servido no verbo ops" \
    "use a forma canônica no verbo ops" \
    "$proximo"
}

ops_variante_recusar_sem_sucessor() {
  local variante="$1"
  local ato="$2"
  local regra="$3"
  local proximo="${4:-ops --help}"
  ops_recusar 2 \
    "ato-sem-sucessor" \
    "$variante $ato" \
    "$variante $ato" \
    "$regra" \
    "use o destino canônico em $proximo" \
    "$proximo"
}

ops_verbo_teste_recusar() {
  local ato="$1"
  local regra="$2"
  local proximo="$3"
  ops_recusar 2 \
    "verbo-encerrado" \
    "teste $ato" \
    "teste $ato" \
    "$regra" \
    "use o destino canônico em $proximo" \
    "$proximo"
}

# Família (repo) da stack pela projeção de stacks (política 0012).
# PLATAFIRMA_TOPOLOGIA aponta um JSON da topologia no lugar da projeção (teste e ensaio).
# Sai 1 sem imprimir quando a projeção não responde ou não conhece a stack.
ops_familia_da_stack() {
  local stack="$1" json="" py proj_stacks
  proj_stacks="${PF_PROJECOES_DIR:-$PF_RELEASE_RAIZ/projecoes}/current/stacks.json"
  if [ -n "${PLATAFIRMA_TOPOLOGIA:-}" ]; then
    [ -r "$PLATAFIRMA_TOPOLOGIA" ] || return 1
    json="$(cat "$PLATAFIRMA_TOPOLOGIA")"
  elif [ -r "$proj_stacks" ]; then
    json="$(cat "$proj_stacks")"
  elif [ -x "$AQUI/acervo" ]; then
    json="$("$AQUI/acervo" listar topologia "$stack" --completo --json 2>/dev/null)" || return 1
  fi
  [ -n "$json" ] || return 1
  py="$(_ops_python 2>/dev/null)" || return 1
  printf '%s' "$json" | "$py" -c '
import json, sys
stack = sys.argv[1]
try:
    dados = json.load(sys.stdin)
except ValueError:
    sys.exit(1)
if isinstance(dados, dict) and "stacks" in dados:
    proc = dados.get("procedencia")
    if isinstance(proc, dict) and proc.get("versao_formato") != 1:
        sys.exit(1)
    itens = dados["stacks"]
else:
    itens = dados if isinstance(dados, list) else [dados]
for item in itens:
    if isinstance(item, dict) and item.get("slug") == stack and item.get("repo"):
        print(item["repo"])
        sys.exit(0)
sys.exit(1)
' "$stack"
}

# Resolve `release:<stack>:<sha>`, `release:<stack>` ou `<familia>` para `<familia>|<sha>`.
# A stack vira família por `platafirma-<stack>` na projeção de famílias e, quando o slug da
# stack difere do sufixo do repositório, pela projeção de stacks.
ops_resolver_alvo_release() {
  local bruto="$1"
  local fam="" sha=""
  local fam_arq="${PLATAFIRMA_FAMILIAS:-${PF_PROJECOES_DIR:-$PF_RELEASE_RAIZ/projecoes}/current/familias.json}"
  if [[ "$bruto" == release:* ]]; then
    local resto="${bruto#release:}"
    if [[ "$resto" == *:* ]]; then
      fam="${resto%%:*}"
      sha="${resto#*:}"
    else
      fam="$resto"
    fi
    if [[ "$fam" != platafirma-* ]] && [ "$fam" != "abertura" ]; then
      if [ -f "$fam_arq" ] && \
         grep -q "\"platafirma-$fam\"" "$fam_arq" 2>/dev/null; then
        fam="platafirma-$fam"
      else
        local da_topologia=""
        da_topologia="$(ops_familia_da_stack "$fam")" && [ -n "$da_topologia" ] && fam="$da_topologia"
      fi
    fi
  else
    fam="$bruto"
  fi
  printf '%s|%s\n' "$fam" "$sha"
}
