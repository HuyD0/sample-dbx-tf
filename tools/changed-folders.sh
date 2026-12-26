#!/usr/bin/env bash
# Prints the folders GitHub should check, as a JSON list.
#
#   tools/changed-folders.sh          every folder
#   tools/changed-folders.sh <base>   the ones changed since <base>
#
# When in doubt it says every folder: a file outside the folders, such as settings.json, may matter to all.
set -euo pipefail
cd "$(dirname "$0")/.."
base="${1:-}"
all="$(make --silent --no-print-directory folders)"

if [ -z "$base" ]; then
  picked="$all"
else
  changed="$(git diff --name-only --no-renames "$base" HEAD)"
  picked=""
  while IFS= read -r file; do
    case "$file" in
      "" | docs/*) continue ;;
      ai-gateway/models.auto.tfvars) picked="$picked services/ai-gateway" ;; # its tests read this file
    esac
    case "$file" in
      */*) ;;
      *.md) continue ;;
    esac
    found=""
    for folder in $all; do
      case "$file" in "$folder"/*) found="$folder" ;; esac
    done
    if [ -z "$found" ]; then picked="$all"; break; fi
    picked="$picked $found"
  done <<<"$changed"
fi

list=""
for folder in $all; do
  case " $(echo "$picked" | tr '\n' ' ') " in *" $folder "*) list="$list,\"$folder\"" ;; esac
done
echo "[${list#,}]"
