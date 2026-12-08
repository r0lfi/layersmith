# Product

## Platform

web (plus a terminal client: `layersmith` CLI and TUI)

## Users

Platform, Linux and HPC administrators who build and hand over container
images, often to hosts and GPU clusters without internet access. They work
from a desktop browser most of the time, check build state from a phone, and
use the terminal client over SSH, tmux and jumphosts.

## Product Purpose

Build OCI images from templates, toolkits or an existing Dockerfile; keep
every version immutable and explainable; scan them; export them as archives
and air-gap bundles that an offline host can verify. Success: an operator can
see what is building, what failed, what is vulnerable and what has a newer
base, and act on it in a few clicks.

## Capabilities and Constraints

One backend process and one container, Podman or Docker, SQLite. Offline and
secure by default: no telemetry, no automatic downloads, every outbound
request through one guard that Strict Air-Gap Mode can restrict. No
authentication of its own: it is meant to run behind a proxy that provides
it. Open source (MIT); no private infrastructure details in the repository.

## Brand Commitments

Name "LayerSmith" (one word, capital L and S), tagline "Build container
images with purpose.", "by xnett.org". The anvil-of-layers mark and cyan
accent (`brand/`). Visual family: Ops Center (dark, neutral, dense).

## Evidence on Hand

Only data the server records: builds, scans, digests, sizes, models and disk
usage. Do not invent statistics, trends or release states it does not have.

## Product Principles

1. State first: what needs the operator comes before inventory.
2. Immutable and explainable: a version is built once and keeps what it was
   built from.
3. Offline is the normal case, not an edge case.
4. Less code, fewer dependencies, smaller attack surface.

## Accessibility & Inclusion

WCAG 2.2 AA; usable by keyboard; status never told by colour alone; the TUI
works in 16-colour and no-colour terminals.
