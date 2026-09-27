<p align="center">
  <img src="images/logo.png" alt="Tesla Fleet Key Manager" width="320">
</p>

<h1 align="center">Tesla Fleet Key Manager</h1>

<p align="center">
  <b>Tesla Fleet setup made simple.</b><br>
  A Home Assistant add-on that generates, hosts and verifies your Tesla Fleet public key — in a few clicks, without any technical skill.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Home%20Assistant-Add--on-41BDF5?logo=home-assistant&logoColor=white">
  <img src="https://img.shields.io/badge/Tesla-Fleet%20API-E31937?logo=tesla&logoColor=white">
  <img src="https://img.shields.io/badge/License-MIT-green">
  <img src="https://img.shields.io/badge/HACS-Ready-41BDF5">
</p>

---

## 🚀 Why this add-on?

Registering your Home Assistant with the **Tesla Fleet API** normally requires:

- generating an EC `prime256v1` key pair,
- hosting the public key at the exact path `/.well-known/appspecific/com.tesla.3p.public-key.pem`,
- exposing it over HTTPS via a reverse proxy,
- verifying the endpoint responds correctly.

**Tesla Fleet Key Manager** automates all of that behind a clean, multilingual dashboard.

| ✅ What you do | ⚙️ What the add-on does |
| --- | --- |
| Install & start the add-on | Generates the EC key pair, stores it safely in `/config/tesla_fleet/` |
| Point your reverse proxy to port 8099 | Serves the public key at the Tesla-mandated path |
| Click **Test public URL** | Verifies HTTP 200 + correct PEM content end-to-end |
| Scan the QR code | Gets your public URL on mobile in one scan |

---

## ✨ Features

- 🔑 **Automatic EC `prime256v1` key generation** with secure persistent storage
- 🌐 **Built-in HTTP server** on port 8099 serving the exact Tesla well-known path
- 🧪 **One-click verification** that hits your public HTTPS URL and checks the PEM content
- 📱 **QR code** with large view & copy link — ready to scan from mobile
- 🌍 **Multilingual** (🇬🇧 English, 🇫🇷 Français) — extra languages in minutes
- 🛠 **Integrated reverse-proxy guide** with ready-to-paste snippets for Nginx, Traefik and Caddy
- 🔐 **Security by default** — private key stored with `0600` permissions, never exposed
- 🎨 **Clean UI** respecting your Home Assistant light/dark theme

---

## 📦 Installation

> Supported architectures: **amd64** and **aarch64** (64-bit). 32-bit systems
> (armv7, armhf, i386) are deprecated by Home Assistant and not published.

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

## 🏁 Quick start (≈ 3 minutes)

1. **Start** the add-on.
2. Open the web UI (ingress).
3. Click **Generate key** — your EC key pair is created and persisted to `/config/tesla_fleet/`.
4. Enter your **public domain** (e.g. `ha.example.com`) in the dashboard.
5. Configure your reverse proxy to forward `/.well-known/appspecific/*` to `homeassistant:8099` — see snippets below.
6. Click **Test public URL** → you should see ✓ **OK**.
7. Register the URL `https://<your-domain>/.well-known/appspecific/com.tesla.3p.public-key.pem` with Tesla. 🎉

---

## ⚙️ Configuration

```yaml
log_level: info        # trace | debug | info | notice | warning | error | fatal
public_domain: ""      # e.g. ha.example.com (without protocol, without trailing slash)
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

### 🔵 Nginx / Nginx Proxy Manager

```nginx
location /.well-known/appspecific/ {
    proxy_pass http://homeassistant:8099/.well-known/appspecific/;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
}
```

### 🟣 Traefik

```yaml
labels:
  - "traefik.enable=true"
  - "traefik.http.routers.tesla.rule=Host(`your-domain.com`) && PathPrefix(`/.well-known/appspecific/`)"
  - "traefik.http.routers.tesla.entrypoints=websecure"
  - "traefik.http.routers.tesla.tls=true"
  - "traefik.http.services.tesla.loadbalancer.server.port=8099"
```

### 🟢 Caddy

```caddy
your-domain.com {
    handle_path /.well-known/appspecific/* {
        reverse_proxy homeassistant:8099
    }
}
```

### 🧪 Manual test

```bash
curl -fsS https://your-domain.com/.well-known/appspecific/com.tesla.3p.public-key.pem
# Expected: HTTP 200 and a body starting with -----BEGIN PUBLIC KEY-----
```

---

## 🔐 Security

- The **private key** is stored in `/config/tesla_fleet/private.pem` with permissions `0600`.
- Only the **public key** is ever served over the network: port 8099 answers the Tesla path and `/health`, nothing else.
- The dashboard (key generation/rotation, port 8100) is **Ingress-only**: not published on the host, no CORS, and every connection not coming from the Supervisor Ingress proxy (`172.30.32.2`) is rejected with `403`.
- The public endpoint accepts **GET only**, returns raw PEM, and sets `Cache-Control: no-store`.
- No authentication and no redirects are performed on the public path — as required by Tesla.
- The dashboard loads **no third-party code**: strict `Content-Security-Policy`, no CDN, no inline script.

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
│   ├── build.yaml             # Multi-arch base images
│   ├── Dockerfile
│   ├── apparmor.txt
│   ├── icon.png / logo.png
│   ├── rootfs/run.sh          # Entrypoint
│   └── app/
│       ├── main.py            # FastAPI dashboard + ingress API
│       ├── public_server.py   # Port 8099 — Tesla well-known only
│       ├── keys.py            # EC key generation / persistence
│       ├── i18n.py            # Translation loader
│       ├── requirements.txt
│       ├── static/            # CSS, JS, icons
│       ├── templates/         # Jinja2 dashboard
│       └── translations/      # en.json, fr.json
├── repository.yaml            # HA add-on repository manifest
├── hacs.json                  # HACS metadata
└── docs/                      # Reverse-proxy deep-dive & FAQ
```

---

## 🤝 Contributing

Pull requests are welcome! Please open an issue first to discuss major changes.

### Running the checks locally

The CI runs exactly these commands on every pull request; they must all pass.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt

ruff check .                                             # lint (blocking)
python -m compileall -q tesla_fleet_key_manager/app tests
pytest                                                   # unit + HTTP tests
```

The tests use temporary key directories and throw-away keys: they never touch
`/config/tesla_fleet`, never call Tesla and need no secret. The multi-arch
Docker images are built by the `docker-build` CI job (one job per architecture,
each with its own status).

---

## 📄 License

[MIT](LICENSE) © 2024 flowent59 — Built with ❤️ for the Home Assistant community.