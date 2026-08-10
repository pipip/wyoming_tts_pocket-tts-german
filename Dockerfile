FROM python:3.12-slim

LABEL org.opencontainers.image.title="pocket-tts-wyoming" \
      org.opencontainers.image.description="Kyutai Pocket TTS as a Wyoming service for Home Assistant, with a web based voice manager" \
      org.opencontainers.image.source="https://github.com/bejak1999/pocket-tts-wyoming" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/data \
    HF_HOME=/data/huggingface \
    PTTS_DATA_DIR=/data

# libsndfile lets pocket-tts read mp3/flac/ogg voice samples; curl is for the healthcheck.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libsndfile1 curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# CPU-only torch. Kept below 2.10 so pocket-tts' int8 quantization keeps working
# without the optional torchao extension.
RUN pip install --index-url https://download.pytorch.org/whl/cpu "torch>=2.5,<2.10"

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY pocket_tts_wyoming ./pocket_tts_wyoming

VOLUME ["/data"]
EXPOSE 10200 8080

# Checks the Wyoming port, which is the service Home Assistant depends on and is
# present even when the web UI is switched off.
HEALTHCHECK --interval=30s --timeout=5s --start-period=180s --retries=5 \
    CMD python -c "import os,socket; socket.create_connection(('127.0.0.1', int(os.environ.get('PTTS_WYOMING_PORT', '10200'))), 3).close()" || exit 1

ENTRYPOINT ["python", "-m", "pocket_tts_wyoming"]
