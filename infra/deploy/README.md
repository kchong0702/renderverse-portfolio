# Deployment

This repository builds the images and the renderverse site, and it never deploys them. The backend runs from Docker images on one homelab VM, `blacksite`, and renderverse is a static site on Cloudflare Pages. Deploys run from the blacksite-homelab repository: its `deploy-app.yml` workflow, started by hand, runs Ansible's `compose_app` role, which copies this repository's compose files to the VM at a commit, writes the `.env` files, sets the image variables below, pulls the images and starts them. It also pulls the renderverse artifact by digest and uploads it to Pages with wrangler.

## Image builds

Each app has its own workflow. On a push to `main` that changes the app, it builds the app's image and pushes it to private GHCR as `ghcr.io/<owner>/<image>:<full commit sha>` and `:main`. Each workflow can also be run by hand from **Actions**; a run on another branch pushes only the SHA tag.

| Workflow                     | Images                   | Dockerfile and targets                                   | Rebuilds when these change                                                                                                                                                 |
| ---------------------------- | ------------------------ | -------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `build-ops-web.yml`          | `ops-web`                | `apps/ops-web/Dockerfile`, `ops-web`                     | `apps/ops-web/`, `packages/document-renderer/`, `package.json`, `pnpm-lock.yaml`, `pnpm-workspace.yaml`                                                                    |
| `build-ops-api.yml`          | `ops-api`                | `apps/ops-api/Dockerfile`, `ops-api`                     | `apps/ops-api/`, `packages/document-schema/`, `pyproject.toml`, `uv.lock`                                                                                                  |
| `build-ezcareer-harness.yml` | `ezcareer-harness`       | `apps/ezcareer-harness/Dockerfile`, `ezcareer-harness`   | `apps/ezcareer-harness/`, `packages/document-schema/`, `pyproject.toml`, `uv.lock`                                                                                         |
| `build-artifact-service.yml` | `artifact-service`       | `apps/artifact-service/Dockerfile`, `artifact-service`   | `apps/artifact-service/`, `packages/document-schema/`, `packages/document-renderer/`, `pyproject.toml`, `uv.lock`, `package.json`, `pnpm-lock.yaml`, `pnpm-workspace.yaml` |
| `build-ezbot.yml`            | `ezbot` and `ezbot-laya` | `apps/ezbot-harness/Dockerfile`, `ezbot` and `laya`      | `apps/ezbot-harness/`, `pyproject.toml`, `uv.lock`                                                                                                                         |
| `build-renderverse.yml`      | `renderverse-spa`        | none: `nx run renderverse:build`, then `oras push dist/` | `apps/renderverse/`, `package.json`, `pnpm-lock.yaml`, `pnpm-workspace.yaml`, `nx.json`                                                                                    |

Every workflow also runs when its own file changes, and the image workflows when [`reusable-build-image.yml`](../../.github/workflows/reusable-build-image.yml) they call changes. ops-worker runs the ops-api image, so it has no image of its own.

## The renderverse artifact

`build-renderverse.yml` builds the site with `pnpm exec nx run renderverse:build` and pushes `apps/renderverse/dist` with `oras` to `ghcr.io/<owner>/renderverse-spa`, tagged `<commit sha>` and `main`, with the artifact type `application/vnd.renderverse.spa.v1`. `oras pull` gives back the `dist` folder. Vite bakes its settings into the build, so the workflow reads them from these repository settings. When the site starts it fetches `/config.json`, and any of `ezbotApiUrl`, `isChatbotEnabled`, `portfolioBucketUrl` and `portfolioUserId` set there wins over the baked value. blacksite-homelab copies its `kamal/renderverse/renderverse/config.json` into the site before each Pages deploy, so production's values come from there and these settings are only the fallback:

| Name                        | Kind     |
| --------------------------- | -------- |
| `VITE_EZBOT_API_URL`        | Variable |
| `VITE_CHATBOT_ENABLED`      | Variable |
| `VITE_SECRET_ROOM_PASSWORD` | Secret   |
| `VITE_PORTFOLIO_BUCKET_URL` | Variable |
| `VITE_PORTFOLIO_USER_ID`    | Variable |

The password is a secret only to keep it out of the logs: the built site contains it.

## Compose image variables

A commit has images only for the apps it changed, so each deployed service reads its image from its own variable and blacksite-homelab can run each image at its own commit:

| Service                    | Variable                 | Default                |
| -------------------------- | ------------------------ | ---------------------- |
| `ops-web`                  | `OPS_WEB_IMAGE`          | `ops-web:dev`          |
| `ops-api` and `ops-worker` | `OPS_API_IMAGE`          | `ops-api:dev`          |
| `ezcareer-harness`         | `EZCAREER_HARNESS_IMAGE` | `ezcareer-harness:dev` |
| `artifact-service`         | `ARTIFACT_SERVICE_IMAGE` | `artifact-service:dev` |
| `ezbot`                    | `EZBOT_IMAGE`            | `ezbot:dev`            |
| `laya`                     | `EZBOT_LAYA_IMAGE`       | `ezbot-laya:dev`       |

The VM sets each one to a full reference such as `ghcr.io/<owner>/ops-api:<commit sha>`. The defaults are the tags that `docker compose build` gives local builds, so local runs need none of them.

## Profiles

The services the VM runs have no profile: ops-web, ops-api, ops-worker, ezcareer-harness, artifact-service, ezbot and laya. Postgres, the OpenTelemetry collector and the renderverse nginx image have the `dev` profile, because production uses Supabase, Pages and the VM's own collector instead.

- On the VM: `docker compose up -d`.
- Locally: `docker compose --profile dev up`, which `pnpm run start` runs.

Compose loads [`docker-compose.override.yaml`](../../docker-compose.override.yaml) on its own when it sits next to `docker-compose.yaml`. It points ops-api, ops-worker and ezcareer-harness at the local Postgres and makes them wait until it is healthy. The deploy must not copy it to the VM: its database URLs would replace the Supabase ones in the apps' `.env` files.

## Settings on the VM

Each service reads its settings from its app's `.env` file, such as `apps/ops-api/.env`. blacksite-homelab writes these files on every deploy, including the database URLs of ops-api and ezcareer-harness.

The VM runs one OpenTelemetry collector for every app, which blacksite-homelab manages and which exports to Grafana Cloud. The services that send OTLP take their endpoint from `OTLP_ENDPOINT` in the root `.env`, which blacksite-homelab sets to `http://host.docker.internal:4318`. Locally it is unset, so they send to the `otel-collector` service.

## Migrations must work with the previous commit

The deploy runs each service's migrations before it starts the new images. If a migration, the start or a health check fails, it starts the images of the commit that ran before, but it never migrates down. So every migration must keep the previous commit working:

- Add first. A new column is nullable or has a default, and a new table is unused by old code.
- Remove later. Drop or rename a column only after a deployed commit stopped using it.

## One-time setup

- After the first build, check that each `ghcr.io/<owner>/*` package is private.
- Add the renderverse settings above under **Settings**, then **Secrets and variables**, then **Actions**.
