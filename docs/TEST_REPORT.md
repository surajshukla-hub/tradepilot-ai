# Test report

Version 1.0.0. Final runs on 21 December 2026, 12:22 to 12:34 UTC. No independent party has tested the application.

## Summary

| Check | Result | Time (UTC) |
|---|---|---|
| Backend tests (`python -m pytest`) | 195 passed, 0 failed, 0 skipped, in 4 min 2 s | 12:22 |
| Frontend unit tests (`npm test`) | 5 passed | 12:27 |
| Browser tests, local processes (`scripts/e2e.sh`) | 14 passed | 12:27 |
| Browser tests against the containers built from the archive | 14 passed | 12:29 |
| `ruff`, `mypy`, `tsc` | No findings (`mypy` without strict optional checks) | 12:22 to 12:29 |
| Migrations: empty database, down and up again, comparison with the models | Passed | 12:22 |
| `pip-audit`, `npm audit` | No known vulnerabilities on that day | 12:27 |
| Secret and private-file scan (`scripts/check_package.py`) | Nothing found | Before packaging |

## What was not tested

| Item | Why |
|---|---|
| Brave, Anthropic, OpenAI, Gmail, Microsoft 365 or any other real service | No credentials were available or allowed. **Passing stub tests do not prove that the live integrations work** |
| Official Docker base images | The registry was blocked in the test environment (HTTP 403) |
| Windows 11, Docker Desktop, PowerShell scripts | Not available |
| The GitHub workflow | Never run |
| Real image size, build and download time | Follows from the above |
| Remote access through a reverse proxy, screen readers, browsers other than Chromium | Not done |
| Penetration test, legal review | Not done |

## Environment

Ubuntu 24.04, 2 virtual CPUs, about 8 GB RAM. Python 3.12.3, PostgreSQL 16.15, Node 22.23.5, Docker 29.10.1, Compose 5.8.1, Chromium through Playwright 1.66.1. Exact package versions are in `backend/requirements.lock` and `frontend/package-lock.json`.

The containers used the real `Dockerfile` and `docker-compose.yml`, with base images made from Ubuntu 24.04 with the same major versions of Python, Node and PostgreSQL. An override file added the test environment's network proxy for the build.

## How to read the levels

- **Demo**: tested from end to end with synthetic data, a real PostgreSQL database and the simulated mailbox.
- **Stub**: the real adapter ran against a local server or recorded response shapes.
- **Manual**: carried out by hand as described.

## Acceptance scenarios

Tests are in `backend/tests/`. `e2e` means `frontend/tests/e2e/app.spec.ts`.

| ID | Result | Level | Evidence |
|---|---|---|---|
| A01 Clean demo start | Passed, with substitute base images | Demo, manual | Setup script from the extracted archive; `e2e: demo mode is unmistakable`; every browser test fails on requests to other hosts |
| A02 Unauthorized access | Passed | Demo | `test_access.py`: all routes without a session, all changing routes as a viewer, `test_other_organization_is_invisible`, `test_queued_job_loses_authority_with_its_requester` |
| A03 Buyer-first research | Passed | Demo; stub for Brave | `test_run_is_bounded_and_evidence_backed`, `test_live_research_through_stubbed_brave`, e2e |
| A04 Supplier-first project | Passed | Demo | `test_full_journey`, e2e `catalogue upload…` |
| A05 Quota and partial failure | Passed | Demo, stub | `test_quota_gives_partial_run_that_can_be_retried`, `test_transient_errors_retry_…`, `test_brave_errors` |
| A06 Duplicates | Passed | Demo | `test_duplicates_related_companies_merge_and_undo`, e2e |
| A07 Inaccessible or conflicting source | Passed | Demo | `test_conflicting_sources_are_disputed_…`, `test_run_is_bounded_…` |
| A08 PDF and XLSX upload | Passed. Scans are recognised but not read | Demo | `test_spreadsheet_catalogue_review`, `test_scan_and_damaged_…`, `test_macro_and_zip_bomb_…`, e2e |
| A09 Unsafe destinations and hostile sources | Passed | Demo, stub | `test_forbidden_destinations` (23), `test_names_that_resolve_…` (4), `test_dns_rebinding_…`, `test_malicious_page_changes_nothing` |
| A10 Scoring | Passed | Demo | `test_known_score_is_deterministic_…`, `test_hard_rules_…`, `test_scoring_versions_and_override` |
| A11 Grounded draft | Passed | Demo | `test_fabricated_claims_block_approval`, `test_unsupported_statements_are_flagged`, `test_model_output_is_checked_…` |
| A12 Ineligible or suppressed recipient | Passed | Demo | `test_high_fit_does_not_make_a_contact_eligible`, `test_suppressed_recipient_…`, `test_job_api_cannot_bypass_the_campaign` |
| A13 Change after approval | Passed | Demo | `test_any_change_voids_approval`, `test_identity_change_voids_approval`, e2e |
| A14 One simulated message | Passed | Demo | `test_one_message_with_correct_headers`, e2e |
| A15 Concurrency and crash | Passed | Demo | `test_concurrent_workers_send_once`, `test_ambiguous_acceptance_is_never_retried`, `test_worker_crash_during_send_becomes_uncertain` |
| A16 Stop and cancel | Passed | Demo | `test_emergency_stop_and_resume`, `test_cancel_and_overdue`, e2e |
| A17 Matched reply | Passed | Demo, stub for IMAP | `test_reply_stops_followup_and_never_negotiates`, `test_imap_sync_…`, e2e |
| A18 Opt-out and bounce | Passed | Demo | `test_suppression_survives_relaunch_reimport_and_resync`, `test_opt_out_covers_every_organization_…`, `test_out_of_office_and_soft_bounce` |
| A19 Unknown thread, unclear stop | Passed | Demo | `test_ambiguous_stop_pauses_for_review`, `test_unknown_sender_and_subject_match_…` |
| A20 Missing or failing provider | Passed | Demo, stub | `test_health_and_unconfigured_providers`, `test_failing_ai_falls_back_…`, `test_transient_failure_retries_and_auth_failure_pauses` |
| A21 RFQ and quotes | Passed | Demo | `test_quote_comparison_is_careful`, `test_rfq_draft_discloses_only_released_fields`, e2e |
| A22 Cost fixture | Passed: 1,500 EUR cash outlay, 1,250 EUR cost, 12.50 EUR per unit, 37.5% margin, 60% markup | Demo | `test_reference_fixture_is_exact`, `test_missing_inputs_never_become_zero`, e2e |
| A23 Search and answers | Passed | Demo | `test_answers_cite_or_abstain`, e2e |
| A24 Pipeline and tasks | Passed | Demo, manual | `test_pipeline_rules`, e2e; same record counts after killing and recreating the containers |
| A25 Export | Passed | Demo | `test_exports_are_safe_filtered_and_restricted`, `test_spreadsheet_cells_are_neutralized` |
| A26 Budgets, recovery, cancel | Passed | Demo | `test_budget_is_not_overrun_by_parallel_reservations`, `test_interrupted_run_resumes_…`, `test_pause_resume_cancel` |
| A27 Privacy request | Passed. Names in free text are not found automatically | Demo | `test_erasure_removes_the_address_everywhere_…`, `test_retention_job` |
| A28 Frontend | Passed in Chromium | Demo | All e2e tests; 34 screens at 1280 and 820 pixels, automated WCAG A/AA checks, no script errors |
| A29 Backup, restore, restart | Passed with Bash after a repair (below). **PowerShell untested** | Manual | Restored into the same and a fresh installation; refusals for a damaged backup, a missing confirmation and a wrong key |
| A30 Packaging | Passed, with substitute base images | Manual | Installed from the extracted archive; lock files with hashes; `check_package.py` |
| A31 Analytics | Passed | Demo | `test_metrics_match_events` |
| A32 Configuration safety | Passed | Demo, stub | `test_live_sending_needs_every_switch_and_sends_once`, `test_live_switch_needs_server_configuration`, `test_demo_database_cannot_…`, `test_unsafe_configuration_fails_at_startup` |
| A33 New industry | Passed | Demo | `test_a_new_industry_needs_no_code` |
| A34 Footprint | Measured on Linux only | Manual | Below |

`test_live_sending_needs_every_switch_and_sends_once` runs live mode against a local mail server. No message left the test computer.

## Container checks

- Setup from the extracted archive took 20 s with cached layers and 56 s without them in an earlier run. Neither includes downloads.
- After killing the API and worker and recreating all containers, the counts were the same: 13 companies, 66 claims, 1 sent message, 2 blocked addresses, 3 documents, 51 log entries.
- Processes run as user 10001 without capabilities, with a read-only program folder.
- The logs of a complete browser run contained no address and no password (earlier run).

## Memory and speed

| Container | After the browser tests and a restart | After loading 600 companies (earlier run) |
|---|---|---|
| API | 118 MiB | 128 MiB |
| Worker | 75 MiB | 71 MiB |
| Database | 25 MiB | 54 MiB |

Docker Desktop and WSL need memory of their own, which was not measured.

Response times with 600 added synthetic companies and 4,800 claims, one user, in milliseconds (`scripts/measure.py`):

| Screen | Median | Slowest |
|---|---|---|
| Overview | 59 | 94 |
| Companies / filtered | 12 / 13 | 17 / 19 |
| One company | 39 | 76 |
| Companies of a project | 75 | 85 |
| Opportunities, 25 / 200 | 41 / 141 | 49 / 155 |
| Analytics | 43 | 50 |
| Search | 12 | 16 |
| Possible duplicates | 47 | 53 |

These numbers do not predict performance on another computer or with many users.

## Defects found by testing and repaired

- **Restore into an existing installation failed at the files** and left the file folder empty. Found in the final rehearsal. The archive is now checked before old files are deleted, and the worker starts last. There is no automated test for the backup and restore scripts.
- Duplicate queue entries could make a running send look interrupted.
- Two pages of one website produced a false "disputed" state.
- A news site was accepted as a lead, and a buyer's *request* for a certificate was recorded as its own certificate.
- An erased address made the company page fail.
- A retried run was stopped by the budget it had already used.
- Search results were stored longer than the search provider's general terms allow.

Except for the first, each has a regression test or is covered by the tests above.

## Repeat the tests

See "Development" in the [README](../README.md). The commands there are the ones used here.
