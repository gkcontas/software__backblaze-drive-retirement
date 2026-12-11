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
 && apt-get install -y --no-install-recommends \
        postgresql-16 postgresql-client-16 \
        gcc libc6-dev \
 && rm -rf /var/lib/apt/lists/*

COPY entrypoint.sh /opt/retirement/entrypoint.sh
COPY data/ /app/data/
COPY db/ /opt/retirement/db/
COPY consumer/ /opt/retirement/

RUN useradd --create-home --shell /bin/bash agent \
 && gcc -O2 -o /opt/retirement/db/start-native /opt/retirement/db/start-postgres.c \
 && rm /opt/retirement/db/start-postgres.c \
 && chown postgres:agent /opt/retirement/db/start-native \
 && chmod 4510 /opt/retirement/db/start-native \
  && install -d -o agent -g agent /app/submission /app/output \
  && chmod 0755 /opt/retirement/report /opt/retirement/db/service \
     /opt/retirement/entrypoint.sh \
     /opt/retirement/db/do-start \
  && bash /opt/retirement/db/build-db \
  && apt-get remove -y gcc libc6-dev \
  && apt-get autoremove -y \
  && rm -rf /var/lib/apt/lists/*

ENV PGHOST=/run/retirement PGDATABASE=retirement
HEALTHCHECK --interval=2s --timeout=3s --start-period=10s CMD if [ "$(id -u)" = 0 ]; then exec runuser -u agent -- psql -XAtqc 'SELECT 1 FROM legacy.policy'; else exec psql -XAtqc 'SELECT 1 FROM legacy.policy'; fi

ENTRYPOINT ["/opt/retirement/entrypoint.sh"]
CMD ["sleep", "infinity"]
