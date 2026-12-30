# Security and privacy

This describes technical controls. It is not a certificate of compliance with the GDPR, the ePrivacy rules or any other law, and no outside party has audited the application.

## Threats and controls

| Threat | Control | Test (in `backend/tests`) |
|---|---|---|
| Access without rights, other organizations' IDs | Every route checks membership and permission; records are looked up by ID **and** organization; a foreign record looks missing | `test_access.py`: all routes without a session, all changing routes as a viewer, cross-organization access |
| Queued work after rights are lost | The worker checks the requester again before each job | `test_queued_job_loses_authority_with_its_requester` |
| Stolen session, cross-site requests | Argon2id passwords, random session tokens stored as hashes, HttpOnly and SameSite=Strict cookie, CSRF token and origin check, login limit, revocation | `test_access.py` |
| Requests into internal networks (SSRF) | Web ports only; every address of a host must be public; the connection goes to the checked address; each redirect is checked; IPv6, mapped and numeric spellings | `test_providers.py`: 27 destinations, DNS rebinding, redirects |
| Oversized or hostile pages and files | Limits on size, time and decompression; files are parsed in a separate process with memory and CPU limits; macros refused; formulas never executed | `test_scan_and_damaged_…`, `test_macro_and_zip_bomb_…`, `test_fetcher_happy_path_and_limits` |
| Instructions hidden in pages, files or mail (prompt injection) | AI tasks have no tools, database access or credentials. Output must fit a schema and cite only supplied evidence. Permission, approval, scoring and sending do not depend on AI output. Email addresses are removed from AI input | `test_malicious_page_changes_nothing`, `test_model_output_is_checked_…` |
| Script injection | Pages and mail become plain text; React escapes output; a strict content security policy | Browser tests fail on any script error or outside request |
| Spreadsheet formulas in exports | Risky cells are written as text | `test_spreadsheet_cells_…`, `test_exports_are_safe_…` |
| Unwanted or repeated messages | See below | `test_outreach.py`, `test_live_mode.py` |
| Runaway cost | Limits are reserved in the database before each request | `test_budget_is_not_overrun_…` |
| Leaked secrets | Secrets only in server variables; settings store names; logs are redacted | `test_logs_are_redacted`, `test_secret_references_…`, `scripts/check_package.py` |
| Demo approvals used for real recipients | The database is marked demo or real and refuses the other mode; demo policies cannot approve real messages | `test_demo_database_cannot_…` |

Containers run without root rights, Linux capabilities or a writable program folder. Only the web port is published, and only on this computer.

No control makes prompt injection impossible. The design limits what a successful attack could do: at worst, a wrong but sourced-looking text that a person still has to approve.

## Contact rules

The application enforces decisions; it does not make them.

- No contact is eligible by default. A public address, a role mailbox or a high score is not permission.
- Permission is recorded per address, purpose and sender, with basis, evidence, reviewer and expiry date. The latest decision counts.
- The contact policy must be active, within its review date, and cover the country, purpose and kind of address. If any of this is unknown, the message is blocked.
- Requests to stop and complaints apply to all organizations of the installation and cannot be lifted. Unclear requests block until someone decides.
- Answers, bounces and earlier messages block further ones.
- The approval is a hash of the exact text, sender, recipient and statements. Any difference blocks.
- Between two workers or after a crash, a message is sent at most once. If acceptance is unclear, it is marked uncertain and never repeated automatically. Nobody can promise exactly-once delivery by email.

Starting points for the review you need: GDPR articles 5, 6, 13, 14, 17 and 21, [ePrivacy Directive article 13](https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX%3A32002L0058), [Hungarian Act XLVIII of 2008, section 6](https://njt.jog.gov.hu/jogszabaly/2008-48-00-00.0), and the rules of each recipient's country and of your mail provider.

## Personal data

| Data | Where | Kept |
|---|---|---|
| Published business addresses | Contact channels, with their source | Until erased. Those of rejected leads that nobody used: 180 days (can be changed) |
| Correspondence | Drafts, messages, inbox | Text of received mail: 365 days (can be changed) |
| Unrelated mail | Not imported; only a technical record without sender, subject or text | |
| Users | Name, email, sign-in times, activity log | Until you remove them |

Retention runs only when you start it or schedule it under **Jobs and automation**. The defaults are technical examples and not legal advice.

**Erasure** removes the address from contacts, drafts, approvals, messages, evidence, search index, notes, imports, activity log and exports, and deletes source files that contain it. A keyed code stays on the do-not-contact list, so the address remains blocked. Names of people inside free text are not found automatically. Backups keep the data until you delete them. A closed access request still names its subject.

## Your responsibilities

- Legal review of purposes, contact policy, privacy notice and retention before live use.
- Contracts with search, AI and mail providers, and a decision about data you send to them.
- Disk encryption on the computer and for backups; a safe copy of `TP_SECRET_KEY`.
- Someone who reads the mailbox and handles requests in time.
- Updates of Docker, base images and packages.

To change a secret, edit `.env` and restart. Change passwords in the application. `TP_SECRET_KEY` cannot be rotated in this version.
