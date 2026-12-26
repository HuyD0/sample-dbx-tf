# One set of verbs for everything here. WHAT says which folder; make help lists them.
# GitHub runs these same commands. Infrastructure is handled by stack.sh, code by its own Makefile.

SHELL := /bin/bash
.DEFAULT_GOAL := help

# Found by looking, so a new folder needs no change here or in the workflows.
TERRAFORM := $(sort $(patsubst %/versions.tf,%,$(wildcard */versions.tf)))
SERVICES  := $(sort $(patsubst %/Makefile,%,$(wildcard services/*/Makefile)))

# A slash at the end, as the Tab key leaves it, does not matter.
override WHAT := $(patsubst %/,%,$(WHAT))
FOLDERS := $(filter-out all,$(WHAT))
SERVICE := $(filter $(SERVICES),$(WHAT))

# Runs the Python scripts with the versions they name. GitHub has pipx, which fetches it.
UV := $(or $(shell command -v uv),pipx run uv==0.12.24)
# The same version everywhere, so a script cannot pass here and fail on GitHub.
SHELLCHECK := koalaman/shellcheck:v0.12.0@sha256:58f379f5dc85dd049c9795f66706745f7cf9c8638f5149f4a5b87c0d42de4149

# On GitHub nobody can type yes: the approval happened there. That way also refuses to delete anything.
APPLY := $(if $(filter true,$(GITHUB_ACTIONS)),deploy,up)

.PHONY: help folders check plan deploy rollback destroy logs sync query sync-auto bootstrap settings-save settings-restore named one-kind

help:
	@echo "make check    [WHAT=folder]            offline checks; without WHAT, all of them"
	@echo "make plan     [WHAT=folder]            what a deploy would change"
	@echo "make deploy    WHAT=folder             make it live; asks first"
	@echo "make rollback  WHAT=service TO=commit  go back to an earlier build; asks first"
	@echo "make destroy   WHAT=folder             remove infrastructure; asks first"
	@echo "make logs     [ID=...] [SINCE=7d]      what went wrong in a service lately, or one request"
	@echo "make sync                              copy the AI traces from Databricks to this Mac"
	@echo "make query     [SQL='from calls']      query that copy; costs nothing (docs/TRACES.md)"
	@echo "make sync-auto [OFF=1]                 look daily and fetch only new rows, or stop"
	@echo
	@echo "make bootstrap                         once: state storage and GitHub's settings"
	@echo "make settings-save                     copy your ignored settings files to Azure"
	@echo "make settings-restore                  get back the ones missing on this computer"
	@echo
	@echo "Infrastructure: all $(TERRAFORM)"
	@echo "Services:       $(SERVICES)"

# For tools/changed-folders.sh.
folders:
	@echo $(TERRAFORM) $(SERVICES)

# --- Checks: no sign-in, and nothing is changed ---

check: $(addprefix check/,$(or $(FOLDERS),scripts $(TERRAFORM) $(SERVICES)))

.PHONY: check/scripts $(addprefix check/,$(TERRAFORM) $(SERVICES))

check/scripts:
	docker run --rm --volume "$(CURDIR):/mnt:ro" $(SHELLCHECK) $$(git ls-files --cached --others --exclude-standard '*.sh')
	tests/stack-test.sh
	tests/make-test.sh
	$(UV) run -q --script tests/traces-test.py

$(addprefix check/,$(TERRAFORM)): check/%:
	@tools/check-terraform.sh $*

$(addprefix check/,$(SERVICES)): check/%:
	@$(MAKE) -C $* check

check/%:
	@echo "Unknown folder: $*. See: make help" >&2; exit 2

# --- The rest signs in as you ---

# Deploying or destroying everything has to be asked for by name.
named:
	@test -n "$(WHAT)" || { echo "Say what: make $(MAKECMDGOALS) WHAT=<folder>, or WHAT=all for all infrastructure. See: make help" >&2; exit 2; }

one-kind:
	@test -z "$(SERVICE)" || test "$(words $(WHAT))" = 1 || { echo "Name a service on its own." >&2; exit 2; }

plan: one-kind
	@$(if $(SERVICE),$(MAKE) -C $(SERVICE) plan,./stack.sh plan $(FOLDERS))

deploy: named one-kind
	@$(if $(SERVICE),$(MAKE) -C $(SERVICE) deploy,./stack.sh $(APPLY) $(FOLDERS))

rollback: named one-kind
	@$(if $(SERVICE),$(MAKE) -C $(SERVICE) rollback TO="$(TO)",echo "Infrastructure has no rollback: undo the commit and deploy again." >&2; exit 2)

destroy: named one-kind
	@$(if $(SERVICE),echo "A service has nothing of its own to destroy. Name the infrastructure it runs on." >&2; exit 2,./stack.sh down $(FOLDERS))

# With one service there is nothing to choose.
LOGS_OF := $(or $(SERVICE),$(if $(filter 1,$(words $(SERVICES))),$(SERVICES)))
logs: one-kind
	@test -n "$(LOGS_OF)" || { echo "Say which service: make logs WHAT=<one of: $(SERVICES)>" >&2; exit 2; }
	@$(MAKE) --no-print-directory -C $(LOGS_OF) logs ID="$(ID)" SINCE="$(SINCE)" ALL="$(ALL)"

sync:
	@tools/traces.py sync

# Through the environment, so that quotes in the SQL survive.
query: export SQL := $(value SQL)
query: export OFFLINE := $(OFFLINE)
query:
	@tools/traces.py query

sync-auto:
	@tools/traces.py auto $(if $(OFF),off)

bootstrap:
	@./stack.sh bootstrap

settings-save settings-restore:
	@./stack.sh settings $(@:settings-%=%)
