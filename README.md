<p align="center">
  <img src="images/logo.png" alt="Tesla Fleet Key Manager" width="320">
</p>

<h1 align="center">Tesla Fleet Key Manager</h1>

<p align="center">
  <b>Tesla Fleet setup made simple.</b><br>
  A Home Assistant add-on that publishes and verifies the public key from Home Assistant's Tesla Fleet integration, with an advanced standalone mode.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Home%20Assistant-Add--on-41BDF5?logo=home-assistant&logoColor=white">
  <img src="https://img.shields.io/badge/Tesla-Fleet%20API-E31937?logo=tesla&logoColor=white">
  <img src="https://img.shields.io/badge/License-MIT-green">
  <img src="https://img.shields.io/badge/HACS-Ready-41BDF5">
</p>

---

## 🚀 Why this add-on?

Registering Home Assistant with the **Tesla Fleet API** requires:

- a Tesla Developer application and Home Assistant application credentials,
- an EC `prime256v1` key pair created and owned by Home Assistant's Tesla Fleet integration,
- hosting the public key at the exact path `/.well-known/appspecific/com.tesla.3p.public-key.pem`,
- exposing it over HTTPS via a reverse proxy,
- verifying the endpoint responds correctly.

**Tesla Fleet Key Manager** hosts and verifies the derived public key and guides
the remaining setup in a multilingual dashboard.

| ✅ What you do | ⚙️ What the add-on does |
| --- | --- |
| Install & start the add-on | Reads Home Assistant's Tesla Fleet key in read-only mode and derives its public key |
| Point your reverse proxy to port 8099 | Serves the public key at the Tesla-mandated path |
| Click **Test public URL** | Verifies HTTP 200 + correct PEM content end-to-end |
| Scan the QR code | Gets your public URL on mobile in one scan |

---

## ✨ Features

- 🔑 **Home Assistant key in read-only mode**, with EC `prime256v1` generation available in advanced standalone mode
- 🌐 **Built-in HTTP server** on port 8099 serving the exact Tesla well-known path
- 🧪 **One-click verification** that hits your public HTTPS URL and checks the PEM content
- 📱 **QR code** with large view & copy link — ready to scan from mobile
- 🌍 **Multilingual** (🇬🇧 English, 🇫🇷 Français) — extra languages in minutes
- 🛠 **Integrated reverse-proxy guide** with ready-to-paste snippets for Nginx, Traefik and Caddy
- 🔐 **Security by default** — Home Assistant's private key stays in its read-only configuration mount; standalone keys use `0600` permissions
- 🎨 **Clean UI** respecting your Home Assistant light/dark theme

---

## 📦 Installation

> Supported architectures: **amd64** and **aarch64** (64-bit). 32-bit systems
> (armv7, armhf, i386) are deprecated by Home Assistant and not published.
> The Supervisor currently builds the add-on locally on installation (a few
> minutes); prebuilt images will be published on GHCR — see [RELEASING.md](RELEASING.md).

### Option 1 — HACS / Home Assistant add-on store

1. In Home Assistant, open **Settings → Add-ons → Add-on Store**.
2. Click the **⋮** menu (top right) → **Repositories**.
3. Add this URL:
   ```
   https://github.com/flowent59/Tesla-Fleet-Key-Manager
   ```
4. Refresh the store, find **Tesla Fleet Key Manager**, click **Install**.

### Option 2 — Manual install

```bash
cd /addons
git clone https://github.com/flowent59/Tesla-Fleet-Key-Manager.git
```

Then reload the add-on store.

---

## 🏁 Quick start

1. **Start** the add-on.
2. Open the web UI (ingress).
3. Choose and save the **public domain** (e.g. `tesla-key.example.com`).
4. Create a Tesla Developer application using the [current Home Assistant instructions](https://www.home-assistant.io/integrations/tesla_fleet/). Enter its Client ID and Client Secret in Home Assistant, never in this add-on.
5. Start the official **Tesla Fleet** integration in Home Assistant. When it creates `config/tesla_fleet.key`, the add-on detects it and derives the public key without copying the private key.
6. Configure your reverse proxy to forward only `/.well-known/appspecific/com.tesla.3p.public-key.pem` to `<HA host IP>:8099`, then click **Test public URL**.
7. Resume the Home Assistant config flow for partner registration, pair each vehicle with the Tesla app, and test a signed command in Home Assistant. The optional registration check here is an advanced diagnostic.

---

## ⚙️ Configuration

```yaml
log_level: info        # trace | debug | info | notice | warning | error | fatal
public_domain: ""      # e.g. tesla-key.example.com (without protocol, without trailing slash)
language: auto         # auto | en | fr
debug: false           # enables /api/docs and verbose logs
```

### Ports

| Port | Purpose | Expose publicly? |
| --- | --- | --- |
| `8099` | Public Tesla well-known endpoint | ✅ yes (via reverse proxy + HTTPS) |
| `8100` | Dashboard (ingress) | ❌ never — not published, accepts Home Assistant Ingress only |

---

## 🛠 Reverse proxy examples

Use a dedicated hostname such as `tesla-key.example.com`. Forward **only**
`/.well-known/appspecific/com.tesla.3p.public-key.pem` to port **8099** over
HTTPS; every other path on that hostname should return `404`. Replace the example
hostname and `192.168.1.10` with your values. Never forward port 8100 (dashboard).
These exact snippets are exercised by the CI against real Nginx, Caddy,
Traefik and cloudflared; see [DOCS.md](tesla_fleet_key_manager/DOCS.md#reverse-proxy)
for details (NPMPlus, shared hostname, Cloudflare, split-horizon DNS).

### 🔵 Nginx / Nginx Proxy Manager / NPMPlus

```nginx
# Tesla Fleet public key: forward this exact path only, nothing else.
# Nginx: paste inside the dedicated `server { ... }` for tesla-key.example.com.
# NPM/NPMPlus: use only the exact location in Advanced; see DOCS.md for root 404.
# Replace 192.168.1.10 with the IP address of your Home Assistant host.
location = /.well-known/appspecific/com.tesla.3p.public-key.pem {
    proxy_pass http://192.168.1.10:8099;
    proxy_set_header Host $host;
    proxy_redirect off;
    # Tesla must get the key directly: no login, no IP filtering here.
    auth_basic off;
    allow all;
}

# Plain Nginx: deny every other path on this dedicated hostname.
location / { return 404; }
```

### 🟢 Caddy

```caddy
# Tesla Fleet public key: exact path, prefix kept (use `handle`, never `handle_path`).
# Replace 192.168.1.10 with the IP address of your Home Assistant host.
tesla-key.example.com {
	handle /.well-known/appspecific/com.tesla.3p.public-key.pem {
		reverse_proxy 192.168.1.10:8099
	}
	handle {
		# Dedicated hostname: no Home Assistant or dashboard fallback.
		respond 404
	}
}
```

### 🟣 Traefik (file provider)

```yaml
# Tesla Fleet public key: Traefik dynamic configuration (file provider).
# Replace tesla-key.example.com and 192.168.1.10 (HA host IP).
# Do not add a catch-all router for this dedicated hostname.
http:
  routers:
    tesla-fleet-key:
      rule: "Host(`tesla-key.example.com`) && Path(`/.well-known/appspecific/com.tesla.3p.public-key.pem`)"
      entryPoints:
        - websecure
      service: tesla-fleet-key
      priority: 1000
      # Add `certResolver: <your resolver>` under tls to use Let's Encrypt.
      tls: {}
  services:
    tesla-fleet-key:
      loadBalancer:
        servers:
          - url: "http://192.168.1.10:8099"
```

### 🟠 Cloudflare Tunnel

```yaml
# Tesla Fleet public key: Cloudflare Tunnel (cloudflared config.yml ingress rules).
# Replace tesla-key.example.com and 192.168.1.10 (HA host IP).
ingress:
  - hostname: tesla-key.example.com
    path: ^/\.well-known/appspecific/com\.tesla\.3p\.public-key\.pem$
    service: http://192.168.1.10:8099
  - hostname: tesla-key.example.com
    service: http_status:404
  - service: http_status:404
```

### 🧪 Manual test

```bash
curl -fsS https://tesla-key.example.com/.well-known/appspecific/com.tesla.3p.public-key.pem
# Expected: HTTP 200 and a body starting with -----BEGIN PUBLIC KEY-----
```

---

## 🔐 Security

- In the recommended Home Assistant mode, the private key remains in Home Assistant's `config/tesla_fleet.key` and is read only; it is never copied into the add-on. In advanced standalone mode, the add-on stores its own private key at `/addon_configs/<repository>_tesla_fleet_key_manager/keys/private.pem` with permissions `0600`.
- **Least privilege**: the add-on only writes to its own folder (`addon_config`); Home Assistant's configuration is mapped read-only and AppArmor permits the exact `tesla_fleet.key` file plus the legacy `tesla_fleet` migration folder. No Supervisor or Home Assistant API access is requested.
- Only the **public key** is ever served over the network: port 8099 answers the Tesla path and `/health`, nothing else.
- The dashboard (key generation/rotation, port 8100) is **Ingress-only**: not published on the host, no CORS, and every connection not coming from the Supervisor Ingress proxy (`172.30.32.2`) is rejected with `403`.
- The public endpoint accepts **GET only**, returns raw PEM, and sets `Cache-Control: no-store`.
- No authentication and no redirects are performed on the public path — as required by Tesla.
- The dashboard loads **no third-party code**: strict `Content-Security-Policy`, no CDN, no inline script.

See the [security model](SECURITY.md) for trust boundaries, remaining risks and
the difference between a dedicated Tesla hostname and a shared HA hostname.

---

## 🌍 Adding a new language

Translations live in [`tesla_fleet_key_manager/app/translations/`](tesla_fleet_key_manager/app/translations).
To add, say, Spanish:

1. Copy `en.json` to `es.json`.
2. Translate the values.
3. Add `"es"` to the `SUPPORTED_LANGS` list in [`i18n.py`](tesla_fleet_key_manager/app/i18n.py).
4. Open a pull request. 🎁

---

## 🗂 Project structure

```
Tesla-Fleet-Key-Manager/
├── tesla_fleet_key_manager/
│   ├── config.yaml            # HA add-on manifest
│   ├── Dockerfile
│   ├── apparmor.txt
│   ├── icon.png / logo.png
│   ├── rootfs/run.sh          # Entrypoint
│   └── app/
│       ├── main.py            # FastAPI dashboard + ingress API
│       ├── public_server.py   # Port 8099 — Tesla well-known only
│       ├── keys.py            # EC key generation / persistence
│       ├── i18n.py            # Translation loader
│       ├── requirements.in    # direct dependencies (pinned)
│       ├── requirements.txt   # full lock file generated from requirements.in
│       ├── static/            # CSS, JS, icons
│       ├── templates/         # Jinja2 dashboard
│       └── translations/      # en.json, fr.json
├── RELEASING.md               # versioning & GHCR publication
├── repository.yaml            # HA add-on repository manifest
├── hacs.json                  # HACS metadata
└── docs/                      # Reverse-proxy deep-dive & FAQ
```

---

## 🤝 Contributing

Pull requests are welcome! Please open an issue first to discuss major changes.

### Running the checks locally

The CI runs exactly these commands on every pull request; they must all pass.
Use **Python 3.13**, the version shipped in the add-on image.

```bash
python3.13 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt

ruff check .                                             # lint (blocking)
python -m compileall -q tesla_fleet_key_manager/app tests
pytest                                                   # unit + HTTP tests
```

The browser journeys run in a dedicated CI job. Locally, install the browser
dependencies once with `pip install -r requirements-e2e.txt` and
`python -m playwright install --with-deps chromium`, then run them in one
command:

```bash
TFKM_E2E_REQUIRED=1 python -m pytest -q tests/e2e
```

The tests start the dashboard, public-key service and a temporary HTTPS proxy
on loopback ports. They simulate Home Assistant Ingress, DNS and Tesla; no
account, vehicle, real key or external endpoint is used. On a failure,
`test-results/e2e/` contains a screenshot and Playwright trace made only with
generated test data. CI uploads those artifacts on failure.

### Updating dependencies

- Python: edit the pins in `tesla_fleet_key_manager/app/requirements.in`, then
  regenerate the full lock file (every transitive package pinned):

  ```bash
  uv pip compile tesla_fleet_key_manager/app/requirements.in \
    --python-version 3.13 --no-header --annotate \
    -o tesla_fleet_key_manager/app/requirements.txt
  ```

  `pip-audit -r tesla_fleet_key_manager/app/requirements.txt` must report no
  known vulnerability (the CI checks it on every PR and weekly).
- Base image: the `FROM` of `tesla_fleet_key_manager/Dockerfile`, Home Assistant's
  multi-arch `ghcr.io/home-assistant/base-python:<python>-alpine<version>`
  (pinned, never `latest`). Keep the CI `python-version` equal to its Python
  (enforced by the tests). There is no `build.yaml`: the Supervisor no longer
  uses it (2026.04+).
- Dependabot opens weekly PRs for Python packages, the base image and GitHub
  Actions.

The tests use temporary key directories and throw-away keys: they never touch
the real key folder, never call Tesla and need no secret. The multi-arch
Docker images are built by the `docker-build` CI job (one job per architecture,
each with its own status).

---

## 📄 License

[MIT](LICENSE) © 2024 flowent59 — Built with ❤️ for the Home Assistant community.
