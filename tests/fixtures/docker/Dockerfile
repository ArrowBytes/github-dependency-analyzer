# syntax=docker/dockerfile:1
ARG PYTHON_VERSION=3.12
ARG NODE_TAG

FROM --platform=$BUILDPLATFORM node:${NODE_TAG:-20-alpine} AS frontend
WORKDIR /web
RUN npm ci && npm install -g pnpm@9.1.0 \
    && yarn global add serve
RUN npm install --save-dev typescript@~5.6.0 --registry https://registry.npmjs.org ./local-pkg

FROM python:${PYTHON_VERSION}-slim AS base
RUN apt-get update && apt-get install -y --no-install-recommends gcc \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt
RUN --mount=type=cache,target=/root/.cache \
    python -m pip install "uvicorn[standard]==0.30.6" \
        gunicorn \
        -e . \
        https://example.com/pkg-1.0.whl

FROM base AS final
COPY --from=frontend /web/dist /app/static
COPY --from=nginx:1.27@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef /etc/nginx/nginx.conf /etc/nginx/
RUN ["pip", "install", "httpx>=0.27"]
CMD ["gunicorn", "app:app"]
