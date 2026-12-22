#!/usr/bin/env bash
# listar-fichario.sh — listagem de pipelines compilados, delegações, automações, jobs ou fichas operacionais (stories #4500, #4556, #4762 e #4830).

_ops_listar_delegacoes() {
  local como_json="$1"
  local pasta="${PF_PROJECOES_DIR:-${PF_RELEASE_RAIZ:-/opt/platafirma}/projecoes}/current/delegacoes"
  if [ ! -d "$pasta" ]; then
    ops_recusar 3 "projecao-ausente" "ops listar fichario" "$pasta" \
      "a projeção de delegações em projecoes/current/delegacoes precisa existir para listar delegações" \
      "reconstrua as projeções da release antes de listar delegações" "ops promover --reconstruir"
  fi
  if [ ! -r "$pasta" ]; then
    ops_recusar 3 "projecao-sem-permissao" "ops listar fichario" "$pasta" \
      "a projeção de delegações em projecoes/current/delegacoes precisa ser legível" \
      "verifique as permissões de projecoes/current/delegacoes" "ops verificar instancia release"
  fi
  local py
  py="$(_ops_python)" || ops_recusar 3 "dependencia-sem-resposta" "ops listar fichario" "python" \
    "listagem de delegações exige interpretador Python" "verifique o venv do harness" "ops listar --help"
  "$py" - "$pasta" "$como_json" <<'PY'
import json, sys
from pathlib import Path

pasta = Path(sys.argv[1])
como_json = sys.argv[2] == "1"
indice_arq = pasta / "indice.json"

dados = json.loads(indice_arq.read_text(encoding="utf-8"))

if como_json:
    print(json.dumps(dados, ensure_ascii=False))
    sys.exit(0)

SENIORIDADES = {"junior": "júnior", "pleno": "pleno"}


def _fmt_modelos(item):
    return ", ".join(m["slug"] + (" (padrão)" if m.get("padrao") else "") for m in item["modelos"])


def _fmt_parametros(item):
    return ", ".join(item.get("parametros_obrigatorios") or ["tarefa"])


def _fmt_alcance(superficie):
    return ", ".join(superficie["verbos"]) or "nenhum verbo"


def _fmt_grava(superficie):
    return "sim" if {"escrever", "apagar"} & set(superficie["atos_catalogo"]) else "não"


def _fmt_teto(teto):
    return f"{teto['turnos']} turnos, {teto['chamadas']} chamadas, {teto['tempo_maximo']} s"


delegacoes = dados["delegacoes"]
prontas = [d for d in delegacoes if d["forma"] == "cadeirinha"]

print(f"cadeirinhas ({len(prontas)}):")
print("CADEIRINHA\tFORMA\tPAPEL\tSENIORIDADE\tPARAMETROS\tMODELOS\tALCANCE\tGRAVA\tFRASE")
for item in prontas:
    senioridade = SENIORIDADES.get(item["senioridade"], item["senioridade"])
    colunas = [item["slug"], "pronta", item["papel"], senioridade, _fmt_parametros(item), _fmt_modelos(item)]
    print("\t".join([*colunas, _fmt_alcance(item), _fmt_grava(item), item["frase"]]))

print("\nfeita na hora, sem chave, com papel, senioridade e instrucao (alvo quando grava), até estes máximos:")
print("PAPEL\tSENIORIDADE\tMODELOS\tALCANCE\tGRAVA\tTETO\tRESUMO")
for par in dados["maximos"]:
    alcance, grava = _fmt_alcance(par["superficie"]), _fmt_grava(par["superficie"])
    colunas = [par["papel"], SENIORIDADES.get(par["senioridade"], par["senioridade"])]
    modelos = _fmt_modelos({"modelos": par["modelos_aceitos"]})
    print("\t".join([*colunas, modelos, alcance, grava, _fmt_teto(par["teto"]), par["resumo"]]))

for item in delegacoes:
    if item["forma"] == "cadeira":
        print("\ncadeira delegada:")
        print("CADEIRA\tPARAMETROS\tMODELOS\tFRASE")
        frase = "A cadeira inteira, com ofício e persona, no alcance de quem chamou; chame para parecer."
        print("\t".join([item["slug"], _fmt_parametros(item), _fmt_modelos(item), frase]))
PY
  return 0
}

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
    if [ -n "$estado" ]; then
      case "$estado" in
        viva|caida|caída|planejada) ;;
        *)
          ops_recusar 2 "valor-fora-da-lista" "ops listar fichario" "$estado" \
            "" "" "" \
            "campo=--estado" "valor=$estado" "validos=viva,caida,planejada"
          ;;
      esac
    fi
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

  if [ "$classe" = "delegacao" ]; then
    _ops_listar_delegacoes "$como_json"
    return $?
  fi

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
