# Tesla Fleet Key Manager — Documentation

## Quick start

You have **no key to generate**: Home Assistant creates it, this app publishes it.

1. Start the app and open its Web UI. "No key yet" is expected.
2. Save your public domain, then route the Tesla path of that domain to port 8099 in
   your [reverse proxy](#reverse-proxy).
3. Create a Tesla Developer application, then add the **Tesla Fleet** integration to
   Home Assistant. The key is created when you confirm the region.
4. **Stop at the domain screen.** Open the public URL from a phone on mobile data: it
   must show `-----BEGIN PUBLIC KEY-----`.
5. Confirm the domain in Home Assistant, then pair each vehicle with the link it shows.

The [complete guide](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/CONFIGURATION.md) (in French) details every step, with
what you should see after each one. Something is wrong? See
[Troubleshooting](#troubleshooting).

## Overview

This app provides everything needed to satisfy Tesla's Fleet API **public key hosting** requirement:

1. Reads Home Assistant Tesla Fleet's `config/tesla_fleet.key` in read-only mode
   and derives its EC prime256v1 public key in memory. The private key stays
   owned by Home Assistant.
2. Keeps an advanced standalone mode that generates and stores its own pair in
   `/app_configs/<repository>_tesla_fleet_key_manager/keys/`.
3. Exposes the public key on `GET /.well-known/appspecific/com.tesla.3p.public-key.pem` (port **8099**).
4. Provides a Home Assistant **ingress** dashboard (port **8100**) with full UI, QR code and tests.

The **Key source** selector defaults to automatic. It uses the HA key when
available, and the standalone pair when HA has no key. An existing standalone
pair from before HA key support remains usable. When both sources contain the
same P-256 public key, harmless PEM formatting differences do not trigger a
conflict. If the keys differ, or the standalone material is damaged while HA
has a valid key, publication stops until you explicitly select a source.

The conflict panel shows each source's state and public fingerprint, the key
currently published, the proposed source, and the last Tesla fingerprint
checked for the current domain (if available). A Tesla check is optional and
its result is only a snapshot. Compare the fingerprints before choosing. A
different published key may require Tesla registration and vehicle pairing
again. Selecting **Automatic** restores the safe conflict stop; selecting the
previous source rolls back publication to that source. Neither pair is deleted
or overwritten by these choices, and the choice survives a restart. A corrupt
standalone pair still needs repair or restoration before it can be published.
If either source changes while the decision is open, the app rejects that
choice and asks you to review the new fingerprints.

In HA mode, generation, rotation,
import, repair and backup/restore actions are unavailable. A change to the HA
key's public fingerprint is flagged until acknowledged; recheck the public URL,
Tesla registration and vehicle pairing. The app's backups contain only
standalone key material. HA OS owns backup and restoration of `tesla_fleet.key`.

The read-only Home Assistant configuration mount permits access to the exact
`/homeassistant/tesla_fleet.key` file and the legacy migration folder through
AppArmor. No Home Assistant or Supervisor API privilege is requested
(only the address of the MQTT broker, for the optional [entities](#home-assistant-entities-mqtt)). The source
selector, selection time, and last seen **public** fingerprint are stored in
`/config/keys/key_source.json`; no HA private key material is written there.

## Dashboard: guided setup and saved preferences

The recommended dashboard path is **domain**, **Tesla Developer application**,
**start the Home Assistant Tesla Fleet integration**, **detect the HA-owned
key**, **reverse proxy**, **public URL check**, **finish the HA config flow**,
**vehicle pairing**, then **confirm a signed command in HA**. Consult the
[current Home Assistant Tesla Fleet guide](https://www.home-assistant.io/integrations/tesla_fleet/)
for Allowed Origin, Redirect URI, scopes and config-flow details. Enter Client
ID and Client Secret only into Home Assistant Application Credentials. This
app does not collect or store them.

The first-run dashboard does not offer key generation as the normal next step.
Select **Standalone (advanced)** explicitly to reveal generation, import,
rotation, repair and local backups. This mode is for an independent Fleet API
application or one that shares the app's private key; it creates a separate
secret and is not the normal HA Tesla Fleet setup. Existing standalone keys
remain intact and available after selecting this mode.

The visible summary identifies the active key source, public fingerprint,
private-key owner, publication check and Tesla state. The optional partner-token
registration check is folded under advanced tools; Home Assistant normally
performs partner registration in its own config flow.

A step is marked *done* only from what the app can actually see: the proxy
and the check come from the last test for the current key and domain, run by you
or by the [monitoring](#monitoring) (changing either resets them). Tesla registration can be confirmed
through the optional advanced check; developer setup, HA config-flow completion,
vehicle pairing and signed commands cannot be verified by this app.

The public domain saved with **Save** and the language picked with EN/FR are
kept in `preferences.json`, next to the key folder
(`/app_configs/<repository>_tesla_fleet_key_manager/preferences.json`), so they
survive a restart and are included in the app backups. The app options
are never modified. Which value is used:

- domain: the one saved in the dashboard, else the `public_domain` option
  (clear the field and save to go back to the option);
- language: the one picked in the dashboard, else the `language` option, else
  the browser language.

### Monitoring

The app runs the same check as **Test public URL** by itself and records what
changes in the *Monitoring* card:

- **When:** every `monitoring_interval` hours, starting about a minute after the
  app. A new key or domain is noticed within a minute and checked at once.
  Nothing runs until a domain and a first key exist.
- **Outages:** one failed check is not an outage. A second one, 10 minutes later,
  confirms it; checks then run at least every hour until the key is served
  correctly again. Tests repeated within 5 minutes count as one.
- **Split DNS:** see [Split-horizon DNS](#split-horizon-dns). A check that cannot
  conclude is shown as such; it is not an outage and sends no notification. If the
  public address could be reached before, it counts as a failure.
- **Certificate:** the expiry date of the HTTPS certificate seen by the last
  check. A certificate with less than 14 days left is reported, since automatic
  renewal should normally have replaced it by then.
- **History:** the last 50 changes (outage with its cause, recovery, new key, new
  domain, certificate about to expire or renewed).

The checks leave from Home Assistant, through your own DNS and network: a success
does not prove that Tesla can reach the URL, and an Internet outage at home is
reported as an outage. The monitoring only observes. It never changes a key or
what is published, and sends nothing to Tesla.

The state is kept in `monitoring.json`, next to `preferences.json`: the domain,
public key fingerprints and the last result, never key material. Deleting this
file while the app is stopped clears the history.

### Home Assistant entities (MQTT)

Off by default. With the `mqtt_enabled` option, the app creates one device in Home
Assistant with the result of the [monitoring](#monitoring):

| Entity | Meaning |
|--------|---------|
| `binary_sensor.tesla_fleet_key_manager_published` | On: the public URL serves the key. Off: confirmed outage, with its cause in the attributes. |
| `binary_sensor.tesla_fleet_key_manager_certificate_expiring` | On: less than 14 days left on the HTTPS certificate. |
| `sensor.tesla_fleet_key_manager_certificate_expiry` | Expiry date of the certificate. |
| `sensor.tesla_fleet_key_manager_key_fingerprint` | Fingerprint of the published key: it changes with the key. |
| `sensor.tesla_fleet_key_manager_last_check` | Date of the last check. |
| `button.tesla_fleet_key_manager_check` | Runs a check now. |

1. Install a broker, for example the **Mosquitto** app, and the
   [MQTT integration](https://www.home-assistant.io/integrations/mqtt/).
2. Turn on **Home Assistant entities (MQTT)** in the app's Configuration tab and
   restart the app. The Mosquitto app is found by itself. For another broker, also
   fill in `mqtt_host` and, if needed, the port, user name, password and TLS.
3. The *Monitoring* card of the dashboard shows whether the connection works.

To be warned, import the blueprint, then create an automation from it. By default it
creates a notification in Home Assistant; choose another action to get it on your phone.

[![Import the blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fflowent59%2FTesla-Fleet-Key-Manager%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Ftesla_fleet_key_manager%2Fkey_alerts.yaml)

All the entities are *unavailable* while the app is stopped. Names follow the language
chosen in the dashboard or the `language` option (English for `auto`); entity ids do
not change. Private keys, tokens and the domain are never sent to the broker, and the
only command accepted is the check. Anyone with access to the broker can read these
states and ask for a check.

Before uninstalling the app, turn the option off and restart it once: this removes the
device. The default discovery prefix (`homeassistant`) is required.

### Languages and accessibility

The dashboard is available in English and French. Home Assistant does not tell
apps which language its user chose, so in `auto` mode the browser's
preferred languages are used, in order of preference (`Accept-Language`,
weights included), and English when none is supported. Switching language
redraws everything on the page, including results already displayed; dates are
shown in the chosen language and in the browser's time zone. A text missing
from a translation is shown in English rather than as a technical key.

The dashboard can be used with the keyboard only (visible focus, dialogs that
keep the focus inside, close with Escape and give it back to the button that
opened them) and with a screen reader: status messages are announced, icons
are described in words, and the texts reach the WCAG AA contrast level in light
and dark themes (axe-core audit in the browser tests).

## Ports

| Port | Role | Should be exposed publicly? |
|------|------|-----------------------------|
| 8099 | Tesla well-known endpoint (raw PEM) | ✅ Yes — through your reverse proxy, over HTTPS |
| 8100 | Dashboard (ingress only)            | ❌ Never — not published on the host, Ingress only |

Port 8099 answers **only** the Tesla well-known path and `/health`; every other
path returns `404`. Port 8100 (key generation and rotation) is never published
and rejects every connection that does not come from the Home Assistant
Supervisor Ingress proxy (`172.30.32.2`), as required by the Home Assistant
app guidelines. Do **not** point a reverse proxy at port 8100.

## Options

### `log_level`

`trace` | `debug` | `info` | `notice` | `warning` | `error` | `fatal` — default: `info`.

### `public_domain`

Your public-facing domain (the one Tesla will call). Without protocol or trailing slash.

Examples: `tesla-key.example.com`, `my.domain.fr`.

### `language`

`auto` | `en` | `fr` — default: `auto`. When set to `auto`, the UI follows your browser's preferred languages (Accept-Language, by weight). A language picked in the dashboard takes precedence.

### `monitoring_interval`

Hours between two automatic checks of the public URL, from `0` to `168` — default:
`6`. `0` turns automatic checks off; the tests you run are still recorded. See
[Monitoring](#monitoring).

### `mqtt_enabled`

`true` | `false` — default: `false`. Creates [Home Assistant
entities](#home-assistant-entities-mqtt) over MQTT.

### `mqtt_host`, `mqtt_port`, `mqtt_username`, `mqtt_password`, `mqtt_tls`

Only for a broker other than the Mosquitto app, which is found by itself. The port
defaults to `1883`, or `8883` with `mqtt_tls`. With TLS, the certificate of the
broker must be publicly trusted.

### `debug`

Serves the raw OpenAPI schema of the dashboard API at `api/openapi.json`
(through Ingress only). There is no Swagger/ReDoc page: they would load
third-party scripts, which the dashboard's security policy forbids. It does not
change the log verbosity: use `log_level` for that. Leave it off.

## Reverse proxy

The dashboard shows the examples below filled in with your saved domain and the IP
address of your Home Assistant host.

The app does not terminate TLS. Prefer a **dedicated hostname** for Tesla's
public key, separate from the Home Assistant hostname. On that hostname, the
reverse proxy must publish **one path only**:

```
https://tesla-key.example.com/.well-known/appspecific/com.tesla.3p.public-key.pem  ->  http://192.168.1.10:8099/.well-known/appspecific/com.tesla.3p.public-key.pem
```

Rules that apply to every proxy:

- **Exact path, prefix kept.** Match only `/.well-known/appspecific/com.tesla.3p.public-key.pem` and forward it unchanged
  (no prefix stripping, no rewrite). Do not publish `/.well-known/appspecific/`
  as a whole, `/` or port 8100.
- **Default deny.** Every other path on the dedicated hostname returns `404`;
  it must not fall through to Home Assistant, the app's `/health`, or another
  proxy router. This does not prevent direct LAN access to host port 8099; see
  [Security](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/SECURITY.md).
- **HTTPS with a valid public certificate** (Let's Encrypt or similar) on the
  domain you register with Tesla.
- **No redirect, authentication, access list, geo/IP filter, WAF or bot
  challenge, and no cache** on this path: Tesla's servers must get the PEM
  directly with `200`. An HTTP→HTTPS redirect on port 80 is fine.
- **Upstream address:** use the IP address of your Home Assistant host
  (`192.168.1.10` in the examples) and port `8099`, which the app publishes
  on the host. The `homeassistant` host name only resolves for containers on
  the Home Assistant internal network.

The snippets below are the files in
[`app/proxy_examples/`](https://github.com/flowent59/Tesla-Fleet-Key-Manager/tree/main/tesla_fleet_key_manager/app/proxy_examples), also shown in the dashboard. The CI
runs each of them through the real proxy and checks that the official path
returns the exact PEM and that every other tested path (app API, health,
traversal, legacy path…) returns `404`.

### Nginx / Nginx Proxy Manager / NPMPlus

**Plain Nginx:** create a dedicated TLS `server` for the Tesla hostname and
paste the entire snippet inside it.

**NPMPlus / NPM:**

1. Create a **separate proxy host** for the hostname: scheme `http`, the IP
   address of Home Assistant, port `8099`, no Access List.
2. Enable a valid certificate for it.
3. In the **Details** gear of the root location, set `return 404;`.
4. In **Advanced**, paste **only** the `location = ... {}` block below. Do not
   paste the sample's `location /`: NPMPlus already generates one, and Nginx
   rejects duplicates.

Check `/`, `/health` and `/api/status` from outside; all must return `404`.
If your NPM/NPMPlus version cannot set a 404 root and an exact custom location,
use plain Nginx or another tested proxy configuration for the dedicated host.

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

`location =` is an exact match: it takes precedence over the 404 root location.
`auth_basic off` / `allow all` neutralise an access list inherited from the
proxy host (NPMPlus *Access List*): Tesla cannot log in.

### Caddy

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

Use `handle` and **not** `handle_path`: `handle_path` strips the matched
prefix, so the app would receive the wrong path and answer `404`.

### Traefik

Dynamic configuration for the file provider (Home Assistant is not a Docker
container managed by Traefik, so labels do not apply):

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

`Path` (not `PathPrefix`) matches only the Tesla file. Make sure no middleware
(authentication, IP allow-list, redirect) is attached to the router or
globally to the `websecure` entry point.

### Cloudflare Tunnel

`config.yml` of `cloudflared` (or the equivalent *Public Hostname* entries in
the Zero Trust dashboard, where **Path** is a regular expression):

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

Cloudflare specifics: exclude this path from **Cloudflare Access**, **Bot Fight
Mode**, **Under Attack Mode** and any WAF *challenge* rule (add a WAF *skip*
rule for the path if needed); Tesla cannot solve a challenge.

### Reusing the Home Assistant hostname

If a dedicated hostname is unavailable, the exact Tesla path may be added to
the existing Home Assistant proxy host. Its other paths continue to serve Home
Assistant, so this has a wider public surface. Do not use the dedicated-host
`404` fallback snippets verbatim on a shared host, or they will block Home
Assistant. Test the exact path and the existing HA routes separately. The
[security model](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/SECURITY.md) explains the different trust boundary.

### Split-horizon DNS

If `tesla-key.example.com` resolves to a LAN address inside your network, your local
tests hit a different route than Tesla does. The app then looks the domain up with a
public DNS (Cloudflare `1.1.1.1`, else Google `8.8.8.8`, over HTTPS) and checks the public
address. These servers receive the domain name and nothing else, and only in this case.

Your router must let Home Assistant reach your own public address (*NAT loopback*, or
hairpin NAT). Otherwise the result is "cannot be checked from your network": not a
failure, but not a proof either. Always confirm from outside (for
example a phone on mobile data) with the `curl` command below.

## Testing

Use the **Test public URL** button in the dashboard, or manually:

```bash
curl -fsS https://tesla-key.example.com/.well-known/appspecific/com.tesla.3p.public-key.pem
```

You should receive **HTTP 200** with a body starting by `-----BEGIN PUBLIC KEY-----`.

### What the dashboard test checks

**Test public URL** runs these steps and shows the result of each one:

| Step | Checks | Typical failures |
|------|--------|------------------|
| Local key pair | the key is a healthy P-256 pair | no key, damaged file |
| App public endpoint | the app's own server (port 8099) serves that key | app not started properly |
| Domain | a public host name | port, path, IP address, `.local` name |
| DNS resolution | the domain resolves to public addresses; with split DNS, the answer of a public DNS is used | no record, no public address |
| HTTPS certificate | valid for the domain, trusted, not expired (warning under 14 days) | expired, wrong name, self-signed or incomplete chain |
| HTTP response | `GET` of the Tesla path answers `200`, without redirect | 404 (proxy path), 401/403 (authentication, WAF, Cloudflare bot protection), 502/504 (proxy cannot reach the app), redirect |
| Content type | a PEM-compatible type (warning only) | HTML page |
| Published key | the body is a P-256 public key **identical** (cryptographically) to yours | old key, another instance, HTML |
| Other paths | `/health` does not answer publicly: the proxy forwards the Tesla path only (warning only) | the whole port 8099 is forwarded |

Each result is tied to the key and domain it was run with: changing either
marks it as outdated.

**Limits.** The request leaves from Home Assistant, through your local DNS and
network. With split DNS, NAT loopback, a VPN or a tunnel, it can succeed while
Tesla cannot reach the URL, or fail while Tesla can. It never proves on its own
that the key is visible from the Internet: confirm with `curl` from outside
(e.g. a phone on mobile data), then with Tesla itself (partner registration).

### What the dashboard test accepts

The **Test public URL** button makes the app itself fetch your URL, so the
input is checked strictly to prevent it from being abused to reach your
internal network (SSRF):

- a public host name only (`tesla-key.example.com` or `https://tesla-key.example.com`):
  HTTPS, port 443, no path, query, credentials or IP address;
- only **public** addresses are contacted, never `127.0.0.1`, `192.168.x.x`,
  `10.x.x.x`, `172.16-31.x.x`, link-local, CGNAT, ULA IPv6… (see
  [Split-horizon DNS](#split-horizon-dns)). When the first address does not answer,
  one other is tried (e.g. IPv6 announced but not routed);
- the connection goes to the address that was checked, redirects are **not**
  followed (Tesla does not follow them either), environment proxies are
  ignored, and time/size are bounded.

## Registering with Tesla

Publishing the public key prepares the domain for registration; it does not
prove that Tesla has registered it. In the standard Tesla Fleet setup,
**Home Assistant obtains partner authentication, registers the domain, and
checks the returned key during its config flow**. Key Manager reads the
Home Assistant-owned `config/tesla_fleet.key` without importing or copying the
private key. Do not generate or paste a partner token into Key Manager for this
flow. After the flow succeeds, pair the key with each vehicle in the Tesla app.

The dashboard reports **Registration not verified by Key Manager** before a
publication check, **Publication ready for Home Assistant setup** after its
public URL diagnostic confirms the current key and domain, and **Advanced check
confirmed** or **Tesla has another key** only after an optional Tesla lookup.
Publication ready is not evidence of completed registration. A missing partner
token in Key Manager is never a setup error.

### 1. Create the application (developer.tesla.com)

- Create an application in the Tesla developer dashboard.
- **Allowed origin(s)**: `https://<your-domain>` — the domain that serves the
  key (for example `https://tesla-key.example.com`). Registration fails with
  `412 Precondition Failed` if the domain is not in the allowed origins.
- **Redirect URI**: for Home Assistant, exactly
  `https://my.home-assistant.io/redirect/oauth` (or `<your HA URL>/auth/external/callback`
  when *My Home Assistant* is disabled); otherwise, the one your client requires.
- **Scopes**: those your client needs (vehicle data, commands…).
- Keep the **client ID** and **client secret**. The client secret is a
  password: never paste it in this app, a ticket or a log.

### 2. Host and check the key

Set up the reverse proxy, then run **Test public URL** in the dashboard and
check from outside your network:

```bash
curl -fsS https://tesla-key.example.com/.well-known/appspecific/com.tesla.3p.public-key.pem
```

### 3. Finish the Home Assistant Tesla Fleet setup

Return to the Home Assistant integration flow. Enter the domain used above,
select the Fleet API region for your account, and let Home Assistant perform
partner registration. If the flow reports an error:

| Home Assistant error | Check |
|----------------------|-------|
| Registration rejected / precondition failed | The domain entered in Home Assistant must match the Tesla Developer application's Allowed Origin or be its permitted subdomain. Retry the Home Assistant flow after correcting it. |
| Public key mismatch | Compare the PEM shown by Home Assistant with the public URL and Key Manager's selected fingerprint; resolve a wrong key source or stale proxy file. |
| Domain / Allowed Origin mismatch | Use the intended public hostname, HTTPS and a valid certificate; enter the hostname without the scheme in Home Assistant. |
| PEM inaccessible | Run **Test public URL**, then check the exact URL from outside the local network; inspect proxy path, redirects, auth and filtering. |
| Tesla page: `redirect_uri is not registered` | **Allowed Redirect URI** must be exactly `https://my.home-assistant.io/redirect/oauth`, and the Client ID saved in Home Assistant must be the one of this application. After a change, wait a few minutes and retry in a private window. |
| Wrong region | Choose the region for the Tesla account in Home Assistant and retry. |

### Advanced diagnostic and standalone registration

The following token and manual registration steps are for standalone Fleet API
setups or an **optional diagnostic**. They are not required by Home Assistant's
standard Tesla Fleet config flow. Key Manager does not replace that flow.

#### Choose the region

| Region | Fleet API server | Accounts |
|--------|------------------|----------|
| `na` | `https://fleet-api.prd.na.vn.cloud.tesla.com` | North America, Asia-Pacific (except China) |
| `eu` | `https://fleet-api.prd.eu.vn.cloud.tesla.com` | Europe, Middle East, Africa |
| `cn` | `https://fleet-api.prd.cn.vn.cloud.tesla.cn` | China |

Registration is per region: register in each region where your users are.

#### Get a partner authentication token

A partner token is obtained with the application's own credentials
(`client_credentials`), for **one region** (the `audience`). Run this on your
computer, not in the app; `read -s` keeps the secret out of the screen and
of the shell history:

```bash
read -r  CLIENT_ID
read -rs CLIENT_SECRET
AUDIENCE=https://fleet-api.prd.eu.vn.cloud.tesla.com   # your region
TOKEN=$(curl -fsS https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token \
  --data-urlencode grant_type=client_credentials \
  --data-urlencode "client_id=$CLIENT_ID" \
  --data-urlencode "client_secret=$CLIENT_SECRET" \
  --data-urlencode scope=openid \
  --data-urlencode "audience=$AUDIENCE" | jq -r .access_token)
```

The token expires: generate a new one when Tesla answers `401`.

#### Register the domain (standalone only)

```bash
curl -fsS -X POST "$AUDIENCE/api/1/partner_accounts" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"domain": "tesla-key.example.com"}'
```

Tesla fetches `https://tesla-key.example.com/.well-known/appspecific/com.tesla.3p.public-key.pem`
at that moment and records the key. After **changing the key** (rotation,
import, restore of another key), register the domain again.

#### Check the registered key (optional)

Either with `curl` (Tesla returns the key as a hexadecimal uncompressed point):

```bash
curl -fsS "$AUDIENCE/api/1/partner_accounts/public_key?domain=tesla-key.example.com" \
  -H "Authorization: Bearer $TOKEN"
```

or in the dashboard, open **Tesla registration → Advanced diagnostic**: choose the region,
paste the token and click **Check with Tesla**. The app makes that single
`GET` call to the official server of the region and compares the returned key
with yours (cryptographically):

- **Advanced check confirmed**: Tesla has your key for this domain;
- **Tesla has another key**: both fingerprints are shown; register again once
  the right key is published, or import the registered key;
- **Not registered**: no key for this domain in this region.

"Serves your key (seen from Home Assistant)" in the dashboard is about
**publication**; only a matching advanced check says that Tesla had your key
at the time of that check. Changing the key, domain or diagnostic region clears
that result. Home Assistant flow completion remains unverified by Key Manager.

About the token in the dashboard: it is sent once to the official Tesla server
of the chosen region (fixed list, HTTPS, no redirects, no proxies from the
environment), then dropped. It is never stored, logged, returned or shown, and
the field is cleared after the check. Only partner tokens are accepted (a JWT);
a token issued for another region is refused before any request. The client
secret is never asked for.

### 4. Pair each vehicle

On the phone that has the Tesla app, open `https://tesla.com/_ak/tesla-key.example.com`
(your domain) and approve the key for the vehicle. Repeat for each vehicle.

The dashboard card **Pair a vehicle** builds this link, and its QR code, from
the saved domain (never from free text), optionally with `?vin=<VIN>` to select
the vehicle when the account has several (17 characters, no I, O or Q). It
lists the prerequisites: the domain registered with Tesla with this key (shown
as confirmed or not verified, from the optional check with Tesla), the owner's
authorisation of your application (not verifiable here) and approval by the
owner or an authorised driver in the Tesla app. The link is not offered while a
known prerequisite is not met: no key, no saved domain, invalid VIN, or Tesla
reporting another key. A diagnostic that found no registration is a snapshot:
complete the Home Assistant flow and retry the check if needed. The app never
asks for your Tesla password.

The other QR code of the dashboard opens the **public key URL** (to test it from
a phone on mobile data): it is not a pairing link.

### Common errors

| Answer | Meaning | What to do |
|--------|---------|------------|
| `401` | token expired or invalid | generate a new partner token |
| `403` | not a partner token of this application, or missing scope | generate the token with this application's client ID |
| `404` / empty key | domain not registered in this region | register it (step 5), check the region |
| `412` | domain not in the application's allowed origins | add `https://<domain>` in the developer dashboard |
| `421` | wrong region for this account | use the other region's server |
| `429` | rate limited | wait and retry |
| key mismatch | Tesla has another key for the domain | register again after publishing the right key, or import the registered key |
| registration fails although the key is published | Tesla cannot fetch the URL (redirect, authentication, WAF, geo-blocking, IPv6 only…) | run **Test public URL**, then `curl` from outside |

## Key storage and integrity

Files in the app's folder, `/app_configs/<repository>_tesla_fleet_key_manager/keys/` on the host
(`/config/keys/` inside the app; `<repository>` is `local` for a local
install, otherwise a hash of the repository URL). Before Supervisor 2026.07 the
host folder was named `/addon_configs/`; the Supervisor renames it itself, and
some tools may still show the old name:

| File | Mode | Content |
| --- | --- | --- |
| `private.pem` | `0600` | EC P-256 private key (PKCS#8; the OpenSSL `EC PRIVATE KEY` format is also accepted) |
| `public.pem` | `0644` | the public key derived from it (what Tesla downloads) |
| `key_meta.json` | `0600` | fingerprint and creation date (no key material) |

The app checks the pair every time it is used and reports one state:

| State | Meaning | What you can do |
| --- | --- | --- |
| `ok` | valid P-256 private key and matching public key | — |
| `missing` | no key yet | **Generate key** |
| `public_missing` / `invalid_public` | the private key is valid, the public file is absent or damaged | **Rebuild public key**: derived from the private key, the key does not change |
| `invalid_private` | private key unreadable, encrypted, or not P-256 | restore a backup, or generate a new key |
| `private_missing` | only a public key: useless for signing | restore a backup, or generate a new key |
| `mismatch` | the two files are not the same pair | restore a backup, or generate a new key |

Except in `ok`, **nothing is published** on the Tesla path, and **Generate
key** never overwrites existing key material.

Writes are transactional: the new files are written and flushed next to the
old ones, then switched after a commit marker. If the app or the host stops
in the middle, the next start either restores the previous pair or completes
the new one, never a mix of both. Both servers share a lock, so a request never
sees a pair being replaced. At start-up the private key permissions are reset
to `0600` if needed, and installations created before `key_meta.json` get their
creation date recorded once (from the file date).

## Upgrading from 1.0.0 (key location and permissions)

"1.0.0" is the number of the initial code, which was never released. The
numbering then restarted at 0.2.0, so every 0.x version is **newer** than 1.0.0. Back up
Home Assistant, uninstall 1.0.0, then install the current version.

1.0.0 stored the keys in Home Assistant's configuration folder
(`/config/tesla_fleet/` on the host) and required write access to the **whole**
Home Assistant configuration, plus Supervisor and Home Assistant API access
that it never used.

The app now:

- stores the keys in **its own folder** (`app_config`, read-write);
- maps Home Assistant's configuration **read-only**, and its AppArmor profile
  only lets it read `tesla_fleet.key` and the legacy `tesla_fleet` folder there;
- no longer requests `hassio_api`, `homeassistant_api` or the `ssl` folder;
- requires **Supervisor 2026.07.1** or later (for `app_config`).

At every start, before the servers run, a migration step checks
`/config/tesla_fleet/` (seen read-only by the app):

- no legacy keys → nothing to do;
- the app folder has no key yet → the legacy files are copied with the key
  store transaction, compared byte for byte, and the creation date is kept
  (fingerprint unchanged: nothing to pair again);
- the same key is already in the app folder → nothing to do;
- a **different** key is already there → nothing is changed, a warning is
  logged;
- the copy fails → the app **stops** (rather than starting without your key
  and letting you generate a new one), nothing is deleted.

The legacy folder is **never modified**. Once the dashboard shows your usual
fingerprint, you can delete `/config/tesla_fleet/` yourself (File editor,
Samba, SSH). Until then it is your rollback copy: reinstalling 1.0.0 would use
it as before.

Home Assistant backups that include this app also include its folder, hence
the keys and their backups: protect your Home Assistant backups (they contain
the private key). Restoring such a backup restores the keys with the app.

## Importing an existing key pair

If your Tesla application is already registered, or a vehicle already paired,
with a key created elsewhere (for example with `openssl` following Tesla's
guide), import it instead of generating a new one: nothing has to be registered
or paired again. Dashboard → *Tesla Fleet key* → **Import an existing key**.

- **Private key (required)**: an unencrypted P-256 (`prime256v1`) key in PEM,
  PKCS#8 (`openssl genpkey`) or traditional EC format (`openssl ecparam
  -genkey`, with or without the `EC PARAMETERS` block). A key protected by a
  passphrase is refused: remove the passphrase first with
  `openssl pkey -in key.pem -out private.pem`. Other curves, RSA and Ed25519
  keys are refused (Tesla requires P-256).
- **Public key (optional)**: if given, it must be the public key of that
  private key, otherwise nothing is changed. The published public key is always
  derived from the private key.
- Files larger than 8 KB are refused.

The key is stored like a generated one (PKCS#8, `0600`) and its fingerprint is
shown: it must be the key your Tesla application was registered with.
Replacing a key asks for the same typed confirmation as a rotation and backs
the current key up first (reason *before import*), so it can be restored.
Importing the key already in use changes nothing. The private key is read by
your browser and sent only to the app through Ingress; it is never
displayed, logged, returned by the API or kept in the page.

## Changing the key, backups and restore

**Changing the key breaks your vehicle commands** until the new key is paired
with the car (Tesla app) and the new public key is published. Only regenerate
if the current key is lost or compromised. The dashboard therefore asks twice:
a warning, then you must type the first characters of the current fingerprint.
The API refuses a rotation that does not name the current key's fingerprint
(`POST /api/key/regenerate` with `{"confirm": "<fingerprint>"}`), so an old
page or a double click cannot replace a key by accident.

Before every key change or restore, the app writes a **backup** to
`keys/backups/<date>-<fingerprint>/` (folder `0700`, files
`0600`), reads it back and verifies it. If the backup cannot be written,
**nothing is changed**. The last 5 backups are kept; you can also create one
with **Back up now**.

**Restore** (dashboard → *Key backups* → *Restore*) only accepts a backup whose
private and public keys form a valid P-256 pair, backs up the current key
first, and puts the old pair back with its original creation date: the
fingerprint is identical, so a vehicle paired with that key works again as
soon as it is published.

Backups never leave the Home Assistant host through the app (no download
or public route). They are included in Home Assistant backups of this app:
protect those accordingly.

### Offline restore (app not running)

1. Stop the app.
2. In `/app_configs/<repository>_tesla_fleet_key_manager/keys/backups/`, pick the folder whose name ends
   with the fingerprint you want.
3. Copy its `private.pem` and `public.pem` over `keys/private.pem` and
   `keys/public.pem`; keep `private.pem` in mode `0600` (`chmod 600`).
4. Delete `keys/key_meta.json` (it is rebuilt from the file date).
5. Start the app: the dashboard must show state `ok` and the expected
   fingerprint. Any inconsistency is reported and nothing is published.

An encrypted export of the key (to store it outside Home Assistant) is not
provided yet; it would be a separate feature.

## Security

- `private.pem` is chmod `0600` and never served over HTTP.
- `public.pem` is served **read-only**.
- The public endpoint enforces `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.
- No authentication and no redirects on the public path (Tesla requirement).
- The dashboard only runs code shipped with the app: it is served with a strict
  `Content-Security-Policy` (`script-src 'self'`, `style-src 'self'`: no inline
  script or style, no third-party origin), and automated tests fail if an
  external script or stylesheet, or an inline style, is added.

### HTTP headers

| Header | Dashboard (8100, Ingress) | Public endpoint (8099) |
|--------|---------------------------|------------------------|
| `Content-Security-Policy` | `default-src 'self'`, `script-src 'self'`, `style-src 'self'`, `img-src 'self' data:`, `object-src 'none'`, `frame-ancestors 'self'` (Home Assistant shows it in a same-origin frame) | `default-src 'none'; frame-ancestors 'none'` |
| `X-Content-Type-Options` | `nosniff` | `nosniff` |
| `X-Frame-Options` | `SAMEORIGIN` | `DENY` |
| `Referrer-Policy` | `no-referrer` | `no-referrer` |
| `Cache-Control` | `no-store` (static files excepted) | `no-store` |
| `Cross-Origin-Resource-Policy` | `same-origin` | — |
| `Permissions-Policy` | camera, microphone, geolocation, payment, USB disabled | — |
| CORS | none | none |

Every response carries them, including errors (`403`, `404`, `413`, `500`).
`Strict-Transport-Security` belongs to your reverse proxy, which terminates HTTPS.

### Errors, logs and limits

- An unexpected error answers `500` with a short reference only
  (`{"reason": "internal_error", "error_id": "1A2B3C4D"}`, or
  `Internal error (1A2B3C4D)` on the public endpoint). The log shows the same
  reference with the details: quote it when reporting a problem.
- Invalid requests (`422`) name the invalid field but never repeat what was sent.
- The logs never contain the private key or its content: only fingerprints,
  states and error types (checked by automated tests on a full session at
  `debug` level). The public URL test logs the host name and the failure type.
- Request bodies are limited to 16 KB (`413` above) and the QR code text to
  512 characters; the dashboard API only takes small JSON objects.
- The public endpoint only answers `GET` on the Tesla path and `/health`.

### Threat model

The [security model](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/SECURITY.md) covers Internet and LAN clients, other
apps, a compromised HA administrator or host, proxy mistakes, backups,
key substitution and the software supply chain. In particular, `/health`
remains available on direct port 8099 for the Docker health check and must
be blocked by the recommended public proxy.

## Operation: start, stop and health

What happens when the app runs, and what to look for in its log:

1. **Start.** Options are read, the key folder is created (`0700`) and keys
   created by 1.0.0 are migrated if needed. Both servers are then started and
   the app waits until both answer; the log then shows
   `[info] Ready: public endpoint on :8099, dashboard on :8100`.
   If a server cannot start (port already in use, error at start-up), or if
   they do not answer within 60 seconds, the app stops with an error
   instead of running half-way.
2. **Health.** A Docker health check runs every 15 seconds inside the
   container: the public server must answer `/health` and the dashboard
   `/api/health`. It only tells whether the servers answer; it never depends
   on the key. A missing or damaged key is shown in the dashboard and does not
   make the app unhealthy. The dashboard answers `/api/health` to the
   container itself (loopback) only; every other page stays reserved to Ingress.
3. **Failure.** If one server stops on its own (crash, killed…), the log
   names it (`The public server (port 8099) exited unexpectedly`) and it is
   started again; the other one keeps running. After 3 restarts within 10
   minutes, both are stopped and the app exits with an error code: Home
   Assistant shows it as failed rather than silently half-running.
   A full or read-only disk does not stop the publication of Home Assistant's key.
4. **Stop.** On *Stop*, *Restart*, an update or a Home Assistant shutdown,
   both servers are stopped (log: `Stop requested (SIGTERM)` then `Stopped`)
   and the app exits with code `0`. A server that does not stop within
   5 seconds is killed.

**Watchdog.** Enable the *Watchdog* toggle on the app's *Info* page to let
the Supervisor restart the app automatically when it exits with an error (step 3) or
stays unhealthy (step 2). Tesla fetches the public key when you register or
pair, so an app that silently stopped would break those steps.

Log levels: `trace` and `debug` are the same for the servers (`debug`),
`notice` behaves like `info`, `fatal` like `critical`.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `Test public URL` → unreachable | Reverse proxy not forwarding the Tesla path to port 8099 | Check proxy config & reload |
| `502` / `504` on the public URL | The proxy cannot reach the app: app stopped, wrong address or port, firewall | Check that the app is started, then open `http://HA_IP:8099/health` from the LAN, then from the proxy machine; use scheme `http` in the proxy |
| `Segmentation fault` in the log, app in error | 0.6.0 only: its AppArmor profile blocked the app | Update the app |
| Check: "cannot be checked from your network" | Your local DNS gives a local address and the router has no NAT loopback | Not a failure: open the URL from outside; see [Split-horizon DNS](#split-horizon-dns) |
| "exited unexpectedly…; restarted" in the log | A server crashed and was started again | Nothing if it is rare; report the lines above it otherwise |
| `Test public URL` → wrong content | Path intercepted by another app (e.g. ACME challenge) | Ensure this location rule comes first |
| `404 Public key not generated yet` on the public URL | The Home Assistant flow has not created `config/tesla_fleet.key` yet, or no source is publishable | Complete the HA flow through region selection, then inspect the source panel; generate a pair only in explicit Standalone mode |
| App stops with "Key migration failed" | the 1.0.0 keys could not be copied | Check the log; nothing was deleted (see *Upgrading from 1.0.0*) |
| App stops with "exited unexpectedly" | one of the two servers crashed more than 3 times in 10 minutes | Read the lines above it in the log; enable the *Watchdog* to restart automatically |
| App stops with "did not answer within 60s" | the servers started but never answered (very slow storage or CPU) | Restart the app; report the log if it persists |
| *Unhealthy* in the app info | a server no longer answers `/health` | Restart the app (automatic with the *Watchdog*); report the log |
| AppArmor denial in the host log | a path the profile does not allow | Report it with the `journalctl _TRANSPORT="audit" -g apparmor` line |

### Anonymous report

**Report a problem**, at the bottom of the dashboard, prepares a text for a GitHub
issue: versions, states, stable error codes and dates. It is built from an allow list
and contains no key, fingerprint, token, VIN, domain or address. Nothing is sent: you
read it, then copy it yourself.

## Changelog

See [CHANGELOG.md](https://github.com/flowent59/Tesla-Fleet-Key-Manager/blob/main/tesla_fleet_key_manager/CHANGELOG.md).
