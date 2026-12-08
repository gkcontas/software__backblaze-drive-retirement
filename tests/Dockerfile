FROM --platform=linux/amd64 ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-pytest python3-scipy util-linux \
 && rm -rf /var/lib/apt/lists/*

COPY data/ /app/data/
COPY test.sh test_outputs.py /tests/

RUN mkdir -p /logs/verifier \
 && chmod 0700 /tests
