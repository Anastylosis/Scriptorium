# What stays the same

From 1.0.0 on, the things listed here change in a way that breaks a working
setup only in a new major version, and [Upgrading](upgrading.md) says so.
A minor version may add settings, fields and files.

## Promised

- **Settings:** the names and accepted values in
  [Configuration](configuration.md). Defaults that decide what is written to
  your library or which servers are contacted. New settings that do either are
  off until you set them.
- **Requests:** the tags `subs:<lang>` and `subs:auto`, the outcome tags
  `subs:done` and `subs:failed`, and in folder mode the marker files
  `subs.<lang>`, `<video>.subs.<lang>` and the `subs.names` files.
- **Output:** `<video name>.<lang>.srt` and `.vtt` beside the video, with a bare
  language code.
- **Recognising our own files:** the `[scriptorium]` marker, and the older
  `[stash-subs]` one, are recognised forever. The provenance format is in
  [its specification](../spec/provenance/SPEC.md).
- **State:** a newer version reads the `ledger.json`, `fetched.json`,
  `written.json` and `history.jsonl` of every version since 0.11. Going back to an older version
  is not promised.
- **Container paths:** `/models` and `/state`, and port 8088. These are the
  image's; [without Docker](without-docker.md) the folders are your own.
- **AI apps:** the tools of `scriptorium mcp`, their arguments and error codes, and the
  `MCP_` settings, as [listed](mcp.md). New ones may appear.
- **HTTP:** `/healthz` answers without a password. The fields of `/json`,
  `/history`, `/settings.json` and `/log` [listed here](how-it-works.md#status-page)
  keep their names and meaning; new ones may appear. So do the requests behind the
  buttons, `POST` to `/poll`, `/pause`, `/resume` and `/retry`.

## Not promised

- The words of a transcript or translation. A new model or library version can
  change them; existing subtitles are not redone for it.
- The log's wording, and the look of the status page and the addresses it uses
  itself (`/live`, `/live/settings`).
- The wording of texts in these answers, and fields not in that list.
- The default model, and speed or memory use.
- The Python modules. Scriptorium is a program, not a library.
