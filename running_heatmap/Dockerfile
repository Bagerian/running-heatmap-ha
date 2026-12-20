FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MPLCONFIGDIR=/tmp/matplotlib \
    OPENBLAS_NUM_THREADS=1 \
    HEATMAP_DATA_DIR=/data

WORKDIR /app
COPY app/pyproject.toml app/uv.lock ./
# Exact versions from uv.lock, so a later rebuild gives the same result.
RUN pip install --no-cache-dir uv==0.9.18 \
    && uv sync --frozen --no-dev --no-cache \
    && pip uninstall -y uv

COPY app/ ./
CMD ["/app/.venv/bin/python", "server.py"]
