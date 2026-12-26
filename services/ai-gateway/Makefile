# The usual way in is the Makefile in the top folder: make check WHAT=services/ai-gateway, and so on.
# The commands only this service has, such as "make run", are run in this folder.
#
#   make check     the tests and the scrub
#   make run       the service on this machine
#   make image     build the container image for the server's processor type
#   make plan      what is live, and what a deploy would put there
#   make deploy    put the newest commit on GitHub's main live (asks first)
#   make rollback  go back to an earlier build (asks first)
#   make logs      what went wrong lately, or everything about one request
#   make probe     run one of the small proofs against a deployed copy (service/README.md)
#
# What the service runs on is Terraform: ../../ai-gateway-foundation and ../../ai-gateway.

SHELL := /bin/bash
.DEFAULT_GOAL := help

PYTHON ?= python3.12
VENV   := service/.venv
PY     := $(VENV)/bin/python
PORT   ?= 8080

# Image name and tag. The real registry path is the owner's; pass it in:
#   make image IMAGE=ghcr.io/<owner>/ai-gateway TAG=<commit>
IMAGE ?= ai-gateway
TAG   ?= dev

# For "make probe": https:// and the hostname from "terraform -chdir=ai-gateway output", in the top folder
GATEWAY_URL ?=
NAME        ?=
# Optional query string, for example PROBE_QUERY=audience=openai
PROBE_QUERY ?=

.PHONY: help check test scrub run image probe plan deploy rollback logs clean

help:
	@echo "make check                              tests + scrub"
	@echo "make run                                serve on http://127.0.0.1:$(PORT)"
	@echo "make image IMAGE=... TAG=...            docker build for linux/amd64 (no push)"
	@echo "make probe GATEWAY_URL=... NAME=...     POST /probe/<name>; needs PROBE_TOKEN in the environment"
	@echo "make plan                               what is live, and what a deploy would put there"
	@echo "make deploy                             put GitHub's main live; asks first (docs/DEPLOY.md)"
	@echo "make rollback TO=<commit>               go back to an earlier build; asks first"
	@echo "make logs [ID=...] [SINCE=7d] [ALL=1]   what went wrong lately, or one request (docs/LOGS.md)"

# The venv is rebuilt when either requirements file changes.
$(VENV)/.installed: service/requirements.txt tests/requirements.txt
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install --quiet --disable-pip-version-check --requirement tests/requirements.txt
	@touch $@

check: test scrub
	@echo "check: all passed"

# Offline: the tests fake the identity endpoint and the providers.
test: $(VENV)/.installed
	$(PY) -m pytest -q tests tools

scrub:
	python3 tools/scrub.py

run: $(VENV)/.installed
	$(PY) -m uvicorn service.app:app --host 127.0.0.1 --port $(PORT) --no-access-log

# The Mac's processor differs from the server's, so the platform is named.
# The build context is service/, so nothing else in the repo enters the image.
image:
	docker build --platform linux/amd64 --tag $(IMAGE):$(TAG) service

# The token is read from the environment inside the recipe and handed to curl
# on standard input, so it is never printed and never on a command line.
probe:
	@test -n "$(GATEWAY_URL)" || { echo "set GATEWAY_URL, e.g. make probe GATEWAY_URL=https://... NAME=cold"; exit 2; }
	@test -n "$(NAME)" || { echo "set NAME: cold, identity, anthropic or openai"; exit 2; }
	@test -n "$$PROBE_TOKEN" || { echo "set PROBE_TOKEN in the environment (do not put it on the make command line)"; exit 2; }
	@printf 'header = "Authorization: Bearer %s"\n' "$$PROBE_TOKEN" | \
		curl --config - --silent --show-error --fail-with-body --request POST --max-time 120 \
			--write-out '\nHTTP %{http_code} in %{time_total}s\n' \
			"$(GATEWAY_URL)/probe/$(NAME)$(if $(PROBE_QUERY),?$(PROBE_QUERY))"

# Settings come from .env.deploy, which Git ignores.
plan:
	@tools/deploy.sh plan

deploy:
	@tools/deploy.sh deploy

rollback:
	@tools/deploy.sh rollback "$(TO)"

logs:
	@python3 tools/logs.py --id "$(ID)" --since "$(SINCE)" $(if $(ALL),--all)

clean:
	rm -rf $(VENV) .pytest_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
