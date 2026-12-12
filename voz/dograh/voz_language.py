"""Automatic Spanish/English switch for Dograh's Azure STT and Google TTS.

The call pipeline holds the STT and the agent worker holds the TTS, so a frame
pushed from one never reaches the other: the two services switch independently.
Both are only used when the Azure STT language in the Dograh UI is a comma list
such as "es-ES,en-US"; patch_factory.py wires that in at build time.
"""

import asyncio
import re

from loguru import logger

from azure.cognitiveservices.speech import PropertyId, ResultReason
from pipecat.frames.frames import LLMFullResponseStartFrame, TranscriptionFrame
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.azure.stt import AzureSTTService, AzureSTTSettings
from pipecat.services.google.tts import GoogleTTSService, GoogleTTSSettings
from pipecat.transcriptions.language import Language

from api.services.pipecat.voz_langdetect import detect_language, language_scores

# A question mark that ends a sentence: followed by space, an opening ¿/¡ (the LLM sometimes
# writes "…BigLobster?¿En qué…" with no space) or the end of the text.
_SENTENCE_FINAL_QUESTION = re.compile(r"\?(?=\s|[¿¡]|$)")

# Milliseconds of silence after which Azure finalizes a phrase (see SpanishFirstAzureSTTService).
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


class SpanishFirstAzureSTTService(AzureSTTService):
    """Azure STT that listens in `languages[0]` and switches when a phrase reads as another.

    Azure's own language identification guessed per phrase and was tipped by line noise: on
    call 23 a noise "Yes." during the greeting led it to hear "Quiero información" as English
    ("Kirin Pharmacia"). Spanish recognition writes English speech as readable English words,
    so the switch is decided from the transcript instead (voz_langdetect, at least two words of
    the other language and more than of this one). The phrase that triggers a switch is still
    passed on as recognized; the recognizer reconnects in the new language for the next one.
    """

    def __init__(self, *, languages: list[str], **kwargs):
        self._voz_languages = languages
        self._voz_current = languages[0]
        super().__init__(**kwargs)
        # Azure closes a phrase after this much silence (about 0.5 s sooner than its default
        # in our test). Dograh's own end-of-turn rule still decides when the caller is done.
        self._speech_config.set_property(
            PropertyId.Speech_SegmentationSilenceTimeoutMs, SEGMENTATION_SILENCE_MS
        )
        logger.info(f"Azure STT listens in {languages[0]}, switches among {languages}")

    async def push_frame(self, frame, direction: FrameDirection = FrameDirection.DOWNSTREAM):
        # A short answer ("No tengo.") arrives as a partial and its final a few ms apart. The
        # partial starts the user turn, and the turn start broadcasts an interruption that
        # clears the user aggregator's queue, final included: the caller's words were lost and
        # the turn timed out empty (calls 25-27). Pipecat keeps uninterruptible frames.
        if isinstance(frame, TranscriptionFrame):
            frame.interruptible = False
        await super().push_frame(frame, direction)

    def _voz_target(self, base: str | None) -> str | None:
        for code in self._voz_languages:
            if base and code.split("-")[0].lower() == base:
                return code
        return None

    def _voz_decide(self, text: str) -> str | None:
        """Leaving the default language needs a clearly foreign phrase; coming back needs only
        one word of it and none of the current language, because the English recognizer turns
        Spanish into fragments ("Hola career information gratis…", or just "Hola.")."""
        default = self._voz_languages[0]
        if self._voz_current != default:
            counts = language_scores(text)
            home, here = default.split("-")[0].lower(), self._voz_current.split("-")[0].lower()
            if counts.get(home, 0) >= 1 and counts.get(here, 0) == 0:
                return default
        return self._voz_target(detect_language(text))

    def _on_handle_recognized(self, event):
        super()._on_handle_recognized(event)
        result = event.result
        if result.reason != ResultReason.RecognizedSpeech or not result.text:
            return
        target = self._voz_decide(result.text)
        if target and target != self._voz_current:
            self._voz_current = target
            logger.info(f"Azure STT switching recognition language -> {target}")
            asyncio.run_coroutine_threadsafe(
                self._update_settings(AzureSTTSettings(language=Language(target))),
                self.get_event_loop(),
            )


class LanguageSwitchGoogleTTSService(GoogleTTSService):
    """Google TTS that picks `voices[lang]` for each sentence it is asked to speak.

    It also stops a reply after its first question. The prompt asks for one question per turn,
    but on call 24 one LLM reply chained seven questions, wrote "The user has been quiet." itself
    and went on, for 34 s of speech. What is never spoken never reaches the conversation history
    either, so the next turn sees only what the caller heard. Anything that must always be said
    (a recording notice, for instance) has to come before the question in its reply.
    """

    def __init__(self, *, voices: dict[str, tuple[str, str]], **kwargs):
        super().__init__(**kwargs)
        self._voices = voices
        self._voz_current = None
        self._voz_asked_in = None  # context id (one per reply) that has already asked a question

    async def process_frame(self, frame, direction):
        if isinstance(frame, LLMFullResponseStartFrame):
            self._voz_asked_in = None  # every LLM reply may ask its own question
        await super().process_frame(frame, direction)

    async def run_tts(self, text: str, context_id: str):
        if context_id == self._voz_asked_in:
            logger.info(f"TTS dropped {len(text)} chars after this reply's question")
            return
        match = _SENTENCE_FINAL_QUESTION.search(text)
        if match:
            self._voz_asked_in = context_id
            rest = text[match.end():]
            if rest.strip():
                logger.info(f"TTS cut {len(rest.strip())} chars after this reply's question")
            text = text[: match.end()]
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
