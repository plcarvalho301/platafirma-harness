#!/usr/bin/env bash
# Backup do banco novo do acervo (database acervo no contêiner rag-extractor-pg):
# dump SQL comprimido, com gravação atômica por temporário oculto, verificação de rodapé e retenção.
# Uso:  bin/_acervo/backup_acervo.sh  (grava em $PLATAFIRMA_INSTANCIA/dados/backups/acervo/)
# Cron: 32 3 * * *  /opt/platafirma/current/harness/bin/_acervo/backup_acervo.sh >> /srv/platafirma/casa/var/log/cron/backup-acervo-db.log 2>&1
# ambiente: PLATAFIRMA_INSTANCIA[=/srv/platafirma/casa] · DOCKER_HOST[=unix:///run/user/<uid>/docker.sock]
set -euo pipefail

export DOCKER_HOST="${DOCKER_HOST:-unix:///run/user/$(id -u)/docker.sock}"
RETENTION_DAYS=14
PISO_BYTES=4096
OUT_DIR="${PLATAFIRMA_INSTANCIA:-/srv/platafirma/casa}/dados/backups/acervo"

falha() { echo "ERRO: $*" >&2; rm -f "${tmp:-}"; exit 1; }

mkdir -p "$OUT_DIR"
stamp=$(date +%Y%m%d-%H%M%S)
file="$OUT_DIR/acervo-tesauro-${stamp}.sql.gz"
tmp="$(mktemp "$OUT_DIR/.acervo-tesauro-${stamp}.XXXXXX")"
trap 'rm -f "$tmp"' EXIT

# Credenciais vêm do ambiente do contêiner rag-extractor-pg (mesmo padrão de rag/scripts/backup-db.sh).
if ! docker exec rag-extractor-pg sh -c 'pg_dump -U "$POSTGRES_USER" acervo' \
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

find "$OUT_DIR" -name 'acervo-tesauro-*.sql.gz' -mtime +"$RETENTION_DAYS" -delete
echo "OK  $file  ($(du -h "$file" | cut -f1))"
