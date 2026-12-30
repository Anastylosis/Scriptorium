# How it works

There are three ways in — [a watched folder](folder-mode.md),
[Stash tags](stash-mode.md) and [Cove tags](cove-mode.md) — and they are the
same worker underneath. The longer-term direction is a general self-hosted
transcription and translation service with per-backend plugins; a mount, a
Stash library and a Cove library are the backends that exist today.

## Routing

| Audio | Wanted | Route |
|---|---|---|
| anything | the language being spoken | Whisper transcribe |
| anything | `subs:auto` | Whisper transcribe in the detected language |
| non-English | `subs:en` | Whisper translate, or `TRANSLATE_MODEL`, or the LLM |
| anything | any other language | Whisper transcribe → LLM translation |

Spanish audio asked for in Spanish is the first row; Japanese audio asked for
in French is the last. Only English has a route of its own, because English is
the only language Whisper can translate *into* — every other target is the
transcript passed to the LLM, whatever the pair. The default turbo model
cannot do the third row by itself; see
[Turbo cannot translate](translation.md#turbo-cannot-translate).

Source language is detected by sampling 45 seconds from the 25%, 50% and 75%
marks of the file rather than trusting the first 30 seconds — intros and music
fool the built-in detection constantly. A file of five minutes or less is
sampled from the start.

The detected language picks the output filename and the route for every
target, so a wrong guess is expensive. `MIN_LANG_CONFIDENCE` (0 to 1, off by
default) sets a floor: below it the scene fails with `language detection too
uncertain: en at 27% (MIN_LANG_CONFIDENCE=0.5)` and nothing is transcribed or
written. The floor applies to every scene. A file with no speech tends to
score low, so with a floor set such files end failed rather than as "no
speech".

Audio is decoded in-process through PyAV, which faster-whisper already depends
on, so the image ships no `ffmpeg` binary and writes no temporary wav files. If
you hit a container PyAV cannot open, an `ffmpeg` on `PATH` is used instead —
add one in a derived image and it will be picked up.

## Hallucination handling

Whisper invents dialogue during long stretches of non-speech. Three defences are
built in:

- **Silero VAD** strips silence before decoding.
- **`condition_on_previous_text=False`** prevents one bad segment from poisoning
  everything after it.
- A post-filter drops segments with high no-speech probability, absurd
  compression ratios, known junk phrases ("Subtitles by...", "Thanks for
  watching", URLs), and any line repeated three times running.

For lines that keep turning up in your own files, list them in `EXTRA_JUNK`,
separated by commas: `EXTRA_JUNK=see you next time,subs by *`. A phrase drops a
line only when it is the whole line. Case and punctuation do not matter, and
`*` stands for any text, so `see you next time` leaves "See you next time,
Anna" alone and `see you next time*` drops both. A Whisper segment is judged as
a whole, before long ones are split.

A fourth defence is about timing rather than text. Because the VAD decodes a
timeline with the silence cut out, a segment's *end* is restored to the far
side of whatever was removed, and a two-word line can come back holding the
screen until the next person speaks — minutes, on sparse audio. The giveaway
is cues that are exactly contiguous, which real speech never is. Every cue is
therefore capped at 7 seconds (the usual broadcast ceiling for one subtitle),
floored at 1.2 so a single word is readable, and trimmed back if the next cue
starts sooner. Short text gets less than 7: a cue stays up for its length at
15 characters a second plus one second, so a two-word cue with a stretched end
is gone in about 1.5 seconds. Chinese, Japanese and similar characters count
as three, since each carries more. Subtitles written before 0.9.1 can hold the
screen this way.

A segment longer than 84 columns (two 42-column lines; a Japanese or Chinese
character is two columns, a Latin one is one) is split into
consecutive cues, after sentence punctuation where there is any, then after
commas, then at spaces, then anywhere for languages written without spaces.
The segment's time is shared out in proportion to each piece's length, so
this is an estimate: where the words fall inside a sentence is not known.
A piece too short to be shown for its share of the time is merged into its
neighbour rather than flashed or overlapped, with what separated them
restored (one space for any run of spaces, or nothing inside unspaced text), so without word timings a cue can
run past 84 columns (about 4% of cues in a realistic mix, up to roughly 127).
`WORD_TIMESTAMPS=true` times them properly, though a cue can still run past 84
columns there: segments that start together are merged, up to two screens
(168 columns), because the earlier one has no room to be shown.

### Word timestamps

Set `WORD_TIMESTAMPS=true` to recover the true end instead of bounding it.
faster-whisper then reports when each word was spoken, and a cue starts at its
first word and ends at its last. A cue longer than 84 columns (two 42-column
lines, counting full-width characters twice) is also split into consecutive cues, each timed from its own words,
breaking after sentence punctuation where there is any and at the longest
pause otherwise. The 7-second ceiling, 1.2-second floor and trimming still
apply as a backstop; the reading-speed limit does not, because the word
timings are the true ends. Languages written without spaces work the same way.
This makes transcription slower, so it is off by default; with it off the
output is unchanged.

## Names

Whisper spells an unfamiliar name however it sounds. Told which names to
expect, it usually gets them right:

- `HOTWORDS=Anna Example,Exampleville` applies to every video.
- `HOTWORDS_FROM_LIBRARY=1` adds the performers Stash or Cove lists for the
  scene being transcribed.
- In folder mode, a text file called `subs.names` holds names for its folder
  and everything below, one per line; `<video>.subs.names` holds them for one
  video. The nearest one wins, as with markers. Adding a file does not redo a
  video that is already finished.

Off by default, because a hint is also a temptation: Whisper can hear a name
that was not said. Keep the list to names likely to be spoken. Whisper reads
only about the first 220 tokens (some 60 names), with `HOTWORDS` first. A cue
that repeats the whole list, which happens over silence, is dropped.

## Performance and thread count

Set `THREADS` (default 6) to your **physical performance-core count**, not
total threads. On hybrid Intel CPUs (12th gen and later) the efficiency cores
drag whisper throughput down when work gets spread across them:

| CPU | `THREADS` | Optional pinning |
|---|---|---|
| 6P / 0E | `6` | not needed |
| 8P / 4E | `8` | `cpuset: "0-15"` |
| 8P / 8E | `8` | `cpuset: "0-15"` |

Expect roughly **5–10× realtime** with `large-v3-turbo` at int8 on a modern
x86 desktop or NAS CPU — a 40-minute scene in 4–8 minutes. RAM use is about
2 GB. ARM machines are slower; the image runs there but the numbers above do
not apply.

`BEAM_SIZE=1` is roughly twice as fast at some accuracy cost.

**Batched decoding is not used.** faster-whisper can decode several stretches
of audio at once, and publishes figures twice as fast for the `small` model.
With `large-v3-turbo` on 6 threads, 13 minutes of test speech with pauses and
noise took 175 s instead of 184 s, with 8.2% of words wrong instead of 5.2%
and 3.6 GB of memory instead of 2.1 GB.

If a particular scene comes out badly — any language — set `MODEL=large-v3`
and ask for it again. Slower, a bit more accurate on accented, quiet or noisy
audio, and a 3 GB download rather than 1.6 GB.

**There is no GPU path today.** The published image carries CPU wheels and no
cuDNN, so `DEVICE=cuda` has nothing to load — and because the model is loaded
lazily, the failure arrives at the first scene rather than at startup, as a
poll-level error that tags nothing. The
worker warns about it on the way up. CPU is the supported configuration and
the numbers above are what it gives you.

## Choosing an audio stream

By default the first audio stream is transcribed. On a file with several
(say Japanese plus an English dub), set `AUDIO_STREAM` to a 0-based number or
to a language code such as `ja`; a code picks the first stream whose language
tag names that language, and `jpn` and `ja` are treated alike. If the number
does not exist or no stream matches, the scene uses stream 0 and the log says
so once.

Language detection samples the chosen stream. A non-default stream is also
decoded into memory before transcription, because faster-whisper only decodes
the first stream of a path itself: 16 kHz mono float32 is about 230 MB per
hour of audio. With the default, the file path is passed through as before and
nothing is held in memory.

## Status page

`http://<host>:8088` (`HTTP_PORT`)

The page updates itself every two seconds without reloading, and works on a
phone. It shows:

- **State**: the scene being worked on, a real progress bar (how far into the
  media Whisper has decoded), speed as a multiple of realtime, an ETA, and the
  language heard with its confidence. The buttons start a poll now, or pause
  and resume the worker.
- **Queue**: the scenes next in line, and those held back, each with the reason
  and when it is next tried.
- **History**: how each scene ended and why, from the last 1000. Search it by
  title, path or reason, or show only the failures. The page lists the newest
  20 that match.
- **Log**: the last 200 lines.

**Retry** beside a failed scene asks for it again: in Stash and Cove it puts
the request tag back and takes `subs:failed` off, and in folder mode it reopens
the video in the ledger. A scene waiting out a retry delay is tried at the next
poll instead. While a scene is being worked on, the request waits for it to
finish. Only the latest attempt at a scene has the button, and only if it was
recorded by 0.13 or later: older entries do not say which tags were asked for. Scenes are found by their
id, so use a new `STATE_DIR` when you point Scriptorium at another library.

**Settings** lists every setting in force, with those changed from their
default standing out, and whether the library, the translation server and
MoanSubs answered when last used. It is read only, and keys and passwords show
as "set" or "not set".

Without JavaScript the page reloads every 5 seconds instead.

There is no password unless you set `HTTP_PASSWORD`; do not publish port 8088
to the internet. See [SECURITY.md](../SECURITY.md#the-status-page).

The running version is at the top of the page, and in `/json` as `version`.
Only released images report a real number; a `master` or `sha-` image
reports `0.0.0`, because it was not built from a version tag and its
output should not claim one. The image tag says which build it is.

A release image also asks GitHub once a day whether a newer release exists.
If one does, the log says so once per version, the page shows a notice, and
`/json` carries it as `update` (`version` and `url`; `null` otherwise). Nothing
is downloaded or restarted. A build newer than the latest release is not
reported, a lookup that fails is ignored, and `UPDATE_CHECK=0` turns the
lookup off. Images with no release tag skip it.

`http://<host>:8088/json` returns the same state as JSON if you'd rather
poll it from somewhere else. `/healthz` answers `ok` while the page is up,
without a password. Times are seconds since 1970, and lengths are in seconds.

| Field of `/json` | Meaning |
|---|---|
| `version` | The running version |
| `library` | `stash`, `cove` or `folder` |
| `status` | `starting`, `idle`, `working`, `paused` or `error` |
| `paused` | Whether it is paused, or will be after the current scene |
| `stage` | What it is doing with the scene, or why it is in `error` |
| `poll_note` | What came of the last button or retry, until the next poll |
| `started`, `next_poll` | When it started; when it looks for work again, `null` while working |
| `queue`, `upcoming` | How many scenes are waiting, and the first 50: `id`, `title`, `targets` |
| `held_count`, `held` | How many are held back, and the first 50: `id`, `title`, `why`, `tries`, `budget`, `due` |
| `scene`, `scene_id`, `started_scene` | The scene being worked on, its id, and since when |
| `targets`, `target` | The languages it is asked for, and the one in hand |
| `source_lang`, `lang_confidence` | The language heard, and how sure that is, from 0 to 1 |
| `duration`, `position` | Its length, and how far the work has got |
| `request_tags` | The requests now being accepted |
| `health` | For each server used: `ok`, `detail`, and `at`, when that was seen |
| `update` | A newer release, or `null` |

The scene fields are `null`, zero or empty when nothing is being worked on.
Texts such as `why` and `detail` are for people, and their wording changes.
Anything else in the answer belongs to the page.

`http://<host>:8088/history` returns the last 100 finished scenes as JSON,
newest first, each with `at`, `id`, `title`, `path`, `ok`, `summary`, `library`
and `asked` (the request tags). `at` is a local time as text, and the wording of
`summary` may change. After v1.2.0 each also has `key`, which `/retry` takes, and
`retry`: `possible`, `asked` when it is waiting to be tried again, or `null`; and
`/history?limit=1000` gives up to 1000. They
are also appended to `history.jsonl` in `STATE_DIR` (trimmed to 1000 lines at
startup), so they survive a restart. Where that directory does not exist or
is not writable, as is common in Stash mode, the history is kept in memory
only and the startup log says so. Nothing is recorded in `DRY_RUN`.

After v1.2.0 there is also `/settings.json`, whose `settings` lists what the
Settings page shows, each with `group`, `name`, `value` and `changed` (from its
default); keys and passwords are "set" or "not set". `/log` has the log's `lines`.

The buttons are `POST` requests to `/poll`, `/pause`, `/resume` and `/retry`, the last
with a form field `key` from `/history`. With `Accept: application/json` they answer
`{"ok": true, "note": "..."}`. `/retry` answers HTTP 409 when there is nothing to try
again.

```sh
curl -X POST -H "Accept: application/json" http://nas:8088/pause
```

Nothing to install — it's the Python standard library, running in a thread
alongside the worker. It comes up before the model download, so you can watch
a first start too.
