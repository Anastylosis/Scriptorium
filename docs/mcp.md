# For AI apps

`scriptorium mcp` lets an AI app such as Claude Desktop talk to your worker: "is it
still working?", "why did that one fail?", "make Polish subtitles for this film". It is
a [Model Context Protocol](https://modelcontextprotocol.io) server over stdio.

It runs on your computer, where the AI app is. The worker can be on the same computer
or on a NAS, in Docker or not.

## What it can and cannot do

| Tool | What it does | Changes |
|---|---|---|
| `worker_status` | what the worker is doing, what waits, what is held back and why, and whether its servers answer | nothing |
| `recent_results` | the last 100 finished videos: what was made, what failed and why | nothing |
| `request_subtitles` | asks for one video in one language | adds a request |

- A request is the one you would make yourself: an empty `<video>.subs.<lang>` file in
  [folder mode](folder-mode.md#asking-for-a-language), a `subs:<lang>` tag in
  [Stash](stash-mode.md) or [Cove](cove-mode.md). The worker does the rest, in its turn.
- It never deletes, moves or replaces anything, and never writes a subtitle.
- In folder mode it writes only beside videos in the folders you list, and not through
  links that lead out of them.
- A video's own request file replaces its folder's, so the languages its folder asks for
  are written beside the video too and still get made. So is what `WATCH_LANGS` asks
  for, if the worker runs here and `WATCH_LANGS` is in the settings file. Otherwise the
  answer says that it no longer applies to that video.
- The AI cannot pause the worker, retry, change settings, or choose the servers.

**What the AI sees leaves your computer** when the AI runs in the cloud: titles and
paths of the videos in the queue and the history go to the company behind it. To keep
the history out, disable `recent_results`.

## Setup

It is an optional part of [the installed Scriptorium](without-docker.md), not of the
Docker image:

```sh
uv tool install --python 3.12 "anastylosis-scriptorium[mcp]"
```

Then tell it where the worker is, in the settings file that `scriptorium --init`
creates, or in the AI app's `env`.

**The worker runs on this computer** from the same settings file: nothing to add. If you
give it a folder or `--lang` on the command line instead, put them in the file as
`WATCH_DIRS` and `WATCH_LANGS`.

**The worker is elsewhere**, such as in Docker on a NAS:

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

| Setting | |
|---|---|
| `MCP_WORKER_URL` | address of the worker's [status page](how-it-works.md#status-page); without it, this computer and `HTTP_PORT` |
| `MCP_WORKER_PASSWORD` | its password; without `MCP_WORKER_URL`, `HTTP_PASSWORD` is used |
| `MCP_FOLDERS` | folder mode: the folders where the AI may ask for subtitles, as `name=full path`, separated by commas. Paths as this computer sees them. Name the folders the worker watches, not ones inside them: a request file above a folder listed here is not seen. Without it, `WATCH_DIRS` |
| `MCP_DISABLED_TOOLS` | tools to leave out, separated by commas |

If you changed any of these for a worker elsewhere, set them here too: `REQUEST_TAGS`,
`TAG_DISCOVERY`, `IGNORE_TAGS`, `DONE_TAG`, `FAILED_TAG`, `WATCH_EXTENSIONS`.

### The app

Claude Desktop, in `claude_desktop_config.json` (Settings → Developer → Edit Config),
then restart the app:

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
path to `scriptorium` if the app does not find it. Changed settings count after the app
restarts the server.

A folder of videos that is itself called `mcp` is `scriptorium ./mcp`.

## Errors

A failed call returns `{"error": {"code": "...", "message": "..."}}`.

| Code | |
|---|---|
| `worker_unreachable`, `wrong_password`, `bad_answer` | the worker's page is off, wants another password, or something else answers there |
| `library_unreachable`, `library_refused` | Stash or Cove does not answer, or refused: often the API key |
| `other_library` | the worker works for another kind of library than the settings here |
| `unknown_folder`, `folder_unavailable`, `outside_folder` | the folder is not listed or not watched, is offline, or the path leads out of it |
| `not_found`, `not_a_video`, `bad_id` | there is no such video |
| `unsupported_name` | a video whose name starts with `subs.` cannot be asked for by itself |
| `bad_language`, `not_accepted` | not a language code, or one your settings exclude |
| `name_taken`, `cannot_write` | a file with content has the request's name, or the folder is read-only |
| `timeout`, `cancelled` | no answer in 45 seconds. The request may have been added; asking again is safe |
| `bad_arguments`, `unknown_tool`, `internal` | the app sent something wrong, or Scriptorium has a bug |
