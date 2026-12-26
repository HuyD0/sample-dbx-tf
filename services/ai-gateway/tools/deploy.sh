#!/usr/bin/env bash
# Put a build of the gateway live, or go back to an earlier one.
#
#   plan                 what is live, and what a deploy would put there
#   deploy               the newest commit on GitHub's main
#   rollback <commit>    an earlier deployed commit, or sha256:<digest>
#
# Called by make, from the top folder. The last two wait for you to type 'yes'. How it works: docs/DEPLOY.md
set -euo pipefail
cd "$(dirname "$0")/.."

SETTINGS=".env.deploy"
PATIENCE="${PATIENCE:-180}" # seconds to wait for the new build to answer

say()  { printf '\n== %s\n' "$*"; }
fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }

# The Azure CLI prints harmless Python warnings; this hides those and nothing else.
azure() { PYTHONWARNINGS=ignore az "$@" --subscription "$AZURE_SUBSCRIPTION" --only-show-errors; }
app()   { azure containerapp "$1" --resource-group "$RESOURCE_GROUP" --name "$APP_NAME" "${@:2}"; }

load_settings() {
  [ -f "$SETTINGS" ] || fail "No $SETTINGS here. Copy .env.deploy.example to $SETTINGS and fill it in."
  # shellcheck disable=SC1090 # your own settings file
  . "./$SETTINGS"
  local name
  for name in AZURE_SUBSCRIPTION RESOURCE_GROUP APP_NAME GATEWAY_IMAGE; do
    [ -n "${!name:-}" ] || fail "$name is not set in $SETTINGS."
  done
}

read_live() {
  live_image="$(app show --query 'properties.template.containers[0].image' -o tsv)" || fail "Could not read the app. Run: az login"
  host="$(app show --query properties.configuration.ingress.fqdn -o tsv)" || fail "Could not read the app's address."
  if [ -z "$live_image" ] || [ -z "$host" ]; then fail "The app has no image or no public address."; fi
}

# The registry's own answer, so a tag that moved on this Mac does not matter.
digest_of() {
  local digest
  digest="$(docker buildx imagetools inspect "$GATEWAY_IMAGE:$1" --format '{{.Manifest.Digest}}')" || return 1
  [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] && echo "$digest"
}

confirm() {
  local answer=""
  printf '\nType yes to continue: '
  read -r answer || true
  [ "$answer" = yes ] || fail "Stopped. The live gateway was not changed."
}

status_of() { curl --silent --output /dev/null --max-time 30 --write-out '%{http_code}' "$@" || true; }

# Prints the status of /healthz, then the commit it names, if any.
health() {
  curl --silent --max-time 30 --dump-header - --output /dev/null --write-out 'code %{http_code}\n' "https://$host/healthz" |
    tr -d '\r' | awk 'tolower($1) == "x-gateway-build:" { build = $2 } $1 == "code" { code = $2 } END { print code, build }' || true
}

# True once the expected build answers and the phone paths behave. $1 is the commit, or empty when
# it is not known. $2 is 'old-ok' when a build from before /healthz named its commit is fine too.
answers() {
  local want="$1" old="${2:-}" code build deadline=$((SECONDS + PATIENCE))
  while :; do
    read -r code build <<<"$(health)" || true
    if [ "$code" = 204 ]; then
      if [ -z "$want" ] || [ "$build" = "$want" ] || { [ -z "$build" ] && [ "$old" = old-ok ]; }; then
        # 200: its settings are valid. 401: a caller without a session is still turned away.
        if [ "$(status_of --request POST --header 'Content-Type: application/json' --data '{}' "https://$host/attest/challenge")" = 200 ] &&
           [ "$(status_of --request POST --header 'Content-Type: application/json' --data '{}' "https://$host/ai-gateway/anthropic/v1/messages")" = 401 ]; then
          return 0
        fi
      fi
    fi
    [ "$SECONDS" -lt "$deadline" ] || return 1
    sleep 3
  done
}

switch_to() { app update --image "$1" --output none; }

# Terraform uses the image in its settings only when it makes the app, so a rebuild would bring back an old one.
remind() {
  printf '\nSo that a rebuild uses this build too, set this in ai-gateway/terraform.tfvars,\nthen run make settings-save, both in the top folder:\n\n  image = "%s"\n' "$1"
}

plan() {
  local commit code build
  git fetch --quiet origin main || fail "Could not reach GitHub."
  commit="$(git rev-parse --short=12 origin/main)"
  read_live
  read -r code build <<<"$(health)" || true
  echo "Live:  ${build:-a build that does not name its commit}, health check ${code:-not answered}"
  echo "       $live_image"
  echo "New:   $commit  $(git log -1 --format=%s origin/main)"
  if [ "$build" = "$commit" ]; then echo "Nothing to deploy."; return; fi
  if [ -n "$build" ] && git cat-file -e "$build^{commit}" 2>/dev/null; then
    echo "Changes to the code in between:"
    git log --format='  %h %s' "$build..origin/main" -- service
  fi
}

deploy() {
  local commit image previous code was
  [ -z "$(git status --porcelain)" ] || fail "There are uncommitted changes. What goes live must be a commit."
  git fetch --quiet origin main || fail "Could not reach GitHub."
  [ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] || fail "This is not the newest commit on GitHub's main. Merge or pull first."
  commit="$(git rev-parse --short=12 HEAD)"
  read_live
  previous="$live_image"
  read -r code was <<<"$(health)" || true
  [ "$code" = 204 ] || echo "Note: the live gateway does not answer right now (${code:-no answer})."

  say "Checks"
  make check

  say "Building $commit"
  docker build --quiet --platform linux/amd64 --provenance=false --sbom=false --build-arg "BUILD=$commit" --tag "$GATEWAY_IMAGE:$commit" service
  # Catches a file or package that is missing from the image, before anything is sent anywhere.
  docker run --rm --platform linux/amd64 --network none "$GATEWAY_IMAGE:$commit" python -c 'import service.app, service.gateway'
  [ -z "$(git status --porcelain)" ] || fail "Files changed while this was running. Run it again."

  say "Ready to go live"
  echo "New:  $commit  $(git log -1 --format=%s)"
  echo "Now:  $previous"
  echo "The image is pushed to $GATEWAY_IMAGE. If the new build does not answer, the old one is put back."
  confirm

  docker push --quiet "$GATEWAY_IMAGE:$commit" >/dev/null
  image="$GATEWAY_IMAGE@$(digest_of "$commit")"
  echo "To undo this later: make rollback WHAT=services/ai-gateway TO=${previous##*@}"

  if switch_to "$image" && answers "$commit"; then
    say "Live: $commit"
    remind "$image"
    return
  fi

  say "The new build did not answer as it should. Putting the old one back."
  if switch_to "$previous" && answers "${was:-unnamed}" old-ok; then fail "Deploy failed. The old build is live again."; fi
  fail "Deploy failed, and the old build does not answer either. Try: make rollback WHAT=services/ai-gateway TO=${previous##*@}"
}

rollback() {
  local to="$1" commit="" image
  case "$to" in
    "") fail "Say which one: make rollback WHAT=services/ai-gateway TO=<commit>" ;;
    sha256:*) [[ "$to" =~ ^sha256:[0-9a-f]{64}$ ]] || fail "That is not a whole digest."; image="$GATEWAY_IMAGE@$to" ;;
    *) [[ "$to" =~ ^[0-9a-f]{7,40}$ ]] || fail "TO must be a commit or sha256:<digest>."
       commit="$to"
       image="$GATEWAY_IMAGE@$(digest_of "$commit")" || fail "No image for $commit. Use the commit exactly as deploy printed it." ;;
  esac
  read_live
  [ "$image" != "$live_image" ] || fail "That build is live already."

  say "Ready to go back"
  echo "To:   $image"
  echo "Now:  $live_image"
  confirm
  switch_to "$image" || fail "Azure refused the change."
  answers "$commit" old-ok || fail "The gateway does not answer as it should yet. Look at its logs in Azure."
  say "Live: $to"
  remind "$image"
}

case "${1:-}" in
  plan)     load_settings; plan ;;
  deploy)   load_settings; deploy ;;
  rollback) load_settings; rollback "${2:-}" ;;
  *)        sed -n '2,8s/^# \{0,1\}//p' "tools/deploy.sh"; exit 2 ;;
esac
