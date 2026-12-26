//go:build workloadexecutor

package main

import (
	"log"
	"net/http"
	"os"
	"time"
)

func main() {
	for _, key := range []string{"TENANT_CONTROL_URL", "TENANT_CLAIM_SERVICE_TOKEN", "HARBOR_SUPPLY_CHAIN_TOKEN", "HARBOR_SUPPLY_CHAIN_URL", "SUPABASE_USER_URL"} {
		if os.Getenv(key) == "" {
			log.Fatalf("missing %s", key)
		}
	}
	if os.Getenv("PLATFORM_SESSION_URL") != "" {
		log.Fatal("direct UserHub verification required")
	}
	srv := http.Server{Addr: ":19448", Handler: executorMux(), ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 15 * time.Second, WriteTimeout: 100 * time.Second, IdleTimeout: 30 * time.Second}
	log.Fatal(srv.ListenAndServe())
}
