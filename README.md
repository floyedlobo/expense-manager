# Accounts Tracker

A mobile-first Django app for tracking workers, daily attendance, advances, cash given, and weekly wage payouts.

## Current features

- Worker master with weekly wage amount
- Daily present/absent attendance
- Advance and general cash ledger entries
- Weekly wage payment with manual deduction of outstanding advances
- Worker detail view with recent attendance and ledger history
- Django admin for direct data management

## Local setup

1. Create and activate a Python virtual environment:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Run migrations:
   ```bash
   python3 manage.py migrate
   ```
4. Create an admin user:
   ```bash
   python3 manage.py createsuperuser
   ```
5. Start the server:
   ```bash
   python3 manage.py runserver
   ```
6. Open `http://127.0.0.1:8000/` and sign in.

If your virtual environment is activated, `python manage.py ...` will also work because `python` resolves to the venv interpreter.

## Notes

- Local development uses SQLite by default.
- Database and host settings can be overridden with environment variables prefixed with `DJANGO_`.
- Payroll calculations currently use the configured weekly wage and track attendance separately.

## Docker run

1. Build and start the container:
   ```bash
   docker compose up --build
   ```
2. Open `http://127.0.0.1:8000/`.
3. Create an admin user in the running container when needed:
   ```bash
   docker compose exec web python manage.py createsuperuser
   ```

Notes:

- The container runs migrations automatically on startup.
- SQLite data is stored on the host in `/data/db.sqlite3`.
- To stop the app, run `docker compose down`.
- To access it over a LAN IP or domain, extend `DJANGO_ALLOWED_HOSTS` in `docker-compose.yml`.

## Redeploy on server

When the code is already checked out on the server, redeploy the current checkout with:

```bash
bash scripts/redeploy.sh
```

Recommended flow:

1. Pull the latest code:
   ```bash
   git pull --ff-only
   ```
2. Redeploy:
   ```bash
   bash scripts/redeploy.sh
   ```

What the script does:

- Verifies `docker` and `docker compose` are available.
- Backs up `/data/db.sqlite3` into `backups/` if the database file exists.
- Stops the current Compose services, removes any leftover conflicting container name, then rebuilds and restarts the stack.
- Prints Compose status and fails if the `web` service is not running.
- Shows recent container logs automatically if the redeploy fails.

Optional environment variables:

- `BACKUP_DB=0` to skip the SQLite backup step.
- `DB_PATH=/path/to/db.sqlite3` to override the database file location.
- `SERVICE_NAME=web` to check a different Compose service after restart.
- `CONTAINER_NAME=accounts-web` to override the container name cleanup target if needed.

## Next build targets

- Settings screen for currency, week start, and custom categories
- CSV export and backup workflow
- PostgreSQL Docker deployment
- Optional PWA install support
