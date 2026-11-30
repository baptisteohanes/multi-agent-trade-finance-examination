# CS22 demo ops-runner image (P10-T05): the in-VNet data-plane job. Python 3.12 + Microsoft ODBC Driver 18 (Entra token authentication to Azure SQL) + tfdemo_common.
# Built by the postprovision hook with `az acr build` from a STAGED context (Demo/.build/ops-runner/ctx) that copies, read-only, Demo/data/schema/**, Demo/data/dataset/**,
# Demo/data/generator/** (only what Demo/data/generator/image-context.json includes), Demo/scripts/seed/payload/** and Demo/src/common/** next to this folder's sources. The file is passed to `az acr build` RELATIVE TO THE CONTEXT
# (G0 D11). The image holds no secret: the job authenticates only with its user-assigned managed identity.
#
# ORIGIN of the ODBC layer: Demo/scripts/probes/echo/Dockerfile (G0-proven build).
# Supply chain (council S10, P13 H2): the base image is pinned by DIGEST (the multi-arch index of python:3.12-slim-bookworm, the same as the eight service images), the Microsoft repository key is
# VERIFIED against a SHA-256 before it is trusted (a rotated key stops the build instead of being trusted silently), and msodbcsql18 is installed at an EXACT version (apt checks the .deb against the
# repository's signed index). Refreshing any of the three (digest, key hash, package version) is a reviewed change, made together with a re-run of Demo/scripts/audit/Invoke-DependencyAudit.ps1.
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

# tfdemo_common dependencies, hash-pinned (the lock file of P04, universal for Python 3.12)
COPY payload/common/requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock && rm /tmp/requirements.lock

# generator dependencies (reportlab, pypdf, pillow, arabic-reshaper, python-bidi, PyYAML), hash-pinned: the `seed`, `reset` and `sync-user-directory` modes import tfdemo_dataset (Demo/data/generator/image-context.json).
# The production lock only, never the dev lock. Without it those modes stop with exit 6 and name the missing module (they report `not-built` only while the seed payload folder is absent).
COPY payload/generator/requirements.lock /tmp/generator.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/generator.lock && rm /tmp/generator.lock

# payload: schema files, grants template, dataset, generator (only the files image-context.json names), seed payload and tfdemo_common (PYTHONPATH below; no build step)
COPY payload /payload
COPY ops_runner /app/ops_runner

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app:/payload/common \
    OPS_PAYLOAD_DIR=/payload \
    OPS_WORK_DIR=/tmp/ops-out
WORKDIR /app
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin ops && mkdir -p /tmp/ops-out && chown ops /tmp/ops-out
USER 10001

# the job start override supplies only `args`: --mode <m1,m2,...> --args-b64 <base64 JSON> --run-id <guid>
ENTRYPOINT ["python", "-m", "ops_runner"]
