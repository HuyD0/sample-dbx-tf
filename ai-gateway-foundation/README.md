# AI gateway: foundation

Who the personal AI gateway is, and its address. Built once and then left alone.

| Made here | Why it must not be rebuilt |
|---|---|
| Resource group `rg-ai-gateway-dev-eastus2` | It holds everything below, and what [`ai-gateway/`](../ai-gateway/README.md) builds |
| Managed identity `id-ai-gateway-dev-eastus2` | Anthropic and OpenAI trust its object ID, which you typed into their consoles. A new identity gets a new one |
| App registration `ai-gateway-dev-eastus2-audience` | The labs check that a token was addressed to it. It has no secret and no permissions |
| Container Apps environment `cae-ai-gateway-dev-eastus2` | Half of the gateway's address comes from it, and that address is built into the iPhone apps. It costs nothing by itself |

The gateway's logs are kept here too, for 30 days, in `log-ai-gateway-dev-eastus2`. They can be rebuilt; only old lines are lost. `make logs` reads them. A daily limit of 0.1 GB keeps them inside the 5 GB a month Azure gives free. When it is reached, Azure drops lines until the next day.

```shell
cp ai-gateway-foundation/terraform.tfvars.example ai-gateway-foundation/terraform.tfvars    # then fill it in
make deploy WHAT=ai-gateway-foundation
terraform -chdir=ai-gateway-foundation output
```

You need Owner or Contributor on the subscription, and the right to register apps in Entra ID.

Next: [the console steps](../docs/ai-gateway/CONSOLE-STEPS.md), then `ai-gateway/`.

**Destroying it.** `make destroy WHAT=all` leaves this folder alone. To remove it, name it:
`make destroy WHAT=ai-gateway-foundation`, after `ai-gateway`. Both labs then refuse the gateway
until you build it again and redo the console steps with the new values. The address changes too, so every
installed app needs a new version.
