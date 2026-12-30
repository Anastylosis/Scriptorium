# For AI apps

`scriptorium mcp` lets an AI app such as Claude Desktop talk to your worker: "is it
still working?", "why did that one fail?", "make Polish subtitles for this film". It is
a [Model Context Protocol](https://modelcontextprotocol.io) server over stdio.

It runs on your computer, where the AI app is. The worker can be on the same computer
or on a NAS, in Docker or not.

## Quick start

**1. Install it.** It is an optional part of [the installed Scriptorium](without-docker.md),
not of the Docker image:

```sh
uv tool install --python 3.12 "anastylosis-scriptorium[mcp]"
```

**2. Tell it where the worker is.** `scriptorium --init` creates the settings file and says
where it is. If the worker runs on this computer from that file, there is nothing to add.
For a worker in Docker on a NAS, add its address:

```
MCP_WORKER_URL=http://nas:8088
MCP_WORKER_PASSWORD=the HTTP_PASSWORD of that worker, if it has one
```

and one of these, for requests:

```
STASH_URL=http://nas:9999
STASH_API_KEY=...
```
```
COVE_URL=http://nas:9001
COVE_API_TOKEN=...
```
```
MCP_FOLDERS=films=/mnt/nas/films,shows=/mnt/nas/shows
```

Without any of them the AI can only look.

**3. Connect your app.** Claude Desktop, in `claude_desktop_config.json` (Settings →
Developer → Edit Config):

```json
{
  "mcpServers": {
    "scriptorium": {
      "command": "scriptorium",
      "args": ["mcp"]
    }
  }
}
```

Claude Code:

```sh
claude mcp add scriptorium -- scriptorium mcp
```

Other apps that run local MCP servers take the same command and arguments. Use the full
path to `scriptorium` if the app does not find it.

**4. Restart the app and ask** "What is my subtitle worker doing?" It should call
`worker_status`.

**5. Allow more, if you want it.** So far the AI can look, and ask for one video at a
time. To let it ask for whole folders and run the worker, add this to the settings file
and restart the app:

```
MCP_ALLOW=bulk,control
```

What each group does is under [Allowing more](#allowing-more).

### Things to ask

- "Is the worker stuck?" "Why did the last video fail?"
- "Which of my films have no Polish subtitles?"
- "What is waiting for subtitles?"
- "Make Polish subtitles for this film."

With `MCP_ALLOW=bulk`: "Show me what asking for Polish for the whole noir folder would do."
Then: "Do it."

With `MCP_ALLOW=control`: "Pause the worker." "The translation server was off last night. Try
those videos again." "Take the Polish requests back."

## What it can and cannot do

| Tool | What it does | Changes |
|---|---|---|
| `worker_status` | what the worker is doing, what waits, what is held back and why, whether its servers answer, and where requests go | nothing |
| `recent_results` | the last 1000 finished videos, with a search: what was made, what failed and why | nothing |
| `worker_settings` | the settings the worker runs with; keys and passwords only as set or not set | nothing |
| `worker_log` | the last 200 lines of its log, with a search | nothing |
| `find_videos` | videos by name or folder: what each asks for, and which subtitles it has | nothing |
| `request_subtitles` | asks for one video in one language | adds a request |
| `request_preview` | what asking for a folder or several videos would do | nothing |
| `cancel_preview` | what taking requests back would do | nothing |
| `retry_preview` | which failed videos the worker would try again | nothing |

- A request is the one you would make yourself: an empty `<video>.subs.<lang>` or
  `subs.<lang>` file in [folder mode](folder-mode.md#asking-for-a-language), a `subs:<lang>`
  tag in [Stash](stash-mode.md) or [Cove](cove-mode.md). The worker does the rest, in its
  turn.
- It never writes, changes or deletes a subtitle or a video, whatever you allow. The
  worker does what its own settings say: with `REGENERATE` at `never`, the default,
  subtitles that exist are kept. A preview says so when the worker is set otherwise.
- There is no tool to redo a subtitle that exists. How you do it is under
  [Regenerating](generated-subtitles.md#regenerating).
- In folder mode it writes only in the folders you list, and not through links.
- A video's own request file replaces its folder's, and a folder's the ones above it. So the
  languages in force before are written out too and still get made. That includes the
  worker's `WATCH_LANGS`, if it is known: from a worker newer than v1.2.0, or from the settings
  file if the worker runs here. Otherwise the answer says that it no longer applies to that
  video.
- The AI cannot change settings or choose the servers.

**What the AI sees leaves your computer** when the AI runs in the cloud: titles and paths of
your videos, the history, the settings and the log go to the company behind it. To
keep some of it out, disable those tools.

## Allowing more

`MCP_ALLOW` names what else the AI may do. Without it, these tools do not exist, also after an
update.

| Group | Tool | What it does | Needs a preview |
|---|---|---|---|
| `bulk` | `request_many` | makes the requests of a `request_preview` | yes |
| `control` | `pause_worker` | pauses the worker after the video in hand | |
| `control` | `resume_worker` | lets it go on | |
| `control` | `poll_now` | has it look for requests now | |
| `control` | `retry_videos` | has it try the videos of a `retry_preview` again | yes |
| `control` | `cancel_requests` | takes back the requests of a `cancel_preview` | yes |

**First a preview, then the act.** The AI calls a preview and shows you what would change. After
your yes it passes on the `preview_id`, and `only` for some of the changes. It can give
nothing else, so nothing you were not shown can happen. A preview works once, for an hour, until
the next one of its kind, and until the app closes. What is no longer as it was shown is left
alone and reported.

The server cannot see whether you were asked. Keep your app's approval prompts on for these
tools: a title or a log line can be written to mislead an AI.

**What a preview shows.** Counts first, then a list in parts: `changes` with every request file or
tag, `videos` with every video that then asks for something else, or `skipped` with the reason. In
Stash and Cove `total_minutes` is how long the videos are together; expect a fifth to a
tenth of that as work on a modern processor. If you have not allowed the group, `by_hand` has the
commands or steps to do it yourself.

**A folder** includes everything below it. In folder mode the request also counts for videos you
put there later. In Stash and Cove, a folder is a full path as they show it, and at most 500
videos go into one preview. Reading a folder may take 30 seconds; for a larger one, name a folder
inside it.

**Taking requests back** is also how you undo a `request_many`. It takes back all requests for that
language in the folder, older ones too, so look at the preview, or name the videos. A video
without its own request then asks for what its folder or `WATCH_LANGS` says. Subtitles that were
made stay. To undo it, ask again. A video being worked on is finished as it was asked for. In folder
mode, a request that comes from a folder above is taken back there, not for one video.

**When it takes long,** an act stops after about 30 seconds and lists what it did not reach. A
new preview has the rest.

## An older worker

The worker may be older than this part. With v1.2.0:

- `worker_settings` and `worker_log` answer `worker_too_old`, and `recent_results` has the last 100.
- `retry_preview` answers `worker_too_old`: press Retry on the status page. In Stash and Cove,
  asking for the video again does the same.
- The previews cannot say whether existing subtitles would be made again.
- A folder that nobody asked for yet is left out of a `request_preview`, with the reason
  `default_unknown`, since that worker does not say what a new request would replace.
- Everything else works.

## Settings

| Setting | |
|---|---|
| `MCP_WORKER_URL` | address of the worker's [status page](how-it-works.md#status-page); without it, this computer and `HTTP_PORT` |
| `MCP_WORKER_PASSWORD` | its password; without `MCP_WORKER_URL`, `HTTP_PASSWORD` is used |
| `MCP_FOLDERS` | folder mode: the folders where the AI may ask for subtitles, as `name=full path`, separated by commas. Paths as this computer sees them. Name the folders the worker watches, not ones inside them: a request file above a folder listed here is not seen. Without it, `WATCH_DIRS` |
| `MCP_ALLOW` | [groups](#allowing-more) of tools that do more, separated by commas: `bulk`, `control` |
| `MCP_DISABLED_TOOLS` | tools to leave out, separated by commas. A tool that acts on a preview goes with its preview |

They go in the settings file that `scriptorium --init` creates, or in the AI app's `env`. Changed
settings count after the app restarts the server. A name that is not a tool or group stops it.

If the worker runs on this computer and you give it a folder or `--lang` on the command line,
put them in the file as `WATCH_DIRS` and `WATCH_LANGS`.

If you changed any of these for a worker elsewhere, set them here too: `REQUEST_TAGS`,
`TAG_DISCOVERY`, `IGNORE_TAGS`, `DONE_TAG`, `FAILED_TAG`, `WATCH_EXTENSIONS`.

A folder of videos that is itself called `mcp` is `scriptorium ./mcp`.

## Answers

- Long lists come in parts: pass `next_offset` as `offset` for the next one.
- Characters that change what you see without being seen, such as those that turn the direction
  of text, are written out as `[U+202E]`. A path written like that can be passed on as it is.
- A text of more than 4000 characters is cut, and says by how much.
- For a retry, `done` means that the worker took it on. If it then cannot queue the video, its
  `note` in `worker_status` says so.
- After an act, `counts` has the changes by status, and `not_done` lists those that are not `done`:

| Status | |
|---|---|
| `changed` | no longer as shown, or it depends on a change that was left out; nothing was done |
| `failed` | it did not work, and why |
| `not_reached` | time ran out before it |
| `unsure` | Cove changed fewer videos than it was asked to: one of them is gone |

## Errors

A failed call returns `{"error": {"code": "...", "message": "..."}}`.

| Code | |
|---|---|
| `worker_unreachable`, `wrong_password`, `bad_answer` | the worker's page is off, wants another password, or something else answers there |
| `worker_too_old` | the worker's version does not have this |
| `library_unreachable`, `library_refused` | Stash or Cove does not answer, or refused: often the API key |
| `other_library` | the worker works for another kind of library than the settings here |
| `unknown_folder`, `folder_unavailable`, `outside_folder` | the folder is not listed or not watched, is offline, or the path leads out of it |
| `not_found`, `not_a_video`, `bad_id` | there is no such video, folder or change |
| `unsupported_name` | a video whose name starts with `subs.` cannot be asked for by itself |
| `bad_language`, `not_accepted` | not a language code, or one your settings exclude |
| `name_taken`, `cannot_write` | a file with content has the request's name, or the folder is read-only |
| `no_preview` | the preview was used, is over an hour old, or a newer one replaced it |
| `too_large` | too many videos, or a folder that takes too long to read: name a smaller one |
| `timeout`, `cancelled` | no answer in 45 seconds. The request may have been added; asking again is safe, and a new preview shows what is left |
| `bad_arguments`, `unknown_tool`, `internal` | the app sent something wrong, or Scriptorium has a bug |

If the app says that the server failed to start, run `scriptorium mcp` in a terminal: it names a
mistake in the settings. If it starts and waits, it works; stop it with Ctrl+C.
