# Renderverse

Nx monorepo for the Renderverse 3D portfolio, Ezbot, its chatbot, and Ops, the private career workspace behind them, with the ezcareer harness that runs Ops' career agents.

## Workspace Structure

| App                                        | Stack                           | Description                                       |
| ------------------------------------------ | ------------------------------- | ------------------------------------------------- |
| [renderverse](apps/renderverse/)           | React / Three.js / Vite         | 3D portfolio web app                              |
| [ezbot-harness](apps/ezbot-harness/)       | Python / LangGraph              | AI chatbot backend (work in progress)             |
| [ops-web](apps/ops-web/)                   | React / Vite / Tailwind         | Ops UI: job search, documents, portfolio          |
| [ops-api](apps/ops-api/)                   | Python / FastAPI / SQLAlchemy   | Ops system of record                              |
| [ezcareer-harness](apps/ezcareer-harness/) | Python / LangGraph / deepagents | Ops' career agents and workflows, served over A2A |
| [artifact-service](apps/artifact-service/) | Python / FastAPI / Playwright   | Prints documents to PDF, converts Word résumés    |

| Package                                          | Stack                  | Description                                                 |
| ------------------------------------------------ | ---------------------- | ----------------------------------------------------------- |
| [document-schema](packages/document-schema/)     | Python / Pydantic      | Résumé, CV and cover-letter model, edits and templates      |
| [observability](packages/observability/)         | Python / OpenTelemetry | Logging, traces and metrics for the Python services         |
| [document-renderer](packages/document-renderer/) | React / Paged.js       | Draws documents as paginated HTML, for ops-web and printing |

## Prerequisites

| Tool        | Notes                                                                |
| ----------- | -------------------------------------------------------------------- |
| Node.js     | CI uses Node 24                                                      |
| pnpm        | Version pinned in `packageManager`; `corepack enable` installs it    |
| uv          | Python dependency manager ([install](https://docs.astral.sh/uv/))    |
| Python      | 3.13+, downloaded automatically by `bootstrap` if none is installed  |
| Docker      | Runs Laya, the collector and the Ops Postgres, builds the app images |
| LibreOffice | Optional; artifact-service uses it to convert Word résumés           |

## Getting Started

Run once after cloning:

```bash
pnpm install
pnpm run bootstrap
```

`bootstrap` creates the `.venv`, installs every Python workspace member with `uv sync --all-packages`, and copies the root and each app's `.env.example` to `.env`. The root `.env` holds shared infrastructure settings (the OpenTelemetry collector); each app's `.env` holds settings only that app reads, including the ports and threads of its containers.

Then fill in the keys the apps need:

| File                         | Set                                                                                                                                       |
| ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `apps/ezcareer-harness/.env` | `OPENAI_API_KEY` and `ANTHROPIC_API_KEY`; `AIGW_BASE_URL` and `AIGW_API_KEY` for the OpenAI-compatible gateway that serves the glm models |
| `apps/ezbot-harness/.env`    | At least one free LLM key, e.g. `GROQ_API_KEY`                                                                                            |
| `apps/artifact-service/.env` | On macOS, `ARTIFACT_SERVICE_LIBREOFFICE__COMMAND=/Applications/LibreOffice.app/Contents/MacOS/soffice`                                    |
| `apps/renderverse/.env`      | `VITE_PORTFOLIO_USER_ID`, to show your published portfolio (see [Portfolio](#portfolio))                                                  |

Then apply ops-api's database migrations, which starts the Postgres container first. Run it again after each pull that brings new migrations:

```bash
pnpm run migrate
```

Run the apps from source with `pnpm run dev`, or build the production images with `pnpm run build` and run them with `pnpm run start`.

## Common Tasks

```bash
pnpm run dev                  # run every app's dev target
pnpm run dev:renderverse      # web app only
pnpm run dev:ezbot-harness    # chatbot API on the host (http://localhost:8000/docs), starts the Laya container first
pnpm run dev:ops-web          # Ops UI only (http://localhost:5174)
pnpm run dev:ops-api          # Ops API on the host (http://localhost:8100/ops-api/docs), starts Postgres and ops-worker first
pnpm nx run ops-api:worker    # ops-worker alone, which processes uploaded files and runs the job agent
pnpm run dev:ops              # the Ops UI, API and worker, in one terminal
pnpm run migrate              # apply ops-api's and ezcareer-harness's database migrations
pnpm nx run ezcareer-harness:dev  # career agents (http://localhost:8200/ezcareer/docs)
pnpm nx run artifact-service:dev  # PDFs and Word conversion (http://localhost:8210/artifact-service/docs), builds document-renderer first

pnpm run build                # production artifacts: renderverse and ops-web dist, the app images
pnpm run preview:renderverse  # serve the built dist locally
pnpm run preview:ops-web      # serve the built Ops UI (http://localhost:4174), proxying to ops-api like dev
pnpm run start                # run the built images locally to test them before production (collector, Postgres, Laya, Ezbot, ezcareer-harness, artifact-service, ops-api, ops-worker, ops-web, renderverse)
pnpm run lint                 # ESLint + Ruff
pnpm run test
pnpm run format               # Prettier + Ruff
pnpm run format:check

pnpm run infra:up             # start the OpenTelemetry collector and the Ops Postgres for local dev
pnpm run infra:logs
pnpm run infra:down           # stop every container, including Postgres and those from pnpm run start
```

Any target can be run directly with `pnpm nx run <project>:<target>`. Use `pnpm nx show project <project>` to list a project's targets, or `pnpm nx graph` to explore the workspace.

## Python

Python projects are members of the uv workspace declared in the root [pyproject.toml](pyproject.toml) and share the root `.venv` and `uv.lock`. To add a dependency to a member:

```bash
uv add --package ezbot-harness <package>
uv add --package ezbot-harness --dev <package>
```

A new Python app needs its own `pyproject.toml` and `project.json`, and must be listed under `[tool.uv.workspace].members`.

## Chat

Ezbot is a LangChain agent ([graph.py](apps/ezbot-harness/src/features/agent/graph.py)) backed by free LLM APIs. [llm/factory.py](apps/ezbot-harness/src/features/llm/factory.py) builds the models listed under `[[llm.models]]` in [config.toml](apps/ezbot-harness/config.toml), in fallback order: Groq, Mistral, Gemini and OpenRouter are built-in presets, and `openai_compatible` reaches any other OpenAI-compatible provider. A model whose API key is missing is skipped; Ezbot refuses to start if none is left.

The system prompt lives in [prompts/ezbot.yaml](apps/ezbot-harness/src/features/agent/prompts/ezbot.yaml): metadata (`version`, `author`, `date`, `status`), the declared `input_variables`, and `system_prompt` written as a Jinja template, so variables can drive `{% if %}` and `{% for %}`. The file is loaded and compiled once at startup, with `compile` variables bound from settings (e.g. `intent_enabled`). A middleware renders it before every model call, reading each `runtime` variable from the agent state when a step has set it, otherwise from the request's `EzbotContext` (e.g. `today`). A template that uses an undeclared variable, or is missing one, fails at startup or render. Keep static instructions first and dynamic parts last, since providers cache the unchanged start of a prompt.

Each tab starts its own session with `POST /ezbot/v1/session`, which returns a session id and doubles as the frontend's online check. The first call also sets an HttpOnly cookie, kept until the browser closes and shared by all its tabs; a session only answers to its session id together with the cookie that created it. Opening another tab starts a new chat and leaves the others running. Ezbot keeps the last 20 turns of each session in memory as the model's context, so the web app only sends the new message; a session ends after 15 minutes without a message. At 2,000 live sessions new ones are refused with a 503 (the bot shows offline) rather than evicting anyone. Sessions live in process memory, so Ezbot runs a single worker.

`POST /ezbot/v1/chat` streams the reply as Server-Sent Events, in the style of OpenAI's Responses API: `response.output_text.delta` events with the text, an optional `response.intent`, then `response.completed`, `response.cancelled` or `response.failed`. Each event's JSON repeats its `type`. The reply is generated independently of the connection: every event has an `id`, the client reconnects to `GET /ezbot/v1/chat/stream` with `Last-Event-ID` if the connection drops, and `POST /ezbot/v1/chat/stop` stops a reply. Messages are rate-limited, counting every tab together: 10 per 10 minutes per cookie, 20 per 10 minutes per client IP, and 50 per rolling 24 hours per client IP (IPv6 counted per /64), answered with `429 RATE_LIMITED` or `429 DAILY_LIMIT`. Creating sessions is not limited. Limits live in memory, so a restart resets them.

While the reply streams, the [Laya](https://github.com/NandhaKishorM/laya) intent classifier decides whether the visitor asked to see skills, projects, about or contact; if confident, the `response.intent` event adds a button to the reply that flies the camera there. Laya runs as its own CPU-only container, started by `pnpm run dev:ezbot-harness` (its image builds once on first use); without it the chat still works, just without buttons.

To chat locally:

1. Put a free API key in `apps/ezbot-harness/.env`, e.g. `GROQ_API_KEY`.
2. `pnpm run infra:up` to start the collector and Postgres, then `pnpm run dev:ezbot-harness`, which also starts Laya.
3. Set `VITE_CHATBOT_ENABLED=true` and `VITE_EZBOT_API_URL=http://localhost:8000` in `apps/renderverse/.env`, then `pnpm run dev:renderverse`.

In production the frontend and API must share a site (e.g. `example.com` and `api.example.com`) so the `SameSite=Lax` cookie is sent; set `EZBOT_APP__CORS_ORIGIN` to the frontend origin and `EZBOT_SESSION__COOKIE_SECURE=true`. Behind the Cloudflare Tunnel every request arrives from `cloudflared`, so [apps/ezbot-harness/docker-compose.yaml](apps/ezbot-harness/docker-compose.yaml) sets `EZBOT_RATE_LIMIT__CLIENT_IP_HEADER=cf-connecting-ip`; without it all visitors would share one IP's limits.

## Deployment

The frontend is built to `apps/renderverse/dist` for Cloudflare Pages, and a push to `main` that changes it publishes that build to GHCR as the `renderverse-spa` OCI artifact. [apps/renderverse/Dockerfile](apps/renderverse/Dockerfile) can also build it as an nginx image, taking its `VITE_*` settings from `apps/renderverse/.env` as build arguments. A `/config.json` served beside the site overrides `ezbotApiUrl`, `isChatbotEnabled`, `portfolioBucketUrl` and `portfolioUserId` when it starts. `pnpm run start` runs it with the other images, serving the built site on http://localhost:5173. The backend runs on a server from Docker images: [apps/ezbot-harness/Dockerfile](apps/ezbot-harness/Dockerfile) builds both `ezbot` and `ezbot-laya` (one target each), and [apps/ezbot-harness/docker-compose.yaml](apps/ezbot-harness/docker-compose.yaml) runs them. The root [docker-compose.yaml](docker-compose.yaml) includes it, adds the collector and Postgres, and puts every service on the `renderverse` network, where Ezbot reaches Laya, and locally the collector, by service name. The compose files run the images locally, so `pnpm run start` tests what production runs; production runs the images themselves, with no source code on the server. Postgres, the collector and renderverse have the `dev` profile, which production never enables, and `docker-compose.override.yaml` points the apps at that Postgres only locally.

Ops runs from images too. [apps/ops-api/Dockerfile](apps/ops-api/Dockerfile) builds ops-api, which the `ops-worker` service runs as `python -m src.worker` with no port, and [apps/ops-web/Dockerfile](apps/ops-web/Dockerfile) builds the UI and serves it with nginx on port 5174, forwarding `/ops-api` to ops-api, so `tailscale serve` on the VM only needs to point at it. ops-web's `build` target stays the Vite `dist`; build its image with `docker compose build ops-web`. ops-api reads its keys from `apps/ops-api/.env` and keeps local files in the `ops-api-data` volume while R2 is not set up. Under compose its database is the `postgres` service; in production its database URL points at Supabase. Once `pnpm run start` is up, apply its migrations with:

```bash
docker compose run --rm --no-deps ops-api alembic upgrade head
```

`docker compose --profile dev build` builds every image as `<name>:dev`, which `pnpm run start` then runs without building. To run other images, such as ones from GHCR, set `OPS_WEB_IMAGE`, `OPS_API_IMAGE` (which `ops-worker` also runs), `EZCAREER_HARNESS_IMAGE`, `ARTIFACT_SERVICE_IMAGE`, `EZBOT_IMAGE` or `EZBOT_LAYA_IMAGE` to a full reference such as `ghcr.io/<owner>/ops-api:<commit sha>`. Containers publish their ports on `127.0.0.1` only, for a Cloudflare Tunnel to reach.

Each app has its own `build-<app>.yml` workflow in [.github/workflows](.github/workflows). On a push to `main` that changes the app, it builds the image with [reusable-build-image.yml](.github/workflows/reusable-build-image.yml) and pushes it to private GHCR as `ghcr.io/<owner>/<image>:<full commit sha>` and `:main`. A run by hand on another branch pushes only the SHA tag. `build-ezbot.yml` builds both `ezbot` and `ezbot-laya`. `build-renderverse.yml` pushes the built site with `oras` as `renderverse-spa`, and reads its `VITE_*` settings from the repository's Actions variables and the `VITE_SECRET_ROOM_PASSWORD` secret, which is a secret only to keep it out of the logs, since the built site contains it. These settings are only the fallback in production, because the deploy copies blacksite-homelab's `config.json` into the site.

This repository never deploys. blacksite-homelab's `deploy-renderverse.yml` deploys each image with Kamal, at a commit that image was built at, as its [kamal/renderverse/README.md](https://github.com/kchong0702/blacksite-homelab/blob/main/kamal/renderverse/README.md) describes. Each deploy runs the migrations before the new container takes traffic and never migrates down, so every migration must work with the previous commit: add a column or table first, and drop or rename it only after a deployed commit stopped using it.

## Ops

Ops runs locally against the `postgres` service of the root docker compose, which stands in for Supabase. It has the `dev` profile: `pnpm run infra:up` starts it by name, `pnpm run start` enables the profile, and `migrate`, `dev:ops-api` and `ezcareer-harness:dev` start it first.

```bash
pnpm run migrate
pnpm run dev:ops
```

The UI on http://localhost:5174 proxies `/ops-api` to ops-api, the same path `tailscale serve` routes on the VM. Locally auth is off and every request acts as `auth.dev_email` from [config.toml](apps/ops-api/config.toml), as an admin. ops-api refuses to start with auth off unless `app.env` is `dev` and `auth.web_url` is on localhost, 127.0.0.1 or ::1.

Files uploaded to Documents and Data are stored and queued as imports, which ops-worker claims and processes; several workers can run at once. Run one with `pnpm nx run ops-api:worker`; `pnpm run dev`, `dev:ops` and `dev:ops-api` start it with the API. Without it, uploads stay queued. ops-worker also runs the job agent: once a minute it queues a run for every user whose local time has passed the `run_at` in their job preferences, and the Find button and the chat assistant queue runs too, one at a time per user.

The agents and documents need two more services. ops-api calls the ezcareer harness (http://localhost:8200) for the assistant, job search, tailoring, résumé import and email, and artifact-service (http://localhost:8210) to export PDFs and list the templates. The harness also uses artifact-service, to read and print imported résumés. `pnpm run dev` starts everything; on its own, start them with `pnpm nx run ezcareer-harness:dev` and `pnpm nx run artifact-service:dev`.

### Portfolio

Only an admin sees Portfolio. With auth on, give your user the admin role in the database (`users.role = 'admin'`); locally the dev user is always an admin.

Publishing writes the release to `sites/<user_id>/release/current.json`, with its images and videos under `sites/<user_id>/media/`. With every `OPS_API_STORAGE__R2__*` variable set, it goes to the R2 public bucket, and uploads go to the private one; otherwise both stay under `apps/ops-api/.data/`. `OPS_API_PORTFOLIO__SITE_URL` is where the site is served (locally http://localhost:5173); without it, Portfolio hides the cover image and video buttons.

renderverse reads the current release straight from the bucket, never from ops-api. Set `VITE_PORTFOLIO_USER_ID` to your Ops user id, and `VITE_PORTFOLIO_BUCKET_URL` to the public bucket's address, or in production `portfolioUserId` and `portfolioBucketUrl` in the site's `config.json` in blacksite-homelab, which win over them; leave it empty locally, where the dev server serves `/sites/...` from `apps/ops-api/.data/storage`. In production the bucket needs a CORS rule allowing GET from the site's domain.

### Sign-in

With `OPS_API_AUTH__ENABLED=true`, Ops needs a signed-in session: an email and password, GitHub, or any OpenID Connect provider such as Google. `OPS_API_AUTH__SECRET_KEY` must be set (e.g. `openssl rand -hex 32`); [apps/ops-api/.env.example](apps/ops-api/.env.example) lists every variable.

Each OpenID Connect provider is a `[auth.oidc.<name>]` table in [config.toml](apps/ops-api/config.toml) with a `label` for its button and its discovery document as `config_url`. Google is already there. To add another, add its table; no code changes:

```toml
[auth.oidc.microsoft]
label = "Microsoft"
config_url = "https://login.microsoftonline.com/<tenant-id>/v2.0/.well-known/openid-configuration"
```

A provider appears on the sign-in page once its client id and secret are set, as `OPS_API_AUTH__OIDC__<NAME>__CLIENT_ID` and `OPS_API_AUTH__OIDC__<NAME>__CLIENT_SECRET`, or `OPS_API_AUTH__GITHUB__CLIENT_ID` and `OPS_API_AUTH__GITHUB__CLIENT_SECRET` for GitHub. Register this callback URL at the provider (`auth.web_url` is where ops-web is served):

```
<auth.web_url>/ops-api/v1/auth/<name>/callback
```

The name is stored with each linked account, so after renaming a provider's table its linked accounts no longer sign in.

The `users` table is the allowlist. Only a seeded user can sign in, by any method, and sign-in never creates a user. Seed one in the database, with the email lowercased and trimmed and a role of `admin` or `user`:

```sql
INSERT INTO users (id, email, role, created_at) VALUES (gen_random_uuid(), 'you@example.com', 'admin', now());
```

There is no sign-up or password reset page. Set or replace a seeded user's password on the machine running ops-api:

```bash
cd apps/ops-api && uv run python -m src.core.auth.cli set-password you@example.com
```

The first Google or GitHub sign-in with a verified email that matches a seeded user links that account, but only while the user has no sign-in method yet. After that, link or unlink another account in Settings while signed in; the last method can't be removed.

To revoke access, set `users.disabled_at` (e.g. `UPDATE users SET disabled_at = now() WHERE email = 'you@example.com'`). Sign-in and any open session stop working at once, and the user's data stays. Clear it to restore access.

Password sign-in is limited per email and per client address. ops-api takes the client address from `X-Forwarded-For` only when the request comes from an address in `app.forwarded_allow_ips` (`127.0.0.1` by default). In docker compose, ops-web's nginx overwrites that header with the client's address, and `OPS_API_APP__FORWARDED_ALLOW_IPS` trusts Docker's private networks, so each client is counted on its own. A proxy in front of nginx, such as `tailscale serve`, is seen as one client unless nginx is set to trust it too.

## Observability

The Python services log, and export traces and metrics over OTLP/HTTP, through [packages/observability](packages/observability/). Locally they send to the OpenTelemetry collector defined in the root [docker-compose.yaml](docker-compose.yaml) with the `dev` profile, configured by [infra/otel-collector/config.yaml](infra/otel-collector/config.yaml), which prints everything to its logs through the `debug` exporter. In production the collector isn't part of this app: each service sends to the VM's shared collector, managed by blacksite-homelab and exporting to Grafana Cloud, at the `OTLP_ENDPOINT` set in the root `.env`. Set `COLLECTOR_EXPORTERS_DEBUG_VERBOSITY=detailed` in the root `.env` to see full spans and metrics.

A request to ops-api is one trace across ops-api, ezcareer-harness and artifact-service: each passes its trace on in the `traceparent` header. An import or job run keeps the `traceparent` of the request that queued it, so the worker continues that trace; a scheduled job run starts its own. Health checks, OAuth callbacks and signed file downloads aren't traced. The harness sets `OTEL_INSTRUMENTATION_A2A_SDK_ENABLED=false`, because the A2A SDK otherwise adds about 100 spans of its own to each run. ops-api's traces and metrics are off by default. To turn its traces on locally, set `OPS_API_OBSERVABILITY__TRACING_ENABLED=true` and `OPS_API_OBSERVABILITY__OTLP_ENDPOINT=http://localhost:4318` in `apps/ops-api/.env`.

Ezbot's settings come from [config.toml](apps/ezbot-harness/config.toml), overridden by `.env` and environment variables prefixed with `EZBOT_`, using `__` for nested keys (e.g. `EZBOT_OBSERVABILITY__OTLP_ENDPOINT`).

The collector binds the standard OTLP ports (4317/4318). If another collector already holds them, change the `COLLECTOR_*_HOST_PORT` values in the root `.env` and point `EZBOT_OBSERVABILITY__OTLP_ENDPOINT` in `apps/ezbot-harness/.env` at the new HTTP port.
