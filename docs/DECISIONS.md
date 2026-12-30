# Decisions

| Decision | Reason | Consequence |
|---|---|---|
| Modular monolith, queue in PostgreSQL | Small team, laptop with limited memory, one thing to back up | One worker by default. More can run at the same time |
| One image serves API, worker and frontend | Fewer services | A frontend change needs a new image |
| Organizations are separate; one workspace per installation | Built for private use, not SaaS | Requests to stop apply to the whole workspace |
| Built-in rules have the same contracts as AI tasks | The demo must work without keys and tests must be repeatable | Rules understand simple English, Hungarian and German pages; an AI provider does better |
| AI cannot decide a stop request alone | A wrong guess either way does harm | Fixed phrases suppress. Anything else that sounds like it waits for a person |
| Approval is a hash of the live payload | Changes to a sender or statement must count, not only text edits | Editing a sender voids approvals |
| `uncertain` as a message state | SMTP and a database cannot commit together | Someone must sometimes check the sent folder |
| Do-not-contact entries are keyed hashes | They must survive erasure of the address | `TP_SECRET_KEY` must be kept; the start-up check enforces it |
| Search results are deleted after a run by default | The provider's general terms allow only transient storage | Second runs cost searches again unless the plan has storage rights |
| Only strong identifiers match companies | Wrong merges destroy evidence | More suggestions to review. Merges can be undone |
| Unknown earns no points; coverage is shown separately | Thin evidence must not look like a good fit | New leads start with modest scores |
| Money as decimal text in the API | Browsers round floating-point numbers | Clients must not convert it |
| Parsing in a separate process | Uploads are untrusted | About half a second more per file |
| Requests to stop by reply, no web page | A local installation is not reachable from outside | The mailbox must be read regularly |

## Notes

- **Campaign items and outbox** are one table (`campaign_items`), and leads are companies linked to projects and opportunities.
- **Company contacts** store the publication context and source, but no names of people.
- **HS codes** are only entered by people. The application suggests none.
- **Default scoring** weights: 30, 20, 20, 15, 15.
