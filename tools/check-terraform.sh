#!/usr/bin/env bash
# Offline checks for one Terraform folder: format, validity, tests. Use: make check WHAT=<folder>
#
# Runs on a copy without your ignored settings. Terraform would read them, and the result
# would then differ between this computer and GitHub. The copy is a few small files in the
# system's temporary folder, which the system empties by itself.
set -euo pipefail
cd "$(dirname "$0")/.."
folder="$1"
[ -f "$folder/versions.tf" ] || { echo "Not a Terraform folder: $folder" >&2; exit 2; }

copy="$(mktemp -d)"
git ls-files --cached --others --exclude-standard -- "$folder" settings.json backend.json |
  while IFS= read -r file; do
    [ -f "$file" ] || continue # deleted, but not committed yet
    mkdir -p "$copy/$(dirname "$file")"
    cp "$file" "$copy/$file"
  done

# Shares the downloaded providers with the real folder, but not its link to the real state.
data="$PWD/$folder/.terraform"
mkdir -p "$data/providers" "$data/check"
[ -e "$data/check/providers" ] || ln -s ../providers "$data/check/providers"
export TF_DATA_DIR="$data/check"

echo "== $folder"
cd "$copy/$folder"
terraform fmt -check -recursive -diff
terraform init -backend=false -input=false -lockfile=readonly -no-color >"$copy/init.log" || { cat "$copy/init.log"; exit 1; }
terraform validate -no-color
terraform test -no-color
