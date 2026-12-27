FROM python:3.11-slim

WORKDIR /app

# Copy the package source and project README before installing the project.
COPY pyproject.toml uv.lock README.md ./
COPY app ./app
# The versions of uv.lock, the same ones that CI tests, as limits for pip.
RUN --mount=from=ghcr.io/astral-sh/uv:0.11.14,source=/uv,target=/bin/uv \
    uv export --locked --no-hashes --no-emit-project --quiet --output-file /tmp/locked.txt
# sentence-transformers (the CrossEncoder fallback reranker) depends on torch, and
# PyPI's Linux torch wheels bundle CUDA: ~3 GB of NVIDIA libraries the service
# never uses. Install the CPU-only build first so `pip install .` reuses it.
RUN pip install --no-cache-dir --no-deps --constraint /tmp/locked.txt \
    --index-url https://download.pytorch.org/whl/cpu torch
RUN pip install --no-cache-dir --constraint /tmp/locked.txt .
# The models that order the passages. Without them here, the first question would
# download them and block its worker meanwhile.
RUN python -c "from app.services import reranker as r; assert r._get_flashrank() and r._get_mmr_emb()"

COPY . .

# Initialise the database once before the workers start: each worker's
# lifespan would otherwise race the others on migrations and seeding.
# Each worker loads its own copy of the ranking models (about 0.35 GB in all):
# with more than two, raise the memory limit of the api service in Compose.
CMD ["sh", "-c", "python -m app.db.migrate && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2"]
