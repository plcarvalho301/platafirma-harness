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
import json, sys, yaml
from pathlib import Path

pasta = Path(sys.argv[1])
como_json = sys.argv[2] == "1"
indice_arq = pasta / "indice.json"

if indice_arq.is_file():
    dados = json.loads(indice_arq.read_text(encoding="utf-8"))
else:
    delegacoes = []
    for arq in sorted(pasta.glob("*.yaml")):
        doc = yaml.safe_load(arq.read_text(encoding="utf-8")) or {}
        delegacoes.append(
            {
                "slug": doc.get("delegacao", arq.stem),
                "chave": doc.get("chave", f"delegacao:{arq.stem}"),
                "rotulo": doc.get("rotulo", arq.stem),
                "estado": doc.get("estado", "declarada"),
                "ator": doc.get("ator") or {},
                "instrumento_de_delegacao": doc.get("instrumento_de_delegacao"),
                "forca_do_parecer": doc.get("forca_do_parecer"),
                "perfil": (doc.get("perfil") or {}).get("slug", ""),
                "executor": doc.get("executor"),
                "modelo": doc.get("modelo"),
                "conta_pagadora": doc.get("conta_pagadora"),
                "verbos": (doc.get("superficie") or {}).get("verbos") or [],
                "atos_catalogo": (doc.get("superficie") or {}).get("atos_catalogo") or [],
                "teto": doc.get("teto") or {},
                "arquivo": arq.name,
            }
        )
    dados = {
        "delegacoes": delegacoes,
        "perfis": [],
        "cadeirinhas": [],
        "totais": {"delegacoes": len(delegacoes), "perfis": 0, "cadeirinhas": 0},
    }

if como_json:
    print(json.dumps(dados, ensure_ascii=False))
    sys.exit(0)

def _fmt_ator(item):
    ator = item.get("ator") or {}
    if ator.get("tipo") == "cadeirinha":
        return f"cadeirinha:{ator.get('slug', '?')}"
    if ator.get("dinamico"):
        inst = item.get("instrumento_de_delegacao") or ""
        forca = item.get("forca_do_parecer") or ""
        suf = f" ({inst}/{forca})" if inst else ""
        return f"especialista:{ator.get('parametro', 'cadeira')}{suf}"
    return str(ator.get("chave") or ator.get("tipo") or "-")

def _fmt_modelo(item):
    mod = item.get("modelo")
    if not mod:
        return f"({item.get('executor') or 'motor'})"
    return f"{mod.get('slug', '?')}/{mod.get('modelo_execucao', '?')} ({mod.get('executor', '?')})"

def _fmt_conta(item):
    conta = item.get("conta_pagadora")
    if not conta:
        return "-"
    return f"{conta.get('id', '?')} ({conta.get('regime', '?')})"

def _fmt_teto(item):
    t = item.get("teto") or {}
    if "tentativas" in t and "turnos" not in t:
        return f"{t.get('tentativas', '?')}x/{t.get('chamadas', '?')}c/{t.get('tempo_maximo', '?')}s"
    return f"{t.get('turnos', '?')}t/{t.get('chamadas', '?')}c/{t.get('tempo_maximo', '?')}s"

delegacoes = dados.get("delegacoes") or []
perfis = dados.get("perfis") or []
cadeirinhas = dados.get("cadeirinhas") or []

print(f"delegacoes ({len(delegacoes)}):")
print("DELEGACAO\tATOR\tPERFIL\tMODELO\tCONTA_PAGADORA\tVERBOS\tTETO")
for item in delegacoes:
    verbos = ",".join(item.get("verbos") or []) or "(sem ferramentas)"
    print(
        "\t".join(
            [
                str(item.get("slug", "")),
                _fmt_ator(item),
                str(item.get("perfil", "")),
                _fmt_modelo(item),
                _fmt_conta(item),
                verbos,
                _fmt_teto(item),
            ]
        )
    )

if cadeirinhas:
    print(f"\ncadeirinhas ({len(cadeirinhas)}):")
    for cad in cadeirinhas:
        mod = (cad.get("modelo") or {}).get("chave") or "-"
        pfs = ",".join(cad.get("perfis") or []) or "-"
        print(f"  {cad.get('chave', '')}\tmodelo={mod}\tperfis={pfs}")

if perfis:
    print(f"\nperfis ({len(perfis)}):")
    for pf in perfis:
        estado_pf = "ativo" if pf.get("ativo", True) else "backlog"
        verbos_pf = ",".join(pf.get("verbos") or []) or "(sem ferramentas)"
        print(f"  {pf.get('chave', '')}\t{estado_pf}\tverbos={verbos_pf}")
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
