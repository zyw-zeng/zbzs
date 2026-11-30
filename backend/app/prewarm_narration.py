"""Prepare audio for published narration sentences within one authorized room."""

from types import SimpleNamespace

from .narration_audio import NarrationAudioKey, read_narration_audio, store_narration_audio
from .narration_runtime import MAX_NARRATION_MS, publication_key, published_script
from .prewarm_audio import PrewarmCommand, prewarm


def published_keys(db, workspace_id, room_id, voice, *, target=None):
    result = published_script(db, SimpleNamespace(workspace_id=workspace_id, room_id=room_id))
    if result is None:
        return
    version, _ = result
    publication = publication_key(result)
    positions = range(len(version.lines))
    if target is not None:
        if target.script_id != version.script_id or target.position not in positions:
            return
        positions = (target.position,)
    for position in positions:
        yield NarrationAudioKey(version.script_id, workspace_id, publication, position,
                                voice.id, voice.provider_voice_id, version.lines[position], voice.availability_revision,
                                voice.provider, voice.model)


COMMAND = PrewarmCommand("prewarm_narration", "为授权房间预生成已发布的讲解短句。", published_keys,
                         read_narration_audio, store_narration_audio, max_duration_ms=MAX_NARRATION_MS)


def main(argv=None, *, settings=None, tts=None) -> int:
    return prewarm(COMMAND, argv, settings=settings, tts=tts)


if __name__ == "__main__":
    raise SystemExit(main())
