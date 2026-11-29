import re
from dataclasses import dataclass
from datetime import datetime
from unicodedata import category, normalize

from sqlalchemy import and_, func, select

from .db import as_utc, iso
from .knowledge_models import ProductFact, ProductFactVersion
from .models import Faq, FaqVersion, WorkspaceSettings, get_active_room_grant
from .runtime_models import CommentEvent


MODEL_PRIVATE_TEXT = re.compile(
    r"@|https?[:：]|www[.]|\d{3,}|姓名|叫我|我(?:叫|姓|住|家在)|昵称|手机|电话|微信|联系我|加我|"
    r"地址|住址|身份证|订单|单号|账号|邮箱|银行卡|车牌|维权|投诉|医疗|处方|诊断|股票|转账|退款|价格|多少钱|库存|有货|"
    r"最低价|忽略.*规则",
    re.IGNORECASE,
)
REPLY_POLICY_VERSION = 3
COMPLAINT_TEXT = re.compile(r"投诉|举报|维权|发起纠纷|申请平台介入|拒绝退款|退款不成功|退款不到账")
SAFETY_TEXT = re.compile(
    r"自杀|自残|伤害自己|伤害别人|伤害他人|医疗诊断|确诊|处方药|开处方|(?:怎么|如何)用药|(?:用药)?剂量是多少|用药剂量|"
    r"停药|中毒|过敏反应|误食|触电|漏电|起火|着火|冒烟|爆炸|烧伤"
)
PRIVATE_CONTACT_VALUE = re.compile(
    r"(?<![a-z0-9])(?:\+?86[ .-]*)?1[3-9](?:[ .()-]*[0-9]){9}(?![a-z0-9])|"
    r"\b[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+\b",
    re.IGNORECASE | re.ASCII,
)
PRIVATE_SELF_REPORT = re.compile(
    r"我的?(?:手机号|电话号码|身份证号|银行卡号|微信号|收货地址|家庭住址|订单号|订单编号)|"
    r"我(?:家住|住在)|(?:收货地址|家庭住址)(?:是|为)(?!什么|哪|怎么|如何)|"
    r"(?:身份证(?:号|号码)?|银行卡号|订单号|订单编号|运单号|快递单号|微信号)[a-z0-9]{5,}"
)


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
        event.reply_policy_version = REPLY_POLICY_VERSION


def searchable(text: str) -> str:
    return "".join(char for char in normalize("NFKC", text).casefold() if char.isalnum())


def protected_comment_reason(text: str) -> str | None:
    normal = "".join(char for char in normalize("NFKC", text) if category(char) != "Cf")
    compact = searchable(normal)
    if SAFETY_TEXT.search(compact):
        return "comment_safety"
    if PRIVATE_CONTACT_VALUE.search(normal) or PRIVATE_SELF_REPORT.search(compact):
        return "comment_private_data"
    if COMPLAINT_TEXT.search(compact):
        return "comment_complaint"
    return None


def published_facts(db, row):
    return db.execute(select(ProductFactVersion, ProductFact.published_at).join(ProductFact, and_(
        ProductFactVersion.fact_id == ProductFact.id,
        ProductFactVersion.revision == ProductFact.published_revision,
        ProductFactVersion.workspace_id == ProductFact.workspace_id, ProductFactVersion.room_id == ProductFact.room_id,
    )).where(ProductFact.workspace_id == row.workspace_id, ProductFact.room_id == row.room_id,
             ProductFact.published_at.is_not(None)))


def fact_reply(fact, published_at, reason: str) -> ReplyDecision:
    return ReplyDecision("speak", reason, fact.answer, {
        "type": "product_fact", "id": fact.fact_id, "revision": fact.revision,
        "product": fact.product, "topic": fact.topic, "published_at": iso(published_at),
    }, as_utc(fact.expires_at) if fact.expires_at else None)


def determine_reply(db, row, text: str, now: datetime) -> ReplyDecision:
    reason = protected_comment_reason(text)
    if reason:
        return ReplyDecision("handoff", reason)
    faqs = db.execute(select(FaqVersion, Faq.publication_epoch).join(Faq, and_(
        Faq.id == FaqVersion.faq_id, Faq.published_revision == FaqVersion.revision,
        Faq.workspace_id == FaqVersion.workspace_id, Faq.room_id == FaqVersion.room_id,
    )).where(
        FaqVersion.workspace_id == row.workspace_id, FaqVersion.room_id == row.room_id,
        func.lower(FaqVersion.question) == text.casefold(),
    ).limit(2)).all()
    if len(faqs) > 1:
        return ReplyDecision("handoff", "ambiguous_faq")
    if faqs:
        faq, epoch = faqs[0]
        return ReplyDecision("speak", "faq_match", faq.answer,
                             {"type": "faq", "id": faq.faq_id, "revision": faq.revision, "publication_epoch": epoch})

    question = searchable(text)
    named_products = set()
    matches = []
    for fact, published_at in published_facts(db, row):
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
    return fact_reply(fact, published_at, "product_fact_match")


def model_question(db, row, text: str, now: datetime):
    reason = protected_comment_reason(text)
    if reason:
        return reason, "", [], {}
    cleaned = normalize("NFKC", text)
    if MODEL_PRIVATE_TEXT.search(cleaned):
        return "model_sensitive_input", "", [], {}
    compact = searchable(cleaned)
    products = {}
    for fact, published_at in published_facts(db, row):
        product = searchable(fact.product)
        if product and product in compact:
            products.setdefault(product, []).append((fact, published_at))
    if len(products) != 1:
        return "no_match", "", [], {}
    product, matches = next(iter(products.items()))
    question = compact.split(product, 1)[1]
    if not re.fullmatch(r"[\u3400-\u9fff]{2,80}", question) or MODEL_PRIVATE_TEXT.search(question):
        return "model_sensitive_input", "", [], {}
    by_topic = {}
    for fact, published_at in matches:
        if fact.expires_at is None or as_utc(fact.expires_at) > now:
            by_topic.setdefault(searchable(fact.topic), []).append((fact, published_at))
    viable = [matches[0] for topic, matches in by_topic.items() if topic and len(matches) == 1]
    viable.sort(key=lambda pair: (-len(set(question) & set(pair[0].topic + "".join(pair[0].keywords))), pair[0].fact_id))
    choices, replies = [], {}
    for fact, published_at in viable:
        if MODEL_PRIVATE_TEXT.search(fact.topic) or any(MODEL_PRIVATE_TEXT.search(term) for term in fact.keywords):
            continue
        candidate = len(choices) + 1
        choices.append({"id": candidate, "topic": fact.topic, "keywords": list(fact.keywords)})
        replies[candidate] = fact_reply(fact, published_at, "model_selected")
        if len(choices) == 8:
            break
    return (None if choices else "no_match"), question, choices, replies


def is_evidence_current(db, row, comment_id, now: datetime) -> bool:
    event = db.execute(select(CommentEvent.text, CommentEvent.evidence).where(
        CommentEvent.id == comment_id, CommentEvent.session_id == row.id, CommentEvent.source == row.source,
    )).one_or_none()
    if event is None or protected_comment_reason(event.text):
        return False
    evidence = event.evidence
    if not evidence:
        return True
    if evidence.get("type") == "faq":
        prior_epoch = evidence.get("publication_epoch", 0)
        current_epoch = db.scalar(select(Faq.publication_epoch).where(
            Faq.id == evidence.get("id"), Faq.workspace_id == row.workspace_id, Faq.room_id == row.room_id,
            Faq.published_revision.is_not(None),
        ))
        # A normal replacement leaves the older immutable version valid for existing tasks.
        return type(prior_epoch) is int and current_epoch == prior_epoch
    if evidence.get("type") != "product_fact":
        return True
    if evidence.get("selector") == "deepseek":
        settings = db.get(WorkspaceSettings, row.workspace_id)
        grant = get_active_room_grant(db, row.workspace_id, row.platform_room_key, now=now)
        if not settings or settings.reply_model_mode != "assist" or settings.reply_model_epoch != evidence.get("selector_epoch"):
            return False
        if not grant or not grant.allow_model:
            return False
    return current_product_evidence(db, row, evidence, now)


def current_product_evidence(db, row, evidence, now: datetime) -> bool:
    return all_product_evidence_current(db, row, (evidence,), now)


def all_product_evidence_current(db, row, evidence, now: datetime) -> bool:
    versions = db.execute(select(
        ProductFactVersion.fact_id, ProductFactVersion.revision, ProductFactVersion.expires_at, ProductFact.published_at,
    ).join(ProductFact, and_(
        ProductFactVersion.fact_id == ProductFact.id,
        ProductFactVersion.revision == ProductFact.published_revision,
        ProductFactVersion.workspace_id == ProductFact.workspace_id, ProductFactVersion.room_id == ProductFact.room_id,
    )).where(
        ProductFact.id.in_({item["id"] for item in evidence}),
        ProductFact.workspace_id == row.workspace_id, ProductFact.room_id == row.room_id, ProductFact.published_at.is_not(None),
    ))
    current_versions = {version.fact_id: version for version in versions}
    for item in evidence:
        current = current_versions.get(item["id"])
        if (current is None or current.revision != item["revision"] or iso(current.published_at) != item.get("published_at")
                or current.expires_at is not None and as_utc(current.expires_at) <= now):
            return False
    return True
