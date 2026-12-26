# Upgrading

Pull the new image and restart. Settings, tags, markers, the ledger and
existing subtitles carry over between the versions below unless noted.

## 1.0

From here on, [What stays the same](stability.md) applies. A few settings that
never worked as meant now stop the container at startup, with a message saying
which:

- **A turbo model as `TRANSLATE_MODEL`.** It wrote the spoken language into
  `.en.srt`.
- **A user name or password inside `STASH_URL`, `COVE_URL`, `LLM_URL`,
  `OLLAMA_URL` or `MOANSUBS_URL`.** Such addresses never connected, and the
  password could show in the log.
- **`BEAM_SIZE` below 1, `THREADS` below 0, `POLL_SECONDS` above a year**, and
  wildcards in `WATCH_EXTENSIONS` other than a leading `*.`.

What behaves differently:

- **Folder mode keeps your corrections** to a generated subtitle when the video
  changes, for subtitles made from this version on.
- **Folder mode does not start with a `ledger.json` it may not read**, instead
  of replacing it. A corrupt one is kept as `ledger.json.bad`.
- **With nested `WATCH_DIRS`** such as `/media/films,/media`, markers in the
  outer folder now apply to the inner one in any order.
- **`REGENERATE=always` no longer replaces a hand-made subtitle** in a language
  you did not ask for.
- **`IGNORE_TAGS` also works with `TAG_DISCOVERY=false`.**
- **Taking off one of several request tags** while the scene waits is honoured.
- **A silent scene is done, not failed**, also when its language would need an
  LLM that is not set up.
- **The status page cannot be shown in a frame on another site**, such as a
  dashboard. Link to it instead.
- **`/json`** has a [list of fields](how-it-works.md#status-page) you can rely
  on. It gained `library`, and the scene fields are now empty when idle.

`scripts/retime.py` is now in the image. If you ran the 0.13.2 one with
`--backup` on a folder around your library, on two folders of the same name, or
on a backup disk that filled up, some originals were not kept.

## 0.13.2

Nothing changes in how the container works. New in the repository is
`scripts/retime.py`, for subtitles made before 0.9.1: it shortens lines that
stay on screen too long and splits long blocks, without transcribing again.
See [Fixing the timing](generated-subtitles.md#fixing-the-timing-without-transcribing-again).

## 0.13.1

- **onnxruntime's telemetry is off.** The library that finds speech in the
  audio connects to Microsoft by default since its version 1.29, which images
  since at least 0.9.0 contain. On an older image, set `ORT_DISABLE_TELEMETRY=1` on
  the container.
- **`RUN_ONCE=1` says when it skipped videos** changed within `WATCH_MIN_AGE`.

## 0.13

The status page is new; nothing about subtitles or tags changes, and you can go back to 0.12.

- **`HTTP_PASSWORD` is new and off by default.** If you set it and have your
  own health check or monitoring on `/json`, point it at `/healthz` or give it
  the password.
- **The page's "finished" list is now a searchable history.** `/json` still has
  `completed`, and gains `upcoming`, `held`, `held_count` and `health`.
- **The log hides credentials and queries in URLs**, as the page shows the log.
- **Retry** appears only beside failures recorded by 0.13 or later.

## 0.12

New settings are all off until you set them: `HOTWORDS`,
`HOTWORDS_FROM_LIBRARY`, `EXTRA_JUNK`, `LLM_CONTEXT`, `GLOSSARY_FILE` and
`MOANSUBS`. See [Configuration](configuration.md).

What behaves differently without touching anything:

- **A folder-mode marker must be empty.** A `subs.en` with text in it is now
  ignored, and the log names it: files such as `subs.rar` were being read as
  language requests. Until you empty it with `: > subs.en`, its videos are
  redone in the `WATCH_LANGS` language, so check for these first.
- **`ANNOTATE_SECONDS` below 0.2 and a negative `ANNOTATE_GAP` stop the
  container at startup.** They silently left out the marker. Use
  `ANNOTATE=none` for no marker.
- **Changing `OUTPUT_FORMATS` in folder mode now applies to finished videos**:
  adding a format transcribes them again to write it.
- **A dropped mount no longer fails its scenes** while another mount is up, and
  a full disk stops the queue before the transcription. Those scenes keep
  their request and are tried again.
- **A request tag removed while its scene waits in the queue is honoured.**
- **The status page buttons refuse requests from another address.** Behind a
  reverse proxy that rewrites `Host`, send `X-Forwarded-Host`.
