# Troubleshooting

## Captions don't appear after processing

Stash attaches a caption only when a scan walks the *subtitle file itself*. It
rejects `.srt` and `.vtt` as media and then associates them from that
rejection branch, so the scan has to be pointed at a path whose walk reaches
the sidecar.

The per-scene **Rescan** button does not: it scans the video file's own path,
the walk contains one `.mp4`, and the `.srt` beside it is never enumerated.
Nothing is attached, and nothing is logged. Rescanning the scene as many times
as you like will not change that.

Scan the **directory** instead, from Settings → Tasks. Confirm the naming is
exactly `scene.mp4` + `scene.en.srt` — same folder, same basename, bare
two- or three-letter code. A regional code such as `.pt-BR.srt` never attaches;
see [Language codes](stash-mode.md#language-codes).

If the subtitle was written by [folder mode](folder-mode.md), Stash has not
been asked to scan at all: run the library in [Stash mode](stash-mode.md)
instead.

**In Cove**, the caption attaches when the *video* is rescanned, which the
worker asks for after each video that gained a language. The rescan runs in
the background, so give it a few seconds. If the caption still is not there,
rescan the video from Cove. Do not scan the folder: Cove 1.8.0 does not attach
a subtitle to an existing video that way, and imports it as a Text item
instead. See [How the caption reaches Cove](cove-mode.md#how-the-caption-reaches-cove).

## Subtitles show up in Cove as Text items

A library scan in Cove imports `.srt` and `.vtt` files as Text items. That is
Cove's behaviour; the worker only ever rescans single videos, which does not
do it. The captions on the videos are unaffected, and the Text items can be
deleted.

## Why is this scene tagged failed?

The history on the status page gives the reason per language, with a button to
try again. The same is at `http://<host>:8088/history` as `summary`, and in `history.jsonl` in `STATE_DIR` if you
mount one. The log shown on the status page only holds the last 200 lines and
is gone after a restart. A scene that failed with `language detection too
uncertain` was stopped by `MIN_LANG_CONFIDENCE`; lower it or set it to 0.

## `shares its subtitle name with <other video>`

Two videos in one directory with the same name apart from the extension
(`clip.mkv` and `clip.mp4`) both want `clip.<lang>.srt`. That is the only name
Stash, Cove and the usual players pair with either of them — `clip.mkv.en.srt`
belongs to no video — so the second would overwrite the first. The video whose
filename sorts first gets the subtitle; the other is refused with this reason
(the scene ends failed, nothing is written) rather than replace it. Stash and
Cove attach `clip.en.srt` to both videos, so the one file serves the pair.
Rename one video if they really are different content.

Only a video that is itself asking for subtitles counts. In Stash and Cove a
`clip.mkv` with no `subs:` tag does not block `clip.mp4`. In folder mode every
video with a watched extension is asking, marker or not (`WATCH_LANGS` applies
to all of them), so only an extension outside `WATCH_EXTENSIONS` is no rival.

One exception, for Stash and Cove: with `REGENERATE=if-ours` or `always`, a
subtitle this tool wrote is not replaced while a same-name video that is not
asking for subtitles sits beside it, because it may be that video's
transcript. (If both are tagged in the same poll, the one whose filename sorts
first replaces it.) The scene
fails with `its subtitle may belong to clip.mkv`. Delete the subtitle (or the
spare video) and tag it again. A single video regenerates as usual.

## `Stash HTTP 401`

Authentication is on. Generate an API key in Settings → Security and set
`STASH_API_KEY`.

## `HTTP 301` from Stash, Cove or the LLM server

The worker does not follow a redirect to another host or port, because urllib
would send the API key or token along to that address. The request fails and
the error shows the 3xx status. Set the URL to the address that answers
directly (the one the redirect points to). A redirect that stays on the same
host and port is followed.

## `Cove refused COVE_API_TOKEN` or `blank file paths`

The first means Cove answered 401 or 403: the token was mistyped or revoked.
Create a new one in Cove's settings.

The second means the token works but its user may not read files, so Cove
sends every path empty. Give the user that permission, or use a token of a
user who has it. Without paths, no video can be found on disk.

## GraphQL field errors

Stash's schema shifts between releases. Open
`http://<host>:9999/playground` and check the mutation and filter names against
what the worker sends.

## Path not visible to this container

Stash and the worker must see the same video at the same container path. If
they cannot, set `PATH_FROM` / `PATH_TO` to map between them — see
[Paths must match](stash-mode.md#paths-must-match).

A scene whose file is missing is marked `subs:failed` only while some other
queued scene's file is visible at that moment, which shows the mount and the
mapping are working and this one file is really gone. If the folder that held
it is there but empty, as when one of several mounts drops, the scene keeps its
request instead and is looked at again on the next poll while the rest of the
queue carries on. Deleting the only video in a folder looks the same from here:
clean the library, or remove the request tag. If the folder itself is gone, not
just empty, its scenes count as deleted and are marked failed. If no scene's file is visible — a wrong
`PATH_TO`, a media mount that is not there, or one that drops halfway through
the queue — nothing is tagged. The status page shows an error naming
`PATH_FROM` and `PATH_TO`, the worker stops working through that poll, and it
looks again on the next one. Fix the mount and the queue carries on with
every request still in place.

The flip side: a missing file that is the only scene in the queue gives no
evidence either way, so the error stays until the file is back or its
request tag is removed.

When the outcome itself cannot be recorded, because Stash or Cove refuses the
change or `STATE_DIR` is full, the scene is held back and tried again after 5
minutes, then 10, up to an hour.

## Model will not load, or the media folder is not writable

A model that will not load says nothing about a particular scene, so it tags
none. The status page shows an error (`could not load model ...`), nothing is
tagged `subs:failed`, and the worker tries again on the next poll with every
request still in place. Check the network route to Hugging Face, free space
under `/models`, and `DEVICE`. `TRANSLATE_MODEL` is loaded before a scene
that needs it is worked on, so when it will not load the poll stops the same
way, with nothing written or tagged, until the model loads. A scene that does not
need English never loads it.

A folder that is not writable (`... is not writable by this container`),
which includes a full disk or a used-up quota, is
told apart by its neighbours. If no queued scene sits in a writable folder,
the whole poll stops the same way, with nothing tagged. If others do, only the
scenes in the read-only folder are tagged `subs:failed` and the rest carry on;
once the mount is fixed, re-add the request tag. In folder mode nothing is
recorded for them, so they are offered again on every poll and succeed once the
folder is writable. Check the mount is not
read-only and that `PUID`/`PGID` may write to it (the command is in
[SECURITY.md](../SECURITY.md#filesystem)). A scene whose subtitles
already exist, or are covered by an equivalent spelling such as `.eng.srt`, and
that would not be rewritten, is not held up by this.

A subtitle that is refused only once it is made, because the disk filled up
meanwhile, is tried again later with the same backoff as an unreachable LLM
(`RETRY_TRANSIENT`) and then fails: each attempt is a whole transcription.

## `WATCH_DIRS and STASH_URL are both set`

One container reads one library. Unset `STASH_URL` for folder mode, or unset
`WATCH_DIRS` to keep talking to Stash.

The same goes for `COVE_URL` alongside `WATCH_DIRS` or `STASH_URL`. Run one
container per library if you have several.

## `Ollama unreachable` or `Name or service not known`

A DNS error like `Name or service not known` from the translation step means
the worker cannot reach Ollama. The `ollama` service in the example compose
sits behind a profile, so `docker compose up -d` does not start it:

```sh
docker compose --profile translate up -d
```

Setting `OLLAMA_URL` on its own is not enough. The same problem is reported at
startup as `Ollama unreachable at ...`.

The transcript in the spoken language is still written before the translation
is attempted, so nothing but the translation is lost. The scene keeps its
request and is retried with backoff (`RETRY_TRANSIENT`) — see
[If translation fails](translation.md#if-translation-fails).

## English subtitles are skipped for non-English audio

The default `large-v3-turbo` cannot translate. Set `OLLAMA_URL` or
`TRANSLATE_MODEL=large-v3` — see
[Turbo cannot translate](translation.md#turbo-cannot-translate).

## `DEVICE=cuda` fails on the first scene

There is no GPU path: the published image carries CPU wheels and no cuDNN.
Leave `DEVICE` at `cpu`. See
[Performance](how-it-works.md#performance-and-thread-count).

## A scene comes out badly

Set `MODEL=large-v3` and ask for it again. Recurring junk lines specific to
your files can be dropped with `EXTRA_JUNK` — see
[Hallucination handling](how-it-works.md#hallucination-handling).

## Does the container call GitHub?

Yes, once a day, from release images only, to see whether a newer version
exists (see [SECURITY.md](../SECURITY.md#network)). It needs no credentials and
a failure is silent. On a box with no route out it simply never reports. Set
`UPDATE_CHECK=0` to stop it.
