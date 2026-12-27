# The worker: failures, start-up and the status page

Working notes for changing the code; [CLAUDE.md](../../CLAUDE.md) says when to read
them. Each line is there because the obvious alternative broke something.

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
  that). Folder mode keeps that record durably in the ledger ([folder mode](folder-mode.md)), which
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

## Start-up, page and requests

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
