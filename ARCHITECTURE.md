# Appointment platform architecture

## Application and directory structure

`app/__init__.py` creates and configures the Flask app. `models.py` is the SQLAlchemy schema. Blueprints in `auth.py`, `public.py`, `workspace.py`, `account.py`, `admin.py` and `api.py` handle HTTP and render Jinja templates. `booking.py` owns availability, appointment writes and transitions. `notifications.py` owns the in-app inbox and scheduled delivery. Assets live under `app/static`; migrations and tests live beside the app. `wsgi.py` exports the Flask application and `serve.py` configures Waitress on port 8080.

## Entity relationships

A user can book as a customer and have memberships in multiple businesses. Each business has its own category, settings, membership, employees, service categories, services, customers and scheduling records. Employees and services are linked through assignments. A business customer can optionally link to a platform user. Each appointment links one business, employee, customer and service, with immutable service and occupancy snapshots. Appointment history records the actor and changes. Reviews link completed appointments, while favorites link users to public businesses. Notifications belong to users. Invitations, account tokens and audits record security-sensitive workflows.

## Journeys and permissions

| Journey | Customer | Employee | Owner | Administrator |
| --- | --- | --- | --- | --- |
| Discover, book, manage personal appointments | Own | Own | Own | Own |
| See business calendar and customer contact details | | Assigned appointments | Business-wide | |
| Manage service catalog and booking policies | | | Business-wide | |
| Manage working hours and time off | | Own, with permission | Business-wide | |
| View financial estimates and export business records | | | Business-wide | |
| Suspend accounts, manage categories, review audit events | | | | Platform-wide |

Customers proceed from discovery to service, staff, date and time, confirmation, and their account. An active account can book immediately. Customer appointments are linked by account ID. Existing business-managed records require an explicit account association, since a matching email alone cannot establish ownership. Owners finish onboarding in saved steps, publish a booking link, and manage the business from its workspace. Employees use their assigned calendar and update operational statuses. Administrators use a dedicated interface.

## Database and deployment

SQLite development uses foreign-key enforcement, WAL, and `BEGIN IMMEDIATE` for critical writes. PostgreSQL uses Psycopg 3, a small per-process pool, and a shared transaction-scoped advisory lock for the equivalent writes. Booking creation, rescheduling, service and staff eligibility, schedules, business rules, and relevant account changes take the lock before reading the state that they will modify. PostgreSQL READ COMMITTED makes the latest committed changes visible after lock acquisition. Locks are released on commit or rollback. Lock timeouts, deadlocks, and serialization failures are rolled back and treated as retryable conflicts.

On OKD, two Waitress replicas share one PostgreSQL database, one uploads volume, and one Flask signing key. Health readiness checks the database. Liveness checks the HTTP process. A migration Job runs separately and must complete before a candidate image is promoted to the ImageStream release tag. The tag change triggers the rolling update. See [deployment runbook](DEPLOYMENT_OKD.md).

## Design system

The interface uses an indigo accent, slate neutrals, readable sans-serif typography, a 4/8/12/16/24/32/48/64 px spacing scale, and text labels on appointment statuses. Public pages use a storefront layout. Workspaces use persistent desktop navigation with a mobile drawer, responsive tables, keyboard-accessible controls, and light and dark palettes.

## Implementation checklist

- [x] Foundation and migration
- [x] Authentication, permissions, onboarding
- [x] Business configuration and customer management
- [x] Booking engine and conflict protection
- [x] Public, customer and workspace interfaces
- [x] Calendar, analytics, notifications and administration
- [x] Automated and browser verification
- [x] Seed data and deployment documentation
