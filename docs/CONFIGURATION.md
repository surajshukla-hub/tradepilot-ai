# Configuration

Settings are in `.env`. Run `docker compose up -d --wait` after a change. Invalid combinations stop the application with an explanation in `docker compose logs init api`.

| Variable | Meaning |
|---|---|
| `COMPOSE_PROJECT_NAME` | Separates installations. Each name has its own database and files |
| `POSTGRES_PASSWORD` | Database password, set at first start. Changing it later does not change the database |
| `TP_APP_MODE` | `demo`, `research` or `live` |
| `TP_SECRET_KEY` | At least 32 random characters. **Keep a copy.** The do-not-contact list is stored under this key, so the application refuses to start with another one |
| `TP_PORT`, `TP_PUBLIC_BASE_URL`, `TP_ALLOWED_HOSTS` | Address of the application |
| `TP_COOKIE_SECURE` | Must be `true` when the address is https |
| `TP_DEMO_PASSWORD` | Password of the demo users; must be empty in other modes |
| `TP_BOOTSTRAP_OWNER_EMAIL`, `TP_BOOTSTRAP_OWNER_PASSWORD` | Create the first owner. Delete the password line after the first sign-in |
| `TP_LIVE_SENDING_ENABLED` | First of two switches for real messages |
| `TP_SECRET_…` | API keys and mailbox secrets. In the application you enter only the variable's name. `TP_SECRET_…_FILE` can point to a mounted file |
| `TP_FETCH_USER_AGENT` | How the page reader introduces itself. Add your contact address |
| `TP_LOG_LEVEL` | `INFO` or `WARNING` |

Rarely needed (defaults): `TP_SESSION_HOURS` 12, `TP_FETCH_TIMEOUT_SECONDS` 10, `TP_FETCH_MAX_BYTES` 2,000,000, `TP_FETCH_HOST_DELAY_SECONDS` 1, `TP_MAX_UPLOAD_BYTES` 10,000,000, `TP_SEARCH_CACHE_TTL_HOURS` 72. Ceilings that no project can exceed: `TP_MAX_LEADS` 200, `TP_MAX_QUERIES` 40, `TP_MAX_PAGES` 150, `TP_MAX_AI_REQUESTS` 300, `TP_MAX_AI_TOKENS` 1,000,000.

`TP_ALLOW_PRIVATE_MAIL_HOSTS` allows mail servers in a private network and non-standard ports. Leave it off unless your mail server is internal.

Daily limits, retention periods and AI prices are in the application under **Settings > Limits and retention**.

## Research mode

1. In a second copy of the folder: `scripts\setup.ps1 -Mode research`.
2. Add your key to `.env`, for example `TP_SECRET_BRAVE=…`, and run `docker compose up -d --wait`.
3. **Settings > Search and AI**: choose the provider, enter `TP_SECRET_BRAVE`, switch it on, **Test the connection**.
4. Add your product categories and complete your organization's profile.

## Live mode

Real messages need **all** of these:

1. An installation set up with `-Mode live`, or a research installation changed to `TP_APP_MODE=live`. Both hold real data, so the database stays usable.
2. `TP_LIVE_SENDING_ENABLED=true` in `.env`.
3. A mailbox with its secret in `.env`, tested under **Settings > Senders and mailboxes**.
4. A sender with a real name, legal name and postal address, confirmed as yours.
5. A privacy notice in the organization's profile.
6. A contact policy, activated with the name of the reviewer and the date.
7. **Switch live sending on** under **Settings > Organization**.
8. For each recipient: documented permission, an approved text, and an authorized campaign.

Before the first campaign, send one message to an address of your own and answer it with STOP.

## Remote access

The port is bound to this computer only. To use TradePilot from elsewhere, prefer a VPN. If you publish it, put an HTTPS reverse proxy in front, set `TP_PUBLIC_BASE_URL`, `TP_ALLOWED_HOSTS` and `TP_COOKIE_SECURE=true`, restrict access in the firewall, keep Docker and the images updated, and store backups elsewhere. This setup has not been tested.

## Backups

`scripts\backup.ps1` or `scripts/backup.sh` writes the database, the files and a checksum list to `backups\<time>`. The worker pauses for a moment. Backups are **not encrypted** and contain confidential data. `.env` is not included: keep `TP_SECRET_KEY` separately. Test a restore in a second copy of the folder from time to time.
