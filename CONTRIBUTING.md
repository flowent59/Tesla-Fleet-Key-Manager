# Contributing

Open an issue before large changes. Do not include Tesla credentials, private
keys, VINs or other account data in issues, logs, screenshots or fixtures.

Use Python 3.13, the version shipped by the app image:

```bash
python3.13 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
ruff check .
python -m compileall -q tesla_fleet_key_manager/app tests
python -m pytest -q
```

The [browser journeys](tests/e2e/) use Playwright Chromium:

```bash
pip install -r requirements-e2e.txt
python -m playwright install --with-deps chromium
TFKM_E2E_REQUIRED=1 python -m pytest -q tests/e2e
```

The
[reverse-proxy smoke tests](tests/proxy/smoke.py) run with real proxy containers
in CI. Tests use throw-away keys; they do not call Tesla or need credentials.

For Python dependency changes, edit the pinned
`tesla_fleet_key_manager/app/requirements.in` and regenerate the complete
lock file with Python 3.13:

```bash
uv pip compile tesla_fleet_key_manager/app/requirements.in \
  --python-version 3.13 --no-header --annotate \
  -o tesla_fleet_key_manager/app/requirements.txt
pip-audit -r tesla_fleet_key_manager/app/requirements.txt
```

The weekly *Home Assistant compatibility* workflow compares the app with the
current Core and Supervisor code. A failure usually means that Home Assistant
changed, not this repository. To reproduce its Core part:

```bash
pip install "$(python tests/compat/home_assistant.py requirement dev)"
python tests/compat/home_assistant.py core dev
```

See [RELEASING.md](RELEASING.md) for image publication and versioning.
