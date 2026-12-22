# Knowledge service prototypes

An experiment, not deployed code: `services/knowledge` rewritten in seven languages to see what
the Python service costs in memory, CPU and image size. Nothing here is built by CI or wired
into `s/lib.sh`, compose or the deploy workflows.

| Folder | What it is |
|---|---|
| `knowledge-go` | Go 1.25, `pgx` and `amqp091-go`, standard library HTTP. `go test ./...` |
| `knowledge-rust` | Rust 2024, `tokio`, `sqlx`, `lapin`, `axum`. `cargo test` |
| `knowledge-cpp` | C++23, `libpq`, `rabbitmq-c`, `nlohmann/json`, hand-written health endpoint. `ctest` |
| `knowledge-csharp` | .NET 10 Native AOT, `Npgsql`, `RabbitMQ.Client`, `HttpListener`. `dotnet test` |
| `knowledge-ocaml` | OCaml 5.4, `lwt`, `caqti`, `amqp-client`, `cohttp`. `dune test` |
| `knowledge-java` | Java 25 on a jlink-trimmed JVM, `amqp-client`, pgjdbc, Jackson. `mvn test` |
| `knowledge-blood` | [Blood](https://github.com/anomalyco/blood) 0.0.19, its own `pg` client, hand-written AMQP client and health endpoint. `blood test` |
| `knowledge-bench` | `bench.py`: runs an image, checks its behaviour, then measures it |

All seven prototypes cover everything the running service does: the six event types, the capture
policy, opt-out and opt-in, purge on leave, the same SQL, the same environment variables and
the same `/health` reply. They do not cover the Alembic migrations or the `app.admin` CLI,
which stay with the Python service, and they have unit tests for parsing and policy only.

## Results

Median of three rounds on a 4-core sandbox, each container limited to 256 MB, Postgres 13 and
RabbitMQ 3 on the same machine. The load is a burst of 21,500 events (creates, edits, deletes).

| | Python | Go | Rust | C++ | C# AOT | OCaml | Java | Blood |
|---|---|---|---|---|---|---|---|---|
| Memory, idle (resident, MB) | 60.7 | 2.2 | 0.8 | 0.9 | 3.5 | 5.0 | 39.0 | 0.6 |
| Memory, after the burst (MB) | 60.8 | 6.7 | 0.9 | 0.9 | 23.5 | 7.7 | 55.6 | 0.6 |
| Memory, peak charged to the limit (MB) | 64 to 109 | 8.6 | 4.7 | 7.1 | 33.7 | 11.1 | 73 to 119 | 4.4 |
| Image size (MB) | 307 | 14.9 | 7.2 | 18.2 | 27.8 | 23.5 | 144.5 | 9.6 |
| Startup until `/health` is ready (s) | 3.5 | 0.12 | 0.11 | 0.13 | 0.13 | 0.13 | 0.32 | 0.16 |
| Events per second | 500 | 1,916 | 1,766 | 2,419 | 1,555 | 2,205 | 2,264 | 2,377 |
| CPU per event (ms) | 1.63 | 0.25 | 0.25 | 0.08 | 0.45 | 0.13 | 0.26 | 0.08 |
| CPU while idle (ms per minute) | 85 | 8 | under 1 | 8 | 3 | under 1 | 26 | 6 |
| `docker stop` (s) | 10.1 | 0.08 | 0.07 | 1.05 | 0.08 | 0.09 | 0.09 | 0.11 |
| Clean image build (s, rough) | 15 | 25 | 115 | 16 | 38 | 180 | 64 | 38 |
| Lines of service code | 607 | 620 | 568 | 984 | 703 | 668 | 956 | 1,054 |
| Packages in the lock file | 41 | 15 | 261 | 3 system libraries | 9 | 109 | 19 | 3 |

Notes on reading these:

- The Python peak was 109 MB on the first run and 64 MB after, because the peak counts page
  cache and the first run reads every module from a cold disk.
- Python startup includes `alembic upgrade head`. The prototypes do not migrate.
- Throughput is bounded by one event at a time (prefetch 1) and two Postgres round trips per
  stored message, so Go and Rust land close together. A Discord server produces a few events
  a minute, so none of the three is anywhere near its limit.
- Python takes 10 s to stop because the image starts uvicorn through `sh -c`, which does not
  pass SIGTERM on, so Docker waits out its grace period and kills it.
- Python, Go and Rust were seen to reconnect after a RabbitMQ restart. Python gets that from
  `aio-pika`; every prototype carries its own reconnect loop. The restart was not tried on the
  C++, C#, OCaml and Java prototypes.
- Python, Go and Rust were measured in one session and the other four in a second one, each
  on an otherwise idle machine. Build times were taken while other builds were running.
- Blood was measured later (2026-12-22), alone and on another machine. One Python round there gave
  330 events per second and 2.2 ms of CPU per event, against 500 and 1.63 above, so that machine
  looks slower and Blood's speed is more likely understated than flattered. Memory and image size
  carry over better.
- Blood has no AMQP library. 411 of its lines are a client for just the parts of the protocol
  this service uses, tested only against RabbitMQ 3. Its clean build time leaves out downloading
  the 125 MB compiler.
- Blood calls itself early pre-alpha, with known gaps in its ownership checker and unaudited
  cryptography, which its Postgres login uses. It says not to use those in production.
- Blood was seen to reconnect after RabbitMQ closed its connection and after a Postgres restart.
- C++ takes a second to stop because its loops poll a stop flag once a second.
- The OCaml AMQP client has had no release for years and needed workarounds to survive a
  dropped connection. Zig was started and dropped: it has no maintained Postgres or AMQP
  client, so everything went through translated C headers.

## Building the Blood image faster

Times in seconds on one 4-core sandbox (2026-12-22), with base images already pulled.

| | Clean build | Rebuild after a one-file change |
|---|---|---|
| Blood, first Dockerfile | 34 | 16 |
| Blood, builder image already there | 20 | |
| Blood, builder image and compile cache | | 3 |
| Go | 15 | 14 |
| Go, with a build cache mount (tried, not kept) | | 2 |
| C++ | 19 | 13 |

Of the first Dockerfile's 34 seconds, about 14 to 16 installed Clang, lld and Git, 3 fetched
packages, 1 ran the tests and 14 compiled. To use a prebuilt builder:

```bash
docker build --target builder -t knowledge-blood-builder prototypes/knowledge-blood
docker build --build-context builder=docker-image://knowledge-blood-builder \
  -t knowledge-blood prototypes/knowledge-blood
```

The builder is 1.17 GB, so pulling it onto a new machine takes back some of the gain; that was
not measured. On a machine that has built the image before, Docker's layer cache already holds
it. Cache mounts live on the machine that builds, so a fresh CI runner starts without them, and
`--no-cache` ignores them.

## Running it

```bash
docker compose up -d db rabbitmq
(cd services/knowledge && DB_HOST=localhost make migrate)
docker build -t knowledge-python services/knowledge
docker build -t knowledge-go prototypes/knowledge-go
for name in go rust cpp csharp ocaml java blood; do
  docker build -t knowledge-$name prototypes/knowledge-$name
done
uv run prototypes/knowledge-bench/bench.py knowledge-python knowledge-go knowledge-rust \
  knowledge-cpp knowledge-csharp knowledge-ocaml knowledge-java knowledge-blood
```

The benchmark reads cgroup v1 files under `/sys/fs/cgroup`, so it needs a Linux host with the
Docker daemon on cgroup v1, and it truncates the `knowledge` tables in the local database.
