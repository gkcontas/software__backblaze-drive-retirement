# === BEGIN realm base (do not edit) ===
FROM --platform=linux/amd64 ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        ca-certificates curl git patch ripgrep fd-find jq \
        python3 python3-pytest \
 && rm -rf /var/lib/apt/lists/* \
 && ln -sf /usr/bin/fdfind /usr/local/bin/fd

RUN mkdir -p /app /logs/verifier
# === END realm base ===

RUN printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d \
 && apt-get update \
 && apt-get install -y --no-install-recommends postgresql-16 postgresql-client-16 \
 && rm -rf /var/lib/apt/lists/*

COPY data/ /app/data/
COPY db/ /opt/retirement/db/
COPY consumer/ /opt/retirement/

RUN useradd --create-home --shell /bin/bash agent \
 && install -d -o agent -g agent /app/submission /app/output \
 && chmod 0755 /opt/retirement/report /opt/retirement/db/service \
 && bash /opt/retirement/db/build-db

ENV PGHOST=/run/retirement PGDATABASE=retirement
HEALTHCHECK --interval=2s --timeout=3s --start-period=10s CMD runuser -u agent -- psql -XAtqc 'SELECT 1 FROM legacy.policy' || exit 1
