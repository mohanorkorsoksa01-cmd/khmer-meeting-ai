FROM python:3.12-slim

ARG INCLUDE_KRAMA=0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/home/user \
    PATH="/home/user/.local/bin:$PATH" \
    PORT=7860

# System dependencies: FFmpeg (Audio Studio & ASR), Chromium (Khmer A4 PDF export), Khmer fonts
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    chromium \
    fonts-khmeros \
    fonts-noto-core \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 1000 user

WORKDIR /app

COPY requirements.txt requirements-cloud.txt /app/
RUN pip install --no-cache-dir --upgrade pip && \
    if [ "$INCLUDE_KRAMA" = "1" ]; then \
        pip install --no-cache-dir -r /app/requirements.txt && \
        python -c "from huggingface_hub import snapshot_download; snapshot_download('Nukthean/krama-asr-khmer-onnx', local_dir='/app/models/krama-asr-khmer-onnx')"; \
    else \
        pip install --no-cache-dir -r /app/requirements-cloud.txt; \
    fi

COPY app /app/app
COPY static /app/static
COPY templates /app/templates

RUN mkdir -p /app/data/uploads /app/data/chunks /app/data/exports && \
    chown -R user:user /app && \
    chmod -R 775 /app/data

USER user

EXPOSE 7860

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860} --timeout-keep-alive 30 --proxy-headers --forwarded-allow-ips=*"]
