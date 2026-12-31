# Configuration

Everything is an environment variable, and every one has a default, so an
empty environment is a working setup. A variable set to the empty string is
treated as unset. Booleans accept `1`, `true`, `yes`, `on`, `y` or the matching
falsy words `0`, `false`, `no`, `off`, `n` (any case). Any other value stops the
container at startup with an error naming the variable, rather than being read
as off.

The defaults below are the image's. [Without Docker](without-docker.md#defaults)
a few differ: your own folders, and a status page only this computer can open.

Test with `DRY_RUN=1` on two or three scenes before letting it loose.

## Running

| Variable | Default | Notes |
|---|---|---|
| `DRY_RUN` | `0` | Log what would be written, write no subtitle, leave the tags on scenes alone. Missing `subs:` tags are still created in Stash or Cove. Without `RUN_ONCE`, each scene is looked at once per start-up, not on every poll |
| `RUN_ONCE` | `0` | Drain the queue and exit, for cron-style use |
| `POLL_SECONDS` | `120` | Queue poll interval, in seconds, from 1 to 31536000 (a year) |
| `REGENERATE` | `never` | `never`, `if-ours`, `always` — see [Regenerating](generated-subtitles.md#regenerating) |
| `OVERWRITE` | `0` | Older spelling; `1` means `REGENERATE=always`. Ignored when `REGENERATE` is set |
| `MIN_LANG_CONFIDENCE` | `0` | A number from 0 to 1. A scene whose detected language scores below it ends as failed instead of being transcribed. `0` is off. See [How it works](how-it-works.md#routing) |
| `REUSE_TRANSCRIPT` | `1` | Translate from an existing transcript instead of re-transcribing |
| `UPDATE_CHECK` | `1` | Once a day, ask GitHub whether a newer release exists and say so in the log and on the status page. `0` stops the container calling GitHub. Skipped on images that are not a release build — see [How it works](how-it-works.md#status-page) |
| `HTTP_HOST` | `0.0.0.0` | Status page bind address — see [SECURITY.md](../SECURITY.md#the-status-page) |
| `HTTP_PORT` | `8088` | Status page port |
| `HTTP_PASSWORD` | unset | Ask for this password on the status page and its JSON, with any user name. Without it, a page other computers can reach is warned about at startup — see [SECURITY.md](../SECURITY.md#the-status-page) |
| `PUID` | unset | Run as this UID after startup, so subtitles are not root-owned. Needs the container to start as root; unset keeps root |
| `PGID` | unset | Group to run as. Set it with `PUID`: alone it is accepted with a startup warning, because the files stay owned by root — see [SECURITY.md](../SECURITY.md#filesystem) |

## Transcription

| Variable | Default | Notes |
|---|---|---|
| `MODEL` | `large-v3-turbo` | Whisper model. `large-v3` is slower, a bit more accurate, and can translate to English. Downloaded from huggingface.co |
| `MODEL_DIR` | `/models` | Where models are downloaded; mount a volume here |
| `THREADS` | `6` | Physical performance cores, or `0` to let the library choose — see [Performance](how-it-works.md#performance-and-thread-count) |
| `BEAM_SIZE` | `5` | At least 1. Lower to `1` for ~2× speed at some accuracy cost |
| `COMPUTE_TYPE` | `int8` | CTranslate2 compute type |
| `DEVICE` | `cpu` | The published image is CPU-only; anything else is warned about at startup and the model fails to load at the first scene (the poll stops with an error; nothing is tagged failed) |
| `WORD_TIMESTAMPS` | `false` | Time cues from word timestamps instead of estimating them; slower — see [Cue timing](how-it-works.md#word-timestamps) |
| `HOTWORDS` | unset | Names and terms to expect, comma-separated — see [Names](how-it-works.md#names) |
| `HOTWORDS_FROM_LIBRARY` | `0` | Stash and Cove: also expect the names of the scene's performers |
| `EXTRA_JUNK` | unset | Lines to drop as hallucinations, comma-separated, `*` for any text — see [Hallucination handling](how-it-works.md#hallucination-handling) |
| `TRANSLATE_MODEL` | unset | Second Whisper model for speech→English, e.g. `large-v3`; a turbo model is refused — see [Turbo cannot translate](translation.md#turbo-cannot-translate) |
| `AUDIO_STREAM` | `0` | Which audio stream of a multi-audio file is transcribed: a 0-based number, or a language code (`ja`, `jpn`) for the first stream tagged with it. Missing streams fall back to `0` — see [Choosing an audio stream](how-it-works.md#choosing-an-audio-stream) |

## Translation

| Variable | Default | Notes |
|---|---|---|
| `OLLAMA_URL` | unset | e.g. `http://ollama:11434`. Unset means no LLM translation |
| `OLLAMA_MODEL` | `translategemma:4b` | See [Which model](translation.md#which-model) |
| `OLLAMA_PULL` | `1` | Auto-pull the model at startup. Ollama mode only |
| `LLM_API` | `ollama` | `ollama` or `openai` (an OpenAI-compatible server: llama.cpp, LM Studio, vLLM). See [OpenAI-compatible servers](translation.md#openai-compatible-servers) |
| `LLM_URL` | unset | Neutral name for `OLLAMA_URL`; takes precedence when set |
| `LLM_MODEL` | unset | Neutral name for `OLLAMA_MODEL`; takes precedence when set |
| `LLM_API_KEY` | unset | Sent as a bearer token in `openai` mode only. Never logged or shown on the status page |
| `TRANSLATE_MODE` | `auto` | `json`, `lines`, or auto-detect from model name |
| `OLLAMA_BATCH` | `20` | Subtitle lines per translation request |
| `LLM_CONTEXT` | `0` | Lines already translated to show the LLM with each request, 0 to 50 — see [Context and glossary](translation.md#context-and-glossary) |
| `GLOSSARY_FILE` | unset | A text file of fixed translations — see [Context and glossary](translation.md#context-and-glossary) |
| `RETRY_TRANSIENT` | `5` | Retries, with backoff from 5 minutes to an hour, for a scene whose LLM could not be reached before it is marked failed. `0` fails it at once — see [If translation fails](translation.md#if-translation-fails) |

## MoanSubs

Off by default. See [Looking on MoanSubs first](generated-subtitles.md#looking-on-moansubs-first).

| Variable | Default | Notes |
|---|---|---|
| `MOANSUBS` | `off` | `human`: before transcribing, use a human-made subtitle from MoanSubs if there is one. `any`: accept machine-made ones too |
| `MOANSUBS_URL` | `https://moansubs.org` | The server to ask |

## Output and annotation

| Variable | Default | Notes |
|---|---|---|
| `OUTPUT_FORMATS` | `srt` | `srt`, `vtt`, or `srt,vtt` |
| `ANNOTATE` | `end` | `none`, `start`, `end` |
| `ANNOTATE_TEXT` | built-in | Template for the marker cue — see [Generated subtitles](generated-subtitles.md) |
| `ANNOTATE_SECONDS` | `3.0` | How long the marker shows, at least 0.2. Use `ANNOTATE=none` for no marker |
| `ANNOTATE_GAP` | `1.0` | Pause after the last real cue |
| `ANNOTATE_SIDECAR` | `0` | Also write `<subtitle>.scriptorium.json` |

## Stash mode

Named at startup and ignored in folder mode. Everything from `PATH_FROM` down
applies to [Cove mode](#cove-mode) too.

| Variable | Default | Notes |
|---|---|---|
| `STASH_URL` | `http://stash:9999` | Leave unset in folder and Cove mode; setting it alongside `WATCH_DIRS` or `COVE_URL` is refused |
| `STASH_API_KEY` | unset | Needed when Stash has authentication on: Settings → Security |
| `PATH_FROM` | `/data` | Path prefix as Stash or Cove reports it |
| `PATH_TO` | `/data` | The same directory as this container sees it |
| `TAG_DISCOVERY` | `auto` | `true` accepts any `subs:<lang>` tag; `false` pins the list to `REQUEST_TAGS`; `auto` discovers unless `REQUEST_TAGS` was narrowed |
| `REQUEST_TAGS` | `subs:en,subs:es,subs:auto` | Fixed request list. Setting it to anything but this default turns discovery off under `auto`. A name missing at a poll is created then, so deleting one in Stash while the worker runs brings it back on the next poll; take the name out of `REQUEST_TAGS` to stop it |
| `CREATE_TAGS` | `subs:en` | Tags made at startup; others are yours to create |
| `IGNORE_TAGS` | unset | `subs:` tags to skip entirely |
| `DONE_TAG` | `subs:done` | Replaces the request tag on success |
| `FAILED_TAG` | `subs:failed` | Replaces the request tag on failure |

## Cove mode

Uses `PATH_FROM`, `PATH_TO` and every tag setting from [Stash mode](#stash-mode).
See [Cove mode](cove-mode.md).

| Variable | Default | Notes |
|---|---|---|
| `COVE_URL` | unset | e.g. `http://cove:5073`. Setting it is what turns Cove mode on. Leave `STASH_URL` and `WATCH_DIRS` unset |
| `COVE_API_TOKEN` | unset | Needed when Cove has authentication on. Its user must be allowed to read files. Never logged or shown on the status page |

## Folder mode

| Variable | Default | Notes |
|---|---|---|
| `WATCH_DIRS` | unset | Directories to watch, comma-separated. Setting it is what turns folder mode on. Leave `STASH_URL` unset |
| `WATCH_LANGS` | `auto` | What a video with no `subs.<lang>` marker near it asks for |
| `STATE_DIR` | `/state` | Where folder mode keeps its ledger. All modes also keep `history.jsonl` here when the directory exists and is writable |
| `WATCH_MIN_AGE` | `60` | Seconds a file must be untouched before it is picked up |
| `WATCH_RETRY_FAILED` | `0` | Retry files that failed on an earlier run |
| `WATCH_EXTENSIONS` | `mp4,mkv,m4v,mov,avi,webm,wmv,flv,ts,mpg,mpeg` | Video extensions to look for, without `*` or a path |
