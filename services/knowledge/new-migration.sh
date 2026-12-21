#!/usr/bin/env bash
# Starts the next numbered migration file: ./new-migration.sh "add a column"
set -euo pipefail

cd "$(dirname "$0")"
description="${1:?usage: $0 'what changed'}"
count=$(find migrations -name '*.sql' | wc -l)
slug=$(printf '%s' "$description" | tr 'A-Z' 'a-z' | tr -cs 'a-z0-9' '_' | sed 's/^_//; s/_$//')
file=$(printf 'migrations/%04d_%s.sql' "$((count + 1))" "$slug")

printf -- '-- +goose Up\n\n-- +goose Down\n' > "$file"
echo "created $file"
