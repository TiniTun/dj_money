#!/bin/bash
# Daily dump of the Pi database to ~/backups/dj_money. Run from the user's crontab:
#   30 3 * * * $HOME/projects/dj_money/deploy/pi/backup.sh >> $HOME/logs/dj-money-backup.log 2>&1
# Restore: docker compose -f docker-compose.pi.yml exec -T db pg_restore -U dj_money -d dj_money \
#            --clean --if-exists --no-owner < <dump>
set -euo pipefail
trap 'echo "$(date -Is) BACKUP FAILED (line $LINENO)" >&2' ERR
umask 077

cd "$(dirname "$0")/../.."
DIR=${BACKUP_DIR:-$HOME/backups/dj_money}
KEEP=30
FILE=$DIR/dj_money-$(date +%Y-%m-%d).dump
COMPOSE="docker compose -f docker-compose.pi.yml"

mkdir -p "$DIR"
# A failed or truncated dump never replaces a good one: it gets its final name only after pg_restore reads it
$COMPOSE exec -T db pg_dump -U dj_money -Fc dj_money < /dev/null > "$FILE.part"
$COMPOSE exec -T db pg_restore -f /dev/null < "$FILE.part"
mv "$FILE.part" "$FILE"

# By count, not by age: if dumps stop appearing, the old ones are not deleted
ls -1 "$DIR"/dj_money-????-??-??.dump | sort -r | tail -n +$((KEEP + 1)) | xargs -r rm --
echo "$(date -Is) backup ok: $FILE ($(stat -c %s "$FILE") bytes)"
