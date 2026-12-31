# terceiros.sh — artefato de terceiro pinado entra na árvore medida.
#
# Um construtor só para release e teste: `release promover` o chama sobre a árvore da rev
# antes de trocar current; `teste rodar` o chama sobre a árvore que vai medir (bancada,
# árvore do pre-push, árvore do gate). O teste acha o artefato como o código de produção
# o acha, pelo caminho relativo à árvore.
#
# Declaração nas fichas de dependência externa e ligações `depende-de` na Olaria
# (atributos `nome`, `familia`, `destino`, `pino` e `url`). Sem a Olaria acessível, sai 3
# antes de tocar a árvore ou current.
# Fonte do conteúdo: o cache <release>/terceiros/sha256/<pino> (semeável à mão em host sem
# rede); faltando, baixa da url. Conteúdo que não bate o pino é recusado. Árvore a-w (a da
# release) abre só os diretórios do caminho, põe o arquivo e fecha de novo.
# Terceiro com `membro` é um pacote tar.gz: o pino confere o pacote, e à árvore vai só o membro.
#
# Uso: . "$(dirname "$(readlink -f "$0")")/../lib/terceiros.sh"
PF_VENV_PREFIXO="${PF_VENV_PREFIXO:-release}"
_TERCEIROS_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

sha256_de() { sha256sum "$1" 2>/dev/null | cut -d' ' -f1; }

# [ -w ] retorna verdadeiro sob uid 0 mesmo sem bit de escrita; checar os bits de modo via stat (DT-696)
_dir_gravavel() { (( (8#$(stat -c '%a' "$1") & 8#222) != 0 )); }

# $1=familia $2=arvore $3=cache (dir por sha256)
# (aceita 4 args legados: $1=familia $2=arvore $3=ignorado $4=cache)
# 0 ok (ou nada declarado), 3 Olaria/dependência ausente, 4 conteúdo fora do pino, 5 não pôs
materializar_terceiros_em() {
  local familia="$1" arvore="$2" cache_dir
  if [ "$#" -ge 4 ]; then
    cache_dir="$4"
  else
    cache_dir="$3"
  fi
  local pfx="$PF_VENV_PREFIXO"
  local py_bin="/opt/platafirma/current/venv/harness/bin/python"
  [ -x "$py_bin" ] || py_bin="python3"
  local linhas nome destino pino url modo membro alvo cache tmp curl conteudo posto
  if ! linhas="$("$py_bin" "$_TERCEIROS_LIB_DIR/terceiros_olaria.py" --familia "$familia")"; then
    printf '%s: dependência ausente: não leu as fichas de terceiros na Olaria — current intacto\n' "$pfx" >&2
    return 3
  fi
  [ -n "$linhas" ] || return 0
  while IFS=$'\t' read -r nome destino pino url modo membro; do
    [ -n "$nome" ] || continue
    if ! [[ "$nome" =~ ^[A-Za-z0-9._-]+$ ]] || [[ "$destino" == /* ]] || [[ "$destino" == *..* ]] || [ -z "$destino" ] \
       || ! [[ "$pino" =~ ^[0-9a-f]{64}$ ]] || ! [[ "$modo" =~ ^(444|555)$ ]] || [[ "$membro" == -* ]] || { [ -n "$url" ] && [[ "$url" != https://* ]]; }; then
      printf '%s: erro: terceiro mal declarado nas fichas da Olaria: %s (%s)\n' "$pfx" "$nome" "$destino" >&2
      return 3
    fi
    alvo="$arvore/$destino"
    if [ -z "$membro" ] && [ -f "$alvo" ] && [ "$(sha256_de "$alvo")" = "$pino" ]; then
      printf 'terceiro:  %s já na árvore (sha256 %s)\n' "$nome" "${pino:0:12}"
      continue
    fi
    cache="$cache_dir/$pino"
    if [ ! -f "$cache" ] || [ "$(sha256_de "$cache")" != "$pino" ]; then
      curl="$(command -v curl 2>/dev/null || true)"
      if [ -z "$url" ] || [ -z "$curl" ]; then
        printf '%s: dependência ausente: terceiro %s fora do cache (%s) e sem %s para baixar — current intacto\n' \
          "$pfx" "$nome" "$cache" "$([ -z "$url" ] && echo url || echo curl)" >&2
        return 3
      fi
      mkdir -p "$cache_dir"
      tmp="$(mktemp "$cache_dir/.baixando.XXXXXX")"
      if ! "$curl" -fsSL --proto '=https' --max-time 600 -o "$tmp" "$url"; then
        rm -f "$tmp"
        printf '%s: dependência ausente: terceiro %s não baixou de %s — semeie %s e repita; current intacto\n' "$pfx" "$nome" "$url" "$cache" >&2
        return 3
      fi
      local obtido; obtido="$(sha256_de "$tmp")"
      if [ "$obtido" != "$pino" ]; then
        rm -f "$tmp"
        printf '%s: recusa: terceiro %s veio de %s com sha256 %s, pinado %s — current intacto\n' "$pfx" "$nome" "$url" "$obtido" "$pino" >&2
        return 4
      fi
      chmod 444 "$tmp"; mv -f "$tmp" "$cache"
      printf 'terceiro:  %s baixado para o cache (sha256 %s)\n' "$nome" "${pino:0:12}"
    fi
    conteudo="$cache"; posto="$pino"
    if [ -n "$membro" ]; then
      local tar_err tar_rc tentativa err_msg lista
      conteudo="$(mktemp "$cache_dir/.extraindo.XXXXXX")"
      tar_err="$(mktemp "$cache_dir/.tar-err.XXXXXX")"
      tar_rc=0
      for tentativa in 1 2; do
        : >"$conteudo"
        : >"$tar_err"
        if tar -xzOf "$cache" -- "$membro" >"$conteudo" 2>"$tar_err"; then
          tar_rc=0
          [ -s "$conteudo" ] && break
        else
          tar_rc=$?
        fi
        [ "$tentativa" -lt 2 ] || break
        # só repete quando o membro consta no pacote (falha passageira)
        if ! tar -tzf "$cache" 2>/dev/null | grep -Fxq -- "$membro"; then
          break
        fi
      done
      if [ "$tar_rc" -ne 0 ]; then
        err_msg="$(tr '\n' ' ' <"$tar_err" | sed 's/[[:space:]]\+$//')"
        rm -f "$conteudo" "$tar_err"
        if lista="$(tar -tzf "$cache" 2>/dev/null)" && ! printf '%s\n' "$lista" | grep -Fxq -- "$membro"; then
          printf '%s: recusa: o pacote do terceiro %s não tem o membro %s (tar saiu %d: %s) — current intacto; ele traz: %s\n' \
            "$pfx" "$nome" "$membro" "$tar_rc" "${err_msg:-sem saída de erro}" "$(printf '%s\n' "$lista" | sed -n '1,20p' | tr '\n' ' ')" >&2
          return 4
        fi
        printf '%s: indeterminável: tar falhou ao extrair membro %s de %s (saída %d: %s) — current intacto\n' \
          "$pfx" "$nome" "$membro" "$tar_rc" "${err_msg:-sem saída de erro}" >&2
        return 5
      fi
      rm -f "$tar_err"
      if [ ! -s "$conteudo" ]; then
        rm -f "$conteudo"
        printf '%s: indeterminável: extração do membro %s de %s saiu vazia (0 bytes) — current intacto\n' \
          "$pfx" "$nome" "$membro" >&2
        return 5
      fi
      posto="$(sha256_de "$conteudo")"
      if [ -f "$alvo" ] && [ "$(sha256_de "$alvo")" = "$posto" ]; then
        rm -f "$conteudo"
        printf 'terceiro:  %s já na árvore (membro %s, sha256 %s)\n' "$nome" "$membro" "$posto"
        continue
      fi
    fi
    local d="$arvore" parte abertos=() fechar=()
    local -a partes
    IFS='/' read -ra partes <<<"$(dirname "$destino")"
    # só fecha de novo o que estava fechado: bancada gravável continua gravável
    _dir_gravavel "$d" || { chmod u+w "$d"; fechar+=("$d"); }
    abertos+=("$d")
    for parte in "${partes[@]}"; do
      [ -n "$parte" ] && [ "$parte" != "." ] || continue
      d="$d/$parte"
      if [ -d "$d" ]; then
        _dir_gravavel "$d" || { chmod u+w "$d"; fechar+=("$d"); }
      else
        mkdir "$d"
        [ "${#fechar[@]}" -eq 0 ] || fechar+=("$d")
      fi
      abertos+=("$d")
    done
    rm -f "$alvo"
    if cp "$conteudo" "$alvo.tmp" && mv -f "$alvo.tmp" "$alvo"; then
      chmod "$modo" "$alvo"
      [ -z "$membro" ] || rm -f "$conteudo"
    else
      rm -f "$alvo.tmp"
      [ -z "$membro" ] || rm -f "$conteudo"
      for d in "${fechar[@]}"; do chmod a-w "$d" 2>/dev/null || true; done
      printf '%s: indeterminável: não consegui pôr o terceiro %s em %s\n' "$pfx" "$nome" "$alvo" >&2
      return 5
    fi
    for d in "${fechar[@]}"; do chmod a-w "$d"; done
    printf 'terceiro:  %s -> %s (%ssha256 %s)\n' "$nome" "$destino" "${membro:+membro $membro, }" "$posto"
  done <<<"$linhas"
  return 0
}
