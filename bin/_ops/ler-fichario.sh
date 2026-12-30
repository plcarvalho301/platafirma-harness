#!/usr/bin/env bash
# ler-fichario.sh — leitura de pipeline compilado, delegação compilada, rotina, job ou ficha operacional (stories #4500, #4762 e #4830).

_ops_ler_rotina_ou_busca() {
  local classe="$1" slug="$2" como_json="$3" py rc=0
  py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops ler fichario" "python" \
    "leitura de rotina exige interpretador Python" "verifique o venv do harness" "ops ler --help"
  local -a args=(ler "$slug")
  [ "$como_json" -eq 1 ] && args+=(--json)
  PYTHONPATH="$AQUI:$AQUI/../lib${PYTHONPATH:+:$PYTHONPATH}" "$py" -m _ops.rotina_cli "${args[@]}" || rc=$?
  if [ "$rc" -eq 0 ]; then return 0; fi
  if [ "$rc" -eq 1 ] && [ -x "$AQUI/busca" ]; then
    [ -n "${PF_DESFECHO_ARQUIVO:-}" ] && rm -f "$PF_DESFECHO_ARQUIVO"
    if [ "$como_json" -eq 1 ]; then exec "$AQUI/busca" ler "$classe:$slug" --json; fi
    exec "$AQUI/busca" ler "$classe:$slug"
  fi
  return "$rc"
}

_ops_ler_delegacao() {
  local slug="$1" como_json="$2"
  if [ -z "$slug" ]; then
    ops_recusar 2 "argumento-ausente" "ops ler fichario" "(ausente)" "" "" "" \
      "argumento=<slug>" "formato=kebab-case"
  fi
  if [[ ! "$slug" =~ ^[a-z0-9]+(-[a-z0-9]+)*$ ]]; then
    ops_recusar 2 "forma-invalida" "ops ler fichario" "$slug" \
      "slug de delegação inválido" "informe um slug em kebab-case" "ops listar fichario delegacao"
  fi

  local proj_del="${PF_PROJECOES_DIR:-${PF_RELEASE_RAIZ:-/opt/platafirma}/projecoes}/current/delegacoes"
  if [ ! -d "$proj_del" ]; then
    ops_recusar 3 "projecao-ausente" "ops ler fichario" "$proj_del" \
      "a projeção de delegações em projecoes/current/delegacoes precisa existir" \
      "reconstrua as projeções da release antes de ler delegações" "ops promover --reconstruir"
  fi
  if [ ! -r "$proj_del" ]; then
    ops_recusar 3 "projecao-sem-permissao" "ops ler fichario" "$proj_del" \
      "a projeção de delegações em projecoes/current/delegacoes precisa ser legível" \
      "verifique as permissões de projecoes/current/delegacoes" "ops verificar instancia release"
  fi

  local arq="$proj_del/$slug.yaml"
  if [ ! -f "$arq" ]; then
    ops_recusar 1 "delegacao-inexistente" "ops ler fichario" "delegacao:$slug" \
      "a delegação compilada projecoes/current/delegacoes/$slug.yaml não existe" \
      "liste as delegações compiladas e informe um slug existente" "ops listar fichario delegacao"
  fi

  if [ "$como_json" -eq 1 ]; then
    local py
    py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops ler fichario" "python" \
      "formatação JSON exige interpretador Python" "verifique o venv do harness" "ops ler --help"
    "$py" - "$arq" <<'PY'
import json, sys, yaml
from pathlib import Path
print(json.dumps(yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8")), ensure_ascii=False))
PY
  else
    cat "$arq"
  fi
}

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
  [ "${#pos[@]}" -gt 0 ] || ajuda_recusar_uso ops ler --regra "ops ler fichario exige pipeline|rotina|job|delegacao <slug> ou <classe>:<chave>"

  local classe="" slug=""
  if [ "${#pos[@]}" -eq 2 ]; then
    classe="${pos[0]}"; slug="${pos[1]}"
  elif [[ "${pos[0]}" == *:* ]]; then
    classe="${pos[0]%%:*}"; slug="${pos[0]#*:}"
  fi

  if [ "$classe" = "rotina" ] || [ "$classe" = "job" ]; then
    [ -n "$slug" ] || ajuda_recusar_uso ops ler --recebido "${classe}:" --regra "ops ler fichario ${classe}:<slug> exige slug não vazio"
    _ops_ler_rotina_ou_busca "$classe" "$slug" "$como_json"
    return $?
  fi

  if [ "$classe" = "delegacao" ]; then
    _ops_ler_delegacao "$slug" "$como_json"
    return $?
  fi

  if [ "$classe" != "pipeline" ]; then
    local chave="${pos[0]}"
    [ "${#pos[@]}" -eq 2 ] && chave="${pos[0]}:${pos[1]}"
    if [ -x "$AQUI/busca" ]; then
      if [ "$como_json" -eq 1 ]; then exec "$AQUI/busca" ler "$chave" --json; fi
      exec "$AQUI/busca" ler "$chave"
    fi
    ops_recusar 3 "dependencia-sem-resposta" "ops ler fichario" "$chave" \
      "leitura de ficha fora de pipeline depende do verbo busca" "verifique o verbo busca na release do harness" "busca ler $chave"
  fi

  if [ -z "$slug" ]; then
    ops_recusar 2 "argumento-ausente" "ops ler fichario" "(ausente)" "" "" "" \
      "argumento=<slug>" "formato=kebab-case"
  fi
  if [[ "$slug" == */* ]] || [[ "$slug" == *..* ]]; then
    ops_recusar 2 "forma-invalida" "ops ler fichario" "$slug" "slug de pipeline inválido" "informe um slug em kebab-case" "ops listar fichario pipeline"
  fi

  local proj_pipelines="${PF_PROJECOES_DIR:-${PF_RELEASE_RAIZ:-/opt/platafirma}/projecoes}/current/pipelines"
  local arq="$proj_pipelines/$slug.yaml"
  if [ ! -f "$arq" ] && [ -n "${PF_HARNESS_DIR:-}" ] && [ -f "$PF_HARNESS_DIR/registro/pipelines/$slug.yaml" ]; then
    arq="$PF_HARNESS_DIR/registro/pipelines/$slug.yaml"
  fi
  if [ ! -f "$arq" ]; then
    ops_recusar 1 "artefato-ausente" "ops ler fichario" "pipeline:$slug" \
      "o artefato compilado projecoes/current/pipelines/$slug.yaml não existe" \
      "corrija a configuração e promova a release para gerar a projeção" "ops listar fichario pipeline"
  fi

  if [ "$como_json" -eq 1 ]; then
    local py
    py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops ler fichario" "python" \
      "formatação JSON exige interpretador Python" "verifique o venv do harness" "ops ler --help"
    "$py" - "$arq" <<'PY'
import json, sys, yaml
from pathlib import Path
print(json.dumps(yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8")), ensure_ascii=False))
PY
  else
    cat "$arq"
  fi
}
