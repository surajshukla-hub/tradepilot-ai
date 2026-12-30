# Data model

Generated from the models by `scripts/make_data_model.py`. Primary keys are UUIDs and times are stored in UTC. Money and quantities are `NUMERIC`. Business tables carry `organization_id`, and every lookup by ID includes it.

## Identity and organization

### approved_claims

Register of statements about our own organization that outbound text may use.

Columns (* = required): `wording`*, `category`*, `evidence_note`, `purposes`*, `effective_from`, `expires_on`, `status`*, `approved_by` → users, `approved_at`, `revision`*, `organization_id` → organizations

### login_attempts

Columns (* = required): `key`*, `success`*

### memberships

Columns (* = required): `user_id` → users, `organization_id` → organizations, `roles`*, `extra_permissions`*

Unique: user_id, organization_id

### organizations

Columns (* = required): `workspace_id` → workspaces, `display_name`*, `legal_name`, `country`, `address`, `website`, `registration_id`, `vat_id`, `contact_channels`*, `brand_voice`, `default_language`*, `timezone`*, `product_scope`*, `business_model`, `approved_description`, `privacy_notice`, `signature`, `status`*, `settings`*, `synthetic`*, `version`*

### provider_configs

Search and AI adapters. Only the name of the secret's environment variable is stored.

Columns (* = required): `kind`*, `adapter`*, `enabled`*, `config`*, `secret_ref`, `status`*, `last_test_at`, `last_error`, `organization_id` → organizations

Unique: organization_id, kind

### sending_identities

Columns (* = required): `display_name`*, `from_address`*, `reply_to`, `signature`*, `status`*, `mailbox_id` → mailboxes, `verified_by` → users, `verified_at`, `organization_id` → organizations

Unique: organization_id, from_address

### sessions

Columns (* = required): `user_id` → users, `token_hash`*, `csrf_token`*, `expires_at`*, `revoked_at`

Unique: token_hash

### users

Columns (* = required): `workspace_id` → workspaces, `email`*, `display_name`*, `password_hash`*, `status`*, `is_workspace_admin`*, `last_login_at`

Unique: email

### workspaces

Columns (* = required): `name`*

## Research, evidence and scoring

### assessments

Columns (* = required): `project_id` → projects, `company_id` → companies, `run_id` → research_runs, `policy_id` → scoring_policies, `policy_version`*, `algorithm`*, `input_hash`*, `score`*, `known_weight`*, `evidence_confidence`*, `contact_quality`*, `hard_fail`*, `hard_checks`*, `criteria`*, `questions`*, `explanation`, `override_score`, `override_reason`, `override_by` → users, `is_current`*, `organization_id` → organizations

### claim_evidence

Columns (* = required): `claim_id` → claims, `evidence_id` → evidence_items

### claims

Columns (* = required): `subject_type`*, `subject_id`*, `field`*, `value`*, `original_text`, `unit`, `state`*, `confidence`*, `method`*, `model_revision`, `is_current`*, `revision`*, `last_verified_at`, `reviewer_id` → users, `reviewer_notes`, `organization_id` → organizations

### evidence_items

Columns (* = required): `source_id` → sources, `excerpt`*, `location`, `checksum`*, `organization_id` → organizations

Unique: source_id, checksum

### market_statistics

Columns (* = required): `period`*, `reporter_country`*, `partner_country`, `commodity_code`*, `flow`*, `value`*, `unit`*, `source`*, `definition`, `organization_id` → organizations

### project_companies

Columns (* = required): `project_id` → projects, `company_id` → companies, `state`*, `reason`, `first_run_id` → research_runs, `last_run_id` → research_runs, `changes`*, `organization_id` → organizations

Unique: project_id, company_id

### project_revisions

Columns (* = required): `project_id` → projects, `number`*, `snapshot`*, `actor_id` → users

Unique: project_id, number

### projects

Columns (* = required): `title`*, `mode`*, `status`*, `objective`*, `criteria`*, `limits`*, `scoring_policy_id` → scoring_policies, `requirement_id`, `document_id`, `is_template`*, `notes`, `version`*, `created_by` → users, `organization_id` → organizations

### research_plans

Columns (* = required): `project_id` → projects, `project_version`*, `status`*, `generated_by`*, `queries`*, `summary`*, `approved_by` → users, `approved_at`, `organization_id` → organizations

### research_runs

Columns (* = required): `project_id` → projects, `plan_id` → research_plans, `state`*, `trigger`*, `snapshot`*, `counts`*, `diagnostics`*, `error`, `started_at`, `finished_at`, `created_by` → users, `organization_id` → organizations

### run_items

One candidate URL. Its state makes a run resumable after a crash or pause.

Columns (* = required): `run_id` → research_runs, `query_id` → search_queries, `url`*, `url_hash`*, `domain`*, `title`, `snippet`, `rank`*, `state`*, `reason`, `source_id` → sources, `company_id` → companies

Unique: run_id, url_hash

### scoring_policies

Columns (* = required): `name`*, `version`*, `weights`*, `active`*, `organization_id` → organizations

Unique: organization_id, name, version

### search_cache

Columns (* = required): `provider`*, `query_hash`*, `results`*, `retrieved_at`*, `expires_at`*, `organization_id` → organizations

Unique: organization_id, provider, query_hash

### search_queries

Columns (* = required): `run_id` → research_runs, `ordinal`*, `text`*, `language`, `country`, `purpose`, `query_hash`*, `state`*, `provider`, `cached`*, `retrieved_at`, `result_count`, `error`

Unique: run_id, query_hash

### sources

Columns (* = required): `kind`*, `url`, `url_hash`, `title`, `content_hash`, `retrieved_at`*, `adapter`*, `language`, `status`*, `diagnostic`, `document_id` → documents, `synthetic`*, `organization_id` → organizations

## Companies, products and documents

### companies

Columns (* = required): `name`*, `normalized_name`*, `domain`, `website`, `country`, `city`, `registration_id`, `role`*, `business_type`, `description`, `product_tags`*, `tags`*, `status`*, `merged_into_id` → companies, `owner_id` → users, `origin`*, `synthetic`*, `version`*, `organization_id` → organizations

Unique: organization_id, domain, normalized_name (partial)

### company_aliases

Columns (* = required): `company_id` → companies, `name`*, `normalized_name`*, `organization_id` → organizations

Unique: company_id, normalized_name

### company_merge_events

Columns (* = required): `survivor_id` → companies, `absorbed_id` → companies, `moved`*, `before`*, `reason`, `actor_id` → users, `undone_at`, `organization_id` → organizations

### company_offers

A supplier's indicative terms for a product. Unknown terms are NULL, never zero.

Columns (* = required): `company_id` → companies, `product_id` → products, `status`*, `unit_price`, `currency`, `unit`, `moq`, `capacity`, `lead_time_days`, `incoterm`, `incoterm_place`, `certifications`*, `valid_until`, `disclosure_authorized`*, `source_id` → sources, `notes`, `organization_id` → organizations

### company_relationships

Columns (* = required): `from_company_id` → companies, `to_company_id` → companies, `kind`*, `basis`*, `confirmed_by` → users, `organization_id` → organizations

### contact_channels

Columns (* = required): `company_id` → companies, `kind`*, `address`*, `address_hash`*, `label`, `holder_type`*, `published_purpose`*, `publication_context`, `source_id` → sources, `collected_at`*, `syntax_valid`*, `verification`*, `status`*, `organization_id` → organizations

Unique: company_id, kind, address_hash

### document_chunks

Columns (* = required): `document_id` → documents, `ordinal`*, `location`*, `text`*, `organization_id` → organizations

### documents

Columns (* = required): `filename`*, `kind`*, `mime`*, `size`*, `sha256`*, `storage_key`, `parse_state`*, `diagnostic`, `company_id` → companies, `rfq_id` → rfqs, `use_authorized`*, `uploaded_by` → users, `synthetic`*, `organization_id` → organizations

### duplicate_suggestions

Columns (* = required): `company_a_id` → companies, `company_b_id` → companies, `reason`*, `similarity`*, `state`*, `organization_id` → organizations

Unique: company_a_id, company_b_id

### extraction_rows

A proposed product taken from a document; nothing is approved until a person says so.

Columns (* = required): `document_id` → documents, `location`*, `raw`*, `proposed`*, `issues`*, `state`*, `product_id` → products, `reviewed_by` → users, `organization_id` → organizations

### import_rows

Columns (* = required): `import_id` → imports, `row_number`*, `raw`*, `normalized`*, `issues`*, `action`*, `company_id` → companies

### imports

Columns (* = required): `document_id` → documents, `target`*, `project_id` → projects, `columns`*, `mapping`*, `state`*, `summary`*, `created_by` → users, `organization_id` → organizations

### product_categories

Columns (* = required): `name`*, `slug`*, `keywords`*, `attribute_names`*, `organization_id` → organizations

Unique: organization_id, slug

### product_variants

Columns (* = required): `product_id` → products, `name`*, `sku`, `attributes`*, `organization_id` → organizations

### products

Columns (* = required): `name`*, `category_id` → product_categories, `description`, `attributes`*, `unit`, `origin_country`, `hs_code`, `hs_state`*, `approval`*, `approved_by` → users, `approved_at`, `supplier_id` → companies, `document_id` → documents, `source_location`, `synthetic`*, `version`*, `organization_id` → organizations

## CRM, sourcing and economics

### calculation_runs

Columns (* = required): `scenario_id` → cost_scenarios, `revision`*, `formula_version`*, `inputs`*, `result`*, `organization_id` → organizations

### comparison_records

Columns (* = required): `rfq_id` → rfqs, `params`*, `result`*, `actor_id` → users, `organization_id` → organizations

### cost_scenarios

Columns (* = required): `name`*, `quote_id` → quotes, `opportunity_id` → opportunities, `inputs`*, `revision`*, `synthetic`*, `created_by` → users, `organization_id` → organizations

### exchange_rates

1 unit of from_currency = rate units of to_currency.

Columns (* = required): `from_currency`*, `to_currency`*, `rate`*, `rate_date`*, `source`*, `organization_id` → organizations

### notes

Columns (* = required): `subject_type`*, `subject_id`*, `body`*, `author_id` → users, `organization_id` → organizations

### notifications

Columns (* = required): `title`*, `body`, `link`, `read_at`, `organization_id` → organizations

### opportunities

Columns (* = required): `title`*, `stage`*, `needs_attention`*, `origin`*, `project_id` → projects, `assignee_id` → users, `value_amount`, `currency`, `next_action`, `next_action_due`, `last_activity_at`*, `tags`*, `version`*, `organization_id` → organizations

### opportunity_parties

Columns (* = required): `opportunity_id` → opportunities, `company_id` → companies, `product_id` → products, `role`*, `organization_id` → organizations

Unique: opportunity_id, company_id, product_id

### quote_revisions

Columns (* = required): `quote_id` → quotes, `number`*, `snapshot`*, `actor_id` → users

Unique: quote_id, number

### quotes

Columns (* = required): `rfq_id` → rfqs, `company_id` → companies, `state`*, `revision`*, `origin`*, `document_id` → documents, `message_id`, `evidence`*, `product_name`, `specification`*, `unit_price`, `currency`, `unit`, `quantity`, `moq`, `tiers`*, `packing`, `incoterm`, `incoterm_place`, `lead_time_days`, `origin_country`, `shipment_mode`, `payment_terms`, `certifications`*, `included`*, `excluded`*, `issued_on`, `valid_until`, `notes`, `confirmed_by` → users, `confirmed_at`, `organization_id` → organizations

### requirement_revisions

Columns (* = required): `requirement_id` → requirements, `number`*, `snapshot`*, `actor_id` → users

Unique: requirement_id, number

### requirements

Columns (* = required): `title`*, `buyer_company_id` → companies, `opportunity_id` → opportunities, `category_id` → product_categories, `state`*, `exploratory`*, `data`*, `disclosable`*, `revision`*, `confirmed_by` → users, `confirmed_at`, `organization_id` → organizations

### rfq_suppliers

Columns (* = required): `rfq_id` → rfqs, `company_id` → companies, `state`*, `match`*, `draft_id` → drafts, `organization_id` → organizations

Unique: rfq_id, company_id

### rfqs

Columns (* = required): `title`*, `requirement_id` → requirements, `requirement_revision`*, `opportunity_id` → opportunities, `state`*, `response_due`, `selected_quote_id`, `decision_reason`, `organization_id` → organizations

### saved_views

Columns (* = required): `user_id` → users, `page`*, `name`*, `params`*, `organization_id` → organizations

### stage_events

Columns (* = required): `opportunity_id` → opportunities, `from_stage`, `to_stage`*, `reason`, `actor_id` → users, `automatic_ref`, `organization_id` → organizations

### tasks

Columns (* = required): `title`*, `kind`*, `status`*, `detail`, `due_at`, `assignee_id` → users, `subject_type`, `subject_id`, `dedupe_key`, `created_by` → users, `completed_at`, `organization_id` → organizations

Unique: organization_id, dedupe_key (partial)

## Governance, outreach and inbox

### audit_events

Columns (* = required): `organization_id` → organizations, `actor_id` → users, `actor_type`*, `action`*, `subject_type`, `subject_id`, `detail`*, `reason`, `correlation_id`

### campaign_items

Recipient plan and transactional outbox entry in one row.

Columns (* = required): `campaign_id` → campaigns, `draft_id` → drafts, `company_id` → companies, `channel_id` → contact_channels, `address_hash`*, `revision`*, `payload_hash`*, `sequence`*, `parent_item_id` → campaign_items, `state`*, `block_code`, `block_reason`, `scheduled_at`, `accepted_at`, `message_id`*, `idempotency_key`*, `dispatch_job_id`, `organization_id` → organizations

Unique: campaign_id, draft_id; idempotency_key; message_id

### campaigns

Columns (* = required): `name`*, `purpose`*, `project_id` → projects, `identity_id` → sending_identities, `policy_id` → contact_policies, `state`*, `timezone`*, `window_start`*, `window_end`*, `weekdays`*, `start_at`, `end_at`, `daily_cap`*, `interval_seconds`*, `authorization_snapshot`*, `authorized_by` → users, `authorized_at`, `created_by` → users, `organization_id` → organizations

### contact_authorizations

Eligibility of ONE channel for ONE purpose and sender identity, decided by a person.

Columns (* = required): `channel_id` → contact_channels, `policy_id` → contact_policies, `policy_version`*, `identity_id` → sending_identities, `purpose`*, `state`*, `basis`*, `basis_evidence`*, `valid_until`, `decided_by` → users, `decided_at`*, `reason`, `organization_id` → organizations

### contact_policies

A human-approved record of when a kind of contact is permitted. Not a legal opinion.

Columns (* = required): `name`*, `version`*, `state`*, `jurisdictions`*, `recipient_types`*, `purposes`*, `rules_text`*, `references`*, `requires_notice`*, `requires_opt_out`*, `max_followups`*, `effective_from`, `review_due`, `approved_by` → users, `approved_at`, `synthetic`*, `organization_id` → organizations

Unique: organization_id, name, version

### draft_approvals

Columns (* = required): `draft_id` → drafts, `revision`*, `payload_hash`*, `payload`*, `approved_by` → users, `invalidated_at`, `invalidated_reason`, `organization_id` → organizations

### draft_revisions

Columns (* = required): `draft_id` → drafts, `number`*, `subject`*, `body`*, `original_body`, `evidence_ids`*, `claim_ids`*, `flags`*, `generator`*, `change_note`, `actor_id` → users

Unique: draft_id, number

### drafts

Columns (* = required): `company_id` → companies, `channel_id` → contact_channels, `identity_id` → sending_identities, `project_id` → projects, `opportunity_id` → opportunities, `rfq_id` → rfqs, `reply_to_message_id`, `purpose`*, `language`*, `state`*, `current_revision`*, `created_by` → users, `organization_id` → organizations

### fake_inbound_messages

Columns (* = required): `uid`*, `mailbox_id` → mailboxes, `raw`*

### fake_sent_messages

The demo transport's 'sent folder'. No row here ever leaves the machine.

Columns (* = required): `mailbox_id` → mailboxes, `message_id`*, `from_address`*, `to_address`*, `subject`*, `raw`*

### inbound_messages

Columns (* = required): `mailbox_id` → mailboxes, `folder`*, `uid_validity`*, `uid`*, `message_id`, `in_reply_to`, `from_address`, `from_hash`, `subject`, `body_text`, `received_at`*, `thread_id` → threads, `match_state`*, `match_method`, `classification`*, `confidence`*, `classified_by`, `evidence`, `overridden_by` → users, `synthetic`*, `organization_id` → organizations

Unique: mailbox_id, folder, uid_validity, uid; mailbox_id, message_id (partial)

### mailboxes

Columns (* = required): `name`*, `adapter`*, `config`*, `secret_ref`, `enabled`*, `folder`*, `daily_cap`*, `status`*, `last_error`, `last_sync_at`, `organization_id` → organizations

### message_events

Columns (* = required): `item_id` → campaign_items, `type`*, `detail`*, `dedupe_key`, `organization_id` → organizations

Unique: dedupe_key

### privacy_requests

Columns (* = required): `kind`*, `subject_hash`*, `subject_display`, `state`*, `notes`, `due_on`, `result`*, `handled_by` → users, `completed_at`, `organization_id` → organizations

### send_attempts

Columns (* = required): `item_id` → campaign_items, `number`*, `state`*, `transport`*, `error_code`, `detail`, `finished_at`

Unique: item_id, number

### suppressions

Columns (* = required): `scope`*, `key_hash`*, `display`, `workspace_wide`*, `source`*, `state`*, `reason`, `event_ref`, `actor_id` → users, `organization_id` → organizations

### sync_cursors

Columns (* = required): `mailbox_id` → mailboxes, `folder`*, `uid_validity`*, `last_uid`*

### system_state

Columns (* = required): `key`*, `value`*

### threads

Columns (* = required): `subject`*, `company_id` → companies, `opportunity_id` → opportunities, `item_id` → campaign_items, `assignee_id` → users, `state`*, `unread`*, `classification`*, `summary`, `last_message_at`*, `organization_id` → organizations

## Jobs, budgets, exports and search

### budget_reservations

Columns (* = required): `budget_id` → budgets, `group_id`*, `amount`*, `state`*

### budgets

Columns (* = required): `scope`*, `metric`*, `limit`*, `used`*, `reserved`*, `organization_id` → organizations

Unique: organization_id, scope, metric

### exports

Columns (* = required): `kind`*, `format`*, `params`*, `state`*, `filename`, `storage_key`, `row_count`, `error`, `expires_at`, `requested_by` → users, `organization_id` → organizations

### job_attempts

Columns (* = required): `job_id` → jobs, `number`*, `worker`*, `outcome`*, `error_code`, `error`, `finished_at`

### jobs

Columns (* = required): `organization_id` → organizations, `type`*, `payload`*, `state`*, `priority`*, `attempts`*, `max_attempts`*, `run_at`*, `lease_owner`, `lease_until`, `cancel_requested`*, `progress`*, `result`*, `error_code`, `error`, `idempotency_key`, `requested_by` → users, `schedule_id` → schedules, `started_at`, `finished_at`

Unique: idempotency_key

### provider_usage

Columns (* = required): `kind`*, `adapter`*, `model`, `task`, `run_id` → research_runs, `status`*, `cached`*, `input_tokens`, `output_tokens`, `cost_estimate`, `cost_currency`, `latency_ms`, `prompt_version`, `organization_id` → organizations

### schedule_runs

Columns (* = required): `schedule_id` → schedules, `occurrence`*, `outcome`*, `job_id` → jobs

Unique: schedule_id, occurrence

### schedules

Columns (* = required): `name`*, `job_type`*, `payload`*, `every_hours`*, `at_time`, `timezone`*, `enabled`*, `next_run_at`*, `last_run_at`, `approved_by` → users, `organization_id` → organizations

### search_entries

Full-text index over everything the knowledge hub may cite.

Columns (* = required): `entity_type`*, `entity_id`*, `part`*, `company_id` → companies, `title`*, `body`*, `link`*, `dated`*, `tsv`*, `organization_id` → organizations

Unique: entity_type, entity_id, part

### worker_heartbeats

Columns (* = required): `worker`*, `at`*

## State machines

Services check these tables; an invalid step returns `409 invalid_transition`.

### Opportunity stages

| From | Allowed next states |
|---|---|
| discovered | disqualified, lost, needs-review, on-hold, qualified, research-only |
| needs-review | disqualified, lost, on-hold, qualified, research-only |
| qualified | disqualified, lost, on-hold, outreach-planned, requirements, research-only, responded, sourcing |
| research-only | disqualified, lost, needs-review, on-hold, qualified, responded |
| outreach-planned | authorized-draft, disqualified, lost, on-hold, qualified, research-only, responded |
| authorized-draft | awaiting-response, disqualified, lost, on-hold, outreach-planned, research-only, responded |
| awaiting-response | disqualified, lost, on-hold, research-only, responded |
| responded | awaiting-response, disqualified, lost, negotiation, on-hold, quotation-received, requirements, sourcing |
| requirements | disqualified, lost, negotiation, on-hold, responded, sourcing |
| sourcing | disqualified, lost, on-hold, quotation-received, requirements |
| quotation-received | disqualified, lost, negotiation, on-hold, sourcing |
| negotiation | disqualified, lost, on-hold, quotation-received, sourcing, won |
| on-hold | disqualified, lost, needs-review, negotiation, qualified, requirements, responded, sourcing |
| won | negotiation |
| lost | needs-review |
| disqualified | needs-review |

Automatic events may only set: authorized-draft, awaiting-response, outreach-planned, responded. A reason is required for: disqualified, lost, on-hold, research-only, won.

### Campaigns

| From | Allowed next states |
|---|---|
| draft | cancelled, review-required |
| review-required | authorized, cancelled, draft |
| authorized | cancelled, draft, scheduled |
| scheduled | blocked, cancelled, completed, failed, partial, paused, running |
| running | blocked, cancelled, completed, failed, partial, paused |
| paused | cancelled, scheduled |
| completed | final |
| partial | final |
| blocked | cancelled, draft |
| failed | cancelled |
| cancelled | final |

### RFQs

| From | Allowed next states |
|---|---|
| created | cancelled, seeking |
| seeking | cancelled, drafted, evaluating, requested |
| drafted | cancelled, evaluating, requested, seeking |
| requested | cancelled, closed, evaluating |
| evaluating | cancelled, closed, requested, selected |
| selected | closed, evaluating |
| closed | final |
| cancelled | final |

### Messages (`campaign_items.state`)

```
planned → authorized → queued → dispatching → accepted → replied | bounced
                          │          └→ uncertain → accepted | failed   (a person or a sent-folder lookup decides)
                          └→ authorized (held by a stop or pause) | failed
planned, authorized, queued → blocked | suppressed | cancelled
```

A late acknowledgement never replaces `replied`, `bounced` or `suppressed`.

### Jobs

`queued → running → succeeded | failed | cancelled`, `running → queued` for a safe retry or an expired lease, `queued ↔ paused`.

### Research runs

`queued → discovering → fetching → extracting → consolidating → qualifying` (the last four repeat per page) `→ completed | partial | failed`; active runs can be `paused` or `cancelled`, and `failed`, `partial` and `cancelled` runs can be retried.

## Deletion

Deleting an organization cascades to its records. Links to people and companies that may disappear are set to NULL. Erasure requests overwrite personal data in place (see SECURITY_AND_PRIVACY.md).
