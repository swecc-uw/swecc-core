FROM debian:trixie-slim AS toolchain

ARG BLOOD_VERSION=0.0.19
ARG BLOOD_SHA256=1ed9c1a22f26a5de04901a0cd2ac4e5dc86fc74dc1151231d30cc01f88a1b9c8

ADD --checksum=sha256:$BLOOD_SHA256 \
    https://github.com/anomalyco/blood/releases/download/v$BLOOD_VERSION/blood-$BLOOD_VERSION-linux-x86_64.tar.gz \
    /tmp/blood.tar.gz
RUN mkdir /blood && tar -xzf /tmp/blood.tar.gz -C /blood

FROM debian:trixie-slim AS build

RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates clang git lld

COPY --from=toolchain /blood /opt/blood

WORKDIR /src

COPY package.blood package.lock ./
RUN /opt/blood/blood pkg fetch

COPY *.blood ./
RUN /opt/blood/blood test && /opt/blood/blood build knowledge.main -o /knowledge

# The binary needs glibc and nothing else.
FROM busybox:1.37-glibc

COPY --from=build /knowledge /knowledge

EXPOSE 8012

ENTRYPOINT ["/knowledge"]
