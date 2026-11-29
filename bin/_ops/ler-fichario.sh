#!/usr/bin/env bash
# ler-fichario.sh — leitura de artefato compilado de pipeline ou ficha operacional (story #4500).

ops_ler_fichario() {
  local como_json=0
  local -a pos=()

  while [ $# -gt 0 ]; do
    case "$1" in
      --json) como_json=1; shift ;;
      --) shift; while [ $# -gt 0 ]; do pos+=("$1"); shift; done ;;
      -*) ajuda_recusar_flag ops ler "$1" ;;
      *) pos+=("$1"); shift ;;
    esac
  done

  if [ "${#pos[@]}" -eq 0 ]; then
    ajuda_recusar_uso ops ler --regra "ops ler fichario exige pipeline <slug> ou <classe>:<chave>"
  fi

  local slug=""
  if [ "${#pos[@]}" -eq 2 ] && [ "${pos[0]}" = "pipeline" ]; then
    slug="${pos[1]}"
  elif [[ "${pos[0]}" == pipeline:* ]]; then
    slug="${pos[0]#pipeline:}"
  else
    local chave="${pos[0]}"
    if [ "${#pos[@]}" -eq 2 ]; then
      chave="${pos[0]}:${pos[1]}"
    fi
    if [ -x "$AQUI/busca" ]; then
      if [ "$como_json" -eq 1 ]; then
        exec "$AQUI/busca" ler "$chave" --json
      fi
      exec "$AQUI/busca" ler "$chave"
    fi
    ops_recusar 3 \
      "dependencia-sem-resposta" \
      "ops ler fichario" \
      "$chave" \
      "leitura de ficha fora de pipeline depende do verbo busca" \
      "verifique o verbo busca na release do harness" \
      "busca ler $chave"
  fi

  if [ -z "$slug" ] || [[ "$slug" == */* ]] || [[ "$slug" == *..* ]]; then
    ops_recusar 2 \
      "argumento-invalido" \
      "ops ler fichario" \
      "$slug" \
      "slug de pipeline inválido" \
      "informe um slug em kebab-case" \
      "ops listar fichario pipeline"
  fi

  local proj_pipelines="${PF_PROJECOES_DIR:-${PF_RELEASE_RAIZ:-/opt/platafirma}/projecoes}/current/pipelines"
  local arq="$proj_pipelines/$slug.yaml"
  if [ ! -f "$arq" ] && [ -n "${PF_HARNESS_DIR:-}" ] && [ -f "$PF_HARNESS_DIR/registro/pipelines/$slug.yaml" ]; then
    arq="$PF_HARNESS_DIR/registro/pipelines/$slug.yaml"
  fi
  if [ ! -f "$arq" ]; then
    ops_recusar 1 \
      "artefato-ausente" \
      "ops ler fichario" \
      "pipeline:$slug" \
      "o artefato compilado projecoes/current/pipelines/$slug.yaml não existe" \
      "corrija a configuração e promova a release para gerar a projeção" \
      "ops listar fichario pipeline"
  fi

  if [ "$como_json" -eq 1 ]; then
    local py
    py="$(_ops_python)" || ops_recusar 3 \
      "dependencia-sem-resposta" \
      "ops ler fichario" \
      "python" \
      "formatação JSON exige interpretador Python" \
      "verifique o venv do harness" \
      "ops ler --help"
    "$py" - "$arq" <<'PY'
import json, sys, yaml
from pathlib import Path
dados = yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8"))
print(json.dumps(dados, ensure_ascii=False))
PY
  else
    cat "$arq"
  fi
}
