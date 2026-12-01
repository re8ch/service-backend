package main

import (
	"context"
	"testing"
)

func TestToolPublicationRejectsUnprivilegedAndPlatformContexts(t *testing.T) {
	s := &server{}
	for _, id := range []identity{
		{Subject: "user", Tenant: "re8ch", Role: "viewer", Token: "session"},
		{Subject: "user", Tenant: "admin", Role: "admin", Token: "session"},
		{Subject: "service", Tenant: "re8ch", Role: "admin", Token: "session", Service: true},
		{Subject: "user", Tenant: "re8ch", Role: "admin"},
	} {
		ctx := context.WithValue(context.Background(), identityKey{}, id)
		if _, err := s.toolPublication(ctx, toolPublicationInput{Action: "plan"}); err == nil {
			t.Fatal("unauthorized publication accepted")
		}
	}
}
