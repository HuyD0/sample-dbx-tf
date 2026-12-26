# Which model answers. Committed, so every change is reviewed and has a date. Nothing here is secret.
# How to change it: docs/MAINTAINING.md, "Changing a model".

models = {
  default = "claude-haiku-5-5"

  # A feature that needs another model, by the name the app asks for. The names to pick from are in
  # services/ai-gateway/service/prices.py:
  #   my-app-ask     = "claude-sonnet-5-6"
  #   my-app-capture = "openai/gpt-6-luna"
  #   my-app-plan    = "foundry/gpt-5.4-mini"
  by_feature = {
    botlane-test = "foundry/gpt-5.4-mini" # a first real answer from Foundry: BotLane's Run checks, "Sort a reminder"
  }
}
