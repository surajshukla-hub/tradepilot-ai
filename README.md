# TradePilot AI

[![ci](https://github.com/surajshukla-hub/tradepilot-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/surajshukla-hub/tradepilot-ai/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB)
![FastAPI](https://img.shields.io/badge/FastAPI-009688)
![React 19](https://img.shields.io/badge/React_19-TypeScript-3178C6)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1)

A private, self-hosted workbench for B2B trade: it researches companies, keeps the source of every fact, matches buyers and suppliers, prepares reviewed correspondence, manages RFQs and quotes, and calculates landed costs.

It is built around two rules: **every fact has a source, and every consequential step has a person.** It starts in **demo mode**: synthetic companies, no API keys, no network calls and no real email.

![Companies found by a research run, with scores](docs/screenshots/project-companies.png)

| Overview | Facts with their sources |
|---|---|
| ![Overview](docs/screenshots/overview.png) | ![Company evidence](docs/screenshots/company-evidence.png) |

## Highlights

- **Evidence model:** claims carry a state, confidence, source and history. Scoring is deterministic and separates poor fit from missing knowledge.
- **Hardened web access:** SSRF protection with pinned connections, uploads parsed in an isolated process, and tests against hostile pages.
- **Reliable side effects:** a PostgreSQL job queue with leases, a transactional outbox, and an explicit "uncertain" state instead of a false exactly-once promise.
- **Access control:** organization scoping and roles, with tests that sweep every route.
- **Privacy by design:** a do-not-contact list that survives erasure, plus retention, access and erasure tools.
- **Exact money:** a decimal landed-cost engine that refuses to treat unknown as zero.
- **Optional language models:** typed tasks with schema and citation checks. Built-in rules do the same job without any provider.

How it fits together: [architecture](docs/ARCHITECTURE.md).

## Start on Windows 11

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) with WSL2, running, and about 5 GB of free disk space. The first build downloads its base images and packages.

Open PowerShell in this folder and run:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

The script creates `.env` with random secrets, builds and starts the containers, loads the synthetic data, and prints the address (http://localhost:8080) and password. Sign in as `owner@demo.example.invalid`. The users `researcher@`, `reviewer@` and `viewer@demo.example.invalid` have the same password and fewer rights.

On Linux, macOS or in a WSL shell: `scripts/setup.sh`

Then follow the [demo walkthrough](docs/DEMO_WALKTHROUGH.md).

## Daily commands

Run these in this folder.

| Task | Command |
|---|---|
| Stop, keep the data | `docker compose stop` |
| Start again | `docker compose up -d --wait` |
| State and memory | `docker compose ps`, `docker stats --no-stream` |
| Logs | `docker compose logs -f api worker` |
| Back up | `powershell -ExecutionPolicy Bypass -File scripts\backup.ps1` or `scripts/backup.sh` |
| Restore (**replaces all data**) | `scripts\restore.ps1 -Folder backups\<time> -Yes` or `scripts/restore.sh backups/<time> --yes` |
| Reset a forgotten password | `docker compose exec api python -m app.cli set-password --email you@example.com` |
| Update after changing the code | `docker compose up -d --build --wait` |
| Remove the containers, keep the data | `docker compose down` |
| **Delete everything, permanently** | `docker compose down --volumes` |

When the computer sleeps, work stops. It continues when the computer wakes. Messages that became overdue are never sent on their own: their campaign pauses until you resume it.

## Real data

Do not turn a demo into a real installation. Unpack a **second copy** of this folder and run `scripts\setup.ps1 -Mode research` there. It gets its own database. The application refuses to open a demo database in another mode.

| Mode | Research | Messages |
|---|---|---|
| `demo` | Synthetic | Simulated in the database |
| `research` | Real, with your keys or website addresses | Impossible: switched off on the server |
| `live` | Real | Possible after every step in [CONFIGURATION](docs/CONFIGURATION.md#live-mode) |

Before live use, read [SECURITY_AND_PRIVACY](docs/SECURITY_AND_PRIVACY.md) and [KNOWN_LIMITATIONS](docs/KNOWN_LIMITATIONS.md), and have your contact policy reviewed for each country.

## If something goes wrong

| Symptom | What to do |
|---|---|
| "Docker Desktop is not running" | Start it, wait for "Engine running", run the script again |
| Port 8080 is in use | Change `TP_PORT` and `TP_PUBLIC_BASE_URL` in `.env`, then `docker compose up -d` |
| The build stops or is very slow | Give WSL at least 3 GB in `%UserProfile%\.wslconfig`, run `wsl --shutdown`, start Docker again |
| Containers do not become healthy | `docker compose logs init api`: configuration errors are explained there |
| "TP_SECRET_KEY differs…" | Put the original key back into `.env`. Without it the do-not-contact list cannot be read |
| "The background worker is not running" | `docker compose up -d worker`, then `docker compose logs worker` |

## Development

```bash
# Backend: Python 3.12 and a local PostgreSQL 16 role that may create databases
cd backend && python -m venv .venv && . .venv/bin/activate && pip install --require-hashes -r requirements-dev.lock
export TP_TEST_ADMIN_URL=postgresql://tradepilot:tradepilot@localhost:5432/postgres
python -m pytest            # every test gets its own temporary database
ruff check . && mypy app
# Frontend: Node 22
cd ../frontend && npm ci && npm run build && npm test
# Browser tests against a temporary full stack
npx playwright install chromium && ../scripts/e2e.sh
```

## Documentation

[Walkthrough](docs/DEMO_WALKTHROUGH.md) · [User guide](docs/USER_GUIDE.md) · [Configuration](docs/CONFIGURATION.md) · [Integrations](docs/INTEGRATIONS.md) · [Security and privacy](docs/SECURITY_AND_PRIVACY.md) · [Architecture](docs/ARCHITECTURE.md) · [Data model](docs/DATA_MODEL.md) · [API](docs/API_GUIDE.md) · [Test report](docs/TEST_REPORT.md) · [Known limitations](docs/KNOWN_LIMITATIONS.md) · [Decisions](docs/DECISIONS.md) · [Third-party components](docs/THIRD_PARTY.md)

## Licence

Copyright © 2026 Suraj Shukla. All rights reserved. The source is published for reading and evaluation.
