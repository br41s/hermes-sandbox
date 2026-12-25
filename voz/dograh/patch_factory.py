"""Build-time patch of Dograh's service_factory.py, run_pipeline.py, event_handlers.py,
call_opening.py and pipecat_engine.py.

Run during `docker build`:
`python3 patch_factory.py <service_factory.py> <run_pipeline.py> <event_handlers.py>
<call_opening.py> <pipecat_engine.py>`.
Every `old` must occur exactly once; otherwise the build fails loudly, so a
Dograh upgrade that changes this code cannot silently undo the patch.
"""

import sys

REPLACEMENTS = [
    (
        "import",
        "from pipecat.services.google.tts import GoogleTTSService, GoogleTTSSettings\n",
        "from pipecat.services.google.tts import GoogleTTSService, GoogleTTSSettings\n"
        "from api.services.pipecat.voz_language import (\n"
        "    SpanishFirstAzureSTTService,\n"
        "    LanguageSwitchGoogleTTSService,\n"
        "    language_switch_voices,\n"
        "    parse_language_list,\n"
        ")\n",
    ),
    (
        "Azure STT branch",
        """    elif user_config.stt.provider == ServiceProviders.AZURE_SPEECH.value:
        region = getattr(user_config.stt, "region", None) or "eastus"
        return AzureSTTService(
            api_key=user_config.stt.api_key,
            region=region,
            settings=AzureSTTSettings(**configurable_settings),
            sample_rate=audio_config.transport_in_sample_rate,
        )
""",
        """    elif user_config.stt.provider == ServiceProviders.AZURE_SPEECH.value:
        region = getattr(user_config.stt, "region", None) or "eastus"
        lid_languages = parse_language_list(getattr(user_config.stt, "language", None))
        if lid_languages:
            return SpanishFirstAzureSTTService(
                languages=lid_languages,
                api_key=user_config.stt.api_key,
                region=region,
                settings=AzureSTTSettings(language=lid_languages[0]),
                sample_rate=audio_config.transport_in_sample_rate,
            )
        return AzureSTTService(
            api_key=user_config.stt.api_key,
            region=region,
            settings=AzureSTTSettings(**configurable_settings),
            sample_rate=audio_config.transport_in_sample_rate,
        )
""",
    ),
    (
        "Google TTS branch",
        """        return GoogleTTSService(
            credentials=credentials,
            location=location,
            settings=GoogleTTSSettings(**settings_kwargs),
            skip_text_types=["recording_router", "recording"],
            silence_time_s=1.0,
        )
""",
        """        switch_voices = None
        if user_config.stt.provider == ServiceProviders.AZURE_SPEECH.value:
            switch_voices = language_switch_voices(
                parse_language_list(getattr(user_config.stt, "language", None)), voice
            )
        if switch_voices:
            return LanguageSwitchGoogleTTSService(
                voices=switch_voices,
                credentials=credentials,
                location=location,
                settings=GoogleTTSSettings(**settings_kwargs),
                skip_text_types=["recording_router", "recording"],
                silence_time_s=1.0,
            )
        return GoogleTTSService(
            credentials=credentials,
            location=location,
            settings=GoogleTTSSettings(**settings_kwargs),
            skip_text_types=["recording_router", "recording"],
            silence_time_s=1.0,
        )
""",
    ),
    (
        "OpenRouter realtime branch",
        """    elif provider == ServiceProviders.OPENAI_REALTIME.value:
        from api.services.pipecat.realtime.openai_realtime import (
            DograhOpenAIRealtimeLLMService,
        )
""",
        """    elif provider == ServiceProviders.OPENAI_REALTIME.value and "/" in (model or ""):
        # voz: an OpenRouter id (google/gemini-3.8-live) on the customer's OpenRouter key.
        # No input transcription: OpenRouter refuses it for Gemini Live. See voz_openrouter.py.
        from api.services.pipecat.voz_openrouter import OpenRouterRealtimeLLMService
        from pipecat.services.openai.realtime.events import (
            AudioConfiguration,
            AudioInput,
            AudioOutput,
            SessionProperties,
        )

        if not (api_key or "").startswith("sk-or-"):
            # Never send another provider's key (an OpenAI one) to openrouter.ai.
            raise ValueError("an OpenRouter realtime model needs an OpenRouter key (sk-or-...) on its connection")
        return OpenRouterRealtimeLLMService(
            api_key=api_key,
            settings=OpenRouterRealtimeLLMService.Settings(
                model=model,
                session_properties=SessionProperties(
                    audio=AudioConfiguration(
                        input=AudioInput(transcription=None),
                        output=AudioOutput(voice=voice or "Kore"),
                    ),
                ),
            ),
        )
    elif provider == ServiceProviders.OPENAI_REALTIME.value:
        from api.services.pipecat.realtime.openai_realtime import (
            DograhOpenAIRealtimeLLMService,
        )
""",
    ),
]

RUN_PIPELINE_REPLACEMENTS = [
    (
        "region greeting",
        """    # Use the actual run ID even if persisted context contains a stale value.
    merged_call_context_vars["workflow_run_id"] = workflow_run_id""",
        """    # Use the actual run ID even if persisted context contains a stale value.
    merged_call_context_vars["workflow_run_id"] = workflow_run_id

    # voz: callers from countries that do not speak Spanish are greeted in English.
    from api.services.pipecat.voz_region import region_greeting_vars

    merged_call_context_vars.update(
        region_greeting_vars(merged_call_context_vars, workflow_run.definition.workflow_json)
    )""",
    ),
]


EVENT_HANDLERS_REPLACEMENTS = [
    (
        "OpenRouter ringer",
        """            greeting = engine.get_start_greeting()
            recorded = greeting and greeting[0] in {"audio", "audio_recording_id"}""",
        """            # voz: OpenRouter takes 2-4 s to open its socket; ring instead of leaving silence.
            llm = engine.active_agent.llm
            if getattr(llm, "wait_until_socket_open", None) and not llm.socket_open:
                hold = HoldAudio(
                    sample_rate=engine.hold_audio_sample_rate,
                    queue_frame=transport.output().queue_frame,
                    name=f"openrouter-ringer:{workflow_run_id}",
                )
                hold.start()
                try:
                    await llm.wait_until_socket_open(timeout=8.0)
                finally:
                    await hold.stop()
                if engine.is_call_disposed():
                    return
            greeting = engine.get_start_greeting()
            recorded = greeting and greeting[0] in {"audio", "audio_recording_id"}""",
    ),
]


# Seconds of held caller audio replayed once a protected greeting has played.
OPENING_AUDIO_KEEP_SECONDS = 1.0

CALL_OPENING_REPLACEMENTS = [
    (
        "opening replay keeps recent audio",
        """    async def release(self) -> None:
        async with self._lock:
            while self._frames and not self._closed:""",
        """    async def release(self, keep_audio_seconds: float | None = None) -> None:
        async with self._lock:
            if keep_audio_seconds is not None:
                # voz: keep only the newest audio; every held frame was recorded on arrival.
                kept, budget = deque(), keep_audio_seconds
                for frame, direction in reversed(self._frames):
                    if isinstance(frame, InputAudioRawFrame):
                        if budget <= 0:
                            continue
                        budget -= len(frame.audio) / (
                            frame.sample_rate * frame.num_channels * 2
                        )
                    kept.appendleft((frame, direction))
                self._frames = kept
            while self._frames and not self._closed:""",
    ),
]

PIPECAT_ENGINE_REPLACEMENTS = [
    (
        "protected greeting replays recent audio only",
        """            if speech is not None and not speech.allow_interrupt:
                await speech.wait()
            if not self.is_call_disposed():
                await gate.release()""",
        f"""            keep_audio_seconds = None
            if speech is not None and not speech.allow_interrupt:
                await speech.wait()
                # voz: replaying the whole protected greeting (~12 s of caller audio) held the
                # caller's first words 2-8 s behind it (calls 52-65, 2026-12-19).
                keep_audio_seconds = {OPENING_AUDIO_KEEP_SECONDS}
            if not self.is_call_disposed():
                await gate.release(keep_audio_seconds=keep_audio_seconds)""",
    ),
]


def apply(path: str, replacements, label: str) -> None:
    with open(path, encoding="utf-8") as f:
        source = f.read()
    for name, old, new in replacements:
        occurrences = source.count(old)
        if occurrences != 1:
            print(f"{name} replacement matched {occurrences} times; expected exactly once")
            sys.exit(1)
        source = source.replace(old, new)
    with open(path, "w", encoding="utf-8") as f:
        f.write(source)
    print(f"patched {label}")


def main() -> None:
    apply(sys.argv[1], REPLACEMENTS, "service_factory.py")
    apply(sys.argv[2], RUN_PIPELINE_REPLACEMENTS, "run_pipeline.py")
    apply(sys.argv[3], EVENT_HANDLERS_REPLACEMENTS, "event_handlers.py")
    apply(sys.argv[4], CALL_OPENING_REPLACEMENTS, "call_opening.py")
    apply(sys.argv[5], PIPECAT_ENGINE_REPLACEMENTS, "pipecat_engine.py")


if __name__ == "__main__":
    main()
