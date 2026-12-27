# Stage 1: Build the React + Vite frontend
FROM node:24-slim AS frontend
WORKDIR /app
COPY package.json package-lock.json tsconfig.json vite.config.js index.html ./
COPY public ./public
COPY src ./src
RUN npm ci && npm run build

# Stage 2: Python runtime + isolated sandbox + Litestream for Cloud Run GCS SQLite replication
FROM python:3.13-slim
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    bubblewrap \
    ca-certificates \
    curl \
    libseccomp2 \
    libgomp1 \
    libglib2.0-0 \
    && curl -fsSL https://github.com/benbjohnson/litestream/releases/download/v0.3.13/litestream-v0.3.13-linux-amd64.tar.gz \
       | tar -xz -C /usr/local/bin \
    && chmod +x /usr/local/bin/litestream \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt runtime-requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir --target /app/.runtime -r runtime-requirements.txt

COPY app.py auth.py demo.py designer.py doctor.py importer.py models.py worker.py entrypoint.sh ./
# The documented GCS mount at /mnt/gcs can also hold database replicas.
# Only the root server may traverse its parent. Workers receive staged inputs.
RUN chmod +x /app/entrypoint.sh && mkdir -p /mnt && chmod 0700 /mnt
COPY --from=frontend /app/dist ./dist

ENV VAULT_DATA=/data \
    VAULT_HTTPS=1 \
    PORT=5080

VOLUME ["/data"]
EXPOSE 5080

ENTRYPOINT ["/app/entrypoint.sh"]
