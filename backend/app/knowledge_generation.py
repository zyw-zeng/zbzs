"""知识库生成：从已审商品事实生成 FAQ（确定性占位，后续可换工作流 LLM）。"""

from sqlalchemy import delete, select

from .db import new_id, utc_now
from .faq_audio import FaqAudio
from .models import Faq, FaqVersion

FAQ_QUESTIONS = ("怎么样？", "有什么特点？", "的卖点是什么？")


def faq_items_for(fact) -> list[tuple[str, str]]:
    return [(f"{fact.product}{question}", fact.fact) for question in FAQ_QUESTIONS]


def delete_faq(db, fact) -> None:
    """删除该商品生成的 FAQ（含版本/音频子表），按商品标准问题匹配。"""
    for question, _ in faq_items_for(fact):
        faq_ids = db.scalars(select(Faq.id).where(
            Faq.workspace_id == fact.workspace_id, Faq.room_id == fact.room_id, Faq.question == question)).all()
        for faq_id in faq_ids:
            db.execute(delete(FaqVersion).where(FaqVersion.faq_id == faq_id))
            db.execute(delete(FaqAudio).where(FaqAudio.faq_id == faq_id))
        db.execute(delete(Faq).where(Faq.workspace_id == fact.workspace_id,
                                     Faq.room_id == fact.room_id, Faq.question == question))


def replace_faq(db, fact, faq_items) -> None:
    """用给定 FAQ 内容替换该商品生成的 FAQ（不做生成，供发布等短事务使用）。"""
    for question, _ in faq_items:
        faq_ids = db.scalars(select(Faq.id).where(
            Faq.workspace_id == fact.workspace_id, Faq.room_id == fact.room_id, Faq.question == question)).all()
        for faq_id in faq_ids:
            db.execute(delete(FaqVersion).where(FaqVersion.faq_id == faq_id))
            db.execute(delete(FaqAudio).where(FaqAudio.faq_id == faq_id))
        db.execute(delete(Faq).where(Faq.workspace_id == fact.workspace_id,
                                     Faq.room_id == fact.room_id, Faq.question == question))
    now = utc_now()
    for question, answer in faq_items:
        faq = Faq(workspace_id=fact.workspace_id, room_id=fact.room_id, question=question, answer=answer,
                  draft_revision=1, published_revision=1, publication_epoch=1, published_at=now)
        db.add(faq)
        db.flush()
        db.add(FaqVersion(faq_id=faq.id, revision=1, workspace_id=fact.workspace_id, room_id=fact.room_id,
                          question=question, answer=answer, published_at=now))


def refresh_faq(db, fact) -> None:
    # 删除该房间下此商品生成的旧 FAQ（问题以商品名为前缀），先删版本/音频子表再删主表，再重建。
    replace_faq(db, fact, faq_items_for(fact))
