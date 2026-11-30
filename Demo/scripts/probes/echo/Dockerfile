# CS22 phase-0 probe image (throwaway). Mirrors what the real Container App images need: Python 3.12, pyodbc and Microsoft ODBC Driver 18
# for Entra token authentication to Azure SQL. One image serves the echo app (app.py) and the in-VNet ops-runner job (ops.py, command override).
# Built in the probe ACR with `az acr build` (no local Docker needed).
FROM python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl gnupg ca-certificates unixodbc \
 && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /usr/share/keyrings/microsoft-prod.gpg \
 && echo "deb [arch=amd64 signed-by=/usr/share/keyrings/microsoft-prod.gpg] https://packages.microsoft.com/debian/12/prod bookworm main" > /etc/apt/sources.list.d/mssql-release.list \
 && apt-get update \
 && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 \
 && apt-get purge -y curl gnupg && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir pyodbc==5.2.0
WORKDIR /app
COPY app.py ops.py netcheck.py /app/
EXPOSE 80
CMD ["python", "/app/app.py"]
