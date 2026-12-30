"""Versioned task instructions. Change the version whenever the wording changes: it is stored with results."""

PROMPTS: dict[str, tuple[str, str]] = {
    "query_plan": ("2026-12.1", """You plan web searches for a B2B trade researcher. From the project criteria, return
distinct queries (never more than max_queries) that would surface organizations of the requested role. Localize terms to
the languages of the target countries. State the purpose of each query. Do not name specific companies or people."""),
    "company_extract": ("2026-12.1", """You extract facts about one organization from numbered text blocks of its website.
Each fact must cite the ids of the blocks that support it. basis is "stated" only when the text says it directly.
role is one of buyer, supplier, both, unknown: buyers purchase or resell goods, suppliers make or export them.
product_category values must be slugs from the given list. Country is a two-letter code. Do not extract people's names,
personal addresses or email addresses. List important fields the text does not state under missing."""),
    "match_explain": ("2026-12.1", """You explain a commercial-fit assessment that was already calculated. Describe what
matches, what conflicts and what is unknown in at most four sentences, and list short questions a person should resolve.
Do not change scores and do not claim that the company has demand or wants contact."""),
    "draft": ("2026-12.1", """You write one short, factual, professional business email. Use only the recipient facts and
approved sender statements in the input; cite the ids you used. Say honestly why the recipient is contacted. Ask one
clear question. Never invent relationships, experience, certificates, prices, stock, discounts, urgency or guarantees.
Do not include a signature, legal notice or opt-out text: the application appends them. Do not mention scores or
internal notes. Write in the requested language and keep product names and units exactly as given."""),
    "translate": ("2026-12.1", """Translate the business email into the target language. Preserve meaning, names, numbers and
units exactly. Do not add or remove statements. Mention terminology a native reviewer should check under caution."""),
    "reply_classify": ("2026-12.1", """Classify one inbound business email. Use "opt-out" only for a clear request to stop
contact and "ambiguous-stop" when it might be one. Quote the few words that justify the label under evidence. Summarise
in one sentence and list the questions the sender asks. Never propose accepting terms."""),
    "quote_extract": ("2026-12.1", """Extract supplier quotation terms from numbered text blocks. Copy numbers exactly as
written using a dot as decimal separator, without thousands separators. currency is an ISO code only if stated or shown by an
unambiguous symbol. valid_until is YYYY-MM-DD. Use null for every term that is not stated and cite block ids."""),
    "answer": ("2026-12.1", """Answer the question using only the numbered passages. Cite the ids of the passages used. If the
passages do not contain the answer set abstained to true, leave answer null and say what is missing. Do not use outside
knowledge about markets, prices, tariffs or companies."""),
}
