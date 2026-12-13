#!/bin/sh
# Docker Compose for the shared development servers, from the definition and
# credentials scripts/dev_services.py keeps in its state directory.
# Usage: dev-compose.sh STATE_DIRECTORY PROJECT <compose arguments>
set -eu
state=$1 project=$2
shift 2
exec docker compose --project-directory "$state" --env-file "$state/server.env" \
	--file "$state/compose.yaml" --project-name "$project" "$@"
