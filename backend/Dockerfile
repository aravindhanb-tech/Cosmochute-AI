# Code Mode sandbox: only the official Node binary (no npm, no packages) for isolated, permission-locked scripts
FROM node:26-slim AS node

FROM python:3.12-slim
COPY --from=node /usr/local/bin/node /usr/local/bin/node
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8010

COPY requirements.txt .
# CPU-only PyTorch for Docling (layout / table / OCR models run on CPU; no CUDA download)
RUN pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.txt
# Docling models are fetched once into the state volume (or mount a local copy and set COSMO_DOCLING_MODELS)
ENV HF_HOME=/app/state/hf

COPY app.py synonyms.csv ./
COPY backend ./backend
COPY .claude/skills ./.claude/skills
COPY data ./data
RUN mkdir -p docs/drafts
COPY eval ./eval

EXPOSE 8010

CMD ["python", "app.py"]
