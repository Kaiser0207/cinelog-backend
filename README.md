# CineRooms Backend

FastAPI + PostgreSQL backend for CineRooms. Production runs on Render, while movie,
music and AI data come from TMDB, Spotify and Gemini. Images are stored in Supabase
Storage because Render free-tier local files do not survive sleep, restart or deploy.

## Environment variables

Copy `.env.example` to `.env` for local development. Never commit `.env`, database
credentials, service-role keys, passwords or deploy-hook URLs.

Required for normal operation:

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | PostgreSQL connection string |
| `TMDB_API_KEY` | TMDB search/detail API |
| `GEMINI_API_KEY` | AI score, semantic search and TLDR |
| `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` | Spotify track search |
| `ADMIN_PASSWORD` | Admin password login |
| `JWT_SECRET` | Independent random JWT signing secret, at least 32 bytes |
| `RP_ID` | Passkey relying-party hostname, e.g. `cinerooms.vercel.app` |
| `RP_EXPECTED_ORIGIN` | Exact passkey frontend origin, HTTPS in production |
| `ALLOWED_ORIGINS` | Required comma-separated production HTTPS origins allowed by CORS; no wildcard/localhost, and must include `RP_EXPECTED_ORIGIN` |

Production image uploads additionally require:

| Variable | Purpose |
| --- | --- |
| `SUPABASE_URL` | Supabase project URL |
| `SUPABASE_SERVICE_ROLE_KEY` | Server-only Storage credential; set only on Render |
| `SUPABASE_STORAGE_BUCKET` | Public image bucket name |
| `SUPABASE_STORAGE_PUBLIC_URL` | Optional CDN/custom public base URL |

Render automatically injects `RENDER=true`, so the backend recognizes the platform as
production even if `ENV` was accidentally omitted. Setting `ENV=production` explicitly
is still recommended for clarity and non-Render production hosts. Production startup
intentionally fails when the admin password is empty, `JWT_SECRET` is
missing/short/reused as the password, or passkey settings still point at localhost.
API docs (`/docs`, `/redoc`, `/openapi.json`) are also disabled in production.

Useful optional settings include `DB_POOL_MIN=1`, `DB_POOL_MAX=10`,
`JWT_TTL_HOURS=24`, `TRUST_PROXY_HEADERS=true` on Render,
`RATE_LIMIT_MAX_BUCKETS=5000`, `MAX_UPLOAD_BYTES=8388608`, `LOG_LEVEL=INFO`, and
`DISCORD_WEBHOOK_URL`.

## Local development and tests

With `uv` installed:

```bash
cp .env.example .env
uv venv
uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/uvicorn main:app --reload
```

Run the isolated test suite and syntax compilation without contacting the production
database or external APIs:

```bash
uv run --with-requirements requirements-dev.txt pytest
python3 -m compileall -q .
```

`pytest.ini` restricts collection to `tests/`; the older root-level `test_*.py` files
are manual scripts and are not part of CI.

## Database lifecycle

Startup creates base tables and applies ordered, transactional migrations recorded in
`schema_migrations`. A failed migration aborts startup instead of serving against a
partially upgraded schema. The pool defaults to one warm connection and closes all
connections during shutdown.

Endpoints:

- `GET /health`: process liveness only; intentionally does not query PostgreSQL.
- `GET /ready`: PostgreSQL readiness; returns `503` when the database is unavailable.
- `GET /version`: non-sensitive app version and `RENDER_GIT_COMMIT`, used to prove the
  expected source revision is actually live (`local` outside Render).
- `GET /api/reviews/reactions/palette`: latest-feature deployment probe; `200` confirms
  the reactions API version is live.

## Render deployment order

1. Create/configure PostgreSQL and set `DATABASE_URL`.
2. Create a public Supabase Storage bucket and set the three required Storage
   variables on Render; the custom public URL remains optional. Never expose the
   service-role key to Vercel or browser code.
3. Set `ENV=production`, independent `ADMIN_PASSWORD`/`JWT_SECRET`, production
   passkey values, CORS origins and external API credentials.
4. Deploy. Startup validates auth configuration, opens the pool and applies pending
   migrations before accepting traffic.
5. Verify `GET /ready` returns `200`.
6. Verify `GET /api/reviews/reactions/palette` returns `200`; this is the established
   signal that the reactions-capable release is live.

The in-process rate limiter is appropriate for the current single Render worker. If
the service scales to multiple workers, add a shared gateway or Redis-backed limiter.

## GitHub Actions

`Backend CI` installs the pinned tools in `requirements-dev.txt`, runs pytest,
compiles all Python sources, checks production/test modules with Ruff's Pyflakes
rules (`--select F`), and audits `requirements.txt` with pip-audit on pushes, pull
requests and manual runs.

`Render Manual Deploy` is workflow-dispatch only. Add the Render deploy-hook URL as a
repository secret named `RENDER_DEPLOY_HOOK_URL`; the workflow never contains the
actual secret. Run it from the latest commit on Render's linked/main branch. By
default it requires `/version` to equal that workflow run's `GITHUB_SHA`; when
dispatching from another branch, explicitly enter the full commit SHA that Render's
linked branch will deploy. It records the pre-deploy version, triggers the hook, then
requires `/ready=200`, the palette probe `=200`, and the exact expected commit before
succeeding. The workflow does not pass a `ref` to Render, and does not commit, push or
modify source files.
