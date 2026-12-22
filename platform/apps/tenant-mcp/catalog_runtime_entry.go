//go:build catalogruntime

package main

import (
	"context"
	"errors"
	"log"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"
)

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	dsn := os.Getenv("MCP_CATALOG_DATABASE_URL")
	if dsn == "" {
		log.Fatal("MCP_CATALOG_DATABASE_URL required")
	}
	start, cancel := context.WithTimeout(ctx, 15*time.Second)
	db, err := openCatalogPostgreSQL(start, dsn)
	cancel()
	if err != nil {
		log.Fatal("cannot open Catalog authority")
	}
	defer db.Close()
	s := &server{db: runtimePostgres(db), ledger: runtimePostgres(db), catalogAuthority: db, results: map[string]resultRecord{}}
	s.toolDiagnostics, err = configuredToolDiagnostics()
	if err != nil {
		s.toolDiagnostics = &toolDiagnostics{}
	}
	if s.toolDiagnostics.client != nil {
		defer s.toolDiagnostics.client.Flush(5 * time.Second)
	}
	s.moduleRegistry()
	defer s.modules.close()
	h := &http.Server{Addr: ":19448", Handler: s.catalogRuntimeHandler(), ReadHeaderTimeout: 5 * time.Second}
	go s.watchCatalog(ctx)
	failures := make(chan error, 1)
	go func() { failures <- h.ListenAndServe() }()
	select {
	case <-ctx.Done():
	case err := <-failures:
		if !errors.Is(err, http.ErrServerClosed) {
			log.Fatal(err)
		}
	}
	drain, done := context.WithTimeout(context.Background(), 60*time.Second)
	defer done()
	if err := h.Shutdown(drain); err != nil {
		log.Print(err)
	}
}
