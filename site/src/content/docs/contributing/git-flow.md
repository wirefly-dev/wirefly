---
title: Git flow and releases
description: Branches, versions, and what a release publishes.
---

## Branches

Wirefly follows git flow:

- **`develop`** is where work comes together.
- Work happens on a **`feature/<name>`** branch, started from `develop`, merged back into it.
- **`main`** only moves on releases.

Open pull requests against `develop`.

## Versions

Until 1.0, each release raises the middle number: 0.3.0, 0.4.0, 0.5.0… The version is in
`backend/pyproject.toml`, `backend/src/wirefly/__init__.py`, `frontend/package.json` and `site/package.json`.

## A release

`develop` is merged into `main` and tagged `vX.Y.Z`. The tag publishes:

- the **Docker image** `ghcr.io/wirefly-dev/wirefly:X.Y.Z` (and `latest`), for `amd64` and `arm64`;
- the **GitHub release**, with notes generated from the changes, the **desktop app** builds and a
  `SHA256SUMS` file;
- **this site**, rebuilt from the tagged code.

Pushes to `develop` and pull requests build the image and the site too, without publishing them: a change
that breaks either is caught before the release.
