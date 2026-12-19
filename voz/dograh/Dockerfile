# Dograh API with an automatic Spanish/English switch (Azure listens in Spanish first and
# switches on the transcript, Google Chirp 3 HD voice chosen per sentence). Off unless the Azure STT language
# in the Dograh UI is a comma list such as "es-ES,en-US". Callers from countries that do not
# speak Spanish are greeted in English. Realtime models with an OpenRouter id run on OpenRouter
# (voz_openrouter.py). After a protected greeting only the last second of the caller's held
# audio is replayed (patch_factory.py). See voz/README.md.
FROM dograhai/dograh-api:1.53.0
USER root
COPY voz_langdetect.py voz_language.py voz_region.py voz_openrouter.py /app/api/services/pipecat/
COPY patch_factory.py /tmp/patch_factory.py
RUN python3 /tmp/patch_factory.py /app/api/services/pipecat/service_factory.py /app/api/services/pipecat/run_pipeline.py \
    /app/api/services/pipecat/event_handlers.py /app/api/services/pipecat/call_opening.py \
    /app/api/services/workflow/pipecat_engine.py \
 && python3 -m py_compile /app/api/services/pipecat/service_factory.py \
    /app/api/services/pipecat/run_pipeline.py /app/api/services/pipecat/event_handlers.py /app/api/services/pipecat/voz_region.py \
    /app/api/services/pipecat/call_opening.py /app/api/services/workflow/pipecat_engine.py \
    /app/api/services/pipecat/voz_language.py /app/api/services/pipecat/voz_langdetect.py \
    /app/api/services/pipecat/voz_openrouter.py \
 && chown 999:999 /app/api/services/pipecat/voz_openrouter.py /app/api/services/pipecat/voz_langdetect.py /app/api/services/pipecat/voz_language.py \
    /app/api/services/pipecat/voz_region.py /app/api/services/pipecat/service_factory.py \
    /app/api/services/pipecat/run_pipeline.py /app/api/services/pipecat/event_handlers.py \
    /app/api/services/pipecat/call_opening.py /app/api/services/workflow/pipecat_engine.py
USER dograh
