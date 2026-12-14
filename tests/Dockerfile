FROM postgres:16-alpine@sha256:f2f98726820d0342055351c6e9d36e705f5bfffb3dd53ff556325114b08afb6d AS roots

FROM ubuntu:24.04@sha256:c279a739b31ead4ebc3e9ce04937eb8b612799b52c26133eb3b4a056d08c31a6 AS packages

COPY --from=roots /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt

ENV DEBIAN_FRONTEND=noninteractive \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN set -eu; \
    printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d; \
    sources=/etc/apt/sources.list.d/ubuntu.sources; \
    rm -rf /var/lib/apt/lists/*; \
    printf 'Types: deb\nURIs: https://snapshot.ubuntu.com/ubuntu/20261201T000000Z/\nSuites: noble noble-updates\nComponents: main universe\nSigned-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n' > "$sources"; \
    apt-get -o Acquire::Languages=none -o Acquire::Retries=5 -o Acquire::https::Verify-Peer=true -o Acquire::https::Verify-Host=true update --error-on=any; \
    apt-get -o Acquire::https::Verify-Peer=true -o Acquire::https::Verify-Host=true \
        -o Acquire::Retries=5 install -y --no-install-recommends \
        python3 python3-pytest python3-scipy python3-numpy postgresql-16 postgresql-client-16; \
    rm -rf /var/lib/apt/lists/* "$sources"; \
    dpkg-query -W -f='${db:Status-Status}\t${binary:Package}=${Version}\n' > /tmp/installed; \
    awk '$1 == "installed" {print $2}' /tmp/installed | LC_ALL=C sort > /tmp/packages.actual; \
    rm /tmp/installed

FROM packages
COPY packages.lock /opt/retirement/packages.lock
RUN diff -u /opt/retirement/packages.lock /tmp/packages.actual && rm /tmp/packages.actual

COPY data/ /app/data/
COPY db/ /opt/retirement/db/
COPY consumer/ /opt/retirement/
COPY test.sh test_scans.py test_outputs.py report_regressions.py conftest.py /tests/

RUN useradd --create-home --shell /bin/bash agent \
 && install -d -o agent -g agent /logs/verifier \
 && install -d -m 0755 -o agent -g agent /logs/artifacts/workspace \
 && chmod 0755 /tests \
 && install -d -m 0700 -o postgres -g postgres /var/lib/retirement \
 && install -d -m 0755 -o postgres -g postgres /run/retirement \
 && chmod 0755 /opt/retirement/report /opt/retirement/db/service

USER postgres
RUN bash /opt/retirement/db/build-db
ENV PGHOST=/run/retirement PGDATABASE=retirement
HEALTHCHECK --interval=2s --timeout=3s --start-period=10s CMD psql -XAtqc 'SELECT 1 FROM legacy.policy'
ENTRYPOINT ["/opt/retirement/db/service"]
CMD ["sleep", "infinity"]
