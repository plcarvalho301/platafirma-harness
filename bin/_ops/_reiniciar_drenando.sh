#!/usr/bin/env bash
# componente: componente:verbo-ops
# _reiniciar_drenando.sh <unit> — reinicia uma unit --user deixando os atos em curso terminarem.
#
# `systemctl restart` manda o sinal de parada ao grupo inteiro da unit, e o verbo que a porta estava
# rodando morre junto com ela. Aqui só o processo principal recebe o sinal: ele termina as respostas
# em curso, dentro do prazo que ele mesmo impõe, e sai. Passado o teto, o restart comum encerra o que
# sobrou, para a unit presa não ficar no ar. Roda destacado, por systemd-run (ver `restart` em
# _infra_lib.sh).
set -u

TETO_S=50

pid_principal() {
  systemctl --user show -p MainPID --value -- "$1" 2>/dev/null || true
}

main() {
  local unit="$1" antes agora n=0
  antes="$(pid_principal "$unit")"
  if [ "${antes:-0}" -gt 0 ] && systemctl --user kill --kill-whom=main --signal=SIGTERM -- "$unit"; then
    while [ "$n" -lt "$TETO_S" ]; do
      sleep 1
      n=$((n + 1))
      agora="$(pid_principal "$unit")"
      if [ -n "$agora" ] && [ "$agora" != "$antes" ]; then
        exec systemctl --user start -- "$unit"
      fi
    done
  fi
  exec systemctl --user restart -- "$unit"
}

main "$@"
