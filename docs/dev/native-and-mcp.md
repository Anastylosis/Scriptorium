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
  elsewhere. `test_only_promised_fields_are_used` holds it to that.
- It adds, never removes. A per-video marker replaces the folder's, so
  `request_marker` writes out the languages in force before the new one.
- Every blocking call runs in a thread that can be left behind; `_go(stop)` comes
  right before each write, so an abandoned call does not write later. `_leave` ends
  with `os._exit`, since a thread on a dead mount never ends. A set of marker files
  is written whole (`_writing`): a stop in between would drop languages.
- `MCP_*` settings live in the shared settings file (`settings.MCP`); the worker
  accepts and ignores them.
