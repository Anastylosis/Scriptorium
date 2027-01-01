# syntax=docker/dockerfile:1.7
ARG PYTHON_VERSION=3.12

FROM python:${PYTHON_VERSION}-slim

# The release build passes the git tag here; a dev build sends the branch
# name and a local `make image` sends nothing, both of which __init__.py
# resolves to 0.0.0 rather than a stale release number. COMMIT and DATE are
# declared but unused: the shared publish workflow sends all three together,
# and an undeclared build arg is a build warning. metadata-action already
# puts both into the image labels.
ARG VERSION=""
ARG COMMIT=""
ARG DATE=""

LABEL org.opencontainers.image.title="Scriptorium" \
      org.opencontainers.image.description="Self-hosted subtitles for a video library: faster-whisper transcribes, Ollama optionally translates" \
      org.opencontainers.image.source="https://github.com/Anastylosis/Scriptorium" \
      org.opencontainers.image.licenses="GPL-3.0-only"

# No ffmpeg package: PyAV is already a dependency of faster-whisper and its
# wheel carries the FFmpeg libraries, so decoding needs no separate binary.
COPY requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install -r /tmp/requirements.txt && rm /tmp/requirements.txt

# OMP_NUM_THREADS: CTranslate2 oversubscribes otherwise; the worker sets cpu_threads itself.
# HF_HOME lives under /models so tokenizer downloads survive container recreation.
ENV SCRIPTORIUM_VERSION=${VERSION} \
    SCRIPTORIUM_CONTAINER=1 \
    PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    ORT_DISABLE_TELEMETRY=1 \
    HF_HOME=/models/hf \
    MODEL_DIR=/models \
    HTTP_PORT=8088

WORKDIR /app
COPY scriptorium/ /app/scriptorium/
COPY scripts/retime.py /app/scripts/retime.py
# The Python packages bring their own, but for the two in licenses/.
COPY LICENSE /app/LICENSE
COPY licenses/ /app/licenses/

VOLUME ["/models"]
EXPOSE 8088

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python", "-m", "scriptorium.healthcheck"]

ENTRYPOINT ["python", "-m", "scriptorium"]
