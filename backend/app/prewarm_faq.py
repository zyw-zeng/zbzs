"""Prepare audio for approved FAQ replies within one authorized room."""

from sqlalchemy import and_, select

from .faq_audio import FaqAudioKey, read_faq_audio, store_faq_audio
from .models import Faq, FaqVersion
from .prewarm_audio import PrewarmCommand, prewarm


def published_keys(db, workspace_id, room_id, voice, *, target=None):
    query = select(Faq.id, FaqVersion.revision, Faq.publication_epoch, FaqVersion.answer).join(FaqVersion, and_(
        FaqVersion.faq_id == Faq.id, FaqVersion.revision == Faq.published_revision,
        FaqVersion.workspace_id == Faq.workspace_id, FaqVersion.room_id == Faq.room_id,
    )).where(Faq.workspace_id == workspace_id, Faq.room_id == room_id, Faq.published_at.is_not(None)).order_by(Faq.id)
    if target is not None:
        query = query.where(Faq.id == target.faq_id)
    with db.execute(query.execution_options(yield_per=20)) as rows:
        for row in rows:
            yield FaqAudioKey(row.id, workspace_id, row.revision, row.publication_epoch,
                              voice.id, voice.provider_voice_id, row.answer, voice.availability_revision,
                              voice.provider, voice.model)


COMMAND = PrewarmCommand("prewarm_faq", "为授权房间预生成已发布的 FAQ 音频。", published_keys,
                         read_faq_audio, store_faq_audio)


def main(argv=None, *, settings=None, tts=None) -> int:
    return prewarm(COMMAND, argv, settings=settings, tts=tts)


if __name__ == "__main__":
    raise SystemExit(main())
