# Scriptorium for LLM agents

This directory lets an AI assistant help you run Scriptorium: ask for subtitles, see
what the worker is doing, find out why a video failed, set it up.

The skill is [`skills/scriptorium/`](skills/scriptorium/SKILL.md), in the
[Agent Skills](https://agentskills.io) format: a `SKILL.md` file with a short
header, which most assistants read.

The assistant needs a shell on a machine that can reach the worker's status page or
the folder of videos. What it reads, titles and paths included, goes to the company
behind a cloud model.

## Install

Copy the folder to where your assistant looks for skills, then start a new
session:

| Assistant | Folder | Call it by name |
|---|---|---|
| Claude Code | `~/.claude/skills/` | `/scriptorium` |
| OpenAI Codex | `~/.agents/skills/` | `$scriptorium` |
| Grok Build | `~/.grok/skills/` | `/scriptorium` |
| OpenCode | either of the first two | |

```sh
mkdir -p ~/.claude/skills && cp -r llm/skills/scriptorium ~/.claude/skills/
```

For one project only, use the same folder inside the project, such as
`.claude/skills/`.

**Claude desktop, claude.ai and ChatGPT** take the folder as a zip
(`cd llm/skills && zip -r scriptorium.zip scriptorium`), uploaded in their skills settings.
They can't reach your worker from there. In Claude Desktop, use
[`scriptorium mcp`](../docs/mcp.md) instead: it needs no shell, and `MCP_ALLOW` decides
what it may do beyond looking and asking for one video.

**A local model** (Ollama, llama.cpp, vLLM, LM Studio) needs a system prompt, the
body of [`SKILL.md`](skills/scriptorium/SKILL.md) below the second `---`, and a tool:
[`tools.json`](tools.json) defines `run_scriptorium` in the OpenAI function-calling format.
Your program runs `scriptorium` with the arguments the model gives, as a list and never
through a shell, and sends back stdout, stderr and the exit code. The
program transcribes until it is stopped unless `--once` is given, so set a long timeout
and always require `--once`.

## What it asks first

Changing the worker's settings, restarting it, redoing subtitles that exist, and
asking for a whole library at once, taking requests back, and pausing the worker. The skill has the assistant explain and wait.
