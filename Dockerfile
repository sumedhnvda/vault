# Stage 1: Build the React + Vite frontend
FROM node:24-slim AS frontend
WORKDIR /app
COPY package.json package-lock.json tsconfig.json vite.config.js index.html ./
COPY public ./public
COPY src ./src
RUN npm ci && npm run build

# Stage 2: Python runtime + isolated Bubblewrap sandbox
FROM python:3.13-slim
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    bubblewrap \
    libseccomp2 \
    libgomp1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt runtime-requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir --target /app/.runtime -r runtime-requirements.txt

COPY app.py demo.py designer.py importer.py models.py worker.py ./
COPY --from=frontend /app/dist ./dist

ENV VAULT_DATA=/data \
    VAULT_HTTPS=1 \
    PORT=5080

VOLUME ["/data"]
EXPOSE 5080

CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:${PORT:-5080} --workers 1 --threads 4 --timeout 120 app:app"]
