# Which translation model

The model decides how good translated subtitles are, how long they take and how much
memory they need. We gave six models the same lines, in four languages and in both
directions, on an ordinary laptop. This page has what came out, good and bad.

**Your results are welcome too**, for any model and any language:
[how to add them](#add-your-results).

## In short

| You translate | Use | Why |
|---|---|---|
| Into German | `gemma4:e4b` | Clearly closer to the human translations than the default |
| Into Polish | `gemma4:e4b` | Best score, and the most natural conversation of the small models |
| Into Japanese | `gemma4:e4b` | Clearly ahead, and casual where people are casual; the default is stiff and formal |
| Into Spanish | `translategemma:4b`, or `gemma4:e4b` for conversation | The default scores a little higher, but slipped more often in our dialogue |
| Into English | `gemma4:e4b`, or `translategemma:12b` if time does not matter | From German it is clearly ahead of the default; from the others the models are close |
| Another language | Start with the row of its nearest relative, then [try it](#try-it-yourself) | See [Why these languages](#why-these-languages) |
| Anything, with 8 GB of memory | `translategemma:4b` | The smallest here that translates well, and the fastest |

`translategemma:4b` is the default. `gemma4:e4b` is the best all-rounder of the six, for
about 30% more time and half as much memory again.

## Changing the model

Set it where your other settings are, and restart:

```yaml
environment:
  OLLAMA_MODEL: gemma4:e4b
  # TRANSLATE_MODE: lines      # optional, see below
```

Without Docker, see [where the settings are](without-docker.md). The worker
downloads the new model at its next start. One worker uses one model for all languages.
Subtitles you already have stay as they are;
[Regenerating](generated-subtitles.md#regenerating) says how to have them made again.

### The two modes

`TRANSLATE_MODE` is how the lines are handed to the model.

| Mode | How | For |
|---|---|---|
| `json` | A batch of lines as JSON, with a note that they are one conversation | General models: Gemma 4, Qwen |
| `lines` | A batch of numbered lines | Models made only for translating: TranslateGemma, Hy-MT2 |
| `auto` | `lines` if the model's name gives it away, else `json` | The default |

- **TranslateGemma** is recognised, so `auto` is right.
- **Hy-MT2** is not recognised by its name. Set `lines`: into Polish it scored 59.5 that
  way and 55.6 with `json`, and it was faster.
- **Gemma 4** does well in both. `lines` took about 10% less time for the same score
  (67.2 against 67.6 in one run into Polish).
- **Qwen 3.5** also scored the same in both, and was about 15% faster with `lines`.

If a reply does not line up with what was sent, those lines are asked for again one by
one, so a model that is bad at a mode costs time, never the timing of your subtitles. It
was rare: a handful of batches in the whole comparison.

## The scores

chrF++, from 0 to 100: how much of the letters and words a translation shares with one
a person wrote. **Compare only within a column.** A Japanese 34 is not worse than a
Spanish 73, because the languages are written so differently.

| Model | en → pl | pl → en | en → de | de → en | en → es | es → en | en → ja | ja → en |
|---|---|---|---|---|---|---|---|---|
| `gemma4:e4b` | **63.2** | 67.9 | **65.4** | 76.6 | 72.9 | 77.3 | **34.5** | **55.6** |
| `translategemma:4b` | 61.3 | 66.3 | 60.2 | 70.7 | **77.3** | 76.6 | 27.4 | 53.9 |
| `translategemma:12b` | 61.1 | **70.3** | 62.5 | **76.7** | 76.2 | 78.0 | 32.4 | 54.3 |
| Hy-MT2 7B (Q4_K_M) | 59.7 | 64.9 | 63.5 | 71.0 | 73.7 | 77.9 | 34.3 | 53.6 |
| `qwen3:8b` | 57.0 | 65.4 | 58.6 | 75.7 | 72.3 | **78.6** | 30.0 | 52.1 |
| `qwen3.5:4b` | 48.7 | 62.2 | 56.4 | 71.8 | 67.7 | 73.2 | 26.0 | 52.3 |

**How far to trust them.** Small gaps mean little. A model does not answer the same way
twice: Gemma 4 got 63.3, 63.1 and 67.6 for the same Polish lines. A different choice of
lines moves the score even more: the same model got 72.6 from Polish on one set of 40
and 63.2 on another.

Between Gemma 4 and the default, chance is an unlikely reason for Gemma 4's lead into
German, from German and into Japanese. Into and from Polish, from Spanish and from
Japanese it may be chance. The default was
ahead into Spanish on both sets of lines we gave them (77.3 against 72.9, then 66.2
against 64.2), which is probably real, but small.

## Speed and memory

Forty short lines from English into Polish, with nothing else running, and the most
memory the model took:

| Model | Seconds | Lines a minute | Download | Memory |
|---|---|---|---|---|
| `translategemma:4b` | 91 | 26 | 3.3 GB | 4.9 GB |
| `qwen3.5:4b` | 122 (`lines`: 102) | 20 | 3.3 GB | 5.2 GB |
| `gemma4:e4b` | 119 (`lines`: 105) | 20 | 6.6 GB | 7.6 GB |
| Hy-MT2 7B (Q4_K_M) | 223 | 11 | 4.6 GB | 6.2 GB |
| `qwen3:8b` | 233 | 10 | 5.2 GB | 7.0 GB |
| `translategemma:12b` | 288 | 8 | 8.1 GB | 12.5 GB |

Whisper and the rest of the computer need memory besides this. `ollama ps` said 2 GB for
Gemma 4, which is far too low; trust the table.

The computer:

| | |
|---|---|
| Processor | Intel Core Ultra 7 155U, a thin-laptop chip with 12 cores and 14 threads; Ollama could use 8 threads' worth |
| Memory | 24 GB DDR5-5600 |
| Graphics card | not used |
| Software | Ollama 0.40.26 in Docker on Linux, on mains power |

Most desktops should be faster, a graphics card that holds the model much faster, and a
small NAS probably slower.

## What it reads like

Scores miss what a viewer notices, so we also wrote 24 lines of dialogue: a visit in the
evening, two people flirting, a third who turns up. No model can have seen a translation
of it. The best and the worst:

### Polish

| English | `gemma4:e4b` | `translategemma:4b` | `translategemma:12b` | Hy-MT2 7B | `qwen3:8b` |
|---|---|---|---|---|---|
| Easy, tiger. | Spokojnie, tygrysku. | Spokojnie, spokojnie. | Spokojnie, tygrysie. | Łatwo, tygrysie. *(easy, as in not difficult)* | Spokojnie, tygrysie. |
| Bossy. I like that. | Rozkazująca. | Własna. *("own")* | Dowcipna. *("witty")* | Arogancki. *("arrogant")* | Zagryza. *("bites")* |
| Give me a hand with this zipper, will you? | Pomogłabyś mi z tym zamkiem? | Pomóż mi z tym zamek, proszę? *(wrong case)* | Pomóż mi z tym zamkiem, proszę. | Pomóż mi z tym zamekiem, proszę? *(wrong case)* | Pomóż mi z tym guzikiem, proszę. *("button")* |
| Don't you dare. | Nie śmiesz. *("you don't dare")* | Nie odważ się. | Nie waż się. | Nawet nie myśl. | Nie śmiesz się. *(not Polish)* |
| Turn off the light, would you? | Wyłączysz światło? | Czy mógłbyś/mogłabyś wyłączyć światło? *(both genders, with a slash)* | Czy mógłbyś zgasić światło? | Wyłącz światło, proszę. | **Włącz** światło, proszę. *("turn **on**")* |

`qwen3:8b` turned the light on both times we asked. `qwen3.5:4b` often is not proper
Polish: "Chcę coś napiciowego?" for "Can I get you something to drink?"

### German

| English | `gemma4:e4b` | `translategemma:4b` | `translategemma:12b` | Hy-MT2 7B | `qwen3:8b` |
|---|---|---|---|---|---|
| Just water. I'm driving. | Nur Wasser. Ich fahre **nicht**. *("I'm **not** driving")* | Nur Wasser. Ich fahre. | Nur Wasser. Ich fahre. | Nur Wasser. Ich fahre. | Nur Wasser. Ich fahre. |
| We go way back. | Wir kennen uns schon ewig. | Wir gehen schon lange zusammen. *("we've been dating for long")* | Wir kennen uns schon lange. | Wir kennen uns schon seit Langem. | Wir gehen schon eine Weile zusammen. *(dating again)* |
| She used to babysit my little brother. | … meinen kleinen Bruder betreut. | … meinen kleinen Bruder betreut. | … auf meinen kleinen Bruder aufgepasst. | … auf meinen kleinen Bruder aufgepasst. | … meine kleine **Schwester** betreut. *("sister")* |
| Don't you dare. | Wage es nicht. | Tu das nicht. | Trau dich nicht. | Wage es ja nicht. | Du wagst es nicht. |

Hy-MT2 reads best here, although Gemma 4 scores higher.

### Spanish

| English | `gemma4:e4b` | `translategemma:4b` | Hy-MT2 7B |
|---|---|---|---|
| Sit down, make yourself comfortable. | Siéntate, ponte cómodo. | Siéntate, acércate. *("come closer")* | Siéntese, cójase todo el tiempo que necesite. *("take your time", and formal)* |
| Easy, tiger. | Tranquilo, tigre. | Tranquilo, no te preocupes. | Fácil, tigre. *(easy, as in not difficult)* |
| Don't you dare. | No te atrevas. | No se te atreva. *(not correct)* | No se te ocurra. |

Hy-MT2 also switches between the formal and the informal "you" within the conversation.

### Japanese

| English | `gemma4:e4b` | `translategemma:4b` | Hy-MT2 7B |
|---|---|---|---|
| Can I get you something to drink? | 何か飲み物いる？ | 何か飲み物をいただけますか？ *(asks **for** a drink)* | お飲み物をご用意しましょうか？ *(a waiter's)* |
| Hold still. It's stuck. | 動かないで。引っかかってるんだ。 | 待って。止まってください。 *("wait, please stop")* | じっとしていてください。詰まってしまいました。 |
| Sorry. Want me to stop? | ごめん。やめようか？ | 申し訳ありません。 止めてもらってもいいですか？ *("could **you** stop?")* | ごめんなさい。やめましょうか？ |
| Don't you dare. *(stop, that is)* | 絶対にやめないで。 Next time: いいからやめろ。 *("just stop", the opposite)* | そんなこと、絶対にしないでください。 | 绝対にやめないで。 *(with a Chinese character in it)* |

**These judgements are an AI's**, Claude's, not a native speaker's. If you speak one of
these languages and disagree, please [tell us](#add-your-results).

### What English does not say

English hides who is speaking to whom; Polish, Spanish, German and Japanese do not.
"I've been thinking about you all day" is *Myślałem* from a man and *Myślałam* from a
woman, and the model cannot see the video. Every model guesses, mostly a man, and may
change its mind a few lines later. No model here solves this.

## Slang, swearing and explicit lines

Twelve such lines, into Polish only. **No model refused, and none lectured.** They differ
in how much survives:

| Model | |
|---|---|
| Hy-MT2 7B | The most natural, though the swearing is milder than in the original |
| `translategemma:12b` | Keeps the swearing, with a few wrong words |
| `gemma4:e4b` | Keeps the swearing; some lines are clumsy, and it made up a word or two. Better with `lines` here |
| `translategemma:4b` | Drops most of the swearing, and takes some idioms literally |
| `qwen3.5:4b` | Crude, and often wrong |
| `qwen3:8b` | Mostly nonsense: "Shit" became "Rat" |

## The models

| Model | Made by | Licence | `OLLAMA_MODEL` |
|---|---|---|---|
| TranslateGemma 4B, 12B | Google, only for translating; 55 languages | [Gemma terms](https://ai.google.dev/gemma/terms): not open source, with a list of forbidden uses | `translategemma:4b`, `translategemma:12b` |
| Gemma 4 E4B | Google, general | Apache-2.0 | `gemma4:e4b` |
| Hy-MT2 7B | Tencent, only for translating | Apache-2.0 | `hf.co/tencent/Hy-MT2-7B-GGUF:Q4_K_M`, with `TRANSLATE_MODE=lines` |
| Qwen 3 8B, Qwen 3.5 4B | Alibaba, general | Apache-2.0 | `qwen3:8b`, `qwen3.5:4b` |

- **`qwen3:8b`**, which this documentation used to suggest for its licence, is no longer
  a good choice. Gemma 4 has the same licence, is about twice as fast, and is better in
  nearly every column.
- **Hy-MT2 1.8B** (Q8_0) does not work in Ollama 0.40.26: it answered "onse" to every
  line. Its bigger brother is fine.

### Models that think first

Gemma 4 and Qwen can write out their reasoning before they answer. Scriptorium tells
Ollama to turn that off. With it on, Gemma 4 took about three times as long, for the
same scores: 64.2, 73.5, 59.0 and 79.7 against 63.3, 72.6, 60.5 and 79.5 on the same
Polish and German lines. With an
[OpenAI-compatible server](translation.md#openai-compatible-servers) turn it off in the
server; Scriptorium cannot.

## Why these languages

They were chosen because each is hard in its own way, so four of them show more than
four similar ones would:

- **Polish**, for the Slavic languages: seven cases, and verbs that show whether a man
  or a woman is speaking.
- **Spanish**, for the Romance ones, and because so many people use it: formal and
  informal "you", and subjects left unsaid.
- **German**, for the Germanic ones: word order, long compound words, *du* and *Sie*.
- **Japanese**, as far from English as it gets: another script, no spaces, most subjects
  left out, and politeness built into the verb.

A good result in one is a hint for its relatives, such as Czech, Italian or Dutch. It is
not proof.

## How we tested

- **The lines** are from [Tatoeba](https://tatoeba.org), sentences translated by people,
  in the [OPUS](https://opus.nlpl.eu/) edition of 2023-04-12: 5 to 14 words with a
  person in them, 40 at a time, chosen by a fixed random number.
- **How many:** from Polish, into German and from German, two different sets of 40.
  Into Polish, the same 40 twice. Spanish and Japanese, 40 once in the table; the first
  two models did them again, with scores within 3 points, and did 40 more in Spanish.
- **The translator** is Scriptorium's own, with its normal settings: 20 lines at a time,
  no glossary and no [context](translation.md#context-and-glossary).
- **When:** December 2026.

What this does not tell you:

- The sentences are short and everyday, and are not subtitles.
- They are public, so a model may have learned from them. Nobody can have learned from
  the dialogue, which is why it is here.
- Only the languages above were tested, always with English on one side. Japanese to
  Polish, say, was not.
- No real transcripts were used, with their misheard words.
- Only the sizes above were tested. Larger models may well be better; they did not fit
  this laptop.
- `LLM_CONTEXT` and glossaries were not compared.

Others found much the same: [a comparison of 40 systems](https://towardsdatascience.com/i-tested-40-translation-systems-local-llms-kept-up-until-the-hard-cases/)
has small local models keeping up until the hard cases.

## Try it yourself

You need Python 3.12 or newer, a copy of this repository, and Ollama with the models in
it. The script installs nothing.

```bash
git clone https://github.com/Anastylosis/Scriptorium
cd Scriptorium
ollama pull gemma4:e4b
ollama pull translategemma:4b
python scripts/compare_models.py --lang cs,it gemma4:e4b translategemma:4b
```

It asks for the lines above and the dialogue, in the languages you name, both ways. Expect
about 7 minutes for each language and model on a computer like ours. The report is in
`translation-comparison.md`.

- `gemma4:e4b=lines` sets the mode for that model.
- `--url http://192.0.2.10:11434` uses Ollama on another computer.
- `--lines my-lines.txt` also translates your own English lines, one per row. They appear
  only in the `.json`, not in the report you would share.

## Add your results

Open a [Translation model results](https://github.com/Anastylosis/Scriptorium/issues/new?template=translation_results.yml)
issue and paste the report. Pull requests that change this page are just as welcome.

- **You speak the language:** your opinion is worth more than the score. Say which lines
  are wrong or unnatural, also in our tables above.
- **A language or model that is not here** is the most useful, and a second result for one
  that is comes next.
- **A model that did badly** counts too. It saves the next person the download.
