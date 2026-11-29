from dataclasses import dataclass
from datetime import datetime
from unicodedata import normalize

from sqlalchemy import and_, func, select

from .db import as_utc, iso
from .knowledge_models import ProductFact, ProductFactVersion
from .models import Faq, FaqVersion
from .runtime_models import CommentEvent


@dataclass(frozen=True)
class ReplyDecision:
    action: str
    reason_code: str
    answer: str | None = None
    evidence: dict | None = None
    expires_at: datetime | None = None

    def record(self, event: CommentEvent) -> None:
        event.reply_action = self.action
        event.reason_code = self.reason_code
        event.evidence = self.evidence
        event.reply_policy_version = 1


def searchable(text: str) -> str:
    return "".join(char for char in normalize("NFKC", text).casefold() if char.isalnum())


def determine_reply(db, row, text: str, now: datetime) -> ReplyDecision:
    faqs = list(db.scalars(select(FaqVersion).join(Faq, and_(
        Faq.id == FaqVersion.faq_id, Faq.published_revision == FaqVersion.revision,
    )).where(
        FaqVersion.workspace_id == row.workspace_id, FaqVersion.room_id == row.room_id,
        func.lower(FaqVersion.question) == text.casefold(),
    ).limit(2)))
    if len(faqs) > 1:
        return ReplyDecision("handoff", "ambiguous_faq")
    if faqs:
        faq = faqs[0]
        return ReplyDecision("speak", "faq_match", faq.answer,
                             {"type": "faq", "id": faq.faq_id, "revision": faq.revision})

    question = searchable(text)
    versions = db.execute(select(ProductFactVersion, ProductFact.published_at).join(ProductFact, and_(
        ProductFactVersion.fact_id == ProductFact.id,
        ProductFactVersion.revision == ProductFact.published_revision,
        ProductFactVersion.workspace_id == ProductFact.workspace_id, ProductFactVersion.room_id == ProductFact.room_id,
    )).where(ProductFact.workspace_id == row.workspace_id, ProductFact.room_id == row.room_id,
             ProductFact.published_at.is_not(None)))
    named_products = set()
    matches = []
    for fact, published_at in versions:
        product = searchable(fact.product)
        if not product or product not in question:
            continue
        named_products.add(product)
        rest = question.replace(product, " ")
        terms = [searchable(term) for term in fact.keywords]
        if any(term and term in rest for term in terms):
            matches.append((fact, published_at))
    if not matches:
        return ReplyDecision("handoff", "no_match")
    valid = [(fact, published_at) for fact, published_at in matches
             if fact.expires_at is None or as_utc(fact.expires_at) > now]
    if not valid:
        return ReplyDecision("handoff", "fact_expired")
    if len(named_products) > 1 or len(valid) > 1:
        return ReplyDecision("handoff", "ambiguous_fact")
    fact, published_at = valid[0]
    return ReplyDecision("speak", "product_fact_match", fact.answer, {
        "type": "product_fact", "id": fact.fact_id, "revision": fact.revision,
        "product": fact.product, "topic": fact.topic, "published_at": iso(published_at),
    }, as_utc(fact.expires_at) if fact.expires_at else None)


def is_evidence_current(db, row, comment_id, now: datetime) -> bool:
    evidence = db.scalar(select(CommentEvent.evidence).where(CommentEvent.id == comment_id))
    if not evidence or evidence.get("type") != "product_fact":
        return True
    current = db.execute(select(ProductFactVersion.expires_at, ProductFact.published_at).join(ProductFact, and_(
        ProductFactVersion.fact_id == ProductFact.id,
        ProductFactVersion.revision == ProductFact.published_revision,
        ProductFactVersion.workspace_id == ProductFact.workspace_id, ProductFactVersion.room_id == ProductFact.room_id,
    )).where(
        ProductFact.id == evidence["id"], ProductFactVersion.revision == evidence["revision"],
        ProductFact.workspace_id == row.workspace_id, ProductFact.room_id == row.room_id, ProductFact.published_at.is_not(None),
    )).one_or_none()
    return bool(current and iso(current.published_at) == evidence.get("published_at")
                and (current.expires_at is None or as_utc(current.expires_at) > now))
