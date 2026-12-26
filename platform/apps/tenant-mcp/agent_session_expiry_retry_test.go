package main

import (
	"errors"
	"testing"
	"time"
)

func TestExpiryResumeBackoff(t *testing.T) {
	r := expiryRetries{}
	now := time.Now()
	failure := errors.New("resume failed")
	calls := 0
	fail := func() error { calls++; return failure }
	for i, delay := range []time.Duration{1, 2, 4, 4} {
		if err := r.resume("a", "paused", now, fail); err != failure {
			t.Fatal(err)
		}
		now = now.Add(delay * time.Minute)
		if err := r.resume("a", "paused", now.Add(-time.Second), fail); err == nil || calls != i+1 {
			t.Fatalf("retry %d calls %d: %v", i, calls, err)
		}
	}
	if err := r.resume("a", "paused", now, fail); err != failure {
		t.Fatal(err)
	}
	if err := r.resume("b", "paused", now, fail); err != failure {
		t.Fatal(err)
	}
	if err := expiryRetries(nil).resume("a", "paused", now, fail); err != failure {
		t.Fatal(err)
	}
	if err := r.resume("a", "running", now, fail); err != nil || calls != 7 {
		t.Fatalf("running: %v (%d)", err, calls)
	}
	if err := r.resume("a", "paused", now, func() error { return nil }); err != nil {
		t.Fatal(err)
	}
	if _, ok := r["a"]; ok {
		t.Fatal("retained retry after success")
	}
}
