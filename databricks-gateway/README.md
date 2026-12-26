# Databricks AI gateway

What an app in the workspace calls to reach a Foundry model (Databricks Unity Gateway). The
workspace, schema and Foundry credential come from `databricks/`.

`ai_gateway.tf` makes two kinds of entry:

| Entry | Name | What it is |
|---|---|---|
| Provider service | `foundry_provider` | How to reach Foundry. Signs in with a managed identity, no key. Apps do not call it |
| Model service | `gpt_mini` | What apps call. Today it is `gpt-5.4-mini` |

After the first build, change this through a pull request. When it is merged, the `gateway` workflow
waits for your approval and then deploys it. Settings go in `gateway.auto.tfvars`, which is committed. Do not use
`terraform.tfvars` or the command line: the workflow would not see the setting and would undo it.

Removing or renaming a service deletes it, which this workflow refuses. After merging, update your copy of
`main` and run `make deploy WHAT=databricks-gateway` yourself.

To move a service to a newer model, change `model` in its line. Apps keep using the same name.
Each app may make `requests_per_minute` requests to each service, 60 unless changed.

An app sends its requests to `<workspace>/ai-gateway` and puts the full name in `model`:
`platform_dev.ai_gateway.gpt_mini`. Its own repo asks for permission to call it. For a Databricks App,
that is a `MODEL_SERVICE` resource in its bundle.

**Why no Claude here?** Databricks already hosts it as `system.ai.claude-haiku-5-5` and others, with
nothing to set up. Adding Anthropic as a provider would mean storing a key.
