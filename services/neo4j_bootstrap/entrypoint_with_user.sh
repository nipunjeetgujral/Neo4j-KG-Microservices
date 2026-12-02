#!/usr/bin/env bash
set -euo pipefail

APP_USER="${KG_NEO4J_APP_USER:-canope}"
APP_PASS="${KG_NEO4J_APP_PASSWORD:-rainmaker}"

(
  for _ in $(seq 1 90); do
    if cypher-shell -u neo4j -p "${APP_PASS}" -d system "SHOW USERS;" >/dev/null 2>&1; then
      if [ "${APP_USER}" != "neo4j" ]; then
        cypher-shell -u neo4j -p "${APP_PASS}" -d system \
          "CREATE USER \`${APP_USER}\` IF NOT EXISTS SET PASSWORD '${APP_PASS}' CHANGE NOT REQUIRED;" >/dev/null 2>&1 || true
        cypher-shell -u neo4j -p "${APP_PASS}" -d system \
          "ALTER USER \`${APP_USER}\` SET PASSWORD '${APP_PASS}' CHANGE NOT REQUIRED;" >/dev/null 2>&1 || true
      fi
      exit 0
    fi
    sleep 2
  done
) &

exec tini -g -- /startup/docker-entrypoint.sh neo4j
