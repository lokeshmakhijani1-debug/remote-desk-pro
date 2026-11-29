# Deployment checklist

## Railway candidate deployment

Deploy only the `feature/v2-bidirectional-automation` branch for candidate validation. Keep `main` untouched and do not promote this candidate to production until all verification gates pass.

Railway should build from the repository-root `Dockerfile`. The container binds to Railway's injected `PORT` (defaults to 8080 when running outside Railway). Set the Railway healthcheck path to `/api/health`.

Set these service variables in Railway before deploying:

| Variable | Required value |
|---|---|
| `APP_ENV` | `production` |
| `APP_SECRET_KEY` | Unique random secret, at least 32 characters; keep it private |
| `DATABASE_URL` | Supabase/PostgreSQL connection URL for this app; do not use SQLite in an ephemeral container |
| `PUBLIC_BASE_URL` | The exact HTTPS public domain Railway assigns to this service, e.g. `https://your-service.up.railway.app` |
| `STUN_URL` | `stun:stun.l.google.com:19302` |
| `CORS_ORIGINS` | Only if the browser UI is hosted on a different origin; list exact HTTPS origins, comma-separated |

Do not manually set `PORT`; Railway injects it. Do not paste secrets into GitHub source files or share them in chat.

The Windows host agent runs on the owner's Windows PC, not in Railway. Set its local `RDP_SERVER` to the deployed HTTPS base URL (the agent should use WSS for WebSocket connections). The `RDP_BASE_URL` GitHub Actions secret is separate from Railway variables: set it to the exact public HTTPS root URL only when enabling live cloud E2E. For the manual universal QA workflow, supply the same authorized URL as its `base_url` input.

## Verification gates

1. GitHub Actions passes Python regression, frontend build, responsive layout, workflow stress/fault-injection, secret scan, Windows executable packaging, and the production Docker image build.
2. Railway deployment starts and binds to the injected `PORT`.
3. `GET /api/health` returns HTTP 200 and reports `database=postgresql`.
4. `GET /api/manifest` reports the deployed Railway commit SHA.
5. Register/login, device pairing, WebSocket handshake, consent approval, screen relay, clipboard and file-transfer consent flows pass against the authorized Railway target.
6. Run the Windows host-agent tests on a real Windows host; Linux CI cannot certify Windows capture/input behavior.
7. Confirm reconnect, session cleanup, and persistence across a redeploy before enabling real users.

A successful image build alone is not a deployment certification. Do not promote to production until all applicable gates pass.
