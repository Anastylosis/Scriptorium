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
healthcheck.py  what the image's HEALTHCHECK runs
```

`worker.py` knows nothing of Stash, Cove or folders: a library implements the
contract in `library.py`'s docstring, and every scene is shaped like Stash's,
so `produce()` has no per-mode branch. A cue is a plain `(start, end, text)`
tuple; there is no Cue class.

## Without Docker

- The image sets `SCRIPTORIUM_CONTAINER=1`, and `system.defaults()` reads it
  from the process, not from the mapping given to `from_env`: `settings.groups`
  builds its defaults from an empty one, and would show the image's own as changed.
- An empty `STATE_DIR=` in a compose file means unset, so the image's defaults
  must stay in code, not only in the Dockerfile.
- The distribution is `anastylosis-scriptorium`: `scriptorium` on PyPI is
  another project, and an upgrade by name would install it.
- Precedence is command line, environment, settings file. The source of videos
  (`cli.SOURCES`) is one choice across them, or a folder on the command line
  would clash with a `STASH_URL` in the file.
- `requirements.txt` is the package's dependency list too. A line only another
  system needs carries `; sys_platform == "win32"`, which `make pins` skips.

## MCP server

- It uses only what `docs/stability.md` promises: the worker may be older or
  elsewhere. `test_only_promised_fields_are_used` holds it to that.
- It adds, never removes. A per-video marker replaces the folder's, so
  `request_marker` writes out the languages in force before the new one.
- Every blocking call runs in a thread that can be left behind; `_go(stop)` comes
  right before each write, so an abandoned call does not write later. `_leave` ends
  with `os._exit`, since a thread on a dead mount never ends. A set of marker files
  is written whole (`_writing`): a stop in between would drop languages.
- `MCP_*` settings live in the shared settings file (`settings.MCP`); the worker
  accepts and ignores them.

## Folder mode

- `FolderLibrary` synthesises `captions` from the disk, in Stash's shape, so
  "already covered" and `REGENERATE` work unchanged. `produce()` excludes its
  own destinations from that check, or every file we wrote would cover itself
  and `REGENERATE=if-ours` never fire.
- The ledger (`ledger.json` in `STATE_DIR`, not beside the media) is
  `subs:done`. Disk alone cannot be: an `auto` request has no destination
  filename until the detector has run, so every poll would reload the model and
  re-listen to every file, and no-speech files would retry forever. Deleting it
  costs re-detection, never a subtitle.
- An entry records the stat from **when the job was queued**, not a fresh one:
  a file that changed mid-transcription has not been done. It stops counting
  when the requested languages grow (`touch subs.es` re-opens a directory), the
  video changed, or a file it wrote is gone.
- The ledger forgets a file only under a root that produced **at least one
  video that poll**: an unmounted directory reads as empty, and pruning on
  that would re-transcribe a library because its NFS server blinked.
- An `invisible` result (file gone before the worker opened it, or after a
  failure mid-work: `process_scene` re-checks `_visible`) is never ledgered. `guards_mount` is off here, so a `failed` entry with the
  queue-time stat would match again when the mount returns and bury the file.
- A changed video re-queues with `stale`, the files its old entry wrote; the
  worker redoes those carrying our marker whatever `REGENERATE` says, or under
  `never` the old content's subtitle would stay, forgotten by the ledger. One
  the redo did not replace stays in the entry's `stale` until it is rewritten
  (a failed redo), and is deleted when the scene succeeds without producing it
  (the language is gone), unless another video's entry claims it or a same-stem
  sibling owns the name (`owned_elsewhere`, `stem_rival`): it is then that
  video's current subtitle. Rerunning an unchanged video keeps the files the
  earlier entry wrote, so a wider request never loses track of them.
- An attempt records each subtitle in the entry's `pending` record **as it
  writes it** (`Ledger.note_written`, via `library.wrote`), with the video's
  queue-time stat. Disk alone cannot tell an attempt cut short before
  `finish()` (held for a retry, blocked, invisible, unwritable, killed) from a
  lost ledger, and in-memory bookkeeping was lost to the first poll that
  missed the scene (a replacement still settling) or a restart. The next
  attempt reads it: the same stat means those files are its own
  (`library.held`, read as current, not a sibling's); a changed stat makes
  them `stale`, and they stay in the record's `stale` until rewritten.
  Writing a file takes it out of every other video's pending record.
  `finish()` folds the record into the entry; the unrecorded outcomes keep
  it. On disk `pending` is a field of the entry (an entry with only that
  field is a video never finished); in memory `Ledger.pending` is separate
  from `entries`. A record missing `size`, `wrote` or `stale`, or holding a
  non-string path, is dropped at load, and only that record. A **new** file is
  noted before it is written (a kill between the two must not leave it
  untracked; if the write fails, the record names a missing file, which is
  filtered out); an existing one, the old video's subtitle on a redo, only
  after (noted first, a failed write would certify the old text as current),
  and `FolderLibrary.wrote` swallows any save error, not only `OSError`: one
  failed save must not fail the target and every later one. The ledger is
  saved with ASCII escapes, so a filename that is not valid UTF-8 saves.
- `finish()` also claims our subtitles already on disk for a requested
  language (and the heard one) that no record lists, which is what a lost
  ledger leaves. Not those another entry claims or that are still `stale`,
  and never with a same-stem sibling, which may have written them: there only
  the pending record says whose a file is.
- `outcomes.Scene.wrote` exists because the ledger cannot rebuild what landed
  from the targets: the salvaged transcript is written under a language nobody
  asked for, by a target that then failed.
- `written.json` holds a checksum per subtitle we wrote. A stale file whose
  content no longer matches was corrected by hand: `_is_stale_ours` and
  `finish()` treat it as hand-made. The checksum is dropped **before** a write
  and noted after, so a kill between the two does not read as an edit; a file
  with none (older versions) counts as unedited.
- An `OSError` reading the ledger refuses to start (the next save would replace
  a good file); only a corrupt one is set aside and started without.
- Nested roots are walked outermost first, as it knows the markers above, but
  queued in the order `WATCH_DIRS` lists them.
- `WATCH_RETRY_FAILED` retries earlier start-ups' failures, never this run's.
  A file younger than `WATCH_MIN_AGE` is left alone: half a copy gives a short
  transcript nothing fixes.

## Stash constraints

These cause silent failures, not errors:

- Caption suffixes must be a **bare** ISO 639 subtag. `.pt-BR.srt` fails
  Stash's `ParseBase`, is read as part of the filename and never attaches:
  file written, player empty, nothing logged (`langs.is_caption_suffix`).
  `is_caption_suffix` and `whisper_supports` are separate predicates: Whisper
  knows 100 languages, Stash far more.
- `.srt`/`.vtt` only. No language suffix files as `"00"` (`captions.UNKNOWN`),
  which must never equal a real code.
- Stash keys a caption on the **literal** suffix: a listed `eng/srt` does not
  register our `foo.en.srt` (Cove likewise). So `captions.registered` (needs a
  rescan?) is literal-code only, while `captions.existing_file` (already
  covered?) keeps `langs.equivalent`.
- `AssociateCaptions` matches a caption to every video whose path starts with
  its name minus language and extension: `foo.mkv.en.srt` matches nothing,
  `foo.en.srt` serves `foo.mp4` and `foo.mkv` alike. No spelling gives a second
  same-stem video its own caption, so `subtitles.stem_rival` refuses the
  later-sorting one (`UNSUPPORTED`) when that one is also asking for a
  subtitle (`library.rivals`: the queued videos, or the watched extensions in
  folder mode). Cove is untested, assumed the same. `rivals` only knows this
  poll, so under `if-ours`/`always` a file of ours is not overwritten while a
  same-stem video that is not asking sits beside it
  (`TaggedLibrary.sleeping_siblings`): it may be that sibling's transcript.
  Any video format counts there: a broad list (Stash's default video
  extensions and a few more, not `WATCH_EXTENSIONS`). Cove's own set is
  unverified.
  Files this scene already wrote (an earlier target, or a held attempt) are
  exempt, as are the scene's own other files (merged duplicates; Cove keeps
  them in `other_paths`, since `files[0]` must stay the one it plays), or its
  own output would read as a sibling's.
- A caption attaches only when a scan **walks the subtitle file itself**
  (`task_scan.go` calls `AssociateCaptions` from its `.srt`/`.vtt` rejection
  branch; `scene.ScanHandler` only cleans). So `metadata_scan` takes the
  **parent directory**, in **Stash's** path, not the mapped local one.
  Scanning the video's own path, as the UI's per-scene Rescan does, never
  reaches the sidecar. A scene with no parent is skipped, never sent as ".".
- An unknown GraphQL field fails the **whole query**, so anything
  schema-dependent needs a probe with a fallback (`probe_captions`; path sort
  drops to id order, remembered only once id order has worked).
- `sceneUpdate` replaces the whole tag list, so `finish()` re-reads tags just
  before writing, never a poll-time snapshot. It also drops the opposite
  outcome tag, so a re-tagged `subs:failed` scene does not keep both.
- Windows Stash paths split by Stash's separators (`paths.stash_parent`);
  `PathMapper` anchors at a path boundary (`/data` must not rewrite
  `/mnt/data`). Responses decode with `errors="replace"`: one bad byte must not
  fail every poll.

## Cove constraints

Checked on Cove 1.8.0 (`cove.TESTED_VERSION`; other versions log a note):

- A new caption attaches only on `POST /api/videos/{id}/rescan`. A directory
  scan (`/api/metadata/scan`) does not attach it to an existing video, defers
  a fresh file as "unsettled", and imports the sidecar as a Text item: never
  use it. Hence `CoveLibrary.parent_of` returns the **video id**, so one rescan
  flushes per video. A user's own scan importing our subtitles as Text is
  Cove's documented behaviour.
- List results (`/api/videos/find`) carry `tagIds`, an empty `tags` and **no
  captions**. `poll()` re-reads each video with a GET; skipping it silently
  turns off "already covered". A video untagged since the list is dropped.
- GETs are cached ~1 s and writes do not evict: every GET carries a random
  `_cg` key. An unknown `sort` key silently means `updated_at`, which
  `finish()` changes mid-queue; `path` is honoured, so there is no fallback.
  Paging ends when a page adds nothing new (a server ignoring `page` repeats).
- Ids are ints on the wire, strings everywhere past `cove.py` and
  `scene_from_video`: the plan matches request tags by id, and an int that
  never equals its string makes every request look unasked.
- `GET /api/system/status` is anonymous, so bootstrap also makes an
  authenticated call. A token without file-read permission gets **blank
  paths**, which map to `.`, which exists, so the mount guard would never
  fire; bootstrap and `poll()` refuse them.
- Tag names are unique case-insensitively and share a namespace with aliases
  (409 on either). The `name` filter is a substring, so lookups page through
  and compare here.
- `POST /api/videos/bulk` (`tagMode` add/remove) merges server-side and answers
  `{"updated": 0}` for a missing video. `finish()` adds the outcome before
  removing the request, so a failure between leaves the request visible.
- Caption suffixes parse like Stash's (`.pt-BR.srt` is `"00"`). Error bodies
  are scrubbed of the token.

## MoanSubs lookup

- Runs in `produce()` once a target is known to need writing, so it follows
  every rule about what may be overwritten. Any failure means transcribing as
  usual, with the server left alone for `PAUSE`.
- The matching rules are MoanDrop's (`internal/core/match.go`) and the bucket
  maths is MoanSubs' wire contract (`API.md`); change neither here alone.
- The library's phash is trusted only when its oshash is the file's own,
  computed here: Stash and Cove keep the old hashes of a replaced file until
  they rescan it.
- The subtitle is written without our marker or provenance (`ours=False`):
  carrying them would claim somebody's work and let `if-ours` overwrite it.

## Failure handling

- `UNSUPPORTED` and `ERROR` fail a scene, `TRANSIENT` retries it, the rest are
  ok: a request the worker can never honour must not look finished.
- `outcomes.Blocked` is for faults in the worker, not the scene: a model that
  will not load (`asr.ModelLoadError`; `TRANSLATE_MODEL` is loaded up front by
  `_preload_translate_model` for a scene that will route English through it,
  so the block comes before any target writes, not after earlier ones did) and a destination it cannot write to
  (`outcomes.Unwritable`). It stops the poll with nothing tagged, like the
  mount guard; `_attempt` re-raises it. The writability check runs before
  transcription and really writes a nameless file (`_write_fault`), since
  `os.access` passes a full disk, a quota and a root-squashed export; a
  subtitle write failing for those reasons raises `Unwritable` too. It is skipped when every target is already on disk or
  covered by an equivalent spelling (`_covered_by`, shared with `produce`).
  `Unwritable` blocks only when no other queued scene's directory is writable
  (`_writable_elsewhere`); otherwise that scene is failed and the queue goes
  on, so one read-only folder cannot starve the rest. Folder mode does not
  ledger that failure (`Scene.unwritable`): the mount is fixed outside the
  ledger, and a recorded `failed` would bury the video afterwards.
- A path that is not visible is tagged failed only while **another scene from
  the same poll is visible right now** and the nearest directory that still
  exists is not empty (`_looks_gone`: a dropped mount leaves an empty one, and
  with two mounts the healthy one proves nothing about the other; such a scene
  is left queued and the queue goes on); otherwise nothing is tagged and the
  poll stops (a wrong `PATH_TO` or dropped mount used to fail the whole queue).
  `_visible` treats any `OSError` from `stat` as not visible: a dead FUSE mount
  or stale NFS handle raises. A scene that vanishes after a subtitle landed keeps that
  file in `wrote` and queues its scan, tagged or not.
- `translate.is_transient` alone decides an LLM failure is worth retrying
  (unreachable, 5xx, 408/429, truncated reply), asked only of the LLM call. A
  retried scene skips `finish()` but still queues its rescan; the backoff is in
  memory, bounded by `RETRY_TRANSIENT`. So, for Stash and Cove, are the
  subtitles an unfinished attempt already wrote (`_rewritten`, kept until the
  scene is finished: not dropped by a blocked poll, and by a poll it is
  missing from only once every file in it has changed), or the retry would
  take its own files for a sibling's. Each is exempt
  only while its own size and mtime are unchanged (a sibling rewriting it ends
  that). Folder mode keeps that record durably in the ledger (above), which
  also decides what a replaced video made stale; a stale file is never exempt.
- The rescan flush is keyed on **how many scenes a directory has left**
  (`remaining`), with a `SCAN_INTERVAL` backstop, not on the path changing:
  path sort is an optimisation the fallback drops, and on an id-sorted queue
  a directory comes back dozens of times.
- A subtitle that exists but is not in the library's caption list still queues
  a rescan: the scan it was owed may have been lost to a kill.
- Before each scene but the first, `still_wanted` re-reads its tags: a queue
  can take days, and a request withdrawn meanwhile must not be worked on. Tags
  taken off are dropped from the scene; ones added wait for the next poll, or
  `finish()` would take them off unserved.
- An outcome that cannot be recorded holds the scene back with its own backoff
  (`_unrecorded`), or `REGENERATE=always` would transcribe it on every poll.
- A failed rescan stays in `pending` for the next flush (Cove drops a 404): the
  scene is already tagged done, so nothing else would ask again.
- Done/failed tag ids and the request plan are re-resolved on **every** poll
  (`refresh_plan`): a `subs:done` deleted or merged mid-run would fail every
  `finish()` and redo the queue each poll. A deleted request tag is recreated.
- Request tags are matched by **id** against the plan the query used; by name,
  a tag created mid-transcription loses the request or reprocesses forever.
- The SIGTERM handler raises `SystemExit` and does not log (the signal can land
  while the main thread holds the ring buffer's lock). `Worker.run`'s `finally`
  flushes pending rescans; a scene stopped mid-way queues its directory too,
  as `REGENERATE=never` would skip those files on the redo.
- A dry run sees each scene once per process (`_dry_seen`), or it would
  re-transcribe the queue every poll. A scene that was not visible or raised
  is not marked seen, and the mount guard runs in a dry run too, so a wrong
  `PATH_TO` gets its hint and the scenes are examined once the mount returns.

## Don't "simplify" these

- `whisper_translates()` substring-tests for `"turbo"`. Turbo returns
  **source-language text** for `task="translate"` without erroring; this is
  the only thing stopping Spanish audio landing in `.en.srt`.
- `clean()` consumes segments lazily: that iteration *is* the progress bar
  (fired before filtering so it does not stall through junk), so it trims the
  previous cue rather than peeking ahead.
- `clean(words=...)` takes a flag and never sniffs `.words`, so output with
  `WORD_TIMESTAMPS` off cannot change. `condition_on_previous_text=False` and
  the temperature ladder are anti-hallucination measures.
- faster-whisper's VAD mapping can return an end minutes past the speech, so
  cue length is bounded. Cues **without** word timings are capped at reading
  time (15 cps plus a pad, CJK triple, within `MIN_CUE_SECONDS`..7 s), and a
  long segment is split by punctuation with its span shared by length, bounded
  by twice the reading time or a stretched end drags every later piece; a
  piece that would get less than `MIN_CUE_SECONDS` is merged into a neighbour
  (a cue may then exceed `MAX_CUE_CHARS`), since flooring each piece runs the
  cues past the segment and the next speech starts before them. The merge
  puts back what the cut removed (`_split_text` returns the gaps): guessed
  from the script, Thai lost the spaces between its phrases. Across segments
  (`_join`) only Han and kana run on without a space.
  Segments that start together merge too (no room to show the earlier one),
  but only up to `MAX_MERGED_COLS`, two screens; past that the newer one
  follows the previous cue, or a run of them is one unreadable block.
  Word-timed ends are real: only the 7 s ceiling applies.
- `MAX_CUE_CHARS` is 84 terminal **columns** (`asr._cols`: East Asian Wide and
  Fullwidth count two), so a 54-character Japanese segment splits.
- `audio._resample` copies each chunk: `to_ndarray()` views a buffer freed
  with the frame, so the audio is otherwise silently wrong. The faster-whisper
  import stays lazy in `Models.get()`: the suite needs no inference stack.
- The salvage write (source transcript) happens **before** the LLM call, and
  never over an existing file, whatever `REGENERATE` says: nobody asked for it.
- A reused transcript is cached under `("reused", src)`, apart from cues heard
  here, or a `subs:<src>` target would write somebody's text with our marker.
  `write()` records each scene's destinations: the salvage and `subs:<src>`
  as a target both claim the source-language file and the **second** is
  dropped; dropping the salvage would lose the transcript when the LLM dies.
- `write()` asks `should_write` **per format**: deciding once for the target
  overwrote a hand-made `.srt` whenever the `.vtt` beside it was missing.
- The annotation is applied **inside the writer**, so the translator is never
  handed the marker. `ANNOTATE=start` with no room before the first cue falls
  back to the end: no marker reads as hand-made, and `if-ours` would never
  touch the file again.
- `translate.py` raises rather than falling back to the source text: a line
  the LLM will not translate fails the target (substituting it put Japanese in
  `.en.srt` on a scene marked done). Lines mode accepts a reply only if it
  numbers `1..n` in order, since a count alone is not alignment; else the batch
  is redone per line.
- The spoken language is compared with `langs.same_language`: Whisper says `jw`
  where a tag says `jv`, and comparing spellings sends it to the LLM.
- `_source_cues` skips our own transcript as a translation source under
  `REGENERATE=if-ours`, and a `stale` one always (it would republish old text
  under a new date); the salvage write replaces a stale source file.
  `_may_write` replaces a `stale` destination only if it carries our marker.
  `subtitles.write_text` is atomic and removes its `.part` file if interrupted.
- `status.serve` runs before tag setup and the model pull: the page is up
  during a multi-gigabyte download.
- `logsetup`'s ring buffer has its own lock: never log while holding the status
  lock. `History.load()` runs after `bootstrap()`, which creates `STATE_DIR` in
  folder mode; history never fails a scene or startup.
- Every credentialed request goes through `opener.OPENER`, which refuses a
  redirect to another host or port: urllib replays headers and would hand over
  the Stash/Cove/LLM credential.
- `PGID` without `PUID` only warns at startup (files stay root-owned): refusing
  it would break existing setups. `POLL_SECONDS` below 1 is refused (a busy
  loop). The update check only logs and shows a link, trusted only on
  `github.com`; off on `0.0.0` builds and with `UPDATE_CHECK=0`.

## Testing

About 1100 tests, ~35 s of pytest (plus lint and `pip install`); no network or model
downloads. A failing `test_provenance_fixtures.py` means the wire format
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
- **Standalone binaries**: Docker only, owner's decision.
- **Stash plugin**: exec plugins run inside Stash and cannot reach a separate
  worker. Tags are the trigger.
- **YAML config**: env vars are the Docker-native interface.
