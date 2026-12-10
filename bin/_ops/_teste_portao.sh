#!/usr/bin/env bash
# teste — roda a suíte do repositório
# capacidade: operacao
# dono: ti
# classe: C
# use para: ANTES de entregar código, «roda os testes», «a suíte passa?»
# atos: rodar (leitura, operacao), detectar (leitura, operacao), inventario (leitura, operacao), bench (leitura, operacao)
# forma: predicado
# cauda: sim
#
# Verbo de execucao de testes.
# A unidade de teste é a stack ou repositório resolvido pelo registro único
# (bin/_release/registro.py, registro/venvs.json). Substitui a escada heurística
# de interpretador pela resolução canônica.
#
# Linha de corte com `conferir`: `conferir` verifica a PLATAFORMA (declarado x servido).
# `teste` e `lint` verificam o CÓDIGO de um repositório ou stack.
#
# Atos:
#   rodar       roda a suite de teste (verde/vermelha, bloco fixo, veredito memoizado)
#   detectar    mostra stack, runner, chave, caminho e a linha que rodaria
#   inventario  lista arquivos de teste (em portão ou fora, fóssil: não medido)
#   bench       roda instrumento de medição/benchmark na bancada com credenciais do banco
set -uo pipefail

. "$(dirname "$(dirname "$(readlink -f "$0")")")/../lib/raizes.sh"
. "$(dirname "$(dirname "$(readlink -f "$0")")")/../lib/venv.sh"
. "$(dirname "$(dirname "$(readlink -f "$0")")")/../lib/terceiros.sh"
. "$(dirname "$(dirname "$(readlink -f "$0")")")/../lib/ajuda/servir.sh"
PF_VENV_PREFIXO="teste"

carregar_ambiente_banco() {
  local stack="${1:-rag}" k v
  local script_py="$(dirname "$(dirname "$(readlink -f "$0")")")/../lib/ambiente_banco.py"
  if [ -f "$script_py" ]; then
    while IFS='=' read -r k v; do
      [ -n "$k" ] && export "$k=$v"
    done < <(python3 "$script_py" "$stack" 2>/dev/null)
  fi
}

# degrau de cada prova da rodada: pequeno, imagem, rodada ou preparo, pelo caminho que o runner recebe
declare -A DEGRAU_DE_ALVO=()

BANCADA=""
VERBO="$(basename "$0")"
REGISTRO="$(dirname "$(dirname "$(readlink -f "$0")")")/_release/registro.py"

# Preenchidos pela resolução no registro
REG_FAMILIA=""; REG_LOCK=""; REG_SUBARVORE=""; REG_ESTEIRA=""; REG_STACK=""; REG_TESTES=""
CHAVE_PY=""; CHAVE_HASH=""; CHAVE_DEST=""

uso() {
  ajuda_atender_se_pedida "${VERBO_ATUAL:-ops}" --help
}

morre() { printf '%s: %s\n' "$VERBO" "$1" >&2; exit "${2:-3}"; }

avisa_deprecado() {  # uma vez por sessão
  local aviso="$1" chave="$2"
  local sess_dir="/tmp/platafirma-avisos-${PF_SESSAO:-${USER:-default}}"
  mkdir -p "$sess_dir" 2>/dev/null || true
  local trava="$sess_dir/teste_$chave"
  if [ ! -f "$trava" ]; then
    touch "$trava" 2>/dev/null || true
    printf '%s: aviso: %s\n' "$VERBO" "$aviso" >&2
  fi
}

# uma rodada por bancada. A chamada que perdeu a conexão com a porta segue no host, e a
# repetida subia outra na mesma bancada: as duas disputavam o Chromium e o node_modules da stack e
# reprovavam juntas. A rodada de topo segura um flock por clone e exporta PF_TESTE_TRAVA; as rodadas
# filhas do portão (que o próprio teste dispara, em paralelo, na mesma bancada) herdam e não travam.
# A segunda rodada de fora não espera: recusa com exit 7 e diz quem tem a bancada.
travar_bancada() {  # $1=clone ; o resto: o que a rodada pediu (vai para o .dono)
  [ -z "${PF_TESTE_TRAVA:-}" ] || return 0
  command -v flock >/dev/null 2>&1 || return 0
  local clone="$1" dir arq; shift
  dir="${PF_TESTE_TRAVAS:-${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}/var/lock/teste}"
  mkdir -p "$dir" 2>/dev/null || return 0
  arq="$dir/$(printf '%s' "$(readlink -f "$clone")" | sha256sum | cut -c1-16)"
  exec 9>>"$arq" || return 0
  if ! flock -n 9; then
    morre "outra rodada em curso nesta bancada ($clone): $(cat "$arq.dono" 2>/dev/null || echo 'dono não registrado') — espere ela acabar e rode de novo" 7
  fi
  printf 'pid %s, desde %s, rodar %s\n' "$$" "$(date -Iseconds)" "$*" >"$arq.dono" 2>/dev/null || true
  export PF_TESTE_TRAVA="$arq"
}

declara_bancada() {
  BANCADA="$(pf_bancada)" || exit 3
  case "$BANCADA" in
    /*) BANCADA="${BANCADA%/}" ;;
    *) morre "bancada declarada nao e caminho absoluto: $BANCADA" 3 ;;
  esac
}

bancada_de() {
  local nome="$1" chave="${2:-}"
  local cadeira="${PF_CADEIRA:-}"
  cadeira="${cadeira#claudinho-}"
  cadeira="${cadeira#claudinha-}"

  if [ -n "$chave" ]; then
    [ -n "$cadeira" ] && [ -e "$BANCADA/wt/$nome/$cadeira/$chave/.git" ] \
      || morre "sem bancada '$nome@$chave' nesta cadeira — vizinho: repo abrir $nome <card> --slug <s>" 1
    printf '%s/wt/%s/%s/%s' "$BANCADA" "$nome" "$cadeira" "$chave"
    return 0
  fi
  if [ -n "$cadeira" ] && [ -d "$BANCADA/wt/$nome/$cadeira" ] && [ ! -e "$BANCADA/wt/$nome/$cadeira/.git" ]; then
    local cands=() d
    for d in "$BANCADA/wt/$nome/$cadeira"/*/; do [ -e "${d%/}/.git" ] && cands+=("${d%/}"); done
    if [ "${#cands[@]}" -eq 1 ]; then printf '%s' "${cands[0]}"; return 0; fi
    if [ "${#cands[@]}" -gt 1 ]; then
      printf '%s: mais de uma bancada aberta de %s nesta cadeira — nomeie qual:\n' "$VERBO" "$nome" >&2
      for d in "${cands[@]}"; do printf '  %s@%s\n' "$nome" "$(basename "$d")" >&2; done
      exit 2
    fi
  fi
  local sid="${PF_SESSAO:-}"
  if [ -n "$sid" ] && [ -d "$BANCADA/wt/$nome/$sid" ] && [ -e "$BANCADA/wt/$nome/$sid/.git" ]; then
    printf '%s/wt/%s/%s' "$BANCADA" "$nome" "$sid"
    return 0
  fi
  if [ -n "$cadeira" ] && [ -d "$BANCADA/wt/$nome/$cadeira" ] && [ -e "$BANCADA/wt/$nome/$cadeira/.git" ]; then
    printf '%s/wt/%s/%s' "$BANCADA" "$nome" "$cadeira"
    return 0
  fi

  # Sem bancada da cadeira para o repositório: exit 1 com varrido: e vizinho: repo abrir <repo>;
  # o fallback para o clone base sai.
  local varrido="$BANCADA/wt/$nome${cadeira:+/$cadeira}"
  printf '%s: sem bancada da cadeira para o repositório '\''%s'\''\n' "$VERBO" "$nome" >&2
  printf '  varrido: %s\n' "$varrido" >&2
  printf '  vizinho: repo abrir %s\n' "$nome" >&2
  exit 1
}

clone_de() {
  local nome="$1" alvo real raiz_real chave=""
  [ -n "$nome" ] || morre "falta o nome do repo" 2
  case "$nome" in *@*) chave="${nome#*@}"; nome="${nome%%@*}" ;; esac
  case "$nome" in
    */*|.*|*..*|*[!A-Za-z0-9._-]*) morre "nome de repo invalido: '$nome' — e slug dentro da bancada $BANCADA" 4 ;;
  esac
  case "$chave" in */*|.*|*..*|*[!A-Za-z0-9._-]*) morre "chave de bancada invalida: '$chave'" 2 ;; esac
  alvo="$(bancada_de "$nome" "$chave")" || exit $?
  [ -d "$alvo" ] || morre "nao ha clone '$nome' na bancada $BANCADA — \`repo abrir $nome\` clona" 1
  real="$(realpath "$alvo" 2>/dev/null)" || morre "nao resolvi '$alvo'" 4
  raiz_real="$(realpath "$BANCADA" 2>/dev/null || printf '%s' "$BANCADA")"
  case "$real/" in "$BANCADA"/*|"$raiz_real"/*) : ;; *) morre "'$nome' resolve fora da bancada $BANCADA" 4 ;; esac
  printf '%s' "$real"
}

alvo_de() {
  local c="$1" a="$2" real
  case "$a" in
    -*) morre "alvo nao pode comecar com '-': '$a'" 2 ;;
    /*|*..*) morre "alvo tem de ser caminho dentro do repo: '$a'" 4 ;;
  esac
  [ -e "$c/$a" ] || morre "alvo '$a' nao existe em $c" 3
  real="$(realpath "$c/$a")" || morre "nao resolvi o alvo" 4
  case "$real/" in "$c"/*) : ;; *) morre "alvo '$a' resolve fora do clone" 4 ;; esac
  printf '%s' "$real"
}

validar_arvore() {
  local arv="$1" real_arv raiz_rel raiz_pre_push
  [ -d "$arv" ] || morre "árvore materializada '$arv' não é diretório" 4
  real_arv="$(realpath "$arv" 2>/dev/null)" || morre "não resolvi '$arv'" 4
  raiz_rel="$(realpath "${PF_RELEASE_RAIZ:-/opt/platafirma}" 2>/dev/null || printf '%s' "${PF_RELEASE_RAIZ:-/opt/platafirma}")"
  raiz_pre_push="$(realpath "${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}/var/pre-push" 2>/dev/null || printf '%s' "${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}/var/pre-push")"

  case "$real_arv/" in
    "$raiz_rel"/*|"$raiz_pre_push"/*) : ;;
    *) morre "o caminho de --arvore só é aceito sob a raiz de árvores materializadas: '$arv'" 4 ;;
  esac
  printf '%s' "$real_arv"
}

resolver_registro() {  # $1=nome[@<chave da bancada>]
  # <repo>@<chave> escolhe a bancada (card:3149); o registro so conhece o nome. A chave
  # volta em REG_BANCADA para o clone_de, nunca ao registro.
  local nome="${1%%@*}" out rc=0
  REG_BANCADA=""
  case "$1" in *@*) REG_BANCADA="${1#*@}" ;; esac
  local venvs="${PLATAFIRMA_VENVS:-$(dirname "$(dirname "$(readlink -f "$0")")")/../registro/venvs.json}"
  out="$(PLATAFIRMA_VENVS="$venvs" python3 "$REGISTRO" "$nome")" || rc=$?
  if [ "$rc" -ne 0 ]; then
    [ -n "$out" ] && printf '%s\n' "$out" >&2
    exit "$rc"
  fi
  REG_FAMILIA=""; REG_LOCK=""; REG_SUBARVORE=""; REG_ESTEIRA=""; REG_STACK=""; REG_TESTES=""
  IFS=$'\t' read -r REG_FAMILIA REG_LOCK REG_SUBARVORE REG_ESTEIRA REG_STACK REG_TESTES <<<"$out"
  [ "$REG_SUBARVORE" = "-" ] && REG_SUBARVORE=""
  [ "$REG_LOCK" = "-" ] && REG_LOCK=""
  [ "$REG_TESTES" = "-" ] && REG_TESTES=""
  return 0
}

# Card #3316: a suíte de uma stack sem alvo é a dela, não o repositório. Com "testes" no
# registro, os arquivos que os globs casam sob a raiz de teste (um por linha, ordenados);
# sem "testes" e sem subárvore, numa família de mais de uma stack, a stack não tem suíte
# declarada e sai 5 — rodar da raiz coletaria os testes das outras (vermelho falso por
# dependência que a stack não usa). Sem "testes" e com subárvore, ou família de uma stack
# só, não imprime nada: o pytest coleta a raiz, como antes.
coleta_da_stack() {  # $1=raiz de teste ; imprime os arquivos ; exit 5 sem suíte declarada
  local raiz="$1" g f n venvs
  if [ -z "$REG_TESTES" ]; then
    [ -n "$REG_SUBARVORE" ] && return 0
    venvs="${PLATAFIRMA_VENVS:-$(dirname "$(dirname "$(readlink -f "$0")")")/../registro/venvs.json}"
    n="$(PLATAFIRMA_VENVS="$venvs" python3 "$REGISTRO" --familia "$REG_FAMILIA" | grep -c .)"
    [ "${n:-0}" -le 1 ] && return 0
    printf 'suite INDISPONIVEL: %s — stack sem suíte declarada: %s tem %s stacks e esta não declara "teste" nem "testes" em registro/venvs.json; rodar da raiz coletaria o repositório inteiro (alvo explícito roda)\n' \
      "$REG_STACK" "$REG_FAMILIA" "$n" >&2
    exit 5
  fi
  local achados=() globs=()
  IFS=',' read -r -a globs <<<"$REG_TESTES"
  for g in "${globs[@]}"; do
    while IFS= read -r f; do
      [ -n "$f" ] && [ -f "$raiz/$f" ] && achados+=("$f")
    done < <(cd "$raiz" && compgen -G "$g")
  done
  if [ "${#achados[@]}" -eq 0 ]; then
    printf 'suite INDISPONIVEL: %s — os globs de "testes" (%s) não casam arquivo nenhum sob %s\n' \
      "$REG_STACK" "$REG_TESTES" "$raiz" >&2
    exit 5
  fi
  printf '%s\n' "${achados[@]}" | sort -u
}

# Esteira documento (#4425): a ingestão da partição casa saiu do motor e do verbo acervo;
# repositórios de documento não invocam mais `acervo ingerir casa --arvore`.
rodar_documento() {  # $1=bancada ou arvore $2=repo $3=em_arvore(0|1)
  local repo="$2"
  printf 'suite VERDE: %s (esteira documento sem ingestão)\n' "$repo"
  return 0
}

ambiente_do_registro() {  # $1=clone
  local c="$1"
  if [ -z "$REG_LOCK" ]; then
    morre "stack '$REG_STACK' sem lock declarado em registro/venvs.json" 5
  fi
  if [[ "$REG_LOCK" == venv:* ]]; then
    local vname="${REG_LOCK#venv:}"
    local vdir="${PF_RELEASE_RAIZ:-/opt/platafirma}/current/venv/$vname"
    [ -x "$vdir/bin/python" ] || morre "venv '$vname' ausente em $vdir — nada a medir" 5
    CHAVE_PY="$vdir/bin/python"; CHAVE_HASH="venv-$vname"; CHAVE_DEST="$vdir"
    return 0
  fi
  if [ ! -f "$c/$REG_LOCK" ]; then
    morre "lock '$REG_LOCK' ausente em $c — nada a medir" 5
  fi
  local pyid py py_real py_ver hash dest uv t0 t1
  pyid="$(resolver_python)" || exit 3
  IFS=$'\t' read -r py py_real py_ver <<<"$pyid"
  hash="$(hash_do_ambiente "$c/$REG_LOCK" "$py_real" "$py_ver")" || exit 3
  dest="${PF_RELEASE_RAIZ}/venv/$REG_STACK-$hash"
  if [ -f "$dest/.pronto" ] && venv_autonomo "$dest"; then
    printf 'ambiente:  %s-%s ja construido (lock e python inalterados) — reaproveitado\n' "$REG_STACK" "$hash" >&2
    # o navegador da revisão do playwright do lock também no venv reaproveitado (#2856 linha 556);
    # aqui só avisa: a suíte que não abre navegador não deve cair por ele
    garantir_navegador "$dest" || printf 'ambiente:  aviso: navegador do playwright não instalou em %s-%s\n' "$REG_STACK" "$hash" >&2
  else
    uv="$(resolver_uv)" || exit 3
    mkdir -p "$(dirname "$dest")"
    t0="$(date +%s 2>/dev/null || echo 0)"
    if ! construir_venv "$c/$REG_LOCK" "$dest" "$uv" "$py" "$py_ver"; then
      chmod -R u+w "$dest" 2>/dev/null || true; rm -rf "$dest"
      exit 3
    fi
    : > "$dest/.pronto"; chmod -R a-w "$dest"
    t1="$(date +%s 2>/dev/null || echo 0)"
    printf 'ambiente:  %s-%s construido (%s s)\n' "$REG_STACK" "$hash" "$((t1 - t0))" >&2
  fi
  CHAVE_PY="$dest/bin/python"; CHAVE_HASH="$hash"; CHAVE_DEST="$dest"
  return 0
}

# Stack node: o lock da stack é um package-lock.json. O ambiente é o MESMO que
# `release promover` constrói (npm ci --ignore-scripts, chave <nome>-<hash>); a suíte é uma lista
# de arquivos .mjs/.js que saem 0, a convenção das provas da platafirma-ui (a lista vem de
# "testes" no registro, ou de <alvo>). Roda com o node de sistema, o node_modules do ambiente
# travado e o Chromium do host em CHROME. Arquivo .sh roda com bash, o resto com node, sempre
# da raiz do repositório. Com --portao a lista é a da subárvore,
# a rodada vale em --arvore e o veredito é memoizado por (árvore, chave), como o das stacks
# python. Stack node sem "teste" (subárvore) não entra no portão da família; stack node com
# "teste" sem lista de portão faz o portão da família recusar (5, lista ausente é não medida).
lock_e_node() { [ "$(basename "${REG_LOCK:-}")" = package-lock.json ]; }

# A árvore que o gate mede (`/opt/platafirma/<família>/<sha>`) é só leitura, e a suíte grava nela: o
# elo de node_modules, o `dist/` que as provas constroem, o node_modules que o `construir.sh`
# instala. Quem não aceita escrita roda numa CÓPIA gravável e descartável — o mesmo conteúdo, sem
# `.git` nem node_modules — e a original fica como estava. O veredito segue memoizado pela árvore
# ORIGINAL (`ARVORE_ORIGEM`), que é a que o pre-push e o gate leem. Antes a rodada
# saía 5 aqui, e a primeira promoção de platafirma-ui nunca teria medido nada (#3427).
# Delatores do degrau pequeno, como lib/teste_isolado.py já faz no python: navegador e
# docker saem 97 dizendo a cura e deixam o nome em $PF_DELATOR_MARCA, para o runner nomear quem
# delatou mesmo quando a prova engole o erro. O navegador de verdade não está no PATH nem em CHROME.
delatores_do_pequeno() {  # $1=diretório
  local d="$1" prog nome
  mkdir -p "$d" || return 1
  for prog in navegador docker google-chrome google-chrome-stable chromium chromium-browser chrome; do
    nome=navegador; [ "$prog" = docker ] && nome=docker
    {
      printf '#!/bin/sh\n'
      printf 'echo "delator %s: o degrau pequeno não abre navegador nem docker; a prova que usa um deles leva degrau: imagem (navegador) ou degrau: rodada (docker, rede) na lista" >&2\n' "$nome"
      printf 'printf "%%s\\n" %s >> "${PF_DELATOR_MARCA:-/dev/null}"\n' "$nome"
      printf 'exit 97\n'
    } > "$d/$prog" || return 1
    chmod 755 "$d/$prog" || return 1
  done
}

node_em_bloco() {  # $1=clone $2=raiz(cwd) $3=rótulo [$4=alvo...]
  local c="$1" raiz="$2" rotulo="$3"; shift 3
  if [ -w "$raiz" ]; then
    _node_em_bloco "$c" "$raiz" "$rotulo" "$@"
    return $?
  fi
  local copia rel rc=0
  copia="$(mktemp -d "${TMPDIR:-/tmp}/teste-arvore.XXXXXX")" \
    || morre "não criei a cópia gravável da árvore sem escrita ($raiz)" 5
  rel="${raiz#"$c"}"; rel="${rel#/}"
  if ! tar -C "$c" --exclude=.git --exclude=node_modules -cf - . | tar -C "$copia" -xf -; then
    chmod -R u+w "$copia" 2>/dev/null; rm -rf "$copia"
    morre "não copiei a árvore sem escrita ($c) para $copia" 5
  fi
  chmod -R u+w "$copia" 2>/dev/null || true
  # subshell: um `morre` lá dentro encerra a cópia, não o script, e a limpeza abaixo roda sempre
  ( ARVORE_ORIGEM="$c" _node_em_bloco "$copia" "$copia${rel:+/$rel}" "$rotulo" "$@" ) || rc=$?
  chmod -R u+w "$copia" 2>/dev/null || true
  rm -rf "$copia"
  return "$rc"
}

_node_em_bloco() {  # $1=clone-ou-cópia $2=raiz(cwd) $3=rótulo [$4=alvo...]
  local c="$1" raiz="$2" rotulo="$3"; shift 3
  local alvos=("$@") nodeinfo node ver chrome="" f rc_f n=0 falhos=() criou=0 deleg
  local elo="$raiz/node_modules" alvo_nm="$CHAVE_DEST/node_modules" inst log logd saida
  local -a envx
  # O node_modules do ambiente entra por elo na raiz de teste e sai no fim; árvore sem escrita
  # não o recebe, e a rodada fica não medida (5), nunca verde.
  [ -w "$raiz" ] \
    || morre "stack node precisa gravar o elo de node_modules em $raiz e a árvore não aceita escrita" 5
  [ "${#alvos[@]}" -gt 0 ] \
    || morre "stack '$REG_STACK' sem suíte: declare \"testes\" (globs de .mjs) no registro ou passe <alvo>" 5
  nodeinfo="$(resolver_node)" || exit 3
  node="${nodeinfo%%$'\t'*}"; ver="${nodeinfo#*$'\t'}"
  chrome="$(resolver_chromium 2>/dev/null)" || chrome=""

  # O node_modules que roda é o do ambiente travado, nunca um instalado à mão na árvore: o que
  # se testou tem de ser o que o lock resolve. Um diretório real ali é recusado, não apagado.
  # O elo entra só depois da chave do memo (abaixo), e o de rodada anterior sai antes dela:
  # `node_modules/` no .gitignore casa diretório, não elo, e o elo entrava na árvore da bancada.
  # O hash nunca batia com o da árvore que o gate mede, e a promoção media de novo o que o
  # portão da bancada já tinha medido (incidente #3496).
  if [ -L "$elo" ]; then
    rm -f "$elo"
  elif [ -e "$elo" ]; then
    morre "$elo é um node_modules instalado à mão: o ambiente desta stack é o travado ($CHAVE_DEST); apague o diretório da bancada e rode de novo" 5
  fi

  inst="${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}"
  logd="$inst/var/log/teste"; mkdir -p "$logd" 2>/dev/null || logd="${TMPDIR:-/tmp}"
  log="$logd/$(date -u +%Y%m%dT%H%M%SZ)-${REG_STACK}-$$.txt"
  # npm_config_ignore_scripts: a prova que chama `npm ci` (construir o dist) também não roda
  # script de pacote, como o construtor do ambiente
  # O navegador do host (CHROME) só vai à prova de imagem ou de rodada; o degrau pequeno recebe o delator
  # no lugar dele, em `_uma_prova`.
  envx=(NODE_ENV=test npm_config_ignore_scripts=true)

  # Veredito do portão: a mesma chave (árvore, stack, ambiente) que o pre-push e
  # o gate leem. Só a rodada de portão grava e lê; rodada de alvo avulso roda sempre.
  local vereditos_dir="${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}/var/pre-push/vereditos"
  local arv_hash="" memo="" v="" memo_inteiro="" cmd=() f_abs
  if [ "${portao:-0}" -eq 1 ] && [ -n "${CHAVE_HASH:-}" ]; then
    if [ "${EM_ARVORE:-0}" -eq 1 ]; then
      arv_hash="$(git -C "${ARVORE_ORIGEM:-$c}" rev-parse 'HEAD^{tree}' 2>/dev/null || echo '')"
    else
      arv_hash="$(arvore_da_bancada "$c")" || arv_hash=""
      [ -n "$arv_hash" ] || arv_hash="$(git -C "$c" rev-parse 'HEAD^{tree}' 2>/dev/null || echo '')"
    fi
  fi
  if [ -n "$arv_hash" ]; then
    memo="$(memo_do_portao "$vereditos_dir" "$arv_hash")"
    mkdir -p "$(dirname "$memo")" 2>/dev/null || memo=""
    if [ -n "$memo" ] && [ "${PF_TESTE_SEM_MEMO:-0}" != 1 ]; then
      # rodada parcial: a inteira verde da mesma árvore já responde por ela (o contrário nunca)
      if [ -n "${SELECAO_HASH:-}" ] && [ -z "${PF_TESTE_ESTAGIO:-}" ]; then
        memo_inteiro="$(SELECAO_HASH="" memo_do_portao "$vereditos_dir" "$arv_hash")"
        if [ "$(ler_veredito "$memo_inteiro")" = verde ]; then
          [ "$criou" -eq 0 ] || rm -f "$elo"
          printf 'suite VERDE: %s — veredito reaproveitado (rodada inteira da mesma arvore %s, chave %s-%s)\n' \
            "$rotulo" "${arv_hash:0:12}" "$REG_STACK" "$CHAVE_HASH"
          return 0
        fi
      fi
      if [ -f "$memo" ]; then
        v="$(ler_veredito "$memo")"
        case "$v" in
          verde)
            [ "$criou" -eq 0 ] || rm -f "$elo"
            printf 'suite VERDE: %s — veredito reaproveitado (mesma arvore %s, chave %s-%s)\n' \
              "$rotulo" "${arv_hash:0:12}" "$REG_STACK" "$CHAVE_HASH"
            return 0 ;;
          vermelho)
            [ "$criou" -eq 0 ] || rm -f "$elo"
            printf 'suite VERMELHA: %s — veredito reaproveitado (mesma arvore %s, chave %s-%s)\n' \
              "$rotulo" "${arv_hash:0:12}" "$REG_STACK" "$CHAVE_HASH" >&2
            return 1 ;;
        esac
      fi
    fi
    # PF_TESTE_SO_MEMO=1: só o veredito gravado, nunca roda (o gate lê assim antes de medir)
    if [ "${PF_TESTE_SO_MEMO:-0}" = 1 ]; then
      [ "$criou" -eq 0 ] || rm -f "$elo"
      printf 'suite AINDA NAO MEDIDA: %s — sem veredito gravado para a arvore %s\n' "$rotulo" "${arv_hash:0:12}"
      return 6
    fi
  fi

  ln -s "$alvo_nm" "$elo" || morre "não liguei $elo ao ambiente travado" 3
  criou=1

  # Portão em paralelo, só por opt-in (incidente #3496): com PF_TESTE_PARALELO_NODE > 1, os .sh
  # rodam primeiro, em série e na ordem da lista — constroem o dist/ e instalam node_modules que as
  # provas seguintes leem —, e depois os demais ao mesmo tempo, nesse número de trabalhadores. O
  # padrão é 1, em série e na ordem da lista: cada prova abre o próprio Chromium, e em 13/10 seis
  # ao mesmo tempo (metade dos núcleos, o padrão das stacks python) esgotaram o limite de processos
  # da conta — todo verbo do host passou a falhar em fork. Sobe do padrão quando a folga de
  # processos da conta estiver medida. Rodada de alvo avulso roda sempre em série. Cada arquivo
  # grava a duração no log, e a linha final cita os mais lentos.
  local tmpr i ms s trab=1 ativos=0 seriais=() paralelos=() t_ini t_fim lentos delat pequeno_n=0 estagio_n=0 x
  tmpr="$(mktemp -d "${TMPDIR:-/tmp}/teste-node.XXXXXX")" || morre "não criei o diretório de saída das provas" 3
  # Degrau pequeno: navegador e docker apontam para delatores que saem 97, e a prova roda
  # num namespace de rede próprio, sem interface. O preparo (`| preparo`) roda antes, com rede, e as
  # provas de imagem e de rodada rodam com o navegador do host.
  delat="$tmpr/delatores"
  delatores_do_pequeno "$delat" || { rm -rf "$tmpr"; morre "não criei os delatores do degrau pequeno em $delat" 3; }
  for x in "${alvos[@]}"; do [ "${DEGRAU_DE_ALVO[$x]:-livre}" = pequeno ] && pequeno_n=$((pequeno_n + 1)); done
  if [ "$pequeno_n" -gt 0 ] && ! unshare --user --map-root-user --net -- true 2>/dev/null; then
    rm -rf "$tmpr"; [ "$criou" -eq 0 ] || rm -f "$elo"
    morre "o degrau pequeno roda sem rede e este host não deixou criar o namespace de rede (unshare --user --map-root-user --net): não medido" 5
  fi
  _uma_prova() {  # $1=índice $2=arquivo ; grava <índice>.out, .rc, .ms e .delator em $tmpr
    local f="$2" f_abs rc=0 t0 t1 cmd=() regime="${DEGRAU_DE_ALVO[$2]:-livre}" envp=("${envx[@]}") pre=()
    case "$regime" in
      pequeno)
        envp+=(PATH="$delat:$(dirname "$node"):$PATH" CHROME="$delat/navegador" PUPPETEER_EXECUTABLE_PATH="$delat/navegador"
               PLATAFIRMA_CHROMIUM="$delat/navegador" PF_DELATOR_MARCA="$tmpr/$1.delator")
        pre=(unshare --user --map-root-user --net --) ;;
      *)
        envp+=(PATH="$(dirname "$node"):$PATH")
        # a prova de imagem no estágio usa o navegador DELE (CHROME no compose), nunca o do host
        if [ -n "$chrome" ] && ! { [ "$regime" = imagem ] && [ -n "${PF_TESTE_ESTAGIO:-}" ]; }; then
          envp+=(CHROME="$chrome" PUPPETEER_EXECUTABLE_PATH="$chrome" PLATAFIRMA_CHROMIUM="$chrome")
        fi ;;
    esac
    # a lista do portão traz o arquivo relativo à raiz de teste; o cwd é a raiz do repositório,
    # que é de onde as provas da platafirma-ui se rodam (dist/, src/)
    case "$f" in /*) f_abs="$f" ;; *) f_abs="$raiz/$f" ;; esac
    if [ "$regime" = imagem ] && [ -n "${PF_TESTE_ESTAGIO:-}" ]; then
      # a prova roda dentro do estágio de teste da stack, pelo caminho relativo à
      # raiz do repositório; quem constrói o estágio e segura a trava é o `stack testar`
      cmd=("$PF_TESTE_ESTAGIO" estagio "$PF_TESTE_ESTAGIO_STACK" "$PF_TESTE_ESTAGIO_REV" rodar "${f_abs#"$c"/}")
      pre=(env -u CHROME -u PUPPETEER_EXECUTABLE_PATH -u PLATAFIRMA_CHROMIUM)
    else
      case "$f" in *.sh) cmd=(bash "$f_abs") ;; *) cmd=("$node" "$f_abs") ;; esac
    fi
    t0="$(date +%s%N)"
    local timeout_node="${PRAZO:-${PF_TESTE_TIMEOUT:-600}}"
    (cd "$c" && env "${envp[@]}" timeout "$timeout_node" ${pre[@]+"${pre[@]}"} "${cmd[@]}") >"$tmpr/$1.out" 2>&1 || rc=$?
    t1="$(date +%s%N)"
    printf '%s' "$rc" > "$tmpr/$1.rc"
    printf '%s' "$(( (t1 - t0) / 1000000 ))" > "$tmpr/$1.ms"
  }
  # Estágio de teste: com PF_TESTE_ESTAGIO a prova de imagem roda dentro da imagem
  # da stack, não no navegador do host. O estágio se constrói uma vez, aqui, e só quando a seleção tem
  # prova de imagem: seleção vazia nunca chega a este ponto, e não constrói nada.
  if [ -n "${PF_TESTE_ESTAGIO:-}" ]; then
    for x in "${alvos[@]}"; do [ "${DEGRAU_DE_ALVO[$x]:-livre}" = imagem ] && estagio_n=$((estagio_n + 1)); done
    if [ "$estagio_n" -gt 0 ] && ! "$PF_TESTE_ESTAGIO" estagio "$PF_TESTE_ESTAGIO_STACK" "$PF_TESTE_ESTAGIO_REV" preparar >&2; then
      rm -rf "$tmpr"; [ "$criou" -eq 0 ] || rm -f "$elo"
      morre "o estágio de teste de $PF_TESTE_ESTAGIO_STACK não ficou pronto: não medido" 5
    fi
  fi
  if [ "${portao:-0}" -eq 1 ]; then
    trab="${PF_TESTE_PARALELO_NODE:-1}"
    case "$trab" in ''|*[!0-9]*) trab=1 ;; esac
  fi
  for i in "${!alvos[@]}"; do
    case "${alvos[$i]}" in *.sh) seriais+=("$i") ;; *) paralelos+=("$i") ;; esac
  done
  t_ini="$(date +%s)"
  if [ "$trab" -le 1 ]; then
    for i in "${!alvos[@]}"; do _uma_prova "$i" "${alvos[$i]}"; done
  else
    for i in ${seriais[@]+"${seriais[@]}"}; do _uma_prova "$i" "${alvos[$i]}"; done
    for i in ${paralelos[@]+"${paralelos[@]}"}; do
      if [ "$ativos" -ge "$trab" ]; then wait -n; ativos=$((ativos - 1)); fi
      _uma_prova "$i" "${alvos[$i]}" &
      ativos=$((ativos + 1))
    done
    wait
  fi
  t_fim="$(date +%s)"
  [ "$criou" -eq 0 ] || rm -f "$elo"

  for i in "${!alvos[@]}"; do
    f="${alvos[$i]}"; n=$((n + 1))
    rc_f="$(cat "$tmpr/$i.rc" 2>/dev/null)"; [ -n "$rc_f" ] || rc_f=5
    # delator acionado: a prova usou navegador ou docker sem a marca, mesmo que engolisse o erro
    deleg=""
    if [ -s "$tmpr/$i.delator" ]; then
      deleg=", delator $(head -n 1 "$tmpr/$i.delator")"
      [ "$rc_f" -ne 0 ] || rc_f=97
    fi
    ms="$(cat "$tmpr/$i.ms" 2>/dev/null)"; [ -n "$ms" ] || ms=0
    s="$((ms / 1000)).$(( (ms % 1000) / 100 ))"
    { printf '=== %s · exit %s · %s s\n' "$f" "$rc_f" "$s"; cat "$tmpr/$i.out" 2>/dev/null; } >> "$log" 2>/dev/null || true
    printf '%s\t%s\n' "$ms" "${f##*/}" >> "$tmpr/tempos"
    if [ "$rc_f" -ne 0 ]; then
      falhos+=("$f (exit $rc_f$deleg)")
      tail -n 15 "$tmpr/$i.out" 2>/dev/null | sed "s|^|  $f: |"
    fi
  done
  lentos="$(sort -rn "$tmpr/tempos" | head -n 5 | awk -F'\t' '{printf "%s%s %.1f s", (NR > 1 ? ", " : ""), $2, $1 / 1000}')"
  rm -rf "$tmpr"
  printf 'tempo: %s s, %s trabalhador(es); mais lentos: %s\n' "$((t_fim - t_ini))" "$trab" "$lentos"

  if [ "${#falhos[@]}" -gt 0 ]; then
    printf 'suite VERMELHA: %s — %s de %s arquivo(s) reprovado(s): %s\n' "$rotulo" "${#falhos[@]}" "$n" "${falhos[*]}"
    printf 'log: %s\n' "$log"
    [ -z "$memo" ] || gravar_veredito "$memo" vermelho "${arv_hash:0:12}"
    return 1
  fi
  printf 'suite VERDE: %s — %s arquivo(s), node %s, ambiente %s-%s, chromium %s\n' \
    "$rotulo" "$n" "$ver" "$REG_STACK" "$CHAVE_HASH" "${chrome:-ausente}"
  printf 'log: %s\n' "$log"
  [ -z "$memo" ] || gravar_veredito "$memo" verde "${arv_hash:0:12}"
  return 0
}

arvore_da_bancada() {  # $1=clone
  local c="$1" idx h
  idx="$(mktemp "${TMPDIR:-/tmp}/teste-idx.XXXXXX")" || return 1
  rm -f "$idx"
  h="$(GIT_INDEX_FILE="$idx" git -C "$c" add -A . >/dev/null 2>&1 && GIT_INDEX_FILE="$idx" git -C "$c" write-tree 2>/dev/null)"
  rm -f "$idx"
  [ -n "$h" ] || return 1
  printf '%s' "$h"
  return 0
}

_LO_NETNS_PY='import fcntl, os, socket, struct, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    ifr = struct.pack("16s24x", b"lo")
    flags = struct.unpack("16sH", fcntl.ioctl(s.fileno(), 0x8913, ifr)[:18])[1]
    fcntl.ioctl(s.fileno(), 0x8914, struct.pack("16sH22x", b"lo", flags | 0x1))
finally:
    s.close()
os.execvp(sys.argv[1], sys.argv[1:])'

pytest_em_bloco() {  # $1=clone $2=raiz(cwd) $3=rotulo $4=modo(py:<python>|isolado|projeto) [$5=alvo...]
  local c="$1" raiz="$2" rotulo="$3" modo="$4"; shift 4
  local alvos=("$@") rc=0
  local runner=() usa_uv=0
  local pequeno_n=0 outros_n=0 prep_n=0 alvos_peq=() alvos_out=() alvos_prep=() x
  for x in ${alvos[@]+"${alvos[@]}"}; do
    case "${DEGRAU_DE_ALVO[$x]:-livre}" in
      pequeno) pequeno_n=$((pequeno_n + 1)); alvos_peq+=("$x") ;;
      preparo) prep_n=$((prep_n + 1)); alvos_prep+=("$x") ;;
      *) outros_n=$((outros_n + 1)); alvos_out+=("$x") ;;
    esac
  done
  # Portão em paralelo (incidente #3335): a lista do portão roda com pytest-xdist, um
  # processo por arquivo (--dist loadfile: fixture de módulo e servidor falso ficam no
  # mesmo trabalhador). Trabalhadores = PF_TESTE_PARALELO (padrão: metade dos núcleos),
  # nunca mais que o número de arquivos; 0 ou 1 roda em série. Medido em 06/10: as quatro
  # chaves do harness de 291 s em série para 54 s, mesma contagem de testes.
  local xdist=() trab n_arquivos="${#alvos[@]}"
  if [ "${modo%%:*}" = py ]; then
    local _ncpu
    _ncpu="$(nproc 2>/dev/null || echo 2)"
    if [ -n "${PF_TESTE_PARALELO:-}" ]; then
      trab="$PF_TESTE_PARALELO"
    elif [ "${portao:-0}" -eq 1 ] && [ "$n_arquivos" -lt 80 ]; then
      trab="$(( _ncpu / 3 ))"
      [ "$trab" -lt 2 ] && trab=2
    else
      trab="$_ncpu"
      [ "$trab" -lt 2 ] && trab=2
    fi
    case "$trab" in ''|*[!0-9]*) trab=1 ;; esac
    # um diretorio tambem e uma suite de varios arquivos. A rodada fora
    # do portao usava um so processo e perdia o resumo ao ultrapassar 300 s.
    if [ "${portao:-0}" -ne 1 ]; then
      n_arquivos="$(cd "$raiz" && python3 - "${alvos[@]}" <<'PY'
import sys
from pathlib import Path
arquivos = set()
for alvo in sys.argv[1:] or ["."]:
    p = Path(alvo.split("::", 1)[0])
    arquivos.update(p.rglob("test_*.py") if p.is_dir() else [p])
print(len(arquivos))
PY
)"
      [ "$trab" -gt 8 ] && trab=8
    fi
    [ "$trab" -gt "$n_arquivos" ] && trab="$n_arquivos"
    # nunca mais trabalhadores que a folga do teto de processos do usuario
    local _pedido="$trab"
    trab="$(teto_por_folga "$trab")"
    [ "$trab" -lt "$_pedido" ] && printf 'paralelo: folga do teto de processos cabe %s de %s trabalhador(es)\n' "$trab" "$_pedido" >&2
    [ "$trab" -gt 1 ] && xdist=(-n "$trab" --dist loadfile)
  fi
  case "$modo" in
    py:*)
      if [[ "${REG_LOCK:-}" == venv:* ]]; then
        if "${modo#py:}" -c "import pytest" 2>/dev/null; then
          [ "${#xdist[@]}" -gt 0 ] && ! "${modo#py:}" -c "import xdist" 2>/dev/null && xdist=()
          runner=("${modo#py:}" -m pytest)
        else
          local uv_bin
          uv_bin="$(resolver_uv)" || exit 3
          local com=(--with pytest)
          [ "${#xdist[@]}" -gt 0 ] && com+=(--with pytest-xdist)
          runner=("$uv_bin" run --no-project --python "${modo#py:}" "${com[@]}" pytest)
          usa_uv=1
        fi
      else
        local com=(--with pytest)
        [ "${#xdist[@]}" -gt 0 ] && com+=(--with pytest-xdist)
        if [ -f "$raiz/uv.lock" ]; then
          runner=(uv run --frozen --python "${modo#py:}" "${com[@]}" pytest)
        else
          runner=(uv run --python "${modo#py:}" "${com[@]}" pytest)
        fi
        usa_uv=1
      fi
      ;;
    isolado) runner=(uvx pytest) ;;
    *)       runner=(uv run pytest); usa_uv=1 ;;
  esac
  local runner_peq=("${runner[@]}")
  if [ "$usa_uv" -eq 1 ]; then
    runner_peq=("${runner[0]}" run --offline "${runner[@]:2}")
  fi
  local py_lo="python3"

  if [ "${PF_TESTE_VERBOSO:-0}" = 1 ]; then
    if [ "$pequeno_n" -gt 0 ]; then
      unshare --user --map-root-user --net -- true 2>/dev/null \
        || morre "o degrau pequeno roda sem rede e este host não deixou criar o namespace de rede (unshare --user --map-root-user --net): não medido" 5
      [ "$usa_uv" -eq 0 ] || (cd "$raiz" && "${runner[@]}" --version >/dev/null 2>&1) || true
      if [ "$prep_n" -gt 0 ]; then
        (cd "$raiz" && "${runner[@]}" ${alvos_prep:+"${alvos_prep[@]}"}) || rc=$?
      fi
      if [ "$rc" -eq 0 ]; then
        (cd "$raiz" && unshare --user --map-root-user --net -- "$py_lo" -c "$_LO_NETNS_PY" "${runner_peq[@]}" ${alvos_peq:+"${alvos_peq[@]}"}) || rc=$?
      fi
      if [ "$outros_n" -gt 0 ]; then
        local rc_out=0
        (cd "$raiz" && "${runner[@]}" ${alvos_out:+"${alvos_out[@]}"}) || rc_out=$?
        [ "$rc" -eq 0 ] && rc="$rc_out"
      fi
    else
      (cd "$raiz" && "${runner[@]}" ${alvos:+"${alvos[@]}"}) || rc=$?
    fi
    if [ "$rc" -eq 0 ]; then printf 'suite VERDE: %s\n' "$rotulo"; else printf 'suite VERMELHA: %s — exit %s\n' "$rotulo" "$rc"; fi
    return "$rc"
  fi

  local inst="${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}" arvore chave="" memo=""
  if [ "${EM_ARVORE:-0}" -eq 1 ]; then
    arvore="$(git -C "$c" rev-parse 'HEAD^{tree}' 2>/dev/null || echo '')"
  else
    arvore="$(arvore_da_bancada "$c")" || arvore=""
    if [ -z "$arvore" ]; then
      arvore="$(git -C "$c" rev-parse 'HEAD^{tree}' 2>/dev/null || echo '')"
    fi
  fi
  local vereditos_dir="$inst/var/pre-push/vereditos"
  # O memo do portão (o mesmo que pre-push e gate leem) só recebe a rodada do portão
  # inteiro: um arquivo só verde não é a árvore verde, e gravar ali abria o gate para
  # quem rodasse um teste isolado antes do push. Rodada parcial vai ao memo próprio,
  # com o alvo na chave.
  if [ -n "$arvore" ] && [ -n "${CHAVE_HASH:-}" ] && [ "${portao:-0}" -eq 1 ]; then
    memo="$(memo_do_portao "$vereditos_dir" "$arvore")"
    mkdir -p "$(dirname "$memo")" 2>/dev/null || memo=""
    # rodada parcial: a inteira verde da mesma árvore já responde por ela (o contrário nunca)
    if [ -n "${SELECAO_HASH:-}" ] && [ "${PF_TESTE_SEM_MEMO:-0}" != 1 ]; then
      local memo_inteiro; memo_inteiro="$(SELECAO_HASH="" memo_do_portao "$vereditos_dir" "$arvore")"
      if [ "$(ler_veredito "$memo_inteiro")" = verde ]; then
        printf 'suite VERDE: %s — veredito reaproveitado (rodada inteira da mesma arvore %s, chave %s-%s)\n' \
          "$rotulo" "${arvore:0:12}" "$REG_STACK" "$CHAVE_HASH"
        return 0
      fi
    fi
  elif [ -n "$arvore" ]; then
    chave="$(printf '%s|%s|%s' "$arvore" "${alvos[*]}" "$modo" | sha256sum | cut -c1-16)"
    memo="$inst/var/teste/vereditos/$chave.txt"
    mkdir -p "$(dirname "$memo")" 2>/dev/null || memo=""
  fi

  if [ -n "$memo" ] && [ -f "$memo" ] && [ "${PF_TESTE_SEM_MEMO:-0}" != 1 ]; then
    local v; v="$(ler_veredito "$memo")"
    if [ -n "$v" ]; then
      case "$v" in
        verde)
          printf 'suite VERDE: %s — veredito reaproveitado (mesma arvore %s, chave %s-%s)\n' \
            "$rotulo" "${arvore:0:12}" "$REG_STACK" "$CHAVE_HASH"
          return 0 ;;
        vermelho)
          printf 'suite VERMELHA: %s — veredito reaproveitado (mesma arvore %s, chave %s-%s)\n' \
            "$rotulo" "${arvore:0:12}" "$REG_STACK" "$CHAVE_HASH" >&2
          return 1 ;;
      esac
    else
      local v_antigo; v_antigo="$(head -n 1 "$memo")"
      printf '%s — veredito reaproveitado (mesma arvore %s, medido %s)\n' \
        "${v_antigo%%|*}" "${arvore:0:12}" "$(sed -n 2p "$memo")"
      sed -n '3,$p' "$memo"
      case "$v_antigo" in 'suite VERDE'*) return 0 ;; *) return 1 ;; esac
    fi
  fi

  # PF_TESTE_SO_MEMO=1: só o veredito gravado, nunca roda (o gate lê assim o repositório
  # inteiro antes de medir, e enquanto o job mede). Sem veredito: 6.
  if [ "${PF_TESTE_SO_MEMO:-0}" = 1 ]; then
    printf 'suite AINDA NAO MEDIDA: %s — sem veredito gravado para a arvore %s\n' "$rotulo" "${arvore:0:12}"
    return 6
  fi

  local logd="$inst/var/log/teste" log xml
  mkdir -p "$logd" 2>/dev/null || logd="${TMPDIR:-/tmp}"
  log="$logd/$(date -u +%Y%m%dT%H%M%SZ)-${rotulo%% *}-$$.txt"
  xml="$(mktemp "${TMPDIR:-/tmp}/teste-junit.XXXXXX.xml")"

  # Suporte a árvore materializada (read-only): desliga cacheprovider do pytest
  local pytest_flags=(-q --junitxml="$xml" ${xdist[@]+"${xdist[@]}"})
  if [ "${EM_ARVORE:-0}" -eq 1 ]; then
    pytest_flags+=(-p no:cacheprovider)
  fi

  local env_opts=()
  if [ "${EM_ARVORE:-0}" -eq 1 ]; then
    local envtmp; envtmp="$(mktemp -d "${TMPDIR:-/tmp}/teste-env.XXXXXX")"
    env_opts=(UV_PROJECT_ENVIRONMENT="$envtmp/venv")
  fi

  local timeout_py="${PRAZO:-${PF_TESTE_TIMEOUT:-300}}" xml_out=""
  if [ "$pequeno_n" -gt 0 ]; then
    if ! unshare --user --map-root-user --net -- true 2>/dev/null; then
      [ -n "${envtmp:-}" ] && rm -rf "$envtmp"
      rm -f "$xml"
      morre "o degrau pequeno roda sem rede e este host não deixou criar o namespace de rede (unshare --user --map-root-user --net): não medido" 5
    fi
    [ "$usa_uv" -eq 0 ] || (cd "$raiz" && env ${env_opts:+"${env_opts[@]}"} "${runner[@]}" --version >/dev/null 2>&1) || true
    : > "$log"
    if [ "$prep_n" -gt 0 ]; then
      local pytest_flags_prep=(-q)
      [ "${EM_ARVORE:-0}" -eq 1 ] && pytest_flags_prep+=(-p no:cacheprovider)
      (cd "$raiz" && env ${env_opts:+"${env_opts[@]}"} timeout "$timeout_py" "${runner[@]}" ${alvos_prep:+"${alvos_prep[@]}"} "${pytest_flags_prep[@]}") >>"$log" 2>&1 || rc=$?
    fi
    if [ "$rc" -eq 0 ]; then
      (cd "$raiz" && env ${env_opts:+"${env_opts[@]}"} timeout "$timeout_py" unshare --user --map-root-user --net -- "$py_lo" -c "$_LO_NETNS_PY" "${runner_peq[@]}" ${alvos_peq:+"${alvos_peq[@]}"} "${pytest_flags[@]}") >>"$log" 2>&1 || rc=$?
    fi
    if [ "$outros_n" -gt 0 ] && [ "$rc" -ne 124 ] && [ "$rc" -ne 137 ]; then
      local rc_out=0 pytest_flags_out=(-q ${xdist[@]+"${xdist[@]}"})
      xml_out="$(mktemp "${TMPDIR:-/tmp}/teste-junit.XXXXXX.xml")"
      pytest_flags_out+=(--junitxml="$xml_out")
      [ "${EM_ARVORE:-0}" -eq 1 ] && pytest_flags_out+=(-p no:cacheprovider)
      (cd "$raiz" && env ${env_opts:+"${env_opts[@]}"} timeout "$timeout_py" "${runner[@]}" ${alvos_out:+"${alvos_out[@]}"} "${pytest_flags_out[@]}") >>"$log" 2>&1 || rc_out=$?
      if [ "$rc_out" -eq 124 ] || [ "$rc_out" -eq 137 ]; then rc="$rc_out"
      elif [ "$rc" -eq 0 ] || [ "$rc_out" -eq 1 ]; then [ "$rc_out" -ne 0 ] && rc="$rc_out"
      fi
    fi
  else
    (cd "$raiz" && env ${env_opts:+"${env_opts[@]}"} timeout "$timeout_py" "${runner[@]}" ${alvos:+"${alvos[@]}"} "${pytest_flags[@]}") >"$log" 2>&1 || rc=$?
  fi
  [ -n "${envtmp:-}" ] && rm -rf "$envtmp"

  if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
    rc=5
    linha="suite INDISPONIVEL: $rotulo — timeout (${timeout_py}s excedidos)"
    rm -f "$xml" "$xml_out"
    printf '%s\n' "$linha"
    if [ -f "$log" ] && [ -s "$log" ]; then
      tail -n 15 "$log" | sed 's/^/  | /'
    fi
    printf 'saida inteira: %s\n' "$log"
    return 5
  fi

  local resumo; resumo="$(grep -E '(passed|failed|error|no tests ran)' "$log" | tail -n 1 | sed 's/^=* *//; s/ *=*$//')"
  local linha extra=""
  if [ "$rc" -eq 0 ]; then
    linha="suite VERDE: $rotulo — ${resumo:-sem contagem}"
  else
    linha="suite VERMELHA: $rotulo — exit $rc${resumo:+, $resumo}"
    if [ "$rc" -eq 1 ]; then
      extra="$({ nomear_reprovados "$xml"; [ -z "$xml_out" ] || nomear_reprovados "$xml_out"; } | sed 's/^/  reprovado: /')"
    else
      extra="$(tail -n 5 "$log" | sed 's/^/  | /')"
    fi
  fi
  rm -f "$xml" "$xml_out"
  printf '%s\n' "$linha"
  [ -z "$extra" ] || printf '%s\n' "$extra"
  printf 'saida inteira: %s\n' "$log"

  if [ -n "$memo" ] && { [ "$rc" -eq 0 ] || [ "$rc" -eq 1 ]; }; then
    local v_str="verde"
    [ "$rc" -eq 1 ] && v_str="vermelho"
    gravar_veredito "$memo" "$v_str" "${arvore:0:12}"
    # Grava também formato legado de texto caso leitor simples consulte
    local depois
    depois="$(arvore_da_bancada "$c" 2>/dev/null || echo '')"
    # o runner pode deixar arquivo novo na bancada (uv.lock, por exemplo): grava tambem
    # sob a arvore de depois, no MESMO memo em que a rodada caiu (portao ou parcial)
    if [ -n "$depois" ] && [ "$depois" != "$arvore" ]; then
      local memo_depois
      if [ "${portao:-0}" -eq 1 ] && [ -n "${CHAVE_HASH:-}" ]; then
        memo_depois="$(memo_do_portao "$vereditos_dir" "$depois")"
      else
        memo_depois="$(dirname "$memo")/$(printf '%s|%s|%s' "$depois" "${alvos[*]}" "$modo" | sha256sum | cut -c1-16).txt"
      fi
      gravar_veredito "$memo_depois" "$v_str" "${depois:0:12}"
    fi
  fi
  return "$rc"
}

# artefato de terceiro pinado da família entra na árvore medida pelo mesmo
# construtor da release (lib/terceiros.sh), do cache por sha256. O registro vem da própria
# árvore quando ela o tem (bancada ou árvore materializada), senão o do verbo.
terceiros_na_arvore() {  # $1=arvore
  local c="$1" rc=0
  materializar_terceiros_em "$REG_FAMILIA" "$c" "$PF_RELEASE_RAIZ/terceiros/sha256" >&2 || rc=$?
  case "$rc" in
    0) return 0 ;;
    5) exit 5 ;;
    *) exit 3 ;;
  esac
}

# a lista de portão mora na própria subárvore de teste da chave, com os
# caminhos relativos a ela: <sub>/tests/VERDES, senão <sub>/VERDES. Imprime o caminho;
# vazio = lista ausente.
lista_portao_de() {  # $1=clone $2=subarvore
  local base="$1${2:+/$2}" cand
  for cand in "$base/tests/VERDES" "$base/VERDES"; do
    if [ -r "$cand" ]; then printf '%s' "$cand"; return 0; fi
  done
  return 0
}

# o portão roda o que a mudança alcança. O raio total
# mora aqui, no código, e não em arquivo que o diff possa editar. Regra do dono (14/10/2026,
# roda só o raio de ataque da mudança, e mais nenhum. Raio total é só o que
# muda o AMBIENTE de todo teste (o lock, o construtor do venv, o conftest); ferramenta,
# registro e verbo entram pelo raio declarado de cada linha, e linha nova ou mudada numa
# lista de portão roda por si (linhas_novas_da_lista). `*` e `**` casam `/`.
RAIO_TOTAL=('lib/venv.sh' 'venvs/**'
  '**/conftest.py' '**/uv.lock' '**/requirements*.txt' '**/pyproject.toml'
  '**/package-lock.json')

# Arquivos que a mudança acrescentou ou mexeu na lista de portão, um por linha: a linha que
# entra na lista roda no mesmo push, sem arrastar a lista inteira (#3535).
linhas_novas_da_lista() {  # $1=clone $2=lista(caminho absoluto) $3=base $4=em_arvore(0|1)
  local rel="${2#"$1"/}" l
  if [ "${4:-0}" -eq 1 ]; then
    git -C "$1" diff -U0 "$3" HEAD -- "$rel" 2>/dev/null
  elif git -C "$1" ls-files --error-unmatch -- "$rel" >/dev/null 2>&1; then
    git -C "$1" diff -U0 "$3" -- "$rel" 2>/dev/null
  else
    sed 's/^/+/' "$2"
  fi | while IFS= read -r l; do
    case "$l" in '+++'*|'+#'*|'+') continue ;; '+'*) linha_arquivo "${l#+}"; printf '\n' ;; esac
  done
}

casa_glob() {  # $1=arquivo $2=glob (relativo à raiz do repositório)
  local f="$1" g="$2"
  # shellcheck disable=SC2254
  case "$f" in $g) return 0 ;; esac
  case "$g" in
    '**/'*)
      g="${g#'**/'}"
      # shellcheck disable=SC2254
      case "$f" in $g) return 0 ;; esac ;;
  esac
  return 1
}

# Arquivos do diff de <base> até a árvore, um por linha. Árvore materializada (pre-push,
# gate): base..HEAD. Bancada: base..working tree, com o que ainda não está no git.
# Sai 1 quando a base não resolve na árvore (o chamador roda a lista inteira).
# Arquivo de lib/ no diff traz junto quem o usa (#3535): lib/ é biblioteca dos verbos, e o
# raio de cada teste nomeia os verbos que ele chama, não a lib/ deles. Duas passadas: a
# segunda pega a lib/ que usa a lib/ mudada.
diff_da_base() {  # $1=arvore $2=base $3=em_arvore(0|1)
  local out
  git -C "$1" rev-parse --verify --quiet "$2^{commit}" >/dev/null 2>&1 || return 1
  if [ "${3:-0}" -eq 1 ]; then
    out="$(git -C "$1" diff --name-only "$2" HEAD 2>/dev/null)" || return 1
  else
    out="$({ git -C "$1" diff --name-only "$2"; git -C "$1" ls-files -o --exclude-standard; } 2>/dev/null)" || return 1
  fi
  printf '%s\n' "$out" | expandir_lib "$1" | expandir_lib "$1"
}

expandir_lib() {  # $1=arvore ; stdin: arquivos ; stdout: os mesmos e quem usa os de lib/
  local c="$1" todos f n s
  todos="$(cat)"
  printf '%s\n' "$todos"
  while IFS= read -r f; do
    case "$f" in lib/*) ;; *) continue ;; esac
    n="${f#lib/}"; s="${n%.*}"
    git -C "$c" grep --untracked -lE -e "lib/${n}" -e "lib/${s}([^A-Za-z0-9_]|\$)" \
      -e "^[[:space:]]*(from|import)[[:space:]]+${s}([^A-Za-z0-9_]|\$)" \
      -e "-m[[:space:]]+${s}([^A-Za-z0-9_]|\$)" -- . 2>/dev/null
  done <<<"$todos" | { grep -vxF -f <(printf '%s\n' "$todos") || true; } | sort -u
  return 0
}

raio_total_de() {  # stdin: arquivos do diff ; imprime o primeiro de raio total ; 1 = nenhum
  local f g
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    # Receita do verbo analise: o lock e o pyproject dela montam o ambiente isolado da
    # receita (analise travar), e não o de teste nenhum. Contados como raio total, rodavam
    # todas as suítes do repositório a cada receita empurrada.
    case "$f" in analise/*) continue ;; esac
    for g in "${RAIO_TOTAL[@]}"; do
      if casa_glob "$f" "$g"; then printf '%s' "$f"; return 0; fi
    done
  done
  return 1
}

# F4277, regra 1: o lock de uma stack alcança só aquela stack. Arquivo de raio total dentro
# da pasta de uma stack (a do lock ou a subárvore de teste, valendo a mais funda entre todas
# as stacks da família) pesa só para a dona. Na raiz, numa pasta acima da stack, nas peças
# globais do construtor ou sem stack dona, pesa para todas, como antes. Antes disto o
# rag/uv.lock rodava também conversor e casa-site (carta 20261116T195115).
RAIO_GLOBAL=('lib/venv.sh')

sob_ou_igual() {  # $1=pasta $2=pasta-mãe ; 0 se $1 é $2 ou está dentro dela ("" é a raiz)
  [ -z "$2" ] && return 0
  [ "$1" = "$2" ] && return 0
  case "$1" in "$2"/*) return 0 ;; esac
  return 1
}

raio_total_da_stack() {  # $1=stack $2=linhas do registro da família (nome TAB lock TAB teste) ; stdin: diff
  local stack="$1" pastas f d g n p casa acima dono_len meu_len
  # nome TAB pasta, uma por linha: a pasta do lock e a subárvore de teste de cada stack
  # (awk, e não read com IFS de tab, porque campo vazio colapsaria; lição c1135)
  pastas="$(printf '%s\n' "$2" | awk -F'\t' 'NF && $1 != "" {
      if ($2 != "" && $2 !~ /^venv:/) { d = $2; sub(/\/[^\/]*$/, "", d); if (d != $2) print $1 "\t" d }
      if ($3 != "") print $1 "\t" $3 }')"
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    case "$f" in analise/*) continue ;; esac
    casa=0
    for g in "${RAIO_TOTAL[@]}"; do
      if casa_glob "$f" "$g"; then casa=1; break; fi
    done
    [ "$casa" -eq 1 ] || continue
    for g in "${RAIO_GLOBAL[@]}"; do
      if [ "$f" = "$g" ]; then printf '%s' "$f"; return 0; fi
    done
    d="${f%/*}"; [ "$d" = "$f" ] && d=""
    acima=0; dono_len=0; meu_len=0
    while IFS=$'\t' read -r n p; do
      [ -n "$p" ] || continue
      if [ "$n" = "$stack" ] && sob_ou_igual "$p" "$d"; then acima=1; fi
      if sob_ou_igual "$d" "$p"; then
        [ "${#p}" -gt "$dono_len" ] && dono_len="${#p}"
        if [ "$n" = "$stack" ] && [ "${#p}" -gt "$meu_len" ]; then meu_len="${#p}"; fi
      fi
    done <<<"$pastas"
    if [ -z "$d" ] || [ "$acima" -eq 1 ] || { [ "$dono_len" -gt 0 ] && [ "$meu_len" -eq "$dono_len" ]; }; then
      printf '%s' "$f"; return 0
    fi
  done
  return 1
}

# O raio total visto da stack em rodagem; sem stack resolvida, o de antes (todo lock pesa).
raio_total_desta_stack() {  # stdin: diff
  local venvs linhas
  if [ -z "$REG_STACK" ] || [ -z "$REG_FAMILIA" ]; then raio_total_de; return $?; fi
  venvs="${PLATAFIRMA_VENVS:-$(dirname "$(dirname "$(readlink -f "$0")")")/../registro/venvs.json}"
  linhas="$(PLATAFIRMA_VENVS="$venvs" python3 "$REGISTRO" --familia "$REG_FAMILIA")" || { raio_total_de; return $?; }
  raio_total_da_stack "$REG_STACK" "$linhas"
}

# Linha da lista de portão: `<arquivo> | <glob> <glob>...`; sem `|`, sem raio declarado.
linha_arquivo() {
  local l="${1%%|*}"
  l="${l#"${l%%[![:space:]]*}"}"; l="${l%"${l##*[![:space:]]}"}"
  printf '%s' "$l"
}

# Gramática da linha (referencias/classes/teste.md no platafirma-casa): depois do arquivo, campos separados por `|`, cada
# um nomeado ou de palavra reservada, em qualquer ordem: `degrau: imagem|rodada`, `regressivo [#n]`,
# `quarentena [#débito]`, `preparo`; o que sobra é o raio, globs separados por espaço. Preenche
# CAMPO_*; CAMPO_ERRO diz o campo que a gramática não lê (nomeado e desconhecido, ou degrau de valor
# fora de pequeno/imagem/rodada).
campos_da_linha() {  # $1=linha crua da lista
  local resto campo valor
  CAMPO_GLOBS=""; CAMPO_DEGRAU=""; CAMPO_REGR=0; CAMPO_QUAR=""; CAMPO_PREP=0; CAMPO_ERRO=""
  case "$1" in *'|'*) resto="${1#*|}" ;; *) return 0 ;; esac
  while :; do
    campo="${resto%%|*}"
    campo="${campo#"${campo%%[![:space:]]*}"}"; campo="${campo%"${campo##*[![:space:]]}"}"
    case "$campo" in
      '') ;;
      degrau:*)
        valor="${campo#degrau:}"; valor="${valor#"${valor%%[![:space:]]*}"}"; valor="${valor%"${valor##*[![:space:]]}"}"
        case "$valor" in
          pequeno|imagem|rodada|demanda) CAMPO_DEGRAU="$valor" ;;
          *) CAMPO_ERRO="degrau: com valor '$valor' (pequeno, imagem, rodada ou demanda)" ;;
        esac ;;
      regressivo|regressivo[[:space:]]*) CAMPO_REGR=1 ;;
      quarentena|quarentena[[:space:]]*) CAMPO_QUAR="$campo" ;;
      preparo|preparo[[:space:]]*) CAMPO_PREP=1 ;;
      [a-z]*:*)
        case "${campo%%:*}" in
          *[!a-z-]*) CAMPO_GLOBS="${CAMPO_GLOBS:+$CAMPO_GLOBS }$campo" ;;
          *) CAMPO_ERRO="campo desconhecido '${campo%%:*}:'" ;;
        esac ;;
      *) CAMPO_GLOBS="${CAMPO_GLOBS:+$CAMPO_GLOBS }$campo" ;;
    esac
    case "$resto" in *'|'*) resto="${resto#*|}" ;; *) break ;; esac
  done
  return 0
}

# Rodada diária: os três degraus de uma família, um de cada vez, cada um com o seu
# tempo. O do pequeno, medido sobre a lista inteira (o limite do caminho comum), vai à saída e, acima do
# teto, ao balde de débito técnico (#2856), uma linha por família. O pior resultado vence: vermelho
# (1), depois não medido (5), depois o resto.
rodada_diaria() {  # $1=clone $2=familia $3=bancada $4=arvore $5=teto(s)
  local c="$1" familia="$2" bancada="$3" arv="$4" teto="$5" deg t0 s rc rcs=()
  # sem memo: o tempo de um veredito reaproveitado não mede nada, e a rodada existe para medir de novo
  local -x PF_TESTE_SEM_MEMO=1
  for deg in pequeno imagem rodada; do
    t0="$(date +%s)"
    rc=0; portao_da_familia "$c" "$familia" "$bancada" "$arv" "" "$deg" || rc=$?
    s=$(( $(date +%s) - t0 ))
    printf 'degrau %s de %s: %s s\n' "$deg" "$familia" "$s"
    if [ "$deg" = pequeno ] && [ "$rc" -le 1 ] && [ "$s" -gt "$teto" ]; then
      printf 'degrau pequeno de %s: %s s, acima do teto de %s s\n' "$familia" "$s" "$teto"
      balde_do_pequeno "$familia" "$s" "$teto"
    fi
    rcs+=("$rc")
  done
  for rc in "${rcs[@]}"; do [ "$rc" -eq 1 ] && return 1; done
  for rc in "${rcs[@]}"; do [ "$rc" -eq 5 ] && return 5; done
  for rc in "${rcs[@]}"; do [ "$rc" -ne 0 ] && return "$rc"; done
  return 0
}

# Uma linha no balde de débito técnico por família cujo pequeno passa do teto: lê o balde antes e não
# admite de novo; falhar em admitir avisa e não derruba a rodada (o tempo já saiu na saída).
balde_do_pequeno() {  # $1=familia $2=segundos $3=teto
  local familia="$1" s="$2" teto="$3" tarefas hoje saida
  tarefas="${PF_TAREFAS_BIN:-$(dirname "$(dirname "$(readlink -f "$0")")")/tarefas}"
  [ -x "$tarefas" ] || { printf 'balde: sem %s, linha não admitida\n' "$tarefas" >&2; return 0; }
  if "$tarefas" dt listar 2>/dev/null | grep -qF "o degrau pequeno de $familia passa de"; then
    printf 'balde: já há linha aberta para o degrau pequeno de %s\n' "$familia"
    return 0
  fi
  hoje="$(date +%F)"
  if saida="$("$tarefas" dt admitir "teste — o degrau pequeno de $familia passa de $teto s no caminho comum" \
      --medido-em "$hoje" \
      --evidencia "rodada diária de $hoje sobre origin/main: o degrau pequeno de $familia levou $s s, teto de $teto s" \
      --raio "$familia@${REG_SUBARVORE:+$REG_SUBARVORE/}VERDES" \
      --esperado "o degrau pequeno de $familia cabe em $teto s: teste rodar $familia --portao sai em até $teto s" \
      --stack "$REG_STACK" 2>&1)"; then
    printf 'balde: %s\n' "$saida"
  else
    printf 'balde: não admiti a linha (%s)\n' "$(printf '%s' "$saida" | head -n 1)" >&2
  fi
  return 0
}

# O degrau da linha entra na rodada pedida? $1=pedido (pequeno|imagem|rodada|todos), $2=degrau da
# linha, $3=campo de quarentena (vazio = fora dela). Quarentena não é degrau: roda só na rodada.
degrau_entra() {
  # demanda: a prova de tela não roda no portão nem na
  # rodada; só quando pedida pelo nome. Nem 'todos' a leva.
  if [ "$2" = demanda ]; then [ "$1" = demanda ]; return; fi
  [ "$1" = demanda ] && return 1
  [ "$1" = todos ] && return 0
  if [ -n "$3" ]; then [ "$1" = rodada ]; return; fi
  [ "$1" = "$2" ]
}

alcanca() {  # $1=arquivo da lista (relativo à raiz do repo) $2=globs $3=diff ; 0 = o diff o alcança
  local f g gs=()
  read -r -a gs <<<"$2"
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    [ "$f" = "$1" ] && return 0   # o próprio teste mudou
    for g in "${gs[@]}"; do
      casa_glob "$f" "$g" && return 0
    done
  done <<<"$3"
  return 1
}

# linha sem raio não é alcançada por diff nenhum. Só roda quando o próprio arquivo dela
# mudou ou quando ela entrou ou mudou na lista (`alcanca` com globs vazios).

# Chave do memo do portão: (árvore, chave, fontes servidas) na rodada inteira; (árvore,
# chave, fontes servidas, hash da seleção) na parcial. Veredito parcial nunca responde pela
# rodada inteira. As fontes servidas são a casa e o harness da release no ar, que a
# suíte lê em leitura: promover uma delas muda o que a mesma árvore mede.
fontes_servidas_hash() {
  local rel="${PLATAFIRMA_RELEASE:-/opt/platafirma/current}" nome linha=""
  for nome in casa harness; do
    linha="$linha|$nome=$(readlink -f "$rel/$nome" 2>/dev/null || true)"
  done
  printf '%s' "$linha" | sha256sum | cut -c1-12
}

memo_do_portao() {  # $1=vereditos_dir $2=arvore
  local m
  m="$(caminho_veredito "$1" "$2" "$REG_STACK" "$CHAVE_HASH")"
  m="${m%.json}-rel$(fontes_servidas_hash).json"
  [ -z "${SELECAO_HASH:-}" ] || m="${m%.json}-sel${SELECAO_HASH}.json"
  printf '%s' "$m"
}

# o RLIMIT_NPROC (56000 na porta, _rlimits_filho) conta processos e threads de todo
# o usuario, nao so desta suite. folga_nproc imprime quantos ainda cabem (soft menos as
# tarefas vivas do usuario), ou nada quando o teto e ilimitado ou ilegivel; teto_por_folga
# corta um numero de trabalhadores para caber nela, a PF_TESTE_THREADS_POR_TRABALHADOR
# (padrao 150) por trabalhador, nunca abaixo de 1.
folga_nproc() {
  local soft vivas
  soft="$(ulimit -Su 2>/dev/null)" || return 0
  case "$soft" in ''|unlimited|*[!0-9]*) return 0 ;; esac
  vivas="$(ps -L -u "$(id -u)" --no-headers 2>/dev/null | wc -l)" || return 0
  case "$vivas" in ''|*[!0-9]*|0) return 0 ;; esac
  printf '%s' "$(( soft > vivas ? soft - vivas : 0 ))"
}

teto_por_folga() {  # $1=trabalhadores pedidos; imprime o que cabe
  local pedido="$1" folga orc cabe
  folga="$(folga_nproc)"
  [ -n "$folga" ] || { printf '%s' "$pedido"; return 0; }
  orc="${PF_TESTE_THREADS_POR_TRABALHADOR:-150}"
  case "$orc" in ''|*[!0-9]*|0) orc=150 ;; esac
  cabe="$(( folga / orc ))"
  [ "$cabe" -lt 1 ] && cabe=1
  [ "$cabe" -lt "$pedido" ] && pedido="$cabe"
  printf '%s' "$pedido"
}

# `teste rodar <repositório> --portao` roda a lista de portão de toda chave do
# repositório que declara subárvore de teste, cada uma no seu ambiente, e passa quando
# todas passam. O registro das chaves vem da árvore medida (a que o push ou a promoção
# leva), não do verbo no ar. Cada chave é um processo próprio (memo por árvore e chave).
portao_da_familia() {  # $1=clone $2=familia $3=bancada(chave ou vazio) $4=arvore(ou vazio) $5=base(ou vazio) $6=degrau
  local c="$1" familia="$2" bancada="$3" arv="$4" base="${5:-}" degrau_fam="${6:-pequeno}" venvs linhas chave lock sub
  # toda chave recebe --base, e cada uma decide o próprio raio
  # total (raio_total_desta_stack): o lock de uma stack não roda a lista inteira das outras.
  local base_args=()
  if [ -n "$base" ]; then
    if diff_da_base "$c" "$base" "$([ -n "$arv" ] && echo 1 || echo 0)" >/dev/null; then
      base_args=(--base "$base")
    else
      # base que não se lê é falha de ambiente, não lista inteira
      printf 'portao %s: NAO MEDIDO — base %s ilegível em %s\n' "$familia" "$base" "$c"
      return 5
    fi
  fi
  venvs="${PLATAFIRMA_VENVS:-$c/registro/venvs.json}"
  [ -r "$venvs" ] || venvs="$(dirname "$(dirname "$(readlink -f "$0")")")/../registro/venvs.json"
  linhas="$(PLATAFIRMA_VENVS="$venvs" python3 "$REGISTRO" --familia "$familia")" || exit $?
  local chaves=() rc rc_fam=0 vermelhas=() nao_medidas=() pendentes=()
  while IFS=$'\t' read -r chave lock sub; do
    [ -n "$chave" ] && [ -n "$sub" ] || continue
    chaves+=("$chave")
  done <<<"$linhas"
  if [ "${#chaves[@]}" -eq 0 ]; then
    printf 'suite VERDE: %s — nenhuma chave com subárvore de teste no registro (nada a medir)\n' "$familia"
    return 0
  fi
  # As chaves rodam ao mesmo tempo (incidente #3335): cada uma é processo próprio, com
  # venv e memo próprios, e a saída de cada uma sai inteira, na ordem do registro. O
  # artefato pinado entra na árvore uma vez, antes: as chaves o achariam ao mesmo tempo e
  # o construtor escreve no mesmo destino. Só a leitura do memo dispensa isso.
  [ "${PF_TESTE_SO_MEMO:-0}" = 1 ] || terceiros_na_arvore "$c"
  # concorrência com teto (antipadrões de código F9). As sete chaves do harness
  # subindo juntas, cada uma com seu pool do pytest-xdist, estouravam o RLIMIT_NPROC do
  # host (EAGAIN, can't start new thread). No máximo PF_TESTE_CHAVES_PARALELAS chaves
  # rodam ao mesmo tempo (padrão 3), e sem PF_TESTE_PARALELO cada uma recebe a sua fatia
  # dos núcleos, de modo que a soma dos trabalhadores não passa de nproc.
  local tmpd i conc ncpu_fam fatia
  conc="${PF_TESTE_CHAVES_PARALELAS:-3}"
  case "$conc" in ''|*[!0-9]*|0) conc=1 ;; esac
  [ "$conc" -gt "${#chaves[@]}" ] && conc="${#chaves[@]}"
  ncpu_fam="$(nproc 2>/dev/null || echo 2)"
  fatia="$(( ncpu_fam / conc ))"
  [ "$fatia" -lt 2 ] && fatia=2
  # a folga do teto de processos se divide entre as chaves simultaneas
  local cabem
  cabem="$(teto_por_folga "$(( conc * fatia ))")"
  if [ "$cabem" -lt "$(( conc * fatia ))" ]; then
    [ "$cabem" -lt "$conc" ] && conc="$cabem"
    fatia="$(( cabem / conc ))"
    [ "$fatia" -lt 1 ] && fatia=1
    # prefixo `paralelo:`, nunca `portao `: o release le a primeira linha `portao ` como veredito
    printf 'paralelo: %s: folga do teto de processos cabe %s trabalhador(es): %s chave(s) por vez, %s cada\n' \
      "$familia" "$cabem" "$conc" "$fatia" >&2
  fi
  tmpd="$(mktemp -d "${TMPDIR:-/tmp}/teste-portao.XXXXXX")" || morre "não criei o diretório de saída do portão" 3
  for i in "${!chaves[@]}"; do
    chave="${chaves[$i]}"
    while [ "$(jobs -rp | wc -l)" -ge "$conc" ]; do wait -n 2>/dev/null || true; done
    (
      export PF_TESTE_PARALELO="${PF_TESTE_PARALELO:-$fatia}"
      if [ -n "$arv" ]; then
        PLATAFIRMA_VENVS="$venvs" "$0" rodar "$chave" --portao --degrau "$degrau_fam" --arvore "$arv" ${base_args[@]+"${base_args[@]}"} >"$tmpd/$i.out" 2>"$tmpd/$i.err"
      else
        PLATAFIRMA_VENVS="$venvs" "$0" rodar "$chave${bancada:+@$bancada}" --portao --degrau "$degrau_fam" ${base_args[@]+"${base_args[@]}"} >"$tmpd/$i.out" 2>"$tmpd/$i.err"
      fi
      echo "$?" >"$tmpd/$i.rc"
    ) &
  done
  wait
  for i in "${!chaves[@]}"; do
    chave="${chaves[$i]}"
    rc=5
    [ -s "$tmpd/$i.rc" ] && read -r rc <"$tmpd/$i.rc"
    cat "$tmpd/$i.err" >&2
    cat "$tmpd/$i.out"
    case "$rc" in
      0) : ;;
      1) vermelhas+=("$chave") ;;
      6) pendentes+=("$chave") ;;
      *) nao_medidas+=("$chave (exit $rc)") ;;
    esac
  done
  rm -rf "$tmpd"
  if [ "${#vermelhas[@]}" -gt 0 ]; then
    printf 'portao %s: VERMELHO — %s\n' "$familia" "${vermelhas[*]}"
    return 1
  fi
  if [ "${#nao_medidas[@]}" -gt 0 ]; then
    printf 'portao %s: NAO MEDIDO — %s\n' "$familia" "${nao_medidas[*]}"
    return 5
  fi
  if [ "${#pendentes[@]}" -gt 0 ]; then
    printf 'portao %s: AINDA NAO MEDIDO — %s\n' "$familia" "${pendentes[*]}"
    return 6
  fi
  printf 'portao %s: VERDE — %s\n' "$familia" "${chaves[*]}"
  return "$rc_fam"
}

ato_detectar() {
  local nome="" chave="" c
  while [ $# -gt 0 ]; do
    case "$1" in
      --chave) shift; [ $# -gt 0 ] || morre "--chave exige um valor" 2; chave="$1"; shift ;;
      -*) ajuda_recusar_flag "${VERBO_ATUAL:-ops}" verificar "$1" ;;
      *) [ -z "$nome" ] && nome="$1" || morre "argumento extra: $1" 2; shift ;;
    esac
  done
  [ -n "$nome" ] || [ -n "$chave" ] || ajuda_recusar_uso "${VERBO_ATUAL:-ops}" verificar
  if [ -n "$chave" ]; then
    avisa_deprecado "--chave está deprecado; aponte o nome da stack ou repositório no primeiro argumento" "chave"
  fi

  local alvo_resolver="${chave:-$nome}"
  resolver_registro "$alvo_resolver"
  case "$nome" in *@*) REG_BANCADA="${nome#*@}" ;; esac  # --chave nao apaga a bancada escolhida
  declara_bancada
  c="$(clone_de "$REG_FAMILIA${REG_BANCADA:+@$REG_BANCADA}")" || exit $?
  if [ "$REG_ESTEIRA" = "documento" ]; then
    if [ "$REG_FAMILIA" = "platafirma-casa" ]; then
      printf '%s  ·  esteira documento (sem ingestão)  ·  runner portão das stacks da família  ·  caminho %s  ·  rodaria: teste rodar %s --portao\n' \
        "$nome" "$c" "$REG_FAMILIA"
    else
      printf '%s  ·  esteira documento (sem ingestão)  ·  caminho %s\n' \
        "$nome" "$c"
    fi
    return 0
  fi
  ambiente_do_registro "$c" || exit $?

  local raiz="$c"
  [ -n "$REG_SUBARVORE" ] && raiz="$c/$REG_SUBARVORE"
  local runner="pytest"
  local linha_cmd="uv run --python $CHAVE_PY --with pytest pytest"
  if [ "$REG_ESTEIRA" = "documento" ]; then
    runner="documento"
  fi
  if lock_e_node; then
    runner="node"
    linha_cmd="node <arquivo> (node_modules de $CHAVE_DEST)"
  fi

  # Formato conforme: stack, runner, chave, caminho e a linha
  printf '%s  ·  stack %s  ·  runner %s  ·  chave %s-%s  ·  caminho %s  ·  coleta %s  ·  rodaria: %s\n' \
    "$nome" "$REG_STACK" "$runner" "$REG_STACK" "$CHAVE_HASH" "$raiz" "${REG_TESTES:-raiz}" "$linha_cmd"
  return 0
}

ato_inventario() {
  local nome="" modo_all=0 json_out=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --all) modo_all=1; shift ;;
      --json) json_out=1; shift ;;
      -*) ajuda_recusar_flag "${VERBO_ATUAL:-ops}" verificar "$1" ;;
      *) [ -z "$nome" ] && nome="$1" || morre "argumento extra: $1" 2; shift ;;
    esac
  done

  local venvs="${PLATAFIRMA_VENVS:-$(dirname "$(dirname "$(readlink -f "$0")")")/../registro/venvs.json}"

  if [ "$modo_all" -eq 1 ]; then
    local linhas
    linhas="$(PLATAFIRMA_VENVS="$venvs" python3 "$REGISTRO" --all)" || exit $?
    while IFS=$'\t' read -r s_nome s_fam s_lock s_teste s_esteira; do
      [ -n "$s_nome" ] || continue
      printf '%s (%s): fóssil: não medido\n' "$s_nome" "$s_fam"
    done <<<"$linhas"
    return 0
  fi

  [ -n "$nome" ] || morre "inventario exige <nome> ou --all" 2
  resolver_registro "$nome"
  declara_bancada
  local c; c="$(clone_de "$REG_FAMILIA${REG_BANCADA:+@$REG_BANCADA}")" || exit $?

  local raiz="$c"
  [ -n "$REG_SUBARVORE" ] && raiz="$c/$REG_SUBARVORE"

  printf '# inventário de testes: %s (%s)\n' "$nome" "$REG_FAMILIA"
  local achados=() arq
  if [ -n "$REG_TESTES" ]; then  # só o que a stack coleta
    local col; col="$(coleta_da_stack "$raiz" 2>/dev/null)" || col=""
    while IFS= read -r arq; do [ -n "$arq" ] && achados+=("$raiz/$arq"); done <<<"$col"
  else
    while IFS= read -r arq; do
      [ -n "$arq" ] || continue
      achados+=("$arq")
    done < <(find "$raiz" -type f \( -name "test_*.py" -o -name "*_test.py" \) 2>/dev/null | sort)
  fi

  # A lista de portão lida pelos dois eixos: o degrau (pequeno, imagem,
  # rodada) e o tipo. O tipo ainda não tem marca na linha (padrão testes, §1): só `regressivo` se
  # lê dela, e contrato e integração saem com zero escrito e a nota, o zero explícito da spec §4.
  local verdes_lista=() cand arq_l d n_pequeno=0 n_imagem=0 n_rodada=0 n_quar=0 n_regr=0 n_prep=0 n_ilegivel=0 n_fora=0
  local -A degrau_do=() vistos=()
  cand="$(lista_portao_de "$c" "$REG_SUBARVORE")"
  if [ -n "$cand" ]; then
    while IFS= read -r l; do
      case "$l" in ''|'#'*) continue ;; esac
      arq_l="$(linha_arquivo "$l")"; [ -n "$arq_l" ] || continue
      campos_da_linha "$l"
      verdes_lista+=("$arq_l")
      if [ -n "$CAMPO_ERRO" ]; then n_ilegivel=$((n_ilegivel + 1)); degrau_do["$arq_l"]="ilegível"; continue; fi
      if [ "$CAMPO_PREP" -eq 1 ]; then n_prep=$((n_prep + 1)); degrau_do["$arq_l"]=preparo; continue; fi
      d="${CAMPO_DEGRAU:-pequeno}"
      case "$d" in
        pequeno) n_pequeno=$((n_pequeno + 1)) ;;
        imagem) n_imagem=$((n_imagem + 1)) ;;
        rodada) n_rodada=$((n_rodada + 1)) ;;
      esac
      [ -z "$CAMPO_QUAR" ] || n_quar=$((n_quar + 1))
      [ "$CAMPO_REGR" -eq 0 ] || n_regr=$((n_regr + 1))
      degrau_do["$arq_l"]="$d${CAMPO_QUAR:+ (quarentena)}"
    done < "$cand"
    printf '# degrau: pequeno %s · imagem %s · rodada %s · em quarentena %s · preparo %s · linha ilegível %s\n' \
      "$n_pequeno" "$n_imagem" "$n_rodada" "$n_quar" "$n_prep" "$n_ilegivel"
    printf '# tipo: regressivo %s · contrato 0 (sem marca na linha) · integração 0 (sem marca na linha)\n' "$n_regr"
  else
    printf '# lista de portão: ausente (suíte não medida) · degrau: pequeno 0 · imagem 0 · rodada 0\n'
  fi

  for arq in ${achados[@]+"${achados[@]}"}; do
    local rel="${arq#"$raiz"/}" rel_c="${arq#"$c"/}"
    local portao="fora" grau="-"
    for v in ${verdes_lista[@]+"${verdes_lista[@]}"}; do
      if [ "$rel" = "$v" ] || [ "$rel_c" = "$v" ] || [ "$rel_c" = "controle/$v" ]; then
        portao="portão"; grau="${degrau_do[$v]:-pequeno}"; vistos["$v"]=1
        break
      fi
    done
    [ "$portao" != fora ] || n_fora=$((n_fora + 1))
    printf '  %-50s  [%s]  degrau %s  fóssil: não medido\n' "$rel" "$portao" "$grau"
  done
  # a prova que a lista cita e o `find` de test_*.py não acha (as .mjs da ui, por exemplo) também entra
  for v in ${verdes_lista[@]+"${verdes_lista[@]}"}; do
    [ -z "${vistos[$v]:-}" ] || continue
    printf '  %-50s  [portão]  degrau %s  fóssil: não medido\n' "$v" "${degrau_do[$v]:-pequeno}"
  done
  if [ "${#achados[@]}" -eq 0 ] && [ "${#verdes_lista[@]}" -eq 0 ]; then
    printf 'nenhum arquivo de teste encontrado em %s\n' "$raiz"
  elif [ "$n_fora" -gt 0 ]; then
    printf '# fora do portão: %s\n' "$n_fora"
  fi
  return 0
}

ato_rodar() {
  local nome="" alvo="" chave="" arvore="" base="" degrau="" teto_pequeno="" portao=0 origem_main=0 EM_ARVORE=0 c rc extras=() extras_resolvidos=() com_banco=0
  local SELECAO_HASH=""  # visto por pytest_em_bloco (chave do memo parcial)
  local PRAZO=""         # visto por pytest_em_bloco e _node_em_bloco (--prazo ou PF_TESTE_TIMEOUT)
  while [ $# -gt 0 ]; do
    case "$1" in
      --banco) com_banco=1; shift ;;
      --chave) shift; [ $# -gt 0 ] || morre "--chave exige um valor" 2; chave="$1"; shift ;;
      --base) shift; [ $# -gt 0 ] || morre "--base exige uma rev" 2; base="$1"; shift ;;
      --degrau) shift; [ $# -gt 0 ] || morre "--degrau exige pequeno, imagem ou rodada" 2; degrau="$1"; shift ;;
      --prazo) shift; [ $# -gt 0 ] || morre "--prazo exige os segundos" 2; PRAZO="$1"; shift ;;
      --teto-pequeno) shift; [ $# -gt 0 ] || morre "--teto-pequeno exige os segundos" 2; teto_pequeno="$1"; shift ;;
      --portao) portao=1; shift ;;
      --origin-main) origem_main=1; shift ;;
      --arvore) shift; [ $# -gt 0 ] || morre "--arvore exige um caminho" 2; arvore="$1"; shift ;;
      -*) ajuda_recusar_flag "${VERBO_ATUAL:-ops}" verificar "$1" ;;
      *)
        if [ -z "$nome" ]; then nome="$1"
        elif [ -z "$alvo" ]; then alvo="$1"
        else extras+=("$1")   # mais de um alvo (#2856 linha 11)
        fi
        shift ;;
    esac
  done

  [ -n "$nome" ] || [ -n "$chave" ] || ajuda_recusar_uso "${VERBO_ATUAL:-ops}" verificar
  if [ -n "$chave" ]; then
    avisa_deprecado "--chave está deprecado; aponte o nome da stack ou repositório no primeiro argumento" "chave"
  fi
  # o degrau pedido. Sem --degrau o portão roda o pequeno; a rodada diária roda os três.
  case "$degrau" in
    '') ;;
    pequeno|imagem|rodada|demanda|todos) [ "$portao" -eq 1 ] || morre "--degrau só com --portao: o degrau é da lista de portão" 2 ;;
    *) morre "--degrau '$degrau': use pequeno, imagem, rodada, demanda ou todos" 2 ;;
  esac
  case "$teto_pequeno" in
    '') ;;
    *[!0-9]*) morre "--teto-pequeno '$teto_pequeno': use os segundos, um inteiro" 2 ;;
    *) [ "$origem_main" -eq 1 ] || morre "--teto-pequeno só com --origin-main: o teto é da rodada diária" 2 ;;
  esac
  case "$PRAZO" in
    '') ;;
    *[!0-9]*|0) morre "--prazo '$PRAZO': use os segundos, um inteiro positivo" 2 ;;
  esac
  local degrau_pedido="${degrau:-pequeno}"
  [ -n "$degrau" ] || [ "$origem_main" -ne 1 ] || degrau_pedido=todos

  local alvo_resolver="${chave:-$nome}"
  resolver_registro "$alvo_resolver"
  case "$nome" in *@*) REG_BANCADA="${nome#*@}" ;; esac  # --chave nao apaga a bancada escolhida

  # Rodada diária: a lista inteira sobre origin/main, numa árvore descartável do
  # clone base da bancada (<bancada>/<repo>), que o job da automação não tem por cadeira. A árvore
  # nasce sob a raiz que --arvore aceita e some na saída.
  if [ "$origem_main" -eq 1 ]; then
    { [ "$portao" -eq 1 ] && [ -z "$alvo" ] && [ -z "$arvore" ] && [ -z "$base" ]; } \
      || morre "--origin-main só com --portao, sem <alvo>, sem --arvore e sem --base" 2
    declara_bancada
    local inst_main="${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}"
    MAIN_CLONE="$BANCADA/$REG_FAMILIA"
    [ -e "$MAIN_CLONE/.git" ] || morre "sem clone base de $REG_FAMILIA em $BANCADA" 3
    git -C "$MAIN_CLONE" fetch -q origin main 2>/dev/null \
      || morre "não consegui buscar origin/main de $REG_FAMILIA" 3
    mkdir -p "$inst_main/var/pre-push/arvores" 2>/dev/null
    MAIN_ARVORE="$(mktemp -d "$inst_main/var/pre-push/arvores/diaria.XXXXXX")" \
      || morre "não criei a árvore da rodada diária sob $inst_main/var/pre-push/arvores" 3
    trap 'git -C "$MAIN_CLONE" worktree remove --force "$MAIN_ARVORE" >/dev/null 2>&1; git -C "$MAIN_CLONE" worktree prune >/dev/null 2>&1; rm -rf "$MAIN_ARVORE"' EXIT
    git -C "$MAIN_CLONE" worktree add -q --detach "$MAIN_ARVORE" origin/main >/dev/null 2>&1 \
      || morre "não materializei origin/main de $REG_FAMILIA em $MAIN_ARVORE" 3
    arvore="$MAIN_ARVORE"
    printf 'origem:    origin/main de %s @ %s\n' "$REG_FAMILIA" "$(git -C "$MAIN_ARVORE" rev-parse --short HEAD)" >&2
  fi

  if [ -n "$arvore" ]; then
    c="$(validar_arvore "$arvore")" || exit $?
    EM_ARVORE=1
  else
    declara_bancada
    c="$(clone_de "$REG_FAMILIA${REG_BANCADA:+@$REG_BANCADA}")" || exit $?
    travar_bancada "$c" "$nome" "$alvo" ${extras[@]+"${extras[@]}"}
  fi

  local raiz="$c"
  [ -n "$REG_SUBARVORE" ] && raiz="$c/$REG_SUBARVORE"

  if [ -n "$alvo" ] && [ -z "$chave" ] && { [ "$REG_ESTEIRA" = "documento" ] || [ "${nome%%@*}" = "$REG_FAMILIA" ]; }; then
    local venvs_doc s_nome s_lock s_sub s_casada="" melhor_len=0 alvo_rel="${alvo%%::*}"
    alvo_rel="${alvo_rel#./}"
    alvo_rel="${alvo_rel%/}"
    venvs_doc="${PLATAFIRMA_VENVS:-$(dirname "$(dirname "$(readlink -f "$0")")")/../registro/venvs.json}"
    while IFS=$'\t' read -r s_nome s_lock s_sub; do
      [ -n "$s_sub" ] && [ "$s_sub" != "-" ] || continue
      case "$alvo_rel" in
        "$s_sub"|"$s_sub"/*)
          if [ "${#s_sub}" -gt "$melhor_len" ]; then
            s_casada="$s_nome"
            melhor_len="${#s_sub}"
          fi
          ;;
      esac
    done < <(PLATAFIRMA_VENVS="$venvs_doc" python3 "$REGISTRO" --familia "$REG_FAMILIA")
    if [ -n "$s_casada" ]; then
      local stack_antes="$REG_STACK"
      resolver_registro "${s_casada}${REG_BANCADA:+@$REG_BANCADA}"
      # Stack com globs "testes" (ex.: acervo em testes/) só casa alvo dentro desses globs
      if [ -n "$REG_TESTES" ] && [ "$alvo_rel" != "$REG_SUBARVORE" ]; then
        local _casa_glob=0 _g _base="${alvo_rel##*/}"
        local _globs=()
        IFS=',' read -r -a _globs <<<"$REG_TESTES"
        for _g in "${_globs[@]}"; do
          case "$_base" in $_g) _casa_glob=1; break ;; esac
        done
        if [ "$_casa_glob" -eq 0 ]; then
          resolver_registro "$alvo_resolver"
          case "$nome" in *@*) REG_BANCADA="${nome#*@}" ;; esac
          s_casada=""
        fi
      fi
      if [ -n "$s_casada" ]; then
        raiz="$c"
        [ -n "$REG_SUBARVORE" ] && raiz="$c/$REG_SUBARVORE"
        [ "$REG_STACK" = "$stack_antes" ] || printf 'ambiente:  %s -> stack %s (subárvore %s)\n' "$nome" "$REG_STACK" "$REG_SUBARVORE" >&2
      fi
    fi
  fi

  if [ "$REG_ESTEIRA" = "documento" ]; then
    [ -z "$alvo" ] || morre "esteira documento mede a árvore inteira: <alvo> não se aplica" 2
    if [ "$REG_FAMILIA" != "platafirma-casa" ]; then
      rodar_documento "$c" "$REG_FAMILIA" "$EM_ARVORE"
      return $?
    fi
  fi

  # o repositório inteiro no portão — toda chave com subárvore de teste
  if { [ "$portao" -eq 1 ] || [ "$REG_ESTEIRA" = "documento" ]; } && [ -z "$alvo" ] && [ -z "$chave" ] && [ "${nome%%@*}" = "$REG_FAMILIA" ]; then
    local arv_fam=""
    [ "$EM_ARVORE" -eq 1 ] && arv_fam="$c"
    if [ "$origem_main" -eq 1 ] && [ "$degrau_pedido" = todos ]; then
      rodada_diaria "$c" "$REG_FAMILIA" "$REG_BANCADA" "$arv_fam" "${teto_pequeno:-${PF_TESTE_TETO_PEQUENO:-60}}"
      return $?
    fi
    portao_da_familia "$c" "$REG_FAMILIA" "$REG_BANCADA" "$arv_fam" "$base" "$degrau_pedido"
    return $?
  fi

  if [ -n "$alvo" ]; then
    alvo="$(alvo_de "$c" "$alvo")" || exit $?
    local resolvido x
    for x in ${extras[@]+"${extras[@]}"}; do
      resolvido="$(alvo_de "$c" "$x")" || exit $?
      extras_resolvidos+=("$resolvido")
    done
  fi

  local alvos=() lista_portao="" ausentes=()
  if [ "$portao" -eq 1 ]; then
    # lista na própria subárvore; ausente é suíte não medida; vazia vale
    lista_portao="$(lista_portao_de "$c" "$REG_SUBARVORE")"
    if [ -z "$lista_portao" ]; then
      printf 'suite INDISPONIVEL: %s — sem lista de portão em %s/ (tests/VERDES ou VERDES: lista ausente é suíte não medida)\n' \
        "$nome" "${REG_SUBARVORE:-.}"
      exit 5
    fi
    # com --base, roda o que o diff alcança pelo raio declarado e os
    # regressivos, e mais nenhum. Raio total (lista fixa no código): a lista inteira. Base
    # ilegível: sai 5, não medido.
    local seleciona=0 dif="" tot="" pulados=() sel_rels=() n_lista=0 linha_crua globs dest rel_repo
    if [ -n "$base" ] && [ -z "$alvo" ]; then
      if dif="$(diff_da_base "$c" "$base" "$EM_ARVORE")"; then
        if tot="$(printf '%s\n' "$dif" | raio_total_desta_stack)"; then
          printf 'raio total: %s\n' "$tot"
        else
          seleciona=1
        fi
      else
        # base que não se lê é falha de ambiente, não lista inteira
        printf 'suite INDISPONIVEL: %s — base %s ilegível em %s\n' "$nome" "$base" "$c"
        exit 5
      fi
    fi
    local novas_lista="" regr prep pula preparos_dest=() degr n_prova_sel=0 invalidas=()
    local fora_peq=0 fora_img=0 fora_rod=0 fora_quar=0 fora_dem=0
    if [ "$seleciona" -eq 1 ]; then
      novas_lista="$(linhas_novas_da_lista "$c" "$lista_portao" "$base" "$EM_ARVORE")"
    fi
    while IFS= read -r linha_crua; do
      case "$linha_crua" in ''|'#'*) continue ;; esac
      linha="$(linha_arquivo "$linha_crua")"
      campos_da_linha "$linha_crua"; globs="$CAMPO_GLOBS"
      [ -n "$linha" ] || continue
      if [ -n "$CAMPO_ERRO" ]; then invalidas+=("$linha ($CAMPO_ERRO)"); continue; fi
      if [ -f "$raiz/$linha" ]; then
        dest="$linha"; rel_repo="${REG_SUBARVORE:+$REG_SUBARVORE/}$linha"
      elif [ -f "$c/$linha" ]; then
        dest="$c/$linha"; rel_repo="$linha"
      else
        ausentes+=("$linha"); continue
      fi
      # `arquivo | preparo` (o build de que as provas dependem) não é teste: não
      # entra na contagem nem é selecionado por si; roda antes, quando a seleção não é vazia.
      prep="$CAMPO_PREP"
      # no estágio o dist/ já vem construído da própria imagem: o preparo do host não roda
      if [ "$prep" -eq 1 ] && [ -n "${PF_TESTE_ESTAGIO:-}" ]; then continue; fi
      if [ "$prep" -eq 1 ] && [ "$seleciona" -eq 1 ]; then preparos_dest+=("$dest"); continue; fi
      # o degrau pedido decide que linhas entram; o preparo não tem degrau (roda antes,
      # com rede, para quem for selecionado). Quarentena não é degrau: só entra na rodada.
      degr="${CAMPO_DEGRAU:-pequeno}"
      if [ "$prep" -eq 0 ] && ! degrau_entra "$degrau_pedido" "$degr" "$CAMPO_QUAR"; then
        if [ -n "$CAMPO_QUAR" ]; then fora_quar=$((fora_quar + 1))
        elif [ "$degr" = imagem ]; then fora_img=$((fora_img + 1))
        elif [ "$degr" = rodada ]; then fora_rod=$((fora_rod + 1))
        elif [ "$degr" = demanda ]; then fora_dem=$((fora_dem + 1))
        else fora_peq=$((fora_peq + 1)); fi
        continue
      fi
      n_lista=$((n_lista + 1))
      # roda o raio de ataque da mudança e os regressivos, e mais nenhum. `arquivo |
      # regressivo #<defeito>` roda sempre; linha com raio roda se algum glob casa o diff; linha
      # sem raio só roda quando o próprio arquivo mudou ou quando entrou ou mudou na lista.
      if [ "$seleciona" -eq 1 ]; then
        regr="$CAMPO_REGR"; pula=0
        if [ "$regr" -eq 0 ] && ! printf '%s\n' "$novas_lista" | grep -qxF -- "$linha"; then
          alcanca "$rel_repo" "$globs" "$dif" || pula=1
        fi
        if [ "$pula" -eq 1 ]; then pulados+=("$linha"); continue; fi
      fi
      alvos+=("$dest"); sel_rels+=("$rel_repo")
      # o regime de cada linha (delatores e rede fechada só no pequeno); quarentena roda como rodada
      if [ "$prep" -eq 1 ]; then DEGRAU_DE_ALVO["$dest"]=preparo
      else
        n_prova_sel=$((n_prova_sel + 1))
        if [ -n "$CAMPO_QUAR" ]; then DEGRAU_DE_ALVO["$dest"]=rodada; else DEGRAU_DE_ALVO["$dest"]="$degr"; fi
      fi
    done < "$lista_portao"
    if [ "${#invalidas[@]}" -gt 0 ]; then
      printf 'suite INDISPONIVEL: %s — %s tem linha que a gramática não lê: %s\n' \
        "$nome" "${lista_portao#"$c"/}" "${invalidas[*]}"
      exit 5
    fi
    printf 'degrau: %s · %s linha(s) dele · fora: pequeno %s, imagem %s, rodada %s, demanda %s, quarentena %s\n' \
      "$degrau_pedido" "$n_lista" "$fora_peq" "$fora_img" "$fora_rod" "$fora_dem" "$fora_quar"
    # o veredito de quem não mediu a lista inteira (degrau que deixou linha de fora) tem chave própria,
    # como o da seleção por raio: pequeno verde nunca responde pela lista inteira
    local fora_n=$((fora_peq + fora_img + fora_rod + fora_dem + fora_quar))
    if [ "$seleciona" -eq 0 ] && [ "$fora_n" -gt 0 ] && [ "${#sel_rels[@]}" -gt 0 ]; then
      SELECAO_HASH="$(printf 'degrau=%s\n%s\n' "$degrau_pedido" "$(printf '%s\n' "${sel_rels[@]}" | LC_ALL=C sort)" | sha256sum | cut -c1-16)"
    fi
    if [ "${#ausentes[@]}" -gt 0 ]; then
      printf 'suite INDISPONIVEL: %s — %s lista arquivo que não existe na árvore: %s\n' \
        "$nome" "${lista_portao#"$c"/}" "${ausentes[*]}"
      exit 5
    fi
    if [ "$seleciona" -eq 1 ]; then
      local resumo_pulados="nenhum" k
      if [ "${#pulados[@]}" -gt 0 ]; then
        resumo_pulados="${pulados[*]:0:6}"
        [ "${#pulados[@]}" -le 6 ] || resumo_pulados+=" +$(( ${#pulados[@]} - 6 ))"
      fi
      printf 'seleção: %s de %s arquivos (pulados: %s)\n' "${#alvos[@]}" "$n_lista" "$resumo_pulados"
      # rodada parcial tem chave de memo própria; seleção igual à lista inteira é rodada inteira
      if [ "$((${#pulados[@]} + fora_n))" -gt 0 ] && [ "${#sel_rels[@]}" -gt 0 ]; then
        SELECAO_HASH="$(printf '%s\n%s\n' "$([ "$fora_n" -eq 0 ] || echo "degrau=$degrau_pedido")" "$(printf '%s\n' "${sel_rels[@]}" | LC_ALL=C sort)" | sha256sum | cut -c1-16)"
      fi
      if [ "${#alvos[@]}" -eq 0 ] && [ "$n_lista" -gt 0 ]; then
        printf 'suite VERDE: %s — nenhum arquivo da lista alcançado pela mudança (%s de %s pulados)\n' \
          "$nome" "${#pulados[@]}" "$n_lista"
        return 0
      fi
      # o preparo vai na frente: as provas medem o que ele constrói
      if [ "${#preparos_dest[@]}" -gt 0 ]; then
        alvos=("${preparos_dest[@]}" "${alvos[@]}")
      fi
    fi
    # o veredito do estágio tem chave própria: o verde da lista rodada no navegador do host nunca responde
    # pelo da imagem
    if [ -n "${PF_TESTE_ESTAGIO:-}" ] && [ "${#sel_rels[@]}" -gt 0 ]; then
      SELECAO_HASH="$(printf 'estagio=%s\n%s\n' "${PF_TESTE_ESTAGIO_STACK:-}" "$(printf '%s\n' "${sel_rels[@]}" | LC_ALL=C sort)" | sha256sum | cut -c1-16)"
    fi
    if [ "${#alvos[@]}" -eq 0 ] || [ "$n_prova_sel" -eq 0 ]; then
      if [ "$fora_n" -gt 0 ]; then
        printf 'suite VERDE: %s — nenhuma linha do degrau %s na lista (fora dele: %s)\n' \
          "$nome" "$degrau_pedido" "$fora_n"
      else
        printf 'suite VERDE: %s — lista de portão vazia, declarada em %s\n' "$nome" "${lista_portao#"$c"/}"
      fi
      return 0
    fi
  elif [ -n "$alvo" ]; then
    alvos+=("$alvo" ${extras_resolvidos[@]+"${extras_resolvidos[@]}"})
  else
    local col rc_col=0 f
    col="$(coleta_da_stack "$raiz")" || rc_col=$?
    [ "$rc_col" -eq 0 ] || exit "$rc_col"
    while IFS= read -r f; do [ -n "$f" ] && alvos+=("$f"); done <<<"$col"
  fi

  ambiente_do_registro "$c" || exit $?
  terceiros_na_arvore "$c"
  [ "${com_banco:-0}" -eq 1 ] && carregar_ambiente_banco "${REG_STACK:-rag}"

  local rotulo="$nome"
  [ -n "$chave" ] && rotulo="$nome (chave $chave)"
  [ -z "$chave" ] && [ "$nome" != "$REG_STACK" ] && rotulo="$nome (chave $REG_STACK)"

  if lock_e_node; then
    printf '# %s · chave %s-%s · node <arquivo> (raiz %s)\n' "$nome" "$REG_STACK" "$CHAVE_HASH" "$raiz" >&2
    node_em_bloco "$c" "$raiz" "$rotulo" ${alvos:+"${alvos[@]}"}
    return $?
  fi

  # DT #57: alvo .sh explícito ou diretório com test_*.sh / *_test.sh roda em bash
  # em vez de cair no pytest e sair 5 ('no tests ran').
  local alvos_py=() alvos_sh=() a a_abs sh_dir=() py_tem="" f_sh
  for a in ${alvos[@]+"${alvos[@]}"}; do
    case "$a" in /*) a_abs="$a" ;; *) a_abs="$raiz/$a" ;; esac
    if [ -f "$a_abs" ]; then
      case "$a_abs" in
        *.sh) alvos_sh+=("$a_abs") ;;
        *)    alvos_py+=("$a") ;;
      esac
    elif [ -d "$a_abs" ]; then
      sh_dir=()
      while IFS= read -r f_sh; do
        [ -n "$f_sh" ] && sh_dir+=("$f_sh")
      done < <(find "$a_abs" -type f \( -name "test_*.sh" -o -name "*_test.sh" \) 2>/dev/null | sort)
      if [ "${#sh_dir[@]}" -gt 0 ]; then
        alvos_sh+=("${sh_dir[@]}")
        py_tem="$(find "$a_abs" -type f \( -name "test_*.py" -o -name "*_test.py" \) -print -quit 2>/dev/null)"
        [ -n "$py_tem" ] && alvos_py+=("$a")
      else
        alvos_py+=("$a")
      fi
    else
      alvos_py+=("$a")
    fi
  done

  if [ "${#alvos_sh[@]}" -gt 0 ] && [ "${#alvos_py[@]}" -eq 0 ]; then
    printf '# %s · chave %s-%s · bash <arquivo.sh> (raiz %s)\n' "$nome" "$REG_STACK" "$CHAVE_HASH" "$c" >&2
    shell_em_bloco "$c" "$raiz" "$rotulo" "${alvos_sh[@]}"
    return $?
  fi

  local rc_py=0 rc_sh=0
  if [ "${#alvos_py[@]}" -gt 0 ] || [ "${#alvos_sh[@]}" -eq 0 ]; then
    printf '# %s · chave %s-%s · uv run --python %s --with pytest pytest (raiz %s)\n' \
      "$nome" "$REG_STACK" "$CHAVE_HASH" "$CHAVE_PY" "$raiz" >&2
    pytest_em_bloco "$c" "$raiz" "$rotulo" "py:$CHAVE_PY" ${alvos_py:+"${alvos_py[@]}"} || rc_py=$?
  fi
  if [ "${#alvos_sh[@]}" -gt 0 ]; then
    printf '# %s · chave %s-%s · bash <arquivo.sh> (raiz %s)\n' "$nome" "$REG_STACK" "$CHAVE_HASH" "$c" >&2
    shell_em_bloco "$c" "$raiz" "$rotulo" "${alvos_sh[@]}" || rc_sh=$?
  fi
  [ "$rc_py" -eq 1 ] || [ "$rc_sh" -eq 1 ] && return 1
  [ "$rc_py" -eq 5 ] || [ "$rc_sh" -eq 5 ] && return 5
  [ "$rc_py" -ne 0 ] && return "$rc_py"
  return "$rc_sh"
}

shell_em_bloco() {  # $1=clone $2=raiz(cwd) $3=rotulo [$4=alvo...]
  local c="$1" raiz="$2" rotulo="$3"; shift 3
  local alvos=("$@") f f_abs rel rc_f n=0 n_falhos=0 falhos=()
  local inst="${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}" logd log tmpr timeout_sh path_env
  timeout_sh="${PRAZO:-${PF_TESTE_TIMEOUT:-300}}"
  path_env="$PATH"
  [ -d "${CHAVE_DEST:-}/bin" ] && path_env="$CHAVE_DEST/bin:$PATH"

  if [ "${PF_TESTE_VERBOSO:-0}" = 1 ]; then
    for f in "${alvos[@]}"; do
      case "$f" in /*) f_abs="$f" ;; *) f_abs="$raiz/$f" ;; esac
      rc_f=0
      (cd "$c" && PATH="$path_env" timeout "$timeout_sh" bash "$f_abs") || rc_f=$?
      [ "$rc_f" -eq 0 ] || n_falhos=$((n_falhos + 1))
      n=$((n + 1))
    done
    if [ "$n_falhos" -eq 0 ]; then
      printf 'suite VERDE: %s — %s arquivo(s) shell\n' "$rotulo" "$n"
      return 0
    fi
    printf 'suite VERMELHA: %s — %s de %s arquivo(s) shell reprovado(s)\n' "$rotulo" "$n_falhos" "$n"
    return 1
  fi

  logd="$inst/var/log/teste"; mkdir -p "$logd" 2>/dev/null || logd="${TMPDIR:-/tmp}"
  log="$logd/$(date -u +%Y%m%dT%H%M%SZ)-${rotulo%% *}-sh-$$.txt"
  tmpr="$(mktemp -d "${TMPDIR:-/tmp}/teste-sh.XXXXXX")" || morre "não criei o diretório de saída das provas shell" 3

  for f in "${alvos[@]}"; do
    case "$f" in /*) f_abs="$f" ;; *) f_abs="$raiz/$f" ;; esac
    rel="${f_abs#"$c"/}"
    rc_f=0
    (cd "$c" && PATH="$path_env" timeout "$timeout_sh" bash "$f_abs") >"$tmpr/out" 2>&1 || rc_f=$?
    n=$((n + 1))
    { printf '=== %s · exit %s ===\n' "$rel" "$rc_f"; cat "$tmpr/out" 2>/dev/null; } >> "$log" 2>/dev/null || true
    if [ "$rc_f" -ne 0 ]; then
      n_falhos=$((n_falhos + 1))
      falhos+=("$rel (exit $rc_f)")
      tail -n 15 "$tmpr/out" 2>/dev/null | sed "s|^|  reprovado: $rel: |"
    fi
  done
  rm -rf "$tmpr"

  if [ "$n_falhos" -gt 0 ]; then
    printf 'suite VERMELHA: %s — %s de %s arquivo(s) shell reprovado(s): %s\n' "$rotulo" "$n_falhos" "$n" "${falhos[*]}"
    printf 'saida inteira: %s\n' "$log"
    return 1
  fi
  printf 'suite VERDE: %s — %s arquivo(s) shell\n' "$rotulo" "$n"
  printf 'saida inteira: %s\n' "$log"
  return 0
}

ato_bench() {
  local nome="" alvo="" PRAZO="" args=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --prazo) shift; [ $# -gt 0 ] || morre "--prazo exige os segundos" 2; PRAZO="$1"; shift ;;
      *)
        if [ -z "$nome" ]; then nome="$1"
        elif [ -z "$alvo" ]; then alvo="$1"
        else args+=("$1")
        fi
        shift ;;
    esac
  done

  [ -n "$nome" ] && [ -n "$alvo" ] || ajuda_recusar_uso "${VERBO_ATUAL:-ops}" verificar --regra "teste bench exige <nome> e <script>"

  local alvo_resolver="${nome%%@*}"
  resolver_registro "$alvo_resolver"
  case "$nome" in *@*) REG_BANCADA="${nome#*@}" ;; esac

  declara_bancada
  local c="$(clone_de "$REG_FAMILIA${REG_BANCADA:+@$REG_BANCADA}")" || exit $?
  local alvo_abs="$(alvo_de "$c" "$alvo")" || exit $?

  ambiente_do_registro "$c" || exit $?
  terceiros_na_arvore "$c"
  carregar_ambiente_banco "${REG_STACK:-rag}"

  local raiz="$c"
  [ -n "$REG_SUBARVORE" ] && raiz="$c/$REG_SUBARVORE"

  export PYTHONPATH="${raiz}:${c}/rag:${c}/conversor:${PYTHONPATH:-}"

  local timeout_bench="${PRAZO:-${PF_TESTE_TIMEOUT:-600}}"
  printf '# %s · bench %s · python %s (raiz %s)\n' "$nome" "${alvo_abs#$c/}" "$CHAVE_PY" "$raiz" >&2
  (cd "$raiz" && timeout "$timeout_bench" "$CHAVE_PY" "$alvo_abs" ${args[@]+"${args[@]}"})
  return $?
}

# Despacho de atos
ajuda_atender_se_pedida "${VERBO_ATUAL:-ops}" "$@"

ato="$1"
shift

case "$ato" in
  rodar)        ato_rodar "$@" ;;
  detectar)     ato_detectar "$@" ;;
  inventario)   ato_inventario "$@" ;;
  bench|medir)  ato_bench "$@" ;;
  *)
    # teste <verbo>
    c="$(declara_bancada 2>/dev/null && clone_de "platafirma-harness" 2>/dev/null || true)"
    if [ -n "$c" ] && [ -f "$c/controle/tests/test_contrato_$ato.py" ]; then
      ato_rodar "platafirma-harness" "controle/tests/test_contrato_$ato.py"
    elif [ -n "$c" ] && [ -f "$c/testes/test_contrato_$ato.py" ]; then
      ato_rodar "platafirma-harness" "testes/test_contrato_$ato.py"
    elif [ -n "$c" ] && [ -f "$c/testes/test_$ato.sh" ]; then
      printf '# %s · stack bash · %s\n' "$ato" "bash $c/testes/test_$ato.sh" >&2
      (cd "$c" && bash "testes/test_$ato.sh")
      rc=$?
      if [ "$rc" -eq 0 ]; then printf 'suite VERDE: %s (bash)\n' "$ato"
      else printf 'suite VERMELHA: %s (bash) — exit %s\n' "$ato" "$rc"; fi
      exit "$rc"
    elif [ -n "$c" ] && [ -f "$c/testes/test_contrato_$ato.sh" ]; then
      printf '# %s · stack bash · %s\n' "$ato" "bash $c/testes/test_contrato_$ato.sh" >&2
      (cd "$c" && bash "testes/test_contrato_$ato.sh")
      rc=$?
      if [ "$rc" -eq 0 ]; then printf 'suite VERDE: %s (bash)\n' "$ato"
      else printf 'suite VERMELHA: %s (bash) — exit %s\n' "$ato" "$rc"; fi
      exit "$rc"
    else
      ajuda_recusar_ato "${VERBO_ATUAL:-ops}" "$ato"
    fi
    ;;
esac
