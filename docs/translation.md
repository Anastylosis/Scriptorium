# Translation

Whisper transcribes into whatever is being spoken, and translates natively
*into* English and nowhere else. Every other direction — English audio to
Polish, Japanese audio to French, Spanish audio to German — goes through an
LLM running on Ollama, and that is what this page sets up. Which route a given
request takes is tabled in [How it works](how-it-works.md#routing).

Ask for it the same way you ask for anything: tag the scene `subs:pl`, or
`touch subs.fr` in the folder. Nothing about the language is special-cased,
and nothing needs restarting to add one.

Two limits are worth knowing. The code has to be a bare ISO 639 subtag, or
Stash cannot attach the caption — see
[Language codes](stash-mode.md#language-codes). And the model has to speak
it: `translategemma:4b` covers 55 languages, which is most of what Whisper can
hear but not all of it. A language the model does not know produces a poor
subtitle rather than an error, so spot-check a new one before turning it loose
on a library.

## Setting up Ollama

The example compose file carries an `ollama` service behind a profile:

```bash
docker compose --profile translate up -d ollama
```

Then uncomment `OLLAMA_URL` and `OLLAMA_MODEL` in the worker's environment and
restart it. **No `ollama pull` needed** — the worker checks for the model at
startup and pulls it over the API if missing (`OLLAMA_PULL`), logging progress
as it goes.

The worker reaches Ollama as `http://ollama:11434` over the compose network,
so the example publishes no port: Ollama's API has no authentication.

## OpenAI-compatible servers

Any server that speaks the OpenAI chat API can stand in for Ollama: llama.cpp's
`llama-server`, LM Studio, vLLM and others.

```yaml
environment:
  LLM_API: openai
  LLM_URL: http://host.docker.internal:8080   # llama-server default port
  LLM_MODEL: qwen3-8b                         # LM Studio listens on 1234 by default
  # LLM_API_KEY: ...                          # only if the server wants one
```

`LLM_URL` and `LLM_MODEL` take precedence over `OLLAMA_URL` and `OLLAMA_MODEL`
when set; a trailing `/v1` on the URL is fine. The worker posts to
`/v1/chat/completions`. At startup it only checks that `/v1/models` answers: it
never pulls a model, and a name missing from the list is a warning, since many
servers answer with whatever is loaded. `OLLAMA_PULL` is ignored. Batching,
`TRANSLATE_MODE` and the per-line fallback work as described below.

## Which model

| Model | Download | Notes |
|---|---|---|
| `translategemma:4b` | 3.3 GB | Default. Google's translation model, 55 languages. The fastest, and the one for a computer with 8 GB of memory. |
| `gemma4:e4b` | 6.6 GB | The best all-rounder: closer to human translations into German, Polish and Japanese, and more natural in conversation. About 30% slower, and needs about 8 GB of memory for itself. |
| `translategemma:12b` | 8.1 GB | Good into English. Three times slower than the default, and needs about 13 GB. |

**[Which translation model](translation-models.md)** has the whole comparison: six models
in Polish, German, Spanish and Japanese, with examples, speed, memory, what to pick for
which language, and how to test your own.

Licences differ. TranslateGemma's weights come under Google's
[Gemma Terms of Use](https://ai.google.dev/gemma/terms), which is not an
open-source licence and binds you to a prohibited-use policy for as long as
you run the model. Gemma 4 is released under Apache-2.0. If that matters for
your library, set `OLLAMA_MODEL=gemma4:e4b`; it needs no other change.

TranslateGemma is translation-only — it won't return structured JSON. The worker
detects this from the model name and switches to a line-oriented protocol
automatically. Override with `TRANSLATE_MODE=json` or `TRANSLATE_MODE=lines` if
you use a model whose name doesn't give it away.

Subtitle lines are sent `OLLAMA_BATCH` (default 20) at a time. If the reply is not
numbered 1 to n in order (a missing, merged or reordered line, or text between
the lines; a preamble before line 1 and a reasoning model's `<think>` block
are ignored), the worker re-runs that batch one line at a time rather
than letting subtitle alignment drift — slower, but it can't silently shift
your timings.

Expect 10–25 minutes per scene on CPU with the 4B model. Worth batching
overnight.

## Turbo cannot translate

`large-v3-turbo`, the default `MODEL`, was fine-tuned on transcription data
with translation data excluded. Asking it for `task="translate"` does **not**
raise an error — it silently returns a transcript in the source language.
Spanish audio tagged `subs:en` would give you Spanish text in a file named
`.en.srt`.

The worker detects a turbo `MODEL` and routes English output elsewhere, and
refuses a turbo `TRANSLATE_MODEL` at startup. You have
two choices:

**Use the LLM** (default, if `OLLAMA_URL` is set). Transcribe with turbo, then
translate the text. Fast transcription, decent translation, one model download.

**Use a second Whisper model.** Set `TRANSLATE_MODEL=large-v3`. Whisper's native
speech-to-English translation is better than translating a transcript, because
it works from the audio. Costs another ~3 GB download and a slower second pass,
and only ever produces English.

With neither configured, non-English audio tagged `subs:en` is skipped with a
clear log message rather than producing a wrong file, and the worker warns
about it at startup. This affects English output only — turbo transcribes
every language it knows, and any target that goes through the LLM is
unaffected either way.

## Translating a video you already have subtitles for

If a transcript in the spoken language is already sitting next to the video,
it is used as the translation source and the audio is not transcribed again.
Tagging `subs:pl` on an English scene that already has `clip.en.srt` costs a
few seconds of language detection instead of several minutes of Whisper.

That applies to any transcript, not only ones this tool wrote — a hand-made or
downloaded one is usually a better source than a fresh machine transcript. It
may be `.srt` or `.vtt` and spell the language another way (`clip.eng.srt`); in
Stash and Cove another spelling is found once the library lists it. Our
own generation marker is stripped before translating, so it never gets fed to
the LLM. Set `REUSE_TRANSCRIPT=0` to always transcribe from the audio;
`REGENERATE=always` implies it, since that is a request to redo the work, and
`REGENERATE=if-ours` implies it for transcripts this tool wrote (a hand-made
one is still used).

## Context and glossary

Lines go to the LLM in batches of `OLLAMA_BATCH`, and by default a batch knows
nothing of the one before it, so a name or the tone can change half-way.

`LLM_CONTEXT=5` shows the last five lines, with their translations, ahead of
each batch. It makes requests a little longer. Small models sometimes answer
the context as well; a reply that does not line up is noticed and the lines are
asked for again one by one, which is slower, so raise it only as far as it helps.

`GLOSSARY_FILE` names a text file, mounted into the container, of translations
that must not vary:

```
# source = translation
Exampleville = Exampleville
# only when translating into French
fr: stepsister = demi-soeur
```

Only the entries a batch mentions are sent, so a long file costs nothing. It is
read for each translation, so an edit needs no restart. The LLM is asked to
follow it, not forced to.

## If translation fails

The source-language transcript is written *before* the translation step, so a
failed or unavailable LLM still leaves you with a usable transcript in the
spoken language (an `.en.srt` for English audio). You lose the translation,
not the transcription work.

When the LLM cannot be reached at all — connection refused, a timeout, a 5xx, 429 or 408
from Ollama — the scene is not marked failed. Its request stays in place and
it is tried again after 5 minutes, then 10, 20, and so on up to an hour
between tries; the retry translates from the transcript already on disk
rather than transcribing again (unless `REUSE_TRANSCRIPT=0`, `REGENERATE=always`,
or `REGENERATE=if-ours` with a transcript of ours, says otherwise). After `RETRY_TRANSIENT` retries (default 5)
it is marked failed after all. `RETRY_TRANSIENT=0` marks it failed at once.
The status page lists the scenes held back this way and when each is next tried. With
`RUN_ONCE=1` such a scene is simply left queued for the next run.

A reply the LLM gave but that cannot be used — an empty line, a missing
model (404) — is a failure straight away: asking again will not change it.

A DNS error like `Name or service not known` from the translation step means
the worker cannot reach Ollama; see
[Troubleshooting](troubleshooting.md#ollama-unreachable-or-name-or-service-not-known).
