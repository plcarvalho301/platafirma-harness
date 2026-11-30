#!/usr/bin/env bash
# listar-fichario.sh — listagem de artefatos compilados de pipeline ou fichas operacionais (stories #4500 e #4556).

ops_listar_fichario() {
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

  local classe="${pos[0]:-pipeline}"
  if [ "$classe" = "pipeline" ]; then
    local pasta="${PF_PROJECOES_DIR:-${PF_RELEASE_RAIZ:-/opt/platafirma}/projecoes}/current/pipelines"
    if [ ! -d "$pasta" ] && [ -n "${PF_HARNESS_DIR:-}" ] && [ -d "$PF_HARNESS_DIR/registro/pipelines" ]; then
      pasta="$PF_HARNESS_DIR/registro/pipelines"
    fi
    if [ ! -d "$pasta" ]; then
      ops_recusar 3 \
        "projecao-ausente" \
        "ops listar fichario" \
        "$pasta" \
        "a projeção de pipelines em projecoes/current/pipelines precisa existir para listar pipelines" \
        "reconstrua as projeções da release antes de listar pipelines" \
        "ops promover --reconstruir"
    fi
    if [ ! -r "$pasta" ]; then
      ops_recusar 3 \
        "projecao-sem-permissao" \
        "ops listar fichario" \
        "$pasta" \
        "a projeção de pipelines em projecoes/current/pipelines precisa ser legível" \
        "verifique as permissões de projecoes/current/pipelines" \
        "ops verificar instancia release"
    fi
    local py
    py="$(_ops_python)" || ops_recusar 3 \
      "dependencia-sem-resposta" \
      "ops listar fichario" \
      "python" \
      "listagem de pipelines exige interpretador Python" \
      "verifique o venv do harness" \
      "ops listar --help"
    "$py" - "$pasta" "$como_json" <<'PY'
import json, sys
from pathlib import Path

pasta = Path(sys.argv[1])
como_json = sys.argv[2] == "1"
slugs = sorted(p.stem for p in pasta.glob("*.yaml")) if pasta.is_dir() else []
chaves = [f"pipeline:{s}" for s in slugs]
if como_json:
    print(json.dumps({"pipelines": chaves, "total": len(chaves)}, ensure_ascii=False))
else:
    for ch in chaves:
        print(ch)
PY
    return 0
  fi

  if [ -x "$AQUI/busca" ]; then
    if [ "$como_json" -eq 1 ]; then
      exec "$AQUI/busca" consultar --classe "$classe" --json
    fi
    exec "$AQUI/busca" consultar --classe "$classe"
  fi
  ops_recusar 3 \
    "dependencia-sem-resposta" \
    "ops listar fichario" \
    "$classe" \
    "listagem da classe '$classe' depende do verbo busca" \
    "verifique o verbo busca na release do harness" \
    "busca consultar --classe $classe"
}
