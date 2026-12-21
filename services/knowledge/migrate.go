package main

import (
	"context"
	"embed"
	"io/fs"

	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/jackc/pgx/v5/stdlib"
	"github.com/pressly/goose/v3"
	"github.com/pressly/goose/v3/lock"
)

//go:embed migrations/*.sql
var migrationFiles embed.FS

// The version table lives in the knowledge schema, next to the tables it tracks.
const versionTable = "knowledge.schema_version"

func migrations(pool *pgxpool.Pool) (*goose.Provider, error) {
	files, err := fs.Sub(migrationFiles, "migrations")
	if err != nil {
		return nil, err
	}
	// Two containers starting together must not both migrate.
	locker, err := lock.NewPostgresSessionLocker()
	if err != nil {
		return nil, err
	}
	return goose.NewProvider(goose.DialectPostgres, stdlib.OpenDBFromPool(pool), files,
		goose.WithTableName(versionTable), goose.WithSessionLocker(locker))
}

// Migrate applies every migration that has not run yet.
func Migrate(ctx context.Context, pool *pgxpool.Pool) error {
	// goose creates its version table before the first migration runs, so
	// the schema has to exist by then.
	if _, err := pool.Exec(ctx, "CREATE SCHEMA IF NOT EXISTS knowledge"); err != nil {
		return err
	}
	provider, err := migrations(pool)
	if err != nil {
		return err
	}
	_, err = provider.Up(ctx)
	return err
}
