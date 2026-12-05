#!/usr/bin/env bash
# listar-fichario.sh — listagem de pipelines compilados, automações, jobs ou fichas operacionais (stories #4500, #4556 e #4762).

ops_listar_fichario() {
  local como_json=0 estado=""
  local -a pos=()

  while [ $# -gt 0 ]; do
    case "$1" in
      --json) como_json=1; shift ;;
      --estado)
        [ $# -ge 2 ] || ajuda_recusar_uso ops listar --regra "--estado exige um valor (viva, caida ou planejada)"
        estado="$2"; shift 2 ;;
      --estado=*) estado="${1#--estado=}"; shift ;;
      --) shift; while [ $# -gt 0 ]; do pos+=("$1"); shift; done ;;
      -*) ajuda_recusar_flag ops listar "$1" ;;
      *) pos+=("$1"); shift ;;
    esac
  done

  local classe="${pos[0]:-pipeline}"
  if [ "$classe" = "automacao" ] || [ "$classe" = "job" ]; then
    local py
    py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops listar fichario" "python" \
      "listagem de automações exige interpretador Python" "verifique o venv do harness" "ops listar --help"
    local -a args=(listar)
    [ -n "$estado" ] && args+=(--estado "$estado")
    [ "$como_json" -eq 1 ] && args+=(--json)
    PYTHONPATH="$AQUI:$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" exec "$py" -m _ops.automacao_cli "${args[@]}"
  fi

  [ -z "$estado" ] || ajuda_recusar_uso ops listar --recebido "--estado" \
    --regra "--estado só se aplica a ops listar fichario automacao ou job"

  if [ "$classe" = "pipeline" ]; then
    local pasta="${PF_PROJECOES_DIR:-${PF_RELEASE_RAIZ:-/opt/platafirma}/projecoes}/current/pipelines"
    if [ ! -d "$pasta" ] && [ -n "${PF_HARNESS_DIR:-}" ] && [ -d "$PF_HARNESS_DIR/registro/pipelines" ]; then
      pasta="$PF_HARNESS_DIR/registro/pipelines"
    fi
    if [ ! -d "$pasta" ]; then
      ops_recusar 3 "projecao-ausente" "ops listar fichario" "$pasta" \
        "a projeção de pipelines em projecoes/current/pipelines precisa existir para listar pipelines" \
        "reconstrua as projeções da release antes de listar pipelines" "ops promover --reconstruir"
    fi
    if [ ! -r "$pasta" ]; then
      ops_recusar 3 "projecao-sem-permissao" "ops listar fichario" "$pasta" \
        "a projeção de pipelines em projecoes/current/pipelines precisa ser legível" \
        "verifique as permissões de projecoes/current/pipelines" "ops verificar instancia release"
    fi
    local py
    py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops listar fichario" "python" \
      "listagem de pipelines exige interpretador Python" "verifique o venv do harness" "ops listar --help"
    "$py" - "$pasta" "$como_json" <<'PY'
import json, sys
from pathlib import Path
pasta = Path(sys.argv[1])
slugs = sorted(p.stem for p in pasta.glob("*.yaml")) if pasta.is_dir() else []
chaves = [f"pipeline:{s}" for s in slugs]
if sys.argv[2] == "1":
    print(json.dumps({"pipelines": chaves, "total": len(chaves)}, ensure_ascii=False))
else:
    for ch in chaves:
        print(ch)
PY
    return 0
  fi

  if [ -x "$AQUI/busca" ]; then
    if [ "$como_json" -eq 1 ]; then exec "$AQUI/busca" consultar --classe "$classe" --json; fi
    exec "$AQUI/busca" consultar --classe "$classe"
  fi
  ops_recusar 3 "dependencia-sem-resposta" "ops listar fichario" "$classe" \
    "listagem da classe '$classe' depende do verbo busca" "verifique o verbo busca na release do harness" "busca consultar --classe $classe"
}
