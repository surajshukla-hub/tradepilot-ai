# Integrations

Checked against the providers' documentation on 21 December 2026. **No integration has been used with a real account.** They were tested against stub servers and recorded response shapes.

| Integration | State | Test level |
|---|---|---|
| Synthetic search, web pages, rules, mailbox | Demo mode | Full journey, API and browser |
| Brave Search API | Implemented | Mock HTTP: request, results, 401/402/403/422/429/5xx, timeout, damaged answers |
| Reading public web pages | Implemented | Local server: redirects, sizes, robots.txt, compression, blocked networks |
| Anthropic Messages API | Implemented | Mock HTTP through the official SDK |
| OpenAI Responses API | Implemented | Mock HTTP through the official SDK |
| SMTP sending, IMAP reading | Implemented | Local servers with verified TLS |
| Gmail API, Microsoft Graph, OAuth sign-in, OCR, exchange-rate or customs data services | **Not implemented** | |

TradePilot does not have its own index of the web. A search provider finds pages; TradePilot builds the company records and evidence from them.

## Brave Search

Activate a plan and create a key in the [Brave API dashboard](https://api-dashboard.search.brave.com/documentation/guides/authentication). Put it in `.env` as `TP_SECRET_BRAVE`.

**Storage.** Brave's [terms](https://api-dashboard.search.brave.com/documentation/resources/terms-of-service) allow only transient storage of search results unless the plan includes storage rights. TradePilot therefore deletes results at the end of each run. It keeps pages that it read itself, its own facts about them, and counts of what it left out. If your plan includes storage rights, tick the box under **Settings > Search and AI**; results are then cached for 72 hours. Read the current terms, also about using results with AI, before you subscribe.

## AI providers

Optional. Without one, built-in rules do every task except translation.

1. Put the key in `.env` as `TP_SECRET_ANTHROPIC` or `TP_SECRET_OPENAI`.
2. Choose the provider, copy the current model name from its documentation, and test the connection.
3. Allow external processing for the organization. Until then nothing is sent.

Both adapters ask for output in a fixed JSON schema ([Anthropic](https://platform.claude.com/docs/en/build-with-claude/structured-outputs/raw-json-schema), [OpenAI](https://developers.openai.com/api/docs/guides/structured-outputs)) and check it again afterwards. OpenAI requests set `store: false`. If a provider fails, refuses or gives unusable output twice, the built-in rules are used and the result says so. A chat subscription does not include API access.

Costs are estimated from prices you enter. Without a price the cost is shown as unknown.

## Mailbox

| Setting | Gmail / Google Workspace | Microsoft 365 |
|---|---|---|
| SMTP | `smtp.gmail.com`, 587 STARTTLS or 465 TLS | See Microsoft's documentation |
| IMAP | `imap.gmail.com`, 993 TLS | See Microsoft's documentation |
| Sign-in | [Google documents OAuth 2.0](https://developers.google.com/workspace/gmail/imap/imap-smtp) | [OAuth 2.0](https://learn.microsoft.com/en-us/exchange/client-developer/legacy-protocols/how-to-authenticate-an-imap-pop-smtp-application-by-using-oauth) |

Supported sign-ins are a password (or app password, where your provider offers one) and XOAUTH2 with an access token. TradePilot does **not** obtain or renew tokens. Google states that such sessions last about as long as the token, usually one hour, so in practice XOAUTH2 needs a separate process that keeps the secret file up to date. A business mailbox at a provider that accepts a password over TLS is the simplest choice.

- TLS certificates are always verified. There is no option to switch that off.
- Folders are opened read-only. Nothing is moved, deleted or marked as read.
- Use a separate business mailbox or folder. Name the sent folder, so that uncertain messages can be checked.
- Answers with STOP must reach a mailbox that TradePilot reads. Add a schedule for **Check the mailbox**, for example every hour.
- There is no unsubscribe web page. Messages carry a sentence and a mail header that ask for a STOP reply.

## Writing another adapter

Implement the protocol in `backend/app/providers/search/base.py`, `llm/base.py` or `email/base.py`, register it in `services/integrations.py`, `services/ai.py` or `services/mailboxes.py`, and add tests like those in `backend/tests/test_providers.py`.
