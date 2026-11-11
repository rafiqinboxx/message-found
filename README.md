# Message Found

Message Found screens public conversations on X and YouTube for first-person experiences and turns recurring findings into messaging guidance. The founder workspace includes research progress, evidence and exports, Messaging Gap, Hooks and Marketing Brief.

## Install

Use macOS or Linux and Python 3.9 or newer. Run these commands from the checkout root. The application uses a source checkout for templates, migrations and configuration.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade 'pip>=23'
python -m pip install -e '.[dev]'
```

## Run offline

The current owner interface can be started with a fresh database and a provider transport that refuses outbound work. The bootstrap prompts for a new password of at least 12 characters.

```sh
db=var/live_validation/phase2c_20260908/full_product_dev/founder.sqlite3
python deploy/bootstrap-founder.py --database "$db"
python scripts/start_offline.py --database "$db"
```

Open http://127.0.0.1:8126/login and sign in as `owner@example.invalid`. This instance starts with an empty research library. Research submissions and generation cannot complete with the offline transport. Use a separate database for the legacy Stage 1 replay, which uses fictional CSVs shipped under `tests/fixtures/stage1/`:

```sh
audience-app --database var/stage1.sqlite3 init-admin --email demo@example.invalid --display-name Demo --workspace 'Message Found'
audience-app --database var/stage1.sqlite3 serve
```

Sign in at http://127.0.0.1:8080/login. The frozen replay accepts Demo Financial Services Company, Financial Freedom, India and a supported depth. The fictional data demonstrates the flow and carries no claims about actual audience evidence.

## Tests

```sh
PYTHONPATH=src:. python -m pytest -q -ra
```

Use a disposable checkout with no production data or environment credentials. See [development notes](docs/DEVELOPMENT.md) for historical regressions and live configuration.
