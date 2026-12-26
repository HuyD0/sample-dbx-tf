# Working in this repo

For people and for coding agents. [README.md](README.md) has the layout, and `make help` lists the commands. The gateway's code has [its own rules](services/ai-gateway/AGENTS.md) as well.

- **Do not create cost without asking.** Read [docs/COSTS.md](docs/COSTS.md) before running anything on Databricks, Azure, Google or a model. To look at AI traces, use `make query`, which is free.
- **Nothing is deployed, changed or destroyed without the owner's yes.** `make check` and `make plan` are fine. Say what a change would create and what it would cost each month, then wait.
- **New infrastructure sleeps when idle.** Containers go down to zero copies, warehouses are the smallest size and stop after 5 minutes, and logs have a daily limit. If something would cost money while nobody uses it, say so first.
- **This repo is public.** No names, e-mail addresses, IDs or keys.
- **Finish with `make check`.**
