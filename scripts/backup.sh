#!/bin/sh
# Back up both databases, then prove the files can be restored.
# Usage: sh scripts/backup.sh [folder]
set -eu
cd "$(dirname "$0")/.."
folder=${1:-backups}/$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$folder"

db() { docker compose exec -T postgres "$@"; }
# Exact row counts of every table, to compare the original with the copy.
counts() {
  db psql -U postgres -d "$1" -Atc "
    SELECT format('%I.%I', schemaname, tablename),
           (xpath('/row/n/text()', query_to_xml(
              format('SELECT count(*) AS n FROM %I.%I', schemaname, tablename),
              false, true, '')))[1]
    FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema') ORDER BY 1"
}

for name in askkdb_target askkdb_control; do
  check=askkdb_restore_check
  db pg_dump -U postgres -Fc "$name" >"$folder/$name.dump"
  db dropdb -U postgres --if-exists "$check"
  db createdb -U postgres "$check"
  db pg_restore -U postgres -d "$check" --exit-on-error <"$folder/$name.dump"
  counts "$name" >"$folder/$name.before"
  counts "$check" >"$folder/$name.after"
  db dropdb -U postgres "$check"
  # Rows written during the backup would differ, so run it when the system is quiet.
  if ! diff "$folder/$name.before" "$folder/$name.after"; then
    echo "FAIL  $name: the restored copy is different" >&2
    exit 1
  fi
  echo "ok    $name: $(wc -l <"$folder/$name.after" | tr -d ' ') tables restored and compared"
  rm "$folder/$name.before" "$folder/$name.after"
done
echo "Saved in $folder"
