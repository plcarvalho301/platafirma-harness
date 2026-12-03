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
          "flag-invalida" \
          "ops escapar" \
          "--motivo" \
          "a flag --motivo exige um texto explicando o escape" \
          "informe o motivo após --motivo" \
          "ops escapar --help"
        motivo="$2"
        shift 2
        ;;
      --motivo=*)
        motivo="${1#--motivo=}"
        shift
        ;;
      --quadrupla)
        [ "$#" -ge 2 ] || ops_recusar 2 \
          "flag-invalida" \
          "ops escapar" \
          "--quadrupla" \
          "a flag --quadrupla exige a chave do veredito" \
          "informe a quádrupla após --quadrupla" \
          "ops escapar --help"
        quadrupla="$2"
        shift 2
        ;;
      --quadrupla=*)
        quadrupla="${1#--quadrupla=}"
        shift
        ;;
      --pedido)
        [ "$#" -ge 2 ] || ops_recusar 2 \
          "flag-invalida" \
          "ops escapar" \
          "--pedido" \
          "a flag --pedido exige um identificador" \
          "informe o identificador após --pedido" \
          "ops escapar --help"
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
          "$1" \
          "flags aceitas em ops escapar: --motivo, --quadrupla, --pedido, --json" \
          "remova a flag desconhecida e repita" \
          "ops escapar --help"
        ;;
      *)
        pos+=("$1")
        shift
        ;;
    esac
  done

  if [ "${#pos[@]}" -ne 3 ]; then
    ops_recusar 2 \
      "forma-invalida" \
      "ops escapar" \
      "${pos[*]:-(ausente)}" \
      "uso: ops escapar <guarda> <repositorio> <sha> --motivo \"<motivo>\" [--quadrupla <chave>] [--pedido <id>] [--json]" \
      "informe guarda, repositório e sha do commit" \
      "ops escapar --help"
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


from cliente_io.desfecho import PedidoDesfecho, emitir_falha, resolver_desfecho


def _recusar(saida: int, codigo: str, onde: str, recebido: str, regra: str, cura: str, proximo: str) -> int:
    resolvido = resolver_desfecho(
        PedidoDesfecho(
            codigo=codigo,
            verbo="ops",
            ato="escapar",
            saida_antiga=saida,
            onde=onde,
            recebido=recebido,
            regra_reserva=regra,
            cura_reserva=cura,
            proximo_reserva=proximo,
        )
    )
    return emitir_falha(resolvido)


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
