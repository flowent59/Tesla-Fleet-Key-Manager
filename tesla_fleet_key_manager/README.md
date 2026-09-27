# Tesla Fleet Key Manager

**Tesla Fleet setup made simple.**

Generate, host and verify your Tesla Fleet public key — in a few clicks, without any technical skill.

## What this add-on does

- Generates an EC `prime256v1` key pair and stores it safely in the add-on's own folder (`addon_configs`)
- Serves your public key at the exact path `/.well-known/appspecific/com.tesla.3p.public-key.pem` on port **8099**
- Gives you a clean multilingual dashboard (🇬🇧 / 🇫🇷) to generate, test, copy and QR-code your setup
- Includes tested reverse-proxy snippets for **Nginx / NPMPlus**, **Caddy**, **Traefik** and **Cloudflare Tunnel**

## How to use

1. Install & start this add-on.
2. Open the Web UI.
3. Click **Generate key**.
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