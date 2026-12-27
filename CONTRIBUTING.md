# Contributing

## Cutting a release

The tag is the version. There is nothing to bump: `pyproject.toml` stays at
`0.0.0`, and only a release build learns its number, from the tag. In
[CHANGELOG.md](CHANGELOG.md), rename **Unreleased** to `## v0.8.0 (YYYY-MM-DD)`,
commit that, then tag and push:

```bash
git tag -a v0.8.0 -m "v0.8.0"
git push origin v0.8.0
```

Pushing the tag runs [`.github/workflows/release.yml`](.github/workflows/release.yml):

- **`version`** checks the tag has the shape `vX.Y.Z` and fails the release
  if it does not. The tag reaches the image as the `VERSION` build arg and is
  baked into every generated subtitle's provenance and shown on the status
  page. A tag that is not a version would not fail anything further on — it
  would publish an image tagged `0.8` whose subtitles all claim `0.0.0`. It
  also fails without a section for the tag in `CHANGELOG.md`.
- **`native`** builds the package with that version, then installs it and
  transcribes real speech on Linux, Windows and macOS. Nothing is published
  if one of them fails.
- **`docker`** builds, attests and publishes the image to `ghcr.io`.
- **`pypi`** publishes the package as
  [`anastylosis-scriptorium`](https://pypi.org/project/anastylosis-scriptorium/).
  PyPI trusts this workflow directly, so there is no token: the project's
  *Publishing* page there names the owner `Anastylosis`, the repository
  `Scriptorium`, the workflow `release.yml` and the environment `publish`. A
  version can never be uploaded twice, not even after deleting it.
- **`notes`** publishes the GitHub release: the changelog's section, how to
  install on each system, the package with its checksum and attestation, and the
  image reference.

Anything built without a release tag — dev images, a local `make image`, the
test suite — reports `0.0.0`. That is deliberate: a dev image used to stamp
whatever number the last release had left in the source.

There is no approval gate. With the tag as the only copy of the version
there is no second value to drift from it, and the `version` job catches a
malformed tag on every push, unlike the sibling repos whose gates exist
because CI cannot run their live-service smoke tests.

## Tests

```sh
make check   # lint (ruff) and test (pytest) — the same gate CI applies
make test    # tests only
make lint    # ruff check only
```

Everything runs in a container (`python:3.12-slim`), so a checkout needs
nothing installed but Docker.

`make smoke` builds the image and runs it on synthesised speech with the
`tiny` model, checking the subtitle and ledger it leaves behind; the suite
never loads a model, so this is what covers dependency bumps. Set
`SMOKE_MODELS` to a directory to reuse the downloaded model between runs.
