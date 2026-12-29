# Security model

Tesla Fleet Key Manager publishes a **public** P-256 key at the exact Tesla
well-known URL. The corresponding private key authorizes signed commands and
must remain secret. A Tesla bearer token or Client Secret is a separate secret;
neither belongs on the public endpoint. Tesla requires the public key to be
reachable without login or redirect, while advising that private keys must not
be extracted or sent over a network ([virtual key guide](https://developer.tesla.com/docs/fleet-api/virtual-keys/developer-guide),
[best practices](https://developer.tesla.com/docs/fleet-api/getting-started/best-practices)).

## Trust boundaries

| Boundary | Access and protection | Limit |
| --- | --- | --- |
| Internet to reverse proxy | Recommended dedicated hostname, valid HTTPS, exact Tesla path only, all other paths `404`. No challenge, authentication or cache on the Tesla path. | The operator controls DNS, certificate and proxy rules; a wrong or additional rule can expose other services. |
| Proxy or LAN to app port 8099 | Only `GET` of the public PEM and `GET /health` exist. Other paths have no handler; other methods are rejected. Responses have no CORS and no-store headers. | Port 8099 is published on the HA host and may be reachable directly from the LAN. `/health` reports only `ok`; it is kept for the container health check and blocked by the recommended public proxy. Firewall this port if the LAN is untrusted. |
| Home Assistant Ingress to port 8100 | Dashboard and mutation APIs require a TCP peer from Supervisor Ingress; port 8100 is not published on the host. Forwarded IP headers are ignored. | A compromised HA administrator or a container able to spoof the Supervisor address is outside this boundary. HA controls authentication and panel access. |
| App to HA configuration | `homeassistant_config` is mounted read-only; AppArmor grants read access to `/homeassistant/tesla_fleet.key` and legacy migration paths, not general HA config access. The HA private key is parsed in memory and never copied to app storage or internal backups. | HA and its own backups still own and may contain the HA key. AppArmor must be checked in enforcing mode on a real HA OS installation (#67). |
| App to the Internet | HTTPS only, to the configured domain (public addresses only) and, on request, to Tesla's official servers. When the local DNS gives a private address for the domain, Cloudflare (`1.1.1.1`) or Google (`8.8.8.8`) is asked for its public address. | The DNS provider sees the domain and your public address. The domain is already public through its certificate. |
| App storage | Standalone private keys and backups are confined to `/config/keys`, with `0600` private files and a `0700` directory. Key source metadata stores public fingerprints, not HA private material. `monitoring.json` (`0600`) stores the public domain, public fingerprints and the last check results. | Anyone with host or HA backup access to standalone storage can obtain the standalone key. |
| App to MQTT broker (optional, off by default) | Only states, dates and the public fingerprint are published; never a private key, a token or the domain. The only command accepted runs a check, one at a time. The Supervisor token, used to read the broker credentials, is given to the dashboard process and not to the public server. | Any client of the broker can read these states, forge them for Home Assistant, or ask for checks. Without `mqtt_tls`, the traffic to an external broker is not encrypted. |

## Threats and responses

| Threat | Response and remaining risk |
| --- | --- |
| Anonymous Internet client requests the dashboard, another URL, or an error | Exact proxy routing and a `404` fallback on a dedicated hostname; the public server has no admin route. A proxy mistake can bypass this routing, so test `/`, `/health` and `/api/status` from outside. |
| LAN client or another app requests 8099 or 8100 | 8099 exposes the public PEM and health text to the LAN. 8100 is not host-published and rejects peers other than Ingress. Host-network compromise or address spoofing cannot be ruled out by an HTTP header check. |
| Reverse proxy is configured with a broad path, an auth challenge, cache, or redirect | Tested Nginx, Caddy, Traefik and cloudflared examples route only the exact path; the smoke tests check other paths and the PEM bytes. A real proxy, CDN and external network still require the checks in #67. |
| HA key is replaced or a different standalone key already exists | Public fingerprints are compared. A differing pair stops automatic publication until a choice is made; an HA key change updates the published PEM and marks prior validation as stale. A host or HA administrator who controls the key can still replace it. |
| A private key or Tesla token enters a response, log, diagnostic, or backup | The HA key is never serialized or backed up by the app; generated private data stays on the standalone side. Error responses omit exception details; tests cover API, HTML, logs, diagnostics and public routes. Optional Tesla tokens are used for a single check and are not persisted. A compromised browser or HA administrator can still read data that they enter. |
| HA backup or another app is compromised | HA backups may include HA's own key; secure and encrypt them according to HA policy. The app cannot protect secrets already accessible to a compromised HA host, Supervisor or privileged container. |
| GitHub workflow, dependency or base image is compromised | CI uses read-only permissions, pinned Actions, a pinned Python dependency lock audited with `pip-audit`, a digest-pinned HA base image and separate release publishing permissions. Both architectures are smoke-tested before publication. Upstream, registry and maintainer compromise remain possible. Review dependency and base-image updates before installing. |

## Deployment checks

1. Use a dedicated hostname such as `tesla-key.example.com`; publish only
   `/.well-known/appspecific/com.tesla.3p.public-key.pem` over HTTPS. Configure
   the hostname's fallback to `404` and keep port 8100 off the public network.
2. Confirm the URL serves the expected public PEM and that `/`, `/health`,
   `/api/status`, neighboring paths and legacy paths return `404` externally.
3. Confirm the public fingerprint shown in the dashboard matches the HA key.
   After a key change, repeat the comparison before Tesla registration or
   vehicle pairing.
4. Keep HA, apps, reverse proxy and backups updated and restrict access to
   HA administrators and the host. Follow the real HA OS checklist in #67 for
   AppArmor, migrations and network tests.

Using the main Home Assistant hostname is supported when a dedicated one is
unavailable. The exact Tesla path can be routed to the app there, but the
other paths continue to expose whatever that hostname already serves, usually
Home Assistant. That deployment has a wider public surface and does not meet
the dedicated hostname isolation described above.
