#!/usr/bin/env bash
# escapar.sh — ato `ops escapar`: grava o escape do dono para (guarda, repositorio, sha) (DT #1568).

ops_ato_escapar() {
  local py
  py="$(_ops_python)" || ops_recusar 3 \
    "dependencia-sem-resposta" \
    "ops escapar" \
    "python" \
    "o ato escapar exige interpretador Python da release" \
    "verifique o venv do harness ou PF_OPS_PYTHON" \
    "ops escapar --help"

  local guarda="" repo="" sha="" motivo="" quadrupla="" pedido="" como_json=0
  local pos=()
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --motivo)
        [ "$#" -ge 2 ] || ops_recusar 2 \
          "argumento-ausente" \
          "ops escapar" \
          "--motivo" "" "" "" \
          "argumento=--motivo"
        motivo="$2"
        shift 2
        ;;
      --motivo=*)
        motivo="${1#--motivo=}"
        shift
        ;;
      --quadrupla)
        [ "$#" -ge 2 ] || ops_recusar 2 \
          "argumento-ausente" \
          "ops escapar" \
          "--quadrupla" "" "" "" \
          "argumento=--quadrupla"
        quadrupla="$2"
        shift 2
        ;;
      --quadrupla=*)
        quadrupla="${1#--quadrupla=}"
        shift
        ;;
      --pedido)
        [ "$#" -ge 2 ] || ops_recusar 2 \
          "argumento-ausente" \
          "ops escapar" \
          "--pedido" "" "" "" \
          "argumento=--pedido"
        pedido="$2"
        shift 2
        ;;
      --pedido=*)
        pedido="${1#--pedido=}"
        shift
        ;;
      --json)
        como_json=1
        shift
        ;;
      -*)
        ops_recusar 2 \
          "flag-desconhecida" \
          "ops escapar" \
          "$1" "" "" "" \
          "flag=$1" "aceitas=--motivo,--quadrupla,--pedido,--json"
        ;;
      *)
        pos+=("$1")
        shift
        ;;
    esac
  done

  if [ "${#pos[@]}" -lt 3 ]; then
    ops_recusar 2 \
      "argumento-ausente" \
      "ops escapar" \
      "${pos[*]:-(ausente)}" "" "" "" \
      "argumento=<guarda> <repositorio> <sha>"
  fi
  if [ "${#pos[@]}" -gt 3 ]; then
    ops_recusar 2 \
      "argumento-excedente" \
      "ops escapar" \
      "${pos[3]}" "" "" "" \
      "excedente=${pos[3]}" "aceitos=<guarda> <repositorio> <sha>"
  fi

  guarda="${pos[0]}"
  repo="${pos[1]}"
  sha="${pos[2]}"

  if [ -z "$motivo" ] && [ ! -t 0 ]; then
    motivo="$(cat)"
  fi

  if [ -z "${motivo//[[:space:]]/}" ]; then
    ops_recusar 2 \
      "motivo-ausente" \
      "ops escapar" \
      "$guarda $repo $sha" \
      "o escape do dono exige motivo obrigatório (--motivo ou stdin)" \
      "informe --motivo \"<motivo>\" explicando o escape" \
      "ops escapar $guarda $repo $sha --motivo \"<motivo>\""
  fi

  (
    cd "$AQUI/.."
    PF_HARNESS_DIR="${PF_HARNESS_DIR:-$AQUI/..}" \
    PYTHONPATH="$AQUI/../lib:$AQUI${PYTHONPATH:+:$PYTHONPATH}" \
      "$py" - "$guarda" "$repo" "$sha" "$motivo" "$quadrupla" "$pedido" "$como_json" <<'PY'
import json
import sys

from suite.portao import EscapeGravacaoErro, EscapeSemMotivo, gravar_escape_guarda


from cliente_io.recusa import Recusa, escrever


def _recusar(saida: int, codigo: str, onde: str, recebido: str, regra: str, cura: str, proximo: str) -> int:
    return escrever(
        Recusa(
            saida=saida,
            codigo=codigo,
            onde=onde,
            recebido=recebido,
            regra=regra,
            cura=cura,
            proximo=proximo,
        ),
        verbo="ops",
        ato="escapar",
    )


guarda, repo, sha, motivo, quadrupla, pedido, como_json_str = sys.argv[1:8]
como_json = como_json_str == "1"

try:
    ev = gravar_escape_guarda(
        guarda,
        repo,
        sha,
        motivo=motivo,
        quadrupla=quadrupla or None,
        pedido=pedido or None,
    )
except EscapeSemMotivo as exc:
    raise SystemExit(
        _recusar(
            2,
            "motivo-ausente",
            "ops escapar",
            f"{guarda} {repo} {sha}",
            str(exc),
            "informe --motivo explicando o escape",
            f'ops escapar {guarda} {repo} {sha} --motivo "<motivo>"',
        )
    )
except ValueError as exc:
    raise SystemExit(
        _recusar(
            2,
            "forma-invalida",
            "ops escapar",
            f"{guarda} {repo} {sha}",
            str(exc),
            "informe guarda, repositório e sha válidos",
            "ops escapar --help",
        )
    )
except EscapeGravacaoErro as exc:
    raise SystemExit(
        _recusar(
            3,
            "dependencia-sem-resposta",
            "ops escapar",
            f"{guarda} {repo} {sha}",
            str(exc),
            "verifique permissão de escrita em var/esteira/escapes-do-dono.jsonl",
            "ops escapar --help",
        )
    )

if como_json:
    sys.stdout.write(json.dumps(ev, ensure_ascii=False) + "\n")
else:
    sys.stdout.write(
        f"{ev['evento_id']}\n"
        f"guarda: {ev['guarda']}\n"
        f"repositorio: {ev['repositorio']}\n"
        f"sha: {ev['sha']}\n"
        f"registro: {ev['registro']}\n"
    )
PY
  )
}
