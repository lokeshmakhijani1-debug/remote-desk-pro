FROM node:22-bookworm-slim AS frontend-build
WORKDIR /app/frontend
ARG VITE_CONTACT_EMAIL
ENV VITE_CONTACT_EMAIL=${VITE_CONTACT_EMAIL}
COPY frontend/package*.json ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
# Railway defaults its service port to 8080; Render injects PORT=10000.
# Respect the platform-provided PORT instead of pinning the process to one host's port.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080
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
EXPOSE 8080
CMD ["sh","-c","mkdir -p /data && chown appuser:appgroup /data && exec gosu appuser uvicorn backend.main:app --host 0.0.0.0 --port \"${PORT:-8080}\" --proxy-headers --forwarded-allow-ips='*'"]
