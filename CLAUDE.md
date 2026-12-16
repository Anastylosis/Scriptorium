# CLAUDE.md

A worker that watches a Stash library for scenes tagged `subs:<lang>`,
transcribes them with faster-whisper, optionally translates via Ollama, writes
subtitles beside the video, and swaps the tag for `subs:done` / `subs:failed`.

With `WATCH_DIRS` set and no Stash, it watches a mount instead: `subs.<lang>`
marker files carry the request and a ledger carries `subs:done`. With
`COVE_URL` set, the same tags come from a Cove server instead of Stash.

Docker only. Python 3.12. GPL-3.0-only. `README.md` is the short user entry
point and `docs/` the user reference; `PLAN.md` (untracked) holds working
notes.

## Commands

Everything runs in a container; a checkout needs only Docker.

```sh
make check    # ruff + pytest, the same gate CI applies
make image
make pins     # requirements.txt must equal `pip freeze` in the built image
make langs    # regenerate scriptorium/_langtable.py (generated, don't hand-edit)
make smoke    # real speech through the built image, MODEL=tiny; CI runs it too
```

## Layout

```
__main__.py   entry point: logging, config, HTTP server, worker
config.py     env -> frozen dataclasses, injectable so tests need no environ
paths.py      PathMapper: Stash's view of a path -> ours
logsetup.py   stdout + the ring buffer the status page renders
stash.py      GraphQL transport and queries, no policy
cove.py       Cove REST transport and queries, no policy
library.py    the seam: where work comes from, what finishing it means;
              StashLibrary and CoveLibrary
folder.py     the Stash-less library: marker files, the ledger
tags.py       which subs:<lang> tags exist and what they mean
langs.py      ISO 639 validation
audio.py      PyAV decoding: duration, language-sample windows
asr.py        model cache, transcribe, hallucination filter
subtitles.py  render SRT/VTT, parse, annotate, atomic write
translate.py  Ollama client
captions.py   what Stash already has attached
outcomes.py   per-target results; decides done vs failed, and rescan
worker.py     the queue loop, indifferent to which library it is
status.py     state store, status page, POST controls
updates.py    newer-release check against GitHub; skipped on 0.0.0 builds
history.py    per-scene outcomes appended to STATE_DIR, served at /history
privileges.py PUID/PGID: drop root before anything is written
```

A cue is a plain `(start, end, text)` tuple. There is no Cue class.

## Folder mode

- `WATCH_DIRS` is the switch, not a missing `STASH_URL`: that has always had a
  default, so unset cannot mean "there is no Stash". Both set is refused.
- `FolderLibrary` synthesises the `captions` list from the subtitles on disk,
  in Stash's shape. That is why `produce()` has no branch for folder mode —
  the "already covered by `foo.eng.srt`" reasoning and `REGENERATE` work
  unchanged on both sides.
- The ledger is `subs:done`. Disk alone cannot be: an `auto` request has no
  destination filename until the detector has run, so every poll would reload
  the model and listen to every file again, and a file with no speech would be
  retried forever.
- The ledger records the stat taken **when the job was queued**, not a fresh
  one at the end. A file that changed during a two-hour transcription has not
  been done, and recording the new mtime buries the new content forever.
- An entry stops counting when the requested languages grow, so `touch
  subs.es` in a finished directory re-opens every video in it.
- The ledger forgets a file only when its root produced **at least one video
  that poll**. An unmounted directory reads as an empty one rather than an
  error, and pruning on that would re-transcribe a library because its NFS
  server blinked.
- An `invisible` result (the file was gone by the time the worker opened it)
  is never ledgered. `guards_mount` is off here, so `finish()` would record
  `failed` with the queue-time stat, which matches again when the mount
  returns and buries the file for good.
- A changed video re-queues with `stale`: the files its previous ledger entry
  wrote. The worker redoes those that still carry our marker whatever
  `REGENERATE` says, since under `never` they would be skipped as "exists" and
  the subtitle of the old content would stay, forgotten by the ledger.
- `outcomes.Scene.wrote` exists because the ledger cannot reconstruct what
  landed from the target list: the salvaged source transcript is written
  under a language nobody asked for, by a target that then failed.
- `produce()` excludes its own destinations from the "already covered by
  another spelling" check. Reading the caption list off the disk we write to
  otherwise makes every file we wrote cover itself, and `REGENERATE=if-ours`
  a setting that can never fire.

## Stash constraints

These cause silent failures, not errors:

- Caption suffixes must be a **bare** ISO 639 subtag. `.pt-BR.srt` fails
  Stash's `ParseBase`, so it is read as part of the filename and the caption
  never attaches — file written, player empty, nothing logged. Hence
  `langs.is_caption_suffix`.
- `.srt` and `.vtt` only. A caption with no language suffix is filed as `"00"`
  and must never compare equal to a real code.
- `metadataScan` is only needed for a **new** (language, extension) pair, and
  Stash keys a caption on the **literal** suffix: a listed `eng/srt` does not
  register our `foo.en.srt`. `captions.registered` is therefore exact, while
  `existing_file` keeps the equivalence for "already covered". Cove stores the
  literal `languageCode` too.
- Stash's `AssociateCaptions` matches a caption to every video whose path
  starts with the caption's name minus language and extension, so
  `foo.mkv.en.srt` matches nothing and `foo.en.srt` serves `foo.mp4` and
  `foo.mkv` alike. No spelling gives a second video of the same stem its own
  caption, hence `subtitles.stem_rival`: the later-sorting video is refused
  (`UNSUPPORTED`) when it would write. Cove's matching was not tested; it is
  assumed to behave the same, as its caption suffix parsing does.
- A caption attaches only when a scan **walks the subtitle file itself**.
  `task_scan.go` rejects `.srt`/`.vtt` in the scan filter and calls
  `AssociateCaptions` from that rejection branch; `scene.ScanHandler` only
  *cleans* captions, it never attaches them. So a scan must be given the
  **parent directory**. Scanning the video's own path — which is what the
  per-scene Rescan button in the UI does — never reaches the sidecar and
  silently does nothing.
- An unknown GraphQL field fails the **whole query**. Anything
  schema-dependent needs a startup probe with a fallback — see
  `Client.probe_captions`.
- `sceneUpdate` replaces the entire tag list. Re-read tags immediately before
  writing; never write back a poll-time snapshot.
- Whisper knows 100 languages, Stash accepts far more. `is_caption_suffix` and
  `whisper_supports` are separate predicates on purpose.

## Cove constraints

Checked on Cove 1.8.0 (`cove.TESTED_VERSION`):

- A new caption attaches only on `POST /api/videos/{id}/rescan`. A directory
  scan (`/api/metadata/scan`) does **not** attach it to an existing video,
  defers a fresh file as "unsettled", and imports the `.srt`/`.vtt` as a
  separate Text item. Never use the directory scan. That is why
  `CoveLibrary.parent_of` returns the **video id**: the worker's per-key
  batching then flushes one rescan per video, straight after it, which the
  `remaining` counter already does when each key has one scene.
- A user's own library scan imports our subtitles as Text items. That is
  Cove's behaviour; it is documented, not worked around.
- List results (`/api/videos/find`) carry `tagIds` but an empty `tags`, and
  **no captions**. `poll()` re-reads each queued video with a GET; skipping it
  turns off the "already covered by `foo.eng.srt`" check silently.
- GETs are cached for ~1 s and writes do not evict: every GET carries a random
  `_cg` query key.
- An unknown `sort` key is accepted and silently means `updated_at`, which
  `finish()` changes mid-queue. `path` is honoured; there is nothing to fall
  back to, so there is no fallback.
- Ids are ints on the wire. Everything leaving `cove.py` and `scene_from_video`
  is a string, because the plan matches request tags by id; an int that never
  equals its string makes every request look like nothing asked for.
- `GET /api/system/status` is anonymous, so bootstrap also makes an
  authenticated call. A token without file-read permission gets **blank
  paths**, which map to `.`, which exists: the mount guard would never fire,
  so bootstrap and `poll()` refuse them.
- Tag names are unique case-insensitively and share a namespace with aliases;
  a create answers 409 on either. The `name` filter is a case-insensitive
  substring, so lookups page through and compare here.
- `POST /api/videos/bulk` with `tagMode` add/remove merges on the server and
  answers `{"updated": 0}` for a missing video. `finish()` adds done/failed
  first, then removes the request: a failure between them leaves the request
  visible, not the video untagged.
- A caption suffix is parsed like Stash's (`.pt-BR.srt` is `"00"`), so
  `is_caption_suffix` and `captions.UNKNOWN` carry over unchanged.

## Don't "simplify" these

- `whisper_translates()` substring-tests for `"turbo"`. Turbo returns
  **source-language text** for `task="translate"` without erroring — this is
  the only thing stopping Spanish audio landing in `.en.srt`.
- `clean()` consumes segments lazily; that iteration *is* the progress bar.
  Progress fires before filtering so it doesn't stall through junk.
- `condition_on_previous_text=False` and the temperature ladder are
  anti-hallucination measures.
- `metadata_scan` takes the **Stash-side** path, not the mapped local one.
- The rescan flush is keyed on **how many scenes a directory has left**,
  not on the path changing between scenes. `sort: "path"` is an
  optimisation the fallback drops, and on an id-sorted queue a directory
  comes back dozens of times — flushing on every change is most of the way
  back to a job per scene.
- A failed rescan request stays in `pending` for the next flush (Cove drops a
  404): the scene is already tagged done, so nothing else would ever ask the
  library to look at the caption again.
- The done/failed tag ids are re-resolved in every `refresh_plan`, not once at
  startup: a `subs:done` deleted or merged while running otherwise fails every
  `finish()`, and the whole queue is redone each poll until a restart.
- `start_http()` runs before tag setup and the model pull, so the page is up
  during a multi-gigabyte download.
- The salvage write happens **before** the LLM call.
- `write()` keeps a per-scene record of destinations. The salvage write
  and `subs:<src>` as a target both claim the source-language file; the
  **second** one is dropped. Dropping the salvage instead would lose the
  transcript when the LLM dies and the source is not itself a target.
- The annotation is applied **inside the writer** — that is what guarantees
  the translator can never be handed the marker.
- Request tags are matched by **id** against the plan the query used. Matching
  by name makes a tag created mid-transcription either lose the request or
  reprocess the scene forever.
- `logsetup`'s ring buffer owns a lock separate from the status store. Never
  log while holding the status lock.
- `audio._resample` copies each chunk; `to_ndarray()` is a view into a buffer
  that is freed with the frame.
- `translate.py` raises rather than falling back to the source text. A line
  the LLM will not translate fails the target; substituting the original put
  Japanese in `.en.srt` on a scene marked done.
- `write()` asks `should_write` **per format**. Deciding once for the target
  overwrote a hand-made `.srt` whenever the `.vtt` beside it was missing.
- The SIGTERM handler raises `SystemExit` and does not log: the signal can
  land while the main thread holds the ring buffer's lock. `Worker.run`'s
  `finally` is what flushes the pending rescans.
- A path that is not visible is tagged failed only while **another scene from
  the same poll is visible right now**. Without that evidence nothing is
  tagged and the poll stops: a wrong `PATH_TO` or a dropped mount used to
  turn the whole queue into `subs:failed`.
- A model that will not load (`asr.ModelLoadError`) and a destination
  directory the worker cannot write to are `outcomes.Blocked`: they stop the
  poll like the mount guard instead of tagging each scene failed, since
  neither is about the scene. `_attempt` re-raises them rather than turning
  them into a per-target error. The writability check is skipped when every
  target is already on disk.
- `translate.is_transient` is the one place that decides a failure is worth
  retrying, and it is only asked about the LLM call. A retried scene skips
  `finish()` but still queues its rescan; the backoff lives in memory.
- `clean(words=...)` takes the setting as a flag and never sniffs `.words`,
  so output with `WORD_TIMESTAMPS` off cannot change.
- `MAX_CUE_CHARS` is 84 terminal **columns** (`asr._cols`: East Asian Wide and
  Fullwidth count two), so a 54-character Japanese segment splits. Latin
  splits are byte-for-byte what character counting gave.
- The reading-speed cap and the proportional split of long segments apply
  only to cues **without** word timings. Word-timed ends are real, so a held
  note keeps its length; and the split's span is bounded by twice the text's
  reading time, or a stretched end drags every later piece with it.
- `History.load()` runs after `bootstrap()`, which is what creates
  `STATE_DIR` in folder mode. History never fails a scene or startup.
- The faster-whisper import is lazy inside `Models.get()`, which is why the
  suite runs in seconds with no inference stack.

## Testing

716 tests, ~7s, no network or model downloads. Audio tests synthesise real
media with PyAV; everything else uses fakes at the real seams.

The suite has repeatedly passed while the thing was broken. **After changing
anything that writes a file or talks to Stash or Cove, run it** — a stub Stash
plus `MODEL=tiny RUN_ONCE=1` gives a full end-to-end pass in seconds. For Cove,
use a disposable Cove server (cove-go's `dev/` builds one) with `--network host`, `COVE_URL`,
`COVE_API_TOKEN` and a video that has speech in it. Folder mode needs no stub
at all: a directory with a video in it, `WATCH_DIRS=/media
WATCH_MIN_AGE=0 MODEL=tiny RUN_ONCE=1`, and the ledger to read afterwards.

## Conventions

- Documentation goes in `.md` files, not comment blocks. Comment the
  non-obvious *why*; don't narrate what the code says.
- No "phase" language in commits or docs.
- Commit messages: imperative subject, then prose naming what was wrong and
  why the fix is shaped as it is.
- A new config value needs `config.py`, the env alias test, and the table in
  `docs/configuration.md`.
- Backward compatibility matters; people are running this. `OVERWRITE` still
  means `REGENERATE=always`, and `REQUEST_TAGS` at the old shipped default is
  treated as copied rather than chosen.
- Match the sibling repos (`../fss`, `../Custodian`): exact-pinned Actions,
  justified lint exclusions.

## Provenance marker

`MARKER` in `subtitles.py` is a wire contract with moansubs, which parses it
out of subtitle files it ingests. Any node consuming provenance must know a
marker string before a release emits it, so renaming the project could not
just swap the string: `OLD_MARKER = "[stash-subs]"` (this project's name
before the Anastylosis move) stays recognised by `looks_generated()` and
`without_marker()` forever, alongside the current `MARKER = "[scriptorium]"`.
moansubs already does dual-marker detection on its side. The provenance
JSON's `tool` field changed to `"scriptorium"`; the shape
(`tool`/`version`/`asr_model`/`mt_model`/`src`/`dst`/`generated`) did not.

The optional sidecar (`ANNOTATE_SIDECAR=1`) moved from `.stash-subs.json` to
`.scriptorium.json` for new writes. Nothing in this codebase reads a sidecar
back — it is a write-only convenience file — so there is no dual-suffix glob
to maintain here, unlike the marker.

## Releasing

Tag `vX.Y.Z`. That is the whole procedure — there is no version to bump.

The tag reaches the image as the `VERSION` build arg, the Dockerfile turns it
into `SCRIPTORIUM_VERSION`, and `__init__._resolve()` accepts it only if it
looks like a version. `release.yml` checks the tag's shape before building,
because a tag that is not `vX.Y.Z` would not fail anything — it would publish
an image tagged `0.8` whose subtitles all claim `0.0.0`.

Anything with no release tag behind it reports `0.0.0`: dev images, a local
`make image`, the suite. That is deliberate. The version is baked into every
subtitle's provenance and outlives the container, and a dev image used to
stamp whatever number the last release had left in the source.

`docker/metadata-action` strips the `v`: git tag `v0.7.1`, image tag `0.7.1`.
Release notes must use the stripped form (`${GITHUB_REF_NAME#v}` in
`release.yml`), not `github.ref_name`.

`docker-dev.yml` publishes `master` and `sha-<short>` images for trying a
change on a real Stash before cutting a version.

## Settled, don't re-litigate

- **Go rewrite** — whisper.cpp is ~3x slower than CTranslate2 int8 on CPU, the
  Go bindings are unmaintained, and it loses the progress bar.
- **Standalone binaries** — Docker only, owner's decision.
- **Stash plugin** — exec plugins run inside the Stash container and cannot
  reach a separate worker. Tags are the trigger.
- **YAML config** — env vars are the Docker-native interface.
