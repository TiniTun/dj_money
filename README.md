# dj_money

**dj_money** is a system for collecting, aggregating, and analyzing financial data from various bank accounts. The project allows you to automatically upload statements, parse them, categorize transactions, and build personal finance analytics.

## Main Features
- Import statements from different banks (supports CSV, XLSX, and other formats)
- Automatic categorization of expenses: rules by place first, then Claude; `/review` is for sorting the rest and checking its answers
- Storage of transaction history and exchange rates
- Integration with cloud storage (e.g., Yandex S3)
- Asynchronous task processing (parsing, uploading, categorization)
- Web interface for management and statistics viewing

## Technologies
- **Python 3**
- **Django** — main backend framework
- **Celery** — asynchronous tasks (parsing, file upload, categorization)
- **Redis** — message broker for Celery
- **Docker** and **docker-compose** — containerization and easy launch
- **PostgreSQL** — database
- **Claude API** (`anthropic`) — categories for expenses that no rule covers. Optional: without `ANTHROPIC_API_KEY` they wait on `/review`
- **boto3** — working with S3-compatible storage

## Quick Start (locally via Docker)

1. Clone the repository:
   ```bash
   git clone <repo_url>
   cd dj_money
   ```
2. Create a `.env` file with the required environment variables (`settings.py` for details).
3. Start the services (dev):
   ```bash
   docker-compose -f docker-compose.yml -f docker-compose.dev.yml up --build
   ```
4. To run Celery tasks, use:
   ```bash
   docker-compose -f docker-compose.yml -f docker-compose.dev.yml run --rm celery
   ```
5. The application will be available at http://localhost:8000

## Deployment (Raspberry Pi)

Production runs on a Raspberry Pi (arm64) from `docker-compose.pi.yml`, Postgres included. Caddy listens on loopback only; Tailscale Serve adds HTTPS, so the app is reachable only inside the tailnet. In the commands below `pi` is the SSH host of the Pi and the app lives in `~/projects/dj_money`.

GitHub Actions (`.github/workflows/ci.yml`) runs the tests and checks that the image builds. It does not deploy.

- **Deploy `main`:** copy the code, build on the Pi, migrate, restart:
  ```bash
  git fetch origin && git archive origin/main | ssh pi 'tar -x -C ~/projects/dj_money'
  ssh pi 'cd ~/projects/dj_money && C="docker compose -f docker-compose.pi.yml" && $C build web && $C run --rm -T web python manage.py migrate --noinput && $C up -d && $C restart caddy'
  ```
- **Rollback:** the same with an older commit instead of `origin/main`. Migrations are not reverted.
- **One-off commands:** `docker compose -f docker-compose.pi.yml exec web python manage.py <command>` on the Pi.
- **Config:** `.env` next to the compose file, never committed. The variables are those of `deploy/gcp/env.example`, with these differences: `DB_PASSWORD` is added, the host in `DATABASE_URL` is `db`, `CSRF_TRUSTED_ORIGINS` includes the port, and `DOMAIN`, `CLOUDSQL_INSTANCE` and `BACKUP_BUCKET` are not used. Run `up -d` after a change.
- **Backups:** `deploy/pi/backup.sh` runs from cron every day and keeps the last 30 dumps in `~/backups/dj_money`. The restore command is in the script.
- **HTTPS, once:** `sudo tailscale serve --bg --https=8444 http://127.0.0.1:8090`

Bank statements are still stored in a GCS bucket, which the app reads through the S3-compatible API.

### Previous setup (GCP)

Until December 2026 production was a GCE VM with Cloud SQL. `docker-compose.gcp.yml` and `deploy/gcp/` are kept for reference; the workflows that deployed there were removed and are in the git history. `deploy/gcp/Caddyfile` is still in use: the Pi imports its routes.

## Project Structure
- `money/` — main Django app (models, views, parsers, tasks)
- `blog/` — additional apps
- `media/` — uploaded files and statements
- `Dockerfile`, `docker-compose.yml` — containerization

## Contacts & Support
For questions and suggestions, create an issue or email the address listed in the project profile.