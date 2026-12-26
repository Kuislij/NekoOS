#!/usr/bin/env bash
# Check all tracked scripts, including shell entry points without an extension.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
git ls-files -z | (
    count=0
    while IFS= read -r -d '' path; do
        case "$path" in
            *.sh|os) ;;
            *) [[ -f "$path" && ! -L "$path" ]] || continue
               IFS= read -r -n 100 first < "$path" || :
               [[ "$first" =~ ^\#![[:space:]]*(/usr/bin/env[[:space:]]+)?(/usr)?(/bin/)?(ba)?sh([[:space:]]|$) ]] || continue ;;
        esac
        bash -n -- "$path"
        count=$((count + 1))
    done
    (( count > 0 ))
    printf 'Shell scripts parsed successfully — %d\n' "$count"
)
