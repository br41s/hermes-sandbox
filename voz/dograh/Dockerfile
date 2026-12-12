# Dograh API with an automatic Spanish/English switch (Azure continuous language ID for
# listening, Google Chirp 3 HD voice chosen per sentence). Off unless the Azure STT language
# in the Dograh UI is a comma list such as "es-ES,en-US". See voz/README.md.
FROM dograhai/dograh-api:1.53.0
USER root
COPY voz_langdetect.py voz_language.py /app/api/services/pipecat/
COPY patch_factory.py /tmp/patch_factory.py
RUN python3 /tmp/patch_factory.py /app/api/services/pipecat/service_factory.py \
 && python3 -m py_compile /app/api/services/pipecat/service_factory.py \
    /app/api/services/pipecat/voz_language.py /app/api/services/pipecat/voz_langdetect.py \
 && chown 999:999 /app/api/services/pipecat/voz_langdetect.py /app/api/services/pipecat/voz_language.py \
    /app/api/services/pipecat/service_factory.py
USER dograh
