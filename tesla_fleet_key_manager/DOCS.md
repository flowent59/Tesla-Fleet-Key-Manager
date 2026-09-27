# Tesla Fleet Key Manager — Documentation

## Overview

This add-on provides everything needed to satisfy Tesla's Fleet API **public key hosting** requirement:

1. Generates an **EC prime256v1** private/public key pair.
2. Persists the keys in `/config/tesla_fleet/` so they survive add-on upgrades and restarts.
3. Exposes the public key on `GET /.well-known/appspecific/com.tesla.3p.public-key.pem` (port **8099**).
4. Provides a Home Assistant **ingress** dashboard (port **8100**) with full UI, QR code and tests.

## Ports

| Port | Role | Should be exposed publicly? |
|------|------|-----------------------------|
| 8099 | Tesla well-known endpoint (raw PEM) | ✅ Yes — through your reverse proxy, over HTTPS |
| 8100 | Dashboard (ingress only)            | ❌ No — only behind Home Assistant auth |

## Options

### `log_level`

`trace` | `debug` | `info` | `notice` | `warning` | `error` | `fatal` — default: `info`.

### `public_domain`

Your public-facing domain (the one Tesla will call). Without protocol or trailing slash.

Examples: `ha.example.com`, `my.domain.fr`.

### `language`

`auto` | `en` | `fr` — default: `auto`. When set to `auto`, the UI follows your browser's Accept-Language header.

### `debug`

Enables `/api/docs` (Swagger) and verbose logs. Disable in production.

## Reverse proxy

The add-on cannot terminate TLS by itself. Configure **one** of the following in your existing reverse proxy (Home Assistant OS users: install the official *Nginx Proxy Manager* add-on or use your home router's reverse proxy).

### Nginx / Nginx Proxy Manager

In the "Advanced" tab of the proxy host, add:

```nginx
location /.well-known/appspecific/ {
    proxy_pass http://homeassistant:8099/.well-known/appspecific/;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

Make sure this **precedes** your catch-all Home Assistant location.

### Traefik

```yaml
labels:
  - "traefik.enable=true"
  - "traefik.http.routers.tesla.rule=Host(`your-domain.com`) && PathPrefix(`/.well-known/appspecific/`)"
  - "traefik.http.routers.tesla.entrypoints=websecure"
  - "traefik.http.routers.tesla.tls=true"
  - "traefik.http.routers.tesla.tls.certresolver=letsencrypt"
  - "traefik.http.services.tesla.loadbalancer.server.port=8099"
```

### Caddy

```caddy
your-domain.com {
    handle_path /.well-known/appspecific/* {
        reverse_proxy homeassistant:8099
    }
    # … your other handlers (e.g. reverse_proxy homeassistant:8123) …
}
```

### Cloudflare Tunnel

Add a public hostname route with:

- **Path:** `/.well-known/appspecific/*`
- **Service:** `http://homeassistant:8099`

## Testing

Use the **Test public URL** button in the dashboard, or manually:

```bash
curl -v https://your-domain.com/.well-known/appspecific/com.tesla.3p.public-key.pem
```

You should receive **HTTP 200** with a body starting by `-----BEGIN PUBLIC KEY-----`.

## Security

- `private.pem` is chmod `0600` and never served over HTTP.
- `public.pem` is served **read-only**.
- The public endpoint enforces `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.
- No authentication and no redirects on the public path (Tesla requirement).
- The dashboard only runs code shipped with the add-on: it is served with a strict
  `Content-Security-Policy` (`script-src 'self'`, no inline script, no third-party
  origin), and automated tests fail if an external script or stylesheet is added.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `Test public URL` → unreachable | Reverse proxy not forwarding `/.well-known/appspecific/` | Check proxy config & reload |
| `Test public URL` → wrong content | Path intercepted by another app (e.g. ACME challenge) | Ensure this location rule comes first |
| `404 Public key not generated yet` on the public URL | You haven't clicked **Generate key** | Open dashboard → Generate key |
| Permission denied on `/config/tesla_fleet` | SELinux / AppArmor | Check add-on logs; apparmor profile is included |

## Changelog

See [CHANGELOG.md](CHANGELOG.md).