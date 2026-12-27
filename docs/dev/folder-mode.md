# Folder mode: markers and the ledger

Working notes for changing the code; [CLAUDE.md](../../CLAUDE.md) says when to read
them. Each line is there because the obvious alternative broke something.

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
