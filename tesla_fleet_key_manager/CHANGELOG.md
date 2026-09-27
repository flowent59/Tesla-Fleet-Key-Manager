# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Automated test suite (`pytest`) covering key storage, both HTTP servers,
  translations and add-on manifests; development commands documented in the README.

### Changed
- CI: Ruff is now blocking, tests run on every pull request, and the Docker
  image is built for every declared architecture with an independent status.
- Docker image: depend on plain `uvicorn` instead of `uvicorn[standard]`; the unused
  extras (`watchfiles`, `httptools`) have no wheel for armv7/armhf/i386 and broke
  those builds.

## [1.0.0] - 2024

### Added
- 🎉 Initial release.
- Automatic EC `prime256v1` key pair generation & persistence to `/config/tesla_fleet/`.
- Public HTTP server on port 8099 serving `/.well-known/appspecific/com.tesla.public-key.pem`.
- Home Assistant ingress dashboard with key status, fingerprint, copy/download actions.
- One-click public URL verification (HTTP 200 + PEM content match).
- QR code generation with large modal view and copy-link action.
- Multilingual UI with 🇬🇧 English and 🇫🇷 French translations.
- Integrated reverse-proxy guide for Nginx, Traefik and Caddy.
- AppArmor profile and strict file permissions for the private key.