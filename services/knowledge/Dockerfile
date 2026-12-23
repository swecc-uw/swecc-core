FROM golang:1.26-alpine AS build

WORKDIR /src

COPY go.mod go.sum ./
RUN go mod download

COPY . .
RUN --mount=type=cache,target=/root/.cache/go-build \
    CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /knowledge .

# The binary is static and carries its migrations, so the image holds nothing else.
FROM scratch

COPY --from=build /knowledge /knowledge

USER 65534:65534
EXPOSE 8012

ENTRYPOINT ["/knowledge"]
