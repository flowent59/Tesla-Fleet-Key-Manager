# Releasing Tesla Fleet Key Manager

## Where the add-on image comes from

Until a release has been published **and validated**, `config.yaml` declares
no `image:`. The Home Assistant Supervisor then builds the add-on locally from
`tesla_fleet_key_manager/Dockerfile`, using the base image of `build.yaml` for
the host architecture (`amd64` or `aarch64`).

Once published, the images are:

```
ghcr.io/flowent59/tesla-fleet-key-manager-{arch}:<version>
```

where `{arch}` is `amd64` or `aarch64` and `<version>` is the `version` of
`tesla_fleet_key_manager/config.yaml`. The Supervisor pulls exactly
`<image>:<version>`, so the tag must always equal the add-on version.

## Workflows

| Workflow | Trigger | Pushes? |
| --- | --- | --- |
| `CI` (`build.yml`) | pull requests, pushes to `main`, weekly | **never** |
| `Release images` (`release.yml`) | GitHub release `vX.Y.Z` | `…-{arch}:X.Y.Z` |
| `Release images` (`release.yml`) | manual run (*Run workflow*) | `…-test-{arch}:X.Y.Z-test.<run>` |

`Release images` builds each architecture for its real platform, runs
`tests/image/smoke.sh` inside the image, and only then pushes **the image it
tested**. Building runs with `contents: read`; only the publish job receives
`packages: write`, and it does not check out or build any code. If one
architecture fails, nothing is published.

## Steps

1. Bump `version` in `tesla_fleet_key_manager/config.yaml` and move the
   `Unreleased` section of `tesla_fleet_key_manager/CHANGELOG.md` under that
   version. Merge to `main` with a green CI.
2. **Test images:** Actions → *Release images* → *Run workflow* on `main`.
   It publishes `ghcr.io/flowent59/tesla-fleet-key-manager-test-{arch}:X.Y.Z-test.<run>`.
   To try them on a **test** Home Assistant instance, use a copy of the add-on
   folder whose `config.yaml` has
   `image: "ghcr.io/flowent59/tesla-fleet-key-manager-test-{arch}"` and
   `version: "X.Y.Z-test.<run>"`.
3. **Release:** create a GitHub release with tag `vX.Y.Z` (exactly the
   `config.yaml` version, otherwise the workflow stops before building).
4. **First publication only:** GHCR creates new packages as **private**. In the
   package settings, make `tesla-fleet-key-manager-amd64` and
   `tesla-fleet-key-manager-aarch64` public, otherwise the Supervisor cannot
   pull them.
5. After checking that a real installation pulls and starts the published
   image, uncomment `image:` in `config.yaml` (and update
   `tests/test_workflows.py::test_no_phantom_image_in_config`). From then on,
   every version bump must be followed by its release, or users will get a
   pull error.

## Supported architectures

`amd64` and `aarch64`. 32-bit systems (`armv7`, `armhf`, `i386`) are deprecated
by Home Assistant and not built (see the changelog).
