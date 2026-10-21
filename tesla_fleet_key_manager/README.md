# Tesla Fleet Key Manager

**Tesla Fleet setup made simple.**

Host and verify the public key derived from Home Assistant's Tesla Fleet key. An advanced standalone mode remains available.

## What this add-on does

- Reads Home Assistant's EC `prime256v1` Tesla Fleet key in read-only mode; standalone mode can generate a separate pair in `addon_configs`
- Serves your public key at the exact path `/.well-known/appspecific/com.tesla.3p.public-key.pem` on port **8099**
- Gives you a clean multilingual dashboard (🇬🇧 / 🇫🇷) to generate, test, copy and QR-code your setup
- Includes tested reverse-proxy snippets for **Nginx / NPMPlus**, **Caddy**, **Traefik** and **Cloudflare Tunnel**
- Recommends a dedicated Tesla hostname with only the public-key path exposed;
  see the [security model](../SECURITY.md) for boundaries and remaining risks

## How to use

1. Install & start this add-on.
2. Open the Web UI.
3. Start the official Tesla Fleet integration in Home Assistant so it creates `config/tesla_fleet.key`; the add-on detects it automatically. Use **Standalone** and **Generate key** only for an advanced separate-key setup.
4. Enter your public domain, configure your reverse proxy (see guide in the UI).
5. Click **Test public URL** → ✓ done.

See the [full documentation](DOCS.md) for details.

## Configuration

```yaml
log_level: info
public_domain: ""
language: auto
debug: false
```

## Support

- 🐛 [Issues](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues)
- 📖 [Documentation](https://github.com/flowent59/Tesla-Fleet-Key-Manager)
