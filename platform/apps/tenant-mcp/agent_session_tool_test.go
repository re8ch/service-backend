package main

import (
	"context"
	"testing"
)

func TestOrdinaryBootstrapURL(t *testing.T) {
	const prefix = "https://api.re8ch.com/auth/v2/agent-session/"
	ctx := context.Background()
	if ordinaryBootstrapURL(ctx) != prefix+"bootstrap" {
		t.Fatal("legacy entry changed")
	}
	if ordinaryBootstrapURL(independentEnrollment(ctx)) != prefix+"independent-bootstrap" {
		t.Fatal("independent entry lost receiver")
	}
}
