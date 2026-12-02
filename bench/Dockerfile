FROM debian:trixie-slim AS base
RUN apt-get update \
 && apt-get install -y --no-install-recommends hyperfine \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -m 1777 /work
ENV HOME=/work MAGICK_THREAD_LIMIT=1
WORKDIR /work

FROM base AS image
RUN apt-get update \
 && apt-get install -y --no-install-recommends imagemagick \
      libheif-plugin-libde265 libheif-plugin-dav1d libheif-plugin-aomenc \
 && rm -rf /var/lib/apt/lists/*

FROM base AS av
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

FROM base AS doc
RUN apt-get update \
 && apt-get install -y --no-install-recommends libreoffice-writer-nogui \
      fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea fonts-dejavu-core \
      python3-uno python3-pip \
 && pip install --no-cache-dir --break-system-packages unoserver==3.7 \
 && rm -rf /var/lib/apt/lists/*
