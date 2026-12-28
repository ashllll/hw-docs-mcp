# ==============================================================================
# hw-docs-mcp v2.0 — Clean single-stage python:3.12-slim runtime
# - Zero mandatory GitHub clones or C++ compilation (reproducible on amd64/arm64)
# - CJK FTS5 powered by pure-Python `jieba` + SQLite built-in `unicode61` & `trigram`
#   (pages.db remains 100% standard SQLite, readable by any external tool)
# - Mature parsers: `cmsis-svd` + `svdsuite` (SVD), `kiutils` (KiCad), `rapidocr` (CPU OCR)
# ==============================================================================
FROM python:3.12-slim

ARG APT_MIRROR=""
ARG PYPI_INDEX_URL=https://pypi.org/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8091 \
    USE_JIEBA_TOKENIZER=1 \
    USE_SIMPLE_TOKENIZER=0

WORKDIR /app

RUN if [ -n "${APT_MIRROR}" ]; then \
        mirror_host="${APT_MIRROR#http://}"; \
        mirror_host="${mirror_host#https://}"; \
        mirror_host="${mirror_host%%/*}"; \
        for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.sources /etc/apt/sources.list.d/*.list; do \
            [ -f "$f" ] && sed -i "s|deb.debian.org|${mirror_host}|g; s|security.debian.org|${mirror_host}|g" "$f" || true; \
        done; \
    fi \
    && apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --index-url "${PYPI_INDEX_URL}" -r /app/requirements.txt

COPY app /app

EXPOSE 8091

CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8091}"]
