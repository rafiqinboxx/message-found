# Development

The source baseline is `3b30d7d` on the original `message-found-predeploy-20260915`
branch. The publishing copy starts its own history.

- `app/web.py`, `workspace_views.py`, templates and static resources implement the
  threaded HTTP server and browser workspace. SQLite migrations are in `app/migrations/`.
- `app/private_product.py` and `founder_journey.py` bind submissions to per-project
  configuration. `service.py` and `coordinator.py` run the source branches, persist
  checkpoints, join evidence and run synthesis once.
- `app/live_integration.py`, `production/` and `x_diagnostic/` hold source adapters,
  prompts and schemas. `qualification.py` and `app/synthesis.py` validate evidence.
  `app/downstream.py` contains the prompt contracts for the three writing outputs.
- `app/counted_transports.py`, `prospective_execution.py` and `accounting_shadow.py`
  handle provider requests, budgets and accounting. Use one app process per database.
- L38, the proposed conductor targeting qualified experiences, is deferred. The
  current owner product targets 500, 1,000 or 2,000 **screened conversations**.

## Live development

The offline owner launcher works without an environment file. The separate live
entry point is `artifacts/live_validation/full_product_20260913/serve.py`. It takes
the same `--database` and `--port` arguments and reads root `.env`. Use a fresh local
database under `var/live_validation/phase2c_20260908/full_product_dev/`, with a
separate bootstrap password. With explicit approval for live work, create a local
`.env` from the example and use dedicated development credentials for the OpenAI
Responses and token-count endpoints, X full-archive reads and YouTube Data API.
Submitting research or generating output in the live launcher can incur charges.
The application prices configured operations separately from unknown COUNT charges.

## Offline development and historical checks

Use the offline launcher for owner UI checks and the Stage 1 CLI for frozen
replay. Historical diagnostics and tests can refer to private research inputs
that are intentionally excluded. Saved-case skips, missing-input failures and
live acceptance are distinct from synthetic regression tests. Do not satisfy
historical checks by copying a production database. The legacy audit tools may
also require `pip install -e '.[audit]'`, Node and access to `@oai/artifact-tool`
for the spreadsheet review utility.

The original visual references can contain private evidence. Use synthetic
projects when generating fresh comparison screenshots. The visual rules and
viewport specifications remain in DESIGN_BASELINE.md.
