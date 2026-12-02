FROM node:22-bookworm-slim AS frontend
WORKDIR /ui
COPY frontend/package.json ./
RUN npm install --no-audit --no-fund
COPY frontend ./
RUN npm run build

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LITELLM_LOCAL_MODEL_COST_MAP=True
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --create-home diabetes
WORKDIR /app
RUN pip install --no-cache-dir uv==0.13.5
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
ENV PATH="/app/.venv/bin:$PATH"
COPY diabetes_platform ./diabetes_platform
COPY config ./config
COPY prompts ./prompts
COPY training ./training
COPY data ./data
COPY scripts ./scripts
COPY --from=frontend /ui/dist ./frontend/dist
RUN mkdir -p /app/artifacts && chown -R diabetes:diabetes /app
USER diabetes
EXPOSE 5001
CMD ["python", "-m", "uvicorn", "diabetes_platform.main:app", "--host", "0.0.0.0", "--port", "5001", "--workers", "1", "--no-access-log"]
