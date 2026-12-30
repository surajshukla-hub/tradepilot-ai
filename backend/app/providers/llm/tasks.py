"""Typed output contracts for every AI task. The same contracts apply to the offline rule provider."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class PlannedQuery(BaseModel):
    text: str = Field(min_length=3, max_length=200)
    language: str | None
    country: str | None
    purpose: str


class QueryPlan(BaseModel):
    queries: list[PlannedQuery]
    notes: list[str]


CompanyField = Literal["name", "country", "city", "role", "business_type", "product_category", "description",
                       "registration_id", "certification", "moq", "related_company", "consumer_only"]


class Fact(BaseModel):
    field: CompanyField
    value: str | None
    evidence_ids: list[str]
    confidence: float = Field(ge=0, le=1)
    basis: Literal["stated", "inferred"]


class CompanyExtraction(BaseModel):
    facts: list[Fact]
    missing: list[str]


class MatchExplanation(BaseModel):
    summary: str
    questions: list[str]


class DraftText(BaseModel):
    subject: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=20, max_length=6000)
    evidence_ids: list[str]
    claim_ids: list[str]


class Translation(BaseModel):
    subject: str
    body: str
    caution: str | None


ReplyLabel = Literal["interested", "request-information", "quote-received", "clarification", "referral",
                     "not-interested", "opt-out", "ambiguous-stop", "out-of-office", "automatic-receipt", "unknown"]


class ReplyClassification(BaseModel):
    label: ReplyLabel
    confidence: float = Field(ge=0, le=1)
    evidence: str | None
    summary: str | None
    questions: list[str]


class NameValue(BaseModel):
    name: str
    value: str
    unit: str | None


class QuoteProposal(BaseModel):
    product_name: str | None
    specification: list[NameValue]
    unit_price: str | None
    currency: str | None
    unit: str | None
    quantity: str | None
    moq: str | None
    incoterm: str | None
    incoterm_place: str | None
    lead_time_days: int | None
    origin_country: str | None
    payment_terms: str | None
    packing: str | None
    certifications: list[str]
    valid_until: str | None
    evidence_ids: list[str]


class QuoteExtraction(BaseModel):
    quotes: list[QuoteProposal]
    missing: list[str]


class Answer(BaseModel):
    abstained: bool
    answer: str | None
    citations: list[str]
    missing: str | None


TASKS: dict[str, type[BaseModel]] = {
    "query_plan": QueryPlan, "company_extract": CompanyExtraction, "match_explain": MatchExplanation,
    "draft": DraftText, "translate": Translation, "reply_classify": ReplyClassification,
    "quote_extract": QuoteExtraction, "answer": Answer,
}
