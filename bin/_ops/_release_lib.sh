#!/usr/bin/env bash
# release — opera a release, o que está no ar
# capacidade: operacao
# dono: ti
# classe: B
# use para: «que versão está no ar e desde quando?»; promover release, «sobe isso», «promove»; ler e procurar arquivo como está servido
# atos: estado (leitura, operacao), listar (leitura, operacao), ler (leitura, operacao), procurar (leitura, operacao), conferir (leitura, operacao), telas (leitura, operacao), promover (escrita, operacao), migrar (escrita, operacao), despachar (escrita, operacao)
# forma: texto
# le: estado=release,arquivo-local
# le: listar=release
# le: ler=release
# le: procurar=release
# le: conferir=release,arquivo-local
# le: telas=release,acervo.casa
# le: promover=release,acervo.casa
# le: migrar=nada
# le: despachar=release
# escreve: estado=nada
# escreve: listar=nada
# escreve: ler=nada
# escreve: procurar=nada
# escreve: conferir=nada
# escreve: telas=nada
# escreve: promover=release,arquivo-local
# escreve: migrar=schema do banco-alvo, via docker exec psql (nao e arquivo local; nao e segredo)
# escreve: despachar=nada
# (recursos pelo enum de ferramental_recurso; porta, forge e stack pendem id proprio - dados)
# ambiente: PF_RELEASE_RAIZ[=/opt/platafirma] porta · PLATAFIRMA_RELEASE[=$PF_RELEASE_RAIZ/current] porta (atalhos; verbos irmãos em harness/bin) · PLATAFIRMA_INSTANCIA[=/srv/platafirma/casa] porta (pontos em var/release/<familia>) · PLATAFIRMA_FAMILIAS[=registro/familias.json desta árvore] porta · PLATAFIRMA_VENVS[=registro/venvs.json desta árvore] porta · PLATAFIRMA_TERCEIROS[=fichas de dependência externa na Olaria desta árvore] porta · PLATAFIRMA_UV porta (override do binário do uv) · PLATAFIRMA_PYTHON[=/usr/bin/python3.12] porta (python de sistema dos venvs) · XDG_RUNTIME_DIR[=/run/user/<uid>] porta · DBUS_SESSION_BUS_ADDRESS[=unix:path=$XDG_RUNTIME_DIR/bus] porta (os dois só quando ausentes, para o infra achar a unit) · PF_CADEIRA porta (lida) · HOME
# uv: resolvido nesta ordem, e só nela: $PLATAFIRMA_UV, /usr/local/bin/uv, /usr/bin/uv, `command -v uv`. Nenhum achado: exit 3 dizendo como instalar uv de sistema. O PATH do wrapper /usr/local/bin/platafirma não tem ~/.local/bin (medido 15/09).
# python dos venvs: $PLATAFIRMA_PYTHON, default /usr/bin/python3.12, com UV_PYTHON_PREFERENCE=only-system e UV_PYTHON_DOWNLOADS=never; nunca o python gerenciado pelo uv no home da conta (caminho, caminho real ou home do venv sob $HOME ou em */uv/python/*: exit 3, override incluído). Ausente, ou lock que pede outra versão: exit 3, current intacto. PLATAFIRMA_UV e PLATAFIRMA_PYTHON só em caminho absoluto. XDG_RUNTIME_DIR herdado de outra conta (diretório existente que não é desta) é trocado pelo desta.
# depende: git · acervo (registro de stacks) · python3 · jq · uv (venv do lock; ordem acima) · python de sistema (venvs) · sha256sum + curl (artefato de terceiro pinado; curl só quando o cache em <release>/terceiros não tem) · rede ao forge (promover) · porta (hora de arranque) · infra (restart da porta, destacado). O restart da porta e deste verbo (spec_release §2, rev 6): o observador pf-porta-watch nao disparou em 15/09, 2 de 2 promocoes
# substitui: readlink current · git -C /opt/platafirma/<familia>/… describe|rev-parse|ls-files|show|grep · git worktree add --detach · ln -sfn + mv -T · chmod -R a-w · conferir <classe> · bin/_release/stack promover
# leitura (ler): `release ler <repo> <caminho>` delega a `cliente_io.fatiar`, devolvendo o arquivo inteiro por padrão (sujeito ao teto de 200 KiB da poda, que avisa na fita quando corta) ou fatiado por `--linhas`, `--offset` e `--max-bytes`.
# conforme: parcial
set -euo pipefail

if [ ! -r . ] || [ ! -x . ]; then
  cd "${TMPDIR:-/tmp}" 2>/dev/null || cd /
fi

# As duas raízes de produção (desenho #3010 §1): release em /opt, instância em /srv. Nada
# deste verbo lê a bancada — nem para achar a URL de uma família nova.
AQUI="${AQUI:-$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/..}"
. "$AQUI/../lib/raizes.sh"
. "$AQUI/../lib/venv.sh"   # resolver_uv, python_gerenciado, resolver_python, construir_venv (mesmo construtor para teste)
. "$AQUI/../lib/terceiros.sh"   # materializar_terceiros_em, sha256_de (mesmo construtor para teste)
. "$AQUI/../lib/ajuda/servir.sh"
. "$AQUI/_ops/_comum.sh"

PROD_RAIZ="$PF_RELEASE_RAIZ"                     # <familia>/{.repo.git,<sha>,current} e venv/
ATALHOS="$PF_RELEASE_RAIZ/current"               # DIRETÓRIO de atalhos estáveis
PONTOS="$PLATAFIRMA_INSTANCIA/var/release"       # registro de promoções
BIN_DIR="$PLATAFIRMA_RELEASE/harness/bin"                # verbos irmãos servidos
PROJECOES_DIR="${PF_PROJECOES_DIR:-$PROD_RAIZ/projecoes}"
FAMILIAS="${PLATAFIRMA_FAMILIAS:-$PROJECOES_DIR/current/familias.json}"   # projeção familia -> URL do forge
VENVS="${PLATAFIRMA_VENVS:-$AQUI/../registro/venvs.json}"            # venv -> familia + lock
# terceiros são lidos das fichas de dependência externa e ligações depende-de na Olaria (lib/terceiros_olaria.py)
TERCEIROS_CACHE="$PF_RELEASE_RAIZ/terceiros/sha256"          # conteúdo endereçado pelo pino
CADEIRA="${PF_CADEIRA:-}"
FAMILIA_BIN="platafirma-harness"   # a única família que serve verbos no PATH e reinicia a porta
ESPELHO=".repo.git"                 # espelho bare por família; fora do glob de famílias

# Resolução de binário real: evitar shims no PATH da porta
# sem `| head -1` sob pipefail: com /bin -> /usr/bin o `command -v` imprime duas linhas, o head fecha o pipe e o
# builtin leva SIGPIPE em corrida (exit 141 intermitente, medido em 10/10 no gate de promocao)
GIT=""
for _g in /usr/bin/git /bin/git; do
  if [ -x "$_g" ]; then GIT="$_g"; break; fi
done
[ -x "$GIT" ] || GIT=/usr/bin/git

if [ ! -x "$GIT" ]; then
  printf 'release: dependência ausente: git não encontrado\n' >&2
  exit 3
fi

CLASSES_SERVIDO=(
  "verbo"
  "cabecalho"
  "servico"
  "skill"
  "procedencia"
  "superficie"
  "ferramental"
  "front"
  "pdp"
  "alcance"
  "card"
  "unit"
  "jobs"
  "acervo"
  "dependencias"
  "sessao-orfa"
  "copia"
  "ontologia"
  "escritor"
  "fossil"
)

VERBO_ATUAL="${VERBO_ATUAL:-ops}"
ATO_ATUAL="${ATO_ATUAL:-estado}"
FLAG_RECUSADA=""

uso_texto() {
  local ato_ref="${ATO_ATUAL:-estado}"
  local verbo_ref="${VERBO_ATUAL:-ops}"
  if [ -n "$FLAG_RECUSADA" ]; then
    ( ajuda_recusar_flag "$verbo_ref" "$ato_ref" "$FLAG_RECUSADA" ) || true
    FLAG_RECUSADA=""
    return 0
  fi
  ( ajuda_recusar_uso "$verbo_ref" "$ato_ref" ) || true
}

uso() {
  ajuda_atender_se_pedida "${VERBO_ATUAL:-ops}" --help
  exit 0
}

validar_slug() {
  local s="$1"
  [ -n "$s" ] || return 2
  case "$s" in
    */*|.*|*..*) return 4 ;;
  esac
  case "$s" in
    *[!A-Za-z0-9._-]*) return 4 ;;
  esac
  return 0
}

is_hex_sha() {
  local s="$1"
  [[ "$s" =~ ^[0-9a-fA-F]{40}$ ]]
}

curto_ou() {  # $1=sha ou vazio  $2=texto quando vazio
  if [ -n "$1" ]; then printf '%s' "${1:0:7}"; else printf '%s' "$2"; fi
}

# verbos irmãos: só pelo PATH ou pelo bin da release no ar ($PLATAFIRMA_RELEASE/harness/bin) — nunca
# pelo diretório deste script (na bancada, o vizinho seria o da bancada, e um teste chamaria o
# verbo real). Exceção: achar_deploy (abaixo) NÃO usa esta função — o ajudante
# bin/_release/stack é achado por caminho fixo ao lado deste script, exatamente para
# um teste na bancada achar o ajudante da PRÓPRIA bancada, nunca o da release no ar.
achar_verbo() {  # $1=nome ; imprime caminho ou nada
  if command -v "$1" >/dev/null 2>&1; then printf '%s' "$1"
  elif [ -x "$BIN_DIR/$1" ]; then printf '%s' "$BIN_DIR/$1"
  fi
}

listar_familias() {
  local fams=()
  if [ -d "$PROD_RAIZ" ]; then
    for d in "$PROD_RAIZ"/*; do
      [ -d "$d" ] || continue
      local b; b="$(basename "$d")"
      # current/ (atalhos), venv/, terceiros/ e v<N>... não são família
      case "$b" in current|venv|terceiros|v[0-9]*) continue ;; esac
      fams+=("$b")
    done
  fi
  printf '%s\n' "${fams[@]}"
}

RESOLVER_MOTIVO=""

# Resolução de identidade e validação da forma do servido
# Retorna: 0 ok, 1 sem current, 2 familia desconhecida, 4 fora da raiz, 5 indeterminavel
resolver_identidade() {
  local repo="$1"
  TARGET_DIR=""
  SHA=""
  SHA_CURTO=""
  TAG=""
  QUANDO=""
  RESOLVER_MOTIVO=""

  validar_slug "$repo" || {
    local rc=$?
    return "$rc"
  }

  local repo_dir="$PROD_RAIZ/$repo"
  if [ ! -d "$repo_dir" ]; then
    RESOLVER_MOTIVO="família desconhecida"
    return 2
  fi

  local current_link="$repo_dir/current"
  if [ ! -e "$current_link" ] && [ ! -L "$current_link" ]; then
    RESOLVER_MOTIVO="sem current"
    return 1
  fi
  if [ -L "$current_link" ] && [ ! -e "$current_link" ]; then
    RESOLVER_MOTIVO="current pendurado em $current_link"
    return 5
  fi

  TARGET_DIR="$(realpath "$current_link" 2>/dev/null || true)"
  if [ -z "$TARGET_DIR" ] || [ ! -d "$TARGET_DIR" ]; then
    RESOLVER_MOTIVO="destino de current não existe ($current_link)"
    return 5
  fi

  # 1. Deve ter .git (diretório ou arquivo de worktree)
  if [ ! -e "$TARGET_DIR/.git" ]; then
    RESOLVER_MOTIVO="sem .git em $TARGET_DIR"
    return 5
  fi

  # 2. Deve ser checkout destacado (sem ramo)
  if "$GIT" -C "$TARGET_DIR" symbolic-ref HEAD >/dev/null 2>&1; then
    local ramo
    ramo="$("$GIT" -C "$TARGET_DIR" symbolic-ref --short HEAD 2>/dev/null || echo '?')"
    RESOLVER_MOTIVO="tem ramo: $ramo — servido é checkout destacado"
    return 5
  fi

  # 3. Deve ser somente-leitura
  if [[ "$(stat -c '%A' "$TARGET_DIR" 2>/dev/null)" == *w* ]]; then
    RESOLVER_MOTIVO="diretório gravável ($TARGET_DIR) — servido é somente-leitura"
    return 5
  fi

  # 4. Confere sha e nome do diretório
  SHA="$("$GIT" -C "$TARGET_DIR" rev-parse HEAD 2>/dev/null || echo '')"
  if ! is_hex_sha "$SHA"; then
    RESOLVER_MOTIVO="HEAD não é sha válido ($SHA)"
    return 5
  fi
  local target_base; target_base="$(basename "$TARGET_DIR")"
  if [ "$target_base" != "$SHA" ]; then
    RESOLVER_MOTIVO="nome do diretório ($target_base) difere do HEAD ($SHA)"
    return 5
  fi

  SHA_CURTO="${SHA:0:7}"
  TAG="$("$GIT" -C "$TARGET_DIR" describe --tags --exact-match "$SHA" 2>/dev/null || echo '')"

  QUANDO=""
  if [ -f "$PONTOS/$repo/atual" ]; then
    QUANDO="$(awk '{print $2}' "$PONTOS/$repo/atual" 2>/dev/null || true)"
  fi
  if [ -z "$QUANDO" ]; then
    QUANDO="$(date -r "$TARGET_DIR" "+%Y-%m-%d %H:%M:%SZ" 2>/dev/null || date -u "+%Y-%m-%d %H:%M:%SZ")"
  fi

  return 0
}

# ---- recusas comuns aos atos com <repo> ----------------------------------------
recusar_familia_desconhecida() {
  printf 'release: erro: família desconhecida: %s\n' "$1" >&2
  printf 'famílias disponíveis:\n' >&2
  for fa in $(listar_familias); do
    printf '  %s\n' "$fa" >&2
  done
  uso_texto
  exit 2
}

# Recusa da promoção antes de tocar no ar: sai pela tabela do verbo e diz o que corrigir.
recusar_promocao() {  # $1=código $2=recebido $3=o que corrigir [$4=saída, padrão 2]
  ops_recusar "${4:-2}" "$1" "ops promover" "$2" "" "$3" "" "orientacao=$3"
}

validar_repo_ou_sair() {
  validar_slug "$1" || {
    local rc=$?
    if [ "$rc" -eq 4 ]; then
      printf 'release: erro: nome de família inválido: '\''%s'\''\n' "$1" >&2
      exit 4
    else
      uso_texto
      exit 2
    fi
  }
}

cmd_estado() {
  local como_json=0
  local repo_alvo=""

  while [ $# -gt 0 ]; do
    case "$1" in
      --json) como_json=1; shift ;;
      -*)
        printf 'release: erro: opção desconhecida: %s\n' "$1" >&2
        uso_texto
        exit 2
        ;;
      *)
        if [ -z "$repo_alvo" ]; then
          repo_alvo="$1"
        else
          printf 'release: erro: argumento extra: %s\n' "$1" >&2
          uso_texto
          exit 2
        fi
        shift
        ;;
    esac
  done

  if [ -n "$repo_alvo" ]; then
    validar_repo_ou_sair "$repo_alvo"
  fi

  local fams=()
  if [ -n "$repo_alvo" ]; then
    fams=("$repo_alvo")
  else
    while IFS= read -r l; do
      [ -n "$l" ] || continue
      fams+=("$l")
    done < <(listar_familias)
  fi

  local pior_exit=0
  local json_records=()

  for f in "${fams[@]}"; do
    local rc=0
    resolver_identidade "$f" || rc=$?

    if [ -n "$repo_alvo" ]; then
      if [ "$rc" -eq 2 ]; then
        recusar_familia_desconhecida "$repo_alvo"
      elif [ "$rc" -eq 4 ]; then
        printf 'release: erro: alvo fora da raiz ou símbolo que escapa: %s\n' "$f" >&2
        exit 4
      elif [ "$rc" -eq 1 ]; then
        printf 'varrido: servido %s (família sem current)\n' "$repo_alvo" >&2
        printf 'vizinho: repo estado %s\n' "$repo_alvo" >&2
        exit 1
      elif [ "$rc" -eq 5 ]; then
        printf 'release: indeterminável: %s\n' "$RESOLVER_MOTIVO" >&2
        exit 5
      fi
    else
      if [ "$rc" -eq 1 ]; then
        # familia sem current e estado a relatar, nao julgamento: `estado` le e nao sai 1 por isso (#2856 linha 3)
        if [ "$como_json" -eq 1 ]; then
          json_records+=("$(python3 -c 'import sys, json; print(json.dumps({"familia": sys.argv[1], "estado": "sem current"}))' "$f")")
        else
          printf '%-24s sem current\n' "$f"
        fi
        continue
      elif [ "$rc" -eq 5 ]; then
        pior_exit=5
        if [ "$como_json" -eq 1 ]; then
          json_records+=("$(python3 -c 'import sys, json; print(json.dumps({"familia": sys.argv[1], "estado": "indeterminavel", "motivo": sys.argv[2]}))' "$f" "$RESOLVER_MOTIVO")")
        else
          printf '%-24s indeterminável: %s\n' "$f" "$RESOLVER_MOTIVO"
        fi
        continue
      elif [ "$rc" -ne 0 ]; then
        if [ "$pior_exit" -lt "$rc" ]; then pior_exit="$rc"; fi
        continue
      fi
    fi

    local porta_str=""
    if [ "$f" = "$FAMILIA_BIN" ]; then
      local porta_ts=""
      if command -v systemctl >/dev/null 2>&1; then
        porta_ts="$(systemctl --user show porta -p ActiveEnterTimestamp --value 2>/dev/null || echo '')"
      fi
      if [ -n "$porta_ts" ] && [ "$porta_ts" != "n/a" ]; then
        local sec_porta=0 sec_promo=0
        sec_porta="$(date -d "$porta_ts" +%s 2>/dev/null || echo 0)"
        sec_promo="$(date -d "$QUANDO" +%s 2>/dev/null || echo 0)"
        if [ "$sec_promo" -gt 0 ] && [ "$sec_porta" -ge "$sec_promo" ]; then
          porta_str="porta reiniciada $porta_ts"
        elif [ "$sec_promo" -gt 0 ]; then
          porta_str="porta: anterior à promoção ($porta_ts)"
        else
          porta_str="porta reiniciada $porta_ts"
        fi
      else
        porta_str="porta: sem leitura"
      fi
    fi

    if [ "$como_json" -eq 1 ]; then
      json_records+=("$(python3 -c '
import sys, json
print(json.dumps({
  "familia": sys.argv[1],
  "sha": sys.argv[2],
  "sha_curto": sys.argv[3],
  "tag": sys.argv[4] or None,
  "no_ar_desde": sys.argv[5],
  "porta": sys.argv[6] or None
}))
' "$f" "$SHA" "$SHA_CURTO" "$TAG" "$QUANDO" "$porta_str")")
    else
      printf '%-24s %-8s' "$f" "$SHA_CURTO"
      if [ -n "$TAG" ]; then
        printf '  %-11s' "$TAG"
      else
        printf '             '
      fi
      printf ' no ar desde %s' "$QUANDO"
      if [ -n "$porta_str" ]; then
        printf '  %s' "$porta_str"
      fi
      echo
      if [ "$f" = "$FAMILIA_BIN" ]; then
        local gate_linha; gate_linha="$(ler_ultimo_gate "$f" "$SHA")"
        [ -n "$gate_linha" ] && printf '%-24s   gate: %s\n' '' "$gate_linha"
      fi
    fi
  done

  if [ "$como_json" -eq 1 ]; then
    if [ -n "$repo_alvo" ]; then
      if [ "${#json_records[@]}" -gt 0 ]; then
        printf '%s\n' "${json_records[0]}"
      fi
    else
      python3 -c '
import sys, json
records = [json.loads(line) for line in sys.stdin.read().splitlines() if line]
obj = {"familias": {r["familia"]: r for r in records}}
print(json.dumps(obj, indent=2))
' <<<"$(printf '%s\n' "${json_records[@]}")"
    fi
  fi

  return "$pior_exit"
}

cmd_listar() {
  local como_json=0
  local repo=""
  local prefixo=""

  while [ $# -gt 0 ]; do
    case "$1" in
      --json) como_json=1; shift ;;
      -*)
        printf 'release: erro: opção desconhecida: %s\n' "$1" >&2
        uso_texto
        exit 2
        ;;
      *)
        if [ -z "$repo" ]; then
          repo="$1"
        elif [ -z "$prefixo" ]; then
          prefixo="$1"
        else
          printf 'release: erro: argumento extra: %s\n' "$1" >&2
          uso_texto
          exit 2
        fi
        shift
        ;;
    esac
  done

  [ -n "$repo" ] || {
    printf 'release: erro: repo obrigatório para listar\n' >&2
    uso_texto
    exit 2
  }

  validar_repo_ou_sair "$repo"

  if [ -n "$prefixo" ]; then
    if [[ "$prefixo" == /* ]] || [[ "$prefixo" == *..* ]]; then
      printf 'release: erro: prefixo fora da raiz ou símbolo que escapa: %s\n' "$prefixo" >&2
      exit 4
    fi
  fi

  local rc=0
  resolver_identidade "$repo" || rc=$?
  if [ "$rc" -eq 1 ]; then
    printf 'varrido: servido %s (família sem current)\n' "$repo" >&2
    printf 'vizinho: repo listar %s %s\n' "$repo" "${prefixo:-}" >&2
    exit 1
  elif [ "$rc" -eq 2 ]; then
    recusar_familia_desconhecida "$repo"
  elif [ "$rc" -eq 5 ]; then
    printf 'release: indeterminável: %s\n' "$RESOLVER_MOTIVO" >&2
    exit 5
  elif [ "$rc" -ne 0 ]; then
    exit "$rc"
  fi

  local files
  local -a lis_args=(listar --raiz "$TARGET_DIR" --git "$GIT" --repo "$repo")
  [ -n "$prefixo" ] && lis_args+=(--prefixo "$prefixo")
  files="$(PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" python3 "$AQUI/_ops/arvore_segura.py" "${lis_args[@]}" 2>/dev/null || true)"

  if [ -z "$files" ]; then
    if [ "$como_json" -eq 1 ]; then
      python3 -c 'import sys, json; print(json.dumps({"familia": sys.argv[1], "arquivos": [], "total": 0, "motivo": "nenhum arquivo encontrado sob '\''" + sys.argv[2] + "'\''"}, indent=2))' "$repo" "${prefixo:-.}"
    else
      printf 'motivo: nenhum arquivo encontrado sob '\''%s'\''\n' "${prefixo:-.}"
    fi
    return 0
  fi

  if [ "$como_json" -eq 1 ]; then
    python3 -c 'import sys, json; arqs = [l for l in sys.stdin.read().splitlines() if l]; print(json.dumps({"familia": sys.argv[1], "arquivos": arqs, "total": len(arqs)}, indent=2))' "$repo" <<<"$files"
  else
    printf '%s\n' "$files"
  fi
  return 0
}

# Incidente #4433: toda leitura de arquivo delega ao núcleo único `cliente_io.fatiar`,
# sem paginação própria de 45 KB. O retorno sai inteiro por padrão e a poda da porta governa o teto.
cmd_ler() {
  local repo=""
  local caminho=""
  local -a ler_args=()

  while [ $# -gt 0 ]; do
    case "$1" in
      --offset)
        shift
        if [ $# -eq 0 ] || ! [[ "$1" =~ ^[0-9]+$ ]]; then
          printf 'release: erro: --offset pede um número de bytes (>= 0)\n' >&2
          uso_texto
          exit 2
        fi
        ler_args+=(--offset "$((10#$1))")
        shift
        ;;
      --linhas)
        shift
        if [ $# -eq 0 ] || [ -z "$1" ]; then
          printf 'release: erro: --linhas exige uma faixa (ex.: 1-25, 10-, -20)\n' >&2
          uso_texto
          exit 2
        fi
        ler_args+=(--linhas "$1")
        shift
        ;;
      --max-bytes)
        shift
        if [ $# -eq 0 ] || ! [[ "$1" =~ ^[1-9][0-9]*$ ]]; then
          printf 'release: erro: --max-bytes pede um número inteiro (>= 1)\n' >&2
          uso_texto
          exit 2
        fi
        ler_args+=(--max-bytes "$((10#$1))")
        shift
        ;;
      --inteiro)
        ler_args+=(--inteiro)
        shift
        ;;
      --numerar|-n)
        ler_args+=(--numerar)
        shift
        ;;
      --)
        shift
        while [ $# -gt 0 ]; do
          if [ -z "$repo" ]; then
            repo="$1"
          elif [ -z "$caminho" ]; then
            caminho="$1"
          else
            printf 'release: erro: argumento extra: %s\n' "$1" >&2
            uso_texto
            exit 2
          fi
          shift
        done
        break
        ;;
      -*)
        printf 'release: erro: opção desconhecida: %s\n' "$1" >&2
        uso_texto
        exit 2
        ;;
      *)
        if [ -z "$repo" ]; then
          repo="$1"
        elif [ -z "$caminho" ]; then
          caminho="$1"
        else
          printf 'release: erro: argumento extra: %s\n' "$1" >&2
          uso_texto
          exit 2
        fi
        shift
        ;;
    esac
  done

  [ -n "$repo" ] && [ -n "$caminho" ] || {
    printf 'release: erro: repo e caminho são obrigatórios para ler\n' >&2
    uso_texto
    exit 2
  }

  validar_repo_ou_sair "$repo"

  if [[ "$caminho" == /* ]] || [[ "$caminho" == *..* ]]; then
    printf 'release: erro: caminho fora da raiz ou símbolo que escapa: %s\n' "$caminho" >&2
    exit 4
  fi

  PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
    python3 -m cliente_io.fatiar --checar-vedado "$caminho" --repositorio "$repo" || exit $?

  local rc=0
  resolver_identidade "$repo" || rc=$?
  if [ "$rc" -eq 1 ]; then
    printf 'varrido: servido %s (família sem current)\n' "$repo" >&2
    printf 'vizinho: repo ler %s %s\n' "$repo" "$caminho" >&2
    exit 1
  elif [ "$rc" -eq 2 ]; then
    recusar_familia_desconhecida "$repo"
  elif [ "$rc" -eq 5 ]; then
    printf 'release: indeterminável: %s\n' "$RESOLVER_MOTIVO" >&2
    exit 5
  elif [ "$rc" -ne 0 ]; then
    exit "$rc"
  fi

  local alvo_arquivo="$TARGET_DIR/$caminho"
  if [ ! -f "$alvo_arquivo" ] && [ "$repo" = "abertura" ]; then
    if [ -f "$TARGET_DIR/abertura/$caminho" ]; then
      alvo_arquivo="$TARGET_DIR/abertura/$caminho"
    elif [[ "$caminho" == abertura/* ]] && [ -f "$TARGET_DIR/${caminho#abertura/}" ]; then
      alvo_arquivo="$TARGET_DIR/${caminho#abertura/}"
    fi
  fi
  local verif_ler
  verif_ler="$(python3 - "$TARGET_DIR" "$alvo_arquivo" <<'PY'
import os, sys
raiz_real = os.path.realpath(sys.argv[1])
alvo_real = os.path.realpath(sys.argv[2])
if alvo_real != raiz_real and not alvo_real.startswith(raiz_real + os.sep):
    print("ERR:4")
else:
    print(alvo_real)
PY
)"
  if [ "$verif_ler" = "ERR:4" ]; then
    printf 'release: erro: caminho escapa da raiz servida via symlink: %s\n' "$caminho" >&2
    exit 4
  fi
  PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
    python3 -m cliente_io.fatiar --checar-vedado "$verif_ler" --repositorio "$repo" || exit $?

  if [ ! -f "$alvo_arquivo" ]; then
    printf 'varrido: servido %s (%s, promovido %s)\n' "$repo" "$TARGET_DIR" "$QUANDO" >&2
    printf 'vizinho: repo ler %s %s\n' "$repo" "$caminho" >&2
    exit 1
  fi

  PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
    python3 -m cliente_io.fatiar --rotulo "release: erro" --arquivo "$alvo_arquivo" "${ler_args[@]}" || exit $?

  if [ -n "$TAG" ]; then
    printf 'versão: current@%s (%s)\n' "$SHA_CURTO" "$TAG" >&2
  else
    printf 'versão: current@%s\n' "$SHA_CURTO" >&2
  fi
  return 0
}

cmd_procurar() {
  local como_json=0
  local repo=""
  local termo=""
  local prefixo=""
  local -a termos=()
  local -a prefixos=()
  local -a posicionais=()

  # Mesma forma do irmao `repo procurar`: `<repo> <termo> [<prefixo>]`,
  # com `--termo <termo>` ainda valendo, regex ERE (-E) por padrao e -F/--literal para texto fixo.
  local literal=0 ignore_case=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --json) como_json=1; shift ;;
      --literal|-F|--fixed-strings) literal=1; shift ;;
      --extended-regexp|-E) literal=0; shift ;;
      --ignore-case|-i) ignore_case=1; shift ;;
      --termo|-e)
        shift
        [ $# -gt 0 ] || { printf 'release: erro: --termo exige um valor\n' >&2; uso_texto; exit 2; }
        [ -n "$1" ] || { printf 'release: erro: --termo exige um valor não vazio\n' >&2; uso_texto; exit 2; }
        termos+=("$1")
        shift
        ;;
      --caminho)
        shift
        [ $# -gt 0 ] || { printf 'release: erro: --caminho exige um valor\n' >&2; uso_texto; exit 2; }
        [ -n "$1" ] || { printf 'release: erro: --caminho exige um valor não vazio\n' >&2; uso_texto; exit 2; }
        prefixos+=("$1")
        shift
        ;;
      --)
        shift
        while [ $# -gt 0 ]; do posicionais+=("$1"); shift; done
        break
        ;;
      -*)
        printf 'release: erro: opção desconhecida: %s\n' "$1" >&2
        uso_texto
        exit 2
        ;;
      *)
        posicionais+=("$1")
        shift
        ;;
    esac
  done

  # Com --termo dado, o posicional depois do repo e o prefixo; sem ele, e o termo, e o
  # seguinte o prefixo.
  local p
  for p in "${posicionais[@]+"${posicionais[@]}"}"; do
    if [ -z "$repo" ]; then
      repo="$p"
    elif [ "${#termos[@]}" -eq 0 ]; then
      termos+=("$p")
    elif [ "${#prefixos[@]}" -eq 0 ]; then
      prefixos+=("$p")
    else
      printf 'release: erro: argumento extra: %s\n' "$p" >&2
      uso_texto
      exit 2
    fi
  done

  [ -n "$repo" ] || { printf 'release: erro: repo obrigatório para procurar\n' >&2; uso_texto; exit 2; }
  [ "${#termos[@]}" -gt 0 ] || { printf 'release: erro: termo obrigatório para procurar: release procurar %s <termo> [<prefixo>]\n' "$repo" >&2; uso_texto; exit 2; }

  local t
  termo="$(printf '%s | ' "${termos[@]}")"; termo="${termo% | }"

  validar_repo_ou_sair "$repo"

  for p in "${prefixos[@]+"${prefixos[@]}"}"; do
    if [[ "$p" == /* ]] || [[ "$p" == *..* ]]; then
      printf 'release: erro: prefixo fora da raiz ou símbolo que escapa: %s\n' "$p" >&2
      exit 4
    fi
  done

  local rc=0
  resolver_identidade "$repo" || rc=$?
  if [ "$rc" -eq 1 ]; then
    printf 'varrido: servido %s (família sem current)\n' "$repo" >&2
    printf 'vizinho: repo procurar %s --termo %s\n' "$repo" "$termo" >&2
    exit 1
  elif [ "$rc" -eq 2 ]; then
    recusar_familia_desconhecida "$repo"
  elif [ "$rc" -eq 5 ]; then
    printf 'release: indeterminável: %s\n' "$RESOLVER_MOTIVO" >&2
    exit 5
  elif [ "$rc" -ne 0 ]; then
    exit "$rc"
  fi

  if [ "$repo" = "abertura" ] && [ "${#prefixos[@]}" -gt 0 ]; then
    local idx_p=0
    for p in "${prefixos[@]}"; do
      if [ ! -e "$TARGET_DIR/$p" ] && [ -e "$TARGET_DIR/abertura/$p" ]; then
        prefixos[$idx_p]="abertura/$p"
      elif [[ "$p" == abertura/* ]] && [ ! -e "$TARGET_DIR/$p" ] && [ -e "$TARGET_DIR/${p#abertura/}" ]; then
        prefixos[$idx_p]="${p#abertura/}"
      fi
      idx_p=$((idx_p + 1))
    done
  fi

  local -a proc_args=(procurar --raiz "$TARGET_DIR" --git "$GIT")
  [ "$literal" -eq 1 ] && proc_args+=(--literal)
  [ "$ignore_case" -eq 1 ] && proc_args+=(--ignore-case)
  for t in "${termos[@]}"; do
    proc_args+=("--termo=$t")
  done
  for p in "${prefixos[@]+"${prefixos[@]}"}"; do
    proc_args+=("--prefixo=$p")
  done

  local out=""
  out="$(PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" python3 "$AQUI/_ops/arvore_segura.py" "${proc_args[@]}" 2>/dev/null || true)"

  if [ -z "$out" ]; then
    if [ "$como_json" -eq 1 ]; then
      python3 -c 'import sys, json; print(json.dumps({"familia": sys.argv[1], "termo": sys.argv[2], "ocorrencias": [], "total": 0, "motivo": "termo não encontrado no servido"}, indent=2))' "$repo" "$termo"
    else
      printf 'motivo: termo '\''%s'\'' não encontrado no servido %s\n' "$termo" "$repo"
    fi
    return 0
  fi

  if [ "$como_json" -eq 1 ]; then
    python3 -c '
import sys, json
linhas = [l for l in sys.stdin.read().splitlines() if l]
ocorr = []
for l in linhas:
    partes = l.split(":", 2)
    if len(partes) >= 3:
        ocorr.append({"caminho": partes[0], "linha": int(partes[1]) if partes[1].isdigit() else partes[1], "texto": partes[2]})
    else:
        ocorr.append({"linha_crua": l})
print(json.dumps({"familia": sys.argv[1], "termo": sys.argv[2], "ocorrencias": ocorr, "total": len(ocorr)}, indent=2))
' "$repo" "$termo" <<<"$out"
  else
    printf '%s\n' "$out"
  fi
  return 0
}

# ---- promoção: helpers -----------------------------------------------------------

# stacks da família na projeção de stacks (política 0012), só as que promovem por `bin/_release/stack promover`.
# Sai em STACKS_PROMOVER (via promover), STACKS_FORA (reversao declarada por outra via: fora da promocao)
# e STACKS_CATALOGO (registrada sem compose, como `harness` em 14/10/2026, #3551: existe para dar stack a
# verbo, porta e documento; nao sobe em conteiner, entao nao ha o que promover, medir nem reverter).
STACKS_PROMOVER=()
STACKS_FORA=()
STACKS_CATALOGO=()
# STACKS_TESTE: registrada com `reversao.via: teste`: um compose que so tem servico
# de perfil `teste`, o estagio onde o gate de imagem roda as provas da biblioteca de front. Nao sobe, nao
# promove e nao reverte; so o gate_imagem a mede.
STACKS_TESTE=()
ler_stacks_da_familia() {
  local repo="$1" json=""
  STACKS_PROMOVER=()
  STACKS_FORA=()
  STACKS_CATALOGO=()
  STACKS_TESTE=()
  local proj_stacks="${PF_PROJECOES_DIR:-$PROD_RAIZ/projecoes}/current/stacks.json"
  if [ -r "$proj_stacks" ]; then
    json="$(python3 -c '
import sys, json
from pathlib import Path
lib_dir = Path(sys.argv[1])
if str(lib_dir) not in sys.path:
    sys.path.insert(0, str(lib_dir))
from projecoes import ler_projecao_json
dados = ler_projecao_json("stacks.json", caminho_explicito=sys.argv[2])
print(json.dumps(dados.get("stacks", [])))
' "$AQUI/../lib" "$proj_stacks" 2>/dev/null || true)"
  fi
  if [ -z "$json" ]; then
    local acervo_bin; acervo_bin="$(achar_verbo acervo || true)"
    if [ -n "$acervo_bin" ]; then
      json="$("$acervo_bin" ler casa stack "$repo" --json 2>/dev/null || true)"
    fi
  fi
  if [ -z "$json" ]; then
    printf 'release: dependência ausente: projeção de stacks indisponível (%s)\n' "$proj_stacks" >&2
    return 3
  fi
  local linhas
  linhas="$(python3 -c '
import sys, json
repo = sys.argv[1]
d = json.loads(sys.stdin.read())
if isinstance(d, dict): d = [d]
da_familia = [s for s in d if s.get("repo") == repo]
# A ordem e a do registro (por slug), com uma excecao declarada: a stack que traz `reversao.depois` sobe depois das
# que nomeia, quando estao na mesma familia (a busca depois do motor). Ciclo ou nome que nao e da
# familia nao trava: vale a ordem do registro.
depois = {s.get("slug"): [p for p in ((s.get("reversao") or {}).get("depois") or []) if isinstance(p, str)]
          for s in da_familia}
por_slug = {s.get("slug"): s for s in da_familia}
ordem, pendentes = [], list(por_slug)
while pendentes:
    pronta = next((n for n in pendentes if all(p not in pendentes or p == n for p in depois[n])), pendentes[0])
    ordem.append(pronta)
    pendentes.remove(pronta)
for n in ordem:
    s = por_slug[n]
    via = ((s.get("reversao") or {}).get("via")) or s.get("via_atualizacao") or "?"
    if "compose" in s and not s["compose"]: via = "catalogo"
    print("%s %s" % (s.get("slug"), via))
' "$repo" <<<"$json")" || {
    printf 'release: dependência com outro contrato: registro de stacks não é JSON legível\n' >&2
    return 3
  }
  local slug via
  while read -r slug via; do
    [ -n "$slug" ] || continue
    case "$via" in
      catalogo) STACKS_CATALOGO+=("$slug") ;;
      teste)    STACKS_TESTE+=("$slug") ;;
      unit|up)  STACKS_FORA+=("$slug") ;;
      *)        STACKS_PROMOVER+=("$slug") ;;
    esac
  done <<<"$linhas"
  return 0
}

# Stacks que a chamada pediu, separadas por vírgula; vazia quando pediu o repositório, e então sobem
# todas as stacks dele.
STACKS_PEDIDAS=""

# Com stack pedida, só as pedidas sobem: os contêineres das outras seguem na árvore de que subiram.
limitar_as_stacks_pedidas() {  # $@=stacks da chamada, ou o repositório dela
  local pedida nome s
  STACKS_PEDIDAS=""
  for pedida in "$@"; do
    [[ "$pedida" != platafirma-* ]] || return 0
    ops_repositorio_da_stack "$pedida" >/dev/null || return 0
  done
  STACKS_PEDIDAS="$(IFS=,; printf '%s' "$*")"
  for nome in STACKS_PROMOVER STACKS_FORA STACKS_CATALOGO STACKS_TESTE; do
    local -n lista="$nome"
    local -a ficam=()
    for s in "${lista[@]}"; do
      [[ ",$STACKS_PEDIDAS," != *",$s,"* ]] || ficam+=("$s")
    done
    lista=("${ficam[@]}")
    unset -n lista
  done
  return 0
}

espelho_de() { printf '%s/%s/%s' "$PROD_RAIZ" "$1" "$ESPELHO"; }

# O espelho so tem tres leituras legitimas: sha, tag e ramo do ORIGIN (refs/remotes/origin/*).
# refs/heads/* do espelho e referencia fossil: nasce no `clone --bare` e nunca mais
# e atualizado (o fetch so escreve refs/remotes/origin/* e refs/tags/*). Resolver `main` contra
# ele promoveu o passado (incidente 14/09: `promover harness main` -> ac68756, com origin/main
# em 26afbf0). Producao e checkout de origin/main; nada aponta pro fossil.
# Detectou fossil, expurga no mesmo ato: toda atualizacao do espelho apaga refs/heads/*.
expurgar_fossil_espelho() {  # $1=esp
  local esp="$1" ref
  while IFS= read -r ref; do
    [ -n "$ref" ] || continue
    "$GIT" --git-dir="$esp" update-ref -d "$ref" 2>/dev/null || true
  done < <("$GIT" --git-dir="$esp" for-each-ref --format='%(refname)' refs/heads/ 2>/dev/null)
}

atualizar_espelho() {  # $1=esp ; fetch do origin + expurgo do fossil; 0 ok, 3 forge fora do ar
  local esp="$1"
  "$GIT" --git-dir="$esp" fetch -q --prune origin '+refs/heads/*:refs/remotes/origin/*' '+refs/tags/*:refs/tags/*' 2>/dev/null || return 3
  expurgar_fossil_espelho "$esp"
  return 0
}

# URL do forge da família, declarada na release (registro/familias.json: familia -> URL).
# Nunca lida de clone: a bancada pode não existir, e a produção não percebe (desenho #3010 §6).
url_da_familia() {  # $1=familia ; imprime a URL ou nada; 3 se o registro não se lê
  [ -r "$FAMILIAS" ] || return 3
  jq -r --arg f "$1" 'if has("procedencia") and (.procedencia.versao_formato // 0) != 1 then error("versao_formato desconhecida") else (.familias // .)[$f] // empty | select(type == "string") end' "$FAMILIAS" 2>/dev/null || return 3
}

# garante o espelho bare da família; primeira vez clona da URL declarada no registro de famílias
garantir_espelho() {
  local repo="$1" ensaio="$2" esp url="" rc_url=0; esp="$(espelho_de "$repo")"
  url="$(url_da_familia "$repo")" || rc_url=$?
  if [ "$rc_url" -ne 0 ]; then
    printf 'release: dependência ausente: registro de famílias ilegível (%s)\n' "$FAMILIAS" >&2
    return 3
  fi
  if [ -d "$esp" ]; then
    # espelho nascido de outra origem (clone de bancada, forge antigo) volta ao que a release declara
    if [ -n "$url" ] && [ "$("$GIT" --git-dir="$esp" remote get-url origin 2>/dev/null || true)" != "$url" ]; then
      "$GIT" --git-dir="$esp" remote set-url origin "$url" 2>/dev/null \
        || "$GIT" --git-dir="$esp" remote add origin "$url" 2>/dev/null || true
      printf 'espelho:   origin realinhado ao registro de famílias (%s)\n' "$url"
    fi
    # O fetch entra ANTES de resolver a rev, tambem em
    # ensaio (nao so na promocao real) — sha recem-mesclado so aparece depois do
    # fetch, e sem ele o ensaio sempre dava "rev nao resolve no forge", medido 2x
    # numa mesma promocao real. Ensaio nao troca
    # current nem materializa nada; fetch e so leitura do espelho, sem risco.
    atualizar_espelho "$esp" || {
      printf 'release: dependência ausente: forge fora do ar (fetch em %s falhou)\n' "$esp" >&2
      return 3
    }
    return 0
  fi
  if [ -z "$url" ]; then
    printf 'release: erro: família fora do registro de famílias — %s não declara %s\n' "$FAMILIAS" "$repo" >&2
    return 2
  fi
  if [ "$ensaio" -eq 1 ]; then
    printf 'espelho:   família nova — clonaria %s em %s\n' "$url" "$esp"
    return 0
  fi
  mkdir -p "$PROD_RAIZ/$repo"
  "$GIT" clone -q --bare "$url" "$esp" 2>/dev/null || {
    printf 'release: dependência ausente: forge fora do ar (clone de %s falhou)\n' "$url" >&2
    return 3
  }
  atualizar_espelho "$esp" || true
  return 0
}

# resolve <rev> para sha no espelho por tres portas, nesta ordem: sha (7-40 hex), tag, ramo do
# origin (`main` e `origin/main` sao a mesma coisa: refs/remotes/origin/main). Sem rev, origin/main.
# Nunca consulta refs/heads/* do espelho — e fossil, e garantir_espelho o expurga.
resolver_rev() {
  local repo="$1" rev="$2" esp; esp="$(espelho_de "$repo")"
  local sha=""
  if [ -z "$rev" ]; then
    sha="$("$GIT" --git-dir="$esp" rev-parse --verify -q 'refs/remotes/origin/main^{commit}' 2>/dev/null || true)"
    [ -n "$sha" ] || return 1
    printf '%s' "$sha"; return 0
  fi
  if [[ "$rev" =~ ^[0-9a-fA-F]{7,40}$ ]]; then
    sha="$("$GIT" --git-dir="$esp" rev-parse --verify -q "${rev}^{commit}" 2>/dev/null || true)"
  fi
  [ -n "$sha" ] || sha="$("$GIT" --git-dir="$esp" rev-parse --verify -q "refs/tags/${rev}^{commit}" 2>/dev/null || true)"
  [ -n "$sha" ] || sha="$("$GIT" --git-dir="$esp" rev-parse --verify -q "refs/remotes/origin/${rev}^{commit}" 2>/dev/null || true)"
  [ -n "$sha" ] || sha="$("$GIT" --git-dir="$esp" rev-parse --verify -q "refs/remotes/${rev}^{commit}" 2>/dev/null || true)"
  [ -n "$sha" ] || return 1
  printf '%s' "$sha"
}

# rev tem de descender de origin/main (produção é checkout de origin/main)
descende_de_main() {
  local repo="$1" sha="$2" esp; esp="$(espelho_de "$repo")"
  "$GIT" --git-dir="$esp" merge-base --is-ancestor "$sha" origin/main 2>/dev/null
}

# O GATE de main: produção serve EXCLUSIVAMENTE
# main, e quem serve sao promover E reverter. So promover media; reverter aceitava qualquer sha
# ja materializado e o punha em current (medido 15/09 no fixture do lote 2: exit 0, current
# movido para sha que so existe em ramo). Reverter reabria a porta que promover fecha, por tres
# vias: materializar nunca apaga, entao todo sha que um dia esteve no ar segue revertivel; o
# ponto de volta gravado pode ser de antes do gate; e sha que estava em main pode sair dela
# (force-push, rebase) sem que o diretorio materializado saiba.
# A medida e LOCAL, no espelho: reverter e caminho de incidente e nao depende de forge de pe.
# Espelho que nao conhece o sha ganha UM fetch best-effort; sem espelho, ou ainda sem
# conhecer, RECUSA — descendencia que nao se mediu nao se afirma, e a saida e promover main.
exigir_descende_de_main() {  # $1=repo(familia do espelho) $2=sha $3=ato $4=alvo do comando
  local repo="$1" sha="$2" ato="$3" alvo="$4" esp; esp="$(espelho_de "$repo")"
  if [ -d "$esp" ]; then
    descende_de_main "$repo" "$sha" && return 0
    atualizar_espelho "$esp" >/dev/null 2>&1 || true
    descende_de_main "$repo" "$sha" && return 0
  else
    printf 'release: recusa: sem espelho em %s — descendência de origin/main não medida\n' "$esp" >&2
    printf 'caminho: ops promover %s <sha|tag de main> clona o espelho e mede\n' "$alvo" >&2
    return 4
  fi
  printf 'release: recusa: %s não descende de origin/main — produção é checkout de origin/main\n' "${sha:0:7}" >&2
  printf 'caminho: ops %s arvore-da-release release:%s:<sha>  ·  ops listar arvore-da-release release diz o que está no ar\n' "$ato" "$alvo" >&2
  return 4
}

# Grava o bytecode dos módulos Python antes de a árvore fechar para escrita: depois, nenhum processo
# consegue gravá-lo, e cada chamada de verbo recompila tudo o que importa. O interpretador é o de
# sistema a que os venvs se ligam, porque o Python só aproveita bytecode da própria versão, e a
# validação é pelo conteúdo do fonte (checked-hash), que não depende da data que o git põe no arquivo.
# Só entram as famílias que rodam direto da árvore: nas outras o Python roda em contêiner, e o
# bytecode dentro do contexto da imagem a mudaria a cada release.
# Sem bytecode o verbo roda igual, só mais devagar: a falha avisa e a promoção segue.
precompilar_python() {  # $1=repo $2=arvore
  local repo="$1" arvore="$2" pyid py
  case "$repo" in
    platafirma-harness|platafirma-porta|platafirma-leitor-escritor) ;;
    *) return 0 ;;
  esac
  pyid="$(resolver_python)" || {
    printf 'bytecode:  AVISO — sem python de sistema; %s sobe sem pré-compilação\n' "$repo" >&2
    return 0
  }
  py="${pyid%%$'\t'*}"
  if "$py" -m compileall -q -j 0 --invalidation-mode checked-hash "$arvore" </dev/null >&2; then
    printf 'bytecode:  módulos Python de %s pré-compilados (%s)\n' "$repo" "$py"
  else
    printf 'bytecode:  AVISO — parte dos módulos de %s não compilou; eles seguem compilados a cada chamada\n' "$repo" >&2
  fi
}

# materializa <PF_RELEASE_RAIZ>/<repo>/<sha> como worktree destacado e somente-leitura; idempotente
materializar() {
  tempo_etapa "árvore"
  local repo="$1" sha="$2" esp dest; esp="$(espelho_de "$repo")"; dest="$PROD_RAIZ/$repo/$sha"
  if [ -d "$dest" ]; then
    return 0
  fi
  "$GIT" --git-dir="$esp" worktree prune 2>/dev/null || true
  "$GIT" --git-dir="$esp" worktree add -q --detach "$dest" "$sha" 2>/dev/null || {
    chmod -R u+w "$dest" 2>/dev/null || true
    rm -rf "$dest"
    printf 'release: indeterminável: não consegui materializar %s em %s\n' "${sha:0:7}" "$dest" >&2
    return 5
  }
  precompilar_python "$repo" "$dest"
  chmod -R a-w "$dest"
  return 0
}

trocar_link() {  # $1=alvo $2=link — troca atômica de um symlink (tmp + rename)
  local alvo="$1" link="$2" tmp
  tmp="$(mktemp -d "$(dirname "$link")/.$(basename "$link").XXXXXX")"; rmdir "$tmp"
  ln -s "$alvo" "$tmp"
  mv -T "$tmp" "$link"
}

# current trocado atômico (r15, #4404): sem ponto anterior
trocar_current() {  # $1=repo $2=sha $3=sha_que_sai(ou vazio)
  local repo="$1" sha="$2"
  trocar_link "$sha" "$PROD_RAIZ/$repo/current"
  rm -f "$PROD_RAIZ/$repo/anterior" 2>/dev/null || true
}

gravar_pontos() {  # $1=repo $2=sha_anterior(ou vazio) $3=sha_novo
  local repo="$1" ant="$2" novo="$3" quando
  quando="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  mkdir -p "$PONTOS/$repo"
  printf '%s %s\n' "$novo" "$quando" > "$PONTOS/$repo/atual"
  printf '%s %s %s\n' "$quando" "${ant:--}" "$novo" >> "$PONTOS/$repo/historico"
}

expurgar_release() {  # $1=repo [--so-atalhos]
  # A varredura dos atalhos roda dentro da troca e não abre etapa.
  [ "${2:-}" = "--so-atalhos" ] || tempo_etapa "limpeza"
  local repo="$1" so_atalhos="${2:-}" impl="$AQUI/_release/expurgo"
  [ -f "$impl" ] || return 0
  local -a args=()
  [ -z "$repo" ] || args+=(--familia "$repo")
  [ -z "$so_atalhos" ] || args+=("$so_atalhos")
  PF_RELEASE_RAIZ="$PROD_RAIZ" \
  PLATAFIRMA_INSTANCIA="$PLATAFIRMA_INSTANCIA" \
  PLATAFIRMA_FAMILIAS="$FAMILIAS" \
  PLATAFIRMA_VENVS="$VENVS" \
  PF_HARNESS_DIR="$AQUI/.." \
  PF_EXPURGO_FAMILIA_PROPRIA="${PF_LOCK_FAMILIA:-}" \
    python3 "$impl" "${args[@]}" || true
}

# Atalhos estáveis: $PF_RELEASE_RAIZ/current é DIRETÓRIO, uma
# entrada por família (<curto> -> ../<familia>/current), mais politica-acesso -> core/acesso
# e venv/<nome> -> ../../venv/<nome>-<hash>. Remove atalhos órfãos/quebrados em current/ e current/venv/.
assentar_atalhos() {  # $1=repo
  local repo="$1" curto="${1#platafirma-}"
  if [ -L "$ATALHOS" ]; then
    local velho tmpd e
    velho="$(readlink -f "$ATALHOS" || true)"
    tmpd="$(mktemp -d "$PROD_RAIZ/.atalhos.XXXXXX")"
    if [ -n "$velho" ] && [ -d "$velho" ]; then
      for e in "$velho"/*; do
        [ -e "$e" ] || continue
        ln -s "$e" "$tmpd/$(basename "$e")"
      done
    fi
    chmod 755 "$tmpd"
    rm "$ATALHOS"
    mv -T "$tmpd" "$ATALHOS"
    printf 'atalhos:   %s era symlink para %s (layout por tag) — virou diretório de atalhos\n' "$ATALHOS" "${velho:-?}"
  fi
  mkdir -p "$ATALHOS"
  trocar_link "../$repo/current" "$ATALHOS/$curto"
  printf 'atalho:    %s -> ../%s/current\n' "$ATALHOS/$curto" "$repo"
  if [ "$repo" = "platafirma-core" ] && [ -d "$PROD_RAIZ/$repo/current/acesso" ]; then
    trocar_link "core/acesso" "$ATALHOS/politica-acesso"
    printf 'atalho:    %s -> core/acesso\n' "$ATALHOS/politica-acesso"
  fi
  local v nome
  for v in "${VENVS_PRONTOS[@]+"${VENVS_PRONTOS[@]}"}"; do
    nome="${v%-*}"
    mkdir -p "$ATALHOS/venv"
    trocar_link "../../venv/$v" "$ATALHOS/venv/$nome"
    printf 'atalho:    %s -> ../../venv/%s\n' "$ATALHOS/venv/$nome" "$v"
  done
  if [ "${PROMOVER_SEM_EXPURGO:-0}" -ne 1 ] && declare -F expurgar_release >/dev/null 2>&1; then
    expurgar_release "" --so-atalhos
  fi
}

# venv/<nome>-<hash-do-lock>, construído do lockfile da rev antes de trocar current (desenho #3010
# §2). O hash é do CONTEÚDO do lock: rev que não mexe no lock reaproveita o venv pronto. Declaração
# em registro/venvs.json: {"<nome>": {"familia": "<familia>", "lock": "<caminho na árvore>"}}.
# Venv falho sai 3 com current intacto; `.pronto` só se grava no fim, então venv pela metade é
# refeito, nunca servido.
#
# O hash cobre também a identidade do python de sistema (caminho real + major.minor): venv
# construído contra outro python (o gerenciado pelo uv no home da conta, medido 15/09 em ops e
# rag) não é reaproveitado por ter o mesmo lock — a próxima promoção constrói ao lado, e o
# atalho só troca depois de pronto. Venv velho fica no disco, como a árvore de rev velha.
VENVS_PRONTOS=()

# resolver_uv, python_gerenciado, resolver_python, construir_venv: movidos para
# lib/venv.sh — teste passa a chamar o MESMO construtor, pela
# mesma chave <nome>-<hash>, em vez de ter escada própria.

construir_venvs() {  # $1=repo $2=sha ; enche VENVS_PRONTOS; 0 ok, 3 falhou
  tempo_etapa "venvs"
  local repo="$1" sha="$2" arvore linhas nome lock hash dest uv="" pyid="" py="" py_real="" py_ver=""
  arvore="$PROD_RAIZ/$repo/$sha"
  VENVS_PRONTOS=()
  # O registro que vale e o da REV que sobe, nao o da release que executa (#2856 linha 248): venv
  # declarado numa rev do harness era ignorado na promocao dela, porque o verbo lia o registro da
  # arvore em current — medido em 11/10 com claude-code, que so construiria na promocao SEGUINTE.
  # So o harness carrega o registro; override por PLATAFIRMA_VENVS (teste) segue vencendo.
  local reg="$VENVS"
  if [ -z "${PLATAFIRMA_VENVS:-}" ] && [ "$repo" = "$FAMILIA_BIN" ] && [ -r "$arvore/registro/venvs.json" ]; then
    reg="$arvore/registro/venvs.json"
  fi
  [ -r "$reg" ] || return 0
  # leitor único (bin/_release/registro.py): mesma leitura que
  # teste e, depois, pre-push vão usar pela chave — nenhum relê o JSON por conta própria
  linhas="$(PLATAFIRMA_VENVS="$reg" python3 "$AQUI/_release/registro.py" --familia "$repo" 2>/dev/null)" || {
    printf 'release: dependência com outro contrato: registro de venvs não é JSON legível (%s)\n' "$reg" >&2
    return 3
  }
  while IFS=$'\t' read -r nome lock _teste; do
    [ -n "$nome" ] || continue
    if ! validar_slug "$nome" || [[ "$lock" == /* ]] || [[ "$lock" == *..* ]]; then
      printf 'release: erro: venv mal declarado em %s: %s (%s)\n' "$reg" "$nome" "$lock" >&2
      return 3
    fi
    if [ ! -f "$arvore/$lock" ]; then
      printf 'venv:      %s — lock %s ausente na rev %s; atalho do venv segue onde estava\n' "$nome" "$lock" "${sha:0:7}"
      continue
    fi
    if [ -z "$pyid" ]; then
      pyid="$(resolver_python)" || {
        printf 'release: venv %s não construído na rev %s — current intacto\n' "$nome" "${sha:0:7}" >&2
        return 3
      }
      IFS=$'\t' read -r py py_real py_ver <<<"$pyid"
    fi
    # chave do ambiente em lib/venv.sh (hash_do_ambiente): a de sempre para lock Python; lock
    # node (package-lock.json) soma a identidade do node
    hash="$(hash_do_ambiente "$arvore/$lock" "$py_real" "$py_ver")" || {
      printf 'release: venv %s não construído na rev %s — current intacto\n' "$nome" "${sha:0:7}" >&2
      return 3
    }
    dest="$PROD_RAIZ/venv/$nome-$hash"
    if [ -f "$dest/.pronto" ] && venv_autonomo "$dest"; then
      printf 'venv:      %s-%s já construído (lock e python inalterados)\n' "$nome" "$hash"
      # venv reaproveitado também confere o navegador da revisão do lock (#2856 linha 556)
      garantir_navegador "$dest" || {
        printf 'release: navegador do playwright não instalou no venv %s-%s — current intacto\n' "$nome" "$hash" >&2
        return 3
      }
    else
      if [ -z "$uv" ]; then
        uv="$(resolver_uv)" || {
          printf 'release: venv %s não construído na rev %s — current intacto\n' "$nome" "${sha:0:7}" >&2
          return 3
        }
      fi
      if [ -e "$dest" ]; then chmod -R u+w "$dest" 2>/dev/null || true; rm -rf "$dest"; fi
      mkdir -p "$PROD_RAIZ/venv"
      if ! construir_venv "$arvore/$lock" "$dest" "$uv" "$py" "$py_ver"; then
        chmod -R u+w "$dest" 2>/dev/null || true; rm -rf "$dest"
        printf 'release: dependência ausente: venv %s não construiu do lock %s na rev %s — current intacto\n' "$nome" "$lock" "${sha:0:7}" >&2
        return 3
      fi
      : > "$dest/.pronto"
      chmod -R a-w "$dest"
      printf 'venv:      %s-%s construído de %s (python %s %s, uv %s)\n' "$nome" "$hash" "$lock" "$py" "$py_ver" "$uv"
    fi
    VENVS_PRONTOS+=("$nome-$hash")
  done <<<"$linhas"
  return 0
}

# Artefato de terceiro pinado (desenho #3010 §2): entra DENTRO da árvore da rev, no caminho
# que o código acha por realpath (ex.: terceiros/tokenizers/qwen2.5.json). Declaração em
# fichas de dependência externa na Olaria: {"<nome>": {"familia", "destino", "sha256", "url"}}. Fonte do
# conteúdo: o cache $PF_RELEASE_RAIZ/terceiros/sha256/<pino> (semeável à mão em host sem rede);
# faltando, baixa da url. Conteúdo que não bate o pino é recusado e nada troca current.
# A árvore é a-w: abre só os diretórios do caminho, põe o arquivo e fecha de novo.
# O corpo mora em lib/terceiros.sh: o mesmo construtor serve o teste, que
# materializa o artefato na árvore que mede (bancada, pre-push, gate).
materializar_terceiros() {  # $1=repo $2=sha ; 0 ok, 3 dependência ausente, 4 conteúdo fora do pino
  materializar_terceiros_em "$1" "$PROD_RAIZ/$1/$2" "$TERCEIROS_CACHE"
}

# ajudante bin/_release/stack: sempre ao lado deste script (bin/_release/), NUNCA pelo
# PATH nem pelo BIN_DIR da release (achar_verbo) — o mesmo motivo de
# bin/_release/conferir/conferir.py: um teste na bancada tem de achar o ajudante da
# PROPRIA bancada, nao o da release no ar.
achar_deploy() {
  local ajudante="$AQUI/_release/stack"
  [ -x "$ajudante" ] && printf '%s' "$ajudante"
  return 0
}

# dependência conferida ANTES de tocar current: família com stack exige o ajudante bin/_release/stack
exigir_deploy_se_stack() {
  [ "${#STACKS_PROMOVER[@]}" -gt 0 ] || return 0
  [ -n "$(achar_deploy)" ] || {
    printf 'release: dependência ausente: ajudante bin/_release/stack não encontrado e a família tem stacks (%s)\n' "${STACKS_PROMOVER[*]}" >&2
    return 3
  }
}

# Passo de teste da imagem (referencias/classes/teste.md no platafirma-casa):
# cada stack da familia que declara servico no perfil `teste` do compose constroi as imagens da
# rev e roda esse servico dentro delas ANTES de trocar current. Reprovou: exit 4, current
# intacto. Nao construiu: exit 3, current intacto. Stack sem perfil `teste`: nada a medir. A
# imagem medida e a que sobe depois (marcada pelo sha; bin/_release/stack promover a reusa sem
# build). Stack inalterada desde o sha que tem no ar nao se mede de novo.
#
# Stack de teste (`reversao.via: teste`) entra aqui e so aqui: o servico de perfil
# `teste` dela roda so as provas de `degrau: imagem` que o raio da mudanca alcanca, dentro do estagio
# construido do mesmo build que vai ao ar (bin/_release/stack testar). Uma rodada de imagem por vez no
# host: a trava mora no ajudante.
#
# A medida da stack de teste passa do teto da chamada da porta (600 s) quando ha muita prova no raio: como
# a suite, roda como job (`sessao longjob`, fora do cgroup da porta) e o promover espera ate PF_GATE_TETO_S
# (90). Terminou antes: segue com o exit que o job gravou. Nao terminou: devolve 6 e a mesma promocao,
# chamada de novo, acha o job (anexa) ou a medida concluida ha menos de 30 min. Sai 6 = em andamento.
# Biblioteca de front: familia que traz Dockerfile na raiz e src/base/
# (platafirma-ui) tem a imagem platafirma/ui:<versao> construida da arvore que sobe, ANTES de trocar
# current; lock de src/base que mudou sem a versao subir recusa (exit 4, current intacto). As telas
# pinam essa tag por COPY --from. O corpo mora em bin/_release/biblioteca. Familia sem biblioteca:
# o ajudante sai 0 sem tocar docker.
gate_biblioteca() {  # $1=repo $2=sha $3=sha no ar (ou vazio)
  tempo_etapa "imagens"
  local repo="$1" sha="$2" atual="${3:-}" ajud="$AQUI/_release/biblioteca" rc=0 ant=""
  [ -x "$ajud" ] || return 0
  [ -z "$atual" ] || ant="$PROD_RAIZ/$repo/$atual"
  "$ajud" garantir "$PROD_RAIZ/$repo/$sha" ${ant:+--anterior "$ant"} || rc=$?
  case "$rc" in
    0) return 0 ;;
    4) printf 'release: recusa: a biblioteca de front da rev %s nao pode subir como esta — current intacto\n' "${sha:0:7}" >&2
       return 4 ;;
    *) printf 'release: a imagem da biblioteca de front da rev %s nao ficou pronta (exit %s) — current intacto\n' "${sha:0:7}" "$rc" >&2
       return 3 ;;
  esac
}

# Confere na montagem que toda biblioteca declarada por importa nas stacks da família existe no ambiente alvo (5231.r6).
gate_bibliotecas_importadas() {  # $1=repo $2=sha
  local repo="$1" sha="$2" py script out="" rc=0
  script="$AQUI/_release/bibliotecas_importadas.py"
  [ -f "$script" ] || return 0
  py="$(_ops_python 2>/dev/null || command -v python3 2>/dev/null || true)"
  [ -n "$py" ] || return 0
  out="$(PF_RELEASE_RAIZ="$PROD_RAIZ" PLATAFIRMA_INSTANCIA="$PLATAFIRMA_INSTANCIA" \
    PLATAFIRMA_RELEASE="$ATALHOS" PF_PROJECOES_DIR="$PROJECOES_DIR" \
    "$py" "$script" verificar-montagem --repo "$repo" --sha "$sha" --arvore "$PROD_RAIZ/$repo/$sha" 2>&1)" || rc=$?
  if [ "$rc" -ne 0 ]; then
    printf 'bibliotecas: ERRO — biblioteca importada ausente na montagem de %s %s: %s\n' "$repo" "${sha:0:7}" "$out" >&2
    return 3
  fi
  local verif_csv=""
  verif_csv="$("$py" - "$out" <<'PY' 2>/dev/null || true
import json, sys
d = json.loads(sys.argv[1])
print(", ".join(f"{v['stack']}:{v['biblioteca']}" for v in (d.get("verificadas") or [])))
PY
)"
  [ -z "$verif_csv" ] || printf 'bibliotecas: conferidas na montagem (%s)\n' "$verif_csv"
  return 0
}

# Constroi as imagens das stacks da familia ANTES de trocar current. O build da imagem e onde roda o que
# barra a rev (o contrato da Taipa, a regua de front): construida so na subida, a recusa chegava com o
# codigo novo no ar e a stack antiga servindo. A subida reusa a imagem pronta, marcada pelo sha.
gate_imagens_das_stacks() {  # $1=sha ; usa STACKS_PROMOVER
  local sha="$1" ajud s
  [ "${#STACKS_PROMOVER[@]}" -gt 0 ] || return 0
  ajud="$(achar_deploy)"
  for s in "${STACKS_PROMOVER[@]}"; do
    printf 'gate:      imagens de %s na rev %s, antes da troca\n' "$s" "${sha:0:7}"
    if ! "$ajud" construir "$s" "$sha" >&2; then
      printf 'release: a imagem de %s na rev %s nao ficou pronta — current intacto; a causa esta na saida do build, no log desta promocao\n' \
        "$s" "${sha:0:7}" >&2
      return 3
    fi
  done
  return 0
}

STACKS_RESTANTES=()
STACKS_PENDENTES=()

gravar_stacks_pendentes() {  # $1=repo $2=sha ; grava STACKS_RESTANTES em $PONTOS/$repo/stacks_pendentes
  local repo="$1" sha="$2" s
  mkdir -p "$PONTOS/$repo"
  {
    printf 'sha=%s\n' "$sha"
    for s in "${STACKS_RESTANTES[@]+"${STACKS_RESTANTES[@]}"}"; do
      [ -n "$s" ] && printf '%s\n' "$s"
    done
  } > "$PONTOS/$repo/stacks_pendentes"
}

limpar_stacks_pendentes() {  # $1=repo
  rm -f "$PONTOS/$1/stacks_pendentes"
}

ETAPA_PENDENTE=""
ETAPA_ATUAL=""

gravar_etapa_pendente() {  # $1=repo $2=sha $3=atual $4=etapa
  local repo="$1" sha="$2" atual_v="${3:-}" etapa="$4" tmp
  mkdir -p "$PONTOS/$repo"
  tmp="$PONTOS/$repo/.etapa_pendente.$$"
  {
    printf 'sha=%s\n' "$sha"
    printf 'atual=%s\n' "$atual_v"
    printf 'etapa=%s\n' "$etapa"
  } > "$tmp"
  mv -f "$tmp" "$PONTOS/$repo/etapa_pendente"
}

limpar_etapa_pendente() {  # $1=repo
  rm -f "$PONTOS/$1/etapa_pendente"
}

ler_etapa_pendente() {  # $1=repo $2=sha ; preenche ETAPA_PENDENTE e ETAPA_ATUAL
  local repo="$1" sha="$2" arq="$PONTOS/$1/etapa_pendente" sha_p=""
  ETAPA_PENDENTE=""
  ETAPA_ATUAL=""
  [ -f "$arq" ] || return 0
  sha_p="$(sed -n 's/^sha=//p' "$arq" | head -n 1)"
  [ "$sha_p" = "$sha" ] || return 0
  ETAPA_PENDENTE="$(sed -n 's/^etapa=//p' "$arq" | head -n 1)"
  ETAPA_ATUAL="$(sed -n 's/^atual=//p' "$arq" | head -n 1)"
  return 0
}

# ---- passo pós-promoção: regenerar o posto e publicá-lo ----
# O posto roda na máquina de quem opera e não tem linha na release. A porta lê o manifesto dele para
# conferir o carimbo na abertura, e por isso a árvore nova sobe como fonte da stack da porta.
# Conta apenas o que muda o comportamento das cadeiras no posto local (cultura, arranque, habilidades e
# seus gatilhos, catálogo de verbos) ou a própria estrutura do posto (gerador e tabela de harnesses).
_posto_fontes_mudaram() {  # $1=repo $2=sha_anterior $3=sha_novo ; 0 se alguma fonte do posto mudou
  local repo="$1" sha_ant="${2:-}" sha_novo="$3"
  if [ -z "$sha_ant" ] || [ "$sha_ant" = "$sha_novo" ]; then
    return 0
  fi
  local esp diff_lista arq
  esp="$(espelho_de "$repo")"
  diff_lista="$("$GIT" --git-dir="$esp" diff --name-only "$sha_ant" "$sha_novo" 2>/dev/null)" || return 0
  while IFS= read -r arq; do
    [ -n "$arq" ] || continue
    case "$repo:$arq" in
      platafirma-posto:gerador/*|platafirma-posto:harnesses/*) return 0 ;;
      platafirma-harness:skills/*|platafirma-harness:registro/porta.yaml) return 0 ;;
      platafirma-casa:instancias/gatilho/*)
        jq -e --arg ficha "gatilho:$(basename "$arq" .md)" 'any((.gatilhos // .).verbos[]; .ficha == $ficha)' \
          "$PROJECOES_DIR/current/gatilhos.json" >/dev/null 2>&1 || return 0 ;;
      platafirma-casa:instancias/instrucao/arranque.md|platafirma-casa:instancias/cultura/da-casa.md) return 0 ;;
    esac
  done <<< "$diff_lista"
  return 1
}

_posto_resolver_python() {
  local cand
  for cand in \
    "$ATALHOS/venv/posto-gerador/bin/python" \
    "$ATALHOS/venv/harness/bin/python" \
    "$ATALHOS/venv/vault-ontologia/bin/python" \
    "$(command -v python3 2>/dev/null || true)"; do
    if [ -n "$cand" ] && [ -x "$cand" ] && "$cand" -c 'import yaml, jsonschema' >/dev/null 2>&1; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  return 1
}

_posto_gerar_e_empurrar() {  # $1=repo $2=sha_novo $3=url_posto $4=py_posto $5=arq_sha
  local repo="$1" sha_novo="$2" url_posto="$3" py_posto="$4" arq_sha="$5"
  local lock_posto="$PONTOS/platafirma-posto/.promocao.lock"
  # A promoção do próprio posto já segura esta trava, e esperar por ela seria esperar por si mesma.
  if [ "${PF_LOCK_FAMILIA:-}" != "platafirma-posto" ]; then
    mkdir -p "$PONTOS/platafirma-posto"
    exec 9>>"$lock_posto"
    if ! flock -x -w "${PF_PROMOCAO_ESPERA:-900}" 9; then
      printf 'posto:     ERRO — lock exclusivo de platafirma-posto ocupado; repita a promoção para retomar\n' >&2
      exec 9>&- || true
      return 3
    fi
  fi
  local tmp_dir out_gerar out_conf status_posto novo_sha rc_cmd=0
  tmp_dir="$(mktemp -d "${TMPDIR:-/tmp}/pf-posto-sync.XXXXXX")"
  _posto_limpar() {
    rm -rf "$tmp_dir" 2>/dev/null || true
    exec 9>&- || true
  }
  if ! out_gerar="$(cd "${TMPDIR:-/tmp}" && GIT_TERMINAL_PROMPT=0 "$GIT" clone -q --branch main --single-branch "$url_posto" "$tmp_dir" 2>&1)"; then
    printf 'posto:     ERRO — clone de platafirma-posto falhou (%s); repita a promoção para retomar\n' \
      "$(printf '%s\n' "$out_gerar" | tail -n 3 | tr '\n' ' ')" >&2
    _posto_limpar
    return 3
  fi
  out_gerar="$(cd "$tmp_dir" && PYTHONDONTWRITEBYTECODE=1 PF_PROJECOES_DIR="$PROJECOES_DIR" PLATAFIRMA_RELEASE="$ATALHOS" \
    "$py_posto" -m gerador gerar --sem-idp --casa "$ATALHOS/casa" --harness "$ATALHOS/harness" \
    --posto "$tmp_dir" --destino "$tmp_dir" 2>&1)" || rc_cmd=$?
  if [ "$rc_cmd" -ne 0 ]; then
    printf 'posto:     ERRO — regeneração do posto falhou: %s\n' \
      "$(printf '%s\n' "$out_gerar" | tr '\n' ' ')" >&2
    _posto_limpar
    return 4
  fi
  rc_cmd=0
  out_conf="$(cd "$tmp_dir" && PYTHONDONTWRITEBYTECODE=1 PF_PROJECOES_DIR="$PROJECOES_DIR" PLATAFIRMA_RELEASE="$ATALHOS" \
    "$py_posto" -m gerador conferir --casa "$ATALHOS/casa" --harness "$ATALHOS/harness" \
    --posto "$tmp_dir" --destino "$tmp_dir" 2>&1)" || rc_cmd=$?
  if [ "$rc_cmd" -ne 0 ]; then
    printf 'posto:     ERRO — conferência do posto falhou: %s\n' \
      "$(printf '%s\n' "$out_conf" | tr '\n' ' ')" >&2
    _posto_limpar
    return 4
  fi
  status_posto="$("$GIT" -C "$tmp_dir" status --porcelain)"
  if [ -z "$status_posto" ]; then
    printf 'posto:     inalterado (árvore gerada idêntica à main de platafirma-posto)\n'
    _posto_limpar
    return 0
  fi
  local git_nome git_email
  git_nome="$("$GIT" -C "$tmp_dir" config user.name 2>/dev/null || true)"
  git_email="$("$GIT" -C "$tmp_dir" config user.email 2>/dev/null || true)"
  "$GIT" -C "$tmp_dir" add -A >/dev/null 2>&1 || { _posto_limpar; return 4; }
  "$GIT" -C "$tmp_dir" \
    -c "user.name=${git_nome:-PlataFirma Bot}" \
    -c "user.email=${git_email:-bot@platafirma.org}" \
    commit -q -m "posto: regenerar após promoção de $repo ${sha_novo:0:7}" || {
      printf 'posto:     ERRO — falha ao commitar regeneração em platafirma-posto\n' >&2
      _posto_limpar
      return 4
    }
  novo_sha="$("$GIT" -C "$tmp_dir" rev-parse HEAD)"
  if ! out_gerar="$(GIT_TERMINAL_PROMPT=0 "$GIT" -C "$tmp_dir" push --no-verify origin main 2>&1)"; then
    printf 'posto:     ERRO — push de platafirma-posto falhou (%s); repita a promoção para retomar\n' \
      "$(printf '%s\n' "$out_gerar" | tail -n 3 | tr '\n' ' ')" >&2
    _posto_limpar
    return 3
  fi
  printf '%s\n' "$novo_sha" > "$arq_sha"
  _posto_limpar
  return 0
}

# ---- passo pós-promoção da platafirma-ui: alinhar o registro da versão da Taipa ----
# As stacks que copiam a biblioteca leem registro/taipa-versao.json no harness no ar. A imagem anterior
# sai do host depois desta promoção, e o registro que seguisse nela pararia a subida dessas stacks.
_taipa_registro_em_dia() {  # $1=arquivo $2=versão $3=digests aceitos, separados por espaço
  jq -e --arg v "$2" --arg ds "$3" \
    '.versao == $v and (.digest as $d | ($ds | split(" ") | index($d)) != null)' "$1" >/dev/null 2>&1
}

_taipa_registro_gravar_e_empurrar() {  # $1=url $2=versão $3=digests aceitos $4=digest $5=sha da ui $6=pasta do clone ; imprime o sha da main
  local url="$1" ver="$2" digests="$3" digest="$4" sha="$5" pasta="$6" saida arq="$6/registro/taipa-versao.json"
  if ! saida="$(cd "${TMPDIR:-/tmp}" && GIT_TERMINAL_PROMPT=0 "$GIT" clone -q --depth 1 --branch main "$url" "$pasta" 2>&1)"; then
    printf 'taipa:     ERRO — clone de %s falhou (%s); repita a promoção para retomar\n' \
      "$FAMILIA_BIN" "$(printf '%s\n' "$saida" | tail -n 3 | tr '\n' ' ')" >&2
    return 3
  fi
  if ! _taipa_registro_em_dia "$arq" "$ver" "$digests"; then
    if ! jq --arg v "$ver" --arg d "$digest" '.versao = $v | .digest = $d' "$arq" >"$pasta/.git/taipa-versao.json" \
      || ! cat "$pasta/.git/taipa-versao.json" >"$arq"; then
      printf 'taipa:     ERRO — não consegui escrever a versão %s em registro/taipa-versao.json\n' "$ver" >&2
      return 4
    fi
    local git_nome git_email
    git_nome="$("$GIT" -C "$pasta" config user.name 2>/dev/null || true)"
    git_email="$("$GIT" -C "$pasta" config user.email 2>/dev/null || true)"
    if ! "$GIT" -C "$pasta" \
      -c "user.name=${git_nome:-PlataFirma Bot}" \
      -c "user.email=${git_email:-bot@platafirma.org}" \
      commit -q -m "taipa: registrar a versão $ver após promoção de platafirma-ui ${sha:0:7}" \
      -- registro/taipa-versao.json >&2; then
      printf 'taipa:     ERRO — falha ao commitar registro/taipa-versao.json em %s\n' "$FAMILIA_BIN" >&2
      return 4
    fi
    if ! saida="$(GIT_TERMINAL_PROMPT=0 "$GIT" -C "$pasta" push --no-verify origin HEAD:main 2>&1)"; then
      printf 'taipa:     ERRO — push de %s falhou (%s); repita a promoção para retomar\n' \
        "$FAMILIA_BIN" "$(printf '%s\n' "$saida" | tail -n 3 | tr '\n' ' ')" >&2
      return 3
    fi
  fi
  "$GIT" -C "$pasta" rev-parse HEAD
}

alinhar_registro_da_taipa() {  # $1=sha da platafirma-ui no ar
  local sha="$1" ver="" imagem digest digests url ops_bin pasta novo_sha="" saida="" rc=0 harness_em_uso
  ver="$(jq -r '.version // empty' "$PROD_RAIZ/platafirma-ui/$sha/src/base/package.json" 2>/dev/null || true)"
  imagem="platafirma/ui:$ver"
  digest="$(docker image inspect --format '{{.Id}}' "$imagem" 2>/dev/null | tr -d '[:space:]' || true)"
  if [ -z "$ver" ] || [[ "$digest" != sha256:* ]]; then
    printf 'taipa:     ERRO — versão ou imagem da Taipa ilegível na rev %s; repita a promoção para retomar\n' "${sha:0:7}" >&2
    return 3
  fi
  digests="$digest$(docker image inspect --format '{{range .RepoDigests}} {{.}}{{end}}' "$imagem" 2>/dev/null | sed 's/ [^ ]*@/ /g' || true)"
  if _taipa_registro_em_dia "$PROD_RAIZ/$FAMILIA_BIN/current/registro/taipa-versao.json" "$ver" "$digests"; then
    printf 'taipa:     registro da versão já em %s\n' "$ver"
    return 0
  fi
  url="$(url_da_familia "$FAMILIA_BIN" 2>/dev/null || true)"
  ops_bin="$AQUI/ops"
  [ -x "$ops_bin" ] || ops_bin="$(achar_verbo ops)"
  if [ -z "$url" ] || [ -z "$ops_bin" ]; then
    printf 'taipa:     ERRO — endereço de %s ou verbo ops indisponível; repita a promoção para retomar\n' "$FAMILIA_BIN" >&2
    return 3
  fi
  pasta="$(mktemp -d "${TMPDIR:-/tmp}/pf-taipa-registro.XXXXXX")"
  novo_sha="$(_taipa_registro_gravar_e_empurrar "$url" "$ver" "$digests" "$digest" "$sha" "$pasta")" || rc=$?
  rm -rf "$pasta" 2>/dev/null || true
  [ "$rc" -eq 0 ] || return "$rc"
  # Esta promoção segue rodando da árvore do harness que a troca abaixo tira do ar.
  harness_em_uso="$(readlink -f "$AQUI/..")"
  saida="$( ( env -u PF_PROMOCAO_NA_FILA -u PF_EXPURGO_PRESERVAR \
    PF_PIPELINE_PROMOCAO=0 PF_PROMOCAO_NO_PIPELINE=0 \
    TAIPA_IMAGEM="$imagem@$digest" TAIPA_VERSAO="$ver" \
    "$ops_bin" promover "$FAMILIA_BIN" "$novo_sha" ) 7>&- 8>&- 9>&- 10>&- 2>&1 )" || rc=$?
  export PF_EXPURGO_PRESERVAR="${PF_EXPURGO_PRESERVAR:+$PF_EXPURGO_PRESERVAR:}$harness_em_uso"
  if [ "$rc" -ne 0 ]; then
    printf 'taipa:     ERRO — promoção de %s %s falhou (exit %s): %s\n' \
      "$FAMILIA_BIN" "${novo_sha:0:7}" "$rc" "$(printf '%s\n' "$saida" | tail -n 5 | tr '\n' ' ')" >&2
    return "$rc"
  fi
  printf 'taipa:     registro da versão em %s, no ar com %s %s\n' "$ver" "$FAMILIA_BIN" "${novo_sha:0:7}"
  return 0
}

# Gera o posto sobre a main dele e empurra o que mudou. Deixa o commit novo em POSTO_SHA_REGENERADO,
# vazio quando o gerado já estava em dia.
POSTO_SHA_REGENERADO=""
regenerar_posto() {  # $1=repo que mudou $2=sha dele
  local url_posto py_posto arq_sha rc_gen=0
  POSTO_SHA_REGENERADO=""
  url_posto="$(url_da_familia "platafirma-posto" 2>/dev/null || true)"
  if [ -z "$url_posto" ]; then
    printf 'posto:     ERRO — família platafirma-posto ausente ou ilegível em %s; repita a promoção para retomar\n' "$FAMILIAS" >&2
    return 3
  fi
  if ! py_posto="$(_posto_resolver_python)"; then
    printf 'posto:     ERRO — nenhum interpretador Python tem PyYAML e jsonschema para regenerar o posto; confira os venvs da release com ops listar arvore-da-release release\n' >&2
    return 4
  fi
  arq_sha="$(mktemp "${TMPDIR:-/tmp}/pf-posto-sha.XXXXXX")"
  ( _posto_gerar_e_empurrar "$1" "$2" "$url_posto" "$py_posto" "$arq_sha" ) 7>&- 8>&- 9>&- 10>&- || rc_gen=$?
  [ "$rc_gen" -ne 0 ] || POSTO_SHA_REGENERADO="$(tr -d '[:space:]' < "$arq_sha" 2>/dev/null || true)"
  rm -f "$arq_sha" 2>/dev/null || true
  return "$rc_gen"
}

# Na promoção do próprio posto, a mudança no gerador refaz gerado/ antes da montagem, e sobe a revisão
# que já traz a cópia refeita.
regenerar_posto_na_promocao_dele() {  # $1=sha_anterior $2=sha pedido ; POSTO_SHA_REGENERADO como em regenerar_posto
  POSTO_SHA_REGENERADO=""
  [ "${PF_RELEASE_POSTO:-1}" != "0" ] || return 0
  _posto_fontes_mudaram "platafirma-posto" "$1" "$2" || return 0
  regenerar_posto "platafirma-posto" "$2" || return $?
  [ -n "$POSTO_SHA_REGENERADO" ] || return 0
  if ! atualizar_espelho "$(espelho_de "platafirma-posto")"; then
    printf 'posto:     ERRO — a cópia refeita está na main (%s) e o espelho não a trouxe; repita a promoção com essa revisão\n' \
      "${POSTO_SHA_REGENERADO:0:7}" >&2
    return 3
  fi
  printf 'posto:     regenerado em %s, que sobe no lugar de %s\n' "${POSTO_SHA_REGENERADO:0:7}" "${2:0:7}"
}

sincronizar_posto_pos_promocao() {  # $1=repo $2=sha_anterior $3=sha_novo ; na platafirma-ui, alinha o registro da Taipa
  tempo_etapa "posto"
  local repo="$1" sha_ant="${2:-}" sha_novo="$3"
  case "$repo" in
    platafirma-ui) alinhar_registro_da_taipa "$sha_novo"; return $? ;;
    platafirma-harness|platafirma-casa) ;;
    *) return 0 ;;
  esac
  if [ "${PF_RELEASE_POSTO:-1}" = "0" ]; then
    printf 'posto:     passo desligado (PF_RELEASE_POSTO=0)\n'
    return 0
  fi
  if ! _posto_fontes_mudaram "$repo" "$sha_ant" "$sha_novo"; then
    printf 'posto:     inalterado (nenhuma fonte do posto mudou entre %s e %s)\n' \
      "$(curto_ou "$sha_ant" '(nenhum)')" "${sha_novo:0:7}"
    return 0
  fi
  local ops_bin novo_sha rc_sub=0 sub_out=""
  regenerar_posto "$repo" "$sha_novo" || return $?
  novo_sha="$POSTO_SHA_REGENERADO"
  [ -n "$novo_sha" ] || return 0

  ops_bin="$AQUI/ops"
  [ -x "$ops_bin" ] || ops_bin="$(achar_verbo ops)"
  if [ -z "$ops_bin" ]; then
    printf 'posto:     ERRO — verbo ops indisponível para promover platafirma-posto %s\n' "${novo_sha:0:7}" >&2
    return 3
  fi
  sub_out="$( ( env -u PF_PROMOCAO_NA_FILA -u PF_EXPURGO_PRESERVAR \
    PF_PIPELINE_PROMOCAO=0 PF_PROMOCAO_NO_PIPELINE=0 PF_RELEASE_POSTO=0 \
    "$ops_bin" promover arvore-da-release "release:porta:$novo_sha" ) 7>&- 8>&- 9>&- 10>&- 2>&1 )" || rc_sub=$?
  if [ "$rc_sub" -ne 0 ]; then
    printf 'posto:     ERRO — promoção de platafirma-posto %s falhou (exit %s): %s\n' \
      "${novo_sha:0:7}" "$rc_sub" "$(printf '%s\n' "$sub_out" | tail -n 5 | tr '\n' ' ')" >&2
    return "$rc_sub"
  fi
  printf 'posto:     regenerado e promovido platafirma-posto %s\n' "${novo_sha:0:7}"
  return 0
}

# Identifica stacks de STACKS_PROMOVER que ficaram por subir após PROMOCAO PARCIAL
# (registradas em $PONTOS/$repo/stacks_pendentes ou com $DEPLOY_PONTOS/<stack>.atual != $sha).
apurar_stacks_pendentes() {  # $1=repo $2=sha
  local repo="$1" sha="$2" s arq_p="$PONTOS/$repo/stacks_pendentes"
  local deploy_pts="${DEPLOY_PONTOS:-$PLATAFIRMA_INSTANCIA/var/deploy}"
  STACKS_PENDENTES=()
  [ "${#STACKS_PROMOVER[@]}" -gt 0 ] || return 0
  local sha_p=""
  local -a lista_p=()
  if [ -f "$arq_p" ]; then
    sha_p="$(sed -n 's/^sha=//p' "$arq_p" | head -n 1)"
    if [ "$sha_p" = "$sha" ]; then
      while IFS= read -r s; do
        [[ "$s" == sha=* ]] || [ -z "$s" ] && continue
        lista_p+=("$s")
      done < "$arq_p"
    fi
  fi
  for s in "${STACKS_PROMOVER[@]}"; do
    local pend=0 p
    for p in "${lista_p[@]+"${lista_p[@]}"}"; do
      [ "$p" = "$s" ] && pend=1 && break
    done
    if [ "$pend" -eq 0 ] && [ -f "$deploy_pts/$s.atual" ]; then
      local st_at
      st_at="$(head -n 1 "$deploy_pts/$s.atual" 2>/dev/null || true)"
      [ "$st_at" != "$sha" ] && pend=1
    fi
    [ "$pend" -eq 1 ] && STACKS_PENDENTES+=("$s")
  done
  return 0
}

STACKS_DE_PE=()
STACKS_RECONSTRUIDAS=()   # stacks de outros repositórios com serviço recriado nesta promoção; a ficha da release regrava a linha delas

SERVICOS_FORA_DO_AR=()    # «<stack>/<serviço> — <motivo>» de cada serviço que a subida deixou fora do ar

# Recolhe da saída do ajudante as linhas «fora do ar»: o serviço que a composição manda viver sempre e que a
# subida deixou de fora.
colher_servicos_fora_do_ar() {  # $1=arquivo com a saída do ajudante
  local linha
  while IFS= read -r linha; do
    [ -z "$linha" ] || SERVICOS_FORA_DO_AR+=("${linha#fora do ar: }")
  done < <(grep '^fora do ar: ' "$1" 2>/dev/null || true)
  return 0
}

# Abre um incidente para cada serviço que a promoção deixou fora do ar, sem repetir o que já está aberto com o
# mesmo título. A falha em abrir vira aviso e não muda o desfecho da promoção. PF_TAREFAS_BIN troca o verbo.
abrir_incidentes_fora_do_ar() {  # $1=repo $2=sha ; usa SERVICOS_FORA_DO_AR
  local repo="$1" sha="$2" tarefas_bin item servico motivo titulo abertos saida
  local -a prazo=()
  [ "${#SERVICOS_FORA_DO_AR[@]}" -gt 0 ] || return 0
  tarefas_bin="${PF_TAREFAS_BIN:-$(achar_verbo tarefas || true)}"
  if [ -z "$tarefas_bin" ]; then
    printf 'aviso:     incidente não aberto para %s: verbo tarefas não encontrado\n' "${SERVICOS_FORA_DO_AR[*]}" >&2
    return 0
  fi
  if command -v timeout >/dev/null 2>&1; then prazo=(timeout 60); fi
  abertos="$("${prazo[@]}" "$tarefas_bin" listar --selo incidente --json 2>/dev/null \
    | jq -r '.itens[]?.titulo // empty' 2>/dev/null || true)"
  for item in "${SERVICOS_FORA_DO_AR[@]}"; do
    servico="${item%% — *}"
    motivo="${item#* — }"
    titulo="Serviço fora do ar depois da promoção — $servico"
    if grep -qxF -- "$titulo" <<<"$abertos"; then
      printf 'incidente: já aberto para %s\n' "$servico"
      continue
    fi
    if saida="$(printf -- '---\ntitulo: "%s"\ncadeira: ti\nexecutor: ti\ncapacidades: [capacidade:operacao]\nalvo: stack:%s\n---\n## Problema\n\nO serviço %s está fora do ar desde a promoção de %s na revisão %s, em %s. A composição manda esse serviço viver sempre, e a subida o deixou de fora: %s. Os outros serviços da stack subiram. A última mudança é essa promoção, que abriu este incidente.\n' \
        "$titulo" "${servico%%/*}" "$servico" "$repo" "${sha:0:7}" "$(date '+%d/%m/%Y %H:%M')" "$motivo" \
        | "${prazo[@]}" "$tarefas_bin" criar incidente 2>&1)"; then
      printf 'incidente: aberto para %s — %s\n' "$servico" "$(head -n 1 <<<"$saida")"
    else
      printf 'aviso:     incidente não aberto para %s: %s\n' "$servico" "$(head -n 1 <<<"$saida")" >&2
    fi
  done
  return 0
}

# Diz na tela o que a promoção não fez porque a peça está fora do ar. A revisão sobe mesmo assim.
anunciar_pendente() {  # $1=peça $2=o que ficou por fazer e por quê
  printf 'pendente:  %s — %s\n' "$1" "$2"
}

# Tira de STACKS_PROMOVER a stack parada que não se monta nesta máquina, e anuncia o que falta a ela. As outras
# seguem. Quando ela voltar, sobe da revisão no ar.
separar_stacks_impedidas() {  # $1=sha
  local sha="$1" ajudante_bin s motivo
  local -a ficam=()
  [ "${#STACKS_PROMOVER[@]}" -gt 0 ] || return 0
  ajudante_bin="$(achar_deploy)"
  [ -n "$ajudante_bin" ] || return 0
  for s in "${STACKS_PROMOVER[@]}"; do
    if motivo="$("$ajudante_bin" impedimento "$s" "$sha" </dev/null)" && [ -n "$motivo" ]; then
      anunciar_pendente "$s" "não subiu na ${sha:0:7}: $motivo"
    else
      ficam+=("$s")
    fi
  done
  STACKS_PROMOVER=("${ficam[@]+"${ficam[@]}"}")
}

# Roda a composição de uma cópia da Taipa no prazo da troca. Lê taipa_img, taipa_ver, limite_s,
# ajudante_bin, outf e errf de reconstruir_copias_taipa.
_compor_copia_taipa() {  # $1=stack $2..=argumentos da composição
  local st="$1"; shift
  local -a cmd=("$ajudante_bin" compose "$st" "$@")
  if [[ "$limite_s" =~ ^[1-9][0-9]*$ ]] && command -v timeout >/dev/null 2>&1; then
    cmd=(timeout "$limite_s" "${cmd[@]}")
  fi
  TAIPA_IMAGEM="$taipa_img" TAIPA_VERSAO="$taipa_ver" "${cmd[@]}" >>"$outf" 2>>"$errf"
}

# Dá um nome provisório à imagem que o contêiner usa. Toda construção passa o nome para a imagem
# nova, mesmo igual, e o Docker não lê mais a que ficou sem nome.
_guardar_imagem_em_uso() {  # $1=id do contêiner $2=nome provisório
  local em_uso
  docker image rm "$2" >/dev/null 2>&1 || true
  em_uso="$(docker inspect --format '{{.Image}}' "$1" 2>/dev/null)" || return 1
  docker tag "$em_uso" "$2" 2>/dev/null || return 1
}

# Diz se a imagem recém-construída tem as mesmas camadas e a mesma configuração da que o contêiner
# usa, e nesse caso devolve o nome à que está em uso. Compara o conteúdo, e não o identificador,
# que muda a cada construção. Sem leitura, responde que não, e o serviço se recria.
_copia_inalterada() {  # $1=id do contêiner $2=nome provisório da imagem em uso
  local nome conteudo='{{json .RootFS}} {{json .Config}}' antes depois
  nome="$(docker inspect --format '{{.Config.Image}}' "$1" 2>/dev/null)" || return 1
  case "$nome" in ''|sha256:*) return 1 ;; esac
  antes="$(docker image inspect --format "$conteudo" "$2" 2>/dev/null)" || return 1
  depois="$(docker image inspect --format "$conteudo" "$nome" 2>/dev/null)" || return 1
  if [ -z "$antes" ] || [ "$antes" != "$depois" ]; then
    return 1
  fi
  docker tag "$2" "$nome" 2>/dev/null || return 1
}

reconstruir_copias_taipa() {  # $1=sha $2=ajudante_bin ; reconstrói cópias lugar-unico após promover platafirma-ui
  local sha="$1" ajudante_bin="$2"
  local ui_arv="$PROD_RAIZ/platafirma-ui/$sha"
  local bin_dir="$AQUI"
  local harness_cur="$PROD_RAIZ/$FAMILIA_BIN/current"

  local copias=""
  copias="$(python3 -c '
import os, sys
from pathlib import Path
bin_dir, harness_cur = sys.argv[1], sys.argv[2]
if bin_dir not in sys.path:
    sys.path.insert(0, bin_dir)
from _lint import front
raizes = {"platafirma-harness": Path(harness_cur)} if os.path.isdir(harness_cur) else None
try:
    itens = front.listar_copias_lugar_unico(raizes=raizes)
except (front.ErroListaConsumidores, OSError):
    sys.exit(0)
for c in itens:
    if c.stack and c.servico:
        print(f"{c.stack}\t{c.servico}\t{c.id}")
' "$bin_dir" "$harness_cur" 2>/dev/null || true)"
  [ -n "$copias" ] || return 0

  local ver_arv=""
  ver_arv="$(python3 -c '
import json, sys
try:
    print((json.load(open(sys.argv[1], encoding="utf-8")).get("version") or "").strip())
except (OSError, ValueError, AttributeError):
    pass
' "$ui_arv/src/base/package.json" 2>/dev/null || true)"
  if [ -z "$ver_arv" ]; then
    STACK_FALHOU="taipa-copias"
    STACK_MOTIVO="versão da Taipa ilegível em $ui_arv/src/base/package.json"
    return 5
  fi

  local bib_bin="$AQUI/_release/biblioteca"
  if ! docker image inspect "platafirma/ui:$ver_arv" >/dev/null 2>&1 && [ -x "$bib_bin" ]; then
    "$bib_bin" garantir "$ui_arv" || {
      STACK_FALHOU="taipa-copias"
      STACK_MOTIVO="imagem local platafirma/ui:$ver_arv ausente e não pôde ser construída"
      return 5
    }
  fi

  local digest_local=""
  digest_local="$(docker image inspect --format '{{.Id}}' "platafirma/ui:$ver_arv" 2>/dev/null | tr -d '[:space:]')"
  if [ -z "$digest_local" ]; then
    STACK_FALHOU="taipa-copias"
    STACK_MOTIVO="não consegui ler o digest local de platafirma/ui:$ver_arv"
    return 5
  fi

  local tv_info="" tv_ver="" tv_dig="" tv_img=""
  tv_info="$(python3 -c '
import os, sys
from pathlib import Path
bin_dir, harness_cur = sys.argv[1], sys.argv[2]
if bin_dir not in sys.path:
    sys.path.insert(0, bin_dir)
from _lint import front
raizes = {"platafirma-harness": Path(harness_cur)} if os.path.isdir(harness_cur) else None
try:
    tv = front.ler_taipa_versao(raizes=raizes)
except (front.ErroListaConsumidores, OSError) as exc:
    print(f"ERRO\t{exc}")
    sys.exit(0)
print(f"OK\t{tv.imagem}\t{tv.versao}\t{tv.digest}")
' "$bin_dir" "$harness_cur" 2>/dev/null || true)"

  local taipa_img="" taipa_ver="$ver_arv"
  local tv_status="${tv_info%%$'\t'*}"
  if [ "$tv_status" = "OK" ]; then
    IFS=$'\t' read -r _ tv_img tv_ver tv_dig <<<"$tv_info"
    if [ "$tv_ver" = "$ver_arv" ]; then
      if [ "$tv_dig" != "$digest_local" ]; then
        local repo_digs=""
        repo_digs="$(docker image inspect --format '{{range .RepoDigests}}{{.}} {{end}}' "platafirma/ui:$ver_arv" 2>/dev/null || true)"
        case " $repo_digs " in
          *"@$tv_dig "*) ;;
          *)
            STACK_FALHOU="taipa-copias"
            STACK_MOTIVO="digest em registro/taipa-versao.json ($tv_dig) diverge da imagem local platafirma/ui:$ver_arv ($digest_local)"
            printf 'taipa:     ERRO — %s\n' "$STACK_MOTIVO" >&2
            return 5
            ;;
        esac
      fi
      taipa_img="${tv_img}:${tv_ver}@${tv_dig}"
      taipa_ver="$tv_ver"
    else
      taipa_img="platafirma/ui:${ver_arv}@${digest_local}"
      taipa_ver="$ver_arv"
      printf 'taipa:     platafirma-ui %s tem versão %s e o registro está em %s; reconstruindo cópias com %s — o registro se alinha no fim desta promoção\n' \
        "${sha:0:7}" "$ver_arv" "$tv_ver" "$taipa_img"
    fi
  else
    taipa_img="platafirma/ui:${ver_arv}@${digest_local}"
    taipa_ver="$ver_arv"
    printf 'taipa:     AVISO — registro/taipa-versao.json indisponível (%s); reconstruindo cópias com imagem local %s\n' \
      "${tv_info#ERRO$'\t'}" "$taipa_img" >&2
  fi

  local st_c serv_c cid_c running_id rc_c errf outf cmd_retomar trecho_err imagem_guardada motivo_c
  local limite_s="${PF_TROCA_TEMPO_MAX_S:-}"
  errf="$(mktemp)"; outf="$(mktemp)"
  while IFS=$'\t' read -r st_c serv_c cid_c; do
    [ -n "$st_c" ] && [ -n "$serv_c" ] || continue
    if ! segurar_familia_da_stack "$st_c"; then
      exec 13>&-
      STACK_FALHOU="${st_c}/${serv_c}"
      STACK_MOTIVO="outra promoção segura a família de $st_c há mais de ${PF_PROMOCAO_ESPERA:-900}s; retomar: ops promover platafirma-ui ${sha:0:7} --reconstruir"
      STACKS_RESTANTES=("${STACKS_PROMOVER[@]}")
      rm -f "$errf" "$outf"
      return 5
    fi
    if motivo_c="$("$ajudante_bin" impedimento "$st_c" </dev/null)" && [ -n "$motivo_c" ]; then
      anunciar_pendente "$st_c/$serv_c" "cópia da Taipa $taipa_ver por refazer: $motivo_c"
      continue
    fi
    running_id="$(TAIPA_IMAGEM="$taipa_img" TAIPA_VERSAO="$taipa_ver" \
      "$ajudante_bin" compose "$st_c" ps -q --status running "$serv_c" 2>/dev/null || true)"
    rc_c=0
    : >"$outf"; : >"$errf"
    # A imagem se constrói com o serviço antigo ainda atendendo; só a cópia que mudou o recria.
    printf 'taipa:     %s/%s → construindo a cópia (%s)\n' "$st_c" "$serv_c" "$taipa_ver"
    cmd_retomar="TAIPA_IMAGEM='$taipa_img' TAIPA_VERSAO='$taipa_ver' $ajudante_bin compose $st_c build $serv_c"
    imagem_guardada="pf-copia-em-uso:${st_c}-${serv_c}"
    if [ -n "$running_id" ]; then
      running_id="${running_id%%$'\n'*}"
      _guardar_imagem_em_uso "$running_id" "$imagem_guardada" || true
    fi
    _compor_copia_taipa "$st_c" build "$serv_c" || rc_c=$?
    if [ "$rc_c" -eq 0 ] && [ -z "$running_id" ]; then
      printf 'taipa:     %s/%s parado — imagem construída, serviço não iniciado\n' "$st_c" "$serv_c"
    elif [ "$rc_c" -eq 0 ] && [ "${PF_STACK_RECRIAR:-0}" != "1" ] && _copia_inalterada "$running_id" "$imagem_guardada"; then
      printf 'taipa:     %s/%s com a cópia inalterada — serviço mantido de pé\n' "$st_c" "$serv_c"
      running_id=""
    elif [ "$rc_c" -eq 0 ]; then
      printf 'taipa:     %s/%s com a cópia mudada → recriando o serviço\n' "$st_c" "$serv_c"
      cmd_retomar="TAIPA_IMAGEM='$taipa_img' TAIPA_VERSAO='$taipa_ver' $ajudante_bin compose $st_c up -d --build --force-recreate --no-deps --wait $serv_c"
      _compor_copia_taipa "$st_c" up -d --no-build --force-recreate --no-deps --wait "$serv_c" || rc_c=$?
    fi
    docker image rm "$imagem_guardada" >/dev/null 2>&1 || true
    cat "$outf"
    cat "$errf" >&2
    if [ "$rc_c" -ne 0 ]; then
      STACK_FALHOU="${st_c}/${serv_c}"
      if [ "$rc_c" -eq 124 ]; then
        STACK_MOTIVO="tempo máximo (${limite_s}s) esgotado ao reconstruir cópia da Taipa ${st_c}/${serv_c}; retomar: ${cmd_retomar}"
      else
        trecho_err="$(tail -n 3 "$errf" 2>/dev/null || true)"
        STACK_MOTIVO="${trecho_err:+${trecho_err}; }retomar cópia: ${cmd_retomar}"
      fi
      STACKS_RESTANTES=("${STACKS_PROMOVER[@]}")
      printf 'taipa:     PROMOCAO PARCIAL — falha em %s/%s; retomar: %s (ou ops promover platafirma-ui %s --reconstruir)\n' \
        "$st_c" "$serv_c" "$cmd_retomar" "${sha:0:7}" >&2
      exec 13>&-
      rm -f "$errf" "$outf"
      return 5
    fi
    [ -z "$running_id" ] || STACKS_RECONSTRUIDAS+=("$st_c")
  done <<<"$copias"
  exec 13>&-
  rm -f "$errf" "$outf"
  return 0
}

publicar_pagina_erro_taipa() {  # $1=sha $2=ajudante_bin ; extrai página de erro da imagem taipa para a instância
  local sha="$1" ajudante_bin="$2"
  local imagem="platafirma/taipa:$sha"
  if ! docker image inspect "$imagem" >/dev/null 2>&1; then
    STACK_FALHOU="taipa-erro"
    STACK_MOTIVO="imagem $imagem ausente para extração da página de erro"
    printf 'taipa:     ERRO — %s\n' "$STACK_MOTIVO" >&2
    return 5
  fi
  local tmp_dir errf cid=""
  tmp_dir="$(mktemp -d)"
  errf="$(mktemp)"
  if ! cid="$(docker create "$imagem" 2>"$errf")"; then
    STACK_FALHOU="taipa-erro"
    STACK_MOTIVO="docker create $imagem falhou: $(tail -n 2 "$errf" 2>/dev/null | tr '\r\n' ' ')"
    printf 'taipa:     ERRO — %s\n' "$STACK_MOTIVO" >&2
    rm -rf "$tmp_dir" "$errf"
    return 5
  fi
  if ! docker cp "$cid:/usr/share/nginx/pf-erro/manifesto.json" "$tmp_dir/manifesto.json" >/dev/null 2>"$errf"; then
    docker rm -f "$cid" >/dev/null 2>&1 || true
    rm -rf "$tmp_dir" "$errf"
    printf 'taipa:     AVISO — imagem %s sem /usr/share/nginx/pf-erro/manifesto.json; preservando página de erro vigente na instância\n' "$imagem" >&2
    return 0
  fi
  if ! docker cp "$cid:/usr/share/nginx/pf-erro/." "$tmp_dir" >/dev/null 2>"$errf"; then
    STACK_FALHOU="taipa-erro"
    STACK_MOTIVO="docker cp de /usr/share/nginx/pf-erro/. falhou: $(tail -n 2 "$errf" 2>/dev/null | tr '\r\n' ' ')"
    printf 'taipa:     ERRO — %s\n' "$STACK_MOTIVO" >&2
    docker rm -f "$cid" >/dev/null 2>&1 || true
    rm -rf "$tmp_dir" "$errf"
    return 5
  fi
  docker rm -f "$cid" >/dev/null 2>&1 || true

  local arq
  local -a obrigatorios=(portao.html servidor.html indisponivel.html 504.html erro-hash.conf manifesto.json)
  for arq in "${obrigatorios[@]}"; do
    if [ ! -f "$tmp_dir/$arq" ] || [ ! -s "$tmp_dir/$arq" ]; then
      STACK_FALHOU="taipa-erro"
      STACK_MOTIVO="arquivo obrigatório ausente ou vazio em /usr/share/nginx/pf-erro/: $arq"
      printf 'taipa:     ERRO — %s\n' "$STACK_MOTIVO" >&2
      rm -rf "$tmp_dir" "$errf"
      return 5
    fi
  done

  local hash_linhas hash_linha
  hash_linhas="$(grep -c '' "$tmp_dir/erro-hash.conf" 2>/dev/null || echo 0)"
  hash_linha="$(tr -d '\r' < "$tmp_dir/erro-hash.conf")"
  if [ "$hash_linhas" -ne 1 ] || [[ ! "$hash_linha" =~ ^set\ \$pf_erro_style_hash\ \"\'sha256-[A-Za-z0-9+/=]{43,44}\'\"\;$ ]]; then
    STACK_FALHOU="taipa-erro"
    STACK_MOTIVO="erro-hash.conf fora do formato esperado"
    printf 'taipa:     ERRO — %s\n' "$STACK_MOTIVO" >&2
    rm -rf "$tmp_dir" "$errf"
    return 5
  fi

  local dest_dir="${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}/var/taipa/erro"
  if ! mkdir -p "$dest_dir" || ! chmod 0755 "$dest_dir"; then
    STACK_FALHOU="taipa-erro"
    STACK_MOTIVO="falha ao preparar diretório $dest_dir em modo 0755"
    printf 'taipa:     ERRO — %s\n' "$STACK_MOTIVO" >&2
    rm -rf "$tmp_dir" "$errf"
    return 5
  fi

  local tmp_dest
  for arq in "${obrigatorios[@]}"; do
    if ! tmp_dest="$(mktemp "$dest_dir/.${arq}.tmp.XXXXXX")"; then
      STACK_FALHOU="taipa-erro"
      STACK_MOTIVO="falha ao criar arquivo temporário em $dest_dir para $arq"
      printf 'taipa:     ERRO — %s\n' "$STACK_MOTIVO" >&2
      rm -rf "$tmp_dir" "$errf"
      return 5
    fi
    if ! cp "$tmp_dir/$arq" "$tmp_dest" || ! chmod 0644 "$tmp_dest" || ! mv -f "$tmp_dest" "$dest_dir/$arq"; then
      rm -f "$tmp_dest" 2>/dev/null || true
      STACK_FALHOU="taipa-erro"
      STACK_MOTIVO="falha ao gravar atomicamente $dest_dir/$arq"
      printf 'taipa:     ERRO — %s\n' "$STACK_MOTIVO" >&2
      rm -rf "$tmp_dir" "$errf"
      return 5
    fi
  done
  printf 'taipa:     página de erro publicada em %s (%s)\n' "$dest_dir" "${sha:0:7}"

  local gate_cid=""
  gate_cid="$("$ajudante_bin" compose taipa ps -q --status running gate-casa 2>/dev/null | head -n 1 || true)"
  if [ -n "$gate_cid" ] && docker inspect --format '{{range .Mounts}}{{println .Destination}}{{end}}' "$gate_cid" 2>/dev/null | grep -Fxq '/usr/share/nginx/html/erro'; then
    if ! docker exec "$gate_cid" nginx -t >"$errf" 2>&1; then
      cat "$errf" >&2
      STACK_FALHOU="taipa-erro"
      STACK_MOTIVO="nginx -t em gate-casa falhou após atualizar página de erro: $(tail -n 2 "$errf" 2>/dev/null | tr '\r\n' ' ')"
      rm -rf "$tmp_dir" "$errf"
      return 5
    fi
    if ! docker exec "$gate_cid" nginx -s reload >"$errf" 2>&1; then
      cat "$errf" >&2
      STACK_FALHOU="taipa-erro"
      STACK_MOTIVO="nginx -s reload em gate-casa falhou após atualizar página de erro: $(tail -n 2 "$errf" 2>/dev/null | tr '\r\n' ' ')"
      rm -rf "$tmp_dir" "$errf"
      return 5
    fi
    printf 'taipa:     gate-casa recarregado com o hash da página de erro (%s)\n' "${sha:0:7}"
  fi

  rm -rf "$tmp_dir" "$errf"
  return 0
}

# Lista os serviços de código próprio da composição, um por linha: são os que têm build. Banco e outras
# imagens de fora ficam de fora, porque não carregam código da casa.
_servicos_com_build() {  # $1=ajudante_bin $2=stack
  local composicao
  composicao="$("$1" compose "$2" config --format json)" || return 1
  python3 -c '
import json, sys
for nome, servico in sorted((json.load(sys.stdin).get("services") or {}).items()):
    if servico.get("build"):
        print(nome)
' <<<"$composicao"
}

# Reconstrói os serviços de código próprio de uma stack que sobe à mão (via=up) e recria os que
# estão de pé, sem tocar o banco dela, quando a promoção altera um dos caminhos que fazem a imagem.
# Aceita `stack` (todos os serviços com `build:` do compose) ou `stack/servico` (apenas o serviço).
reconstruir_servicos_de_codigo() {  # $1=stack[/servico] $2=sha $3=ajudante_bin $4=atual(ou vazio) $5..=caminhos que fazem a imagem
  local alvo_st="$1" sha="$2" ajudante_bin="$3" ant="$4"
  shift 4
  local stack="$alvo_st" serv_alvo=""
  if [[ "$alvo_st" == */* ]]; then
    stack="${alvo_st%%/*}"
    serv_alvo="${alvo_st#*/}"
  fi
  local -a caminhos=("$@")
  local rotulo="$stack:" em_fora=0 s_fora
  for s_fora in ${STACKS_FORA[@]+"${STACKS_FORA[@]}"}; do
    if [ "$s_fora" = "$stack" ]; then
      em_fora=1
      break
    fi
  done
  [ "$em_fora" -eq 1 ] || return 0

  local repo_esp="${repo_alvo:-${repo:-platafirma-core}}"
  local esp; esp="$(espelho_de "$repo_esp")"
  local precisa=0 mudou=""
  if [ "${PF_STACK_RECRIAR:-0}" = "1" ] || [ -z "$ant" ] || [ "$ant" = "$sha" ]; then
    precisa=1
  elif [ -d "$esp" ] && "$GIT" --git-dir="$esp" cat-file -e "$ant^{commit}" 2>/dev/null; then
    mudou="$("$GIT" --git-dir="$esp" diff --name-only "$ant" "$sha" -- "${caminhos[@]}" 2>/dev/null || true)"
    [ -z "$mudou" ] || precisa=1
  else
    precisa=1
  fi
  if [ "$precisa" -eq 0 ]; then
    printf '%-10s código da stack inalterado de %s a %s — serviços mantidos\n' "$rotulo" "${ant:0:7}" "${sha:0:7}"
    return 0
  fi

  local servicos serv running_id rc_e errf outf cmd_retomar trecho_err
  local limite_s="${PF_TROCA_TEMPO_MAX_S:-}"
  local -a lista=() prazo=() acao
  if [[ "$limite_s" =~ ^[1-9][0-9]*$ ]] && command -v timeout >/dev/null 2>&1; then
    prazo=(timeout "$limite_s")
  fi
  errf="$(mktemp)"; outf="$(mktemp)"
  if [ -n "$serv_alvo" ]; then
    lista=("$serv_alvo")
  else
    if ! servicos="$(_servicos_com_build "$ajudante_bin" "$stack" 2>"$errf")"; then
      cat "$errf" >&2
      STACK_FALHOU="$stack"
      STACK_MOTIVO="composição da stack $stack ilegível: $(tail -n 3 "$errf")"
      rm -f "$errf" "$outf"
      return 5
    fi
    mapfile -t lista <<<"$servicos"
  fi
  for serv in "${lista[@]}"; do
    [ -n "$serv" ] || continue
    rc_e=0
    running_id="$("$ajudante_bin" compose "$stack" ps -q --status running "$serv" 2>/dev/null || true)"
    if [ -n "$running_id" ]; then
      printf '%-10s %s/%s → reconstruindo e recriando (%s)\n' "$rotulo" "$stack" "$serv" "${sha:0:7}"
      acao=(up -d --build --force-recreate --no-deps --wait "$serv")
      cmd_retomar="ops subir instancia stack:$stack -d --build --force-recreate --no-deps $serv"
    else
      printf '%-10s %s/%s parado → reconstruindo imagem sem iniciar (%s)\n' "$rotulo" "$stack" "$serv" "${sha:0:7}"
      acao=(build "$serv")
      cmd_retomar="$ajudante_bin compose $stack build $serv"
    fi
    "${prazo[@]}" "$ajudante_bin" compose "$stack" "${acao[@]}" >"$outf" 2>"$errf" || rc_e=$?
    cat "$outf"
    cat "$errf" >&2
    if [ "$rc_e" -ne 0 ]; then
      STACK_FALHOU="$stack/$serv"
      if [ "$rc_e" -eq 124 ]; then
        STACK_MOTIVO="tempo máximo (${limite_s}s) esgotado ao reconstruir $stack/$serv; retomar: ${cmd_retomar}"
      else
        trecho_err="$(tail -n 3 "$errf" 2>/dev/null || true)"
        STACK_MOTIVO="${trecho_err:+${trecho_err}; }retomar: ${cmd_retomar}"
      fi
      rm -f "$errf" "$outf"
      return 5
    fi
  done
  rm -f "$errf" "$outf"
  return 0
}

promover_stacks() {  # $1=sha ; usa STACKS_PROMOVER; devolve 0 ou o nome da stack que recusou em STACK_FALHOU
  local sha="$1" repo_alvo="${2:-${repo:-}}" s idx=0
  STACK_FALHOU=""
  STACKS_RESTANTES=()
  STACKS_DE_PE=()
  SERVICOS_FORA_DO_AR=()
  tempo_etapa "stacks"
  separar_stacks_impedidas "$sha"
  local ajudante_bin; ajudante_bin="$(achar_deploy)"
  if [ "${#STACKS_PROMOVER[@]}" -eq 0 ] && [ "$repo_alvo" != "platafirma-ui" ] && [ "$repo_alvo" != "platafirma-core" ] && [ "$repo_alvo" != "platafirma-conhecimento" ]; then
    return 0
  fi
  if [ -z "$ajudante_bin" ]; then
    printf 'release: dependência ausente: ajudante bin/_release/stack não encontrado e a família tem stacks (%s)\n' "${STACKS_PROMOVER[*]}" >&2
    return 3
  fi
  local errf outf; errf="$(mktemp)"; outf="$(mktemp)"
  local rc_dep limite_s="${PF_TROCA_TEMPO_MAX_S:-}"
  for s in "${STACKS_PROMOVER[@]}"; do
    printf 'stack:     %s → bin/_release/stack promover %s %s\n' "$s" "$s" "${sha:0:7}"
    rc_dep=0
    if [[ "$limite_s" =~ ^[1-9][0-9]*$ ]] && command -v timeout >/dev/null 2>&1; then
      timeout "$limite_s" "$ajudante_bin" promover "$s" "$sha" >"$outf" 2>"$errf" || rc_dep=$?
    else
      "$ajudante_bin" promover "$s" "$sha" >"$outf" 2>"$errf" || rc_dep=$?
    fi
    cat "$outf"
    cat "$errf" >&2
    colher_servicos_fora_do_ar "$outf"
    if [ "$rc_dep" -ne 0 ]; then
      STACK_FALHOU="$s"
      if [ "$rc_dep" -eq 124 ]; then
        STACK_MOTIVO="tempo máximo (${limite_s}s) esgotado durante a convergência da stack $s"
      else
        STACK_MOTIVO="$(tail -n 3 "$errf" 2>/dev/null || true)"
      fi
      STACKS_RESTANTES=("${STACKS_PROMOVER[@]:$idx}")
      rm -f "$errf" "$outf"
      return 5
    fi
    if ! grep -q "nada ligado" "$outf"; then
      STACKS_DE_PE+=("$s")
    fi
    idx=$((idx + 1))
  done
  rm -f "$errf" "$outf"
  abrir_incidentes_fora_do_ar "$repo_alvo" "$sha"
  if [ "$repo_alvo" = "platafirma-ui" ]; then
    publicar_pagina_erro_taipa "$sha" "$ajudante_bin" || return $?
    reconstruir_copias_taipa "$sha" "$ajudante_bin" || return $?
  fi
  if [ "$repo_alvo" = "platafirma-core" ]; then
    # Na stack de eventos, fazem a imagem o código, a composição, os contratos embutidos nela (2026.2108.dt)
    # e a biblioteca de validação de token.
    reconstruir_servicos_de_codigo eventos "$sha" "$ajudante_bin" "${3:-${atual:-}}" \
      "deploy/eventos/servico/" "deploy/eventos/docker-compose.yml" \
      "registros/esquemas/" "registros/familias/" "acesso/validacao_de_token/" || return $?
    # Na stack de telemetria, só a API tem código próprio: sem isto, a promoção que o mudava terminava com
    # sucesso e o contêiner seguia na revisão anterior.
    reconstruir_servicos_de_codigo telemetria "$sha" "$ajudante_bin" "${3:-${atual:-}}" \
      "deploy/telemetria/servico/" "deploy/telemetria/docker-compose.yml" || return $?
  fi
  if [ "$repo_alvo" = "platafirma-conhecimento" ]; then
    # Na stack do acervo (via=up), a API e a guarda têm imagem própria: sem isto, a promoção que muda o
    # código do acervo termina com sucesso deixando o contêiner na revisão anterior.
    reconstruir_servicos_de_codigo acervo/acervo "$sha" "$ajudante_bin" "${3:-${atual:-}}" \
      "acervo/servico/" "ofertas/api/acervo.yaml" "acervo/docker-compose.yml" || return $?
    reconstruir_servicos_de_codigo acervo/acervo-balde "$sha" "$ajudante_bin" "${3:-${atual:-}}" \
      "acervo/balde/" || return $?
  fi
  return 0
}

# O restart da porta é deste verbo (spec_release §2: `promover` agenda o restart fora do
# próprio processo). A rev 5 o entregara ao observador pf-porta-watch (unit .path --user
# sobre current); em 15/09 ele não disparou em 2 de 2 promoções — current trocado, porta
# servindo o código anterior, ninguém avisado. O motivo da rev 5 (systemd-run sem bus; o
# restart matando a conexão que emitiu o promover) já tem cura na casa: `infra restart
# porta` despacha destacado e a chamada que o emite volta antes do restart (medido 15/09
# pela porta). Chamado por último, depois de tudo relatado. PF_RELEASE_PORTA=0 desliga.
_reiniciar_coleta_pesquisa() {  # $1=repo $2=sha $3=atual
  local repo="$1" sha="${2:-}" atual="${3:-}"
  local precisa=0
  # O serviço pf-coleta-pesquisa carrega módulos de current/harness; se não
  # reiniciar quando a árvore do harness troca, o expurgo remove a revisão
  # antiga sob o processo vivo e leituras relativas a __file__ quebram (dt-1897).
  if [ -n "${PF_COLETA_OPS_CMD:-}" ] || [ -d "$PROD_RAIZ/$repo/$sha/pesquisa" ] || [ -d "$PROD_RAIZ/$repo/$sha/venvs/coleta" ]; then
    precisa=1
  fi
  [ "$precisa" -eq 1 ] || return 0
  if [ "${PF_RELEASE_COLETA_PESQUISA:-1}" = "0" ]; then
    printf 'pesquisa:  restart desligado (PF_RELEASE_COLETA_PESQUISA=0) — reinicie com: ops reiniciar pf-coleta-pesquisa\n'
    return 0
  fi
  local -a cmd_ops=(sudo -n /usr/local/libexec/platafirma/coleta-ops)
  if [ -n "${PF_COLETA_OPS_CMD:-}" ]; then
    read -r -a cmd_ops <<<"$PF_COLETA_OPS_CMD"
  elif [ "$(systemctl show -p LoadState --value pf-coleta-pesquisa.service 2>/dev/null)" = "not-found" ]; then
    anunciar_pendente "coleta" "serviço não reiniciado: pf-coleta-pesquisa.service não está instalado nesta máquina"
    return 0
  fi
  local out_ops="" rc_ops=0
  out_ops="$("${cmd_ops[@]}" reiniciar pf-coleta-pesquisa.service 2>&1)" || rc_ops=$?
  if [ "$rc_ops" -ne 0 ]; then
    printf 'release: erro: falha ao reiniciar pf-coleta-pesquisa.service via coleta-ops (exit %s): %s\n' \
      "$rc_ops" "$(tail -n 1 <<<"$out_ops")" >&2
    exit 5
  fi
  local url="${PF_PESQUISA_SAUDE_URL:-http://10.250.0.2:8890/saude}"
  local max_tentativas=6 espera_s=2 prazo_http=30
  local tentativa=1 body="" rc_http=0 parsed="" versao_servida=""
  while [ "$tentativa" -le "$max_tentativas" ]; do
    body=""
    rc_http=0
    if command -v curl >/dev/null 2>&1; then
      body="$(curl -sf --max-time "$prazo_http" "$url" 2>/dev/null)" || rc_http=$?
    elif command -v python3 >/dev/null 2>&1; then
      body="$(python3 -c 'import sys, urllib.request; r = urllib.request.urlopen(sys.argv[1], timeout=int(sys.argv[2])); sys.stdout.write(r.read().decode("utf-8", "replace"))' "$url" "$prazo_http" 2>/dev/null)" || rc_http=$?
    else
      printf 'release: erro: nem curl nem python3 disponíveis para conferir saúde de pf-coleta-pesquisa em %s\n' "$url" >&2
      exit 5
    fi
    if [ "$rc_http" -eq 0 ] && [ -n "$body" ]; then
      parsed="$(python3 -c 'import json, sys
try:
    d = json.loads(sys.stdin.read())
except Exception:
    sys.exit(1)
if not isinstance(d, dict):
    sys.exit(1)
v = d.get("versao")
print(v.strip() if isinstance(v, str) else "")
' <<<"$body" 2>/dev/null)" && {
        versao_servida="$parsed"
        if [ "$versao_servida" = "$sha" ]; then
          printf 'pesquisa:  confirmada em %s (%s)\n' "${sha:0:7}" "$url"
          return 0
        fi
        printf 'release: erro: versão servida por pf-coleta-pesquisa (%s) difere da promovida (%s) em %s\n' \
          "${versao_servida:-ausente}" "$sha" "$url" >&2
        exit 5
      }
    fi
    if [ "$tentativa" -lt "$max_tentativas" ]; then
      sleep "$espera_s"
    fi
    tentativa=$(( tentativa + 1 ))
  done
  printf 'release: erro: pf-coleta-pesquisa não respondeu em %s após %s tentativas (servida: indisponível; esperada: %s)\n' \
    "$url" "$max_tentativas" "$sha" >&2
  exit 5
}

_reiniciar_leitor_escritor() {
  # Política 0007: claudinho, pf-leitor e pf-escritor são contas internas do mesmo sandbox;
  # os daemons rodam direto de /opt/platafirma/current e reiniciam na promoção pela regra estreita de sudoers.
  if [ "${PF_RELEASE_LEITOR_ESCRITOR:-1}" != "1" ]; then
    printf 'leitor-escritor: restart desligado (PF_RELEASE_LEITOR_ESCRITOR=0) — reinicie com: sudo systemctl restart leitor.service escritor.service\n'
    return 0
  fi
  local rc_le=0 out_le=""
  local -a cmd_sys_le=(sudo -n /usr/bin/systemctl)
  if [ -n "${PF_SYSTEMCTL_ROOT:-}" ]; then
    cmd_sys_le=("$PF_SYSTEMCTL_ROOT")
  fi
  out_le="$("${cmd_sys_le[@]}" restart leitor.service escritor.service 2>&1)" || rc_le=$?
  if [ "$rc_le" -ne 0 ]; then
    printf 'release: erro: falha ao reiniciar leitor.service e escritor.service (exit %s): %s\n' "$rc_le" "$(tail -n 1 <<<"$out_le")" >&2
    exit 5
  fi
  printf 'leitor-escritor: leitor.service e escritor.service reiniciados\n'
  return 0
}

# Recria, um a um, os serviços de código próprio que estão de pé na stack consumidora. O banco dela segue
# com o mesmo início. Falha vira aviso com o comando de retomada, sem desfazer a promoção.
_recriar_servicos_da_consumidora() {  # $1=ajudante_bin $2=stack
  local ajudante_bin="$1" st="$2" servicos serv de_pe errf
  local retomar="ops subir instancia stack:$st -d --no-build --force-recreate --no-deps"
  local -a lista=()
  errf="$(mktemp)"
  if ! servicos="$(_servicos_com_build "$ajudante_bin" "$st" 2>"$errf")"; then
    printf 'bibliotecas: AVISO — composição de %s ilegível, serviços no código anterior: %s; retomar: %s <serviço>\n' \
      "$st" "$(tail -n 3 "$errf" | tr '\n' ' ')" "$retomar" >&2
    rm -f "$errf"
    return 0
  fi
  mapfile -t lista <<<"$servicos"
  for serv in "${lista[@]}"; do
    [ -n "$serv" ] || continue
    if de_pe="$("$ajudante_bin" compose "$st" ps -q --status running "$serv" 2>"$errf")"; then
      [ -n "$de_pe" ] || continue
      if "$ajudante_bin" compose "$st" up -d --no-build --force-recreate --no-deps "$serv" >/dev/null 2>"$errf"; then
        printf 'bibliotecas: %s/%s recriado\n' "$st" "$serv"
        continue
      fi
    fi
    printf 'bibliotecas: AVISO — %s/%s segue no código anterior: %s; retomar: %s %s\n' \
      "$st" "$serv" "$(tail -n 3 "$errf" | tr '\n' ' ')" "$retomar" "$serv" >&2
  done
  rm -f "$errf"
  return 0
}

# Calcula, pelo diff entre atual e sha, as bibliotecas alteradas e as stacks que as importam, separadas por
# vírgula. Falha quando não dá para calcular, com a causa em CONSUMIDORAS_ERRO.
CONSUMIDORAS_BIBLIOTECAS=""
CONSUMIDORAS_STACKS=""
CONSUMIDORAS_SEM_DIFF=0
CONSUMIDORAS_ERRO=""
calcular_consumidoras_bibliotecas() {  # $1=repo $2=sha $3=atual
  local repo="$1" sha="${2:-}" atual="${3:-}" py script esp errf out="" rc=0
  script="$AQUI/_release/bibliotecas_importadas.py"
  py="$(_ops_python 2>/dev/null || true)"
  py="${py:-python3}"
  esp="$(espelho_de "$repo")"
  errf="$(mktemp)"
  out="$(PF_RELEASE_RAIZ="$PROD_RAIZ" PLATAFIRMA_INSTANCIA="$PLATAFIRMA_INSTANCIA" \
    PF_PROJECOES_DIR="$PROJECOES_DIR" \
    "$py" "$script" consumidoras-afetadas --repo "$repo" --sha "$sha" \
    ${atual:+--anterior "$atual"} --espelho "$esp" 2>"$errf")" || rc=$?
  local resumo_bib=""
  [ "$rc" -ne 0 ] || resumo_bib="$("$py" - "$out" <<'PY' 2>"$errf" || true
import json, sys
d = json.loads(sys.argv[1])
bibs = ",".join(str(b) for b in (d.get("bibliotecas_alteradas") or []))
sts = ",".join(str(s) for s in (d.get("stacks_consumidoras") or []))
ind = "1" if d.get("diff_indisponivel") else "0"
print(f"{bibs}|{sts}|{ind}")
PY
)"
  CONSUMIDORAS_ERRO="$(tail -n 3 "$errf" | tr '\n' ' ')"
  rm -f "$errf"
  [ -n "$resumo_bib" ] || return 1
  IFS='|' read -r CONSUMIDORAS_BIBLIOTECAS CONSUMIDORAS_STACKS CONSUMIDORAS_SEM_DIFF <<<"$resumo_bib"
}

# 0 quando a revisão muda a porta: ela mora no repositório, ou importa biblioteca que mudou. É a conta que
# decide se a produção reinicia a porta. O leitor e o escritor rodam dentro da cópia dela. Na dúvida, muda.
porta_muda_com() {  # $1=repo $2=sha $3=atual
  case "$1" in
    platafirma-porta|platafirma-leitor-escritor) return 0 ;;
  esac
  calcular_consumidoras_bibliotecas "$@" || return 0
  [[ ",$CONSUMIDORAS_STACKS," == *,porta,* ]]
}

# Reinicia os serviços de pé das stacks que importam biblioteca alterada (regra 5231.r6).
PORTA_REINICIAR_POR_BIBLIOTECA=0
_reiniciar_consumidoras_bibliotecas() {  # $1=repo $2=sha $3=atual
  local repo="$1" sha="${2:-}" atual="${3:-}" bibs_csv stacks_csv diff_ind
  PORTA_REINICIAR_POR_BIBLIOTECA=0
  if ! calcular_consumidoras_bibliotecas "$repo" "$sha" "$atual"; then
    printf 'bibliotecas: AVISO — consumidoras de %s não calculadas, nenhuma reiniciada por biblioteca: %s\n' \
      "$repo" "$CONSUMIDORAS_ERRO" >&2
    return 0
  fi
  bibs_csv="$CONSUMIDORAS_BIBLIOTECAS" stacks_csv="$CONSUMIDORAS_STACKS" diff_ind="$CONSUMIDORAS_SEM_DIFF"
  if [ -z "$stacks_csv" ]; then
    if [ "$repo" = "$FAMILIA_BIN" ]; then
      printf 'bibliotecas: nenhuma biblioteca importada por outras stacks mudou — porta mantida\n'
    fi
    return 0
  fi
  local nota_diff=""
  [ "$diff_ind" = "1" ] && nota_diff=" (diff indisponível)"
  printf 'bibliotecas: alteradas (%s)%s — reiniciando serviço de pé de: %s\n' "$bibs_csv" "$nota_diff" "$stacks_csv"
  local st_cons
  IFS=',' read -ra _st_lista <<<"$stacks_csv"
  for st_cons in "${_st_lista[@]}"; do
    [ -n "$st_cons" ] || continue
    case "$st_cons" in
      porta)
        PORTA_REINICIAR_POR_BIBLIOTECA=1
        ;;
      leitor-escritor)
        if [ "${PROJECAO_ATIVADA:-0}" -ne 1 ] && [ "$repo" != "platafirma-leitor-escritor" ]; then
          _reiniciar_leitor_escritor
        fi
        ;;
      *)
        _recriar_servicos_da_consumidora "$AQUI/_release/stack" "$st_cons"
        ;;
    esac
  done
  return 0
}

reiniciar_porta() {
  # A tela sai antes do restart. O infra desta release agenda a porta para daqui a
  # 5 s: destacar sem adiar podia matar esta chamada antes do exit 0.
  tempo_resumir
  resumo_imprime
  local repo="$1" sha="${2:-}" atual="${3:-}"
  PORTA_REINICIAR_POR_BIBLIOTECA=0
  if [ "$repo" = "$FAMILIA_BIN" ]; then
    # Promover o harness converge clones e units, sem reiniciar a porta.
    local inst="$PLATAFIRMA_RELEASE/harness/deploy-harness/instalar" saida_i rc_i=0
    local xdg="${XDG_RUNTIME_DIR:-}" dbus="${DBUS_SESSION_BUS_ADDRESS:-}"
    if [ -n "$xdg" ] && [ -d "$xdg" ] && [ ! -O "$xdg" ]; then
      case "$dbus" in *"$xdg"*) dbus="" ;; esac
      xdg=""
    fi
    xdg="${xdg:-/run/user/$(id -u)}"
    dbus="${dbus:-unix:path=$xdg/bus}"
    if [ -x "$inst" ]; then
      saida_i="$(XDG_RUNTIME_DIR="$xdg" DBUS_SESSION_BUS_ADDRESS="$dbus" "$inst" 2>&1)" || rc_i=$?
      printf 'instalar:  %s\n' "$(grep -E '^resumo:' <<<"$saida_i" | tail -n 1)"
      # `impossivel` so de unit: o de ferramenta e PATH e medicao do ambiente, igual em toda promocao.
      grep -E '^ +((corrigido|divergente) |impossivel +[^ ]+\.(service|timer|socket|path) )' <<<"$saida_i" \
        | sed 's/^ */instalar:    /' >&2 || true
    else
      printf 'instalar:  AVISO — %s ausente ou sem execucao; clones e units nao foram convergidos\n' "$inst" >&2
    fi
    if command -v systemctl >/dev/null 2>&1; then
      XDG_RUNTIME_DIR="$xdg" DBUS_SESSION_BUS_ADDRESS="$dbus" \
        systemctl --user daemon-reload >/dev/null 2>&1 || true
    fi
    _reiniciar_coleta_pesquisa "$repo" "$sha" "$atual"
    if [ "${PROJECAO_ATIVADA:-0}" -eq 1 ]; then
      _reiniciar_leitor_escritor
    fi
    _reiniciar_consumidoras_bibliotecas "$repo" "$sha" "$atual"
    [ "${PORTA_REINICIAR_POR_BIBLIOTECA:-0}" -eq 1 ] || return 0
  elif [ "$repo" = "platafirma-leitor-escritor" ]; then
    _reiniciar_leitor_escritor
    _reiniciar_consumidoras_bibliotecas "$repo" "$sha" "$atual"
    [ "${PORTA_REINICIAR_POR_BIBLIOTECA:-0}" -eq 1 ] || return 0
  else
    if [ "${PROJECAO_ATIVADA:-0}" -eq 1 ]; then
      _reiniciar_leitor_escritor
    fi
    _reiniciar_consumidoras_bibliotecas "$repo" "$sha" "$atual"
  fi
  # A porta reinicia com a familia em que mora (platafirma-porta) ou quando uma biblioteca
  # importada por stack:porta mudou nesta promoção, venha de que repositório vier (regra 5231.r6).
  [ "$repo" = "platafirma-porta" ] || [ "${PORTA_REINICIAR_POR_BIBLIOTECA:-0}" -eq 1 ] || return 0
  [ -e "$ATALHOS/porta" ] || return 0
  if [ "${PROMOVER_SEM_REINICIAR_PORTA:-0}" -eq 1 ]; then
    printf 'porta:     restart adiado (--sem-reiniciar-porta)\n'
    return 0
  fi
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload >/dev/null 2>&1 || true
  fi
  if [ "${PF_RELEASE_PORTA:-1}" != "1" ]; then
    printf 'porta:     restart desligado (PF_RELEASE_PORTA=0) — reinicie com: ops reiniciar porta\n'
    return 0
  fi
  local ops_bin out rc=0
  ops_bin="$(achar_verbo ops)"
  if [ -z "$ops_bin" ] && [ -x "$AQUI/ops" ]; then
    ops_bin="$AQUI/ops"
  fi
  if [ -z "$ops_bin" ]; then
    printf 'porta:     AVISO — ops não encontrado; a porta segue no código anterior até: ops reiniciar porta\n' >&2
    return 0
  fi
  # Sem XDG_RUNTIME_DIR (wrapper, runuser, cron) o infra não acha a unit --user e o restart não
  # acontece (medido 15/09). Definidos só quando ausentes; o infra repete a regra para quem o
  # chama direto. O restart segue destacado (systemd-run --user, dentro do infra).
  # Valor herdado de OUTRA conta (runuser/su sem -l leva o XDG de quem chamou, ex.
  # /run/user/0) também não serve: diretório que existe e não é desta conta é trocado, e o
  # DBUS que aponta para dentro dele sai junto. O infra do PATH pode ser o de uma release
  # velha, sem essa regra; por isso ela vale aqui também.
  local xdg="${XDG_RUNTIME_DIR:-}" dbus="${DBUS_SESSION_BUS_ADDRESS:-}"
  if [ -n "$xdg" ] && [ -d "$xdg" ] && [ ! -O "$xdg" ]; then
    case "$dbus" in *"$xdg"*) dbus="" ;; esac
    xdg=""
  fi
  xdg="${xdg:-/run/user/$(id -u)}"
  if { [ "$repo" = "platafirma-porta" ] || [ "${PORTA_REINICIAR_POR_BIBLIOTECA:-0}" -eq 1 ]; } && command -v systemctl >/dev/null 2>&1 && \
    XDG_RUNTIME_DIR="$xdg" DBUS_SESSION_BUS_ADDRESS="${dbus:-unix:path=$xdg/bus}" \
    systemctl --user cat porta-delegacao.service >/dev/null 2>&1; then
    local out_del="" rc_del=0
    out_del="$(XDG_RUNTIME_DIR="$xdg" DBUS_SESSION_BUS_ADDRESS="${dbus:-unix:path=$xdg/bus}" \
      PF_SUJEITO="${PF_SUJEITO:-rotina:release}" \
      "$ops_bin" reiniciar porta-delegacao 2>&1 7>&- 8>&- 9>&- 10>&-)" || rc_del=$?
    if [ "$rc_del" -eq 0 ]; then
      printf 'delegacao: %s\n' "$(tail -n 1 <<<"$out_del")"
    else
      printf 'delegacao: AVISO — ops reiniciar porta-delegacao saiu %s: %s\n' \
        "$rc_del" "$(tail -n 1 <<<"$out_del")" >&2
    fi
  fi
  if { [ "$repo" = "platafirma-porta" ] || [ "${PORTA_REINICIAR_POR_BIBLIOTECA:-0}" -eq 1 ]; } && command -v systemctl >/dev/null 2>&1 && \
    XDG_RUNTIME_DIR="$xdg" DBUS_SESSION_BUS_ADDRESS="${dbus:-unix:path=$xdg/bus}" \
    systemctl --user cat porta-cadeirinha-senior.service >/dev/null 2>&1; then
    local out_senior="" rc_senior=0
    out_senior="$(XDG_RUNTIME_DIR="$xdg" DBUS_SESSION_BUS_ADDRESS="${dbus:-unix:path=$xdg/bus}" \
      PF_SUJEITO="${PF_SUJEITO:-rotina:release}" \
      "$ops_bin" reiniciar porta-cadeirinha-senior 2>&1 7>&- 8>&- 9>&- 10>&-)" || rc_senior=$?
    if [ "$rc_senior" -eq 0 ]; then
      printf 'senior:    %s\n' "$(tail -n 1 <<<"$out_senior")"
    else
      printf 'senior:    AVISO — ops reiniciar porta-cadeirinha-senior saiu %s: %s\n' \
        "$rc_senior" "$(tail -n 1 <<<"$out_senior")" >&2
    fi
  fi
  if { [ "$repo" = "platafirma-porta" ] || [ "${PORTA_REINICIAR_POR_BIBLIOTECA:-0}" -eq 1 ]; } && command -v systemctl >/dev/null 2>&1 && \
    XDG_RUNTIME_DIR="$xdg" DBUS_SESSION_BUS_ADDRESS="${dbus:-unix:path=$xdg/bus}" \
    systemctl --user cat porta-telas.service >/dev/null 2>&1; then
    local out_telas="" rc_telas=0
    out_telas="$(XDG_RUNTIME_DIR="$xdg" DBUS_SESSION_BUS_ADDRESS="${dbus:-unix:path=$xdg/bus}" \
      PF_SUJEITO="${PF_SUJEITO:-rotina:release}" \
      "$ops_bin" reiniciar porta-telas 2>&1 7>&- 8>&- 9>&- 10>&-)" || rc_telas=$?
    if [ "$rc_telas" -eq 0 ]; then
      printf 'telas:     %s\n' "$(tail -n 1 <<<"$out_telas")"
    else
      printf 'telas:     AVISO — ops reiniciar porta-telas saiu %s: %s\n' \
        "$rc_telas" "$(tail -n 1 <<<"$out_telas")" >&2
    fi
  fi
  local porta_inicio_antes=""
  if command -v systemctl >/dev/null 2>&1; then
    porta_inicio_antes="$(XDG_RUNTIME_DIR="$xdg" DBUS_SESSION_BUS_ADDRESS="${dbus:-unix:path=$xdg/bus}" \
      systemctl --user show -p ActiveEnterTimestampMonotonic --value porta.service 2>/dev/null || true)"
  fi
  out="$(XDG_RUNTIME_DIR="$xdg" DBUS_SESSION_BUS_ADDRESS="${dbus:-unix:path=$xdg/bus}" \
    PF_SUJEITO="${PF_SUJEITO:-rotina:release}" \
    "$ops_bin" reiniciar porta 2>&1 7>&- 8>&- 9>&- 10>&-)" || rc=$?
  if [ "$rc" -eq 0 ]; then
    mkdir -p "$PONTOS"
    {
      printf 'agendado_em=%s\n' "$(date +%s)"
      printf 'porta_inicio=%s\n' "$porta_inicio_antes"
    } > "$PONTOS/.porta.reinicio_pendente"
    printf 'porta:     %s\n' "$(tail -n 1 <<<"$out")"
  else
    printf 'porta:     AVISO — ops reiniciar porta saiu %s: %s\n' "$rc" "$(tail -n 1 <<<"$out")" >&2
  fi
  return 0
}

# Abertura lê a casa por lib/abertura.

# gate de promocao (mapa: `conferir` e o gate de infra/promocao-de-mudanca). A familia
# que serve verbos so troca current se cada verbo que a rev MUDOU (bin/<verbo> ou bin/_<verbo>/,
# em relacao ao current) passa em `conferir verbo` medido no checkout ja materializado. Conformacao
# e para frente: verbo que a rev nao tocou carrega o debito que ja carregava e nao
# segura a promocao. Mede com o conferir da propria rev, PF_CONFERIR_ORIGEM=0 (o checkout E o
# repo; origem nao mede nada ali). Divergencia e politica: exit 4, current intacto.
gate_conferir_verbo() {  # $1=repo $2=sha_candidato $3=sha_atual(ou vazio)
  tempo_etapa "conferências"
  local repo="$1" sha="$2" atual="$3" esp arvore
  [ "$repo" = "$FAMILIA_BIN" ] || return 0
  esp="$(espelho_de "$repo")"; arvore="$PROD_RAIZ/$repo/$sha"
  if [ ! -d "$arvore/lib/verificador" ]; then
    printf 'gate:      rev %s nao traz lib/verificador — anterior ao gate; nada medido\n' "${sha:0:7}"
    return 0
  fi
  if [ -z "$atual" ]; then
    printf 'gate:      familia sem current — sem base para dizer o que a rev mudou; nada medido\n'
    return 0
  fi
  local caminho nome verbos=() v
  while IFS= read -r caminho; do
    caminho="${caminho#bin/}"
    nome="${caminho%%/*}"
    nome="${nome#_}"
    [ -n "$nome" ] || continue
    [ -f "$arvore/bin/$nome" ] || continue      # sub-ato de verbo apagado, ou arquivo solto
    for v in "${verbos[@]}"; do [ "$v" = "$nome" ] && continue 2; done
    verbos+=("$nome")
  done < <("$GIT" --git-dir="$esp" diff --name-only "$atual" "$sha" -- bin 2>/dev/null)
  if [ "${#verbos[@]}" -eq 0 ]; then
    printf 'gate:      %s → %s nao muda verbo nenhum em bin/ — nada a medir\n' "${atual:0:7}" "${sha:0:7}"
    return 0
  fi
  printf 'gate:      conferir verbo na rev %s para o que ela mudou: %s\n' "${sha:0:7}" "${verbos[*]}"
  local rc=0 reprovados=() py_gate="$PROD_RAIZ/current/venv/harness/bin/python"
  [ -x "$py_gate" ] || py_gate="python3"
  for v in "${verbos[@]}"; do
    rc=0
    PF_PROD_RAIZ="$PROD_RAIZ" PF_BIN_DIR="$arvore/bin" PF_HARNESS_DIR="$arvore" \
      PYTHONPATH="$arvore/lib${PYTHONPATH:+:$PYTHONPATH}" \
      "$py_gate" -m verificador ops verificar instancia "verbo:$v" --regua checklist:declarado --json >/dev/null || rc=$?
    [ "$rc" -eq 0 ] || reprovados+=("$v")
  done
  if [ "${#reprovados[@]}" -gt 0 ]; then
    printf 'release: recusa: rev %s reprova em conferir verbo: %s — current segue em %s; corrija o cabecalho (capacidade vigente: busca listar capacidade) e promova de novo\n' \
      "${sha:0:7}" "${reprovados[*]}" "${atual:0:7}" >&2
    return 4
  fi
  printf 'gate:      verde\n'
  return 0
}

# Portao de configuracao da porta:
# ao promover platafirma-core, valida o schema de deploy/armario-de-chaves.yaml e
# deploy/porta/conector-do-tunel.yaml da rev candidata, com o validador dela mesma.
# Os dois sao versionados no core (decisao do dono, 2026-11-21).
gate_conferir_configuracao_porta() {  # $1=repo $2=sha_candidato $3=sha_atual(ou vazio)
  tempo_etapa "conferências"
  local repo="$1" sha="$2" atual="$3" arvore py_porta py_path_porta conector_arq armario_arq alvos=()
  [ "$repo" = "platafirma-porta" ] || [ "$repo" = "platafirma-core" ] || return 0
  arvore="$PROD_RAIZ/$repo/$sha"
  py_porta=""
  if [ "$repo" = "platafirma-porta" ]; then
    local _v
    for _v in "${VENVS_PRONTOS[@]}"; do
      case "$_v" in
        porta-*)
          if [ -x "$PROD_RAIZ/venv/$_v/bin/python" ]; then
            py_porta="$PROD_RAIZ/venv/$_v/bin/python"
            break
          fi
          ;;
      esac
    done
  fi
  [ -n "$py_porta" ] || py_porta="${PF_PORTA_PYTHON:-$PROD_RAIZ/current/venv/porta/bin/python}"
  [ -x "$py_porta" ] || py_porta="python3"
  if [ -f "$arvore/porta/configuracao.py" ]; then
    py_path_porta="$arvore"
  elif [ "$repo" = "platafirma-core" ] && [ -f "$PROD_RAIZ/current/porta/porta/configuracao.py" ]; then
    py_path_porta="$PROD_RAIZ/current/porta"
  else
    return 0
  fi
  armario_arq="$arvore/deploy/armario-de-chaves.yaml"
  [ -f "$armario_arq" ] || armario_arq="$PROD_RAIZ/current/core/deploy/armario-de-chaves.yaml"
  conector_arq="$arvore/deploy/conector-do-tunel.yaml"
  [ -f "$conector_arq" ] || conector_arq="$arvore/deploy/porta/conector-do-tunel.yaml"
  if [ "$repo" = "platafirma-core" ] && [ ! -f "$arvore/porta/configuracao.py" ]; then
    alvos=("armario:$armario_arq")
  else
    alvos=("armario:$armario_arq" "conector:$conector_arq")
  fi
  printf 'gate:      conferir configuracao da porta (armario e conector) na rev %s\n' "${sha:0:7}"
  local par tipo arq saida rc=0
  for par in "${alvos[@]}"; do
    tipo="${par%%:*}"
    arq="${par#*:}"
    rc=0
    saida="$(cd "$py_path_porta" && PYTHONPATH="$py_path_porta" "$py_porta" -m porta.configuracao validar "$tipo" "$arq" 2>&1)" || rc=$?
    if [ "$rc" -ne 0 ]; then
      printf 'release: recusa: rev %s reprova na configuracao da porta (%s): %s — current segue em %s\n' \
        "${sha:0:7}" "$tipo" "$saida" "$(curto_ou "$atual" '(nenhum)')" >&2
      return 4
    fi
  done
  local unit_porta="${PF_PORTA_UNIT:-$HOME/.config/systemd/user/porta.service}"
  if [ -f "$arvore/porta/app.py" ] && [ -r "$unit_porta" ]; then
    rc=0
    saida="$(cd "$arvore" && PYTHONPATH="$arvore" "$py_porta" - "$unit_porta" <<'PY' 2>&1
import importlib
import shlex
import sys
from pathlib import Path

unit_path = Path(sys.argv[1])
exec_line = None
for raw in unit_path.read_text(encoding="utf-8", errors="replace").splitlines():
    s = raw.strip()
    if s.startswith("ExecStart=") and not s.startswith(("#", ";")):
        exec_line = s.split("=", 1)[1].strip()
        break
if not exec_line:
    sys.stderr.write(f"ExecStart ausente em {unit_path}\n")
    raise SystemExit(1)

tokens = shlex.split(exec_line)
eh_factory = "--factory" in tokens
alvo = next((t for t in tokens[1:] if ":" in t and not t.startswith("-")), None)
if not alvo:
    sys.stderr.write(f"alvo ASGI nao encontrado em ExecStart={exec_line}\n")
    raise SystemExit(1)

mod_nome, attr_nome = alvo.split(":", 1)
mod = importlib.import_module(mod_nome)
ns = vars(mod)
if attr_nome not in ns:
    if not eh_factory and "__getattr__" in ns:
        sys.stdout.write(f"ok {alvo} (via __getattr__)\n")
        raise SystemExit(0)
    sys.stderr.write(
        f"porta.service chama {alvo} ({'factory' if eh_factory else 'atributo'}), "
        f"mas {mod_nome} na rev candidata nao expoe '{attr_nome}'; "
        f"converja a unit antes com sudo bash /opt/platafirma/current/porta/deploy/setup-ops.sh --so-units\n"
    )
    raise SystemExit(1)
if eh_factory and not callable(ns[attr_nome]):
    sys.stderr.write(f"{alvo} nao e chamavel (--factory)\n")
    raise SystemExit(1)
sys.stdout.write(f"ok {alvo}\n")
PY
    )" || rc=$?
    if [ "$rc" -ne 0 ]; then
      saida="${saida//$'\n'/ | }"
      printf 'release: recusa: rev %s reprova no contrato ExecStart da porta: %s — current segue em %s\n' \
        "${sha:0:7}" "$saida" "$(curto_ou "$atual" '(nenhum)')" >&2
      return 4
    fi
  fi
  if [ "$repo" = "platafirma-porta" ] && [ -f "$arvore/porta/despachar/entrada.py" ]; then
    local harness_dir="${PF_HARNESS_DIR:-$PROD_RAIZ/current/harness}"
    [ -d "$harness_dir/lib" ] || harness_dir="$(cd "$AQUI/.." && pwd)"
    rc=0
    saida="$(cd "$harness_dir" && PYTHONPATH="$arvore" "$py_porta" -c 'import porta.despachar.entrada' 2>&1)" || rc=$?
    if [ "$rc" -ne 0 ]; then
      printf 'release: recusa: rev %s reprova na importacao de porta.despachar.entrada sob o harness (%s): %s — current segue em %s\n' \
        "${sha:0:7}" "$harness_dir" "$saida" "$(curto_ou "$atual" '(nenhum)')" >&2
      return 4
    fi
  fi
  printf 'gate:      verde (armario, conector, ExecStart e porta.despachar.entrada)\n'
  return 0
}

gate_conferir_eventos_porta() {  # $1=repo $2=sha_candidato $3=sha_atual(ou vazio)
  local repo="$1" sha="$2" atual="$3" arvore porta_dir harness_lib saida rc=0
  [ "$repo" = "platafirma-porta" ] || [ "$repo" = "platafirma-harness" ] || return 0
  arvore="$PROD_RAIZ/$repo/$sha"
  if [ "$repo" = "platafirma-porta" ]; then
    porta_dir="$arvore"
    harness_lib="$PROD_RAIZ/current/harness/lib"
    [ -f "$harness_lib/oplog_extracao.py" ] || harness_lib="$AQUI/../lib"
  else
    porta_dir="$PROD_RAIZ/current/porta"
    harness_lib="$arvore/lib"
  fi
  [ -d "$porta_dir/porta" ] && [ -f "$harness_lib/oplog_extracao.py" ] || return 0
  printf 'gate:      conferir contrato eventos da porta vs oplog_extracao na rev %s\n' "${sha:0:7}"
  saida="$(PYTHONPATH="$harness_lib" python3 "$harness_lib/oplog_extracao.py" --conferir-porta "$porta_dir" 2>&1)" || rc=$?
  if [ "$rc" -ne 0 ]; then
    printf 'release: recusa: rev %s reprova no contrato de eventos da porta (oplog_extracao): %s — current segue em %s\n' \
      "${sha:0:7}" "$saida" "$(curto_ou "$atual" '(nenhum)')" >&2
    return 4
  fi
  printf '%s\n' "$saida"
  printf 'gate:      verde (eventos da porta mapeados em oplog_extracao)\n'
  return 0
}

# Estagio 1b da esteira: a MESMA suite que hooks/pre-push
# mede, no MESMO venv da chave, com o MESMO veredito memoizado por (hash da arvore,
# chave) — lib/venv.sh: caminho_veredito/ler_veredito/gravar_veredito. Se o push que
# trouxe esta rev ja foi medido, a promocao reaproveita sem rodar nada de novo. So se
# aplica a familia que serve verbos (FAMILIA_BIN); chave fixa "harness" (mesma razao
# do pre-push: nenhum arquivo de VERDES hoje precisa de outra).
# Gate de bloqueio nao interpreta (spec_ambiente-de-desenvolvimento §3): suite que nao se
# conseguiu medir sai 5 e BARRA, com o motivo nomeado; so sobe com a flag explicita
# --aceitar-suite-indisponivel, declarada no retorno. Em 26/09 a regra antiga ("nunca barra
# por ambiente") deixou a promocao subir sem suite: o uv tentava criar controle/.venv na
# arvore materializada, que e so leitura. O pre-push (comentario A2) segue so avisando.
# O gate mede o repositório inteiro, `teste rodar <familia> --portao
# --arvore`, e liga para toda família que tem chave com subárvore de teste no registro —
# não mais só platafirma-harness nem só a chave harness.
GATE_SUITE_STATUS=""; GATE_SUITE_DETALHE=""; GATE_SUITE_LOG=""
GATE_AMBIENTE_STATUS=""; GATE_AMBIENTE_SEGUNDOS=0; GATE_AMBIENTE_CHAVE=""

_espelhar_log_job_gate() {  # $1=log_dir $2=unit $3=log_job -> imprime chave log:release-gate/<unit>.log se copiado
  local log_dir="$1" unit="$2" log_job="$3" dest
  [ -n "$unit" ] && [ -n "$log_job" ] && [ -r "$log_job" ] || return 0
  dest="$log_dir/${unit}.log"
  if cp -f "$log_job" "$dest" 2>/dev/null; then
    printf 'log:release-gate/%s.log' "$unit"
  fi
}

_extrair_chave_log_teste() {  # $1=arquivo_saida -> imprime log:teste/<arq> da suíte vermelha (fallback: última saida inteira)
  local arq="$1" linha base em_vermelha=0 fallback=""
  [ -r "$arq" ] || return 0
  while IFS= read -r linha; do
    case "$linha" in
      'suite VERMELHA:'*) em_vermelha=1 ;;
      'suite VERDE:'*|'suite INDISPONIVEL:'*) em_vermelha=0 ;;
      'saida inteira: '*/var/log/teste/*)
        base="${linha##*/}"
        [ -n "$base" ] || continue
        if [ "$em_vermelha" -eq 1 ]; then
          printf 'log:teste/%s' "$base"
          return 0
        fi
        fallback="log:teste/$base"
        ;;
    esac
  done < "$arq"
  [ -n "$fallback" ] && printf '%s' "$fallback"
}

_resumo_reprovados_gate() {  # $1=saida [$2=log_job] -> imprime os testes reprovados (ou linha FAILED / suite VERMELHA)
  local saida="$1" log_job="${2:-}"
  local fontes=() f item linha out idx lim
  [ -r "$saida" ] && fontes+=("$saida")
  [ -n "$log_job" ] && [ -r "$log_job" ] && fontes+=("$log_job")
  [ "${#fontes[@]}" -gt 0 ] || return 0

  local itens=()
  for f in "${fontes[@]}"; do
    itens=()
    while IFS= read -r item; do
      item="${item//\"/\'}"
      [ -n "$item" ] && itens+=("$item")
    done < <(grep -E '^[[:space:]]*reprovado:' "$f" 2>/dev/null | sed 's/^[[:space:]]*reprovado:[[:space:]]*//' || true)
    if [ "${#itens[@]}" -gt 0 ]; then
      out="${itens[0]}"
      idx=1
      lim="${#itens[@]}"
      [ "$lim" -gt 5 ] && lim=5
      while [ "$idx" -lt "$lim" ]; do
        out="$out, ${itens[$idx]}"
        idx=$((idx + 1))
      done
      if [ "${#itens[@]}" -gt 5 ]; then
        out="$out (+$((${#itens[@]} - 5)))"
      fi
      printf '%s' "$out"
      return 0
    fi
  done
  for f in "${fontes[@]}"; do
    itens=()
    while IFS= read -r item; do
      item="${item//\"/\'}"
      [ -n "$item" ] && itens+=("$item")
    done < <(grep -E '^FAILED[[:space:]]+' "$f" 2>/dev/null | head -n 5 || true)
    if [ "${#itens[@]}" -gt 0 ]; then
      out="${itens[0]}"
      idx=1
      while [ "$idx" -lt "${#itens[@]}" ]; do
        out="$out, ${itens[$idx]}"
        idx=$((idx + 1))
      done
      printf '%s' "$out"
      return 0
    fi
  done
  for f in "${fontes[@]}"; do
    linha="$(grep -i 'failed' "$f" 2>/dev/null | head -n 1 || true)"
    linha="${linha//\"/\'}"
    [ -n "$linha" ] && { printf '%s' "$linha"; return 0; }
  done
  for f in "${fontes[@]}"; do
    linha="$(grep -E '^suite VERMELHA:' "$f" 2>/dev/null | head -n 1 || true)"
    linha="${linha//\"/\'}"
    [ -n "$linha" ] && { printf '%s' "$linha"; return 0; }
  done
}

# `release estado <familia>` mostra o ultimo veredito do gate (
# em andamento | passou | barrou <teste>) — gravado aqui, lido la. Chave do sha:
# gate de uma rev que nao chegou a vingar (ensaio, ou promocao que falhou antes do
# gate) nao se confunde com o gate da rev que de fato esta no ar.
gravar_ultimo_gate() {  # $1=repo $2=sha
  local repo="$1" sha="$2" tmp
  local arq="$PONTOS/$repo/ultimo-gate.json"  # "local a=$1 b=$a" nao ve o $a recem-declarado: precisa de outro local
  mkdir -p "$(dirname "$arq")" 2>/dev/null || true
  tmp="$(mktemp "$(dirname "$arq")/.tmp.XXXXXX" 2>/dev/null)" || return 0
  printf '{"sha": "%s", "suite": "%s", "detalhe": "%s", "ambiente": "%s", "quando": "%s"}\n' \
    "$sha" "$GATE_SUITE_STATUS" "$(printf '%s' "$GATE_SUITE_DETALHE" | tr -d '"\\')" \
    "$GATE_AMBIENTE_CHAVE" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$tmp" 2>/dev/null \
    && mv -f "$tmp" "$arq" 2>/dev/null
}

ler_ultimo_gate() {  # $1=repo $2=sha_no_ar ; imprime uma linha resumida, ou nada
  local repo="$1" sha_ar="$2"
  local arq="$PONTOS/$repo/ultimo-gate.json"
  [ -f "$arq" ] || return 0
  local gsha gsuite gdet
  gsha="$(sed -n 's/.*"sha"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$arq" 2>/dev/null | head -n 1)"
  gsuite="$(sed -n 's/.*"suite"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$arq" 2>/dev/null | head -n 1)"
  gdet="$(sed -n 's/.*"detalhe"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$arq" 2>/dev/null | head -n 1)"
  [ -n "$gsuite" ] || return 0
  local marca=""
  [ "$gsha" = "$sha_ar" ] || marca=" (medido numa rev que nao ficou no ar: ${gsha:0:7})"
  case "$gsuite" in
    verde) printf 'passou%s' "$marca" ;;
    vermelho) printf 'barrou: %s%s' "$gdet" "$marca" ;;
    *) printf '%s%s' "$gsuite" "$marca" ;;
  esac
}

# ---- estágio 4: fechamento da story é explícito pela cadeira (DT 1517) ----
# A entrega vai direto à main sem PR no GitHub; promover não busca PR nem tenta
# mover story para entregue. A cadeira executora fecha explicitamente via
# `tarefas mover <story> entregue`.
estagio_card() {  # $1=repo $2=sha_de(ou vazio) $3=sha_para
  printf 'card:      fechamento explícito pela cadeira (tarefas mover <story> entregue)\n'
  return 0
}


# NOTA: nao ha mais reversao automatica de current na recusa de
# stack. current e stack sao planos separados; stack que recusa vira incidente e o
# current fica onde o gate o pos. A volta deliberada e `release reverter <repo> <sha>`.

# ---- estagio 3: conferencia no ar -----------------------------------------------
# Cada stack que a promocao recriou passa por `conferir servico <stack>` do proprio sha
# (projeto do compose; procedencia = current). Container ainda subindo nao e vermelho:
# ate 6 tentativas, 3 s entre elas. Familia sem stack nao tem o que conferir aqui (os
# verbos ja foram medidos na rev pelo gate, e o servido e a mesma arvore).
# PF_RELEASE_CONFERENCIA_AR=<executavel>: gancho de teste que faz as vezes da conferencia
# (0 conforme, 1 vermelho, 5 nao olhou); a primeira linha que ele imprime vira o detalhe.
CONF_AR_DETALHE=""
conferir_no_ar_declarado() {  # $1=repo ; 0 se registro/venvs.json desta release declara conferir_no_ar: true
  local venvs="${PLATAFIRMA_VENVS:-$AQUI/../registro/venvs.json}"
  [ -r "$venvs" ] || return 1
  python3 - "$venvs" "$1" <<'PY' 2>/dev/null
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
sys.exit(0 if ((d.get("repositorios") or {}).get(sys.argv[2]) or {}).get("conferir_no_ar") is True else 1)
PY
}

# ---- retorno de promover numa tela ------------------------------------------------------
# Tela: veredito e estagio (linhas gate:/suite:), familia e sha de -> para (== / de: /
# current:), ambiente, venvs, card, a linha da volta e a alca do log. Recusa e parada vao
# ao stderr, como antes. O resto (docker build, conferir por extenso, atalhos, abertura,
# restart) fica no log.
PROMO_LOG=""; PROMO_VOLTA=""

# Duração das etapas da promoção. A conta só corre depois de tempo_ligar, que o ato promover chama: fora dele, tempo_etapa não faz nada.
# Cada etapa abre com tempo_etapa, que fecha a anterior e escreve a linha «tempo» dela. A etapa que se
# repete soma na primeira, como a fila da fatia de montar e a da fatia de trocar. tempo_resumir fecha a
# conta e escreve a linha «duração», uma vez, antes de a tela sair.
TEMPO_LIGADO=0; TEMPO_RESUMIDO=0; TEMPO_RESUMO=""
TEMPO_ABERTA=""; TEMPO_ABERTA_EM=0
TEMPO_NOMES=(); TEMPO_MS=()

_tempo_agora_ms() {
  local t="${EPOCHREALTIME:-}"
  if [ -n "$t" ]; then
    t="${t/[.,]/}"
    printf '%s' "${t%???}"
  else
    date +%s%3N
  fi
}

_tempo_legivel() {  # $1=milissegundos
  local ms="$1" s
  s=$(( ms / 1000 ))
  if [ "$s" -ge 60 ]; then
    printf '%dmin%02ds' "$(( s / 60 ))" "$(( s % 60 ))"
  else
    printf '%d,%d s' "$s" "$(( (ms % 1000) / 100 ))"
  fi
}

_tempo_somar() {  # $1=etapa $2=milissegundos
  local i
  for i in "${!TEMPO_NOMES[@]}"; do
    if [ "${TEMPO_NOMES[$i]}" = "$1" ]; then
      TEMPO_MS[i]=$(( TEMPO_MS[i] + $2 ))
      return 0
    fi
  done
  TEMPO_NOMES+=("$1"); TEMPO_MS+=("$2")
  return 0
}

_tempo_fechar() {
  [ -n "$TEMPO_ABERTA" ] || return 0
  local dur=$(( $(_tempo_agora_ms) - TEMPO_ABERTA_EM ))
  [ "$dur" -ge 0 ] || dur=0
  _tempo_somar "$TEMPO_ABERTA" "$dur"
  printf 'tempo:     %s — %s\n' "$TEMPO_ABERTA" "$(_tempo_legivel "$dur")"
  TEMPO_ABERTA=""
  return 0
}

tempo_etapa() {  # $1=etapa que começa agora
  [ "$TEMPO_LIGADO" -eq 1 ] || return 0
  [ "$TEMPO_RESUMIDO" -eq 0 ] || return 0
  [ "$TEMPO_ABERTA" != "$1" ] || return 0
  _tempo_fechar
  TEMPO_ABERTA="$1"
  TEMPO_ABERTA_EM="$(_tempo_agora_ms)"
  return 0
}

tempo_ligar() {  # $1=primeira etapa
  TEMPO_LIGADO=1
  tempo_etapa "$1"
}

tempo_resumir() {
  _tempo_fechar
  [ "$TEMPO_RESUMIDO" -eq 0 ] || return 0
  TEMPO_RESUMIDO=1
  [ "${#TEMPO_NOMES[@]}" -gt 0 ] || return 0
  local i total=0 partes=""
  for i in "${!TEMPO_NOMES[@]}"; do
    total=$(( total + TEMPO_MS[i] ))
    partes="${partes:+$partes · }${TEMPO_NOMES[$i]} $(_tempo_legivel "${TEMPO_MS[$i]}")"
  done
  TEMPO_RESUMO="$(_tempo_legivel "$total") — $partes"
  printf 'duração:   %s\n' "$TEMPO_RESUMO"
  return 0
}

# Uma linha por etapa fechada: milissegundos, tabulação e o nome dela.
_tempo_em_linhas() {
  local i
  for i in "${!TEMPO_NOMES[@]}"; do
    printf '%s\t%s\n' "${TEMPO_MS[$i]}" "${TEMPO_NOMES[$i]}"
  done
  return 0
}

# A fatia de montar guarda as etapas dela nos pontos da família, e a de trocar as põe antes das suas.
_tempo_guardar() {  # $1=arquivo $2=sha
  _tempo_fechar
  { printf 'sha=%s\n' "$2"; _tempo_em_linhas; } > "$1"
}

_tempo_retomar() {  # $1=arquivo $2=sha
  local arq="$1" ms nome i
  [ -f "$arq" ] || return 0
  [ "$(sed -n 's/^sha=//p' "$arq" | head -n 1)" = "$2" ] || return 0
  local -a nomes=("${TEMPO_NOMES[@]}") durs=("${TEMPO_MS[@]}")
  TEMPO_NOMES=(); TEMPO_MS=()
  while IFS=$'\t' read -r ms nome; do
    if [[ "$ms" =~ ^[0-9]+$ ]] && [ -n "$nome" ]; then
      _tempo_somar "$nome" "$ms"
    fi
  done < "$arq"
  for i in "${!nomes[@]}"; do
    _tempo_somar "${nomes[$i]}" "${durs[$i]}"
  done
  return 0
}

abrir_log_promover() {  # $1=repo
  [ "${PF_PROMOVER_VERBOSO:-0}" = 1 ] && return 0
  local dir="${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}/var/log/release-promover"
  mkdir -p "$dir" 2>/dev/null || return 0
  local arq; arq="$dir/$(date -u +%Y%m%dT%H%M%SZ)-$1-$$.log"
  : >"$arq" 2>/dev/null || return 0
  PROMO_LOG="$arq"
  exec 3>&1 4>&2 >>"$PROMO_LOG" 2>&1
  trap 'resumo_promover_term' TERM
  trap 'resumo_promover $?' EXIT
}

_promover_sair_limpo() {  # $1=exit
  local rc="$1"
  trap - EXIT
  fechar_reserva_promocao || true
  sair_da_fila_de_troca || true
  resumo_imprime || true
  exit "$rc"
}

resumo_promover_term() {
  printf 'release: aviso — processo interrompido por reinício da porta (SIGTERM); conferir com: ops listar arvore-da-release release; repetir é seguro\n' >&2
  resumo_promover 143
}

resumo_promover() {  # $1=exit
  local rc="$1"
  fechar_reserva_promocao || true
  sair_da_fila_de_troca || true
  resumo_imprime
  exit "$rc"
}

# Imprime a tela e devolve stdout/stderr ao chamador. Idempotente: a segunda chamada
# (o trap de EXIT depois de reiniciar_porta) nao faz nada.
# Complemento: espelho:/checkout:/stacks:/
# terceiro:/porta:/caminho: no whitelist abaixo — a mensagem so ia pro log, nunca pra tela,
# e testes que checavam essas linhas em $out ficavam vermelhos sem relacao com deploy/stack
# (test_release_lote2.sh casos 2 e 4, test_fechamento_3010_harness.sh caso 3).
resumo_imprime() {
  [ -n "$PROMO_LOG" ] || return 0
  local sha_final log="$PROMO_LOG"
  PROMO_LOG=""
  trap - EXIT
  exec 1>&3 2>&4 3>&- 4>&-
  PROMO_LOG="$log"
  [ -f "$PROMO_LOG" ] || { PROMO_LOG=""; return 0; }
  # grep sem casamento sai 1: com set -e/pipefail isso mataria o resumo e trocaria o exit
  { grep -E '^(== |de: |gate: |venv: |current: |no ar: |ambiente: |suite: |card: |deploy: |ensaio: |ensaio-dev: |já no ar: |espelho: |checkout: |stacks: |terceiro: |porta: |escritor: |leitor-escritor: |pesquisa: |expurgo: |projecoes: |vista-alcance: |pipelines: |ajuda: |posto: |release-ficha: |bibliotecas: |pendente: |fora do ar: |incidente: |duração: )' "$PROMO_LOG" \
      | grep -v 'NAO MEDIDA' | grep -vE '^posto:[[:space:]]*ERRO'; } || true
  # "release: /opt/..." e o eco do ajudante da stack, nao recusa: fica no log
  { grep -E '^(release: |ensaio-dev: |projecoes: |aviso: |vista-alcance: |pipelines: |ajuda: |varrido: |saida inteira: |caminho: |release-ficha:[[:space:]]*AVISO|bibliotecas:[[:space:]]*AVISO)|NAO MEDIDA|PROMOCAO|RETOMAR|^posto:[[:space:]]*ERRO' "$PROMO_LOG" \
      | grep -v '^release: /'; } >&2 || true
  printf 'log:       log:release-promover/%s\n' "$(basename "$PROMO_LOG")"
  sha_final="$(grep -E '^[0-9a-f]{40}$' "$PROMO_LOG" | tail -n 1)" || sha_final=""
  [ -z "$sha_final" ] || printf '%s\n' "$sha_final"
  PROMO_LOG=""
  return 0
}

# Segunda instrução do promover (#4504): sobe as stacks da família (e a porta de host quando
# aplicável) na implantação de desenvolvimento fora do tráfego, roda eventual gancho de guarda e
# derruba tudo ao fim da guarda salvo com `--manter`. Falha 4 -> saída 2 (guarda-recusou);
# falha 5 -> saída 5 (guarda-indeterminavel), sem tocar em `current`.
ensaiar_implantacao_desenvolvimento() {  # $1=repo $2=sha $3=atual $4=manter_dev
  tempo_etapa "cópia de desenvolvimento"
  local repo="$1" sha="$2" atual="$3" manter_dev="${4:-0}"
  local ajud st rc_decl=0 rc_dev=0 rc_guarda=0 tem_porta_host=0
  # Sem --manter, só sobe a cópia da stack que a revisão mudou.
  local -a manter_args=(--se-mudou) subidas=()
  [ "$manter_dev" -eq 1 ] && manter_args=(--manter)
  separar_stacks_impedidas "$sha"

  ajud="$(achar_deploy)"
  [ -n "$ajud" ] || ajud="$AQUI/_release/stack"

  _desmontar_subidas_dev() {
    [ "$manter_dev" -eq 0 ] || return 0
    local alvo_d
    for alvo_d in "${subidas[@]+"${subidas[@]}"}"; do
      "$ajud" derrubar-dev "$alvo_d" >/dev/null 2>&1 || true
    done
  }

  for st in "${STACKS_PROMOVER[@]+"${STACKS_PROMOVER[@]}"}"; do
    [ -x "$ajud" ] || {
      printf 'release: dependência ausente: ajudante bin/_release/stack (%s)\n' "$ajud" >&2
      return 3
    }
    rc_decl=0
    "$ajud" tem-declaracao-dev "$st" "$sha" >/dev/null 2>&1 || rc_decl=$?
    if [ "$rc_decl" -ne 0 ]; then
      if [ "${PF_EXIGIR_BLOCO_DEV:-0}" = "1" ]; then
        _desmontar_subidas_dev
        printf 'release: guarda-indeterminavel: stack %s sem bloco x-platafirma.desenvolvimento — current segue em %s\n' \
          "$st" "$(curto_ou "$atual" '(nenhum)')" >&2
        return 5
      fi
      printf 'ensaio-dev: stack %s ainda sem x-platafirma.desenvolvimento (transição pré-pipeline)\n' "$st"
      continue
    fi
    rc_dev=0
    "$ajud" subir-dev "$st" "$sha" "${manter_args[@]}" || rc_dev=$?
    [ "$rc_dev" -ne 10 ] || continue
    if [ "$rc_dev" -ne 0 ]; then
      _desmontar_subidas_dev
      if [ "$rc_dev" -eq 4 ]; then
        printf 'release: guarda-recusou: implantação de desenvolvimento de %s não ficou de pé — current segue em %s\n' \
          "$st" "$(curto_ou "$atual" '(nenhum)')" >&2
        return 2
      fi
      printf 'release: guarda-indeterminavel: implantação de desenvolvimento de %s sem veredito (saiu %s) — current segue em %s\n' \
        "$st" "$rc_dev" "$(curto_ou "$atual" '(nenhum)')" >&2
      return 5
    fi
    subidas+=("$st")
  done

  case "$repo" in
    platafirma-porta)
      if [ -f "$PROD_RAIZ/$repo/$sha/porta/app.py" ] || [ "${PF_EXIGIR_BLOCO_DEV:-0}" = "1" ]; then
        tem_porta_host=1
      else
        printf 'ensaio-dev: %s ainda sem porta/app.py (transição pré-pipeline)\n' "$repo"
      fi
      ;;
    platafirma-core)
      if [ -f "$PROD_RAIZ/$repo/$sha/porta/app.py" ] || [ -f "$ATALHOS/porta/porta/app.py" ]; then
        tem_porta_host=1
      fi
      ;;
    platafirma-harness|platafirma-leitor-escritor)
      if [ -f "$ATALHOS/porta/porta/app.py" ] || [ -f "$ATALHOS/core/porta/app.py" ] || [ "${PF_EXIGIR_BLOCO_DEV:-0}" = "1" ]; then
        tem_porta_host=1
      fi
      ;;
  esac

  if [ "$tem_porta_host" -eq 1 ] && [ "$manter_dev" -eq 0 ] && ! porta_muda_com "$repo" "$sha" "$atual"; then
    printf 'ensaio-dev: porta sem mudança na %s %s — a cópia de desenvolvimento não sobe\n' "$repo" "${sha:0:7}"
    tem_porta_host=0
  fi
  if [ "$tem_porta_host" -eq 1 ] && [ "${PF_PORTA_DEV:-1}" != "0" ]; then
    [ "$manter_dev" -eq 1 ] || manter_args=()
    [ -x "$ajud" ] || {
      _desmontar_subidas_dev
      printf 'release: dependência ausente: ajudante bin/_release/stack (%s)\n' "$ajud" >&2
      return 3
    }
    rc_dev=0
    "$ajud" subir-dev "$repo" "$sha" "${manter_args[@]+"${manter_args[@]}"}" || rc_dev=$?
    if [ "$rc_dev" -ne 0 ]; then
      _desmontar_subidas_dev
      if [ "$rc_dev" -eq 4 ]; then
        printf 'release: guarda-recusou: porta de desenvolvimento de %s não ficou de pé — current segue em %s\n' \
          "$repo" "$(curto_ou "$atual" '(nenhum)')" >&2
        return 2
      fi
      printf 'release: guarda-indeterminavel: porta de desenvolvimento de %s sem veredito (saiu %s) — current segue em %s\n' \
        "$repo" "$rc_dev" "$(curto_ou "$atual" '(nenhum)')" >&2
      return 5
    fi
    subidas+=("$repo")
  fi

  if [ -n "${PF_PROMOVER_GUARDA_CMD:-}" ]; then
    "$PF_PROMOVER_GUARDA_CMD" "$repo" "$sha" || rc_guarda=$?
  fi
  _desmontar_subidas_dev
  if [ "$rc_guarda" -ne 0 ]; then
    printf 'release: guarda-recusou: guarda da promoção reprovou %s %s — current segue em %s\n' \
      "$repo" "${sha:0:7}" "$(curto_ou "$atual" '(nenhum)')" >&2
    [ "$rc_guarda" -eq 5 ] && return 5
    return 2
  fi
  return 0
}

# ---- fatias montar/trocar, troca parcial e evento de fim da troca (story #4506) ----
TROCA_EVENTO_EXECUCAO_ID=""

_promover_salvar_estado_montar() {  # $1=repo $2=sha
  local repo="$1" sha="$2" dir="$PONTOS/$1" v
  mkdir -p "$dir"
  if [ -n "${PROJECAO_PENDENTE_DIGEST:-}" ]; then
    {
      printf 'sha=%s\n' "$sha"
      printf 'digest=%s\n' "$PROJECAO_PENDENTE_DIGEST"
      printf 'arvore=%s\n' "${PROJECAO_PENDENTE_ARVORE:-}"
    } > "$dir/projecao_pendente"
  else
    rm -f "$dir/projecao_pendente"
  fi
  if [ "${#VENVS_PRONTOS[@]}" -gt 0 ]; then
    {
      printf 'sha=%s\n' "$sha"
      for v in "${VENVS_PRONTOS[@]}"; do
        printf '%s\n' "$v"
      done
    } > "$dir/venvs_prontos"
  else
    rm -f "$dir/venvs_prontos"
  fi
  _tempo_guardar "$dir/tempos_montar" "$sha"
}

_promover_carregar_estado_montar() {  # $1=repo $2=sha
  local repo="$1" sha="$2" dir="$PONTOS/$1" sha_p="" linha
  if [ -f "$dir/projecao_pendente" ]; then
    sha_p="$(sed -n 's/^sha=//p' "$dir/projecao_pendente" | head -n 1)"
    if [ "$sha_p" = "$sha" ]; then
      PROJECAO_PENDENTE_DIGEST="$(sed -n 's/^digest=//p' "$dir/projecao_pendente" | head -n 1)"
      PROJECAO_PENDENTE_ARVORE="$(sed -n 's/^arvore=//p' "$dir/projecao_pendente" | head -n 1)"
    fi
  fi
  if [ -f "$dir/venvs_prontos" ]; then
    sha_p="$(sed -n 's/^sha=//p' "$dir/venvs_prontos" | head -n 1)"
    if [ "$sha_p" = "$sha" ]; then
      VENVS_PRONTOS=()
      while IFS= read -r linha; do
        [[ "$linha" == sha=* ]] || [ -z "$linha" ] && continue
        VENVS_PRONTOS+=("$linha")
      done < "$dir/venvs_prontos"
    fi
  fi
  _tempo_retomar "$dir/tempos_montar" "$sha"
}

_promover_limpar_estado_montar() {  # $1=repo
  rm -f "$PONTOS/$1/projecao_pendente" "$PONTOS/$1/venvs_prontos" "$PONTOS/$1/tempos_montar"
}

# ---- ficha única release:casa (regra 5231.r3, story #5240) ----
RELEASE_FICHA_DESFECHO=""
RELEASE_FICHA_MOTIVO=""
RELEASE_FICHA_STACKS_JSON="[]"

gravar_release_unica() {  # $1=repo $2=sha
  tempo_etapa "fechamento"
  local repo="$1" sha="$2" py script out="" rc=0
  RELEASE_FICHA_DESFECHO="concluida"
  RELEASE_FICHA_MOTIVO=""
  RELEASE_FICHA_STACKS_JSON="[]"
  [ "${PF_RELEASE_GRAVAR_FICHA:-1}" != "0" ] || return 0
  script="$AQUI/_release/gravar_release.py"
  [ -f "$script" ] || return 0
  py="$(_ops_python 2>/dev/null || command -v python3 2>/dev/null || true)"
  if [ -z "$py" ]; then
    RELEASE_FICHA_DESFECHO="linha-pendente"
    RELEASE_FICHA_MOTIVO="python3 indisponível para gravar release:casa"
    printf 'release-ficha: AVISO — %s\n' "$RELEASE_FICHA_MOTIVO" >&2
    return 0
  fi
  local err_rf err_det="" reconstruidas=""
  [ "${#STACKS_RECONSTRUIDAS[@]}" -eq 0 ] || reconstruidas="$(IFS=,; printf '%s' "${STACKS_RECONSTRUIDAS[*]}")"
  err_rf="$(mktemp)"
  out="$(PF_RELEASE_RAIZ="$PROD_RAIZ" PLATAFIRMA_INSTANCIA="$PLATAFIRMA_INSTANCIA" \
    PF_PROJECOES_DIR="$PROJECOES_DIR" PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
    "$py" "$script" --repo "$repo" --sha "$sha" --stacks "$STACKS_PEDIDAS" --reconstruidas "$reconstruidas" 2>"$err_rf")" || rc=$?
  err_det="$(tail -n 1 "$err_rf" 2>/dev/null | tr '\r\n' ' ' | sed 's/[[:space:]]*$//')"
  rm -f "$err_rf"
  if [ "$rc" -ne 0 ] || [ -z "$out" ]; then
    RELEASE_FICHA_DESFECHO="linha-pendente"
    RELEASE_FICHA_MOTIVO="falha ao executar gravar_release.py (exit $rc${err_det:+: $err_det})"
    printf 'release-ficha: AVISO — %s; reconcilia na próxima promoção\n' "$RELEASE_FICHA_MOTIVO" >&2
    return 0
  fi
  [ -z "$err_det" ] || printf 'release-ficha: AVISO — %s\n' "$err_det" >&2
  local resumo_linha="" estado_rf stacks_csv stacks_js motivo_rf
  resumo_linha="$("$py" - "$out" <<'PY' 2>/dev/null || true
import json, sys
d = json.loads(sys.argv[1])
stacks = [str(s) for s in (d.get("stacks") or []) if str(s).strip()]
mot = str(d.get("motivo") or "").replace("\t", " ").replace("\n", " ").strip()
print(f"{d.get('estado') or 'linha-pendente'}|{','.join(stacks)}|{json.dumps(stacks, ensure_ascii=False)}|{mot}")
PY
)"
  if [ -z "$resumo_linha" ]; then
    RELEASE_FICHA_DESFECHO="linha-pendente"
    RELEASE_FICHA_MOTIVO="saída ilegível de gravar_release.py"
    printf 'release-ficha: AVISO — %s; reconcilia na próxima promoção\n' "$RELEASE_FICHA_MOTIVO" >&2
    return 0
  fi
  IFS='|' read -r estado_rf stacks_csv stacks_js motivo_rf <<<"$resumo_linha"
  RELEASE_FICHA_DESFECHO="${estado_rf:-linha-pendente}"
  RELEASE_FICHA_MOTIVO="$motivo_rf"
  RELEASE_FICHA_STACKS_JSON="${stacks_js:-[]}"
  if [ "$RELEASE_FICHA_DESFECHO" = "concluida" ]; then
    [ -z "$stacks_csv" ] || printf 'release-ficha: golden de release:casa atualizado (stacks: %s)\n' "$stacks_csv"
  else
    printf 'release-ficha: AVISO — linha pendente em release:casa (%s); reconcilia na próxima promoção\n' "${RELEASE_FICHA_MOTIVO:-Olaria indisponível}" >&2
  fi
  return 0
}

# Emite o evento de implantação (`concluida`, `linha-pendente`, `falha-antes-da-troca` ou `troca-parcial`)
# no oplog como registro `evento: execucao`, lido por `ops ler execucao <chave>` (stories #4513 e #5240).
emitir_evento_fim_da_troca() {  # $1=repo $2=stack_ref $3=sha $4=desfecho [$5=stack_falhou] [$6=atual]
  local repo="$1" stack_ref="$2" sha="$3" desfecho="$4" stack_falhou="${5:-}" atual_ev="${6:-}" py exec_id=""
  TROCA_EVENTO_EXECUCAO_ID=""
  py="$(_ops_python 2>/dev/null || command -v python3 2>/dev/null || true)"
  [ -n "$py" ] || return 0
  local stacks_fallback="" _s_fb
  for _s_fb in "${STACKS_PROMOVER[@]+"${STACKS_PROMOVER[@]}"}" "${STACKS_CATALOGO[@]+"${STACKS_CATALOGO[@]}"}" "${STACKS_FORA[@]+"${STACKS_FORA[@]}"}"; do
    [ -n "$_s_fb" ] && stacks_fallback="${stacks_fallback:+${stacks_fallback},}${_s_fb}"
  done
  local fora_txt="" tempos_txt=""
  [ "${#SERVICOS_FORA_DO_AR[@]}" -eq 0 ] || fora_txt="$(printf '%s\n' "${SERVICOS_FORA_DO_AR[@]}")"
  # A conta do tempo fecha aqui quando a tela ainda não saiu, e o registro leva as mesmas etapas do log.
  tempo_resumir
  tempos_txt="$(_tempo_em_linhas)"
  exec_id="$(PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" "$py" - \
    "$repo" "$stack_ref" "$sha" "$desfecho" "$stack_falhou" "$atual_ev" \
    "${RELEASE_FICHA_STACKS_JSON:-[]}" "$stacks_fallback" "${RELEASE_FICHA_MOTIVO:-}" "$fora_txt" \
    "$tempos_txt" "$TEMPO_RESUMO" <<'PY' 2>/dev/null || true
from datetime import datetime, timezone
import json
import os
import sys
import time
import uuid

import oplog

(repo, stack_ref, sha, desfecho, stack_falhou, atual_ev, stacks_js, stacks_fb, motivo_rf, fora_txt,
 tempos_txt, tempo_resumo) = sys.argv[1:13]
release_chave = f"release:{stack_ref}:{sha}"
exec_id = (os.environ.get("PF_TROCA_EXECUCAO_ID") or "").strip()
if not exec_id:
    ms = int(time.time() * 1000)
    exec_id = f"fim-troca-{stack_ref}-{sha[:7]}-{ms:x}-{uuid.uuid4().hex[:6]}"
if desfecho in ("concluida", "linha-pendente"):
    exit_code = 0
elif desfecho == "falha-antes-da-troca":
    exit_code = 4
else:
    exit_code = 5
sufixo = f" (stack={stack_falhou})" if stack_falhou else ""
try:
    stacks_lista = [str(s) for s in json.loads(stacks_js or "[]") if str(s).strip()]
except Exception:
    stacks_lista = []
if not stacks_lista and stacks_fb:
    stacks_lista = [s.strip() for s in stacks_fb.split(",") if s.strip()]
if not stacks_lista and stack_ref:
    stacks_lista = [stack_ref]
# A duração de cada etapa da promoção, na ordem em que começaram; a fila soma a da promoção e a da troca.
etapas = []
for linha in tempos_txt.splitlines():
    ms, _, nome = linha.partition("\t")
    if ms.isdigit() and nome:
        etapas.append({"etapa": nome, "dur_ms": int(ms)})
dur_total = sum(e["dur_ms"] for e in etapas)
duracao = f" · {tempo_resumo}" if tempo_resumo else ""
reg = {
    "evento": "execucao",
    "execucao_id": exec_id,
    "alvo_classe": "fim-da-troca",
    "alvo_chave": release_chave,
    "verbo_entrada": "ops",
    "release": release_chave,
    "implanta": "release:casa",
    "release_ficha": "release:casa",
    "familia": repo,
    "stack": stack_ref,
    "stacks_promovidas": [{"stack": s, "revisao": sha} for s in stacks_lista],
    "sha": sha,
    "revisao_anterior": atual_ev or None,
    "desfecho": desfecho,
    "estado": desfecho,
    "exit_code": exit_code,
    "origem": "promover",
    "data": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "quem": os.environ.get("PF_CADEIRA") or os.environ.get("PF_SUJEITO") or None,
    "cadeira": os.environ.get("PF_CADEIRA") or None,
    "sujeito": os.environ.get("PF_SUJEITO") or None,
    "sessao_id": os.environ.get("PF_SESSAO") or None,
    "fases": [
        {
            "id": "trocar",
            "indice": 2,
            "verbo": "ops",
            "ato": "promover",
            "estado": desfecho,
            "exit_code": exit_code,
            "linha": f"fim-da-troca: {release_chave} {desfecho}{sufixo}{duracao}",
            "harness_sha": sha[:7],
            "dur_ms": dur_total,
        }
    ],
}
if desfecho == "linha-pendente" and (motivo_rf or stack_falhou):
    reg["linha_pendente_motivo"] = motivo_rf or stack_falhou
elif stack_falhou and desfecho in ("falha-antes-da-troca", "troca-parcial"):
    reg["causa"] = stack_falhou
# O serviço que a composição manda viver sempre e que a subida deixou de fora, com o motivo.
fora_do_ar = [linha.strip() for linha in fora_txt.splitlines() if linha.strip()]
if fora_do_ar:
    reg["fora_do_ar"] = fora_do_ar
if etapas:
    reg["dur_ms"] = dur_total
    reg["espera_fila_ms"] = sum(e["dur_ms"] for e in etapas if e["etapa"].startswith("fila"))
    reg["etapas"] = etapas
oplog.emitir(reg)
print(exec_id)
PY
)"
  TROCA_EVENTO_EXECUCAO_ID="$exec_id"
}

_promover_imprimir_json_etapa() {  # $1=etapa $2=repo $3=stack_ref $4=sha [$5=desfecho] [$6=exec_id]
  local py
  py="$(_ops_python 2>/dev/null || command -v python3)"
  "$py" - "$@" <<'PY'
import json
import sys

etapa, repo, stack_ref, sha = sys.argv[1:5]
desfecho = sys.argv[5] if len(sys.argv) > 5 else ""
exec_id = sys.argv[6] if len(sys.argv) > 6 else ""
dado = {
    "etapa": etapa,
    "familia": repo,
    "stack": stack_ref,
    "sha": sha,
    "release": f"release:{stack_ref}:{sha}",
}
if desfecho:
    dado["desfecho"] = desfecho
if exec_id:
    dado["execucao_id"] = exec_id
print(json.dumps(dado, ensure_ascii=False))
PY
}

_trocar_falha_parcial() {  # $1=repo $2=stack_ref $3=sha $4=atual $5=motivo
  local repo="$1" stack_ref="$2" sha="$3" atual="$4" motivo="$5"
  trap - TERM
  sair_da_fila_de_troca || true
  gravar_pontos "$repo" "$atual" "$sha"
  gravar_stacks_pendentes "$repo" "$sha"
  gravar_etapa_pendente "$repo" "$sha" "$atual" "stacks"
  emitir_evento_fim_da_troca "$repo" "$stack_ref" "$sha" "troca-parcial" "${STACK_FALHOU:-$motivo}" "$atual"
  reiniciar_porta "$repo" "$sha" "$atual"
  local proximo_cmd="ops promover arvore-da-release release:${stack_ref}:${sha}"
  [ -z "$TROCA_EVENTO_EXECUCAO_ID" ] || proximo_cmd="ops ler execucao ${TROCA_EVENTO_EXECUCAO_ID}"
  ops_recusar 5 \
    "troca-parcial" \
    "ops promover --etapa trocar" \
    "release:${stack_ref}:${sha}" \
    "ciclo:ciclo-da-release §Estágios (troca-parcial)" \
    "convergência da produção interrompeu (${motivo}); repita com o mesmo pedido ou consulte o evento da troca" \
    "$proximo_cmd"
}

_cmd_promover_etapa_trocar() {  # $1=repo $2=stack_ref $3=sha $4=atual $5=tag
  local repo="$1" stack_ref="$2" sha="$3" atual="$4" tag="$5" rc=0
  if [ ! -d "$PROD_RAIZ/$repo/$sha" ]; then
    ops_recusar 1 \
      "release-nao-montada" \
      "ops promover --etapa trocar" \
      "release:${stack_ref}:${sha}" \
      "ciclo:ciclo-da-release §Estágios (trocar exige árvore montada)" \
      "execute --etapa montar antes de trocar" \
      "ops promover arvore-da-release release:${stack_ref}:${sha} --etapa montar"
  fi
  _promover_carregar_estado_montar "$repo" "$sha"
  abrir_reserva_promocao "$repo" "$sha"
  _registrar_artefatos_reserva "$repo" "$sha"
  entrar_na_fila_de_troca "$repo" "$sha"

  if [ "$atual" = "$sha" ]; then
    apurar_stacks_pendentes "$repo" "$sha"
    ler_etapa_pendente "$repo" "$sha"
    if [ "${#STACKS_PENDENTES[@]}" -eq 0 ] && [ -z "$ETAPA_PENDENTE" ]; then
      sair_da_fila_de_troca
      gravar_release_unica "$repo" "$sha"
      emitir_evento_fim_da_troca "$repo" "$stack_ref" "$sha" "${RELEASE_FICHA_DESFECHO:-concluida}" "${RELEASE_FICHA_MOTIVO:-}" "$atual"
      _promover_imprimir_json_etapa "trocar" "$repo" "$stack_ref" "$sha" "${RELEASE_FICHA_DESFECHO:-concluida}" "$TROCA_EVENTO_EXECUCAO_ID"
      exit 0
    fi
    local atual_ret="${ETAPA_ATUAL:-$atual}"
    local etapa_ret="${ETAPA_PENDENTE:-stacks}"
    if [ "${#STACKS_PENDENTES[@]}" -gt 0 ]; then
      STACKS_PROMOVER=("${STACKS_PENDENTES[@]}")
    else
      STACKS_PROMOVER=()
    fi
    if [ "$etapa_ret" = "atalhos" ]; then
      assentar_atalhos "$repo"
      etapa_ret="stacks"
      gravar_etapa_pendente "$repo" "$sha" "$atual_ret" "$etapa_ret"
    fi
    soltar_troca_antes_das_stacks
    if [ "${#STACKS_PROMOVER[@]}" -gt 0 ]; then
      exigir_deploy_se_stack || { rc=$?; sair_da_fila_de_troca; exit "$rc"; }
      trap '_trocar_falha_parcial "$repo" "$stack_ref" "$sha" "$atual_ret" "tempo máximo esgotado (SIGTERM)"' TERM
      local rc_st_ret=0
      promover_stacks "$sha" || rc_st_ret=$?
      trap - TERM
      if [ "$rc_st_ret" -ne 0 ]; then
        _trocar_falha_parcial "$repo" "$stack_ref" "$sha" "$atual_ret" \
          "${STACK_MOTIVO:-stack ${STACK_FALHOU:-desconhecida} recusou (exit $rc_st_ret)}"
      fi
      limpar_stacks_pendentes "$repo"
    fi
    sair_da_fila_de_troca
    if [ "$etapa_ret" = "stacks" ] || [ "$etapa_ret" = "conferencia" ]; then
      [ "${PROMOVER_SEM_EXPURGO:-0}" -eq 1 ] || expurgar_release "$repo"
      etapa_ret="posto"
      gravar_etapa_pendente "$repo" "$sha" "$atual_ret" "$etapa_ret"
    fi
    if [ "$etapa_ret" = "posto" ]; then
      sincronizar_posto_pos_promocao "$repo" "$atual_ret" "$sha" || exit $?
      etapa_ret="fechamento"
      gravar_etapa_pendente "$repo" "$sha" "$atual_ret" "$etapa_ret"
    fi
    printf 'no ar:     %s %s\n' "$repo" "${sha:0:7}"
    estagio_card "$repo" "$atual_ret" "$sha" || true
    if [ "${PROMOVER_SEM_EXPURGO:-0}" -ne 1 ]; then
      expurgar_fosseis 0 || printf 'expurgo:   AVISO — expurgo de fosseis terminou com erro; rode: ops limpar arvore-da-release\n' >&2
    fi
    limpar_etapa_pendente "$repo"
    _promover_limpar_estado_montar "$repo"
    gravar_release_unica "$repo" "$sha"
    reiniciar_porta "$repo" "$sha" "$atual_ret"
    emitir_evento_fim_da_troca "$repo" "$stack_ref" "$sha" "${RELEASE_FICHA_DESFECHO:-concluida}" "${RELEASE_FICHA_MOTIVO:-}" "$atual_ret"
    _promover_imprimir_json_etapa "trocar" "$repo" "$stack_ref" "$sha" "${RELEASE_FICHA_DESFECHO:-concluida}" "$TROCA_EVENTO_EXECUCAO_ID"
    exit 0
  fi

  local arvore_esperada=""
  arvore_esperada="$(_arvore_harness_para_projecoes "$repo" "$sha" 2>/dev/null || true)"
  if [ -z "${PROJECAO_PENDENTE_DIGEST:-}" ] || { [ -n "$arvore_esperada" ] && [ "${PROJECAO_PENDENTE_ARVORE:-}" != "$arvore_esperada" ]; }; then
    compilar_projecoes_release "$repo" "$sha" 0 || { rc=$?; exit "$rc"; }
  fi
  ativar_projecao_release || { rc=$?; exit "$rc"; }
  gravar_pontos "$repo" "$atual" "$sha"
  trocar_current "$repo" "$sha" "$atual"
  gravar_etapa_pendente "$repo" "$sha" "$atual" "atalhos"
  printf 'current:   %s → %s\n' "$(curto_ou "$atual" '(nenhum)')" "${sha:0:7}"
  assentar_atalhos "$repo"
  gravar_etapa_pendente "$repo" "$sha" "$atual" "stacks"
  soltar_troca_antes_das_stacks

  trap '_trocar_falha_parcial "$repo" "$stack_ref" "$sha" "$atual" "tempo máximo esgotado (SIGTERM)"' TERM
  local rc_st=0
  promover_stacks "$sha" || rc_st=$?
  trap - TERM
  if [ "$rc_st" -ne 0 ]; then
    _trocar_falha_parcial "$repo" "$stack_ref" "$sha" "$atual" \
      "${STACK_MOTIVO:-stack ${STACK_FALHOU:-desconhecida} recusou (exit $rc_st)}"
  fi
  limpar_stacks_pendentes "$repo"
  sair_da_fila_de_troca
  gravar_etapa_pendente "$repo" "$sha" "$atual" "conferencia"

  if { [ "$repo" = "platafirma-porta" ] || [ "$repo" = "platafirma-leitor-escritor" ] || [ "$repo" = "platafirma-core" ] || [ "$repo" = "$FAMILIA_BIN" ]; } && [ -n "$atual" ] && [ "$atual" != "$sha" ]; then
    export PF_EXPURGO_PRESERVAR="$PROD_RAIZ/$repo/$atual"
  fi
  [ "${PROMOVER_SEM_EXPURGO:-0}" -eq 1 ] || expurgar_release "$repo"

  gravar_etapa_pendente "$repo" "$sha" "$atual" "posto"
  sincronizar_posto_pos_promocao "$repo" "$atual" "$sha" || exit $?

  gravar_etapa_pendente "$repo" "$sha" "$atual" "fechamento"
  printf 'no ar:     %s %s%s\n' "$repo" "${sha:0:7}" "${tag:+ ($tag)}"
  estagio_card "$repo" "$atual" "$sha" || true
  if [ "${PROMOVER_SEM_EXPURGO:-0}" -ne 1 ]; then
    expurgar_fosseis 0 || printf 'expurgo:   AVISO — expurgo de fosseis terminou com erro; rode: ops limpar arvore-da-release\n' >&2
  fi
  limpar_etapa_pendente "$repo"
  _promover_limpar_estado_montar "$repo"
  gravar_release_unica "$repo" "$sha"
  reiniciar_porta "$repo" "$sha" "$atual"
  emitir_evento_fim_da_troca "$repo" "$stack_ref" "$sha" "${RELEASE_FICHA_DESFECHO:-concluida}" "${RELEASE_FICHA_MOTIVO:-}" "$atual"
  _promover_imprimir_json_etapa "trocar" "$repo" "$stack_ref" "$sha" "${RELEASE_FICHA_DESFECHO:-concluida}" "$TROCA_EVENTO_EXECUCAO_ID"
  exit 0
}

# ---- ato: promover [arvore-da-release] <release:<stack>:<sha>|<repo> [<rev>]> ----
cmd_promover() {
  local ensaio=0 repo="" rev="" stack_ref="" etapa="" fase="" aceitar_suite=0 reconstruir=0 manter_dev=0 reversao=0
  local -a vizinhas=()
  PROMOVER_SEM_EXPURGO=0
  PROMOVER_SEM_REINICIAR_PORTA=0
  if [ "${1:-}" = "arvore-da-release" ]; then
    shift
  fi
  while [ $# -gt 0 ]; do
    case "$1" in
      --etapa)
        shift
        [ $# -gt 0 ] || ajuda_recusar_uso ops promover --recebido "--etapa" --regra "--etapa exige montar ou trocar"
        etapa="$1"
        shift ;;
      --etapa=*)
        etapa="${1#--etapa=}"
        shift ;;
      --fase)
        shift
        [ $# -gt 0 ] || ajuda_recusar_uso ops promover --recebido "--fase" --regra "--fase exige preparar ou trocar"
        fase="$1"
        shift ;;
      --fase=*)
        fase="${1#--fase=}"
        shift ;;
      --sem-expurgo) PROMOVER_SEM_EXPURGO=1; shift ;;
      --sem-reiniciar-porta) PROMOVER_SEM_REINICIAR_PORTA=1; shift ;;
      --aceitar-suite-indisponivel) aceitar_suite=1; shift ;;
      --reconstruir) reconstruir=1; shift ;;
      --reversao) reversao=1; shift ;;
      --manter) manter_dev=1; shift ;;
      -*) ajuda_recusar_flag ops promover "$1" ;;
      *)
        if [ -z "$repo" ]; then
          if [[ "$1" == release:* ]]; then
            local bruto_s="${1#release:}"
            stack_ref="${bruto_s%%:*}"
            local resolvido
            resolvido="$(ops_resolver_alvo_release "$1")"
            repo="${resolvido%%|*}"
            [ -n "${resolvido#*|}" ] && rev="${resolvido#*|}"
          elif [[ "$1" == *@* ]]; then
            repo="${1%%@*}"
            rev="${1#*@}"
          else
            repo="$1"
          fi
        elif [ -n "$stack_ref" ] && [[ "$1" == release:* ]]; then
          # Outra stack do mesmo repositório na mesma revisão sobe na mesma troca da árvore.
          if [ "$(ops_resolver_alvo_release "$1")" != "$repo|$rev" ]; then
            recusar_promocao "alvo-desconhecido" "$1" \
              "$1 não é stack de $repo na revisão ${rev:-(ausente)}. Peça junto só stacks do mesmo repositório na mesma revisão."
          fi
          local vizinha="${1#release:}"
          vizinhas+=("${vizinha%%:*}")
        elif [ -z "$rev" ]; then
          rev="$1"
        else
          ops_recusar 2 "argumento-excedente" "ops promover" "$1" "" "" "" "excedente=$1"
        fi
        shift ;;
    esac
  done
  if [ -n "$etapa" ]; then
    case "$etapa" in
      montar|trocar)
        export PF_PROMOCAO_NO_PIPELINE=1
        ;;
      *)
        ajuda_recusar_uso ops promover --recebido "$etapa" --regra "--etapa aceita apenas montar ou trocar"
        ;;
    esac
  fi
  if [ -n "$fase" ]; then
    case "$fase" in
      preparar|trocar) ;;
      *)
        ajuda_recusar_uso ops promover --recebido "$fase" --regra "--fase aceita apenas preparar ou trocar"
        ;;
    esac
  fi
  [ -n "$repo" ] || recusar_promocao "alvo-ausente" "" \
    "Falta o alvo. Informe release:<stack>:<sha> ou o repositório seguido da revisão."
  [ -n "$stack_ref" ] || stack_ref="$repo"
  if [ "$repo" = "abertura" ] || ! validar_slug "$repo"; then
    recusar_promocao "alvo-desconhecido" "$repo" \
      "$repo não é stack nem repositório que se promove. Confira o nome na lista do que está no ar."
  fi

  # Retorno numa tela: tudo o que a esteira imprime -- build,
  # conferir por extenso, atalhos, restart -- vai ao log da instancia; a tela recebe so as
  # linhas-chave, a volta e a alca do log, montadas no fim por resumo_promover (trap).
  # PF_PROMOVER_VERBOSO=1 devolve a saida inteira na tela.
  # Nas fatias do pipeline (--etapa montar|trocar), stdout/stderr ficam diretos para o motor ler o JSON.
  if [ -z "$etapa" ]; then
    abrir_log_promover "$repo"
  fi
  tempo_ligar "preparo"

  # regime: família com stack no registro promove por rev explícita
  local rc=0
  ler_stacks_da_familia "$repo" || rc=$?
  if [ "$rc" -ne 0 ]; then
    if [ "$rc" -eq 3 ] && [ "$ensaio" -eq 0 ] && [ ! -r "${PF_PROJECOES_DIR:-$PROD_RAIZ/projecoes}/current/stacks.json" ]; then
      compilar_projecoes_release "$FAMILIA_BIN" "${rev:-HEAD}" 0 && ativar_projecao_release || exit "$rc"
      rc=0
      ler_stacks_da_familia "$repo" || { rc=$?; exit "$rc"; }
    else
      exit "$rc"
    fi
  fi
  limitar_as_stacks_pedidas "$stack_ref" "${vizinhas[@]}"
  local tem_stack=$(( ${#STACKS_PROMOVER[@]} + ${#STACKS_FORA[@]} ))
  if [ "$tem_stack" -gt 0 ] && [ -z "$rev" ]; then
    printf 'release: erro: %s é família de código (stacks: %s) e promove por rev explícita: ops promover %s <sha|tag>\n' \
      "$repo" "${STACKS_PROMOVER[*]} ${STACKS_FORA[*]}" "$repo" >&2
    ops_recusar 2 "argumento-ausente" "ops promover" "$repo" \
      "família de código promove por revisão explícita" \
      "informe a revisão: ops promover $repo <sha|tag>" \
      "ops promover $repo <sha|tag>" \
      "argumento=<sha|tag>" \
      "formato=ops promover $repo <sha|tag>"
  fi

  garantir_espelho "$repo" "$ensaio" || {
    rc=$?
    [ "$rc" -ne 2 ] || recusar_promocao "alvo-desconhecido" "$stack_ref" \
      "$stack_ref não é stack nem repositório da casa. Confira o nome na lista do que está no ar."
    exit "$rc"
  }
  local esp; esp="$(espelho_de "$repo")"
  if [ ! -d "$esp" ]; then
    # só em ensaio de família nova
    printf 'ensaio:    família nova; nada resolvido sem espelho\n'
    exit 0
  fi

  local sha
  sha="$(resolver_rev "$repo" "$rev")" || {
    # Com o fetch de garantir_espelho ja feito (inclusive
    # em ensaio, desde a correcao acima), rev que ainda nao resolve e "nao existe
    # (por ora)", nao erro de uso — exit 1 (varrido), nao 2. O espelho acabou de
    # ser atualizado, entao nao ha fetch a mais para tentar aqui.
    printf 'varrido:   %s no espelho de %s (fetch feito agora, sem achar)\n' "${rev:-origin/main}" "$repo" >&2
    printf 'tags recentes:\n' >&2
    "$GIT" --git-dir="$esp" for-each-ref --sort=-creatordate --count=5 --format='  %(refname:short)  %(objectname:short)' refs/tags 2>/dev/null >&2 || true
    recusar_promocao "revisao-nao-encontrada" "${rev:-origin/main}" \
      "O repositório $repo não tem a revisão ${rev:-origin/main}. Confira se ela já está na main e repita." 1
  }
  exigir_descende_de_main "$repo" "$sha" promover "$repo" || recusar_promocao "revisao-fora-da-main" "${sha:0:7}" \
    "A revisão ${sha:0:7} não está na main de $repo. Leve a mudança à main e promova a revisão que sair de lá."

  # o que está no ar agora
  local atual="" rc_id=0
  resolver_identidade "$repo" || rc_id=$?
  case "$rc_id" in
    0) atual="$SHA" ;;
    1) atual="" ;;
    2) atual="" ;;   # família nova: diretório recém-criado pelo espelho
    *) printf 'release: indeterminável: %s — arrume antes de promover\n' "$RESOLVER_MOTIVO" >&2; exit 5 ;;
  esac

  # Volta silenciosa (dt-2058): duas promoções da mesma família entram em fila pela trava da
  # família, mas a que esperou trazia a revisão que resolveu antes de esperar. Medido: uma
  # promoveu o harness para 6270813 e, segundos depois, a outra pôs no ar 8772f01, ancestral
  # dela. Sob a trava, o que está no ar é lido agora; revisão ancestral dele só sobe com
  # --reversao dita por quem promove. Ancestralidade que o espelho não mede não recusa.
  if [ -n "$atual" ] && [ "$atual" != "$sha" ] && [ "$reversao" -eq 0 ] \
    && "$GIT" --git-dir="$esp" merge-base --is-ancestor "$sha" "$atual" 2>/dev/null; then
    printf 'release: recusa: %s é ancestral de %s, que já está no ar em %s — promover voltaria a release sem aviso; nada tocado\n' \
      "${sha:0:7}" "${atual:0:7}" "$repo" >&2
    printf 'caminho: ops listar arvore-da-release release diz o que está no ar  ·  a volta deliberada é ops promover %s %s --reversao\n' \
      "$repo" "${sha:0:7}" >&2
    recusar_promocao "revisao-anterior-a-do-ar" "${sha:0:7}" \
      "A revisão ${sha:0:7} é anterior à ${atual:0:7}, que está no ar em $repo. Para voltar a ela de propósito, repita com --reversao."
  fi
  if [ "$reversao" -eq 1 ] && [ -n "$atual" ] && [ "$atual" != "$sha" ]; then
    printf 'reversão:  %s → %s, pedida com --reversao\n' "${atual:0:7}" "${sha:0:7}"
  fi

  if [ "$repo" = "platafirma-posto" ] && [ "$atual" != "$sha" ] && [ "$reversao" -eq 0 ] \
    && [ "$etapa" != "trocar" ] && [ "$fase" != "trocar" ]; then
    regenerar_posto_na_promocao_dele "$atual" "$sha" || exit $?
    sha="${POSTO_SHA_REGENERADO:-$sha}"
  fi

  if [ "$etapa" = "trocar" ]; then
    local tag_tr
    tag_tr="$("$GIT" --git-dir="$esp" describe --tags --exact-match "$sha" 2>/dev/null || echo '')"
    _cmd_promover_etapa_trocar "$repo" "$stack_ref" "$sha" "$atual" "$tag_tr"
  fi

  if [ "$atual" = "$sha" ] && [ -z "$etapa" ]; then
    if [ "$reconstruir" -eq 1 ]; then
      printf '== release promover %s %s --reconstruir ==\n' "$repo" "${sha:0:7}"
      if [ "$ensaio" -eq 1 ]; then
        printf 'ensaio:    nada tocado\n'
        exit 0
      fi
      abrir_reserva_promocao "$repo" "$sha"
      gate_biblioteca "$repo" "$sha" || { rc=$?; exit "$rc"; }
      construir_venvs "$repo" "$sha" || { rc=$?; exit "$rc"; }
      _registrar_artefatos_reserva "$repo" "$sha"
      entrar_na_fila_de_troca "$repo" "$sha"
      compilar_projecoes_release "$repo" "$sha" 0 || { rc=$?; sair_da_fila_de_troca; exit "$rc"; }
      ativar_projecao_release || { rc=$?; sair_da_fila_de_troca; exit "$rc"; }
      assentar_atalhos "$repo"
      soltar_troca_antes_das_stacks
      exigir_deploy_se_stack || { rc=$?; sair_da_fila_de_troca; exit "$rc"; }
      local rc_st_rec=0
      promover_stacks "$sha" || rc_st_rec=$?
      sair_da_fila_de_troca
      if [ "$rc_st_rec" -ne 0 ]; then
        gravar_stacks_pendentes "$repo" "$sha"
        printf 'release: PROMOCAO PARCIAL — stack %s recusou; current fica em %s e nada foi expurgado; retomar: ops promover %s %s\n' \
          "$STACK_FALHOU" "${sha:0:7}" "$repo" "${sha:0:7}" >&2
        emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "troca-parcial" "${STACK_FALHOU:-$STACK_MOTIVO}" "$atual"
        reiniciar_porta "$repo" "$sha" "$atual"
        exit "$rc_st_rec"
      fi
      limpar_stacks_pendentes "$repo"
      [ "$PROMOVER_SEM_EXPURGO" -eq 1 ] || expurgar_release "$repo"
      printf 'no ar:     %s %s (reconstruído)\n' "$repo" "${sha:0:7}"
      gravar_release_unica "$repo" "$sha"
      reiniciar_porta "$repo" "$sha" "$atual"
      emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "${RELEASE_FICHA_DESFECHO:-concluida}" "${RELEASE_FICHA_MOTIVO:-}" "$atual"
      fechar_reserva_promocao
      printf '%s\n' "$sha"
      exit 0
    fi
    apurar_stacks_pendentes "$repo" "$sha"
    ler_etapa_pendente "$repo" "$sha"
    if [ "${#STACKS_PENDENTES[@]}" -eq 0 ] && [ -z "$ETAPA_PENDENTE" ]; then
      if [ "$repo" = "platafirma-leitor-escritor" ]; then
        reiniciar_porta "$repo" "$sha" "$atual"
      fi
      printf 'já no ar:  %s current → %s — nada a mover\n' "$repo" "${sha:0:7}"
      exit 0
    fi
    local atual_ret="${ETAPA_ATUAL:-$atual}"
    local etapa_ret="${ETAPA_PENDENTE:-stacks}"
    if [ "${#STACKS_PENDENTES[@]}" -gt 0 ]; then
      STACKS_PROMOVER=("${STACKS_PENDENTES[@]}")
      printf '== release promover %s %s (retomando stacks pendentes: %s) ==\n' "$repo" "${sha:0:7}" "${STACKS_PROMOVER[*]}"
      printf 'current:   já em %s — retomando reconciliação das stacks\n' "${sha:0:7}"
    else
      STACKS_PROMOVER=()
      printf '== release promover %s %s (retomando etapa: %s) ==\n' "$repo" "${sha:0:7}" "$etapa_ret"
      printf 'current:   já em %s — retomando da etapa %s\n' "${sha:0:7}" "$etapa_ret"
    fi
    if [ "$ensaio" -eq 1 ]; then
      printf 'ensaio:    nada tocado\n'
      exit 0
    fi
    entrar_na_fila_de_troca "$repo" "$sha"
    if [ "$etapa_ret" = "atalhos" ]; then
      assentar_atalhos "$repo"
      etapa_ret="stacks"
      gravar_etapa_pendente "$repo" "$sha" "$atual_ret" "$etapa_ret"
    fi
    soltar_troca_antes_das_stacks
    if [ "${#STACKS_PROMOVER[@]}" -gt 0 ]; then
      exigir_deploy_se_stack || { rc=$?; sair_da_fila_de_troca; exit "$rc"; }
      local rc_st_ret=0
      promover_stacks "$sha" || rc_st_ret=$?
      if [ "$rc_st_ret" -ne 0 ]; then
        sair_da_fila_de_troca
        gravar_stacks_pendentes "$repo" "$sha"
        gravar_etapa_pendente "$repo" "$sha" "$atual_ret" "stacks"
        {
          printf '\n'
          printf '=========================================================================\n'
          printf 'PROMOCAO PARCIAL — ESTADO PARTIDO, LEIA (release %s)\n' "$repo"
          printf '=========================================================================\n'
          printf '  codigo (current): NO AR em %s — verbos ja servem esta rev\n' "${sha:0:7}"
          printf '  stack recusada  : %s — NAO subiu\n' "$STACK_FALHOU"
          if [ -n "${STACK_MOTIVO:-}" ]; then
            printf '  motivo (ajudante %s):\n' "$STACK_FALHOU"
            printf '%s\n' "$STACK_MOTIVO" | sed 's/^/    /'
          fi
          printf '  RETOMAR         : conserte a causa acima e repita  ops promover %s %s  (ou ops subir instancia stack:%s -d --build --force-recreate)\n' "$repo" "${sha:0:7}" "$STACK_FALHOU"
          printf '=========================================================================\n'
        } >&2
        emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "troca-parcial" "${STACK_FALHOU:-$STACK_MOTIVO}" "$atual_ret"
        reiniciar_porta "$repo" "$sha" "$atual_ret"
        exit "$rc_st_ret"
      fi
      limpar_stacks_pendentes "$repo"
    fi
    sair_da_fila_de_troca
    if [ "$etapa_ret" = "stacks" ] || [ "$etapa_ret" = "conferencia" ]; then
      [ "$PROMOVER_SEM_EXPURGO" -eq 1 ] || expurgar_release "$repo"
      etapa_ret="posto"
      gravar_etapa_pendente "$repo" "$sha" "$atual_ret" "$etapa_ret"
    fi
    if [ "$etapa_ret" = "posto" ]; then
      sincronizar_posto_pos_promocao "$repo" "$atual_ret" "$sha" || exit $?
      etapa_ret="fechamento"
      gravar_etapa_pendente "$repo" "$sha" "$atual_ret" "$etapa_ret"
    fi
    printf 'no ar:     %s %s\n' "$repo" "${sha:0:7}"
    local rc_card_ret=0
    estagio_card "$repo" "$atual_ret" "$sha" || rc_card_ret=$?
    if [ "$PROMOVER_SEM_EXPURGO" -ne 1 ]; then
      expurgar_fosseis 0 || printf 'expurgo:   AVISO — expurgo de fosseis terminou com erro; rode: ops limpar arvore-da-release\n' >&2
    fi
    limpar_etapa_pendente "$repo"
    gravar_release_unica "$repo" "$sha"
    reiniciar_porta "$repo" "$sha" "$atual_ret"
    emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "${RELEASE_FICHA_DESFECHO:-concluida}" "${RELEASE_FICHA_MOTIVO:-}" "$atual_ret"
    printf '%s\n' "$sha"
    exit 0
  fi

  local tag; tag="$("$GIT" --git-dir="$esp" describe --tags --exact-match "$sha" 2>/dev/null || echo '')"
  printf '== release promover %s %s%s ==\n' "$repo" "${sha:0:7}" "${tag:+ ($tag)}"
  printf 'de:        %s\n' "$(curto_ou "$atual" '(sem current)')"
  if [ -d "$PROD_RAIZ/$repo/$sha" ]; then printf 'checkout:  %s já materializado (imutável, não reescrito)\n' "${sha:0:7}"
  else printf 'checkout:  materializar %s/%s/%s\n' "$PROD_RAIZ" "$repo" "$sha"; fi
  [ "${#STACKS_PROMOVER[@]}" -eq 0 ] || printf 'stacks:    %s (bin/_release/stack promover)\n' "${STACKS_PROMOVER[*]}"
  [ "${#STACKS_FORA[@]}" -eq 0 ]     || printf 'stacks:    fora da promoção por release (via=up/unit): %s\n' "${STACKS_FORA[*]}"
  [ "${#STACKS_CATALOGO[@]}" -eq 0 ] || printf 'stacks:    de catálogo, sem compose — nada sobe nem se mede: %s\n' "${STACKS_CATALOGO[*]}"
  [ "${#STACKS_TESTE[@]}" -eq 0 ] || printf 'stacks:    de teste (sem passo de teste de imagem): %s\n' "${STACKS_TESTE[*]}"
  if [ "$ensaio" -eq 1 ]; then
    printf 'ensaio:    nada tocado\n'
    exit 0
  fi

  if [ "$fase" != "trocar" ]; then
    exigir_deploy_se_stack || { rc=$?; exit "$rc"; }
    abrir_reserva_promocao "$repo" "$sha"
    materializar "$repo" "$sha" || { rc=$?; exit "$rc"; }
    materializar_terceiros "$repo" "$sha" || { rc=$?; exit "$rc"; }
    GATE_SUITE_STATUS="n/a"
    GATE_SUITE_DETALHE=""
    gate_conferir_verbo "$repo" "$sha" "$atual" || { rc=$?; emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "falha-antes-da-troca" "gate_conferir_verbo (exit $rc)" "$atual"; exit "$rc"; }
    construir_venvs "$repo" "$sha" || { rc=$?; emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "falha-antes-da-troca" "construir_venvs (exit $rc)" "$atual"; exit "$rc"; }
    _registrar_artefatos_reserva "$repo" "$sha"
    gate_conferir_configuracao_porta "$repo" "$sha" "$atual" || { rc=$?; emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "falha-antes-da-troca" "gate_conferir_configuracao_porta (exit $rc)" "$atual"; exit "$rc"; }
    gate_conferir_eventos_porta "$repo" "$sha" "$atual" || { rc=$?; emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "falha-antes-da-troca" "gate_conferir_eventos_porta (exit $rc)" "$atual"; exit "$rc"; }
    gate_biblioteca "$repo" "$sha" "$atual" || { rc=$?; emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "falha-antes-da-troca" "gate_biblioteca (exit $rc)" "$atual"; exit "$rc"; }
    gate_bibliotecas_importadas "$repo" "$sha" || { rc=$?; emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "falha-antes-da-troca" "gate_bibliotecas_importadas (exit $rc)" "$atual"; exit "$rc"; }
    # A stack parada que não se monta nesta máquina sai da lista antes da construção das imagens: sem o
    # segredo, a leitura da composição dela só deixaria erro do Docker e do Python no log.
    separar_stacks_impedidas "$sha"
    gate_imagens_das_stacks "$sha" || { rc=$?; emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "falha-antes-da-troca" "gate_imagens_das_stacks (exit $rc)" "$atual"; exit "$rc"; }
    _registrar_artefatos_reserva "$repo" "$sha"
    if [ "$etapa" = "montar" ]; then
      _promover_salvar_estado_montar "$repo" "$sha"
      _promover_imprimir_json_etapa "montar" "$repo" "$stack_ref" "$sha"
      fechar_reserva_promocao
      exit 0
    fi
    if [ "$fase" = "preparar" ]; then
      _promover_salvar_estado_montar "$repo" "$sha"
      fechar_reserva_promocao
      printf 'preparado: %s %s\n' "$repo" "${sha:0:7}"
      exit 0
    fi
  else
    if [ ! -d "$PROD_RAIZ/$repo/$sha" ]; then
      printf 'release: erro: árvore %s/%s/%s não preparada antes de --fase trocar\n' "$PROD_RAIZ" "$repo" "$sha" >&2
      exit 1
    fi
    _promover_carregar_estado_montar "$repo" "$sha"
    abrir_reserva_promocao "$repo" "$sha"
    _registrar_artefatos_reserva "$repo" "$sha"
  fi

  ensaiar_implantacao_desenvolvimento "$repo" "$sha" "$atual" "$manter_dev" || { rc=$?; emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "falha-antes-da-troca" "ensaiar_implantacao_desenvolvimento (exit $rc)" "$atual"; exit "$rc"; }
  entrar_na_fila_de_troca "$repo" "$sha"
  compilar_projecoes_release "$repo" "$sha" 0 || { rc=$?; emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "falha-antes-da-troca" "compilar_projecoes_release (exit $rc)" "$atual"; exit "$rc"; }
  ativar_projecao_release || { rc=$?; exit "$rc"; }
  gravar_pontos "$repo" "$atual" "$sha"
  trocar_current "$repo" "$sha" "$atual"
  gravar_etapa_pendente "$repo" "$sha" "$atual" "atalhos"
  printf 'current:   %s → %s\n' "$(curto_ou "$atual" '(nenhum)')" "${sha:0:7}"
  assentar_atalhos "$repo"
  gravar_etapa_pendente "$repo" "$sha" "$atual" "stacks"
  soltar_troca_antes_das_stacks

  local rc_st=0
  promover_stacks "$sha" || rc_st=$?
  sair_da_fila_de_troca
  if [ "$rc_st" -ne 0 ]; then
    gravar_pontos "$repo" "$atual" "$sha"
    gravar_stacks_pendentes "$repo" "$sha"
    {
      printf '\n'
      printf '=========================================================================\n'
      printf 'PROMOCAO PARCIAL — ESTADO PARTIDO, LEIA (release %s)\n' "$repo"
      printf '=========================================================================\n'
      printf '  codigo (current): NO AR em %s%s — verbos ja servem esta rev\n' "${sha:0:7}" "${tag:+ ($tag)}"
      printf '  stack recusada  : %s — NAO subiu; seus containers seguem na arvore anterior (%s)\n' "$STACK_FALHOU" "$(curto_ou "$atual" 'nenhum')"
      if [ "${#STACKS_PROMOVER[@]}" -gt 1 ]; then
        printf '  demais stacks   : as listadas antes de %s ja foram promovidas; as depois, nao\n' "$STACK_FALHOU"
      fi
      if [ -n "${STACK_MOTIVO:-}" ]; then
        printf '  motivo (ajudante %s):\n' "$STACK_FALHOU"
        printf '%s\n' "$STACK_MOTIVO" | sed 's/^/    /'
      fi
      printf '  RETOMAR         : conserte a causa acima e repita  ops promover %s %s  (ou ops subir instancia stack:%s -d --build --force-recreate)\n' "$repo" "${sha:0:7}" "$STACK_FALHOU"
      printf '=========================================================================\n'
    } >&2
    emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "troca-parcial" "${STACK_FALHOU:-$STACK_MOTIVO}" "$atual"
    reiniciar_porta "$repo" "$sha" "$atual"
    exit "$rc_st"
  fi
  limpar_stacks_pendentes "$repo"
  gravar_etapa_pendente "$repo" "$sha" "$atual" "conferencia"

  # Estagio 3: conferencia no ar.
  # Vermelho -> current fica no sha novo, nada se expurga e sai 4; quem promoveu
  # corrige o codigo na main e promove de novo. Verde -> expurga fosseis da familia e globais.
  # Incidente #4407: a porta roda da arvore do core que estava no ar ate reiniciar_porta, que vem
  # por ultimo; expurgar essa arvore antes devolvia exit 127 a todo verbo ate a porta subir de novo.
  # Ela fica no disco nesta promocao; o expurgo seguinte (proxima promocao ou limpeza-fossil) a leva,
  # ja com a porta na arvore nova.
  if { [ "$repo" = "platafirma-porta" ] || [ "$repo" = "platafirma-leitor-escritor" ] || [ "$repo" = "platafirma-core" ] || [ "$repo" = "$FAMILIA_BIN" ]; } && [ -n "$atual" ] && [ "$atual" != "$sha" ]; then
    export PF_EXPURGO_PRESERVAR="$PROD_RAIZ/$repo/$atual"
  fi
  # Story #4500: a conferência no ar saiu da sequência do promover (vira rotina na #4513).
  [ "$PROMOVER_SEM_EXPURGO" -eq 1 ] || expurgar_release "$repo"

  gravar_etapa_pendente "$repo" "$sha" "$atual" "posto"
  sincronizar_posto_pos_promocao "$repo" "$atual" "$sha" || exit $?

  gravar_etapa_pendente "$repo" "$sha" "$atual" "fechamento"
  printf 'no ar:     %s %s%s\n' "$repo" "${sha:0:7}" "${tag:+ ($tag)}"
  [ -z "$GATE_AMBIENTE_CHAVE" ] || printf 'ambiente:  %s (%s%s)\n' "$GATE_AMBIENTE_CHAVE" "$GATE_AMBIENTE_STATUS" "${GATE_AMBIENTE_SEGUNDOS:+, ${GATE_AMBIENTE_SEGUNDOS}s}"
  if [ -n "$GATE_SUITE_STATUS" ] && [ "$GATE_SUITE_STATUS" != "n/a" ]; then
    printf 'suite:     %s%s\n' "$GATE_SUITE_STATUS" "${GATE_SUITE_DETALHE:+ ($GATE_SUITE_DETALHE)}"
  fi
  local rc_card=0
  estagio_card "$repo" "$atual" "$sha" || rc_card=$?
  [ "$rc_card" -eq 0 ] || printf 'card:      AVISO — estágio 4 saiu %s; código no ar em %s, mova o card à mão\n' "$rc_card" "${sha:0:7}" >&2
  if [ "$PROMOVER_SEM_EXPURGO" -ne 1 ]; then
    expurgar_fosseis 0 || printf 'expurgo:   AVISO — expurgo de fosseis terminou com erro; rode: ops limpar arvore-da-release\n' >&2
  fi
  limpar_etapa_pendente "$repo"
  _promover_limpar_estado_montar "$repo"
  gravar_release_unica "$repo" "$sha"
  reiniciar_porta "$repo" "$sha" "$atual"
  emitir_evento_fim_da_troca "$repo" "${stack_ref:-${repo#platafirma-}}" "$sha" "${RELEASE_FICHA_DESFECHO:-concluida}" "${RELEASE_FICHA_MOTIVO:-}" "$atual"
  fechar_reserva_promocao
  printf '%s\n' "$sha"
}

# ---- ato: reverter (removido) ----------------------------------------------------
cmd_reverter() {
  printf 'release: erro: o ato reverter foi removido (política 0009) — a volta de uma mudança é reverter o commit na main e promover (ops promover <família> <sha>)\n' >&2
  ajuda_recusar_uso "${VERBO_ATUAL:-ops}" promover --codigo ato-reverter-removido --onde "release reverter" --recebido "reverter"
}

cmd_telas() {
  local impl="$AQUI/_release/telas/telas.py"
  if [ ! -f "$impl" ]; then
    printf 'release: dependência ausente: implementacao de telas nao encontrada em %s\n' "$impl" >&2
    exit 3
  fi
  PF_PROD_RAIZ="$PROD_RAIZ" PF_ACERVO_BIN="$(achar_verbo acervo)" exec python3 "$impl" "$@"
}

cmd_migrar() {
  local impl="$AQUI/_release/migrar"
  if [ ! -f "$impl" ]; then
    printf 'release: dependência ausente: implementacao de migrar nao encontrada em %s\n' "$impl" >&2
    exit 3
  fi
  exec "${BASH:-/bin/bash}" "$impl" "$@"
}

# Biblioteca carregada por bin/ops (promover/expurgar) e pela casca de variante bin/release.

# Fila de promocao (incidente de 27/09, 14:17): duas promocoes ao mesmo tempo se atropelam.
# A do harness reinicia a porta, e o reinicio mata a outra no meio da recriacao da stack
# (rag parou as 17:17:00 UTC, o mesmo segundo do restart). Promover e reverter passam por
# UM lock da instancia: a segunda ESPERA a primeira terminar, em vez de recusar ou atropelar.
# Quem espera nao tocou nada; se a porta reiniciar enquanto espera, morre sem estado partido.
# --ensaio nao toca nada e nao entra na fila. Espera maxima: PF_PROMOCAO_ESPERA (s, default 900).
PROMOVER_SEM_EXPURGO="${PROMOVER_SEM_EXPURGO:-0}"
PROMOVER_SEM_REINICIAR_PORTA="${PROMOVER_SEM_REINICIAR_PORTA:-0}"
PF_NA_FILA_DE_TROCA=0
PF_RESERVA_PID=""
PF_RESERVA_DIR=""
PF_RESERVA_FD_ABERTO=0
PF_LOCK_FAMILIA=""

_extrair_familia_da_chamada() {
  local pular_val=0 arg alvo="" fam="" resolvido=""
  for arg in "$@"; do
    if [ "$pular_val" -eq 1 ]; then
      pular_val=0
      continue
    fi
    case "$arg" in
      arvore-da-release) continue ;;
      --etapa|--fase) pular_val=1; continue ;;
      -*) continue ;;
      *)
        alvo="$arg"
        break
        ;;
    esac
  done
  [ -n "$alvo" ] || return 0
  if [[ "$alvo" == release:* ]]; then
    if declare -F ops_resolver_alvo_release >/dev/null 2>&1; then
      resolvido="$(ops_resolver_alvo_release "$alvo" 2>/dev/null || true)"
    fi
    if [ -n "$resolvido" ]; then
      fam="${resolvido%%|*}"
    else
      local bruto="${alvo#release:}"
      fam="${bruto%%:*}"
    fi
  elif [[ "$alvo" == *@* ]]; then
    fam="${alvo%%@*}"
  else
    fam="$alvo"
  fi
  if validar_slug "$fam" 2>/dev/null; then
    printf '%s' "$fam"
  fi
}

# Reserva a árvore do harness de onde esta promoção roda, antes da primeira espera. Sem isto, a troca do
# harness no meio dela, ou a limpeza no fim dela mesma, apaga os programas que ela ainda vai chamar
# (2026.2388.dt). A trava mora no fd 11 deste processo e dos filhos dele, e cai quando o último acaba.
reservar_programas_da_promocao() {
  local arv raiz sha dir tmp
  arv="$(cd "$AQUI/.." 2>/dev/null && pwd -P)" || return 0
  raiz="$(cd "$PROD_RAIZ/$FAMILIA_BIN" 2>/dev/null && pwd -P)" || return 0
  sha="${arv##*/}"
  [ "$arv" = "$raiz/$sha" ] || return 0   # fora da release (bancada, teste): nada a reservar
  command -v flock >/dev/null || return 0
  dir="$PONTOS/.em-promocao"
  mkdir -p "$dir" || return 0
  tmp="$dir/.tmp.programas.$$"
  # a limpeza em curso termina antes de a reserva valer, como em ops_promocao_reservas.travar_imagens
  exec 11>>"$PONTOS/.imagens.lock"
  flock -x -w "${PF_RESERVA_ESPERA:-300}" 11 || printf 'fila:      AVISO — limpeza em curso há mais de %ss; reserva dos programas gravada sem esperar\n' "${PF_RESERVA_ESPERA:-300}" >&2
  exec 12>"$tmp"
  flock -x 12
  printf '{"versao": 1, "familia": "%s", "sha": "%s", "pid": %s, "papel": "programas", "venvs": [], "imagens": []}\n' \
    "$FAMILIA_BIN" "$sha" "$$" >&12
  mv -f "$tmp" "$dir/programas-$FAMILIA_BIN.$$.json"
  exec 11>&12 12>&-
  return 0
}

# Hierarquia estrita de locks (story #4590):
#   1. $PONTOS/.promocao.lock (LOCK_SH, fd 8) — sinaliza promocao viva para bin/_infra/limpeza-fossil
#   2. $PONTOS/<familia>/.promocao.lock (LOCK_EX, fd 9) — serializa promocoes da mesma familia
#   3. $PONTOS/.em-promocao/<familia>.<pid>.json (LOCK_EX) — reserva artefatos em voo contra expurgo
#      (a dos programas, programas-<familia>.<pid>.json no fd 11, abre antes da trava 1 e não espera nenhuma)
#   4. $PONTOS/.troca.lock (LOCK_EX, fd 7) — serializa a compilação das projeções e a troca de current e dos
#      atalhos; o ensaio corre antes dela e as stacks sobem depois (soltar_troca_antes_das_stacks)
#      (a promoção da platafirma-ui toma a trava 2 da família de cada cópia da Taipa que refaz, no fd 13)
#   5. $PONTOS/.dev-ipam.lock (LOCK_EX, folha) — serializa IPAM /26 dentro de ops_dev_implantacao.py
entrar_na_fila_de_promocao() {  # $1=ato ; resto = args do ato
  local ato="$1"; shift
  local a
  for a in "$@"; do [ "$a" = "--ensaio" ] && return 0; done
  # reentrada: o promover que reverte sozinho chama `release reverter` como filho, e o pai ja
  # tem a vez. Esperar aqui seria esperar por si mesmo ate estourar a espera.
  [ -z "${PF_PROMOCAO_NA_FILA:-}" ] || return 0
  command -v flock >/dev/null || { printf 'release: dependência ausente: flock (util-linux) — a fila de promoção precisa dele\n' >&2; exit 3; }
  local espera="${PF_PROMOCAO_ESPERA:-900}"
  local lock="$PONTOS/.promocao.lock" dono="$PONTOS/.promocao.dono"
  mkdir -p "$PONTOS"
  exec 8>>"$lock"
  if ! flock -s -n 8; then
    printf 'fila:      promoção em andamento (%s) — aguardando a vez, até %ss\n' \
      "$(cat "$dono" 2>/dev/null || printf 'dono desconhecido')" "$espera" >&2
    if ! flock -s -w "$espera" 8; then
      printf 'release: promoção em andamento há mais de %ss (%s) — nada tocado; rode de novo depois\n' \
        "$espera" "$(cat "$dono" 2>/dev/null || printf 'dono desconhecido')" >&2
      exit 3
    fi
    printf 'fila:      a vez chegou\n' >&2
  fi
  local fam
  fam="$(_extrair_familia_da_chamada "$@")"
  if [ -n "$fam" ]; then
    local lock_fam="$PONTOS/$fam/.promocao.lock" dono_fam="$PONTOS/$fam/.promocao.dono"
    mkdir -p "$PONTOS/$fam"
    exec 9>>"$lock_fam"
    if ! flock -x -n 9; then
      printf 'fila:      promoção de %s em andamento (%s) — aguardando a vez, até %ss\n' \
        "$fam" "$(cat "$dono_fam" 2>/dev/null || printf 'dono desconhecido')" "$espera" >&2
      if ! flock -x -w "$espera" 9; then
        printf 'release: promoção de %s em andamento há mais de %ss (%s) — nada tocado; rode de novo depois\n' \
          "$fam" "$espera" "$(cat "$dono_fam" 2>/dev/null || printf 'dono desconhecido')" >&2
        exit 3
      fi
      printf 'fila:      a vez de %s chegou\n' "$fam" >&2
    fi
    printf '%s %s · pid %s · cadeira %s · desde %s\n' "$ato" "$*" "$$" "${CADEIRA:-?}" "$(date -Is)" > "$dono_fam"
    PF_LOCK_FAMILIA="$fam"
  fi
  printf '%s %s · pid %s · cadeira %s · desde %s\n' "$ato" "$*" "$$" "${CADEIRA:-?}" "$(date -Is)" > "$dono" 2>/dev/null || true
  export PF_PROMOCAO_NA_FILA="$$"
  esperar_reinicio_pendente_porta
}

abrir_reserva_promocao() {  # $1=repo $2=sha
  local repo="$1" sha="$2" mod="$AQUI/../lib/ops_promocao_reservas.py"
  fechar_reserva_promocao || true
  [ -f "$mod" ] || return 0
  command -v python3 >/dev/null 2>&1 || return 0
  mkdir -p "$PONTOS"
  PF_RESERVA_DIR="$(mktemp -d "${TMPDIR:-/tmp}/pf-reserva.XXXXXX")"
  mkfifo "$PF_RESERVA_DIR/in"
  local pronto="$PF_RESERVA_DIR/pronto"
  python3 "$mod" segurar \
    --pontos "$PONTOS" \
    --familia "$repo" \
    --sha "$sha" \
    --arquivo-pronto "$pronto" \
    --esperar-stdin \
    <"$PF_RESERVA_DIR/in" >/dev/null 3>&- 4>&- 7>&- 8>&- 9>&- &
  PF_RESERVA_PID=$!
  exec 10>"$PF_RESERVA_DIR/in"
  PF_RESERVA_FD_ABERTO=1
  if [ -z "${PROMO_LOG:-}" ]; then
    trap '_promover_sair_limpo $?' EXIT
    trap '_promover_sair_limpo 143' TERM
  fi
  # A reserva espera a limpeza em curso acabar. Seguir antes dela é montar o que a limpeza ainda apaga.
  local fim=$(( SECONDS + ${PF_RESERVA_ESPERA:-300} ))
  while [ ! -f "$pronto" ] && [ "$SECONDS" -lt "$fim" ] && kill -0 "$PF_RESERVA_PID" 2>/dev/null; do
    sleep 0.02
  done
  [ -f "$pronto" ] || printf 'fila:      AVISO — reserva de %s não abriu; a limpeza de outra promoção pode apagar o que esta montar\n' "$repo" >&2
  return 0
}

atualizar_reserva_promocao() {  # [--venv <v>]... [--imagem <img>]...
  [ "$PF_RESERVA_FD_ABERTO" -eq 1 ] || return 0
  [ -n "$PF_RESERVA_PID" ] && kill -0 "$PF_RESERVA_PID" 2>/dev/null || return 0
  local linha
  linha="$(python3 - "$@" <<'PY' 2>/dev/null || true
import json, sys
venvs, imagens = [], []
args = sys.argv[1:]
i = 0
while i < len(args):
    if args[i] == "--venv" and i + 1 < len(args):
        venvs.append(args[i + 1])
        i += 2
    elif args[i] == "--imagem" and i + 1 < len(args):
        imagens.append(args[i + 1])
        i += 2
    else:
        i += 1
if venvs or imagens:
    print(json.dumps({"venvs": venvs, "imagens": imagens, "acrescentar": True}, ensure_ascii=False))
PY
)"
  [ -n "$linha" ] && printf '%s\n' "$linha" >&10 2>/dev/null || true
  return 0
}

_registrar_artefatos_reserva() {  # $1=repo $2=sha
  local repo="$1" sha="$2" v pkg="$PROD_RAIZ/$1/$2/src/base/package.json" ver_ui=""
  local -a rargs=()
  for v in "${VENVS_PRONTOS[@]+"${VENVS_PRONTOS[@]}"}"; do
    [ -n "$v" ] && rargs+=(--venv "$v")
  done
  if [ -f "$pkg" ]; then
    ver_ui="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("version") or "")' "$pkg" 2>/dev/null || true)"
    [ -n "$ver_ui" ] && rargs+=(--imagem "platafirma/ui:$ver_ui")
  fi
  [ "${#rargs[@]}" -gt 0 ] && atualizar_reserva_promocao "${rargs[@]}"
  return 0
}

fechar_reserva_promocao() {
  if [ "${PF_RESERVA_FD_ABERTO:-0}" -eq 1 ]; then
    exec 10>&- || true
    PF_RESERVA_FD_ABERTO=0
  fi
  if [ -n "${PF_RESERVA_PID:-}" ]; then
    kill "$PF_RESERVA_PID" 2>/dev/null || true
    wait "$PF_RESERVA_PID" 2>/dev/null || true
    PF_RESERVA_PID=""
  fi
  if [ -n "${PF_RESERVA_DIR:-}" ]; then
    rm -rf "$PF_RESERVA_DIR" 2>/dev/null || true
    PF_RESERVA_DIR=""
  fi
  return 0
}

entrar_na_fila_de_troca() {  # $1=repo $2=sha
  local repo="$1" sha="$2"
  [ "${PF_NA_FILA_DE_TROCA:-0}" -eq 0 ] || return 0
  tempo_etapa "fila da troca"
  command -v flock >/dev/null || { printf 'release: dependência ausente: flock (util-linux) — a fila de troca precisa dele\n' >&2; exit 3; }
  local espera="${PF_TROCA_ESPERA:-900}"
  local lock="$PONTOS/.troca.lock" dono="$PONTOS/.troca.dono"
  mkdir -p "$PONTOS"
  exec 7>>"$lock"
  if ! flock -x -n 7; then
    printf 'fila:      troca no host em andamento (%s) — aguardando .troca.lock, até %ss\n' \
      "$(cat "$dono" 2>/dev/null || printf 'dono desconhecido')" "$espera" >&2
    if ! flock -x -w "$espera" 7; then
      printf 'release: troca no host em andamento há mais de %ss (%s) — current intacto; rode de novo depois\n' \
        "$espera" "$(cat "$dono" 2>/dev/null || printf 'dono desconhecido')" >&2
      exec 7>&- || true
      exit 3
    fi
    printf 'fila:      vez da troca para %s chegou\n' "$repo" >&2
  fi
  printf 'trocar %s %s · pid %s · cadeira %s · desde %s\n' "$repo" "${sha:0:7}" "$$" "${CADEIRA:-?}" "$(date -Is)" > "$dono"
  PF_NA_FILA_DE_TROCA=1
}

sair_da_fila_de_troca() {
  if [ "${PF_NA_FILA_DE_TROCA:-0}" -eq 1 ]; then
    exec 7>&- || true
    PF_NA_FILA_DE_TROCA=0
  fi
  return 0
}

# As stacks de cada família sobem sem segurar as outras. A exceção é o catálogo, de onde toda família
# compila as projeções: quem o recria segura a trava até ele voltar.
soltar_troca_antes_das_stacks() {
  case " ${STACKS_PROMOVER[*]-} " in
    *" olaria "*|*" casa-db "*) return 0 ;;
  esac
  sair_da_fila_de_troca
}

# Segura a promoção da família dona da stack enquanto outra promoção mexe nos contêineres dela. A trava
# mora no fd 13; a chamada seguinte, ou fechar o fd, a solta.
segurar_familia_da_stack() {  # $1=stack ; 0 segura ou nada a segurar, 1 não conseguiu na espera
  local fam
  exec 13>&-
  fam="$(ops_repositorio_da_stack "$1")" || return 0
  if [ -z "$fam" ] || [ "$fam" = "${PF_LOCK_FAMILIA:-}" ]; then
    return 0
  fi
  mkdir -p "$PONTOS/$fam"
  exec 13>>"$PONTOS/$fam/.promocao.lock"
  flock -x -w "${PF_PROMOCAO_ESPERA:-900}" 13
}

# DT 1199: o promover do core agenda `ops reiniciar porta` destacado para 5 s depois e sai,
# soltando o flock antes de o reinício acontecer. A promoção seguinte espera o reinício
# concluir antes de tocar o current, evitando morrer com SIGTERM (143) no meio do caminho.
esperar_reinicio_pendente_porta() {
  local marcador="$PONTOS/.porta.reinicio_pendente"
  [ -f "$marcador" ] || return 0
  local agendado_em porta_inicio espera_max janela passo agora decorrido
  agendado_em="$(sed -n 's/^agendado_em=//p' "$marcador" | head -n 1)"
  porta_inicio="$(sed -n 's/^porta_inicio=//p' "$marcador" | head -n 1)"
  espera_max="${PF_PORTA_REINICIO_ESPERA:-60}"
  janela="${PF_PORTA_REINICIO_JANELA:-10}"
  passo="${PF_PORTA_REINICIO_PASSO:-1}"
  [[ "$agendado_em" =~ ^[0-9]+$ ]] || { rm -f "$marcador"; return 0; }
  agora="$(date +%s)"
  decorrido=$(( agora - agendado_em ))
  if [ "$decorrido" -ge "$espera_max" ]; then
    rm -f "$marcador"
    return 0
  fi
  printf 'fila:      reinício pendente da porta — aguardando voltar antes de tocar o current\n' >&2
  local xdg="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
  local dbus="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$xdg/bus}"
  while true; do
    agora="$(date +%s)"
    decorrido=$(( agora - agendado_em ))
    if [ -n "$porta_inicio" ] && [ "$porta_inicio" != "0" ] && command -v systemctl >/dev/null 2>&1; then
      local estado_p inicio_p
      estado_p="$(XDG_RUNTIME_DIR="$xdg" DBUS_SESSION_BUS_ADDRESS="$dbus" \
        systemctl --user show -p ActiveState --value porta.service 2>/dev/null || true)"
      inicio_p="$(XDG_RUNTIME_DIR="$xdg" DBUS_SESSION_BUS_ADDRESS="$dbus" \
        systemctl --user show -p ActiveEnterTimestampMonotonic --value porta.service 2>/dev/null || true)"
      if [ "$estado_p" = "active" ] && [ -n "$inicio_p" ] && [ "$inicio_p" != "$porta_inicio" ]; then
        rm -f "$marcador"
        printf 'fila:      porta voltou — seguindo com a promoção\n' >&2
        return 0
      fi
    else
      if [ "$decorrido" -ge "$janela" ]; then
        rm -f "$marcador"
        printf 'fila:      janela de reinício da porta cumprida — seguindo com a promoção\n' >&2
        return 0
      fi
    fi
    if [ "$decorrido" -ge "$espera_max" ]; then
      rm -f "$marcador"
      printf 'fila:      AVISO — espera por reinício da porta passou de %ss; seguindo\n' "$espera_max" >&2
      return 0
    fi
    sleep "$passo"
  done
}

# ---- expurgo de fósseis (política 0000 e política 0009) --------------------------
# Deixa em $PROD_RAIZ e Docker só o que a release no ar (current) usa.
expurgar_fosseis() {  # $1=ver (0=apaga, 1=mostra o que sairia)
  tempo_etapa "limpeza"
  local ver="${1:-0}" ab_dir="${PF_ABERTURA_DIR:-$PLATAFIRMA_INSTANCIA/var/abertura-""publicada}"
  python3 - "$PROD_RAIZ" "$PONTOS" "$ab_dir" "$VENVS" "$ver" "$AQUI/_release/expurgo" "$AQUI/../lib/ops_promocao_reservas.py" "${PF_LOCK_FAMILIA:-}" <<'PY'
import fcntl
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

prod_raiz = Path(sys.argv[1])
pontos = Path(sys.argv[2])
abertura_dir = Path(sys.argv[3])
venvs_reg = Path(sys.argv[4])
ver = sys.argv[5] == "1"
expurgo_path = Path(sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] else None
reservas_path = Path(sys.argv[7]) if len(sys.argv) > 7 and sys.argv[7] else None
familia_propria = sys.argv[8] if len(sys.argv) > 8 else ""

removidos = []


def _tornar_gravavel(alvo: Path) -> None:
    if alvo.is_symlink():
        return
    try:
        st = alvo.lstat()
        os.chmod(alvo, st.st_mode | stat.S_IWUSR | (stat.S_IXUSR if stat.S_ISDIR(st.st_mode) else 0))
    except OSError:
        pass
    if alvo.is_dir():
        for raiz, dirs, arqs in os.walk(alvo, topdown=True, followlinks=False):
            rp = Path(raiz)
            for nome in dirs:
                p = rp / nome
                if not p.is_symlink():
                    try:
                        os.chmod(p, p.lstat().st_mode | stat.S_IWUSR | stat.S_IXUSR)
                    except OSError:
                        pass
            for nome in arqs:
                p = rp / nome
                if not p.is_symlink():
                    try:
                        os.chmod(p, p.lstat().st_mode | stat.S_IWUSR)
                    except OSError:
                        pass


PRESERVAR = {os.path.realpath(p) for p in os.environ.get("PF_EXPURGO_PRESERVAR", "").split(os.pathsep) if p}
EM_USO: dict[str, list[str]] = {}
if expurgo_path is not None and expurgo_path.is_file():
    try:
        _loader = importlib.machinery.SourceFileLoader("pf_release_expurgo_fosseis", str(expurgo_path))
        _spec = importlib.util.spec_from_loader(_loader.name, _loader)
        if _spec is not None:
            _mod = importlib.util.module_from_spec(_spec)
            sys.modules[_loader.name] = _mod
            _loader.exec_module(_mod)
            EM_USO = _mod.coletar_em_uso(prod_raiz)
    except Exception as exc:
        print(f"expurgo:   AVISO — nao li uso de conteineres/processos ({exc})", file=sys.stderr)
        EM_USO = {}

FAMILIAS_EM_PROMOCAO_SEGURA: frozenset[str] = frozenset()
registros_venvs = [venvs_reg]
_trava_limpeza = None


def _venv_em_promocao(_nome: str) -> bool:
    return False


if reservas_path is not None and reservas_path.is_file():
    try:
        _rspec = importlib.util.spec_from_file_location("ops_promocao_reservas", str(reservas_path))
        if _rspec is not None and _rspec.loader is not None:
            _rmod = importlib.util.module_from_spec(_rspec)
            sys.modules[_rspec.name] = _rmod
            _rspec.loader.exec_module(_rmod)
            if not ver:
                # Fica segura até este processo acabar: reserva nova espera a remoção terminar.
                _trava_limpeza = _rmod.travar_imagens(pontos)
                _trava_limpeza.__enter__()
            _prot = _rmod.coletar_protegidos(pontos)
            registros_venvs = _rmod.registros_de_venvs(prod_raiz, venvs_reg, _prot.arvores)
            # A promoção que limpa já reservou cada venv que montou: o resto da família dela é sobra.
            _stacks_em_promocao = _rmod.stacks_em_promocao(_prot.familias - {familia_propria}, registros_venvs)

            def _venv_em_promocao(nome: str) -> bool:
                return _rmod.venv_em_promocao(nome, _stacks_em_promocao)

            FAMILIAS_EM_PROMOCAO_SEGURA = _prot.familias_seguras
            for _arv in _prot.arvores:
                _real_arv = os.path.realpath(prod_raiz / _arv)
                EM_USO.setdefault(_real_arv, []).append("em promoção")
            for _vref in _prot.venvs:
                _pv = Path(_vref) if Path(_vref).is_absolute() else (prod_raiz / "venv" / _vref)
                _real_v = os.path.realpath(_pv)
                EM_USO.setdefault(_real_v, []).append("em promoção")
    except Exception as exc:
        print(f"expurgo:   AVISO — falha ao ler reservas em .em-promocao ({exc})", file=sys.stderr)

def _apagar(alvo: Path, rotulo: str) -> None:
    if not alvo.exists() and not alvo.is_symlink():
        return
    real_alvo = os.path.realpath(alvo)
    if real_alvo in PRESERVAR:
        print(f"mantido:   {rotulo} (porta ainda nela ate religar, #4407)")
        return
    if real_alvo in EM_USO:
        print(f"mantido:   {rotulo} (em uso por {', '.join(EM_USO[real_alvo])}, #4456)")
        return
    if ver:
        print(f"sairia:    {rotulo} ({alvo})")
        removidos.append(rotulo)
        return
    if alvo.is_symlink() or alvo.is_file():
        alvo.unlink()
    elif alvo.is_dir():
        _tornar_gravavel(alvo)
        shutil.rmtree(alvo)
    removidos.append(rotulo)


# 1. Raiz de /opt/platafirma: diretórios fósseis anterior e v<semver> (ex.: v0.1.0, v0.2.0)
if prod_raiz.is_dir():
    for entry in sorted(prod_raiz.iterdir()):
        nome = entry.name
        if nome == "anterior" or re.fullmatch(r"v\d+.*", nome):
            _apagar(entry, f"raiz:{nome}")

    # 2. Por família: remove anterior e todas as árvores de revisão que não são o current.
    # Incidente #4962: serializa cada outra família via LOCK_EX|LOCK_NB em <pontos>/<familia>/.promocao.lock
    # e re-resolve current sob o lock para não apagar árvore recém-promovida por outra cadeira.
    for entry in sorted(prod_raiz.iterdir()):
        nome = entry.name
        if nome in ("current", "venv", "terceiros", "anterior", "projecoes", "ferramentas") or re.fullmatch(r"v\d+.*", nome):
            continue
        if not entry.is_dir() or entry.is_symlink():
            continue
        lock_fh = None
        if not ver and nome != familia_propria:
            lock_path = pontos / nome / ".promocao.lock"
            try:
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                lock_fh = open(lock_path, "a+", encoding="utf-8")
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if lock_fh is not None:
                    lock_fh.close()
                print(f"mantido:   familia:{nome} (em promoção — lock ativo)")
                continue
            except OSError:
                if lock_fh is not None:
                    lock_fh.close()
                    lock_fh = None
        try:
            cur = entry / "current"
            ant = entry / "anterior"
            if ant.exists() or ant.is_symlink():
                _apagar(ant, f"anterior:{nome}")
            ponto_ant = pontos / nome / "anterior"
            if ponto_ant.exists() or ponto_ant.is_symlink():
                _apagar(ponto_ant, f"ponto-anterior:{nome}")
            if not cur.exists():
                continue
            try:
                cur_real = cur.resolve()
            except OSError:
                continue
            if nome in FAMILIAS_EM_PROMOCAO_SEGURA:
                print(f"mantido:   familia:{nome} (em promoção — modo seguro)")
                continue
            for filho in sorted(entry.iterdir()):
                if filho.name in ("current", ".repo.git", "anterior"):
                    continue
                try:
                    filho_real = filho.resolve()
                    if filho_real == cur_real:
                        continue
                    if cur.exists() and filho_real == cur.resolve():
                        continue
                except OSError:
                    continue
                _apagar(filho, f"arvore:{nome}/{filho.name[:12]}")
        finally:
            if lock_fh is not None:
                try:
                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                lock_fh.close()

    # 3. Atalhos quebrados em /opt/platafirma/current/
    atalhos = prod_raiz / "current"
    if atalhos.is_dir() and not atalhos.is_symlink():
        for entry in sorted(atalhos.iterdir()):
            if entry.is_symlink() and not entry.exists():
                _apagar(entry, f"atalho-quebrado:{entry.name}")

    # 4. Venvs fora do current em /opt/platafirma/current/venv e /opt/platafirma/venv
    chaves_declaradas = None
    for registro in registros_venvs:
        if not registro.is_file():
            continue
        try:
            dados = json.loads(registro.read_text(encoding="utf-8"))
            if isinstance(dados, dict):
                chaves_declaradas = (chaves_declaradas or set()) | {
                    k for k, v in dados.items()
                    if not k.startswith("_") and k != "repositorios" and isinstance(v, dict)
                }
        except (OSError, ValueError):
            continue

    venvs_em_uso: set[Path] = set()
    atalhos_venv = atalhos / "venv"
    if atalhos_venv.is_dir():
        for entry in sorted(atalhos_venv.iterdir()):
            if not entry.is_symlink():
                continue
            invalido = not entry.exists()
            nao_declarado = (chaves_declaradas is not None and entry.name not in chaves_declaradas)
            if invalido or nao_declarado:
                _apagar(entry, f"atalho-venv:{entry.name}")
            else:
                try:
                    venvs_em_uso.add(entry.resolve())
                except OSError:
                    pass

    venv_dir = prod_raiz / "venv"
    if venv_dir.is_dir():
        for entry in sorted(venv_dir.iterdir()):
            try:
                real = entry.resolve()
            except OSError:
                real = entry
            if real not in venvs_em_uso:
                if _venv_em_promocao(entry.name):
                    print(f"mantido:   venv:{entry.name} (família em promoção)")
                    continue
                _apagar(entry, f"venv:{entry.name}")

# 5. Abertura publicada (fóssil após migração para a casa nova)
if abertura_dir.exists() or abertura_dir.is_symlink():
    _apagar(abertura_dir, "abertura-publicada")
ponto_ab = pontos / "abertura"
if ponto_ab.exists() or ponto_ab.is_symlink():
    _apagar(ponto_ab, "ponto:abertura")

verbo = "sairiam" if ver else "saíram"
print(f"expurgo:   {len(removidos)} fóssil(eis) {verbo} do disco")
PY

  if [ "${PF_RELEASE_EXPURGO_DOCKER:-1}" != "0" ] && [ -x "$AQUI/_infra/imagens" ] && command -v docker >/dev/null 2>&1; then
    if [ "$ver" -eq 1 ]; then
      "$AQUI/_infra/imagens" limpar --ver || true
    else
      "$AQUI/_infra/imagens" limpar || true
    fi
  fi
}

PROJECAO_PENDENTE_DIGEST=""
PROJECAO_PENDENTE_ARVORE=""
PROJECAO_ATIVADA=0

_python_compilador_projecoes() {
  local cand
  for cand in "$ATALHOS/venv/harness/bin/python" "$ATALHOS/venv/porta/bin/python" "$PLATAFIRMA_RELEASE/venv/harness/bin/python" "$PROD_RAIZ"/venv/harness-*/bin/python; do
    if [ -x "$cand" ]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  printf 'python3\n'
}

_arvore_harness_para_projecoes() {  # $1=repo $2=sha
  local repo="${1:-}" sha="${2:-}"
  if [ "$repo" = "$FAMILIA_BIN" ] && [ -n "$sha" ] && [ -d "$PROD_RAIZ/$repo/$sha/lib/projecoes" ]; then
    printf '%s\n' "$PROD_RAIZ/$repo/$sha"
    return 0
  fi
  if [ -d "$PROD_RAIZ/$FAMILIA_BIN/current/lib/projecoes" ]; then
    (cd "$PROD_RAIZ/$FAMILIA_BIN/current" && pwd -P)
    return 0
  fi
  if [ -d "$AQUI/../lib/projecoes" ]; then
    (cd "$AQUI/.." && pwd -P)
    return 0
  fi
  return 1
}

compilar_projecoes_release() {  # $1=repo $2=sha $3=ensaio(0|1)
  tempo_etapa "troca"
  local repo="$1" sha="$2" modo_ensaio="${3:-0}"
  PROJECAO_PENDENTE_DIGEST=""
  PROJECAO_PENDENTE_ARVORE=""
  [ "${PF_PROJECOES_DESLIGADO:-0}" != "1" ] || return 0
  if [ "${PF_VISTA_ALCANCE_DESLIGADO:-0}" = "1" ] \
    && [ "${PF_PIPELINES_DESLIGADO:-0}" = "1" ] \
    && [ "${PF_AJUDA_DESLIGADO:-0}" = "1" ]; then
    return 0
  fi
  local py arvore_harness
  py="$(_python_compilador_projecoes)"
  arvore_harness="$(_arvore_harness_para_projecoes "$repo" "$sha")" || return 0
  local args=(compilar --raiz "$PROJECOES_DIR" --arvore "$arvore_harness" --revisao "$sha" --json)
  [ "$modo_ensaio" -eq 0 ] || args+=(--ensaio)
  # Só na subida de core, casa ou motor a árvore candidata difere da corrente, que o compilador
  # já acha sozinho; nas outras, a opção quebraria a volta a um harness anterior a ela.
  if [ -d "$PROD_RAIZ/$repo/$sha" ]; then
    case "$repo" in
      platafirma-core) args+=(--arvore-core "$PROD_RAIZ/$repo/$sha") ;;
      platafirma-casa) args+=(--arvore-casa "$PROD_RAIZ/$repo/$sha") ;;
      platafirma-motor) args+=(--arvore-motor "$PROD_RAIZ/$repo/$sha") ;;
    esac
  fi
  local saida rc_pr=0
  saida="$(PYTHONPATH="$arvore_harness/lib${PYTHONPATH:+:$PYTHONPATH}" "$py" -m projecoes.compilador "${args[@]}")" || rc_pr=$?
  if [ "$rc_pr" -ne 0 ]; then
    printf 'release: recusa: compilação de projeções falhou na rev %s (exit %s) — current intacto\n' "${sha:0:7}" "$rc_pr" >&2
    return "$rc_pr"
  fi
  local info compilada herdada fluxos_alterados digest aviso
  info="$("$py" -c '
import json, sys
d = json.loads(sys.stdin.read())
print(
    "1" if d.get("compilada") else "0",
    "1" if d.get("herdada") else "0",
    "1" if d.get("fluxos_alterados") else "0",
    d.get("digest") or "",
)
print((d.get("aviso") or "").replace("\n", " ").strip())
' <<<"$saida" 2>/dev/null || true)"
  {
    read -r compilada herdada fluxos_alterados digest
    IFS= read -r aviso
  } <<<"$info"
  if [ "$herdada" = "1" ]; then
    if [ -z "$aviso" ]; then
      if [ "$fluxos_alterados" = "1" ]; then
        aviso="aviso: catálogo fora do ar; cópia anterior mantida — o fluxo novo não entrou"
      else
        aviso="aviso: catálogo fora do ar; cópia anterior mantida"
      fi
    fi
    printf 'projecoes: %s\n' "$aviso" >&2
  fi
  if [ "$compilada" = "1" ] && [ -n "$digest" ] && [ "$modo_ensaio" -eq 0 ]; then
    PROJECAO_PENDENTE_DIGEST="$digest"
    PROJECAO_PENDENTE_ARVORE="$arvore_harness"
  fi
  return 0
}

_resumo_mudanca_catalogo_porta() {  # $1=python $2=porta_json_antigo $3=porta_json_novo
  local py="$1" arq_ant="$2" arq_novo="$3"
  [ -r "$arq_ant" ] && [ -r "$arq_novo" ] || return 0
  "$py" - "$arq_ant" "$arq_novo" <<'PY' 2>/dev/null || true
import json
import sys


def _mapa_visivel(caminho: str) -> dict[str, tuple[str, ...]]:
    with open(caminho, encoding="utf-8") as fh:
        doc = json.load(fh)
    if not isinstance(doc, dict):
        return {}
    out: dict[str, tuple[str, ...]] = {}
    for secao in ("verbos", "transporte"):
        itens = doc.get(secao)
        if not isinstance(itens, dict):
            continue
        for slug, atr in itens.items():
            if not isinstance(atr, dict):
                continue
            if not bool(atr.get("modelo", True)):
                continue
            nome = str(atr.get("nome") or slug).strip() or str(slug)
            atos_raw = atr.get("atos")
            atos = (
                tuple(sorted({str(a).strip() for a in atos_raw if str(a).strip()}))
                if isinstance(atos_raw, list)
                else ()
            )
            out[nome] = atos
    return out


try:
    ant = _mapa_visivel(sys.argv[1])
    novo = _mapa_visivel(sys.argv[2])
except Exception:
    sys.exit(0)

if ant == novo:
    sys.exit(0)

partes: list[str] = []
adicionados = sorted(set(novo) - set(ant))
retirados = sorted(set(ant) - set(novo))
atos_mudaram = sorted(k for k in (set(ant) & set(novo)) if ant[k] != novo[k])
if adicionados:
    partes.append("verbos adicionados: " + ", ".join(adicionados))
if retirados:
    partes.append("verbos retirados: " + ", ".join(retirados))
if atos_mudaram:
    partes.append("atos alterados em: " + ", ".join(atos_mudaram))
print("; ".join(partes))
PY
}

ativar_projecao_release() {
  tempo_etapa "troca"
  [ -n "${PROJECAO_PENDENTE_DIGEST:-}" ] || return 0
  local py arvore_harness mudanca_porta=""
  py="$(_python_compilador_projecoes)"
  arvore_harness="${PROJECAO_PENDENTE_ARVORE:-$(_arvore_harness_para_projecoes "" "" || true)}"
  [ -n "$arvore_harness" ] || arvore_harness="$(cd "$AQUI/.." && pwd -P)"
  mudanca_porta="$(_resumo_mudanca_catalogo_porta "$py" "$PROJECOES_DIR/current/porta.json" "$PROJECOES_DIR/$PROJECAO_PENDENTE_DIGEST/porta.json" || true)"
  PYTHONPATH="$arvore_harness/lib${PYTHONPATH:+:$PYTHONPATH}" \
    "$py" -m projecoes.compilador ativar "$PROJECAO_PENDENTE_DIGEST" --raiz "$PROJECOES_DIR" || return $?
  if [ -n "$mudanca_porta" ]; then
    printf 'aviso:     catálogo da porta mudou (%s) — clientes MCP abertos precisam reconectar (/mcp)\n' "$mudanca_porta" >&2
  fi
  PROJECAO_PENDENTE_DIGEST=""
  PROJECAO_PENDENTE_ARVORE=""
  PROJECAO_ATIVADA=1
  return 0
}

cmd_despachar() {
  local py="$PLATAFIRMA_RELEASE/venv/harness/bin/python"
  [ -x "$py" ] || py="python3"
  (
    cd "$AQUI/.."
    PF_HARNESS_DIR="${PF_HARNESS_DIR:-$AQUI/..}" \
    PYTHONPATH="$AQUI/../lib" \
      "$py" -m despacho.borda release despachar "$@"
  )
}

cmd_ler_ou_execucao() {
  if [ "${1:-}" = "execucao" ]; then
    local py="$PLATAFIRMA_RELEASE/venv/harness/bin/python"
    [ -x "$py" ] || py="python3"
    (
      cd "$AQUI/.."
      PF_HARNESS_DIR="${PF_HARNESS_DIR:-$AQUI/..}" \
      PYTHONPATH="$AQUI/../lib" \
        "$py" -m despacho.borda release ler "$@"
    )
    return $?
  fi
  cmd_ler "$@"
}

cmd_expurgar() {
  local ver=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --ver) ver=1; shift ;;
      -*) ajuda_recusar_flag "${VERBO_ATUAL:-ops}" limpar "$1" ;;
      *) ajuda_recusar_uso "${VERBO_ATUAL:-ops}" limpar --recebido "$1" ;;
    esac
  done
  expurgar_fosseis "$ver"
}

# Fim da biblioteca compartilhada de release (carregada por bin/ops e bin/release).
