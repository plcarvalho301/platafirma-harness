#!/usr/bin/env bash
# Backup do banco do rastreador (database rastreador no contêiner rastreador-db):
# dump SQL comprimido, com gravação atômica por temporário oculto, verificação de rodapé e retenção.
# Uso:  bin/_infra/backup-rastreador.sh  (grava em $PLATAFIRMA_INSTANCIA/dados/backups/rastreador/)
# Cron: 5 4 * * *  bash /opt/platafirma/current/harness/bin/_infra/backup-rastreador.sh >> /srv/platafirma/casa/var/log/cron/backup-rastreador-db.log 2>&1
# ambiente: PLATAFIRMA_INSTANCIA[=/srv/platafirma/casa] · DOCKER_HOST[=unix:///run/user/<uid>/docker.sock]
set -euo pipefail

export DOCKER_HOST="${DOCKER_HOST:-unix:///run/user/$(id -u)/docker.sock}"
RETENTION_DAYS=14
PISO_BYTES=65536
OUT_DIR="${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}/dados/backups/rastreador"

falha() { echo "ERRO: $*" >&2; rm -f "${tmp:-}"; exit 1; }

mkdir -p "$OUT_DIR"
stamp=$(date +%Y%m%d-%H%M%S)
file="$OUT_DIR/rastreador-${stamp}.sql.gz"
tmp="$(mktemp "$OUT_DIR/.rastreador-${stamp}.XXXXXX")"
trap 'rm -f "${tmp:-}"' EXIT

# Papel dedicado de leitura preparado na story #4878 (SELECT em tabelas, visões e sequências de public).
if ! docker exec rastreador-db sh -c 'pg_dump -U leitura "${POSTGRES_DB:-rastreador}"' \
     | gzip > "$tmp"; then
  falha "pg_dump ou gzip saiu com erro"
fi

gzip -t "$tmp" || falha "gzip corrompido"
bytes=$(stat -c %s "$tmp")
[ "$bytes" -ge "$PISO_BYTES" ] || falha "dump com $bytes bytes, abaixo do piso de $PISO_BYTES"
zcat "$tmp" | tail -n 5 | grep -q '^-- PostgreSQL database dump complete' \
  || falha "dump sem o rodapé «-- PostgreSQL database dump complete»"

mv -f "$tmp" "$file"
trap - EXIT

find "$OUT_DIR" -name 'rastreador-*.sql.gz' -mtime +"$RETENTION_DAYS" -delete
echo "OK  $file  ($(du -h "$file" | cut -f1))"
