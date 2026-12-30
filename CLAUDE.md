# CLAUDE.md

A worker that finds videos asking for subtitles, transcribes them with
faster-whisper, optionally translates through an LLM (Ollama or an
OpenAI-compatible server), writes `.srt`/`.vtt` beside the video, and records
the outcome. A Docker image, or a package for Linux, Windows and Apple
Silicon Macs. Python 3.12. GPL-3.0-only.

`README.md` is the user entry point, `docs/` the reference; `PLAN.md`
(untracked) holds working notes.

## Modes

Chosen once, in `library.open_library`: `WATCH_DIRS` set means **folder mode**
(no Stash; `subs.<lang>` marker files carry the request, a ledger carries
"done"); else `COVE_URL` set means **Cove** (the same `subs:<lang>` tags); else
**Stash**, the default. Both together are refused in `config`. `STASH_URL`
always had a default, so unset cannot mean "no Stash". Another mode's settings
are warned about and ignored.

## Commands

Everything runs in a container; a checkout needs only Docker. `make check` is
ruff + pytest, the gate CI applies; `make pins` checks `requirements.txt`
against the image's `pip freeze`; `make smoke` runs real speech through the
image; `scripts/smoke_native.py` does that for an installed package, on every
system in `native.yml`; `make langs` regenerates `_langtable.py` (never hand-edit it).

## Layout

```
__main__.py   entry point: logging, config, privileges, HTTP server, update check, worker
__init__.py   version: the release tag via SCRIPTORIUM_VERSION, else 0.0.0
system.py     what differs outside the container: default folders, bind address
cli.py        command line and settings file of an ordinary install; the image has neither
config.py     env -> frozen dataclasses, injectable so tests need no environ
paths.py      PathMapper (Stash's path -> ours), stash_parent
privileges.py PUID/PGID: drop root before anything is written
logsetup.py   stdout + the ring buffer the status page renders
opener.py     the opener for every credentialed request; refuses cross-host redirects
stash.py      Stash GraphQL transport and queries, no policy
cove.py       Cove REST transport and queries, no policy
library.py    the seam: where work comes from, what finishing it means;
              TaggedLibrary -> StashLibrary, CoveLibrary
folder.py     FolderLibrary: marker files, the ledger
tags.py       which subs:<lang> tags exist and what they mean
langs.py      ISO 639 validation (_langtable.py is generated data)
audio.py      PyAV decoding: duration, stream choice, language-sample windows
asr.py        model cache, transcribe, cue cleaning and splitting, hallucination filter
subtitles.py  render/parse SRT and VTT, marker, provenance, atomic write
translate.py  LLM client (Ollama and OpenAI-compatible)
captions.py   what the library already has attached
outcomes.py   per-target results: done vs failed vs retry; Blocked
worker.py     the queue loop, indifferent to which library it is
status.py     state store, HTTP server: auth, JSON, POST controls
page.py       the status page's HTML, in parts that web/app.js swaps in
settings.py   the settings table on the page; secrets never leave it
web/          app.js and style.css, no build step
moansubs.py   optional lookup of a ready-made subtitle before transcribing
history.py    per-scene outcomes in STATE_DIR, served at /history
updates.py    newer-release check against GitHub; off on 0.0.0 builds
mcp_server.py `scriptorium mcp`: a client of a worker that may be elsewhere; needs the mcp extra
mcp_changes.py what it does only from a preview or when MCP_ALLOW names it
healthcheck.py  what the image's HEALTHCHECK runs
```

`worker.py` knows nothing of Stash, Cove or folders: a library implements the
contract in `library.py`'s docstring, and every scene is shaped like Stash's,
so `produce()` has no per-mode branch. A cue is a plain `(start, end, text)`
tuple; there is no Cue class.

## Read before you change

These notes hold what tests and docs do not say: constraints of Stash, Cove, Whisper and
file systems that fail silently. Read the one for the area first, and add to it, not
here, when you learn another.

| Changing | Read |
|---|---|
| `folder.py`, markers, the ledger, `REGENERATE` in folder mode | [docs/dev/folder-mode.md](docs/dev/folder-mode.md) |
| `stash.py`, `cove.py`, `library.py`, `captions.py`, `paths.py`, `tags.py`, `moansubs.py` | [docs/dev/libraries.md](docs/dev/libraries.md) |
| `worker.py`, `outcomes.py`, `status.py`, `history.py`, retries, start-up and stopping | [docs/dev/worker.md](docs/dev/worker.md) |
| `asr.py`, `audio.py`, `translate.py`, `subtitles.py`, `langs.py` | [docs/dev/subtitles.md](docs/dev/subtitles.md) |
| `cli.py`, `system.py`, packaging, `mcp_server.py`, `mcp_changes.py` | [docs/dev/native-and-mcp.md](docs/dev/native-and-mcp.md) |

## Always

- Never overwrite a subtitle that may be somebody's own. Ours carry the marker, or are
  listed in the ledger; anything unclear counts as theirs.
- A request the worker cannot honour must end as failed, not done. A fault of the worker
  or a mount (a model that will not load, a dropped share) must not tag or record
  anything: it stops the poll.
- An unreadable or empty folder is not a deleted library.
- Caption suffixes are bare ISO 639 codes: `.pt-BR.srt` never attaches, with no error.
- Requests with a credential go through `opener.OPENER`; keys never reach a log, the
  page or an answer.
- What [docs/stability.md](docs/stability.md) promises changes only in a major version.

## Testing

No network or model downloads. A failing `test_provenance_fixtures.py` means the wire format
changed and every consumer needs updating.

The suite has repeatedly passed while the thing was broken. **After changing
anything that writes a file or talks to Stash or Cove, run it for real**: a
stub Stash plus `MODEL=tiny RUN_ONCE=1`; for Cove a disposable server (cove-go's
`dev/`) and a video with speech; folder mode needs no stub
(`WATCH_DIRS=/media WATCH_MIN_AGE=0 MODEL=tiny RUN_ONCE=1`, then read the ledger).

## Conventions

- Documentation goes in `.md` files, not comment blocks; comment only the
  non-obvious *why*, briefly. No "phase" language in commits or docs.
- Commit messages: imperative subject, then prose naming what was wrong and
  why the fix is shaped as it is. Commits made by Claude end with a blank line
  and `Co-Authored-By: Claude <model> <noreply@anthropic.com>`; this repo
  requires it.
- A new config value needs `config.py`, the env alias test, and the table in
  `docs/configuration.md`.
- Backward compatibility matters; people are running this. `OVERWRITE` still
  means `REGENERATE=always`; `REQUEST_TAGS` at the old default
  (`tags.HISTORIC_DEFAULT`) is treated as copied, not chosen.
- Match the sibling repos (`../fss`, `../Custodian`): exact-pinned Actions, justified
  lint exclusions.

## Provenance marker

`MARKER` (`[scriptorium]`) in `subtitles.py` is a wire contract with moansubs,
which parses it out of ingested subtitles (`spec/provenance/`). A consumer must
know a marker before a release emits it, so the rename could not just swap the
string: `OLD_MARKER = "[stash-subs]"` stays recognised by `looks_generated()`
and `without_marker()` forever, and moansubs detects both. The provenance
JSON's `tool` is `"scriptorium"`; its shape did not change. The
`ANNOTATE_SIDECAR=1` file moved from `.stash-subs.json` to `.scriptorium.json`;
nothing reads it back, so no dual-suffix glob is needed.

## Releasing

Tag `vX.Y.Z`; there is no version to bump (`CONTRIBUTING.md` has the
commands). The tag becomes the `VERSION` build arg, then `SCRIPTORIUM_VERSION`;
`__init__._resolve()` accepts it only if it looks like a version, and
`release.yml` checks the shape first, since a tag that is not `vX.Y.Z` would
publish an image tagged `0.8` whose subtitles all claim `0.0.0`.

Anything with no release tag (dev images, `make image`, the suite) reports
`0.0.0`, deliberately: the version is baked into every subtitle's provenance
and outlives the container. `docker/metadata-action` strips the `v`, so release
notes use `${GITHUB_REF_NAME#v}`, not `github.ref_name`. `docker-dev.yml`
publishes `master` and `sha-<short>` images for trying a change on a real Stash.

## Settled, don't re-litigate

- **Go rewrite**: whisper.cpp is ~3x slower than CTranslate2 int8 on CPU, the
  Go bindings are unmaintained, and it loses the progress bar.
- **Batched decoding** (`BatchedInferencePipeline`): measured 2026-12-22, 5%
  faster with turbo on CPU, clearly worse text, 70% more memory. It also uses
  only the first temperature, dropping the retry ladder.
- **Single-file binaries**: the package and the image are what is shipped. Unsigned
  ones are blocked or warned about on Windows and Mac, and signing costs money.
- **Stash plugin**: exec plugins run inside Stash and cannot reach a separate
  worker. Tags are the trigger.
- **YAML config**: env vars are the Docker-native interface.
