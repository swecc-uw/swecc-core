FROM mcr.microsoft.com/dotnet/sdk:10.0-alpine3.25-aot AS build

WORKDIR /src

COPY Directory.Build.props ./
COPY src/Knowledge/Knowledge.csproj src/Knowledge/packages.lock.json src/Knowledge/
RUN dotnet restore src/Knowledge --runtime linux-musl-x64 --locked-mode

COPY src/Knowledge src/Knowledge/
RUN dotnet publish src/Knowledge --no-restore --configuration Release --runtime linux-musl-x64 --output /out

# The native binary needs nothing but musl, so plain Alpine is enough.
FROM alpine:3.25

COPY --from=build /out/Knowledge /knowledge

EXPOSE 8012

ENTRYPOINT ["/knowledge"]
