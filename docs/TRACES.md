# Querying the AI traces on the Mac

Each call to a model leaves a trace in Databricks. Reading traces there starts a SQL warehouse, which costs money while it runs. A copy on the Mac costs nothing to query.

```shell
make sync                     # copy everything now
make query                    # which tables there are
make query SQL="select app, count(*), sum(usd) from calls group by app"
make query OFFLINE=1          # use the copy as it is, without looking for new rows
make sync-auto                # look once a day, and fetch only when there are new rows
make sync-auto OFF=1          # stop doing that
```

`calls` has one row for each call through the gateway: app, feature, model, outcome, tokens, cost and time. The other tables are as Databricks has them, and hold details in `attributes`: `attributes['gw.app']::varchar`. The language is [DuckDB's SQL](https://duckdb.org/docs/stable/sql/introduction).

## How it works

[`tools/traces.py`](../tools/traces.py) asks Databricks for short-lived read access to each table's files and copies them into one file, `~/Databricks traces/traces.duckdb`. It signs in as you, through `az login` and the `platform-dev` profile. No key is stored, and no warehouse or other compute is started.

- **It fetches when there is something new, not because time passed.** The copy's row counts are the watermark. A query (at most once an hour) and the daily look compare them with Databricks, and fetch only the tables that have more. If nothing is new, nothing is copied. Counting reads the files too, so it is free.
- **Why not Databricks' own "last updated" time?** It does not move when rows arrive. The gateway's log in Azure would work as a watermark for calls through the gateway, but it does not see Daily Drill's own traces or any feedback.
- **`make sync` takes everything**, which also catches a changed row that a count cannot see.
- **Offline.** Without a network or sign-in, a query uses the last copy and says so.
- **All or nothing.** If a table cannot be read, the last good copy stays.
- **After a rebuild** Databricks has fewer rows. The last copy is then kept too, as `traces.before-<date>.duckdb`.
- **Daily look.** A Mac that is asleep does it on waking. If it fails, for example because `az login` ran out, macOS shows a notification. `sync.log` in the same folder says why.
- **Private.** Daily Drill's own traces can hold what a learner typed, so only your Mac account can open the folder. Never put a copy in this repository.

## Setting it up

Once for each metastore, by its owner. Both are free.

1. Catalog, gear icon, **Metastore**, **Details**: turn on **External data access**. By itself this lets nobody in.
2. Give yourself `EXTERNAL USE SCHEMA` on `ai_gateway_traces` and `drill_traces`. Owning a schema does not include it. After a rebuild of the schemas, give it again.

## What still starts a warehouse

The trace pages in Databricks, dashboards, Genie, and SQL run through the Databricks command line. Use `make query` for questions about the past, and the trace pages for a call from today.
