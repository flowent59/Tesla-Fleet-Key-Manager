# Releasing Tesla Fleet Key Manager

## Where the app image comes from

Until a release has been published **and validated**, `config.yaml` declares
no `image:`. The Home Assistant Supervisor then builds the app locally from
`tesla_fleet_key_manager/Dockerfile`, whose `FROM` is a multi-arch Home
Assistant base image (there is no `build.yaml`: the Supervisor no longer uses
it since 2026.04).

Once published, the image is a **multi-arch manifest** (the form recommended
by Home Assistant, no `{arch}` placeholder):

```
ghcr.io/flowent59/tesla-fleet-key-manager:<version>
```

with the per-architecture images also tagged `<version>-amd64` and
`<version>-aarch64`. `<version>` is the `version` of
`tesla_fleet_key_manager/config.yaml`: the Supervisor pulls exactly
`<image>:<version>`, so the tag must always equal the app version.

## Workflows

| Workflow | Trigger | Pushes? |
| --- | --- | --- |
| `CI` (`build.yml`) | pull requests, pushes to `main`, weekly | **never** |
| `Release images` (`release.yml`) | GitHub release `vX.Y.Z` | `…:X.Y.Z` (+ `-amd64`, `-aarch64`) |
| `Release images` (`release.yml`) | manual run (*Run workflow*) | `…-test:X.Y.Z-test.<run>` |

After a merge, `CI` on `main` skips its jobs when a pull request run already
passed on exactly the same files; the run summary links to it. Otherwise (`main`
had moved, direct push) everything runs.

`Release images` builds each architecture for its real platform, runs
`tests/image/smoke.sh` inside the image, and only then pushes **the image it
tested**, then assembles the multi-arch manifest. Building runs with
`contents: read`; only the publish job receives `packages: write`, and it does
not check out or build any code. If one architecture fails, nothing is
published.

## Version numbers

The first release will be **0.7.0** or a later 0.x version (0.2.0 to 0.6.1
were never published). Versions stay below 1.0.0 until the manual
tests in [TESTS_MANUELS.md](TESTS_MANUELS.md) have passed on a real Home
Assistant, a public domain and a vehicle; below 1.0.0, a minor version may
contain breaking changes. The version is written in `config.yaml`,
`app/__init__.py` and `app/constants.py` (`tests/test_manifests.py` checks that
they match). The initial code was numbered 1.0.0 but never released: do not
create a `v1.0.0` tag for it.

## Steps

1. Bump the version (see above) and move the
   `Unreleased` section of `tesla_fleet_key_manager/CHANGELOG.md` under that
   version. Merge to `main` with a green CI.
2. **Test images:** Actions → *Release images* → *Run workflow* on `main`.
   It publishes `ghcr.io/flowent59/tesla-fleet-key-manager-test:X.Y.Z-test.<run>`.
   To try it on a **test** Home Assistant instance, use a copy of the app
   folder whose `config.yaml` has
   `image: "ghcr.io/flowent59/tesla-fleet-key-manager-test"` and
   `version: "X.Y.Z-test.<run>"`. Then run the manual tests
   ([TESTS_MANUELS.md](TESTS_MANUELS.md)) and record the results in the issues.
3. **Release:** create a GitHub release with tag `vX.Y.Z` (exactly the
   `config.yaml` version, otherwise the workflow stops before building).
4. **First publication only:** GHCR creates new packages as **private**. In the
   package settings, make `tesla-fleet-key-manager` (and the `-test` package if
   you test from another machine) public, otherwise the Supervisor cannot pull
   it.
5. After checking that a real installation pulls and starts the published
   image, uncomment `image:` in `config.yaml` (and update
   `tests/test_workflows.py::test_no_phantom_image_in_config`). From then on,
   every version bump must be followed by its release, or users will get a
   pull error.

## Supported architectures

`amd64` and `aarch64`. 32-bit systems (`armv7`, `armhf`, `i386`) are deprecated
by Home Assistant and not built (see the changelog).
