FROM alpine:3.23 AS build

RUN apk add --no-cache g++ cmake make libpq-dev rabbitmq-c-dev nlohmann-json

WORKDIR /src

COPY CMakeLists.txt ./
COPY src ./src
COPY tests ./tests
RUN cmake -B build && cmake --build build -j && ctest --test-dir build --output-on-failure \
    && strip build/knowledge

FROM alpine:3.23

RUN apk add --no-cache libpq rabbitmq-c libstdc++

COPY --from=build /src/build/knowledge /knowledge

EXPOSE 8012

ENTRYPOINT ["/knowledge"]
