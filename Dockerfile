FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EF_HOST=0.0.0.0 \
    EF_PORT=8765 \
    EF_DATA_DIR=/data \
    EF_SOURCE_ROOT=/library

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/
COPY web/ ./web/

RUN mkdir -p /data /library

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('EF_PORT', '8765'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/setup/status', timeout=3)" || exit 1

CMD ["sh", "-c", "python -m uvicorn src.server:app --host ${EF_HOST:-0.0.0.0} --port ${EF_PORT:-8765}"]
