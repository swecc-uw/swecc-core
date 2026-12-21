package main

import (
	"context"
	"testing"
)

func tables(t *testing.T) []string {
	t.Helper()
	rows, err := testPool.Query(t.Context(),
		"SELECT tablename FROM pg_tables WHERE schemaname = 'knowledge' ORDER BY tablename")
	if err != nil {
		t.Fatal(err)
	}
	defer rows.Close()
	var names []string
	for rows.Next() {
		var name string
		if err := rows.Scan(&name); err != nil {
			t.Fatal(err)
		}
		names = append(names, name)
	}
	return names
}

func TestMigrationsRevertAndReapply(t *testing.T) {
	provider, err := migrations(testPool)
	if err != nil {
		t.Fatal(err)
	}
	// Whatever happens below, later tests need the tables back.
	t.Cleanup(func() {
		if err := Migrate(context.Background(), testPool); err != nil {
			t.Fatal(err)
		}
	})

	if _, err := provider.DownTo(t.Context(), 0); err != nil {
		t.Fatal(err)
	}
	expect(t, "tables after reverting", len(tables(t)), 1)

	if err := Migrate(t.Context(), testPool); err != nil {
		t.Fatal(err)
	}
	version, err := provider.GetDBVersion(t.Context())
	expect(t, "version", version, 4)
	expect(t, "version error", err, nil)
	expect(t, "tables", len(tables(t)), 6)

	// Applying again is what every container start does.
	expect(t, "second run", Migrate(t.Context(), testPool), nil)
}
