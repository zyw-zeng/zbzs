"""Qwen-Audio TTS (DashScope) speech synthesis.

Qwen-Audio-3.1-TTS-Flash 使用阿里云百炼 DashScope 的 multimodal-generation
HTTP 接口，请求/响应结构与 CosyVoice 一致，仅模型名、音色与供应商标记不同。
"""

import hashlib
import json
import os

import httpx

from .cosyvoice import (
    AUDIO_CHANNELS,
    MAX_FRAMES,
    OUTPUT_FORMAT,
    SAMPLE_RATE,
    SAMPLE_WIDTH,
    CosyVoiceTTS,
)

DEFAULT_MODEL = "qwen-audio-3.1-tts-flash"
DEFAULT_ENDPOINT = "https://dashscope.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer"
QWEN_TTS_ENDPOINT_ENV = "ZBZS_QWEN_TTS_ENDPOINT"


class QwenTTS(CosyVoiceTTS):
    """与 CosyVoice 同协议，仅换供应商标记与默认模型。"""

    @classmethod
    def from_env(cls, *, http_transport: httpx.AsyncBaseTransport | None = None) -> "QwenTTS":
        return cls(
            api_key=os.getenv("ZBZS_QWEN_TTS_API_KEY"),
            endpoint=os.getenv(QWEN_TTS_ENDPOINT_ENV, DEFAULT_ENDPOINT),
            model=os.getenv("ZBZS_QWEN_TTS_MODEL", DEFAULT_MODEL),
            http_transport=http_transport,
        )

    @property
    def cache_profile(self) -> str:
        try:
            endpoint = str(httpx.URL(self._endpoint).copy_with(username=None, password=None, fragment=None))
        except (httpx.InvalidURL, TypeError):
            endpoint = ""
        profile = ["qwen_tts", endpoint, self._model, OUTPUT_FORMAT, SAMPLE_RATE,
                   SAMPLE_WIDTH, AUDIO_CHANNELS, MAX_FRAMES]
        return hashlib.sha256(json.dumps(profile, separators=(",", ":")).encode("utf-8")).hexdigest()

    async def list_voices(self) -> list[dict]:
        """qwen-audio-3.1-tts-flash 的完整系统音色列表（共 46 个）。

        来源：百炼文档「Qwen-Audio-TTS 音色列表」。复刻/设计音色需在百炼
        控制台开通后使用，不在系统音色列表中。
        """
        if self._configured_endpoint() is None:
            raise TtsError("tts_unconfigured")
        voices = [
            ("longanlingxin_v3.1", "龙安灵心（女）"), ("xunanchuan_v3.1", "许南川（男）"),
            ("longanhuan_v3.1", "龙安欢（女）"), ("longanfengyue_v3.1", "龙安风悦（女）"),
            ("yuxiaoyun_v3.1", "于小云"), ("qiaoxiaojiao_v3.1", "乔小娇"),
            ("xiaxiaochen_v3.1", "夏小晨"), ("anmingyuan_v3.1", "安明远"),
            ("wenhuaiqing_v3.1", "温怀清"), ("anxiaolan_v3.1", "安小岚"),
            ("xieshurou_v3.1", "谢舒柔"), ("baiqinglan_v3.1", "白清岚"),
            ("xuyuyuan_v3.1", "许玉远"), ("anruorou_v3.1", "安若柔"),
            ("wenhuaizhi_v3.1", "闻怀之"), ("xiaoxingzhi_v3.1", "萧行之"),
            ("guyunshu_v3.1", "顾云舒"), ("huozhuoshi_v3.1", "霍拙石"),
            ("yeqinghe_v3.1", "叶清禾"), ("yunhuanhuan_v3.1", "云欢欢"),
            ("xuxiaoqiao_v3.1", "徐小俏"), ("baianran_v3.1", "白安然"),
            ("xuyanchu_v3.1", "许言初"), ("yezhiqing_v3.1", "叶知晴"),
            ("andi_v3.1", "安迪"), ("anyuqing_v3.1", "安语晴"),
            ("linxiaoling_v3.1", "林小灵"), ("longfeifei_v3.1", "龙菲菲"),
            ("longjing_v3.1", "龙婧"), ("longqiang_v3.1", "龙嫱"),
            ("longyan_v3.1", "龙颜"), ("longxiaobai_v3.1", "龙小白"),
            ("longyue_v3.1", "龙悦"), ("longcheng_v3.1", "龙橙"),
            ("longlaotie_v3.1", "龙老铁"), ("longshao_v3.1", "龙邵"),
            ("longshu_v3.1", "龙书"), ("longze_v3.1", "龙泽"),
            ("longhao_v3.1", "龙浩"), ("longjin_v3.1", "龙津"),
            ("longnan_v3.1", "龙楠"), ("longshuo_v3.1", "龙硕"),
            ("longtian_v3.1", "龙天"), ("longxiaocheng_v3.1", "龙小诚"),
            ("longke_v3.1", "龙可"), ("loongbella_v3.1", "Bella（女）"),
        ]
        return [{"voice_id": voice_id, "name": name} for voice_id, name in voices]
