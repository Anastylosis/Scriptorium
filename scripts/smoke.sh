#!/usr/bin/env bash
# End-to-end check with a real model and real speech: folder mode, tiny model.
# The unit suite never loads faster-whisper, so a broken ctranslate2/av/onnx
# bump only shows up here. Needs nothing on the host but Docker.
#
#   scripts/smoke.sh [image]       SMOKE_MODELS=/path reuses a models cache
set -euo pipefail

IMAGE="${1:-scriptorium:dev}"
WORK="$(mktemp -d)"
mkdir -p "$WORK/media" "$WORK/state" "$WORK/models"
MODELS="${SMOKE_MODELS:-$WORK/models}"
mkdir -p "$MODELS"

# Container output is root-owned, so a plain rm may not be allowed to finish.
cleanup() {
  rm -rf "$WORK" 2>/dev/null ||
    docker run --rm -v "$WORK":/w --entrypoint rm "$IMAGE" -rf /w/media /w/state /w/models
  rm -rf "$WORK" 2>/dev/null || true
}
trap cleanup EXIT

fail() { echo "smoke: FAIL: $*" >&2; exit 1; }

scriptorium() {
  docker run --rm -e WATCH_DIRS=/media -e WATCH_MIN_AGE=0 -e MODEL=tiny \
    -e WATCH_LANGS=en -e RUN_ONCE=1 "$@" \
    -v "$WORK/media":/media -v "$WORK/state":/state -v "$MODELS":/models "$IMAGE"
}

echo "smoke: synthesising speech"
docker run --rm -v "$WORK/media":/out debian:stable-slim sh -c '
  apt-get update -qq && apt-get install -y -qq espeak-ng >/dev/null &&
  espeak-ng -v en-us -s 130 -w /out/speech.wav \
    "The quick brown fox jumps over the lazy dog. This is a test of the subtitle worker."'

# The image ships no ffmpeg binary; PyAV does the muxing.
docker run --rm -v "$WORK/media":/media --entrypoint python "$IMAGE" -c '
import av

src = av.open("/media/speech.wav")
rate = src.streams.audio[0].rate
out = av.open("/media/clip.mkv", "w")
stream = out.add_stream("aac", rate=rate)
stream.layout = "mono"
resampler = av.AudioResampler(format="fltp", layout="mono", rate=rate)
for frame in src.decode(audio=0):
    for f in resampler.resample(frame):
        out.mux(stream.encode(f))
for f in resampler.resample(None):
    out.mux(stream.encode(f))
out.mux(stream.encode(None))
out.close()
'
docker run --rm -v "$WORK/media":/m --entrypoint rm "$IMAGE" -f /m/speech.wav

echo "smoke: pass 1, default output"
scriptorium || fail "container exited non-zero"

LEDGER="$WORK/state/ledger.json"
SRT="$WORK/media/clip.en.srt"
[ -f "$LEDGER" ] || fail "no ledger written"
flat="$(tr -d ' \n' < "$LEDGER")"
case "$flat" in
  *'"/media/clip.mkv":{'*) ;;
  *) fail "ledger has no entry for clip.mkv: $flat" ;;
esac
case "$flat" in *'"result":"ok"'*) ;; *) fail "ledger result is not ok: $flat" ;; esac
case "$flat" in *'"wrote":["'*) ;; *) fail "ledger wrote is empty: $flat" ;; esac

show() { echo "--- $SRT" >&2; cat "$SRT" >&2 || true; }
[ -f "$SRT" ] || { show; fail "clip.en.srt was not written"; }
grep -Eq '[0-9]{2}:[0-9]{2}:[0-9]{2},[0-9]{3} --> ' "$SRT" || { show; fail "no cue timestamps"; }
grep -qF '[scriptorium]' "$SRT" || { show; fail "no [scriptorium] marker"; }
grep -Eiq 'fox|dog|test' "$SRT" || { show; fail "none of fox/dog/test transcribed"; }

echo "smoke: pass 2, REGENERATE=never keeps a hand-made .srt"
printf '1\n00:00:00,000 --> 00:00:02,000\nhand made\n' > "$WORK/hand.srt"
docker run --rm -v "$WORK":/w --entrypoint cp "$IMAGE" /w/hand.srt /w/media/clip.en.srt
docker run --rm -v "$WORK":/w --entrypoint rm "$IMAGE" -f /w/state/ledger.json /w/media/clip.en.vtt
scriptorium -e OUTPUT_FORMATS=srt,vtt -e REGENERATE=never || fail "pass 2 exited non-zero"
cmp -s "$SRT" "$WORK/hand.srt" || { show; fail "hand-made .srt was overwritten"; }
[ -f "$WORK/media/clip.en.vtt" ] || fail "clip.en.vtt was not written"

echo "smoke: ok"
