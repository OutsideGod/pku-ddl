# syntax=docker/dockerfile:1
#
# pku-ddl together with pku3b, built from source.
#
#   docker build -t pku-ddl .
#
# Build pku3b from a local checkout instead of cloning it:
#
#   docker build --build-context pku3b-src=../pku3b -t pku-ddl .

# pku-ddl needs `pku3b a ls --json` and `pku3b init --password-stdin`.
ARG PKU3B_GIT=https://github.com/OutsideGod/pku3b.git
ARG PKU3B_REF=pku-ddl

FROM alpine/git:latest AS pku3b-git
ARG PKU3B_GIT
ARG PKU3B_REF
RUN git clone --depth 1 --branch "$PKU3B_REF" "$PKU3B_GIT" /src

FROM scratch AS pku3b-src
COPY --from=pku3b-git /src /

# Debian trixie (glibc 2.41) here and below, so that pku3b release binaries,
# which pku-ddl may download as updates, also run in this image.
FROM rust:1-slim-trixie AS pku3b
RUN apt-get update \
 && apt-get install -y --no-install-recommends pkg-config libssl-dev \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY --from=pku3b-src / .
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/src/target \
    cargo build --release --locked \
 && cp target/release/pku3b /usr/local/bin/pku3b

FROM python:3.12-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install . && rm -rf /app/src
COPY --from=pku3b /usr/local/bin/pku3b /usr/local/bin/pku3b

RUN useradd --uid 1000 --create-home --home-dir /home/pku pku \
 && mkdir /data && chown pku:pku /data
USER pku

# Everything that must survive an upgrade lives in /data: settings, the
# pku3b login, its cache, and pku3b updates (/data/bin, used before the
# bundled /usr/local/bin/pku3b).
ENV PKU_DDL_HOST=0.0.0.0 PKU_DDL_PORT=8080 PKU_DDL_DATA_DIR=/data \
    PKU3B_CONFIG=/data/pku3b/cfg.toml PKU3B_CACHE_DIR=/data/pku3b/cache
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=1m --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/healthz', timeout=4)"
CMD ["pku-ddl"]
