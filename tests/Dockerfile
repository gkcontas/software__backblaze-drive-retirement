FROM --platform=linux/amd64 ubuntu:24.04@sha256:c279a739b31ead4ebc3e9ce04937eb8b612799b52c26133eb3b4a056d08c31a6

USER root

ENV DEBIAN_FRONTEND=noninteractive \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN set -eu; \
    sources=/etc/apt/sources.list.d/ubuntu.sources; \
    snapshot=https://snapshot.ubuntu.com/ubuntu/20251101T000000Z/; \
    release_sha=cdb2f31d809f589719a53c6ad15f255b27569c4059542ada282aaa21b8e164b0; \
    set -- python3=3.12.3-0ubuntu1 python3-pytest=7.4.4-1 \
           python3-scipy=1.11.4-6build1 util-linux=2.39.3-9ubuntu6; \
    fetch_packages() { \
        uri="$1"; shift; \
        rm -rf /var/lib/apt/lists/* \
        && printf 'Types: deb\nURIs: %s\nSuites: noble\nComponents: main universe\nSigned-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n' "$uri" > "$sources" \
        && apt-get -o Acquire::Languages=none -o Acquire::https::Timeout=15 \
             -o Acquire::Retries=0 -o Acquire::https::snapshot.ubuntu.com::Verify-Peer=false update --error-on=any \
        && for index in /var/lib/apt/lists/*_InRelease; do \
             printf '%s  %s\n' "$release_sha" "$index" | sha256sum -c - || return 1; \
           done \
        && apt-get -o Acquire::https::Timeout=15 -o Acquire::Retries=0 \
             -o Acquire::https::snapshot.ubuntu.com::Verify-Peer=false install -y --download-only --no-install-recommends "$@"; \
    }; \
    fetch_packages "$snapshot" "$@" || fetch_packages http://archive.ubuntu.com/ubuntu/ "$@"; \
    apt-get install -y --no-download --no-install-recommends "$@"; \
    rm -rf /var/lib/apt/lists/*; \
    rm "$sources"

COPY data/ /app/data/
COPY test.sh test_outputs.py /tests/

RUN install -d -o root -g root -m 0755 /logs/verifier \
 && install -d -o root -g root -m 0700 /tests
