# Knowledge service prototypes

An experiment, not deployed code: `services/knowledge` rewritten in Go and in Rust to see what
the Python service costs in memory, CPU and image size. Nothing here is built by CI or wired
into `s/lib.sh`, compose or the deploy workflows.

| Folder | What it is |
|---|---|
| `knowledge-go` | Go 1.25, `pgx` and `amqp091-go`, standard library HTTP. `go test ./...` |
| `knowledge-rust` | Rust 2024, `tokio`, `sqlx`, `lapin`, `axum`. `cargo test` |
| `knowledge-bench` | `bench.py`: runs an image, checks its behaviour, then measures it |

Both prototypes cover everything the running service does: the six event types, the capture
policy, opt-out and opt-in, purge on leave, the same SQL, the same environment variables and
the same `/health` reply. They do not cover the Alembic migrations or the `app.admin` CLI,
which stay with the Python service, and they have unit tests for parsing and policy only.

## Results

Median of three rounds on a 4-core sandbox, each container limited to 256 MB, Postgres 13 and
RabbitMQ 3 on the same machine. The load is a burst of 21,500 events (creates, edits, deletes).

| | Python | Go | Rust |
|---|---|---|---|
| Memory, idle (resident) | 60.7 MB | 2.2 MB | 0.8 MB |
| Memory, after the burst | 60.8 MB | 6.7 MB | 0.9 MB |
| Memory, peak charged to the limit | 64 to 109 MB | 8.6 MB | 4.7 MB |
| Image size | 307 MB | 14.9 MB | 7.2 MB |
| Startup until `/health` is ready | 3.5 s | 0.12 s | 0.11 s |
| Events per second | 500 | 1,916 | 1,766 |
| CPU per event | 1.63 ms | 0.25 ms | 0.25 ms |
| CPU while idle, per minute | 85 ms | 8 ms | under 1 ms |
| `docker stop` | 10.1 s | 0.08 s | 0.07 s |
| Clean image build | about 15 s | about 25 s | about 115 s |
| Lines of service code | 607 | 620 | 568 |
| Packages in the lock file | 41 | 15 | 261 |

Notes on reading these:

- The Python peak was 109 MB on the first run and 64 MB after, because the peak counts page
  cache and the first run reads every module from a cold disk.
- Python startup includes `alembic upgrade head`. The prototypes do not migrate.
- Throughput is bounded by one event at a time (prefetch 1) and two Postgres round trips per
  stored message, so Go and Rust land close together. A Discord server produces a few events
  a minute, so none of the three is anywhere near its limit.
- Python takes 10 s to stop because the image starts uvicorn through `sh -c`, which does not
  pass SIGTERM on, so Docker waits out its grace period and kills it.
- All three reconnect after a RabbitMQ restart. Python gets that from `aio-pika`; the
  prototypes each carry a small reconnect loop.

## Running it

```bash
docker compose up -d db rabbitmq
(cd services/knowledge && DB_HOST=localhost make migrate)
docker build -t knowledge-python services/knowledge
docker build -t knowledge-go prototypes/knowledge-go
docker build -t knowledge-rust prototypes/knowledge-rust
uv run prototypes/knowledge-bench/bench.py knowledge-python knowledge-go knowledge-rust
```

The benchmark reads cgroup v1 files under `/sys/fs/cgroup`, so it needs a Linux host with the
Docker daemon on cgroup v1, and it truncates the `knowledge` tables in the local database.
