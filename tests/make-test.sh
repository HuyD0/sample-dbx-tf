#!/usr/bin/env bash
# Offline test of the Makefile and tools/changed-folders.sh, in a small pretend repo.
# stack.sh and the service's Makefile are stand-ins that only say how they were called.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)" # a few small files; the system empties its temporary folder by itself
unset WHAT TO ID SINCE ALL MAKEFLAGS MFLAGS MAKELEVEL GITHUB_ACTIONS
export GIT_CONFIG_GLOBAL=/dev/null GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.com GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.com

cd "$work"
mkdir -p tools tests docs azure ai-gateway services/ai-gateway
cp "$repo/Makefile" .
cp "$repo/tools/changed-folders.sh" tools/
# shellcheck disable=SC2016 # expanded later, by the stand-ins
{
  printf '#!/usr/bin/env bash\necho "stack $*"\n' >stack.sh
  printf 'check plan deploy rollback logs:\n\t@echo "service $@ $(TO)$(ID)$(SINCE)"\n' >services/ai-gateway/Makefile
}
chmod +x stack.sh
touch azure/versions.tf ai-gateway/versions.tf ai-gateway/models.auto.tfvars settings.json README.md docs/a.md
git init -q .
git add .
git commit -qm start

says() { # name, expected output, then the make arguments
  local name="$1" expected="$2" got; shift 2
  got="$(make --no-print-directory "$@" 2>/dev/null)" || got="${got:+$got }refused"
  got="${got% }" # the stand-ins print one when they were given nothing
  if [ "$got" != "$expected" ]; then echo "FAIL $name"; echo "  expected: $expected"; echo "  got:      $got"; exit 1; fi
  echo "ok   $name"
}

says "deploy goes to stack.sh, which asks" "stack up azure" deploy WHAT=azure
says "a slash at the end does not matter" "stack up azure" deploy WHAT=azure/
says "several folders at once" "stack up azure ai-gateway" deploy WHAT="azure ai-gateway"
says "everything only when asked for" "stack up" deploy WHAT=all
says "deploy needs a name" "refused" deploy
says "destroy needs a name" "refused" destroy
says "destroy goes to stack.sh" "stack down azure" destroy WHAT=azure
says "plan needs no name" "stack plan" plan
GITHUB_ACTIONS=true says "on GitHub it does not ask" "stack deploy azure" deploy WHAT=azure
says "a service goes to its own Makefile" "service deploy" deploy WHAT=services/ai-gateway
says "the gateway and its service are not mixed up" "stack up ai-gateway" deploy WHAT=ai-gateway
says "rollback passes the build on" "service rollback abc1234" rollback WHAT=services/ai-gateway TO=abc1234
says "infrastructure has no rollback" "refused" rollback WHAT=azure
says "a service is not destroyed" "refused" destroy WHAT=services/ai-gateway
says "a service is named on its own" "refused" deploy WHAT="azure services/ai-gateway"
says "check on one service" "service check" check WHAT=services/ai-gateway
says "an unknown folder is refused" "refused" check WHAT=nope
says "logs of the only service" "service logs gw_1" logs ID=gw_1
says "logs of a named service" "service logs 7d" logs WHAT=services/ai-gateway SINCE=7d
says "with two services, logs needs a name" "refused" logs SERVICES="services/ai-gateway services/second"
says "settings" "stack settings save" settings-save

picks() { # name, expected list, then the files to change
  local name="$1" expected="$2" file got; shift 2
  git checkout -q --detach master 2>/dev/null || git checkout -q --detach main
  for file in "$@"; do mkdir -p "$(dirname "$file")"; echo changed >>"$file"; done
  git add .
  git commit -qm "$name"
  got="$(tools/changed-folders.sh HEAD^)"
  if [ "$got" != "$expected" ]; then echo "FAIL $name"; echo "  expected: $expected"; echo "  got:      $got"; exit 1; fi
  echo "ok   $name"
}

every='["ai-gateway","azure","services/ai-gateway"]'
picks "one folder" '["azure"]' azure/main.tf
picks "the gateway without its service" '["ai-gateway"]' ai-gateway/main.tf
picks "the service without the gateway" '["services/ai-gateway"]' services/ai-gateway/service/app.py
picks "the chosen models matter to both" '["ai-gateway","services/ai-gateway"]' ai-gateway/models.auto.tfvars
picks "docs need no folder" '[]' README.md docs/a.md
picks "shared settings matter to all" "$every" settings.json
picks "the checks themselves matter to all" "$every" .github/workflows/checks.yml azure/main.tf
picks "an unknown place matters to all" "$every" somewhere/new.txt
if [ "$(tools/changed-folders.sh)" != "$every" ]; then echo "FAIL no base means every folder"; exit 1; fi
if tools/changed-folders.sh no-such-commit >/dev/null 2>&1; then echo "FAIL an unknown base was accepted"; exit 1; fi
echo "ok   no base means every folder, and an unknown one is an error"
