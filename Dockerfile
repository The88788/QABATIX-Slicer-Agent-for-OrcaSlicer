# QABATIX Slicer Agent for OrcaSlicer — образ для сервера Ubuntu.

# Системные профили OrcaSlicer в JSON. В сборке (AppImage) они упакованы в .opc, поэтому берутся
# из исходников OrcaSlicer по тегу той же версии, что и AppImage: только файлы *.json.
FROM ubuntu:24.04 AS profiles
ARG ORCA_URL
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN set -e; \
    TAG=$(echo "$ORCA_URL" | sed -nE 's#.*/releases/download/([^/]+)/.*#\1#p'); \
    [ -n "$TAG" ] || { echo "Не удалось определить версию OrcaSlicer из ORCA_URL"; exit 1; }; \
    git clone --quiet --depth 1 --filter=blob:none --no-checkout --branch "$TAG" \
        https://github.com/OrcaSlicer/OrcaSlicer.git /src \
    && cd /src \
    && git sparse-checkout set --no-cone '/resources/profiles/**/*.json' \
    && git checkout --quiet \
    && find resources/profiles -type f ! -name '*.json' -delete \
    && mkdir -p /out && cp -r resources/profiles /out/profiles \
    && echo "$TAG" > /out/profiles/ORCA_TAG \
    && test -d /out/profiles/Anycubic/machine

FROM ubuntu:24.04

# Ссылка на AppImage OrcaSlicer для Ubuntu 24.04 (последняя стабильная версия),
# https://github.com/OrcaSlicer/OrcaSlicer/releases — задаётся в .env (ORCA_URL).
ARG ORCA_URL
ARG ORCA_SHA256=""

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    HOME=/var/lib/qabatix-slicer/home \
    LIBGL_ALWAYS_SOFTWARE=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl python3 \
        xvfb xauth \
        libgtk-3-0t64 libwebkit2gtk-4.1-0 \
        libgl1 libegl1 libglu1-mesa libgl1-mesa-dri libosmesa6 \
        libgstreamer1.0-0 libgstreamer-plugins-base1.0-0 \
        libdbus-1-3 libsecret-1-0 fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# OrcaSlicer: AppImage распаковывается (FUSE в контейнере недоступен).
RUN test -n "$ORCA_URL" || (echo "Укажите ORCA_URL (ссылка на AppImage OrcaSlicer) в .env" && exit 1) \
    && curl -fL --retry 3 -o /tmp/orca.AppImage "$ORCA_URL" \
    && if [ -n "$ORCA_SHA256" ]; then echo "$ORCA_SHA256  /tmp/orca.AppImage" | sha256sum -c -; fi \
    && chmod +x /tmp/orca.AppImage \
    && cd /tmp && ./orca.AppImage --appimage-extract >/dev/null \
    && mv /tmp/squashfs-root /opt/orcaslicer \
    && rm /tmp/orca.AppImage \
    && chown -R root:root /opt/orcaslicer \
    && chmod -R u=rwX,go=rX /opt/orcaslicer

COPY --from=profiles /out/profiles /opt/orcaslicer-profiles

# Агент — только стандартная библиотека Python, установка не нужна.
COPY qabatix_slicer /opt/qabatix-slicer/qabatix_slicer

RUN groupadd --system --gid 10001 qabatix-slicer \
    && useradd --system --uid 10001 --gid 10001 --home-dir /var/lib/qabatix-slicer/home --shell /usr/sbin/nologin qabatix-slicer \
    && mkdir -p /var/lib/qabatix-slicer/home /var/lib/qabatix-slicer/work /etc/qabatix-slicer \
    && chown -R qabatix-slicer:qabatix-slicer /var/lib/qabatix-slicer

USER qabatix-slicer
WORKDIR /opt/qabatix-slicer
ENV PYTHONPATH=/opt/qabatix-slicer
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s \
    CMD python3 -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=4).status==200 else 1)"
ENTRYPOINT ["python3", "-m", "qabatix_slicer"]
CMD ["--config", "/etc/qabatix-slicer/config.toml"]
