# Tesla Fleet Key Manager

**Tesla Fleet setup made simple.**

Host and verify the public key derived from Home Assistant's Tesla Fleet key. An advanced standalone mode remains available.

## What this app does

- Reads Home Assistant's EC `prime256v1` Tesla Fleet key in read-only mode; standalone mode can generate a separate pair in `app_configs`
- Serves your public key at the exact path `/.well-known/appspecific/com.tesla.3p.public-key.pem` on port **8099**
- Guides the recommended Home Assistant setup in English and French; separate key generation stays in advanced standalone mode
- Includes tested reverse-proxy snippets for **Nginx / NPMPlus**, **Caddy**, **Traefik** and **Cloudflare Tunnel**
- Recommends a dedicated Tesla hostname with only the public-key path exposed;
  see the [security model](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/SECURITY.md) for boundaries and remaining risks

## How to use

1. Install & start this app.
2. Open the Web UI.
3. Save your public domain, then create a Tesla Developer application using the [current Home Assistant guide](https://www.home-assistant.io/integrations/tesla_fleet/).
4. Start Tesla Fleet in Home Assistant using its Application Credentials. The app detects `config/tesla_fleet.key` without copying the private key.
5. Configure the reverse proxy for the exact Tesla path and click **Test public URL**.
6. Return to the Home Assistant config flow, pair the key with each vehicle and test a signed command. Choose **Standalone** only for an advanced separate-key setup.

Start with the [complete setup guide](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/CONFIGURATION.md). The
[technical documentation](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/tesla_fleet_key_manager/DOCS.md) covers options, storage and diagnostics.

## Configuration

```yaml
log_level: info
public_domain: ""
language: auto
monitoring_interval: 6
mqtt_enabled: false
debug: false
```

## Support

- 🐛 [Issues](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues)
- 📖 [Documentation](https://github.com/flowent59/Tesla-Fleet-Key-Manager)
