FROM debian:trixie-slim AS toolchain

ARG BLOOD_VERSION=0.0.19
ARG BLOOD_SHA256=1ed9c1a22f26a5de04901a0cd2ac4e5dc86fc74dc1151231d30cc01f88a1b9c8

ADD --checksum=sha256:$BLOOD_SHA256 \
    https://github.com/anomalyco/blood/releases/download/v$BLOOD_VERSION/blood-$BLOOD_VERSION-linux-x86_64.tar.gz \
    /tmp/blood.tar.gz
RUN mkdir /blood && tar -xzf /tmp/blood.tar.gz -C /blood

# Everything that does not depend on the source. Build it once and push it, and a machine with an
# empty cache can pull it instead: see "Building" in ../README.md.
FROM debian:trixie-slim AS builder

RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates clang git lld \
    && rm -rf /var/lib/apt/lists/*

COPY --from=toolchain /blood /opt/blood

ENV PATH="/opt/blood:$PATH"

FROM builder AS build

WORKDIR /src

COPY package.blood package.lock *.blood ./
# /src/.blood holds the fetched packages and what the compiler already checked, and
# /root/.cache/blood the compiled objects. An empty mount only makes the build slower.
RUN --mount=type=cache,id=knowledge-blood-store,target=/src/.blood,sharing=locked \
    --mount=type=cache,id=knowledge-blood-objects,target=/root/.cache/blood,sharing=locked \
    blood pkg fetch && blood test && blood build knowledge.main -o /knowledge

# The binary needs glibc and nothing else.
FROM busybox:1.37-glibc

COPY --from=build /knowledge /knowledge

EXPOSE 8012

ENTRYPOINT ["/knowledge"]
