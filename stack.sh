#!/usr/bin/env bash
# Build or destroy everything, in the right order. The usual way in is make, which calls this:
# "make deploy" is up, "make destroy" is down. See: make help
#
#   ./stack.sh bootstrap       once: state storage, the pipeline's identity, GitHub's settings
#   ./stack.sh plan            what 'up' would change, without changing it
#   ./stack.sh up              azure, foundry, databricks, then the optional ai-gateway and gcp
#   ./stack.sh down            the same folders in reverse; bootstrap and the gateway's identity stay
#   ./stack.sh up gcp          one or more named folders only
#   ./stack.sh settings save      copy your terraform.tfvars files to the state storage
#   ./stack.sh settings restore   get back the ones missing on this computer
#
# 'up' and 'down' show Terraform's plan and wait for you to type 'yes' at every folder.
# The gateway pipeline uses 'deploy', which does not ask: the approval happens in GitHub.
# If a step fails, fix the cause and run the same command again.
set -euo pipefail
cd "$(dirname "$0")"

FOLDERS="azure foundry databricks databricks-gateway ai-gateway-foundation ai-gateway gcp"

# Built once and kept: the model providers trust the identity in it. 'down' removes it only by name.
KEPT="ai-gateway-foundation"

say()  { printf '\n== %s\n' "$*"; }
fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }
setting() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$1" "$2"; }
tf() { local folder="$1"; shift; terraform -chdir="$folder" "$@"; }

check_sign_in() {
  local want have
  command -v terraform >/dev/null || fail "Terraform is not installed."
  if [ "${ARM_USE_OIDC:-}" = true ]; then return; fi # GitHub Actions: Terraform signs in by itself
  want="$(setting settings.json subscription_id)"
  have="$(az account show --query id -o tsv 2>/dev/null)" || fail "Not signed in to Azure. Run: az login"
  [ "$have" = "$want" ] || fail "Azure CLI is on another subscription. Run: az account set -s $want"
}

# The lock file is read-only so that nothing but the providers we committed can ever run.
connect() { tf "$1" init -input=false -reconfigure -lockfile=readonly -backend-config=../backend.json >/dev/null; }

# These are optional: each is left out until its settings file exists.
wanted() { case "$1" in ai-gateway-foundation|ai-gateway|gcp) [ -f "$1/terraform.tfvars" ] ;; esac; }

bootstrap() {
  local account found out override=bootstrap/backend_override.tf try
  gh auth status >/dev/null 2>&1 || fail "Not signed in to GitHub. Run: gh auth login"
  account="$(setting backend.json storage_account_name)"

  # The first run has nowhere to keep its state yet: start with a local file, then move it.
  if [ ! -f bootstrap/terraform.tfstate ]; then
    found="$(az storage account list --query "[?name=='$account'].name" -o tsv)" || fail "Could not list storage accounts. Run: az login"
    if [ -n "$found" ]; then rm -f "$override"; else printf 'terraform {\n  backend "local" {}\n}\n' >"$override"; fi
  fi

  if [ -f "$override" ]; then
    say "bootstrap: first run"
    tf bootstrap init -input=false -reconfigure >/dev/null
    tf bootstrap apply
    rm "$override"
  elif [ ! -f bootstrap/terraform.tfstate ]; then
    say "bootstrap"
    connect bootstrap
    tf bootstrap apply
  fi

  if [ -f bootstrap/terraform.tfstate ]; then
    say "bootstrap: moving its state to Azure (a new permission can take a few minutes)"
    for try in 1 2 3 4 5 6 7 8 9 10; do
      if out="$(tf bootstrap init -input=false -migrate-state -force-copy -backend-config=../backend.json 2>&1)"; then
        mv bootstrap/terraform.tfstate bootstrap/moved-to-azure.tfstate.backup
        break
      fi
      [ "$try" -lt 10 ] || { printf '%s\n' "$out" >&2; fail "Could not move the state. It is safe in bootstrap/terraform.tfstate. If the error above is about permissions, run this again in a few minutes."; }
      sleep 30
    done
  fi

}

up() {
  local folder
  for folder in "$@"; do
    if ! wanted "$folder"; then say "$folder: skipped, no $folder/terraform.tfvars"; continue; fi
    say "$folder"
    connect "$folder"
    tf "$folder" apply
  done
}

# Folders that read what a folder recorded. They cannot be destroyed once it is gone.
built_on() {
  case "$1" in
    azure)      echo "databricks databricks-gateway ai-gateway" ;;
    foundry)    echo "databricks databricks-gateway ai-gateway" ;;
    databricks) echo "databricks-gateway ai-gateway" ;;
    ai-gateway-foundation) echo "ai-gateway" ;;
  esac
}

built() {
  local left
  connect "$1" || exit 1
  left="$(tf "$1" state list)" || exit 1
  grep -qv '^data\.' <<<"${left:-data.}"
}

# Plans one folder into a file and lists what would change. Only names and actions are shown,
# because the logs of a public repo are public. Fails if anything would be deleted or replaced,
# unless ALLOW_DELETE=yes.
preview() {
  local folder="$1" file="$2"
  tf "$folder" plan -input=false -no-color -out="$file" >/dev/null
  tf "$folder" show -json "$file" | python3 -c '
import json, os, sys
signs = {"create": "+", "update": "~", "delete": "-"}
changes = [(c["change"]["actions"], c["address"]) for c in json.load(sys.stdin).get("resource_changes", [])]
changes = [(actions, address) for actions, address in changes if actions[0] in signs]
for actions, address in changes:
    print("  " + "/".join(signs[a] for a in actions), address)
print("  no changes" if not changes else f"  {len(changes)} to change")
if any("delete" in actions for actions, _ in changes) and os.environ.get("ALLOW_DELETE") != "yes":
    sys.exit("Error: this would delete something. If that is intended, run it again with deleting allowed.")'
}

plan() {
  local folder other
  for folder in "$@"; do
    if ! wanted "$folder"; then say "$folder: skipped, no $folder/terraform.tfvars"; continue; fi
    for other in $FOLDERS; do
      case " $(built_on "$other") " in
        *" $folder "*) if ! built "$other"; then say "$folder: cannot be planned until $other is built"; continue 2; fi ;;
      esac
    done
    say "$folder"
    connect "$folder"
    ALLOW_DELETE=yes preview "$folder" "$plans/$folder"
  done
}

deploy() {
  local folder
  for folder in "$@"; do
    if ! wanted "$folder"; then say "$folder: skipped, no $folder/terraform.tfvars"; continue; fi
    say "$folder"
    connect "$folder"
    preview "$folder" "$plans/$folder"
    # Leave out IDs and outputs, for the same reason.
    tf "$folder" apply -input=false -no-color "$plans/$folder" | sed -e 's/ \[id=.*//' -e '/^Outputs:/,$d'
  done
}

down() {
  local folder reversed="" later
  for folder in "$@"; do reversed="$folder $reversed"; done
  for folder in $reversed; do
    if [ "$folder" = "$KEPT" ] && [ -z "$named" ]; then say "$folder: kept. To remove it: make destroy WHAT=$folder"; continue; fi
    say "$folder"
    # gcp/ looks the kept identity up by name, and could not even be destroyed without it.
    for later in $(built_on "$folder") $([ "$folder" != "$KEPT" ] || echo gcp); do
      if built "$later"; then fail "$later is built on $folder. Destroy it first: make destroy WHAT=$later"; fi
    done
    if ! built "$folder"; then echo "Nothing to destroy."; continue; fi
    if ! wanted "$folder"; then fail "$folder has resources, but $folder/terraform.tfvars is missing."; fi
    tf "$folder" destroy
  done
}

# The settings files Git ignores. Azure keeps the older versions of each one too.
settings() {
  local account folder file saved
  account="$(setting backend.json storage_account_name)"
  blob() { local action="$1"; shift; az storage blob "$action" --account-name "$account" --container-name settings --auth-mode login --only-show-errors "$@"; }

  # Asked first, so that a refused sign-in is not taken for "nothing saved".
  saved="$(blob list --query '[].name' -o tsv)" || fail "Could not open the settings storage. It exists after: ./stack.sh bootstrap"

  for folder in bootstrap $FOLDERS; do
    file="$folder/terraform.tfvars"
    case "$1" in
      save)
        [ -f "$file" ] || continue
        blob upload --file "$file" --name "$file" --overwrite --no-progress -o none
        echo "saved     $file" ;;
      restore)
        grep -qxF "$file" <<<"$saved" || continue
        if [ -f "$file" ]; then echo "kept      $file, already here"; continue; fi
        (umask 077; blob download --name "$file" --file "$plans/settings" --no-progress -o none)
        mv "$plans/settings" "$file"
        echo "restored  $file" ;;
    esac
  done
}

# Plans and settings can hold private values, so no copy of them stays behind.
plans="$(mktemp -d)"
trap 'rm -rf "$plans"' EXIT

command="${1:-}"
[ $# -eq 0 ] || shift

if [ "$command" = settings ]; then
  case "$*" in save|restore) ;; *) fail "Use: ./stack.sh settings save, or: ./stack.sh settings restore" ;; esac
  check_sign_in
  settings "$1"
  exit
fi

named="$*"

# Named folders are always handled in build order, whatever order they were typed in.
chosen=""
for name in "$@"; do
  case " $FOLDERS " in *" $name "*) ;; *) fail "Unknown folder: $name (choose from: $FOLDERS)" ;; esac
done
for folder in $FOLDERS; do
  if [ $# -eq 0 ]; then chosen="$chosen $folder"; continue; fi
  for name in "$@"; do if [ "$name" = "$folder" ]; then chosen="$chosen $folder"; break; fi; done
done

# shellcheck disable=SC2086 # split into folder names on purpose
case "$command" in
  bootstrap) check_sign_in; bootstrap ;;
  plan)      check_sign_in; plan $chosen ;;
  up)        check_sign_in; up $chosen ;;
  deploy)    check_sign_in; deploy $chosen ;;
  down)      check_sign_in; down $chosen ;;
  *)         sed -n '2,16s/^# \{0,1\}//p' stack.sh; exit 2 ;;
esac
