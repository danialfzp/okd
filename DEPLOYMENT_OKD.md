# Morrow on OKD 4.19

The manifests target a project named `morrow`. Two Waitress pods serve the same Flask app through an HTTPS Route. They share PostgreSQL, a persistent uploads volume, and a Flask signing key. The PostgreSQL StatefulSet has one replica.

## Local development

Use Python 3.12 from the repository root. On Windows, use `.venv\Scripts\python.exe` in place of `python` after creating the environment.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
cp .env.example .env
python -m flask --app wsgi db upgrade
python -m flask --app wsgi db check
python -m flask --app wsgi seed-demo
python -m flask --app wsgi run
```

SQLite is the default. For local PostgreSQL, connect to a disposable PostgreSQL 16 installation as an administrator and use `psql` to provision development and test databases.

```sql
CREATE ROLE morrow LOGIN;
\password morrow
CREATE DATABASE morrow OWNER morrow;
CREATE DATABASE morrow_test OWNER morrow;
```

Set `DATABASE_URL` to `postgresql+psycopg://morrow:<percent-encoded-password>@127.0.0.1:5432/morrow` in the private environment and run the same Alembic commands. The migration creates the schema on the selected engine. Moving existing SQLite application rows to PostgreSQL is a separate, planned data transfer with backups and integrity checks.

```sh
python -m pytest -q
# Set TEST_DATABASE_URL securely to the dedicated PostgreSQL morrow_test database, then repeat:
python -m pytest -q
```

The PostgreSQL fixture requires a database name ending in `_test` and permission to create schemas. Each test creates and removes its own randomly named schema. Keep `TEST_DATABASE_URL` separate from the application URL.

## Environment

| Setting | Deployment value |
| --- | --- |
| `APP_ENV` | `production` enables secure cookies, trusted-host checks, and HSTS. |
| `PUBLIC_ORIGIN` | Exact HTTPS Route origin, with no path, such as `https://morrow.apps.example.com`. |
| `SECRET_KEY` | One random value of at least 32 characters shared across the replicas. Rotating it invalidates existing sessions. |
| `DATABASE_URL` | PostgreSQL SQLAlchemy URI from the application Secret. Percent-encode reserved characters in credentials. |
| `POSTGRESQL_USER`, `POSTGRESQL_PASSWORD`, `POSTGRESQL_DATABASE` | Database StatefulSet Secret. These values must match the application URI. |
| `MORROW_INSTANCE_PATH` | Absolute writable path, `/var/lib/morrow` in the image. The web pods mount the same volume there. |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` | PostgreSQL pool per process, 2 plus 1 by default. Two steady-state pods can use up to 6 connections, with up to 9 during surge. Budget additional connections for jobs and operations. |
| `TRUSTED_PROXY` | Unset for direct access. Specify a trusted proxy IP when available. The OKD manifest uses `*` because router IPs may change and the supplied ingress policy restricts the application port to OKD ingress. |
| `WEB_THREADS` | Waitress thread count, default 4. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM`, `SMTP_STARTTLS`, `SMTP_USERNAME`, `SMTP_PASSWORD` | Optional SMTP configuration. Store credentials in a Secret and add explicit environment references to workloads that use them. |

Waitress trusts one proxy hop and processes only forwarded client IP and scheme. The Route replaces client-supplied forwarding metadata and sets the backend scheme to HTTPS. Apply the web NetworkPolicy before exposing the Route. The policy uses OKD’s OVN-Kubernetes ingress namespace label. Keep the web Service internal and restrict who can add NetworkPolicies, use port forwarding, or deploy workloads in the project. With a custom ingress setup, verify this trust boundary before using a wildcard proxy address. [OKD Route header configuration](https://docs.okd.io/4.19/networking/ingress_load_balancing/routes/nw-configuring-routes.html) · [OKD ingress NetworkPolicy](https://docs.okd.io/4.19/networking/network_security/network_policy/multitenant-network-policy.html)

## Container build

```sh
docker build -t morrow:local .
docker volume create morrow-local
docker run --rm -v morrow-local:/var/lib/morrow morrow:local \
  python -m flask --app wsgi db upgrade
docker run --rm -p 127.0.0.1:8080:8080 -v morrow-local:/var/lib/morrow \
  -e PUBLIC_ORIGIN=http://127.0.0.1:8080 morrow:local
```

The default image command is `python serve.py`, which binds Waitress to `0.0.0.0:8080`. Code is readable by arbitrary user IDs. The image instance directory is group-0 writable and the Pod security context lets OpenShift select the UID and volume group. Waitress creates upload files and directories with group write access. Ensure the RWX volume inherits the shared group and that restored upload directories grant it write access. The PostgreSQL image is the CentOS Stream 9 build of the Software Collections PostgreSQL 16 container. Its upstream test suite starts the image with an arbitrary UID. The volume still needs to support the group ownership assigned by the cluster. [PostgreSQL image](https://github.com/sclorg/postgresql-container) · [upstream arbitrary-UID tests](https://github.com/sclorg/postgresql-container/blob/master/test/run_test)

## First OKD deployment

Run these steps on the authorized operator host using a separate kubeconfig for this cluster. The example applies the namespace-scoped resources with a project administrator identity. Confirm the current context and API certificate before proceeding.

1. Choose a Route hostname covered by the ingress certificate. Replace `morrow.apps.example.com` in `deploy/okd/config.yaml`, `route.yaml`, and the three probe Host headers in `app.yaml`. Confirm that the internal registry is configured and that the default StorageClass can provision the PostgreSQL `ReadWriteOnce` claim and the uploads `ReadWriteMany` claim. If the default does not support both, select an appropriate StorageClass for the affected claim or bind a compatible PV.
2. Create the project. Make a protected copy of `secrets.example.yaml` outside the checkout. Replace every placeholder, keep the PostgreSQL password and URI encoding consistent, and apply the file from the protected location. Keep the same `SECRET_KEY` value across the rollout.
3. Apply the configuration, network policies, image build, release identity, and PostgreSQL. Wait for the database before starting the first build or running a migration Job.

```sh
oc new-project morrow
oc -n morrow apply -f /secure/path/morrow-secrets.yaml
oc -n morrow apply -f deploy/okd/config.yaml -f deploy/okd/network-policy.yaml
oc -n morrow apply -f deploy/okd/build.yaml -f deploy/okd/release-rbac.yaml
oc -n morrow apply -f deploy/okd/postgres.yaml
oc -n morrow rollout status statefulset/morrow-postgresql --timeout=5m
oc -n morrow apply -f deploy/okd/app.yaml
oc -n morrow get pvc
```

4. If the source repository is private, give its BuildConfig a read-only source Secret and link it with `oc -n morrow set build-secret --source bc/morrow morrow-git-source`. PostgreSQL and uploads claims must be bound. The web pods may wait for the first release image at this stage.
5. Once the reviewed deployment commit passes CI on the protected GitHub `main` branch, run the checked-in release script from a trusted, reviewed checkout. Use a release identity with the role provided in `release-rbac.yaml`. With `OKD_BUILD_MODE=native`, it starts an OKD build for that exact commit. In the default prebuilt mode it picks up the commit-specific tag published by a trusted rootless builder. Both paths create one migration Job from the candidate digest, run `db upgrade` and `db check`, then promote the digest. On migration failure, the candidate stays unpromoted.

```sh
bash deploy/okd/release.sh
oc -n morrow rollout status deployment/morrow --timeout=10m
oc -n morrow apply -f deploy/okd/route.yaml
oc -n morrow get deployment morrow
oc -n morrow get pods -l app.kubernetes.io/name=morrow
curl --fail https://morrow.apps.example.com/health
```

The release script handles the one-time migration on the first deployment and schema changes on later deployments. Keep rolling changes backward-compatible with the previous app image. Use expansion and contraction across separate releases when changing a column or removing data. Source-to-Image is unnecessary for the supplied Docker strategy. [OKD BuildConfig API](https://docs.okd.io/4.19/rest_api/workloads_apis/buildconfig-build-openshift-io-v1.html) · [OKD ImageStream update triggers](https://docs.okd.io/4.19/openshift_images/triggering-updates-on-imagestream-changes.html)

### Probes, rolling updates and recovery drill

`/health` issues a database query and returns 503 on connection failure. `/live` checks the HTTP process without touching the database. Waitress receives SIGTERM after the pre-stop wait and shuts down its worker dispatcher within the pod’s termination grace period. Set CPU and memory after observing startup, peak requests, and one extra rolling pod on your node.

```sh
oc -n morrow get deployment morrow
oc -n morrow get pods -l 'app.kubernetes.io/name=morrow,app.kubernetes.io/component=web' -o wide
oc -n morrow get endpointslice -l kubernetes.io/service-name=morrow
oc -n morrow rollout history deployment/morrow
oc -n morrow get deployment morrow -o jsonpath='{.spec.template.spec.containers[0].image}'
```

In an approved test window, choose one web pod from the listing and run `oc -n morrow delete pod <web-pod>`. Watch the web pod list return to two Ready pods while checking the public Route and a signed-in browser. For a rolling update, record the current image digest, run the release for a later tested commit, and verify the new digest, rollout history, two Ready endpoints, and the booking workflow. If a rollback is necessary and the database schema remains compatible, retag the previous tested digest as `morrow:release` and watch the rollout. Coordinate database restores separately.

## Automated releases through the SSH tunnel

GitHub Actions runs both databases on GitHub-hosted runners for pushes to `main` and pull requests. Those jobs receive no OKD credentials and never connect to the cluster. Protect `main` with reviews and the **SQLite and PostgreSQL** status check. Restrict changes to workflow and deployment files to trusted reviewers.

Use a dedicated private release host that can reach OKD through the existing SSH tunnel. Only the release host gets a limited cluster credential. The supplied namespace Role grants build instantiation, ImageStream promotion, and Job creation. Job creation allows execution of workload code with project access, so restrict this identity and the release host to trusted operators. The host also needs a read-only GitHub identity with repository contents and Actions metadata access. Store both credentials using the host’s secret facility. Use a short-lived cluster credential with a renewal process.

For example, given the real API hostname and a trusted SSH jump host:

```sh
ssh -N -o ExitOnForwardFailure=yes -o StrictHostKeyChecking=yes \
  -L 127.0.0.1:6443:api.cluster.example.com:6443 operator@jump.example.com
```

Provision the release kubeconfig with `server: https://127.0.0.1:6443`, `tls-server-name: api.cluster.example.com`, and the real cluster CA. Select the release identity and project in that kubeconfig. Pass the path through `KUBECONFIG`. Keep TLS validation enabled.

Schedule a single pull-based release process on the trusted host. For example, run the following every two minutes from a trusted service account’s timer with the correct environment. Use a reviewed, locally maintained copy of the release script. The timer never checks out or executes pull request code.

```sh
flock -n /var/lib/morrow-release/release.lock \
  bash /opt/morrow-release/deploy/okd/release.sh
```

The script reads the protected branch head and looks for a successful push workflow run matching that SHA. In native mode it submits the approved commit to BuildConfig and waits for the immutable output digest. In prebuilt mode it looks up the commit-specific ImageStream tag. It checks the database with that exact image and then promotes the digest. The ImageStream release tag updates the deployment automatically after promotion. A failed build or migration leaves the previous release active. This pull-based flow needs no public Kubernetes API, GitHub webhook to the cluster, or self-hosted GitHub runner attached to the source repository.

### Image building with restricted workloads

The web, migration, and database pods use the restricted security profile. Native OKD BuildConfig execution is managed by the cluster’s build controller and has its own privileged build infrastructure. Use `OKD_BUILD_MODE=native` only when that infrastructure is already authorized for your project. Runtime service accounts need no SCC additions. [OKD build strategy security](https://docs.okd.io/4.19/cicd/builds/securing-builds-by-strategy.html)

For sites that prohibit privileged build containers, keep the default prebuilt mode. Use a dedicated rootless Podman builder with private, TLS-verified access to your integrated registry. Use a separate registry publisher with write permission to the `morrow` image stream only. The builder must use the same protected-branch and successful-push-CI check as the release script before building anything. Have it publish to the commit-specific tag, then let the release poller pick up the digest:

```sh
# In a clean checkout of the exact commit that passed the protected-branch CI check.
commit="$(git rev-parse HEAD)"
image="$PRIVATE_REGISTRY_HOST/morrow/morrow:ci-$commit"
podman build --label "org.opencontainers.image.revision=$commit" -t "$image" .
podman push "$image"
bash deploy/okd/release.sh
```

Authenticate Podman with a protected auth file and configure its trust store with the registry CA. Keep the registry endpoint private. The application uses the internal service hostname after the digest is promoted.

To run reminders, schedule `python -m flask --app wsgi send-reminders` every five minutes as a separate Job or CronJob using the current release image and the application environment. Use the labels `app.kubernetes.io/name=morrow` and `app.kubernetes.io/component=reminders` so the database policy permits access. Use `concurrencyPolicy: Forbid` for a CronJob.

## Backups and restoration

Back up PostgreSQL and uploads separately. Stop writes or coordinate their snapshot times if exact consistency between database rows and media files is required. Use PostgreSQL client utilities compatible with the server version. Configure a private libpq service file and password file so credentials stay out of the command line. Native utilities use the libpq connection format.

```sh
pg_dump --dbname=service=morrow --format=custom --no-owner --no-acl --file=morrow.dump
pg_restore --exit-on-error --no-owner --no-acl --dbname=service=morrow-restore morrow.dump
```

Restore to a newly created database under a recovery identity, restore the corresponding upload snapshot, run Alembic checks, and verify the application before switching traffic. Keep copies off the single node. SQLite uses the existing `flask backup-db` command.

## Troubleshooting and limits

- **PVC Pending or uploads unwritable** — inspect claim events, volume access modes, provisioner permissions, and the group assigned by the restricted SCC. A prepared RWX backend is required for this manifest.
- **PostgreSQL unavailable** — inspect the StatefulSet and pod logs, service DNS, claim status, credentials, and the database ingress policy. The web pods should be removed from service by readiness while liveness stays healthy.
- **Route rejects requests or forms fail CSRF** — check certificate trust, canonical Host, the configured Route, trusted proxy settings and forwarded scheme. Keep secure-cookie and CSRF protection enabled.
- **Build or rollout stalls** — inspect the BuildConfig, build status, image registry, migration logs, and deployment events. Verify enough CPU and memory for the surge replica.
- **Inputs fail under load** — review advisory lock contention and pool saturation. Critical writes serialize across all businesses and can return a retryable conflict after five seconds. Keep these transactions short and have all scheduling writers use the same protocol.
- **Single-node availability** — two web replicas cover individual web-pod failure and support rolling releases. One PostgreSQL replica, one node, and one storage backend remain failure points. Node, disk, or database failure can cause an outage.
- **Internal transport** — the Route terminates TLS at the ingress. The example keeps the PostgreSQL and web pod connections on private cluster networks. Configure a PostgreSQL server certificate and Psycopg `sslmode=verify-full` if your environment requires database TLS.
- **Resource targets** — requests and limits are starting points. Storage, Route admission, arbitrary-UID behavior on your volume, automated rollout, and actual failover must be verified on the target cluster. Use tested image digests for production promotion and base image updates.
