FROM ubuntu:24.04@sha256:c279a739b31ead4ebc3e9ce04937eb8b612799b52c26133eb3b4a056d08c31a6

USER root

ENV DEBIAN_FRONTEND=noninteractive \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN set -eu; \
    printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d; \
    sources=/etc/apt/sources.list.d/ubuntu.sources; \
    release_sha=cdb2f31d809f589719a53c6ad15f255b27569c4059542ada282aaa21b8e164b0; \
    set -- python3=3.12.3-0ubuntu1 python3-pytest=7.4.4-1 \
           python3-scipy=1.11.4-6build1 python3-numpy=1:1.26.4+ds-6ubuntu1 \
           util-linux=2.39.3-9ubuntu6 postgresql-16=16.2-1ubuntu4 \
           postgresql-client-16=16.2-1ubuntu4; \
    rm -rf /var/lib/apt/lists/*; \
    printf 'Types: deb\nURIs: http://archive.ubuntu.com/ubuntu/\nSuites: noble\nComponents: main universe\nSigned-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n' > "$sources"; \
    apt-get -o Acquire::Languages=none -o Acquire::Retries=2 update --error-on=any; \
    printf '%s  %s\n' "$release_sha" /var/lib/apt/lists/archive.ubuntu.com_ubuntu_dists_noble_InRelease | sha256sum -c -; \
    apt-get install -y --no-install-recommends "$@"; \
    rm -rf /var/lib/apt/lists/*; \
    rm "$sources"

COPY data/ /app/data/
COPY db/ /opt/retirement/db/
COPY consumer/ /opt/retirement/
COPY test.sh test_scans.py test_outputs.py report_regressions.py /tests/

RUN install -d -o root -g root -m 0755 /logs/verifier \
 && chmod 0700 /tests \
 && useradd --create-home --shell /bin/bash agent \
 && chmod 0755 /opt/retirement/report /opt/retirement/db/service \
 && bash /opt/retirement/db/build-db

ENV PGHOST=/run/retirement PGDATABASE=retirement
