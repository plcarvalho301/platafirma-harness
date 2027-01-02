#!/usr/bin/env bash
# ler-arvore-da-release.sh — leitura de release ou arquivo servido em arvore-da-release (stories #4500 e #4556).

ops_ler_arvore_da_release() {
  local como_json=0
  local literal=0
  local ignore_case=0
  local -a ler_args=()
  local -a termos=()
  local -a pos=()

  while [ $# -gt 0 ]; do
    case "$1" in
      --json) como_json=1; shift ;;
      --literal|-F) literal=1; shift ;;
      --ignore-case|-i) ignore_case=1; shift ;;
      --termo)
        [ $# -ge 2 ] || ajuda_recusar_uso ops ler --recebido "$1" --regra "--termo exige valor"
        [ -n "$2" ] || ajuda_recusar_uso ops ler --recebido "$1" --regra "--termo exige valor não vazio"
        termos+=("$2")
        shift 2
        ;;
      --linhas|--offset|--max-bytes)
        [ $# -ge 2 ] || ajuda_recusar_uso ops ler --recebido "$1" --regra "$1 exige valor"
        ler_args+=("$1" "$2")
        shift 2
        ;;
      --inteiro|--numerar|-n)
        ler_args+=("$1")
        shift
        ;;
      --)
        shift
        while [ $# -gt 0 ]; do pos+=("$1"); shift; done
        ;;
      -*)
        ajuda_recusar_flag ops ler "$1"
        ;;
      *)
        pos+=("$1")
        shift
        ;;
    esac
  done

  if [ "${#pos[@]}" -eq 0 ]; then
    ajuda_recusar_uso ops ler --regra "ops ler arvore-da-release exige release:<stack>[:<sha>] ou <familia> [<caminho|prefixo>]"
  fi

  local py
  py="$(_ops_python)" || ops_recusar 3 \
    "dependencia-sem-resposta" \
    "ops ler arvore-da-release" \
    "python" \
    "leitura da árvore de release exige interpretador Python" \
    "verifique o venv do harness ou PF_OPS_PYTHON" \
    "ops ler --help"

  if [ "${#termos[@]}" -gt 0 ]; then
    local resolvido fam sha_alvo prefixo=""
    resolvido="$(ops_resolver_alvo_release "${pos[0]}")"
    fam="${resolvido%%|*}"
    sha_alvo="${resolvido#*|}"
    [ "${#pos[@]}" -lt 2 ] || prefixo="${pos[1]}"
    if [ -z "$fam" ] || [[ "$fam" == */* ]] || [[ "$fam" == *..* ]]; then
      ops_recusar 2 \
        "alvo-invalido" \
        "ops ler arvore-da-release" \
        "$fam" \
        "o alvo deve nomear família válida sem barras nem '..'" \
        "informe release:<stack>[:<sha>] ou <familia>" \
        "ops listar arvore-da-release release"
    fi
    local base_dir="$PF_RELEASE_RAIZ/$fam/${sha_alvo:-current}"
    if [ ! -d "$base_dir" ]; then
      ops_recusar 1 \
        "release-inexistente" \
        "ops ler arvore-da-release" \
        "$fam" \
        "família '$fam' sem árvore servida em $base_dir" \
        "liste as releases servidas com ops listar arvore-da-release release" \
        "ops listar arvore-da-release release"
    fi
    if [ -n "$prefixo" ]; then
      if [[ "$prefixo" == /* ]] || [[ "$prefixo" == *..* ]]; then
        ops_recusar 2 \
          "caminho-fora-da-raiz" \
          "ops ler arvore-da-release" \
          "$prefixo" \
          "prefixo na busca da release não pode ser absoluto nem conter '..'" \
          "informe um prefixo relativo dentro da árvore servida" \
          "ops listar arvore-da-release $fam"
      fi
      local alvo_pref="$base_dir/$prefixo"
      if [ -e "$alvo_pref" ] || [ -L "$alvo_pref" ]; then
        local pref_real
        pref_real="$("$py" - "$base_dir" "$alvo_pref" <<'PY'
import os, sys
raiz_real = os.path.realpath(sys.argv[1])
alvo_r = os.path.realpath(sys.argv[2])
if alvo_r != raiz_real and not alvo_r.startswith(raiz_real + os.sep):
    print("ERR:2")
else:
    print(alvo_r)
PY
)"
        if [ "$pref_real" = "ERR:2" ]; then
          ops_recusar 2 \
            "caminho-fora-da-raiz" \
            "ops ler arvore-da-release" \
            "$prefixo" \
            "prefixo escapa da raiz servida via symlink" \
            "informe um prefixo relativo dentro da árvore servida" \
            "ops listar arvore-da-release $fam"
        fi
      fi
      local res_pref
      res_pref="$(PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" "$py" - "$prefixo" "$base_dir" "$fam" <<'PY'
import sys
from pathlib import Path
from cliente_io.vedacao import alvo_reservado_seg

res = alvo_reservado_seg(sys.argv[1], raiz=Path(sys.argv[2]), repositorio=sys.argv[3])
if res is not None:
    print(f"{res.morada}|{res.chamada}|{res.alvo}")
PY
)"
      if [ -n "$res_pref" ]; then
        local r_morada r_resto r_chamada r_alvo
        r_morada="${res_pref%%|*}" ; r_resto="${res_pref#*|}" ; r_chamada="${r_resto%%|*}" ; r_alvo="${r_resto#*|}"
        local -a r_fatos=("caminho=$prefixo" "chamada=$r_chamada" "morada=$r_morada")
        [ -z "$r_alvo" ] || r_fatos+=("alvo=$r_alvo")
        ops_recusar 4 \
          "leitura-reservada-ao-seg" \
          "ops ler arvore-da-release" \
          "$prefixo" \
          "politica:0007" \
          "A leitura de $prefixo é reservada ao verbo de segurança; use '$r_chamada'." \
          "$r_chamada" \
          "${r_fatos[@]}"
      fi
      if [ "$fam" = "abertura" ] && [ ! -e "$base_dir/$prefixo" ] && [ -e "$base_dir/abertura/$prefixo" ]; then
        prefixo="abertura/$prefixo"
      fi
    fi

    local -a proc_args=(procurar --raiz "$base_dir" --repo "$fam")
    [ "$literal" -eq 1 ] && proc_args+=(--literal)
    [ "$ignore_case" -eq 1 ] && proc_args+=(--ignore-case)
    local t termo_rotulo=""
    for t in "${termos[@]}"; do
      proc_args+=("--termo=$t")
      termo_rotulo="${termo_rotulo:+$termo_rotulo | }$t"
    done
    [ -z "$prefixo" ] || proc_args+=("--prefixo=$prefixo")

    local out=""
    out="$(PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" "$py" "$AQUI/_ops/arvore_segura.py" "${proc_args[@]}" 2>/dev/null || true)"
    if [ -z "$out" ]; then
      if [ "$como_json" -eq 1 ]; then
        "$py" -c 'import json, sys; print(json.dumps({"familia": sys.argv[1], "termo": sys.argv[2], "ocorrencias": [], "total": 0, "motivo": "termo não encontrado no servido"}, ensure_ascii=False))' "$fam" "$termo_rotulo"
      else
        printf "motivo: termo '%s' não encontrado no servido %s\n" "$termo_rotulo" "$fam"
      fi
      return 0
    fi
    if [ "$como_json" -eq 1 ]; then
      "$py" -c '
import json, sys
linhas = [l for l in sys.stdin.read().splitlines() if l]
ocorr = []
for l in linhas:
    partes = l.split(":", 2)
    if len(partes) >= 3:
        ocorr.append({
            "caminho": partes[0],
            "linha": int(partes[1]) if partes[1].isdigit() else partes[1],
            "texto": partes[2],
        })
    else:
        ocorr.append({"linha_crua": l})
print(json.dumps({"familia": sys.argv[1], "termo": sys.argv[2], "ocorrencias": ocorr, "total": len(ocorr)}, ensure_ascii=False))
' "$fam" "$termo_rotulo" <<<"$out"
    else
      printf '%s\n' "$out"
    fi
    return 0
  fi

  if [ "${#pos[@]}" -eq 1 ]; then
    local resolvido fam sha_alvo
    resolvido="$(ops_resolver_alvo_release "${pos[0]}")"
    fam="${resolvido%%|*}"
    sha_alvo="${resolvido#*|}"
    if [ -z "$fam" ] || [[ "$fam" == */* ]] || [[ "$fam" == *..* ]]; then
      ops_recusar 2 \
        "alvo-invalido" \
        "ops ler arvore-da-release" \
        "$fam" \
        "o alvo deve nomear família válida sem barras nem '..'" \
        "informe release:<stack>[:<sha>] ou <familia>" \
        "ops listar arvore-da-release release"
    fi
    local raiz="$PF_RELEASE_RAIZ"
    local pontos="$PLATAFIRMA_INSTANCIA/var/release"
    local alvo_dir="$raiz/$fam/${sha_alvo:-current}"
    if [ ! -e "$alvo_dir" ]; then
      local recebido_rel="$fam"
      [ -z "$sha_alvo" ] || recebido_rel="$fam:$sha_alvo"
      ops_recusar 1 \
        "release-inexistente" \
        "ops ler arvore-da-release" \
        "$recebido_rel" \
        "a árvore de release pedida precisa existir no host" \
        "liste as releases servidas antes de ler" \
        "ops listar arvore-da-release release" \
        "alvo=$recebido_rel"
    fi
    "$py" - "$raiz" "$pontos" "$fam" "$sha_alvo" "$como_json" <<'PY'
import json, sys
from pathlib import Path

raiz = Path(sys.argv[1])
pontos = Path(sys.argv[2])
fam = sys.argv[3]
sha_alvo = sys.argv[4]
como_json = sys.argv[5] == "1"

dir_fam = raiz / fam
alvo = (dir_fam / sha_alvo) if sha_alvo else (dir_fam / "current")

real = alvo.resolve()
sha = real.name
desde = None
ponto_arq = pontos / fam
if ponto_arq.is_file():
    for ln in ponto_arq.read_text(encoding="utf-8", errors="replace").splitlines():
        if ln.startswith("no_ar_desde="):
            desde = ln.split("=", 1)[1].strip()
            break

dado = {
    "familia": fam,
    "sha": sha,
    "caminho": str(real),
    "no_ar_desde": desde,
}
if como_json:
    print(json.dumps(dado, ensure_ascii=False))
else:
    suf = f"  no ar desde {desde}" if desde else ""
    print(f"{fam:<24} {sha[:7]}{suf}")
PY
    return $?
  fi

  local resolvido fam sha_alvo caminho
  resolvido="$(ops_resolver_alvo_release "${pos[0]}")"
  fam="${resolvido%%|*}"
  sha_alvo="${resolvido#*|}"
  caminho="${pos[1]}"
  if [[ "$caminho" == /* ]] || [[ "$caminho" == *..* ]]; then
    ops_recusar 4 \
      "caminho-fora-da-raiz" \
      "ops ler arvore-da-release" \
      "$caminho" \
      "caminho relativo dentro da árvore da release não pode ser absoluto nem conter '..'" \
      "informe um caminho relativo da árvore servida" \
      "ops listar arvore-da-release $fam" \
      "caminho=$caminho"
  fi
  local res_cam
  res_cam="$(PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" "$py" - "$caminho" "$fam" <<'PY'
import sys
from cliente_io.vedacao import alvo_reservado_seg

res = alvo_reservado_seg(sys.argv[1], repositorio=sys.argv[2])
if res is not None:
    print(f"{res.morada}|{res.chamada}|{res.alvo}")
PY
)"
  if [ -n "$res_cam" ]; then
    local r_morada r_resto r_chamada r_alvo
    r_morada="${res_cam%%|*}" ; r_resto="${res_cam#*|}" ; r_chamada="${r_resto%%|*}" ; r_alvo="${r_resto#*|}"
    local -a r_fatos=("caminho=$caminho" "chamada=$r_chamada" "morada=$r_morada")
    [ -z "$r_alvo" ] || r_fatos+=("alvo=$r_alvo")
    ops_recusar 4 \
      "leitura-reservada-ao-seg" \
      "ops ler arvore-da-release" \
      "$caminho" \
      "politica:0007" \
      "A leitura de $caminho é reservada ao verbo de segurança; use '$r_chamada'." \
      "$r_chamada" \
      "${r_fatos[@]}"
  fi
  PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
    "$py" -m cliente_io.fatiar --checar-vedado "$caminho" --repositorio "$fam" || return $?
  local base_dir="$PF_RELEASE_RAIZ/$fam/${sha_alvo:-current}"
  if [ ! -d "$base_dir" ]; then
    ops_recusar 1 \
      "release-inexistente" \
      "ops ler arvore-da-release" \
      "$fam" \
      "família '$fam' sem árvore servida em $base_dir" \
      "liste as releases servidas com ops listar arvore-da-release release" \
      "ops listar arvore-da-release release" \
      "alvo=$fam"
  fi
  local alvo_arq="$base_dir/$caminho"
  local alvo_real
  alvo_real="$("$py" - "$base_dir" "$alvo_arq" <<'PY'
import os, sys
raiz_real = os.path.realpath(sys.argv[1])
alvo_r = os.path.realpath(sys.argv[2])
if alvo_r != raiz_real and not alvo_r.startswith(raiz_real + os.sep):
    print("ERR:4")
else:
    print(alvo_r)
PY
)"
  if [ "$alvo_real" = "ERR:4" ]; then
    ops_recusar 4 \
      "caminho-fora-da-raiz" \
      "ops ler arvore-da-release" \
      "$caminho" \
      "caminho escapa da raiz servida via symlink" \
      "informe um caminho relativo dentro da árvore servida" \
      "ops listar arvore-da-release $fam" \
      "caminho=$caminho"
  fi
  local res_real
  res_real="$(PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" "$py" - "$alvo_real" "$base_dir" "$fam" <<'PY'
import sys
from pathlib import Path
from cliente_io.vedacao import alvo_reservado_seg

res = alvo_reservado_seg(sys.argv[1], raiz=Path(sys.argv[2]), repositorio=sys.argv[3])
if res is not None:
    print(f"{res.morada}|{res.chamada}|{res.alvo}")
PY
)"
  if [ -n "$res_real" ]; then
    local r_morada r_resto r_chamada r_alvo
    r_morada="${res_real%%|*}" ; r_resto="${res_real#*|}" ; r_chamada="${r_resto%%|*}" ; r_alvo="${r_resto#*|}"
    local -a r_fatos=("caminho=$caminho" "chamada=$r_chamada" "morada=$r_morada")
    [ -z "$r_alvo" ] || r_fatos+=("alvo=$r_alvo")
    ops_recusar 4 \
      "leitura-reservada-ao-seg" \
      "ops ler arvore-da-release" \
      "$caminho" \
      "politica:0007" \
      "A leitura de $caminho é reservada ao verbo de segurança; use '$r_chamada'." \
      "$r_chamada" \
      "${r_fatos[@]}"
  fi
  PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
    "$py" -m cliente_io.fatiar --checar-vedado "$alvo_real" --repositorio "$fam" || return $?
  if [ ! -f "$alvo_arq" ]; then
    ops_recusar 1 \
      "arquivo-inexistente" \
      "ops ler arvore-da-release" \
      "$caminho" \
      "arquivo '$caminho' não existe na release servida de $fam" \
      "liste os arquivos da árvore com ops listar arvore-da-release $fam" \
      "ops listar arvore-da-release $fam" \
      "caminho=$caminho" \
      "familia=$fam"
  fi

  # O leitor escreve o arquivo em stdout e a falha em stderr, em JSON; `erro` guarda só a falha.
  local erro rc=0
  {
    erro="$(PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
      "$py" -m cliente_io.fatiar --rotulo "ops: erro" --erro-json --arquivo "$alvo_arq" \
      "${ler_args[@]}" 2>&1 >&3 3>&-)" || rc=$?
  } 3>&1
  if [ "$rc" -eq 2 ]; then
    local -a fatos=()
    mapfile -t fatos < <(_ops_fatos_da_faixa_recusada "$py" <<<"$erro")
    if [ "${#fatos[@]}" -gt 0 ]; then
      ops_recusar 2 \
        "faixa-invalida" \
        "ops ler arvore-da-release" \
        "${ler_args[*]}" \
        "a faixa pedida precisa caber no arquivo e seguir o formato aceito" \
        "repita com uma faixa que caiba no arquivo" \
        "ops ler --help" \
        "alvo=${pos[0]}" "caminho=$caminho" "faixa=${ler_args[*]}" "${fatos[@]}"
    fi
  fi
  [ -z "$erro" ] || printf '%s\n' "$erro" >&2
  return "$rc"
}

# Lê em stdin a falha estruturada do leitor e escreve um fato `chave=valor` por linha: o total com a unidade, quando a
# faixa passa do fim, ou o detalhe, quando ela está mal escrita. Falha de outra classe não escreve nada.
_ops_fatos_da_faixa_recusada() { # $1=interpretador Python
  "$1" -c '
import json, sys
linhas = sys.stdin.read().splitlines()
try:
    falha = json.loads(linhas[-1])
except (IndexError, ValueError):
    sys.exit(0)
if falha.get("classe_erro") not in ("faixa", "gramatica"):
    sys.exit(0)
for unidade in ("linhas", "bytes"):
    if falha.get(unidade + "_total") is not None:
        print("total=%s" % falha[unidade + "_total"])
        print("unidade=" + unidade)
        break
else:
    print("detalhe=" + " ".join(str(falha.get("detalhe") or "").split()))
'
}
