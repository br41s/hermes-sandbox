"""Automatic Spanish/English switch for Dograh's Azure STT and Google TTS.

The call pipeline holds the STT and the agent worker holds the TTS, so a frame
pushed from one never reaches the other: the two services switch independently.
Both are only used when the Azure STT language in the Dograh UI is a comma list
such as "es-ES,en-US"; patch_factory.py wires that in at build time.
"""

import asyncio
import re

from loguru import logger

from azure.cognitiveservices.speech import (
    AutoDetectSourceLanguageResult,
    PropertyId,
    ResultReason,
    SpeechRecognizer,
)
# Same import paths as pipecat/services/azure/stt.py.
from azure.cognitiveservices.speech.audio import AudioStreamFormat, PushAudioInputStream
from azure.cognitiveservices.speech.dialog import AudioConfig
from azure.cognitiveservices.speech.languageconfig import AutoDetectSourceLanguageConfig
from pipecat.frames.frames import InterimTranscriptionFrame, TranscriptionFrame
from pipecat.services.azure.stt import AzureSTTService
from pipecat.services.google.tts import GoogleTTSService, GoogleTTSSettings
from pipecat.utils.time import time_now_iso8601

from api.services.pipecat.voz_langdetect import detect_language

# Milliseconds of silence after which Azure finalizes a phrase (see LanguageIdAzureSTTService).
SEGMENTATION_SILENCE_MS = "300"


def parse_language_list(value) -> list[str]:
    """"es-ES, en-US" -> ["es-ES", "en-US"]; anything without a comma -> []."""
    if not isinstance(value, str) or "," not in value:
        return []
    languages: list[str] = []
    for part in value.split(","):
        code = part.strip()
        if code and code not in languages:
            languages.append(code)
    return languages if len(languages) >= 2 else []


class LanguageIdAzureSTTService(AzureSTTService):
    """Azure STT with continuous language identification among `languages`."""

    def __init__(self, *, languages: list[str], **kwargs):
        self._lid_languages = languages
        super().__init__(**kwargs)
        self._speech_config.set_property(
            PropertyId.SpeechServiceConnection_LanguageIdMode, "Continuous"
        )
        # Azure closes a phrase after this much silence (default ~0.75 s later in our test).
        # Dograh still waits 0.6 s of silence before ending the turn, so 300 ms only removes
        # Azure's lag; it cannot cut the caller off mid-sentence.
        self._speech_config.set_property(
            PropertyId.Speech_SegmentationSilenceTimeoutMs, SEGMENTATION_SILENCE_MS
        )
        logger.info(f"Azure STT continuous language ID: {languages}")

    def build_recognizer(self, audio_config) -> SpeechRecognizer:
        return SpeechRecognizer(
            speech_config=self._speech_config,
            audio_config=audio_config,
            auto_detect_source_language_config=AutoDetectSourceLanguageConfig(
                languages=self._lid_languages
            ),
        )

    async def _connect(self):
        if self._audio_stream:
            return
        try:
            stream_format = AudioStreamFormat(samples_per_second=self.sample_rate, channels=1)
            self._audio_stream = PushAudioInputStream(stream_format)
            audio_config = AudioConfig(stream=self._audio_stream)
            self._speech_recognizer = self.build_recognizer(audio_config)
            self._speech_recognizer.recognizing.connect(self._on_handle_recognizing)
            self._speech_recognizer.recognized.connect(self._on_handle_recognized)
            self._speech_recognizer.canceled.connect(self._on_handle_canceled)
            self._speech_recognizer.start_continuous_recognition_async()
        except Exception as e:
            await self.push_error(error_msg=f"Uncaught exception during initialization: {e}", exception=e)

    def _detected_language(self, result) -> str:
        try:
            language = AutoDetectSourceLanguageResult(result).language
        except Exception:
            language = None
        return language or self._lid_languages[0]

    def _on_handle_recognized(self, event):
        if event.result.reason == ResultReason.RecognizedSpeech and len(event.result.text) > 0:
            language = self._detected_language(event.result)
            logger.info(f"Azure STT detected language: {language}")
            frame = TranscriptionFrame(
                event.result.text, self._user_id, time_now_iso8601(), language,
                result=event, finalized=True,
            )
            asyncio.run_coroutine_threadsafe(
                self._handle_transcription(event.result.text, True, language), self.get_event_loop()
            )
            asyncio.run_coroutine_threadsafe(self.emit_stt_usage_metrics(), self.get_event_loop())
            asyncio.run_coroutine_threadsafe(self.push_frame(frame), self.get_event_loop())

    def _on_handle_recognizing(self, event):
        if event.result.reason == ResultReason.RecognizingSpeech and len(event.result.text) > 0:
            language = self._detected_language(event.result)
            frame = InterimTranscriptionFrame(
                event.result.text, self._user_id, time_now_iso8601(), language, result=event,
            )
            asyncio.run_coroutine_threadsafe(self.push_frame(frame), self.get_event_loop())


class LanguageSwitchGoogleTTSService(GoogleTTSService):
    """Google TTS that picks `voices[lang]` for each sentence it is asked to speak."""

    def __init__(self, *, voices: dict[str, tuple[str, str]], **kwargs):
        super().__init__(**kwargs)
        self._voices = voices
        self._voz_current = None

    async def run_tts(self, text: str, context_id: str):
        lang = detect_language(text)
        if lang in self._voices and lang != self._voz_current:
            code, voice = self._voices[lang]
            await self._update_settings(GoogleTTSSettings(voice=voice, language=code))
            self._voz_current = lang
            logger.info(f"TTS language switch -> {code} ({voice})")
        async for frame in super().run_tts(text, context_id):
            yield frame


def language_switch_voices(stt_languages: list[str], tts_voice: str) -> dict[str, tuple[str, str]] | None:
    """Per-language voices for a Chirp 3 HD voice: es-ES-Chirp3-HD-Aoede -> es-ES and en-US."""
    m = re.fullmatch(r"[a-z]{2}-[A-Z]{2}-(Chirp3-HD-.+)", tts_voice)
    if not m or len(stt_languages) < 2:
        return None
    return {code.split("-")[0].lower(): (code, f"{code}-{m.group(1)}") for code in stt_languages}
