FROM ocaml/opam:alpine-3.22-ocaml-5.4 AS build

# opam-repository commit the lock file was resolved against.
ARG OPAM_REPOSITORY=b9ef49c3e5040522afd4ba1322094ad37852716e

# conf-postgresql asks Alpine for a package it no longer ships, so the system
# libraries are installed here and opam is told not to look for them.
RUN sudo apk add --no-cache libpq-dev gmp-dev \
    && sudo ln -sf /usr/bin/opam-2.5 /usr/bin/opam \
    && git -C ~/opam-repository fetch -q origin "$OPAM_REPOSITORY" \
    && git -C ~/opam-repository reset -q --hard FETCH_HEAD \
    && opam update -q

WORKDIR /home/opam/src

COPY --chown=opam knowledge.opam knowledge.opam.locked ./
RUN opam install --yes --deps-only --with-test --locked --no-depexts .

COPY --chown=opam . .
RUN opam exec -- dune build --profile release @install @runtest \
    && strip -o knowledge _build/default/bin/main.exe

FROM alpine:3.22

RUN apk add --no-cache libpq gmp

COPY --from=build /home/opam/src/knowledge /knowledge

EXPOSE 8012

ENTRYPOINT ["/knowledge"]
