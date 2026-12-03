FROM astral/uv:0.13.12 AS uv

FROM python:3.12.16-slim-trixie AS runtime
RUN useradd --system --uid 10001 --no-create-home --home-dir /app app
ENV PYTHONUNBUFFERED=1 \
    PATH=/app/.venv/bin:$PATH
WORKDIR /app

FROM runtime AS builder
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

FROM runtime AS api
RUN apt-get update \
 && apt-get install -y --no-install-recommends libmagic1 \
 && rm -rf /var/lib/apt/lists/*
COPY --from=builder /app/.venv /app/.venv
USER app
EXPOSE 8000
CMD ["uvicorn", "conveyor.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]

FROM runtime AS worker-image
RUN apt-get update \
 && apt-get install -y --no-install-recommends imagemagick \
      libheif-plugin-libde265 libheif-plugin-dav1d libheif-plugin-aomenc \
 && rm -rf /var/lib/apt/lists/*
COPY docker/imagemagick-policy.xml /etc/ImageMagick-7/policy.xml
ENV MAGICK_THREAD_LIMIT=1
COPY --from=builder /app/.venv /app/.venv
USER app
CMD ["python", "-m", "conveyor.workers.image"]
