# Security Policy

## Credentials

The credentials Scriptorium handles are your **Stash API key** or **Cove API
token**, needed when authentication is enabled on that server, and the
optional `LLM_API_KEY` for an OpenAI-compatible translation server. The
status page can have a password of its own, `HTTP_PASSWORD`.

Pass them as the `STASH_API_KEY`, `COVE_API_TOKEN` and `LLM_API_KEY`
environment variables. None is written to disk, logged, or shown on the status
page or in `/json`; the Cove token is also scrubbed from any error text Cove
sends back.

Requests carrying these credentials are never followed to another host or
port. A redirect that leaves the host is reported as the HTTP 3xx it is, so a
misconfigured URL fails rather than handing the key to whatever it redirects to
(see [troubleshooting](docs/troubleshooting.md#http-301-from-stash-cove-or-the-llm-server)).

[Without Docker](docs/without-docker.md#settings) they can also stand in the
settings file, which `scriptorium --init` makes readable by you alone.

If you keep them in a compose file, remember that file is readable by anyone who
can read your compose directory. Docker's `env_file`, or a secret manager if
you have one, keeps it out of the file you are most likely to paste into a
forum post when asking for help.

## Network

Scriptorium makes outbound requests to:

- **Your Stash instance** (default `http://stash:9999`) — GraphQL only.
- **Your Cove instance**, if `COVE_URL` is set — its REST API only, in place of Stash.
- **Your LLM server** (Ollama or OpenAI-compatible), if `OLLAMA_URL` or `LLM_URL` is set — translation only.
- **moansubs.org** (or `MOANSUBS_URL`), only if `MOANSUBS` is set — partial
  file hashes to look a subtitle up, and the download. See
  [what is sent](docs/generated-subtitles.md#looking-on-moansubs-first).
- **api.github.com**, once a day, to look up the latest Scriptorium release. It sends only a `User-Agent` of `scriptorium/<version>`. Set `UPDATE_CHECK=0` to turn it off; dev and `master` images never make it.
- **huggingface.co**, to download the Whisper weights once per model, and with
  a few small requests per start to check a model already downloaded. A cached
  model still loads with no route out.

Nothing is sent to any analytics service or other third party. Subtitle text
never leaves your network unless you point the LLM URL at something remote.

The image turns off the telemetry of the libraries it contains:
`ORT_DISABLE_TELEMETRY=1` for onnxruntime, which images before 0.13.1 left on,
and `HF_HUB_DISABLE_TELEMETRY=1` for the model download. Without Docker,
Scriptorium sets both itself unless you have set them.

## The status page

The page on port 8088 is open to anyone who can reach it unless you set
`HTTP_PASSWORD`. It shows scene titles, file paths, the settings (never a key
or password, nor one inside a URL), the log and the history of finished scenes
(also kept in `history.jsonl` in `STATE_DIR`). Its buttons can start a poll,
pause the worker and queue a failed scene again. `/settings.json`, `/log`, `/json` and
`/history` give the same to programs. Without a password the log says so at every
start, unless `HTTP_HOST` is this computer only (`127.0.0.1`, the default without
Docker). A container cannot see how its port is published, so it warns there too.

- `HTTP_PASSWORD` covers every page, the JSON and the buttons, using the
  browser's own login prompt; any user name will do. Only `/healthz`, which
  answers `ok` and nothing else, stays open for the container's health check.
- The password travels unencrypted over plain HTTP. For access from outside
  your network, use a VPN or your own reverse proxy with HTTPS. Do not publish
  port 8088 to the internet.
- Cross-site `POST` requests are rejected, so a page you visit in a browser
  cannot drive the worker. Behind a reverse proxy, pass the original `Host`
  through (or send `X-Forwarded-Host`), or the buttons are refused too.
- The `Host` header is not checked, so without a password a malicious site that
  rebinds its DNS name to your server's address could read the page and press
  its buttons through your browser. `HTTP_PASSWORD` prevents that, as does a
  proxy that only answers to its own name.
- Pages on other sites cannot show the page in a frame, so they cannot trick
  you into pressing its buttons.
- At most 32 connections are served at once, and a request that takes longer
  than 30 seconds to arrive is dropped.
- Binding is controlled by `HTTP_HOST`. It defaults to `0.0.0.0` because the
  container's port must be reachable from the host to be published at all;
  restrict exposure with Docker's port mapping: `127.0.0.1:8088:8088` publishes
  it to the Docker host only.

## AI apps

`scriptorium mcp` is a separate, optional part that an AI app starts on your computer; it
opens no port. By itself it can look, and add a request for one video. `MCP_ALLOW` in
your settings lets it do more, after a preview: see
[For AI apps](docs/mcp.md#allowing-more). It never writes, changes or deletes a subtitle or
video, and never gives out a key or password. What it reads, titles and paths included, goes
to the company behind a cloud model. Titles and log lines are written by others and can
hold text meant to mislead a model, so keep the app's approval prompts on.

## Filesystem

The worker writes subtitle files next to your videos, in the directory Stash
reports for each scene. It never deletes or modifies a video, and it will not
overwrite or delete an existing subtitle unless you set `REGENERATE`. One
exception: in folder mode, a subtitle it wrote itself (carrying its marker,
and not edited since) for
a video that has since changed is rewritten, or removed if the new version no
longer needs that language (together with its `.scriptorium.json` sidecar,
if any), whatever `REGENERATE` says.

It runs as root inside the container so that it can write into media
directories owned by arbitrary users, which is the same posture as the
official Stash image. Set `PUID` and `PGID` to drop to a UID and GID that can
write to your library once startup is done; subtitles are then owned by that
user on the host. Both must be set, or the group stays root. The model
directory (and the state directory in folder mode) must be writable by that
identity, or the worker logs a warning naming it. New, empty volumes are handed
over to it by themselves; for one already in use, run once, with your volume
and your numbers:

```sh
docker run --rm -v scriptorium-models:/v alpine chown -R 1000:1000 /v
```

If you would rather it did
not run as root at all, set `user:` in your compose file to a UID that can
write to your library instead.

## Reporting a vulnerability

Open a GitHub issue, or email the maintainer directly if you would rather not
discuss it in public. There is no bug bounty program.
