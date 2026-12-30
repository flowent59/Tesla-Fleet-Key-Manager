# Tesla Fleet Key Manager

Tesla Fleet Key Manager is a **Home Assistant app** that publishes the public
key used by Home Assistant's official Tesla Fleet integration. It provides an
Ingress dashboard to check the key, its public URL and the pairing link. Home
Assistant handles Tesla OAuth, partner registration and signed vehicle commands.

**Start here:** [Complete setup guide, from a blank Home Assistant installation to a paired vehicle](CONFIGURATION.md).
App already installed? [Open its page in my Home Assistant](https://my.home-assistant.io/redirect/supervisor_ingress/?addon=6a59c99e_tesla_fleet_key_manager) to follow the steps.

## Which key does it publish?

| Key | Owner | Who can read it? |
| --- | --- | --- |
| Private `config/tesla_fleet.key` | Home Assistant Tesla Fleet integration | Home Assistant; the app reads it to derive the public key. Keep it secret. |
| Public PEM | Derived by the app | Anyone, at the exact Tesla URL below. It cannot sign commands. |

**Home Assistant mode is recommended.** The app detects the Home Assistant
key in read-only mode. There is no manual private-key import in this path.
**Standalone (advanced)** creates or imports a separate pair in the app's own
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
Only that exact path should be routed to the app; the dashboard stays inside
Home Assistant Ingress. [Security boundaries](SECURITY.md) and
[tested proxy examples](tesla_fleet_key_manager/DOCS.md#reverse-proxy) are
documented separately.

## Requirements and installation

- Home Assistant OS with the Apps store, Supervisor 2026.07.1 or newer, and
  an **amd64** or **aarch64** host.
- A verified Tesla account, a Tesla Developer application, a public domain, a
  valid HTTPS certificate and a reverse proxy that can route one exact path.
- On Home Assistant: **Settings → Apps → Install app → ⋮ → Repositories**.
  Add `https://github.com/flowent59/Tesla-Fleet-Key-Manager`, or use this button:

  [![Add app repository to my Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fflowent59%2FTesla-Fleet-Key-Manager)
- Open **Tesla Fleet Key Manager**, select **Install**, then **Start** and
  **Open Web UI**. The first-run “Home Assistant key missing” state is expected
  until the Tesla Fleet integration creates its key.

Follow the [numbered guide](CONFIGURATION.md) to create the Tesla application,
start the Home Assistant integration, publish the PEM at the right time, finish
registration and pair each vehicle. Enter the Tesla Client ID and Client Secret
in Home Assistant, never in this app.

## Project status

The code is covered by unit, HTTP, browser and reverse-proxy tests in CI.
The complete path, up to controlling a vehicle from Home Assistant, worked on a first
real installation on 29 December 2026 (0.6.1, NPMplus, dedicated hostname). The remaining
checks (backup and restore, AppArmor details, other setups) are listed in
[TESTS_MANUELS.md](TESTS_MANUELS.md) and tracked in
[this issue](https://github.com/flowent59/Tesla-Fleet-Key-Manager/issues/67), so the app
stays marked as experimental. The app
currently builds locally on installation; see [release status](RELEASING.md).

## More information

- [Complete setup and troubleshooting](CONFIGURATION.md)
- [App options, storage and proxy details](tesla_fleet_key_manager/DOCS.md)
- [Security model](SECURITY.md)
- [Contributing and local checks](CONTRIBUTING.md)
- [MIT license](LICENSE)
