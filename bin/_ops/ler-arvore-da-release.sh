#!/usr/bin/env bash
# ler-arvore-da-release.sh — leitura de release ou arquivo servido em arvore-da-release (story #4500).

ops_ler_arvore_da_release() {
  local como_json=0
  local -a ler_args=()
  local -a pos=()

  while [ $# -gt 0 ]; do
    case "$1" in
      --json) como_json=1; shift ;;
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
    ajuda_recusar_uso ops ler --regra "ops ler arvore-da-release exige release:<stack>[:<sha>] ou <familia> <caminho>"
  fi

  local py
  py="$(_ops_python)" || ops_recusar 3 \
    "dependencia-sem-resposta" \
    "ops ler arvore-da-release" \
    "python" \
    "leitura da árvore de release exige interpretador Python" \
    "verifique o venv do harness ou PF_OPS_PYTHON" \
    "ops ler --help"

  if [ "${#pos[@]}" -eq 1 ]; then
    local resolvido fam sha_alvo
    resolvido="$(ops_resolver_alvo_release "${pos[0]}")"
    fam="${resolvido%%|*}"
    sha_alvo="${resolvido#*|}"
    local raiz="$PF_RELEASE_RAIZ"
    local pontos="$PLATAFIRMA_INSTANCIA/var/release"
    "$py" - "$raiz" "$pontos" "$fam" "$sha_alvo" "$como_json" <<'PY'
import json, sys
from pathlib import Path

raiz = Path(sys.argv[1])
pontos = Path(sys.argv[2])
fam = sys.argv[3]
sha_alvo = sys.argv[4]
como_json = sys.argv[5] == "1"

if not fam or "/" in fam or ".." in fam:
    erro = {
        "codigo": "alvo-invalido",
        "onde": "ops ler arvore-da-release",
        "recebido": fam,
        "regra": "o alvo deve nomear família válida sem barras nem '..'",
        "cura": "informe release:<stack>[:<sha>] ou <familia>",
        "proximo": "ops listar arvore-da-release release",
    }
    print(json.dumps({"erro": erro, "erros": [erro]}, ensure_ascii=False), file=sys.stderr)
    sys.exit(2)

dir_fam = raiz / fam
alvo = (dir_fam / sha_alvo) if sha_alvo else (dir_fam / "current")

if not alvo.exists():
    erro = {
        "codigo": "release-inexistente",
        "onde": "ops ler arvore-da-release",
        "recebido": f"{fam}:{sha_alvo}" if sha_alvo else fam,
        "regra": "a árvore de release pedida precisa existir no host",
        "cura": "liste as releases servidas antes de ler",
        "proximo": "ops listar arvore-da-release release",
    }
    print(json.dumps({"erro": erro, "erros": [erro]}, ensure_ascii=False), file=sys.stderr)
    sys.exit(1)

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
      "ops listar arvore-da-release $fam"
  fi
  PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
    "$py" -m cliente_io.fatiar --checar-vedado "$caminho" || return $?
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
      "ops listar arvore-da-release $fam"
  fi
  PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
    "$py" -m cliente_io.fatiar --checar-vedado "$alvo_real" || return $?
  if [ ! -f "$alvo_arq" ]; then
    ops_recusar 1 \
      "arquivo-inexistente" \
      "ops ler arvore-da-release" \
      "$caminho" \
      "arquivo '$caminho' não existe na release servida de $fam" \
      "liste os arquivos da árvore com ops listar arvore-da-release $fam" \
      "ops listar arvore-da-release $fam"
  fi
  PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
    "$py" -m cliente_io.fatiar --rotulo "ops: erro" --arquivo "$alvo_arq" "${ler_args[@]}"
}
