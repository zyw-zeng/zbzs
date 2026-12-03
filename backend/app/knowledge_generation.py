"""知识库生成：从已审商品事实生成 FAQ（确定性占位，后续可换工作流 LLM）。"""

from sqlalchemy import delete

from .db import new_id, utc_now
from .models import Faq, FaqVersion

FAQ_QUESTIONS = ("怎么样？", "有什么特点？", "的卖点是什么？")


def faq_items_for(fact) -> list[tuple[str, str]]:
    return [(f"{fact.product}{question}", fact.fact) for question in FAQ_QUESTIONS]


def refresh_faq(db, fact) -> None:
    # 删除该房间下此商品生成的旧 FAQ（问题以商品名为前缀），再重建。
    for question, _ in faq_items_for(fact):
        db.execute(delete(Faq).where(Faq.workspace_id == fact.workspace_id,
                                     Faq.room_id == fact.room_id, Faq.question == question))
    now = utc_now()
    for question, answer in faq_items_for(fact):
        faq = Faq(workspace_id=fact.workspace_id, room_id=fact.room_id, question=question, answer=answer,
                  draft_revision=1, published_revision=1, publication_epoch=1, published_at=now)
        db.add(faq)
        db.flush()
        db.add(FaqVersion(faq_id=faq.id, revision=1, workspace_id=fact.workspace_id, room_id=fact.room_id,
                          question=question, answer=answer, published_at=now))
