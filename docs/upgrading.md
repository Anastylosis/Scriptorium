# Upgrading

Pull the new image and restart. Settings, tags, markers, the ledger and
existing subtitles carry over between the versions below unless noted.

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
