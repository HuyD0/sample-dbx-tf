# Bootstrap

The part that stays up when everything else is destroyed. Run it once, by hand:

```shell
make bootstrap      # from the top folder
```

| File | What it makes |
|---|---|
| `main.tf` | State storage, `sttfstatesharedcf01`: sign-in only (no keys), old versions kept. It also holds the copies of your settings files |
| `pipelines.tf` | An identity for the `gateway` pipeline, and exactly what it may do |
| `admins.tf` | The group `sg-platform-dev-admins`: you, and anyone in `admins` |
| `github.tf` | The GitHub environment that waits for your approval, the IDs it needs, the rules on `main`, and which actions may run |

It uses your own `az` and `gh` logins, and needs the most rights of any folder: Owner of the subscription,
Global Administrator in Entra ID, Databricks account admin, and admin of the GitHub repo. That is why no
pipeline runs it.

**How a job proves who it is.** GitHub signs a token that says "this is repo X, in environment Y". Azure and
Databricks each hold a rule that accepts exactly that sentence. GitHub gives out the token only after the
environment's own rules are met: the job comes from `main`, and you approved it.

**Check once, in the Databricks account console:** Security > Identity provider setup must have automatic identity
management on. That is how Databricks learns who is in the admins group. It can take 40 minutes to notice
a new member, so wait that long after the first `bootstrap` before the first `make deploy WHAT=all`.
If `databricks/` still fails with a permission error, run it again a few minutes later.

**If you sign in with a personal Microsoft account,** Databricks may know you under two usernames: your e-mail
and the name Entra gave you. Entra puts only the second in the group, while `az login` uses the first. In the
account console, open the group and look at its members. If your e-mail is missing, add it to
`databricks_admins` in `bootstrap/terraform.tfvars` and run `bootstrap` again.

The first run keeps its state in a local file, because the storage does not exist yet, and then
moves it to Azure. If that is interrupted, run the same command again.

## Your settings files

IDs that do not belong in a public repo are in `terraform.tfvars` files, which Git ignores. Keep a copy
in the state storage, and save again whenever you change one:

```shell
make settings-save       # copies every terraform.tfvars that exists
make settings-restore    # on a new computer; never replaces a file that is already there
```

Only you can read them; the pipeline cannot. They are for IDs, not for passwords or keys.

## Renaming the repo

GitHub puts the repo's name in its token. After a rename, change `github_repo` in
`settings.json` and run `make bootstrap`, or the pipeline cannot sign in.

## Removing it too

Only after `make destroy WHAT=all`. It deletes every state file and the saved settings, so anything still running would have
to be cleaned up by hand.

1. Delete the `prevent_destroy` block in `main.tf`.
2. Move the state back to a local file:
   ```shell
   cd bootstrap
   printf 'terraform {\n  backend "local" {}\n}\n' > backend_override.tf
   terraform init -migrate-state
   terraform destroy
   rm -f backend_override.tf terraform.tfstate*
   ```
