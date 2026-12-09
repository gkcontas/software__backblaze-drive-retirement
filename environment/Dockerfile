FROM FROM --platform=linux/amd64 ubuntu:24.04@sha256:c279a739b31ead4ebc3e9ce04937eb8b612799b52c26133eb3b4a056d08c31a6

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

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-scipy \
 && rm -rf /var/lib/apt/lists/*

COPY data/ /app/data/

RUN useradd --create-home --shell /bin/bash agent \
 && install -d -o agent -g agent /app/submission /app/output
