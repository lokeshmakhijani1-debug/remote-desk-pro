FROM node:22-bookworm-slim AS frontend-build
WORKDIR /app/frontend
ARG VITE_CONTACT_EMAIL
ENV VITE_CONTACT_EMAIL=${VITE_CONTACT_EMAIL}
COPY frontend/package*.json ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
# Render injects PORT at runtime; use a Render-compatible fallback for local containers.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=10000
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && apt-get update \
    && apt-get install -y --no-install-recommends gosu \
    && rm -rf /var/lib/apt/lists/*
COPY backend ./backend
COPY --from=frontend-build /app/frontend/dist ./frontend/dist
RUN groupadd --system appgroup \
    && useradd --system --gid appgroup --home-dir /app --no-create-home appuser \
    && chown -R appuser:appgroup /app
USER root
EXPOSE 10000
CMD ["sh","-c","mkdir -p /data && chown appuser:appgroup /data && exec gosu appuser uvicorn backend.main:app --host 0.0.0.0 --port \"${PORT:-10000}\" --proxy-headers --forwarded-allow-ips='*'"]
