"""讲解话术生成：调大模型生成 1~50 段完整直播话术（逐条确认，模板降级兜底）。"""

import asyncio
import secrets
import re

from sqlalchemy import delete, func, select

from .db import new_id
from .knowledge_models import ProductFact
from .model_router import ModelSelectorRouter, SelectorError
from .models import Model, NarrationLine, WorkspaceModel


def _model_id_for(db, workspace_id: str) -> str | None:
    binding = db.get(WorkspaceModel, workspace_id)
    if binding is None:
        return None
    model = db.get(Model, binding.model_id)
    return model.model if model is not None else None


NARRATION_COUNT = 15
NARRATION_MAX = 50

# 规则模板仅作降级兜底（大模型不可用/单条失败时），不再作为主生成路径。
NARRATION_TEMPLATES = (
    "欢迎来到直播间，今天和大家介绍的是{product}。{details}。如果你正在关注这类商品，可以点开商品详情了解具体信息。",
    "刚进来的朋友可以看一下{product}，它的主要特点是{details}。需要了解更多细节，可以打开商品详情查看。",
    "今天直播间分享一款{product}，{details}。如果这个使用场景正好适合你，可以先点开商品详情了解。",
    "很多朋友关心{product}的实际表现，这款商品{details}。具体规格和使用信息都可以在商品详情里查看。",
    "如果你正在找{product}，这款商品{details}。可以结合自己的使用需求看看商品详情，再决定是否适合。",
)


def _template_details(fact: ProductFact) -> str:
    knowledge = getattr(fact, "knowledge", None) or {}
    values: list[str] = []
    for key in ("selling_points", "specs", "audience_scenes", "usage", "material"):
        value = knowledge.get(key)
        if isinstance(value, list):
            values.extend(str(item).strip() for item in value if str(item).strip())
        elif isinstance(value, str) and value.strip():
            values.extend(part.strip() for part in re.split(r"[\n；;]", value) if part.strip())
    if not values:
        raw = re.sub(r"\s+", " ", str(fact.fact).strip())
        values = [raw[:260]] if raw else ["具体信息请以商品详情为准"]
    return "，".join(dict.fromkeys(values[:3]))


def _template_lines(fact: ProductFact) -> list[tuple[str, str, str | None]]:
    details = _template_details(fact)
    return [(template.format(product=fact.product, details=details), fact.product, None)
            for template in NARRATION_TEMPLATES]


def narration_lines_for(fact: ProductFact, router: ModelSelectorRouter | None = None,
                        count: int = NARRATION_COUNT, model: str | None = None) -> list[tuple[str, str, str | None]]:
    """生成 count 段完整直播话术（1~50）；返回 (text, angle, emotion) 列表。"""
    count = max(1, min(count, NARRATION_MAX))
    router = router if router is not None else ModelSelectorRouter.from_env()
    templates = _template_lines(fact)
    if not router.configured:
        return [templates[i % len(templates)] for i in range(count)]

    async def _generate() -> list[tuple[str, str, str | None, list[dict[str, str | None]]]]:
        lines: list[tuple[str, str, str | None, list[dict[str, str | None]]]] = []
        for position in range(1, count + 1):
            try:
                lines.append(await router.generate_narration(fact.product, fact.fact, position, model=model,
                                                              knowledge=getattr(fact, "knowledge", None)))
            except SelectorError:
                text, angle, emotion = templates[(position - 1) % len(templates)]
                lines.append((text, angle, emotion, []))
        return lines

    return asyncio.run(_generate())


def replace_narration_lines(db, fact: ProductFact, lines: list,
                            status: str = "confirmed") -> None:
    """用给定话术替换该商品的话术（不做生成，供发布等短事务使用）。"""
    db.execute(delete(NarrationLine).where(NarrationLine.fact_id == fact.id))
    for position, item in enumerate(lines, start=1):
        text, angle, emotion = item[:3]
        emotion_segments = item[3] if len(item) > 3 else []
        db.add(NarrationLine(workspace_id=fact.workspace_id, fact_id=fact.id, position=position,
                             text=text, angle=angle, emotion=emotion, emotion_segments=emotion_segments, status=status))


def refresh_narration_lines(db, fact: ProductFact, router: ModelSelectorRouter | None = None,
                            count: int = NARRATION_COUNT, status: str = "confirmed") -> None:
    model = _model_id_for(db, fact.workspace_id)
    replace_narration_lines(db, fact, narration_lines_for(fact, router, count, model), status)


def split_segments(text: str, max_chars: int = 56) -> list[str]:
    """按自然语义切分送音段，优先保留完整短句，避免在汉字中间硬切。"""
    punctuation = "，、；。！？："
    sentence_end = "；。！？"
    segments: list[str] = []
    buffer = ""
    for char in text:
        buffer += char
        if char in sentence_end and len(buffer.strip()) >= 24:
            segments.append(buffer.strip())
            buffer = ""
        elif len(buffer) >= max_chars:
            split_at = max((index for index, item in enumerate(buffer) if item in punctuation), default=-1)
            if split_at >= 20:
                segments.append(buffer[:split_at + 1].strip())
                buffer = buffer[split_at + 1:]
            else:
                segments.append(buffer.strip())
                buffer = ""
    content = buffer.strip()
    if content:
        segments.append(content)
    return [segment for segment in segments if any(ch.isalnum() for ch in segment)]


def random_narration_line(db, workspace_id: str, exclude_id: str | None = None) -> NarrationLine | None:
    rows = list(db.scalars(select(NarrationLine).join(
        ProductFact, ProductFact.id == NarrationLine.fact_id,
    ).where(NarrationLine.workspace_id == workspace_id, NarrationLine.enabled.is_(True),
            NarrationLine.status == "confirmed",
            ProductFact.published_revision.is_not(None))).all())
    candidates = [row for row in rows if row.id != exclude_id]
    if not candidates:
        return None
    return secrets.choice(candidates)


def regenerate_narration_line(db, line: NarrationLine, router: ModelSelectorRouter | None = None,
                              feedback: str | None = None) -> None:
    """带反馈重新生成一条话术，替换原文并重置为 draft。"""
    router = router if router is not None else ModelSelectorRouter.from_env()
    fact = db.get(ProductFact, line.fact_id)
    templates = _template_lines(fact)
    if not router.configured:
        text, angle, emotion = templates[(line.position - 1) % len(templates)]
        emotion_segments = []
    else:
        model = _model_id_for(db, fact.workspace_id)
        try:
            text, angle, emotion, emotion_segments = asyncio.run(router.generate_narration(
                fact.product, fact.fact, line.position, feedback=feedback, model=model,
                knowledge=getattr(fact, "knowledge", None)))
        except SelectorError:
            text, angle, emotion = templates[(line.position - 1) % len(templates)]
            emotion_segments = []
    line.text = text
    line.angle = angle or line.angle
    line.emotion = emotion
    line.emotion_segments = emotion_segments
    line.status = "draft"


def append_narration_lines(db, fact: ProductFact, count: int,
                           router: ModelSelectorRouter | None = None) -> int:
    """在已有话术之后追加 count 条 draft 话术，返回新增条数。"""
    router = router if router is not None else ModelSelectorRouter.from_env()
    existing_max = db.scalar(select(func.max(NarrationLine.position)).where(
        NarrationLine.fact_id == fact.id)) or 0
    lines = narration_lines_for(fact, router, count, _model_id_for(db, fact.workspace_id))
    for offset, item in enumerate(lines):
        text, angle, emotion = item[:3]
        emotion_segments = item[3] if len(item) > 3 else []
        db.add(NarrationLine(workspace_id=fact.workspace_id, fact_id=fact.id,
                             position=existing_max + offset + 1, text=text, angle=angle, emotion=emotion, emotion_segments=emotion_segments, status="draft"))
    return len(lines)
