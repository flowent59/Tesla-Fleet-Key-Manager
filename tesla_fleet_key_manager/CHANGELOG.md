# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.9.0] - not released yet

Texts that anyone can follow.

### Changed
- **Info** and **Documentation** tabs, and the repository's README: rewritten in French,
  shorter, with what the app is for, why and how to set it up. The technical reference
  moved to `docs/reference.md` (English).
- **Configuration** tab: plainer labels.
- **Log** tab: in French unless the `language` option is `en`, shorter, and it says where
  the key and the domain stand at start. Technical lines only appear at level `debug`.

## [0.8.0] - not released yet

A much shorter dashboard.

### Changed
- The page has three parts: **Status** (always visible), **Setup** (six folded steps
  instead of nine steps and eight cards, folded once everything is done) and
  **Advanced** (all folded). The two test buttons are now one, **Check now**.
- Long explanations moved to the documentation, linked at the bottom of the page.

### Added
- **Steps to tick:** the setup steps that the app cannot check (Tesla Developer
  application, pairing...) can be ticked. The documentation links to the app's page to
  follow them.
- **DNS server of the check** (*Advanced*): ask a server of your choice instead of Home
  Assistant's.

### Removed
- Summary card, *About* card, QR code of the key URL (and `GET /api/qr`), command-line
  tab of the proxy guide, and the "not verified" texts about Tesla's registration.

## [0.7.0] - not released yet

Reliability, after the first successful real installation.

### Fixed
- **False outage with split DNS:** when the local DNS gives the private address of the
  proxy, the check always failed. It now looks the domain up with a public DNS
  (`1.1.1.1`, else `8.8.8.8`) and checks the public address, like Tesla. Without NAT
  loopback the result is "cannot be checked from your network", which is neither an
  outage nor a notification.
- **The Mosquitto app was never found by itself:** in the image, the app did not receive
  the token needed to ask the Supervisor for the broker. The log now shows
  `Supervisor API  : available` at start.
- The check tries another address when the first one does not answer, for example an
  IPv6 address that is announced but not routed.
- A full or read-only disk, or an unreadable standalone key file, no longer prevents Home
  Assistant's key from being published nor the dashboard from opening.
- A wait for the key store no longer blocks the health check of the public server.
- **Test public URL** could show nothing when the key appeared during the test.
- The certificate step could show `{expires}` instead of a date.

### Changed
- **A crashed server is started again by the app itself**, without the *Watchdog* and
  without stopping the other one. After 3 restarts within 10 minutes the app stops with
  an error, as before.

### Added
- Help for Tesla's `redirect_uri is not registered` error, in the dashboard and the guide.
- Setup guide: summary with the expected result of each step, meaning of each answer of
  the public URL, split DNS, day-to-day operation, screenshots. The *Documentation* tab
  starts with a quick start, and its links work inside Home Assistant.

## [0.6.1] - not released yet

### Fixed
- **The app crashed at startup** (`Segmentation fault` in the log, state *error*) when
  its AppArmor profile was active, so the reverse proxy answered `502`. The profile now
  lets the app load its own programs and run its health check. The CI also starts the image under this profile.

### Changed
- When there is no key yet, the dashboard says that Home Assistant creates it, how, and
  links to the Tesla Fleet integration. The setup guide starts with the same steps.
- Setup guide: check that the app answers on port 8099 before configuring the proxy,
  shorter NPMplus steps, and a step-by-step check for error 502.

## [0.6.0] - not released yet

Setup help. Not validated on a real installation yet: see
[TESTS_MANUELS.md](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/TESTS_MANUELS.md).

### Added
- **Proxy examples filled in** with your saved domain and the IP address of Home
  Assistant (guessed when the dashboard is opened through it), with a copy button.
- **Help with Home Assistant's error messages:** pick the message shown by the Tesla
  Fleet integration to get what to check, combined with the last test result.
- **Anonymous report** to paste in a GitHub issue: versions, states and codes, without
  any key, fingerprint, token, VIN, domain or address.
- The diagnostic warns when the proxy forwards the whole port 8099 instead of the
  Tesla path only.
- *Add app repository* button in the README.
- The weekly compatibility workflow checks that these error messages still exist in
  Home Assistant, and that no new one is missing.

## [0.5.0] - never published

Home Assistant entities. Not validated on a real installation yet: see
[TESTS_MANUELS.md](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/TESTS_MANUELS.md).

### Added
- **Home Assistant entities over MQTT**, off by default (`mqtt_enabled` option):
  key published, certificate expiring soon, certificate expiry, key fingerprint,
  last check, and a *Check now* button, grouped in one device.
- The Mosquitto app is found by itself through the Supervisor (`mqtt:want`); the
  `mqtt_host`, `mqtt_port`, `mqtt_username`, `mqtt_password` and `mqtt_tls`
  options are for any other broker.
- Automation blueprint, in English and French: outage, recovery, certificate about
  to expire, new key, app stopped.
- The *Monitoring* card shows the state of the MQTT connection.
- Turning the option off removes the device from Home Assistant.
- The weekly compatibility workflow runs the entities, the button and the blueprint
  in a real Home Assistant Core, stable and development.

### Security
- No private key, token or domain is sent over MQTT, and the only command accepted
  runs a check.
- The public server (port 8099) no longer receives the Supervisor token.

## [0.4.0] - never published

Automatic monitoring. Not validated on a real installation yet: see
[TESTS_MANUELS.md](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/TESTS_MANUELS.md).

### Added
- **Monitoring:** the app runs the publication check by itself, every 6 hours by
  default (`monitoring_interval` option, 0 = off). A new *Monitoring* card shows
  the current state and since when, the days left on the HTTPS certificate and
  the next check, with a *Check now* button.
- History of the last 50 changes: outage and its cause, recovery, new key, new
  domain, certificate about to expire or renewed.
- One failure is confirmed by a second check 10 minutes later before an outage is
  reported; checks then run every hour until the recovery. A new key or domain is
  noticed within a minute and checked at once.
- The last check, automatic or not, is shown again when the dashboard is opened,
  with its date.

The monitoring only observes: it never changes a key or its publication, and it
does not prove that Tesla can reach the URL. Its state is kept in
`monitoring.json`, next to `preferences.json`, without key material.

## [0.3.0] - never published

Compatibility with current Home Assistant versions. Not validated on a real
installation yet, like 0.2.0: see
[TESTS_MANUELS.md](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/TESTS_MANUELS.md).

### Changed
- **Breaking:** Supervisor 2026.07.1 or later is required. The app's folder is
  declared as `app_config`, which replaces the deprecated `addon_config`. The
  Supervisor mounts the same folder: keys and preferences do not move. On the
  host it is now `/app_configs/` (renamed by the Supervisor itself).
- The app is marked *experimental* in the store until the manual tests pass.
- "Add-on" is now "app" in the dashboard and the documentation, as in Home
  Assistant; the Docker label `io.hass.type` is `app`.

### Added
- English and French names and descriptions for the options and the port on
  Home Assistant's Configuration tab.
- Weekly *Home Assistant compatibility* workflow, against the stable and
  development code: key file name and public URL of the Tesla Fleet integration,
  a key created with its `tesla-fleet-api` version, and validation of the
  manifest by the Supervisor, where a deprecation warning is a failure.
- Image smoke tests run without `NET_RAW`, `MKNOD`, `AUDIT_WRITE` and `SETFCAP`,
  which the Supervisor stops granting by default (new installations since
  2026.12, all installations by 2027.05).

## [0.2.0] - never published

> **Not validated on a real installation yet.** Automated tests only (CI,
> containers, simulated Tesla API): nothing below has been checked on Home
> Assistant OS, on a public domain or with a vehicle. The remaining manual
> tests are listed in
> [TESTS_MANUELS.md](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/TESTS_MANUELS.md).

**Numbering:** the version goes *down* from 1.0.0 to 0.2.0. The initial code
was numbered 1.0.0 although it was never released (no tag, no published image).
1.0.0 is kept for the first version validated under real conditions. Wherever
the documentation or the code says "1.0.0", it means that initial code.

**Before upgrading from the initial 1.0.0 code:** two changes marked
**Breaking** below (32-bit architectures dropped, public key path corrected)
and a new key location. Back up Home Assistant first. As the number is lower,
do not count on the usual update button: uninstall, then install 0.2.0. Keys in
`/config/tesla_fleet/` are not touched and are migrated at first start.

### Changed
- Update pinned Certifi and Pillow versions to address newly reported vulnerabilities.
- Update dependencies: FastAPI 0.168, Starlette 1.11, uvicorn 0.58, Pydantic 2.14,
  cryptography 51, httpx 0.29, qrcode 8.3 and idna 3.22, plus the CI actions and
  test tools. The add-on stays on Python 3.13, with a refreshed base image.

### Added
- Playwright E2E journeys in CI (#20): HA-owned key and Ingress-prefix setup,
  source conflicts and persistence, standalone key lifecycle, simulated Tesla
  registration, accessibility and mobile layout. A local HTTPS test proxy and
  failure-only browser artifacts use generated fixtures and no external API.
- End-to-end Home Assistant/Tesla setup guide (#22), with the exact point to
  publish the HA-owned public key, CI-tested proxy configurations, vehicle
  pairing, security, maintenance and troubleshooting. The README now describes
  the add-on repository without misleading HACS metadata.
- Home Assistant-aligned Tesla registration status (#65): the standard setup
  needs no partner token in Key Manager. Publication readiness is distinct from
  optional Tesla confirmation; advanced results are cleared when the key,
  domain or region changes. The dashboard explains common HA config-flow errors.
- Home Assistant-first dashboard journey (#62): developer prerequisites and
  HA config-flow instructions before key publication, a source/ownership
  summary, explicit advanced standalone activation, and source-aware diagnostics.
- Safe key-source migration (#64): equivalent PEM encodings are recognised as
  the same P-256 key; damaged standalone material blocks automatic HA takeover;
  the dashboard shows source states, public fingerprints and the expected
  publication impact before a persistent, reversible choice.
- Security model and dedicated-hostname proxy defaults (#63): documented trust
  boundaries and residual risks, exact Tesla-path routing with a 404 fallback,
  and smoke tests that reject every other path.
- Home Assistant Tesla Fleet key source (#61): read `/homeassistant/tesla_fleet.key`
  through the existing read-only mount, validate its P-256 private key and
  derive only the public PEM in memory. The HA private key is never copied to
  add-on storage or backups. Automatic selection prefers HA when safe; differing
  HA and standalone keys stop publication until a source is selected. Source
  changes and HA key replacements clear the dashboard's prior validation state.
- Languages and accessibility (#19): the whole page, results and dates are
  redrawn when switching language (dates in the page language and the browser's
  time zone); `auto` follows the browser's languages by weight and a missing
  translation falls back to English. Dialogs are real modal dialogs (focus kept
  inside, Escape, focus restored), status messages are announced, decorative
  icons are hidden and diagnostic states are given in words; text colours reach
  WCAG AA in light and dark themes. Browser tests with an axe-core audit.
- Real vehicle pairing link (#17): "Pair a vehicle" card with the Tesla deep
  link `https://tesla.com/_ak/<domain>[?vin=<VIN>]` and its QR code, built by
  the server from the saved domain and a validated VIN (`GET /api/pairing`,
  `GET /api/qr/pairing`); prerequisites shown (registration confirmed or not
  verified, owner authorisation, approval in the Tesla app) and the link
  withheld when a known one is not met. The former "quick-pair" QR code is now
  labelled as the public key URL QR code.
- Guided setup (#15): the dashboard lists the six setup steps (key, domain,
  reverse proxy, check, Tesla registration, vehicle pairing) with a state based
  only on what the add-on can verify, reset when the key or domain changes.
- The public domain (**Save**) and the language chosen in the dashboard are kept
  in `preferences.json` in the add-on folder (never in the add-on options);
  `GET`/`PUT /api/preferences` (Ingress only). Buttons show a busy state and
  network errors are reported instead of failing silently. Browser tests
  (Playwright) of the setup flow, preferences, keyboard use and mobile layout.
- Import an existing P-256 key pair (#14): PKCS#8 or traditional EC PEM
  private key, optional matching public key; stored in canonical form, same
  typed confirmation and backup as a rotation when a key exists, no change when
  importing the key already in use. `POST /api/key/import` (Ingress only).
- Step-by-step publication diagnostic (#16): local key, add-on endpoint,
  domain, DNS, HTTPS certificate (expiry, name, trust), HTTP status (404,
  401/403, 502/504, redirects, Cloudflare), content type and cryptographic
  comparison, each with a translated explanation; results are marked outdated
  when the key or domain changes, and the dashboard states the limits of a test
  run from Home Assistant. `POST /api/diagnostic` (Ingress only, one at a time,
  20 s max); `/api/test` is kept for scripts.
- Tesla partner registration guide (#18): developer dashboard (allowed origins),
  regions, partner token, `register`, checking the registered key, vehicle
  pairing and common errors; note for users of Home Assistant's own Tesla Fleet
  integration.
- Optional "Check with Tesla" (#18): with a partner token pasted in the
  dashboard (used once, never stored or logged), compares the key Tesla has
  registered for the domain (`GET /api/1/partner_accounts/public_key`) with the
  local one; only the official regional servers can be contacted.
  `POST /api/tesla/registration` (Ingress only).
- Automated test suite (`pytest`) covering key storage, both HTTP servers,
  translations and add-on manifests; development commands documented in the README.
- Docker `HEALTHCHECK` (`/healthcheck.sh`, every 15 s): both servers must answer;
  independent of the key state. The Supervisor waits for it at start and its
  watchdog restarts an unhealthy add-on. The dashboard answers `GET /api/health`
  to loopback clients for this purpose; everything else remains Ingress-only.
- Lifecycle tests of `run.sh` (signals, crashes, start-up failures, restart)
  and image smoke tests for `docker stop` (exit code 0), health and crashes.

### Changed
- CI: Ruff is now blocking, tests run on every pull request, and the Docker
  image is built for every declared architecture with an independent status.
- Docker image: depend on plain `uvicorn` instead of `uvicorn[standard]`; the unused
  extras (`watchfiles`, `httptools`) have no prebuilt wheel on some platforms and
  broke the build.

- Base image: Home Assistant multi-arch `base-python` **3.13 / Alpine 3.24**
  (was per-arch `base` 3.19 with Alpine's Python 3.11), set directly in the
  Dockerfile; `build.yaml` removed (no longer used by the Supervisor since
  2026.04). Python packages are installed from prebuilt wheels only, with
  `pip check`.
- Dependencies updated: FastAPI 0.141, Starlette 1.7, Uvicorn 0.54,
  cryptography 50, httpx 0.28, Jinja2 3.1.6, qrcode 8.2. This clears the known
  vulnerabilities of the previous set (Starlette, python-multipart, Jinja2).
  Every transitive package is now pinned (`requirements.in` → `requirements.txt`).
- CI: tests run on Python 3.13, a `pip-audit` job and a weekly scheduled run
  were added, and each architecture's image is smoke-tested (imports, key
  generation, container start, public endpoint). Dependabot is configured.

- CI split: pull requests only lint/test/build (never push); a separate
  `Release images` workflow publishes to GHCR from a GitHub release `vX.Y.Z`
  (or `-test` images on manual runs), after an in-image smoke test, with
  `packages: write` limited to the publish job. Actions pinned by commit SHA
  (latest majors, Node 24), Docker layer cache, per-arch `io.hass.arch` /
  `io.hass.version` labels from `BUILD_ARCH` / `BUILD_VERSION`.
- `config.yaml` no longer declares a GHCR `image:` that was never published
  (installations would fail to pull it); the Supervisor builds locally until
  the first release is validated. See `RELEASING.md`.

- Key store integrity: the private key is validated (P-256, unencrypted) and
  the public key must be the one derived from it; each problem is reported as
  a state (`public_missing`, `invalid_public`, `invalid_private`,
  `private_missing`, `mismatch`) and an unhealthy pair is never published nor
  silently overwritten (`409` on generate). New **Rebuild public key** action
  when only the private key is valid (no rotation).
- Transactional key writes (staging + commit marker + atomic renames, with
  roll-back/roll-forward on the next start) and a lock shared by both servers,
  so concurrent generations create a single key and readers never see a
  half-replaced pair.
- The creation date is stored in `key_meta.json` (UTC) instead of being read
  from the file modification time; existing installations are migrated once.

- **Key backups**: every key change or restore first writes a verified backup
  (`backups/`, `0700`/`0600`, last 5 kept); if it fails, nothing is changed.
  New *Key backups* card with **Back up now** and **Restore** (verified pair
  only, current key backed up first, same fingerprint and creation date).
- **Safer rotation**: stronger warning about vehicle commands, second
  confirmation (type the start of the fingerprint), and the API now requires
  the current fingerprint (`{"confirm": ...}`) so an accidental or stale
  request cannot rotate the key.

- **Key location**: keys now live in the add-on's own folder
  (`addon_config`: `/addon_configs/<repository>_tesla_fleet_key_manager/keys/`).
  Keys created by 1.0.0 in `/config/tesla_fleet/` are migrated automatically
  at start-up (idempotent, verified byte for byte, fingerprint and creation
  date kept); the old folder is left untouched as a rollback copy. The add-on
  refuses to start if the migration fails.
- **Least privilege**: Home Assistant's configuration is mapped read-only
  (Tesla Fleet key and legacy migration only) instead of read-write; `ssl`, `hassio_api` and
  `homeassistant_api` are no longer requested. Requires Home Assistant 2023.11+.
- **AppArmor**: new profile based on the Home Assistant template (s6-overlay
  init allowed, which the previous profile did not) with the add-on confined in
  a child profile: its own folder read-write, `tesla_fleet.key` and the legacy key
  folder read-only, nothing else of the Home Assistant configuration.

### Removed
- `python-multipart`: unused (no form or upload in the add-on).
- **Breaking:** 32-bit architectures `armv7`, `armhf` and `i386` are no longer
  published. Home Assistant deprecated 32-bit systems in 2025, and `i386` could
  not be built at all (`pydantic-core` has no wheel for it and cannot be
  compiled in the image). Supported: `amd64` and `aarch64`.

### Fixed
- Start and stop of the two servers (#12): the add-on now waits until both
  servers answer before reporting "ready", stops with an error that names the
  failed server when one of them dies (even with a "clean" exit), and on stop
  forwards SIGTERM, waits at most 5 s and exits with code 0 (SIGTERM goes to
  `run.sh` first: `S6_CMD_RECEIVE_SIGNALS=1`). The start-up hook moved from the
  deprecated `on_event` to a FastAPI lifespan.
- **Breaking:** the public key is now served at the path Tesla actually reads,
  `/.well-known/appspecific/com.tesla.3p.public-key.pem` (was
  `…/com.tesla.public-key.pem`, which Tesla never requests). The old path now
  returns `404`. Reverse proxies forwarding the whole `/.well-known/appspecific/`
  prefix keep working; a rule written for the old exact path must be updated.
- The path is defined once (`app/constants.py`) and reused by both servers,
  the dashboard, the API and the start-up log.
- Command-line test examples now use `GET` (`curl -fsS …`): the endpoint does not
  answer `HEAD`, so the previous `curl -I` example always reported `405`.

### Changed
- Reverse-proxy examples rewritten to publish **only** the Tesla path on port
  8099: Nginx/NPMPlus (`location =`), Caddy (`handle`, the previous
  `handle_path` example stripped the prefix and returned `404`), Traefik (file
  provider, `Path`) and Cloudflare Tunnel (anchored path regex). The snippets
  live in `app/proxy_examples/`, are shown as-is in the dashboard and docs, and
  are run through the real proxies in CI.
- Documentation: TLS, no redirect/authentication/challenge on the path,
  NPMPlus access lists, Cloudflare specifics and split-horizon DNS.

### Security
- HTTP hygiene (#13): security headers on every response of both servers
  (CSP, `nosniff`, frame and referrer policies, `no-store`), including errors.
  The dashboard CSP no longer needs `'unsafe-inline'` for styles (inline styles
  moved to the stylesheet, visibility uses the `hidden` attribute).
- Unexpected errors answer a generic `500` with a diagnostic reference that is
  logged with the details; validation errors no longer echo the submitted
  values; request bodies are limited to 16 KB and QR code text to 512 characters.
- The `debug` option no longer serves the Swagger page (third-party scripts);
  it only exposes the OpenAPI schema.
- The **Test public URL** check can no longer be used to reach internal
  resources (SSRF): strict host-name validation (HTTPS/443 only, IDNA, no IP
  literal, path, query or credentials), every DNS answer must be public, the
  connection is pinned to the validated address (TLS still verified for the
  domain) to defeat DNS rebinding, no redirects, no environment proxies,
  bounded time and body size, and only short reason codes are returned to the UI.
- The dashboard server (port 8100) now only accepts connections from the
  Supervisor Ingress proxy (`172.30.32.2`), as required by the Home Assistant
  add-on guidelines, and ignores forwarded-for headers. Other add-ons,
  containers or LAN clients reaching it directly get `403`.
- Removed the permissive CORS policy (`Access-Control-Allow-Origin: *`) and the
  fallback copy of the public-key route from the dashboard server: the key is
  served by port 8099 only.
- Removed a third-party script (`sites.super.myninja.ai/_assets/ninja-daytona-script.js`)
  that was loaded by the dashboard `<head>` although the add-on does not need it.
- The dashboard is now served with a strict `Content-Security-Policy`
  (`script-src 'self'`); the initial state is passed as a non-executable JSON block.

## [1.0.0] - 2024

Initial code, never released; see *Numbering* in 0.2.0.

### Added
- 🎉 Initial release.
- Automatic EC `prime256v1` key pair generation & persistence to `/config/tesla_fleet/`.
- Public HTTP server on port 8099 serving `/.well-known/appspecific/com.tesla.public-key.pem`.
- Home Assistant ingress dashboard with key status, fingerprint, copy/download actions.
- One-click public URL verification (HTTP 200 + PEM content match).
- QR code generation with large modal view and copy-link action.
- Multilingual UI with 🇬🇧 English and 🇫🇷 French translations.
- Integrated reverse-proxy guide for Nginx, Traefik and Caddy.
- AppArmor profile and strict file permissions for the private key.
