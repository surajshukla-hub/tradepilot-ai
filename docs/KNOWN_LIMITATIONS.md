# Known limitations

## Not verified

- **No real provider account was used**: Brave, Anthropic, OpenAI, and any real mail server. Start with one small test each.
- **The official base images** (`postgres:16-alpine`, `python:3.12-slim-bookworm`, `node:22-bookworm-slim`) could not be downloaded in the development environment. The Dockerfile and Compose file were built and run with substitutes made from Ubuntu 24.04.
- **The PowerShell scripts were not run.** No PowerShell was available. The Bash versions, which use the same Docker commands, were tested.
- **Windows 11 and Docker Desktop** were not available. The memory figures come from Linux.
- **Image size, build time and disk use** with the official images were not measured.
- Remote access behind a reverse proxy was not tested.

## Not included

- OAuth sign-in and token renewal for Gmail and Microsoft 365. In practice this rules out mailboxes that accept only OAuth, unless you run your own token process.
- OCR for scans; DOCX files; pages that need JavaScript.
- Downloading PDF catalogues found on the web. They must be uploaded.
- Live exchange rates, tariffs and official trade statistics. Enter them with their source.
- Translation without an AI provider. Templates exist in English, Hungarian and German.
- An unsubscribe web page. Stop requests work by reply.
- Email notices to yourself. Notifications appear in the application.
- Rotation of `TP_SECRET_KEY`; encryption of backups; two-factor sign-in.
- S3 file storage. Files are in a Docker volume.

## Known weaknesses

- **The built-in rules** recognise typical phrases. They miss facts, sometimes take a passing mention for a business activity, and know only some countries and cities by name. Review before relying on them.
- **One company per page**: directories and lists of members are not split into companies.
- **Knowledge answers** without an AI provider quote matching sentences. They do not combine them.
- **Erasure** finds the email address, not a person's name in free text.
- **Sign-in limits** behind Docker see one network address for all users.
- **Large lists**: choice lists in forms show the first 200 companies.
- Undoing a merge returns records that existed at the time of the merge. Records added since stay with the remaining company.
- The scheduler, the emergency stop and the pause of all schedules apply to the whole installation.

## Before live use

1. Run the walkthrough on your own computer and test backup and restore.
2. Test each provider with the smallest limits.
3. Send a message to yourself, answer it with STOP, and check that the address is blocked.
4. Have the contact policy, privacy notice and retention periods reviewed for each country.
