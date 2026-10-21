# Tesla Fleet Key Manager

Tesla Fleet Key Manager is a **Home Assistant add-on** that publishes the public
key used by Home Assistant's official Tesla Fleet integration. It provides an
Ingress dashboard to check the key, its public URL and the pairing link. Home
Assistant handles Tesla OAuth, partner registration and signed vehicle commands.

**Start here:** [Complete setup guide, from a blank Home Assistant installation to a paired vehicle](CONFIGURATION.md).

## Which key does it publish?

| Key | Owner | Who can read it? |
| --- | --- | --- |
| Private `config/tesla_fleet.key` | Home Assistant Tesla Fleet integration | Home Assistant; the add-on reads it to derive the public key. Keep it secret. |
| Public PEM | Derived by the add-on | Anyone, at the exact Tesla URL below. It cannot sign commands. |

**Home Assistant mode is recommended.** The add-on detects the Home Assistant
key in read-only mode. There is no manual private-key import in this path.
**Standalone (advanced)** creates or imports a separate pair in the add-on's own
storage. Use it only when the component signing commands uses that same private
key. See [standalone setup](CONFIGURATION.md#standalone-advanced-mode).

```text
Home Assistant Tesla Fleet (private key, OAuth, signing)
               | read-only key access
               v
Key Manager (derived public PEM) <-- HTTP :8099 <-- reverse proxy (HTTPS)
                                                ^
                                     Tesla fetches the public PEM
```

The public URL is
`https://tesla.example.com/.well-known/appspecific/com.tesla.3p.public-key.pem`.
Only that exact path should be routed to the add-on; the dashboard stays inside
Home Assistant Ingress. [Security boundaries](SECURITY.md) and
[tested proxy examples](tesla_fleet_key_manager/DOCS.md#reverse-proxy) are
documented separately.

## Requirements and installation

- Home Assistant OS with the Apps store, Home Assistant 2023.11 or newer, and
  an **amd64** or **aarch64** host.
- A verified Tesla account, a Tesla Developer application, a public domain, a
  valid HTTPS certificate and a reverse proxy that can route one exact path.
- On Home Assistant: **Settings → Apps → Install app → ⋮ → Repositories**.
  Add `https://github.com/flowent59/Tesla-Fleet-Key-Manager`.
- Open **Tesla Fleet Key Manager**, select **Install**, then **Start** and
  **Open Web UI**. The first-run “Home Assistant key missing” state is expected
  until the Tesla Fleet integration creates its key.

Follow the [numbered guide](CONFIGURATION.md) to create the Tesla application,
start the Home Assistant integration, publish the PEM at the right time, finish
registration and pair each vehicle. Enter the Tesla Client ID and Client Secret
in Home Assistant, never in this add-on.

## Project status

The code is covered by unit, HTTP, browser and reverse-proxy tests in CI.
Physical Home Assistant OS, Tesla Developer and vehicle checks are tracked in
[the real Home Assistant OS validation issue](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues/67).
Consult those issues before treating this as hardware-validated. The add-on
currently builds locally on installation; see [release status](RELEASING.md).

## More information

- [Complete setup and troubleshooting](CONFIGURATION.md)
- [Add-on options, storage and proxy details](tesla_fleet_key_manager/DOCS.md)
- [Security model](SECURITY.md)
- [Contributing and local checks](CONTRIBUTING.md)
- [MIT license](LICENSE)
