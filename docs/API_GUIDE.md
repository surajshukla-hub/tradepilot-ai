# API guide

Base address `http://localhost:8080/api/v1`. The full schema is in [openapi.json](openapi.json), at `/api/openapi.json`, and in demo mode as pages at `/api/docs`.

## Calling it

```bash
curl -c jar -H 'Content-Type: application/json' -d '{"email":"owner@demo.example.invalid","password":"…"}' http://localhost:8080/api/v1/auth/login
# The answer contains csrf_token and organizations[].id
curl -b jar -H 'X-Organization-ID: <id>' 'http://localhost:8080/api/v1/companies?country=HU&sort=name&size=50'
curl -b jar -H 'X-Organization-ID: <id>' -H 'X-CSRF-Token: <token>' -H 'Content-Type: application/json' -d '{"title":"Call back"}' http://localhost:8080/api/v1/tasks
```

- **Lists** return `items`, `total`, `page`, `size` (at most 200). Sort with `sort=name` or `sort=-name`. Order is stable.
- **Edits** of projects, companies, products, opportunities and the organization need the current `version`, drafts the current `revision`. Otherwise: `409 stale_version`.
- **Long work** returns `202` and a job or record to poll.
- **Decimals** are strings, for example `"1.44"`. Unknown is `null`.
- Unknown fields in a request are refused.

## Errors

```json
{"error": {"code": "invalid_transition", "message": "Cannot move from 'discovered' to 'won'", "fields": null, "details": {"allowed": ["…"]}, "retryable": false, "correlation_id": "4f1c…"}}
```

| Status | Meaning |
|---|---|
| 401 | Not signed in |
| 403 | Not permitted, or `csrf` |
| 404 | Missing, or belongs to another organization |
| 409 | Conflict with the current state: `stale_version`, `invalid_transition`, `policy_blocked`, `budget_exceeded`, `provider_not_configured`, … |
| 413, 422 | Too large, invalid input (`fields` names it) |
| 429 | Too many failed sign-ins |
| 5xx | Server or provider problem. The log entry has the same `correlation_id` |

## Main areas

| Area | Paths |
|---|---|
| Access | `/auth/*`, `/users` |
| Organization | `/organizations`, `/organization`, `/approved-claims`, `/identities`, `/mailboxes`, `/integrations/{search,llm}`, `/scoring-policies` |
| Governance | `/contact-policies`, `/eligibility`, `/suppressions`, `/privacy-requests`, `/sending`, `/audit` |
| Research | `/projects`, `/plans`, `/runs`, `/companies`, `/duplicates`, `/claims`, `/sources`, `/market-statistics` |
| Products | `/categories`, `/products`, `/offers`, `/documents`, `/extraction-rows`, `/imports` |
| CRM | `/opportunities`, `/tasks`, `/notes`, `/notifications`, `/saved-views` |
| Outreach | `/drafts`, `/campaigns`, `/messages`, `/threads`, `/inbox/sync`, `/inbound` |
| Sourcing | `/requirements`, `/rfqs`, `/quotes`, `/exchange-rates`, `/scenarios`, `/economics/*` |
| Insight | `/overview`, `/analytics`, `/search`, `/ask`, `/exports` |
| Operation | `/jobs`, `/schedules`, `/automation`; outside `/api/v1`: `/health/live`, `/health/ready` |
| Demo only | `/demo/sent`, `/demo/inbound` |

There is no endpoint that sends a free message, fetches an address of your choice for the caller, or runs a query.
