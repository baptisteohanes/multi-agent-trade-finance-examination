# docs-service image. Build context is Demo/src (azd `docker.context: ..`, remoteBuild in ACR), so `common/` is reachable.
#   az acr build ... --file <absolute path of Demo/src/docs-service/Dockerfile> Demo/src   (az 2.93 checks --file against the WORKING DIRECTORY, so pass an absolute path; DEV-017)
# Supply chain: the base image is pinned by DIGEST (the multi-arch index of python:3.12-slim-bookworm), Python dependencies are
# installed from the hash-locked requirements.lock with --require-hashes, nothing is fetched from a floating tag. The ODBC driver comes from the
# Microsoft package repository: its signing key is VERIFIED against a SHA-256 before it is trusted and msodbcsql18 is installed at an EXACT version (same hardening as the ops-runner image;
# refreshing the key hash or the version is a reviewed change, made in all service Dockerfiles together).
# The ClamAV sidecar is NOT built here: Bicep runs the image the postprovision hook imported into ACR (signatures baked in at its build, referenced by digest).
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

COPY docs-service/requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock && rm /tmp/requirements.lock

# tfdemo_common is copied, not installed (pure Python on PYTHONPATH); fields-v1 is the pack file, copied from the output folder
COPY common/tfdemo_common /app/tfdemo_common
COPY docs-service/docs_service /app/docs_service
COPY agents/skills/tf-trade-document-fields/references/field-catalogue.json /app/contract/field-catalogue.json

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app
WORKDIR /app
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
USER 10001

# every image listens on port 8000; /healthz is anonymous and touches nothing (SQL, Blob, ClamAV, Document Intelligence)
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "docs_service.main:create_production_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--timeout-keep-alive", "75"]
