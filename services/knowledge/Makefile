.PHONY: help check lint format generate check-generated test verify-spec infra run migrate migration admin

# Pinned so that everyone generates the same code. Set SQLC=sqlc to use an installed copy.
SQLC ?= go run github.com/sqlc-dev/sqlc/cmd/sqlc@v1.31.1

help:
	@echo "make check                      lint, generated-code check and tests"
	@echo "make lint | format              gofmt and go vet"
	@echo "make generate                   rebuild db/ from queries.sql and migrations/"
	@echo "make check-generated            fail if db/ is out of date or a query does not match the tables"
	@echo "make test                       go test (needs Postgres and RabbitMQ, see make infra)"
	@echo "make verify-spec                model-check the capture protocol in spec/ (needs Java)"
	@echo "make infra                      start Postgres and RabbitMQ from the root compose file"
	@echo "make run                        apply migrations, then serve on port 8012"
	@echo "make migrate                    apply migrations"
	@echo "make migration m='add column'   start the next numbered migration file"
	@echo "make admin a='stats'            inspect or remove stored messages"
	@echo "make evals a='report'           model evals (Python, needs uv), see evals/README.md"
	@echo "make test-evals                 tests of the eval harness itself"

check: lint check-generated test

lint:
	@unformatted=$$(gofmt -l .); if [ -n "$$unformatted" ]; then echo "gofmt needed: $$unformatted"; exit 1; fi
	go vet ./...

format:
	gofmt -w .

generate:
	$(SQLC) generate

check-generated:
	$(SQLC) diff

test:
	go test ./...

verify-spec:
	./spec/check.sh

infra:
	docker compose -f ../../docker-compose.yml up -d db rabbitmq

run:
	go run .

migrate:
	go run . migrate

migration:
	@test -n "$(m)" || (echo "usage: make migration m='what changed'" && exit 1)
	@./new-migration.sh "$(m)"

admin:
	go run . admin $(a)

.PHONY: evals test-evals

evals:
	uv run --project evals python -m evals $(a)

test-evals:
	uv run --project evals pytest evals/tests
