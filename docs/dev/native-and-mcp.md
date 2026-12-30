# Without Docker, and the MCP server

Working notes for changing the code; [CLAUDE.md](../../CLAUDE.md) says when to read
them. Each line is there because the obvious alternative broke something.

## Without Docker

- The image sets `SCRIPTORIUM_CONTAINER=1`, and `system.defaults()` reads it
  from the process, not from the mapping given to `from_env`: `settings.groups`
  builds its defaults from an empty one, and would show the image's own as changed.
- An empty `STATE_DIR=` in a compose file means unset, so the image's defaults
  must stay in code, not only in the Dockerfile.
- The distribution is `anastylosis-scriptorium`: `scriptorium` on PyPI is
  another project, and an upgrade by name would install it.
- Precedence is command line, environment, settings file. The source of videos
  (`cli.SOURCES`) is one choice across them, or a folder on the command line
  would clash with a `STASH_URL` in the file.
- `requirements.txt` is the package's dependency list too. A line only another
  system needs carries `; sys_platform == "win32"`, which `make pins` skips.

## MCP server

- It uses only what `docs/stability.md` promises: the worker may be older or
  elsewhere. `test_only_promised_fields_are_used` holds it to that. The POST addresses
  were promised after v1.2.0, but v1.2.0 answers them the same way, so pausing it works.
  `/settings.json`, `/log`, and `key` and `retry` in `/history` it does not have:
  `worker_too_old`, or a note.
- Without `MCP_ALLOW` it looks, and adds a request for one video. Everything else is in
  `mcp_changes.py`: a plan function, a preview kept under an id, and an apply that runs
  the plan function again for the chosen entries and drops those whose shown fields
  differ. A new field that matters to the person belongs in `Entry.shown`, or a change
  of it goes unnoticed.
- Entries of folder mode lean on each other (a folder without its own request takes the
  one above), so `apply` repeats the plan until nothing more falls out.
- A folder's own marker replaces the ones above it and `WATCH_LANGS`, so a request for a
  folder writes those out too. If the worker does not say `WATCH_LANGS` (v1.2.0), the
  folder is left out (`default_unknown`) instead of losing them. A request for one video
  still goes through with a note, as v1.2.0 of the MCP server did.
- Request files are deleted only by `_remove_requests`, which looks at each once more
  through the folder's handle.
- Stash reads `INCLUDES` on a path as words, any of which may match, so folders are
  looked up with an anchored regular expression. Cove only has "includes". Both are
  compared with the start of the path here again.
- Stash answers `captions: null` for a video that has none. Only a missing field means that
  the server cannot say.
- `visible()` writes unseen characters as `[U+202E]` in every answer; `_same_name` takes
  such a name back.
- A per-video marker replaces the folder's, so
  `request_marker` writes out the languages in force before the new one.
- Every blocking call runs in a thread that can be left behind; `_go(stop)` comes
  right before each write, so an abandoned call does not write later. `_leave` ends
  with `os._exit`, since a thread on a dead mount never ends. A set of marker files
  is written whole (`_writing`): a stop in between would drop languages.
- `MCP_*` settings live in the shared settings file (`settings.MCP`); the worker
  accepts and ignores them.
