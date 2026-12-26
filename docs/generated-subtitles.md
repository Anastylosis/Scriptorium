# Generated subtitles

## Generated subtitles say so

Every file the worker writes ends with a short cue naming what produced it:

```
[scriptorium] machine-generated subtitles · large-v3-turbo + translategemma:4b · Spanish → English · 2026-08-02
```

A transcript that was not translated names one language rather than two.

It sits **after** the last line of dialogue by default (`ANNOTATE=end`), so it
never covers the opening shot and never overlaps speech. It shows for
`ANNOTATE_SECONDS` (default 3) after a pause of `ANNOTATE_GAP` (default 1)
following the last real cue. On a scene where dialogue runs to the final frame
the marker extends a few seconds past the end of the video, which is
deliberate: tools that pair subtitles to scenes by runtime allow about twenty
seconds of slack, and a marker crammed backwards over the closing line would
be worse. A marker long enough to distort that signal is reined in.

Set `ANNOTATE=start` to put it first instead — useful if you want to know what
made a file before watching it. When dialogue begins too early to fit,
it goes at the end as usual, so every generated file carries it. `ANNOTATE=none` turns it off, and produces output
byte-identical to having never enabled it.

`ANNOTATE_TEXT` takes a template. Available placeholders: `{marker}`, `{tool}`,
`{version}`, `{asr_model}`, `{mt_model}`, `{mt_suffix}`, `{src}`, `{src_name}`,
`{dst}`, `{dst_name}`, `{languages}`, `{date}`. It must contain `{marker}`, and
is checked when the container starts rather than part-way through a
transcription. The built-in template is:

```
{marker} machine-generated subtitles · {asr_model}{mt_suffix} · {languages} · {date}
```

## Regenerating

The `[scriptorium]` marker is how a later run recognises its own work. Files
carrying the `[stash-subs]` marker — this project's name before it was
renamed — are recognised too, forever:

| `REGENERATE` | Behaviour |
|---|---|
| `never` (default) | Leave any existing subtitle alone |
| `if-ours` | Replace files carrying the marker; never touch hand-made or downloaded ones |
| `always` | Replace everything in the languages asked for |

`if-ours` is the one worth knowing about — it lets you re-run the whole library
with a better model without destroying subtitles you wrote or sourced yourself.
Corrections made to a file that still has the marker are lost, so take the
marker line out of a subtitle you have edited. In folder mode, finished videos
are only offered again once `ledger.json` is deleted; see
[Folder mode](folder-mode.md#what-stops-it-doing-the-same-file-twice).
It only recognises files written with an annotation, so it does nothing useful
for anything produced while `ANNOTATE=none`.

`OVERWRITE=1` still works and means `always`.

### Fixing the timing without transcribing again

Subtitles made before 0.9.1 can hold a line on screen for minutes, and wrote
long sentences as one block. `scripts/retime.py` applies the current rules to
those files: end times move earlier, long blocks are split, and no word
changes. Without `--write` it only counts:

```sh
docker run --rm -v /path/to/videos:/media \
  --entrypoint python3 ghcr.io/anastylosis/scriptorium:latest \
  /app/scripts/retime.py /media
```

To change the files, add `--backup /some/mounted/folder --write`; every
original is copied there first, and a file is only changed once its copy is
complete. Files without our marker are left alone.

Do not run it on subtitles made with `WORD_TIMESTAMPS=1`. Their end times are
already the real ones, and it would shorten them to the time they take to read.

## VTT and provenance

`OUTPUT_FORMATS=vtt` writes WebVTT instead of SubRip; `OUTPUT_FORMATS=srt,vtt`
writes both, which gives Stash two caption tracks for the same language.

WebVTT has real comments, so a `NOTE` block at the top carries the full
provenance as JSON — the models, the languages, the date, the cue count. It is
invisible to every player. The visible marker cue is still written; the note is
extra.

`ANNOTATE_SIDECAR=1` writes the same JSON to `<subtitle>.scriptorium.json`. Off
by default, because it puts a second file in your media folder to record
something the marker already says. Stash ignores the extension.

The exact wire format of the marker and the JSON is specified in
[spec/provenance/SPEC.md](../spec/provenance/SPEC.md).

## Looking on MoanSubs first

[moansubs](https://moansubs.org) is a shared subtitle database. With
`MOANSUBS=human` each video is looked up there before it is transcribed, and a
subtitle a person made is downloaded instead. `MOANSUBS=any` takes a
machine-made one as well, when there is no human-made one.

**What is sent.** The first 5 of the 16 characters of the file's hash (oshash)
and, if known, its visual fingerprint (phash) in five pieces. The server
answers with everything in those groups and the comparison is done here, so it
is not told which one matched, though a download names the subtitle fetched.
Together the five pieces are the whole phash. No title, path or name is sent.
In Cove and Stash mode, nothing is sent for videos you have not tagged.

**What matches.** The very same file, or the same video in another encode:
a phash at most 4 bits apart and a length within a second. The phash comes from
Stash or Cove, so generate it there; without it, and always in folder mode,
only the identical file is found, which is rare. A subtitle people voted down,
reported out of step, or marked as forced is passed over, as is one that runs
past the end of the video.

**What is written.** The subtitle under its usual name, without the
`[scriptorium]` marker, since it is not ours. It therefore counts as hand-made:
`REGENERATE=if-ours` leaves it alone. In folder mode it is still redone when
the video itself is replaced, unless you have edited it since. A machine-made
one keeps the marker it came with. When several languages are asked for, the
spoken one is looked up first and the others are translated from it.

The spoken language is still detected first. If MoanSubs does not answer, the
video is transcribed as usual and the server is left alone for ten minutes.

## Sharing what you make

Scriptorium needs no account and no API key. It talks to your own Stash or
Cove and your own LLM server, downloads the Whisper model from Hugging Face,
and asks GitHub once a day for a newer release (`UPDATE_CHECK=0` stops that).
MoanSubs is only contacted if you turn it on. The whole list is in
[SECURITY.md](../SECURITY.md#network).
Sharing a subtitle it made is a separate tool and a deliberate step, and
nothing here changes if you never take it.

[moansubs](https://moansubs.org) is a subtitle database that identifies a
video by what it *is* rather than what it is called, and
[MoanDrop](https://github.com/Anastylosis/MoanDrop) is its client:

```sh
moandrop match --lang en --write "Some Scene.mp4"    # is one already out there?
moandrop push --generated "Some Scene.mp4" "Some Scene.en.srt"
```

Worth doing in that order. A subtitle somebody typed out by hand beats
anything transcribed from the audio, and finding one saves you the CPU time.

The marker Scriptorium writes into every file it generates is also how
moansubs labels a track as machine-made, so a subtitle from here is labelled
as such whether or not the uploader remembers the flag.
