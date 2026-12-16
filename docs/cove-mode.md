# Cove mode: taking requests from Cove tags

[Cove](https://yourcove.net) works like Stash here: tag a video `subs:en`,
`subs:auto`, or any language you like, and it is picked up on the next poll.
The tag is swapped for `subs:done` and the caption shows up on the video. Only
videos you tag are read.

Tested against Cove **1.8.0**. Another version is named in the log at startup,
and everything is expected to keep working, but 1.8.0 is the release this was
checked on.

## Setup

Copy `docker-compose.cove.example.yml` to `docker-compose.yml`, point the
first volume at your video library, and start it:

```sh
curl -o docker-compose.yml https://raw.githubusercontent.com/Anastylosis/Scriptorium/master/docker-compose.cove.example.yml
$EDITOR docker-compose.yml
docker compose up -d
```

Set `COVE_URL` to where the worker can reach Cove, e.g. `http://cove:5073`.
Setting it is what turns Cove mode on. Leave `STASH_URL` and `WATCH_DIRS`
unset: either alongside `COVE_URL` is refused at startup.

If Cove has authentication on, create an API token in Cove's settings and set
`COVE_API_TOKEN`. The token's user must be allowed to read files. Cove gives
a token without that permission blank file paths, and the worker refuses to
start rather than look for videos at an empty path:

```
startup failed: Cove returns blank file paths to this token, so no video can
be found on disk. Give COVE_API_TOKEN permission to read files, or use a token
of a user who has it.
```

A revoked or mistyped token is also caught at startup, not at the first video.

### Paths must match

The worker needs to see your videos at the same path Cove reports for them,
read-write, because the subtitle is written beside the video. If Cove has
`/media/movie.mp4` mounted from `/volume1/media`, mount the same host directory
at `/media` here. If you cannot, set `PATH_FROM` (the prefix as Cove reports
it) and `PATH_TO` (the same directory as this container sees it). These are
the same two settings Stash mode uses.

## How you use it

1. In Cove, select one or more videos and add a tag:
   - `subs:en`: English subtitles
   - `subs:auto`: subtitles in whatever language is actually spoken
   - `subs:<code>`: any language, see
     [Language codes](stash-mode.md#language-codes)

   You can add more than one; each produces its own file.
2. Wait. The worker polls every 2 minutes (`POLL_SECONDS`) and works through
   the queue one video at a time, in path order.
3. When a video is finished, the request tag is replaced with `subs:done` (or
   `subs:failed`), and Cove is asked to rescan that video so the caption
   attaches.

Done versus failed, the tags made for you, and how to restrict which tags are
honoured all work exactly as in [Stash mode](stash-mode.md#how-you-use-it). So
do the language-code rules: Cove reads a caption suffix the way Stash does,
so `.pt-BR.srt` is filed as having no language, and regional codes are refused
for the same reason.

The tag swap adds `subs:done` and removes the request tag as two separate
changes, each merged by Cove. Nothing else on the video is rewritten, so a tag
you add while a long video is being transcribed is kept.

## How the caption reaches Cove

A new caption attaches when Cove **rescans that video**. After each video that
gained a new language, the worker asks for exactly that: one rescan per video,
straight after the video is done. A rewritten caption that Cove already lists
needs no rescan and does not get one.

The worker never asks for a directory scan. On Cove 1.8.0 a scan of the folder
does not attach a new subtitle to a video Cove already has, and it imports the
`.srt`/`.vtt` file as a separate Text item instead.

Your own library scans behave the same way. **If you scan the library in
Cove, the generated subtitles appear as Text items.** That is Cove's
behaviour, not something this worker does. The captions on the videos are
unaffected.

The rescan runs in the background on Cove's side, so the caption can take a
few seconds to appear after the log says the file was written.

## Work Cove already has

As with Stash, the worker reads the captions Cove lists for each queued video
before doing anything. A language you already have, even spelled differently,
is skipped: a `clip.eng.srt` covers a request for `subs:en`. See
[Work Stash already has](stash-mode.md#work-stash-already-has); all of it
applies here, except the rescan rules, which are described above.

If a caption still does not appear, see
[Troubleshooting](troubleshooting.md#captions-dont-appear-after-processing).
