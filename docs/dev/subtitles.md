# Transcribing, translating and writing

Working notes for changing the code; [CLAUDE.md](../../CLAUDE.md) says when to read
them. Each line is there because the obvious alternative broke something.

## Cues

- `whisper_translates()` substring-tests for `"turbo"`. Turbo returns
  **source-language text** for `task="translate"` without erroring; this is
  the only thing stopping Spanish audio landing in `.en.srt`.
- `clean()` consumes segments lazily: that iteration *is* the progress bar
  (fired before filtering so it does not stall through junk), so it trims the
  previous cue rather than peeking ahead.
- `clean(words=...)` takes a flag and never sniffs `.words`, so output with
  `WORD_TIMESTAMPS` off cannot change. `condition_on_previous_text=False` and
  the temperature ladder are anti-hallucination measures.
- faster-whisper's VAD mapping can return an end minutes past the speech, so
  cue length is bounded. Cues **without** word timings are capped at reading
  time (15 cps plus a pad, CJK triple, within `MIN_CUE_SECONDS`..7 s), and a
  long segment is split by punctuation with its span shared by length, bounded
  by twice the reading time or a stretched end drags every later piece; a
  piece that would get less than `MIN_CUE_SECONDS` is merged into a neighbour
  (a cue may then exceed `MAX_CUE_CHARS`), since flooring each piece runs the
  cues past the segment and the next speech starts before them. The merge
  puts back what the cut removed (`_split_text` returns the gaps): guessed
  from the script, Thai lost the spaces between its phrases. Across segments
  (`_join`) only Han and kana run on without a space.
  Segments that start together merge too (no room to show the earlier one),
  but only up to `MAX_MERGED_COLS`, two screens; past that the newer one
  follows the previous cue, or a run of them is one unreadable block.
  Word-timed ends are real: only the 7 s ceiling applies.
- `MAX_CUE_CHARS` is 84 terminal **columns** (`asr._cols`: East Asian Wide and
  Fullwidth count two), so a 54-character Japanese segment splits.
- `audio._resample` copies each chunk: `to_ndarray()` views a buffer freed
  with the frame, so the audio is otherwise silently wrong. The faster-whisper
  import stays lazy in `Models.get()`: the suite needs no inference stack.

## Translating and writing

- The salvage write (source transcript) happens **before** the LLM call, and
  never over an existing file, whatever `REGENERATE` says: nobody asked for it.
- A reused transcript is cached under `("reused", src)`, apart from cues heard
  here, or a `subs:<src>` target would write somebody's text with our marker.
  `write()` records each scene's destinations: the salvage and `subs:<src>`
  as a target both claim the source-language file and the **second** is
  dropped; dropping the salvage would lose the transcript when the LLM dies.
- `write()` asks `should_write` **per format**: deciding once for the target
  overwrote a hand-made `.srt` whenever the `.vtt` beside it was missing.
- The annotation is applied **inside the writer**, so the translator is never
  handed the marker. `ANNOTATE=start` with no room before the first cue falls
  back to the end: no marker reads as hand-made, and `if-ours` would never
  touch the file again.
- `translate.py` raises rather than falling back to the source text: a line
  the LLM will not translate fails the target (substituting it put Japanese in
  `.en.srt` on a scene marked done). Lines mode accepts a reply only if it
  numbers `1..n` in order, since a count alone is not alignment; else the batch
  is redone per line.
- The spoken language is compared with `langs.same_language`: Whisper says `jw`
  where a tag says `jv`, and comparing spellings sends it to the LLM.
- `_source_cues` skips our own transcript as a translation source under
  `REGENERATE=if-ours`, and a `stale` one always (it would republish old text
  under a new date); the salvage write replaces a stale source file.
  `_may_write` replaces a `stale` destination only if it carries our marker.
  `subtitles.write_text` is atomic and removes its `.part` file if interrupted.
