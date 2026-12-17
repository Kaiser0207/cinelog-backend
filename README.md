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

Optional settings for the redesign endpoints: `SITE_URL` (frontend origin used in RSS and
share-page links, default `https://cinerooms.vercel.app`), `PUBLIC_API_URL` (this API's
origin for `og:image`; Render's own `RENDER_EXTERNAL_URL` is used when it is unset), and
`TMDB_BASE_URL` / `ITUNES_BASE_URL` to point at stand-in servers in local testing.

Useful optional settings include `DB_POOL_MIN=1`, `DB_POOL_MAX=10`,
`DB_CONNECT_TIMEOUT=10` (seconds to wait for a new database connection),
`JWT_TTL_HOURS=24`, `TRUST_PROXY_HEADERS=true` on Render,
`RATE_LIMIT_MAX_BUCKETS=5000`, `MAX_UPLOAD_BYTES=8388608`, `LOG_LEVEL=INFO`, and
`DISCORD_WEBHOOK_URL`.

### CORS for preview deployments

`ALLOWED_ORIGINS` is an exact list, which cannot cover preview deployments whose
hostname changes with every build. `ALLOWED_ORIGIN_REGEX` is an optional regular
expression checked in addition to that list. The whole `Origin` value must match it,
and an expression that does not compile aborts startup. When it is unset, CORS
behaves exactly as before.

Vercel preview hostnames look like `<project>-<hash>-<scope>.vercel.app` and
`<project>-git-<branch>-<scope>.vercel.app`, where `<scope>` is the account or team
slug. To allow only this project's previews, keep both the project prefix and the
scope suffix (replace `your-scope` with the real slug):

```
ALLOWED_ORIGIN_REGEX=https://cinerooms-[a-z0-9-]+-your-scope\.vercel\.app
```

Do not drop the scope: anyone can create a Vercel project whose name starts with
`cinerooms-`. Passkey login stays tied to `RP_ID`/`RP_EXPECTED_ORIGIN`, so a preview
origin can only sign in with the admin password. Remove the variable once the preview
is no longer needed.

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

Tests that need PostgreSQL are skipped unless `TEST_DATABASE_URL` is set. Point it at
any disposable server with a role that may create databases; each test creates its
own `t_cinelog_*` database and drops it afterwards, and never writes to the database
named in the URL:

```bash
TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres \
  uv run --with-requirements requirements-dev.txt pytest
```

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

## Redesign API

Endpoints added for the redesigned client. Every original endpoint is unchanged apart
from extra keys in some responses. Migration 3 only adds nullable columns and the
`review_drafts` table, so an older release keeps working against the upgraded database.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/library` | Every visible film in one response; one query, cached in-process, `ETag` + `Cache-Control: no-cache` |
| `GET /api/stats`, `GET /api/stats/wrap` | Statistics and the year-in-review cards, computed from the library (dates in Asia/Taipei) |
| `GET /api/search` | Which films match a query and in which field, with a snippet |
| `POST /api/log` | Admin: record a watch; creates a bare entry for a new film |
| `GET /api/colors/swatches` | Admin: the main colours a poster offers |
| `GET/PUT/DELETE /api/drafts/{key}`, `GET /api/drafts` | Admin: editor autosave |
| `GET /api/music/preview-search`, `POST /api/reviews/{id}/preview/refresh` | iTunes 30-second previews |
| `GET /api/admin/backfill/status`, `POST /api/admin/backfill` | Admin: fill columns added after a film was saved |
| `GET /og/review/{id}.png`, `GET /share/review/{id}`, `GET /rss.xml` | Link preview image, crawler page, feed |

The library cache is dropped by `services.library_cache.invalidate()`, which every
endpoint that changes what the library shows calls after its transaction commits. A new
write endpoint must do the same.

Film colours come from `movies.poster_colors` (the poster's two characteristic colours)
and are turned into the full colour set on every read by `services/poster_colors.py`.
`data/poster_pairs_seed.json` holds the reviewed pairs of the films that predate the
column; `data/preview_seed.json` holds their hand-checked track previews.

### Backfilling existing films

Nothing is backfilled automatically. Signed in as admin:

1. `GET /api/admin/backfill/status` shows how many films lack each column.
2. `POST /api/admin/backfill?dry_run=1` lists every value it would write.
3. `POST /api/admin/backfill?dry_run=0` writes them. `fields=` limits the run to any of
   `titles,backdrops,colors,previews`.

Each write is an `UPDATE` of one column guarded by `WHERE <column> IS NULL` (or an empty
backdrop list). It never goes through the film upsert, so stored titles and posters
cannot change, and running it again changes nothing. Titles and backdrops need
`TMDB_API_KEY`; without it those two are reported as errors and the rest still runs.

The link-preview image uses Big Shoulders Display (`assets/fonts/`, SIL Open Font
License 1.1; the licence text is alongside the font).

## Backup and restore

`GET /api/admin/export` (admin token required) downloads
`cinerooms-backup-YYYYMMDD-HHMM.json`: every table in the `public` schema except
`admin_passkeys`, `auth_challenges` and `ai_usage_logs`, read in one read-only
snapshot. Soft-deleted reviews are included. Tables and columns are discovered at
request time, so later migrations are covered automatically. Each table carries its
column types, its rows and a row count.

`scripts/restore_export.py` loads such a file into an empty database, meaning every
table in the file is either missing or has no rows:

```bash
python scripts/restore_export.py backup.json --database-url postgresql://... --verify-only
python scripts/restore_export.py backup.json --database-url postgresql://... --yes
```

Missing tables are created from this checkout's schema, up to the migrations recorded
in the file. The whole restore is one transaction: rows are inserted in foreign-key
order, sequences are moved past the restored ids, and every table is read back and
compared with the file before commit. A column that exists in the file but not in the
target is an error, never dropped silently. `--verify-only` performs the same restore
and checks and then rolls back, which proves a backup file is usable without keeping
the data. Passkeys are not exported; register them again after a restore.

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

`Backend CI` installs the pinned tools in `requirements-dev.txt`, runs pytest
(with a `postgres:16` service container for the database tests), compiles all Python
sources, checks production/test modules with Ruff's Pyflakes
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
