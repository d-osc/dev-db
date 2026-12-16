# syntax=docker/dockerfile:1
# Build on the target platform so the native DevLang compiler and TLS ABI match.
#   docker build -t devdb .                         native platform
#   docker buildx build --platform linux/amd64,linux/arm64 -t IMAGE --push .
FROM scratch AS devlang-amd64
ADD --checksum=sha256:060d3c3b6d5030637930fee2f018611c7d3747fab1c13bd65446d7c733219659 https://github.com/d-osc/DevLang/releases/download/v0.5.5/devlang-d-v0.5.5-linux-x86_64.tar.gz /d.tar.gz
FROM scratch AS devlang-arm64
ADD --checksum=sha256:2a3bf7c5505f4125f778cf5ab8ef346a2a9535f4b1714bb80aa3177ced1d7e32 https://github.com/d-osc/DevLang/releases/download/v0.5.5/devlang-d-v0.5.5-linux-arm64.tar.gz /d.tar.gz
FROM devlang-${TARGETARCH} AS toolchain

FROM ubuntu:24.04 AS build
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates clang lld gcc libssl-dev \
    && rm -rf /var/lib/apt/lists/*
COPY --from=toolchain /d.tar.gz /tmp/
RUN mkdir /opt/devlang && tar -xzf /tmp/d.tar.gz --strip-components=1 -C /opt/devlang \
    && chmod +x /opt/devlang/d
ENV PATH="/opt/devlang:${PATH}"
WORKDIR /work
COPY build.sh ./
COPY src/ ./src/
RUN bash build.sh && bin/devdb version && ldd bin/devdb | grep -q 'libssl.so.3'

FROM ubuntu:24.04 AS runtime
ARG DEVDB_VERSION=0.1.0
LABEL org.opencontainers.image.source="https://github.com/d-osc/dev-db" \
      org.opencontainers.image.title="DevDB" \
      org.opencontainers.image.description="Realtime document database written in DevLang" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${DEVDB_VERSION}"
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build --chmod=0755 /work/bin/devdb /usr/local/bin/devdb
RUN mkdir -p /data && chown 10001:10001 /data && devdb version
USER 10001:10001
WORKDIR /data
EXPOSE 7070
# The default command matches compose.yaml: 1 CPU, 1 GiB of RAM. DevDB turns writes away with
# "memory limit exceeded" before the heap or RSS limit, so the container is not OOM-killed.
HEALTHCHECK --interval=15s --timeout=4s --start-period=30s --retries=3 \
  CMD ["bash", "-ec", "exec 3<>/dev/tcp/127.0.0.1/7070; printf 'GET /health HTTP/1.1\\r\\nHost: localhost\\r\\nConnection: close\\r\\n\\r\\n' >&3; read -r proto status rest <&3; test \"$status\" = 200"]
ENTRYPOINT ["/usr/local/bin/devdb"]
CMD ["serve", "--host", "0.0.0.0", "--data", "/data", "--workers", "1", "--query-threads", "0", "--query-memory-mb", "64", "--max-memory-mb", "704", "--max-rss-mb", "832", "--sync", "always"]
