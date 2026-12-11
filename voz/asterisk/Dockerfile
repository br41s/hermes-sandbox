# Asterisk 22.12.0 built from source with the modules Dograh needs:
# chan_websocket, res_websocket_client, ARI (res_ari/res_stasis) and PJSIP.
#
# Two stages: the builder compiles into /usr (default prefix); the final image
# carries the binaries, modules and runtime libraries only.

FROM debian:trixie-slim AS builder

ARG ASTERISK_VERSION=22.12.0
ARG ASTERISK_SHA256=f8b2ba98aac6c4ff3376bc0a2868bea6ed577ca684efb7ec739ae6e8ce6e35e2

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        pkg-config \
        wget \
        libedit-dev \
        libjansson-dev \
        libncurses-dev \
        libsqlite3-dev \
        libsrtp2-dev \
        libssl-dev \
        libxml2-dev \
        uuid-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /usr/src/asterisk

# The checksum check aborts the build on any mismatch.
RUN wget -q "https://downloads.asterisk.org/pub/telephony/asterisk/releases/asterisk-${ASTERISK_VERSION}.tar.gz" \
    && echo "${ASTERISK_SHA256}  asterisk-${ASTERISK_VERSION}.tar.gz" | sha256sum -c - \
    && tar -xzf "asterisk-${ASTERISK_VERSION}.tar.gz" --strip-components=1 \
    && rm "asterisk-${ASTERISK_VERSION}.tar.gz"

# Non-interactive menuselect: enable only what the Dograh ARI integration
# needs and skip every sound package (no MOH, no core/extra prompts — the
# Phase 0 fallback is a plain Hangup and needs no audio files).
RUN ./configure --with-pjproject-bundled --with-jansson-bundled \
    && make menuselect.makeopts \
    && menuselect/menuselect \
        --enable chan_websocket \
        --enable res_websocket_client \
        --enable res_ari \
        --enable res_stasis \
        --enable chan_pjsip \
        --enable res_pjsip_outbound_registration \
        --enable res_pjsip_endpoint_identifier_ip \
        --enable codec_ulaw \
        --enable codec_alaw \
        --disable-category MENUSELECT_CORE_SOUNDS \
        --disable-category MENUSELECT_EXTRA_SOUNDS \
        --disable-category MENUSELECT_MOH \
        menuselect.makeopts \
    && make -j"$(nproc)" \
    && make install


FROM debian:trixie-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        gettext-base \
        libedit2 \
        libjansson4 \
        libncursesw6 \
        libsqlite3-0 \
        libsrtp2-1 \
        libssl3t64 \
        libuuid1 \
        libxml2 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /usr/lib/asterisk /usr/lib/asterisk
COPY --from=builder /usr/sbin/asterisk /usr/sbin/asterisk
# Bundled pjproject is installed as libasteriskpj.so*; it lives outside the
# modules directory and must be present for the binary to start.
COPY --from=builder /usr/lib/libasterisk* /usr/lib/
COPY --from=builder /var/lib/asterisk /var/lib/asterisk

RUN groupadd --system asterisk \
    && useradd --system --gid asterisk --home-dir /var/lib/asterisk --shell /usr/sbin/nologin asterisk \
    && mkdir -p /usr/share/asterisk /var/spool/asterisk /var/log/asterisk /var/run/asterisk /etc/asterisk \
    && chown -R asterisk:asterisk /var/lib/asterisk /var/spool/asterisk /var/log/asterisk /var/run/asterisk /etc/asterisk

COPY --chown=asterisk:asterisk templates/ /etc/asterisk/templates/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 0755 /usr/local/bin/entrypoint.sh

USER asterisk

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
# Already running as the asterisk user, so -U/-G are unnecessary.
CMD ["asterisk", "-f", "-vvv"]
