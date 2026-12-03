"""讲解话术生成：调大模型生成 1~50 段完整直播话术（逐条确认，模板降级兜底）。"""

import asyncio
import secrets

from sqlalchemy import delete, func, select

from .db import new_id
from .knowledge_models import ProductFact
from .model_router import ModelSelectorRouter, SelectorError
from .models import NarrationLine

NARRATION_COUNT = 15
NARRATION_MAX = 50

# 规则模板仅作降级兜底（大模型不可用/单条失败时），不再作为主生成路径。
NARRATION_TEMPLATES = (
    "这款{product}，{fact}",
    "{product}的特点：{fact}",
    "{product}，一句话「{fact}」",
    "划重点：{product}，{fact}",
    "{product}的亮点是「{fact}」",
    "说到{product}，就是「{fact}」",
    "{product}，主打「{fact}」",
    "{product}：「{fact}」",
    "看{product}，{fact}",
    "{product}，{fact}，别错过",
    "补一句：{product}，{fact}",
    "{product}的卖点：「{fact}」",
    "给大家看{product}，{fact}",
    "{product}，{fact}，安排上",
    "最后说{product}：{fact}",
)


def _template_lines(fact: ProductFact) -> list[tuple[str, str]]:
    return [(template.format(product=fact.product, fact=fact.fact), fact.product)
            for template in NARRATION_TEMPLATES]


def narration_lines_for(fact: ProductFact, router: ModelSelectorRouter | None = None,
                        count: int = NARRATION_COUNT) -> list[tuple[str, str]]:
    """生成 count 段完整直播话术（1~50）；返回 (text, angle) 列表。"""
    count = max(1, min(count, NARRATION_MAX))
    router = router if router is not None else ModelSelectorRouter.from_env()
    templates = _template_lines(fact)
    if not router.configured:
        return [templates[i % len(templates)] for i in range(count)]

    async def _generate() -> list[tuple[str, str]]:
        lines: list[tuple[str, str]] = []
        for position in range(1, count + 1):
            try:
                lines.append(await router.generate_narration(fact.product, fact.fact, position))
            except SelectorError:
                lines.append(templates[(position - 1) % len(templates)])
        return lines

    return asyncio.run(_generate())


def refresh_narration_lines(db, fact: ProductFact, router: ModelSelectorRouter | None = None,
                            count: int = NARRATION_COUNT, status: str = "confirmed") -> None:
    db.execute(delete(NarrationLine).where(NarrationLine.fact_id == fact.id))
    for position, (text, angle) in enumerate(narration_lines_for(fact, router, count), start=1):
        db.add(NarrationLine(workspace_id=fact.workspace_id, fact_id=fact.id, position=position,
                             text=text, angle=angle, status=status))


def split_segments(text: str, max_chars: int = 72) -> list[str]:
    """按中文标点把长话术切成送音段，每段不超过 max_chars。"""
    segments: list[str] = []
    buffer = ""
    for char in text:
        buffer += char
        if char in "。！？；" or len(buffer) >= max_chars:
            if buffer.strip():
                segments.append(buffer.strip())
            buffer = ""
    if buffer.strip():
        segments.append(buffer.strip())
    return segments or [text.strip()]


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
        text, angle = templates[(line.position - 1) % len(templates)]
    else:
        try:
            text, angle = asyncio.run(router.generate_narration(
                fact.product, fact.fact, line.position, feedback=feedback))
        except SelectorError:
            text, angle = templates[(line.position - 1) % len(templates)]
    line.text = text
    line.angle = angle or line.angle
    line.status = "draft"


def append_narration_lines(db, fact: ProductFact, count: int,
                           router: ModelSelectorRouter | None = None) -> int:
    """在已有话术之后追加 count 条 draft 话术，返回新增条数。"""
    router = router if router is not None else ModelSelectorRouter.from_env()
    existing_max = db.scalar(select(func.max(NarrationLine.position)).where(
        NarrationLine.fact_id == fact.id)) or 0
    lines = narration_lines_for(fact, router, count)
    for offset, (text, angle) in enumerate(lines):
        db.add(NarrationLine(workspace_id=fact.workspace_id, fact_id=fact.id,
                             position=existing_max + offset + 1, text=text, angle=angle, status="draft"))
    return len(lines)
