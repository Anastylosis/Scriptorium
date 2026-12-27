# Stash, Cove and MoanSubs

Working notes for changing the code; [CLAUDE.md](../../CLAUDE.md) says when to read
them. Each line is there because the obvious alternative broke something.

## Stash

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

## Cove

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
