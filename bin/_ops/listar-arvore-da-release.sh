#!/usr/bin/env bash
# listar-arvore-da-release.sh — listagem de releases servidas ou arquivos de uma família (story #4500).

ops_listar_arvore_da_release() {
  local como_json=0
  local -a pos=()

  while [ $# -gt 0 ]; do
    case "$1" in
      --json) como_json=1; shift ;;
      --) shift; while [ $# -gt 0 ]; do pos+=("$1"); shift; done ;;
      -*) ajuda_recusar_flag ops listar "$1" ;;
      *) pos+=("$1"); shift ;;
    esac
  done

  local py
  py="$(_ops_python)" || ops_recusar 3 \
    "dependencia-sem-resposta" \
    "ops listar arvore-da-release" \
    "python" \
    "listagem de arvore-da-release exige interpretador Python" \
    "verifique o venv do harness ou PF_OPS_PYTHON" \
    "ops listar --help"

  local raiz="$PF_RELEASE_RAIZ"
  local pontos="$PLATAFIRMA_INSTANCIA/var/release"
  local familias_json="${PLATAFIRMA_FAMILIAS:-${PF_PROJECOES_DIR:-$raiz/projecoes}/current/familias.json}"

  if [ "${#pos[@]}" -eq 0 ] || [ "${pos[0]}" = "release" ]; then
    PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
      "$py" - "$raiz" "$pontos" "$familias_json" "$como_json" <<'PY'
import json, sys
from pathlib import Path
from golden_da_release import ErroGoldenDaRelease, ler_linhas

raiz = Path(sys.argv[1])
pontos = Path(sys.argv[2])
familias_arq = Path(sys.argv[3])
como_json = sys.argv[4] == "1"

familias = []
if familias_arq.is_file():
    try:
        bruto = json.loads(familias_arq.read_text(encoding="utf-8"))
        if isinstance(bruto, dict):
            mapa = bruto.get("familias") if isinstance(bruto.get("familias"), dict) else bruto
            familias = sorted(k for k, v in mapa.items() if isinstance(k, str) and isinstance(v, str))
    except ValueError:
        familias = []
if not familias and raiz.is_dir():
    familias = sorted(
        p.name for p in raiz.iterdir()
        if p.is_dir() and not p.name.startswith(".") and p.name not in ("current", "venv", "terceiros", "projecoes", "release")
    )

itens = []
for fam in familias:
    cur = raiz / fam / "current"
    if not cur.exists():
        itens.append({"familia": fam, "estado": "sem current", "sha": None, "no_ar_desde": None})
        continue
    sha = cur.resolve().name
    desde = None
    ponto = pontos / fam
    if ponto.is_file():
        for ln in ponto.read_text(encoding="utf-8", errors="replace").splitlines():
            if ln.startswith("no_ar_desde="):
                desde = ln.split("=", 1)[1].strip()
                break
    itens.append({"familia": fam, "estado": "no ar", "sha": sha, "no_ar_desde": desde})

if como_json:
    try:
        stacks = ler_linhas(raiz=raiz)
    except ErroGoldenDaRelease as exc:
        sys.exit(str(exc))
    print(json.dumps({"releases": itens, "total": len(itens), "stacks": stacks}, ensure_ascii=False))
else:
    for it in itens:
        if it["sha"] is None:
            print(f"{it['familia']:<24} sem current")
        else:
            suf = f"  no ar desde {it['no_ar_desde']}" if it["no_ar_desde"] else ""
            print(f"{it['familia']:<24} {it['sha'][:7]}{suf}")
PY
    return $?
  fi

  local resolvido fam sha_alvo prefixo=""
  resolvido="$(ops_resolver_alvo_release "${pos[0]}")"
  fam="${resolvido%%|*}"
  sha_alvo="${resolvido#*|}"
  [ "${#pos[@]}" -lt 2 ] || prefixo="${pos[1]}"
  if [[ "$prefixo" == /* ]] || [[ "$prefixo" == *..* ]]; then
    ops_recusar 4 \
      "caminho-fora-da-raiz" \
      "ops listar arvore-da-release" \
      "$prefixo" \
      "prefixo na árvore da release não pode ser absoluto nem conter '..'" \
      "informe um prefixo relativo válido" \
      "ops listar arvore-da-release $fam" \
      "caminho=$prefixo"
  fi
  local base_dir="$raiz/$fam/${sha_alvo:-current}"
  if [ ! -d "$base_dir" ]; then
    ops_recusar 1 \
      "release-inexistente" \
      "ops listar arvore-da-release" \
      "$fam" \
      "família '$fam' sem árvore servida em $base_dir" \
      "liste as releases servidas com ops listar arvore-da-release release" \
      "ops listar arvore-da-release release" \
      "alvo=$fam"
  fi
  if [ -n "$prefixo" ]; then
    local reservado_info
    reservado_info="$(PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" "$py" - "$prefixo" "$base_dir" "$fam" <<'PY'
import sys
from pathlib import Path
from cliente_io.vedacao import alvo_reservado_seg

res = alvo_reservado_seg(sys.argv[1], raiz=Path(sys.argv[2]), repositorio=sys.argv[3])
if res is not None:
    print(f"{res.morada}|{res.chamada}|{res.alvo}")
PY
)"
    if [ -n "$reservado_info" ]; then
      local r_morada r_resto r_chamada r_alvo
      r_morada="${reservado_info%%|*}" ; r_resto="${reservado_info#*|}" ; r_chamada="${r_resto%%|*}" ; r_alvo="${r_resto#*|}"
      local -a r_fatos=("caminho=$prefixo" "chamada=$r_chamada" "morada=$r_morada")
      [ -z "$r_alvo" ] || r_fatos+=("alvo=$r_alvo")
      ops_recusar 4 \
        "leitura-reservada-ao-seg" \
        "ops listar arvore-da-release" \
        "$prefixo" \
        "politica:0007" \
        "A leitura de $prefixo é reservada ao verbo de segurança; use '$r_chamada'." \
        "$r_chamada" \
        "${r_fatos[@]}"
    fi
  fi
  PYTHONPATH="$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" \
    "$py" - "$base_dir" "$fam" "$prefixo" "$como_json" <<'PY'
import json, os, sys
from pathlib import Path
from cliente_io.vedacao import eh_reservado_seg, eh_segredo

base = Path(sys.argv[1]).resolve()
fam = sys.argv[2]
pref = sys.argv[3].rstrip("/")
como_json = sys.argv[4] == "1"

arqs = []
for d, subdirs, files in os.walk(base):
    subdirs[:] = sorted(s for s in subdirs if s != ".git")
    for f in sorted(files):
        completo = Path(d) / f
        rel = os.path.relpath(completo, base)
        if pref and not (rel == pref or rel.startswith(pref + "/") or rel.startswith(pref)):
            continue
        if (
            eh_segredo(rel)
            or eh_segredo(completo)
            or eh_reservado_seg(rel, raiz=base, repositorio=fam)
            or eh_reservado_seg(completo, raiz=base, repositorio=fam)
        ):
            continue
        if completo.is_symlink():
            alvo_res = completo.resolve(strict=False)
            if eh_segredo(alvo_res) or eh_reservado_seg(alvo_res, raiz=base, repositorio=fam):
                continue
        arqs.append(rel)
arqs.sort()
if como_json:
    print(json.dumps({"familia": fam, "arquivos": arqs, "total": len(arqs)}, ensure_ascii=False))
else:
    for a in arqs:
        print(a)
PY
}
