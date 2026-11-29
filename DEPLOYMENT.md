# Deployment checklist

## Railway (candidate deployment)

The service must deploy from `feature/v2-bidirectional-automation` for this candidate. The currently connected Railway service was configured to deploy `main`; change the service's source branch in Railway's settings only when you are ready to test this branch. Do not merge this branch into `main` as part of the candidate test.

The Docker image now listens on the platform-provided `PORT` (Railway's current healthcheck targets port 8080). Keep the Railway healthcheck path set to `/api/health`.

Set these variables in the Railway service environment before deploying:

| Variable | Required value |
|---|---|
| `APP_ENV` | `production` |
| `APP_SECRET_KEY` | Unique random secret, at least 32 characters; keep it private |
| `DATABASE_URL` | Supabase/PostgreSQL connection URL for this app; do not use the default SQLite database for an ephemeral Railway container |
| `PUBLIC_BASE_URL` | `https://remote-desk-pro-production.up.railway.app` |
| `STUN_URL` | `stun:stun.l.google.com:19302` |

If the browser UI is hosted on a different origin, add that exact HTTPS origin to `CORS_ORIGINS` (comma-separated if more than one). Same-origin UI/API hosting does not need a separate CORS origin.

The Windows host agent runs on the owner's Windows PC, not in Railway. Set its local `RDP_SERVER` to the deployed HTTPS base URL (the agent should use WSS for WebSocket connections). Never put the agent's local setting or database credentials in tracked source.

## Render

The existing `render.yaml` remains configured for `main` intentionally. It declares `DATABASE_URL`, `CORS_ORIGINS`, `PUBLIC_BASE_URL`, and `RDP_SERVER` as dashboard-supplied values. Do not sync this feature branch into the production Render service as part of this candidate validation.

## Verification gates

1. Docker build succeeds.
2. Container starts and binds to the injected `PORT`.
3. `GET /api/health` returns HTTP 200 and reports PostgreSQL.
4. `GET /api/manifest` reports the expected candidate commit.
5. Register/login, device pairing, WebSocket handshake, consent approval, screen relay, clipboard and file-transfer consent flows pass.
6. Run the Windows host-agent tests on a real Windows host; Linux CI cannot certify Windows capture/input behavior.
7. Confirm reconnect, session cleanup, and persistence across a redeploy before enabling real users.

A successful image build alone is not a deployment certification. Do not promote to production until all applicable gates pass.
