# Morrow

Morrow is a locally runnable multi-business appointment platform. It includes public business profiles, a booking wizard, customer accounts, owner and staff workspaces, and a separate platform administration area.

The backend uses Flask blueprints, Jinja, Flask-Login, Flask-WTF, SQLAlchemy, Alembic, SQLite, and PostgreSQL via Psycopg 3. The frontend uses CSS and vanilla JavaScript with locally bundled FullCalendar, Chart.js, Lucide, Luxon, and Inter. See [the architecture and capability checklist](ARCHITECTURE.md) for entity relationships, user journeys, and the permission matrix.

## Start locally

Use Python 3.12 or later. From this directory:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m flask --app wsgi db upgrade
.\.venv\Scripts\python.exe -m flask --app wsgi seed-demo
.\.venv\Scripts\python.exe -m flask --app wsgi run
```

On macOS or Linux, use `.venv/bin/python` and `cp .env.example .env`. Visit [http://127.0.0.1:5000](http://127.0.0.1:5000). Open **My appointments** after sign-in to switch to a business workspace.

| Demo role | Email |
| --- | --- |
| Customer | customer@morrow.example |
| Business owner | owner@morrow.example |
| Staff | staff@morrow.example |

All demo accounts use the shared password `MorrowDemo2026!`. The demo command is explicit, idempotent, and disabled in production. The example businesses, reviews, and appointments are fictional. The database is placed in `instance/appointments.sqlite` by default.

## Configuration and deployment

See [OKD deployment and release instructions](DEPLOYMENT_OKD.md) for PostgreSQL setup, persistent uploads, the container build, and the two-replica deployment.

| Variable | Behavior |
| --- | --- |
| `APP_ENV` | Use `production` to require a production secret and HTTPS origin, enable secure cookies and HSTS, and disable demo seeding and console recovery and invitation links. |
| `SECRET_KEY` | Set a stable, random secret of at least 32 characters in production. A missing development secret is generated per process, so sessions end on restart. |
| `PUBLIC_ORIGIN` | Canonical public HTTP(S) origin for booking, invitation, and reset links. Use the actual domain and HTTPS in production. |
| `DATABASE_URL` | SQLite by default. Set a `postgresql+psycopg://` URL for a shared PostgreSQL database. A relative SQLite path lives under Flask’s instance directory. |
| `MORROW_INSTANCE_PATH` | Optional absolute instance directory. Mount it on shared storage when running multiple replicas. |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` | PostgreSQL connections per web process. Defaults are 2 pooled and 1 overflow. |
| `TRUSTED_PROXY`, `WEB_THREADS` | Waitress trusted proxy address and worker threads. The proxy is disabled by default. Threads default to 4. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM` | Optional SMTP host, port and sender. |
| `SMTP_STARTTLS`, `SMTP_USERNAME`, `SMTP_PASSWORD` | SMTP STARTTLS is enabled by default. Credentials are optional for trusted relays. |

Generate a deployment secret with `python -c "import secrets; print(secrets.token_hex(32))"` and put it in the deployment’s secret store. Use a fresh production instance directory. Configure the environment, run migrations once, then start the production WSGI server behind an HTTPS reverse proxy. The proxy should preserve the canonical Host, set `X-Forwarded-Proto`, and strip incoming client-supplied forwarding headers.

```sh
python -m flask --app wsgi db upgrade
python -m flask --app wsgi create-admin admin@example.org
TRUSTED_PROXY=127.0.0.1 python serve.py
```

Waitress listens on port 8080. Check `/health` for database connectivity and `/live` for process liveness. Run the web process and the reminder job from the same directory with the same configured environment. Store the instance directory on a persistent, private local disk. Forward a trusted client IP to the application only after configuring the proxy to replace that header. By default, authentication throttles requests by the IP Flask sees.

### Email and reminders

Customers can book appointments and create business workspaces immediately after registration. Staff join using a valid invitation link and the account named in the invitation. An owner can copy and share the invitation link directly. Bookings, the in-app inbox, and reminders use the local database. Password recovery and automatic invitation email delivery require SMTP in production. With no SMTP relay, development prints recovery and invitation links to the server console.

Run `python -m flask --app wsgi send-reminders` every five minutes with cron, Task Scheduler, or another external scheduler. The command checks confirmed appointments against each business’s reminder offsets, writes deduplicated in-app messages, and sends opted-in notification email in batches. The web workers do not run schedulers. Reminder offsets use a one-hour delivery window and require periodic execution.

### Migrations and data recovery

Run `python -m flask --app wsgi db migrate -m "Describe the schema change"`, review the generated migration, then run `python -m flask --app wsgi db upgrade`. Use `python -m flask --app wsgi db check` to check for unapplied model changes.

Run `python -m flask --app wsgi backup-db path/to/new-snapshot.sqlite` to take a consistent SQLite snapshot. Keep a separate copy of `instance/uploads` and store backups securely. To restore, stop the web and reminder processes, preserve a copy of the existing instance directory, create a fresh instance directory, copy the snapshot as the configured SQLite file, restore uploads, run `db upgrade`, and restart. Review the restored database before reopening traffic.

## Verification

Install `requirements-dev.txt` and run `python -m pytest -q`. Tests use independent temporary SQLite files by default. Set `TEST_DATABASE_URL` to a dedicated PostgreSQL database ending in `_test` to run the same suite with isolated schemas. They cover registration, login, recovery, invitation acceptance, CSRF, endpoint permissions, onboarding, foreign keys, concurrent booking, overlap, buffers, calendar availability, daylight saving changes, atomic rescheduling, and reminder deduplication.

For a browser smoke test, sign in as a customer and verify selection of service, team, date, and time. In the owner workspace, open Calendar and switch between day, week, month, and agenda views. Calendar event details also link to a form-based reschedule flow. Inspect the app at 320, 375, 768, 1024, 1440 and wider viewport widths.

The repeatable browser suite uses a running seeded development server and Firefox. From the project directory, install the optional Node tools with `npm install --prefix .venv/assets playwright-core axe-core`, then use `node .venv/assets/node_modules/playwright-core/cli.js install firefox` and `node tests/browser_smoke.cjs`. Set `MORROW_TEST_URL` to override the loopback URL, `MORROW_RUN_AXE=1` to include the automated accessibility scan, and `MORROW_QA_SCREENSHOTS` if screenshots are needed.

## Operational limits

- SQLite WAL allows concurrent reads with one writer. PostgreSQL coordinates booking and scheduling across replicas with a transaction-scoped advisory lock. The application serializes these writes across businesses, which can limit throughput at higher traffic.
- Estimated revenue sums completed appointment snapshots. Team utilization uses regular scheduled hours as its denominator. Availability edits affect future slot searches while existing appointments retain their current times.
- SMTP relay behavior and deliverability depend on the installation. A worker interruption after a relay accepts a message but before the acknowledgement is recorded can result in a retry.
- Appointments store UTC and scheduling uses IANA time zones. The current interface is English. Payment processing, recurring bookings, external calendar sync, messaging gateways and multi-branch scheduling are extension points.
- Profile and appointment export covers end-user profile and booking data. Customer accounts can be anonymized after open appointments are resolved. Owners and platform administrators need to coordinate account closure with the operator.
- The interface includes keyboard controls, reduced-motion support, color contrast and text status labels. A full manual WCAG conformance audit and live SMTP verification are deployment checks.

## Image and asset provenance

The built-in ImageGen tool generated [studio-scenes.webp](app/static/images/studio-scenes.webp). The prompt was:

> Use case: photorealistic-natural. Asset type: website hero and three storefront covers in a 2×2 contact sheet with four equal landscape quadrants and absolutely no gutters, borders, logos or text. Top left: natural editorial photo of two adult women, a small studio owner wearing a soft charcoal apron checking a tablet on a light oak counter with a visiting client, sunlit modern independent wellness studio with plaster walls and green plants. Top right: warm neutral spa treatment room with folded towels and soft morning light. Bottom left: refined neighborhood strength studio with functional weights, wood, and concrete. Bottom right: sunlit portrait photography studio with canvas backdrop, camera tripod, and stool. Understated editorial photography, realistic people and materials, warm neutrals with muted violet accents. Keep each subject inside its own quadrant.

The generated image is encoded as WebP for delivery. The site displays the quadrants as individual scenes. Vendored frontend licenses are included under `app/static/vendor`.
