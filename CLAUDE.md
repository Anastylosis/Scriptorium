# CLAUDE.md

A worker that finds videos asking for subtitles, transcribes them with
faster-whisper, optionally translates through an LLM (Ollama or an
OpenAI-compatible server), writes `.srt`/`.vtt` beside the video, and records
the outcome. Docker only. Python 3.12. GPL-3.0-only.

`README.md` is the short user entry point, `docs/` the user reference
(`configuration.md` holds the settings table). `PLAN.md` (untracked) holds
working notes.

## Modes

Chosen once, in `library.open_library`:

- `WATCH_DIRS` set: **folder mode**. No Stash; `subs.<lang>` marker files carry
  the request and a ledger carries "done".
- else `COVE_URL` set: **Cove**. Same `subs:<lang>` tags, read from Cove.
- else **Stash**, the default.

`WATCH_DIRS` with `COVE_URL` is refused in `config`. The switch is
`WATCH_DIRS`, not a missing `STASH_URL`: that always had a default, so unset
cannot mean "no Stash". Settings of the other modes are warned about and
ignored (`ignored_stash_settings`, the `COVE_API_TOKEN`/`STASH_API_KEY` warnings).

## Commands

Everything runs in a container; a checkout needs only Docker.

```sh
make check    # ruff + pytest in python:3.12-slim, the gate CI applies
make fmt      # ruff format
make image
make pins     # requirements.txt must equal `pip freeze` in the built image
make langs    # regenerate scriptorium/_langtable.py (generated, never hand-edit)
make smoke    # real speech through the built image, MODEL=tiny; CI runs it too
```

## Layout

```
__main__.py   entry point: logging, config, privileges, HTTP server, update check, worker
__init__.py   version resolution: tag -> SCRIPTORIUM_VERSION, else 0.0.0
config.py     env -> frozen dataclasses, injectable so tests need no environ
paths.py      PathMapper (Stash's path -> ours), stash_parent
privileges.py PUID/PGID: drop root before anything is written
logsetup.py   stdout + the ring buffer the status page renders
opener.py     the urllib opener every credentialed request uses; refuses cross-host redirects
stash.py      Stash GraphQL transport and queries, no policy
cove.py       Cove REST transport and queries, no policy
library.py    the seam: where work comes from, what finishing it means;
              TaggedLibrary -> StashLibrary, CoveLibrary
folder.py     FolderLibrary: marker files, the ledger
tags.py       which subs:<lang> tags exist and what they mean
langs.py      ISO 639 validation; _langtable.py is its generated data
audio.py      PyAV decoding: duration, stream choice, language-sample windows
asr.py        model cache, transcribe, cue cleaning and splitting, hallucination filter
subtitles.py  render/parse SRT and VTT, annotation marker, provenance, atomic write
translate.py  LLM client (Ollama and OpenAI-compatible)
captions.py   what the library already has attached
outcomes.py   per-target results; decide done vs failed vs retry; Blocked
worker.py     the queue loop, indifferent to which library it is
status.py     state store, status page, POST controls
history.py    per-scene outcomes in STATE_DIR, served at /history; never fails a scene
updates.py    newer-release check against GitHub; log and page only; off on 0.0.0 builds
```

Also: `spec/provenance/` (wire-format spec and fixtures consumed by moansubs),
`scripts/` (`gen_langs.py`, `smoke.sh`), `docker-compose.*.example.yml`
(Stash, Cove, folder).

`worker.py` knows nothing of Stash, Cove or folders: a library implements the
contract in `library.py`'s docstring, and Cove and folder scenes are shaped
like Stash scenes, so `produce()` has no per-mode branch. A cue is a plain
`(start, end, text)` tuple; there is no Cue class.

## Folder mode

- `FolderLibrary` synthesises the `captions` list from the subtitles on disk,
  in Stash's shape, so "already covered by `foo.eng.srt`" and `REGENERATE`
  work unchanged. `produce()` excludes its own destinations from that check;
  otherwise every file we wrote would cover itself and `REGENERATE=if-ours`
  could never fire.
- The ledger (`ledger.json` in `STATE_DIR`, never beside the media) is
  `subs:done`. Disk alone cannot be: an `auto` request has no destination
  filename until the detector has run, so every poll would reload the model
  and listen to every file again, and a file with no speech would be retried
  forever. Deleting it costs re-detection, never a subtitle.
- An entry records the stat taken **when the job was queued**, not a fresh
  one. A file that changed during a two-hour transcription has not been done.
- An entry stops counting when the requested languages grow (`touch subs.es`
  re-opens a finished directory), when the video changed, or when a file it
  wrote is gone. Malformed entries are dropped on load, not fatal.
- The ledger forgets a file only under a root that produced **at least one
  video that poll**. An unmounted directory reads as empty, not as an error;
  pruning on that would re-transcribe a library because its NFS server blinked.
- An `invisible` result (file gone before the worker opened it) is never
  ledgered. `guards_mount` is off here, so recording `failed` with the
  queue-time stat would match again when the mount returns and bury the file.
- A changed video re-queues with `stale`, the files its old entry wrote. The
  worker redoes those still carrying our marker whatever `REGENERATE` says;
  under `never` they would be skipped as "exists" and the subtitle of the old
  content would stay, forgotten by the ledger.
- `outcomes.Scene.wrote` exists because the ledger cannot rebuild what landed
  from the targets: the salvaged source transcript is written under a language
  nobody asked for, by a target that then failed.
- `WATCH_RETRY_FAILED` retries a failure from an earlier start-up, never from
  this run. A file younger than `WATCH_MIN_AGE` is left alone: half a copy
  would give a short transcript nothing returns to fix.

## Stash constraints

These cause silent failures, not errors:

- Caption suffixes must be a **bare** ISO 639 subtag. `.pt-BR.srt` fails
  Stash's `ParseBase`, so it is read as part of the filename and never
  attaches: file written, player empty, nothing logged (`langs.is_caption_suffix`).
  Whisper knows 100 languages and Stash accepts far more, so
  `is_caption_suffix` and `whisper_supports` are separate predicates.
- `.srt` and `.vtt` only. A caption with no language suffix is filed as `"00"`
  (`captions.UNKNOWN`) and must never compare equal to a real code.
- Stash keys a caption on the **literal** suffix: a listed `eng/srt` does not
  register our `foo.en.srt`. So `captions.registered` is literal-code only
  (it decides whether a rescan is needed, and only a new language/extension
  pair needs one), while `captions.existing_file` keeps `langs.equivalent`
  (it decides "already covered"). Cove stores the literal `languageCode` too.
- `AssociateCaptions` matches a caption to every video whose path starts with
  the caption's name minus language and extension: `foo.mkv.en.srt` matches
  nothing, `foo.en.srt` serves `foo.mp4` and `foo.mkv` alike. No spelling
  gives a second video of the same stem its own caption, so
  `subtitles.stem_rival` refuses the later-sorting one (`UNSUPPORTED`) when it
  would write; sort order makes the owner independent of queue order. Checked
  after the "exists" skip, so a file already there is not refused. Cove's
  matching is untested and assumed the same.
- A caption attaches only when a scan **walks the subtitle file itself**
  (`task_scan.go` calls `AssociateCaptions` from its `.srt`/`.vtt` rejection
  branch; `scene.ScanHandler` only cleans). So `metadata_scan` must be given
  the **parent directory**, in **Stash's** path, not the mapped local one.
  Scanning the video's own path, which is what the UI's per-scene Rescan does,
  never reaches the sidecar and silently does nothing. A directory that
  Stash reports no parent for is skipped, never sent as ".".
- An unknown GraphQL field fails the **whole query**. Anything
  schema-dependent needs a startup probe with a fallback (`probe_captions`;
  the path sort drops to id order, remembered only once id order has worked).
- `sceneUpdate` replaces the entire tag list. `finish()` re-reads tags
  immediately before writing; never write back a poll-time snapshot. It also
  removes the opposite outcome tag, so a re-tagged `subs:failed` scene does
  not end with both.
- Windows Stash paths (`C:\media\a.mp4`) are split by Stash's separators
  (`paths.stash_parent`); `PathMapper` anchors at a path boundary, so `/data`
  does not rewrite `/mnt/data`.
- Responses are decoded with `errors="replace"`: one bad byte in a title must
  not fail every poll.

## Cove constraints

Checked on Cove 1.8.0 (`cove.TESTED_VERSION`; other versions log a note):

- A new caption attaches only on `POST /api/videos/{id}/rescan`. A directory
  scan (`/api/metadata/scan`) does not attach it to an existing video, defers
  a fresh file as "unsettled", and imports the sidecar as a separate Text
  item. Never use it. Hence `CoveLibrary.parent_of` returns the **video id**:
  the worker's per-key batching then flushes one rescan per video. A user's
  own library scan importing our subtitles as Text is Cove's behaviour,
  documented, not worked around.
- List results (`/api/videos/find`) carry `tagIds` but an empty `tags`, and
  **no captions**. `poll()` re-reads each queued video with a GET; skipping it
  turns off "already covered" silently. A video untagged between the list and
  the GET is dropped.
- GETs are cached for ~1 s and writes do not evict: every GET carries a random
  `_cg` query key.
- An unknown `sort` key is accepted and silently means `updated_at`, which
  `finish()` changes mid-queue. `path` is honoured, so there is no fallback.
- Paging ends when a page adds nothing new: a server that ignores `page`
  would otherwise answer the same items forever.
- Ids are ints on the wire. Everything leaving `cove.py` and
  `scene_from_video` is a string, because the plan matches request tags by id;
  an int that never equals its string makes every request look like nothing
  asked for.
- `GET /api/system/status` is anonymous, so bootstrap also makes an
  authenticated call. A token without file-read permission gets **blank
  paths**, which map to `.`, which exists: the mount guard would never fire,
  so bootstrap and `poll()` refuse them.
- Tag names are unique case-insensitively and share a namespace with aliases;
  a create answers 409 on either. The `name` filter is a case-insensitive
  substring, so lookups page through and compare here.
- `POST /api/videos/bulk` with `tagMode` add/remove merges on the server and
  answers `{"updated": 0}` for a missing video. `finish()` adds the outcome
  first, then removes the request: a failure between leaves the request
  visible, not the video untagged.
- Caption suffixes parse like Stash's (`.pt-BR.srt` is `"00"`), so
  `is_caption_suffix` and `captions.UNKNOWN` carry over.
- Error bodies are scrubbed of the token before they are raised.

## Failure handling

- `outcomes` separates "nothing to do" from "cannot be done": `UNSUPPORTED` and
  `ERROR` fail the scene, `TRANSIENT` retries it, the rest are ok. A request
  the worker can never honour must not look finished.
- `outcomes.Blocked` is for faults about the worker, not the scene: a model
  that will not load (`asr.ModelLoadError`) and a destination directory it
  cannot write to. It stops the poll with nothing tagged, like the mount
  guard; `_attempt` re-raises it rather than making it a per-target error. The
  writability check runs before transcription and is skipped when every
  target is already on disk.
- A path that is not visible is tagged failed only while **another scene from
  the same poll is visible right now**. Without that evidence nothing is
  tagged and the poll stops: a wrong `PATH_TO` or a dropped mount used to turn
  the whole queue into `subs:failed`. `_visible` treats any `OSError` from
  `stat` as "not visible" (a dead FUSE mount or stale NFS handle raises).
- `translate.is_transient` is the one place that decides an LLM failure is
  worth retrying (unreachable, 5xx, 408/429, truncated reply), and it is only
  asked about the LLM call. A retried scene skips `finish()` but still queues
  its rescan; the backoff lives in memory and is bounded by `RETRY_TRANSIENT`.
- A failed rescan request stays in `pending` for the next flush (Cove drops a
  404): the scene is already tagged done, so nothing else would ever ask again.
- The rescan flush is keyed on **how many scenes a directory has left**
  (`remaining`), not on the path changing between scenes, plus a
  `SCAN_INTERVAL` backstop. `sort: "path"` is an optimisation the fallback
  drops, and on an id-sorted queue a directory comes back dozens of times.
- The done/failed tag ids and the request-tag plan are re-resolved on **every**
  poll (`refresh_plan`). A `subs:done` deleted or merged while running would
  otherwise fail every `finish()` and redo the queue each poll until a
  restart; a deleted request tag is created again.
- Request tags are matched by **id** against the plan the query used. Matching
  by name makes a tag created mid-transcription either lose the request or
  reprocess the scene forever.
- `subtitles.write_text` is atomic and removes its `.part` file when a write
  is interrupted.
- The SIGTERM handler raises `SystemExit` and does not log: the signal can
  land while the main thread holds the ring buffer's lock. `Worker.run`'s
  `finally` flushes the pending rescans; a scene stopped mid-way queues its
  directory too, since `REGENERATE=never` would skip those files on the redo.
- A dry run looks at each scene once per process (`_dry_seen`); nothing is
  written, so the same queue would otherwise be transcribed every poll.

## Don't "simplify" these

Transcription and cues:

- `whisper_translates()` substring-tests for `"turbo"`. Turbo returns
  **source-language text** for `task="translate"` without erroring; this is
  the only thing stopping Spanish audio landing in `.en.srt`.
- `clean()` consumes segments lazily; that iteration *is* the progress bar,
  and progress fires before filtering so it does not stall through junk. It
  trims the previous cue rather than peeking at the next for the same reason.
- `clean(words=...)` takes the setting as a flag and never sniffs `.words`,
  so output with `WORD_TIMESTAMPS` off cannot change.
- `condition_on_previous_text=False` and the temperature ladder are
  anti-hallucination measures.
- Cue length is bounded because faster-whisper's VAD mapping can hand back an
  end minutes past the speech. Cues **without** word timings are capped at
  their reading time (15 cps plus a pad, CJK counts triple, between
  `MIN_CUE_SECONDS` and 7 s), and a long segment is split by punctuation with
  its span shared out in proportion to length, the span itself bounded by
  twice the text's reading time or a stretched end drags every later piece.
  Word-timed ends are real: only the 7 s ceiling applies and a held note keeps
  its length.
- `MAX_CUE_CHARS` is 84 terminal **columns** (`asr._cols`: East Asian Wide and
  Fullwidth count two), so a 54-character Japanese segment splits. Latin
  splits are identical to character counting.
- `audio._resample` copies each chunk: `to_ndarray()` is a view into a buffer
  freed with the frame, so without the copy the audio is silently wrong.
- The faster-whisper import is lazy inside `Models.get()`, which is why the
  suite runs in seconds with no inference stack.

Writing and translating:

- The salvage write (the source transcript) happens **before** the LLM call,
  and `write()` keeps a per-scene record of destinations: the salvage and
  `subs:<src>` as a target both claim the source-language file, and the
  **second** is dropped. Dropping the salvage instead would lose the
  transcript when the LLM dies and the source is not itself a target.
- `write()` asks `should_write` **per format**: deciding once for the target
  overwrote a hand-made `.srt` whenever the `.vtt` beside it was missing.
- The annotation is applied **inside the writer**, which is what guarantees
  the translator is never handed the marker. `ANNOTATE=start` with no room
  before the first cue falls back to the end marker: a file with no marker
  reads as hand-made and `if-ours` would never touch it again.
- `translate.py` raises rather than falling back to the source text: a line
  the LLM will not translate fails the target; substituting the original put
  Japanese in `.en.srt` on a scene marked done. Lines mode accepts a reply
  only if it numbers `1..n` in order; a count alone is not alignment, so
  anything else redoes the batch line by line.
- The spoken language is compared through `langs.same_language`: Whisper
  reports `jw` for what a tag calls `jv`, and comparing spellings would send
  the language it just heard to the LLM.
- `REGENERATE=if-ours` never reuses our own transcript as a translation
  source (`_source_cues`); it would republish the old text under a new date.
- `_may_write` lets a `stale` destination be replaced only if it carries our
  marker (`looks_generated`), otherwise `should_write` rules.

Process and state:

- `start_http()` runs before tag setup and the model pull, so the page is up
  during a multi-gigabyte download.
- `logsetup`'s ring buffer owns a lock separate from the status store. Never
  log while holding the status lock.
- `History.load()` runs after `bootstrap()`, which is what creates `STATE_DIR`
  in folder mode. History never fails a scene or startup.
- `opener.OPENER` refuses a redirect to another host or port, since urllib
  replays headers and would hand the Stash/Cove/LLM credential to it. Every
  credentialed request goes through it.
- `PGID` without `PUID` is refused at startup: alone it changes the group and
  leaves files owned by root. `POLL_SECONDS` below 1 is refused (a busy loop).
- The update check (`updates.py`) only logs and shows a link, never acts; the
  link is trusted only if it is a `github.com` URL, and it is skipped on
  `0.0.0` builds and with `UPDATE_CHECK=0`.

## Testing

```sh
make check
```

739 tests, ~28 s of pytest (plus lint and the container's `pip install`); no
network or model downloads. Audio tests synthesise real media with PyAV;
everything else uses fakes at the real seams. `tests/test_provenance_fixtures.py`
fails when the wire format changes: that is every consumer needing an update,
not a broken test.

The suite has repeatedly passed while the thing was broken. **After changing
anything that writes a file or talks to Stash or Cove, run it for real.** A
stub Stash plus `MODEL=tiny RUN_ONCE=1` gives a full pass in seconds. For
Cove, use a disposable server (cove-go's `dev/` builds one) with
`--network host`, `COVE_URL`, `COVE_API_TOKEN` and a video that has speech.
Folder mode needs no stub: a directory with a video, `WATCH_DIRS=/media
WATCH_MIN_AGE=0 MODEL=tiny RUN_ONCE=1`, and read the ledger afterwards.

## Conventions

- Documentation goes in `.md` files, not comment blocks. Comment only the
  non-obvious *why*, briefly; do not narrate what the code says.
- No "phase" language in commits or docs.
- Commit messages: imperative subject, then prose naming what was wrong and
  why the fix is shaped as it is. Commits made by Claude end with a blank line
  and `Co-Authored-By: Claude <model> <noreply@anthropic.com>`; this repo
  requires it.
- A new config value needs `config.py`, the env alias test, and the table in
  `docs/configuration.md`.
- Backward compatibility matters; people are running this. `OVERWRITE` still
  means `REGENERATE=always`, and `REQUEST_TAGS` at the old shipped default
  (`tags.HISTORIC_DEFAULT`) is treated as copied rather than chosen.
- Match the sibling repos (`../fss`, `../Custodian`): exact-pinned Actions,
  justified lint exclusions.

## Provenance marker

`MARKER` (`[scriptorium]`) in `subtitles.py` is a wire contract with moansubs,
which parses it out of subtitle files it ingests (`spec/provenance/`). Any
node consuming provenance must know a marker string before a release emits it,
so renaming the project could not just swap the string:
`OLD_MARKER = "[stash-subs]"` (the name before the Anastylosis move) stays
recognised by `looks_generated()` and `without_marker()` forever. moansubs
does dual-marker detection on its side. The provenance JSON's `tool` is
`"scriptorium"`; the shape (`tool`/`version`/`asr_model`/`mt_model`/`src`/
`dst`/`generated`) did not change.

The optional sidecar (`ANNOTATE_SIDECAR=1`) moved from `.stash-subs.json` to
`.scriptorium.json` for new writes. Nothing here reads a sidecar back, so
there is no dual-suffix glob to maintain, unlike the marker.

## Releasing

Tag `vX.Y.Z`. That is the whole procedure; there is no version to bump
(`CONTRIBUTING.md` has the commands).

The tag reaches the image as the `VERSION` build arg, the Dockerfile turns it
into `SCRIPTORIUM_VERSION`, and `__init__._resolve()` accepts it only if it
looks like a version. `release.yml` checks the tag's shape before building: a
tag that is not `vX.Y.Z` would not fail anything, it would publish an image
tagged `0.8` whose subtitles all claim `0.0.0`.

Anything with no release tag behind it reports `0.0.0`: dev images, a local
`make image`, the suite. That is deliberate: the version is baked into every
subtitle's provenance and outlives the container, and a dev image used to
stamp whatever number the last release had left in the source.

`docker/metadata-action` strips the `v`: git tag `v0.7.1`, image tag `0.7.1`.
Release notes must use the stripped form (`${GITHUB_REF_NAME#v}` in
`release.yml`), not `github.ref_name`.

`docker-dev.yml` publishes `master` and `sha-<short>` images for trying a
change on a real Stash before cutting a version. `ci.yml` calls the shared
`Anastylosis/.github` Python workflow; `smoke.yml` runs the smoke test on
master and on PRs touching the image.

## Settled, don't re-litigate

- **Go rewrite**: whisper.cpp is ~3x slower than CTranslate2 int8 on CPU, the
  Go bindings are unmaintained, and it loses the progress bar.
- **Standalone binaries**: Docker only, owner's decision.
- **Stash plugin**: exec plugins run inside the Stash container and cannot
  reach a separate worker. Tags are the trigger.
- **YAML config**: env vars are the Docker-native interface.
