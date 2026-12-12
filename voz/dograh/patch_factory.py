"""Build-time patch of Dograh's service_factory.py.

Run during `docker build`: `python3 patch_factory.py /app/api/services/pipecat/service_factory.py`.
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
]


def main() -> None:
    path = sys.argv[1]
    with open(path, encoding="utf-8") as f:
        source = f.read()
    for name, old, new in REPLACEMENTS:
        occurrences = source.count(old)
        if occurrences != 1:
            print(f"{name} replacement matched {occurrences} times; expected exactly once")
            sys.exit(1)
        source = source.replace(old, new)
    with open(path, "w", encoding="utf-8") as f:
        f.write(source)
    print("patched service_factory.py")


if __name__ == "__main__":
    main()
