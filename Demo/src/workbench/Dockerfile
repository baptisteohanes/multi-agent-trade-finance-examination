# workbench image. Build context is Demo/src (azd `docker.context: ..`, remoteBuild in ACR), so `common/` is reachable.
#   az acr build ... --file <absolute path of Demo/src/workbench/Dockerfile> Demo/src
# Two stages. Stage `web` builds the SPA: `npm ci` from the committed package-lock.json (exact versions, sha512 integrity, public registry; a tarball that does not match its integrity fails the
# build), the unit tests, the type check and the Vite build. Stage 2 is the API image: base pinned by DIGEST (the multi-arch index of python:3.12-slim-bookworm, the same as docs-service), Python
# dependencies from the hash-locked requirements.lock with --require-hashes, and the built SPA copied from stage `web`. Nothing is fetched from a floating tag.
# The ODBC driver comes from the Microsoft package repository: its signing key is VERIFIED against a SHA-256 before it is trusted and msodbcsql18 is installed at an EXACT version (same hardening as the
# ops-runner image; refreshing the key hash or the version is a reviewed change, made in all service Dockerfiles together).
FROM node:22-bookworm-slim@sha256:e9f565d32859f0cbfb52125eafe8be39390f24dac302dc3cdf566e8ba3ab21ee AS web
WORKDIR /build
ENV CI=true
COPY workbench/web/package.json workbench/web/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund --registry https://registry.npmjs.org/
COPY workbench/web/index.html workbench/web/tsconfig.json workbench/web/vite.config.ts ./
COPY workbench/web/src ./src
RUN npx vitest run && npm run build

FROM python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df

ARG MS_PKG_SIGNER_SHA256=2fa9c05d591a1582a9aba276272478c262e95ad00acf60eaee1644d93941e3c6
ARG MSODBCSQL18_VERSION=18.7.1.1-1

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl gnupg ca-certificates unixodbc \
 && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc -o /tmp/microsoft.asc \
 && echo "${MS_PKG_SIGNER_SHA256}  /tmp/microsoft.asc" | sha256sum -c - \
 && gpg --dearmor -o /usr/share/keyrings/microsoft-prod.gpg /tmp/microsoft.asc && rm /tmp/microsoft.asc \
 && echo "deb [arch=amd64 signed-by=/usr/share/keyrings/microsoft-prod.gpg] https://packages.microsoft.com/debian/12/prod bookworm main" > /etc/apt/sources.list.d/mssql-release.list \
 && apt-get update \
 && ACCEPT_EULA=Y apt-get install -y --no-install-recommends "msodbcsql18=${MSODBCSQL18_VERSION}" \
 && apt-get purge -y curl gnupg && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

COPY workbench/requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock && rm /tmp/requirements.lock

# tfdemo_common is copied, not installed (pure Python on PYTHONPATH)
COPY common/tfdemo_common /app/tfdemo_common
COPY workbench/workbench_api /app/workbench_api
COPY --from=web /build/dist /app/web

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    TF_WORKBENCH_STATIC_DIR=/app/web
WORKDIR /app
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
USER 10001

# every image listens on port 8000; /healthz is anonymous and touches nothing (SQL, Blob or any downstream)
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "workbench_api.main:create_production_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--timeout-keep-alive", "75"]
