# API and worker image (FR-FND-07). Same image; the Compose service picks the command.
FROM python:3.12-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1
WORKDIR /app

# Dependencies first so code edits do not invalidate this layer.
COPY pyproject.toml uv.lock ./
# Cache mount keeps uv's download cache (~2 GB with Docling/torch) out of the image.
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project

# Docling models baked in: the non-root user cannot write a model cache, and the worker
# must not download at runtime (FR-ING-09). Offline mode makes a missing model fail loudly.
RUN docling-tools models download layout tableformer rapidocr -o /opt/docling-models
# Same for chunking (spec 004): tiktoken cl100k_base and FastEmbed Qdrant/bm25 (D-0068).
ENV TIKTOKEN_CACHE_DIR=/opt/tiktoken FASTEMBED_CACHE_PATH=/opt/fastembed-models
RUN python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')" \
 && python -c "from fastembed import SparseTextEmbedding as S; S('Qdrant/bm25')" \
 && python -c "from fastembed import TextEmbedding as T; T('sentence-transformers/all-MiniLM-L6-v2')" \
 && chmod -R a+rX /opt/tiktoken /opt/fastembed-models
# Guardrail classifiers (spec 012, NFR-GRD-04): ONNX weights into a baked HF cache.
ENV HF_HUB_CACHE=/opt/hf-models
RUN python -c "\
from huggingface_hub import snapshot_download as d; \
d('protectai/deberta-v3-base-prompt-injection-v2', allow_patterns=['onnx/*.json','onnx/*.model','onnx/model.onnx']); \
d('protectai/unbiased-toxic-roberta-onnx', allow_patterns=['*.json','*.model','model.onnx']); \
d('Jean-Baptiste/roberta-large-ner-english', revision='8f3abc1ef81ffbbb0e80568d4fed1dd10d459548', allow_patterns=['config.json','vocab.json','merges.txt','model.onnx'])" \
 && chmod -R a+rX /opt/hf-models
ENV DOCLING_ARTIFACTS_PATH=/opt/docling-models HF_HUB_OFFLINE=1 HF_HOME=/tmp/hf

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

RUN useradd --system --uid 10001 app
USER app

EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]
