package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"
)

// This is a caller-scoped consumer. PG Identity owns login/organizations;
// biziops Billing alone owns balances and unit semantics.
func nativeBillingRead(ctx context.Context, id identity, path string, result any) error {
	if id.Service || id.Subject == "" || id.Token == "" {
		return errors.New("an authenticated user is required")
	}
	base := strings.TrimRight(os.Getenv("BIZIOPS_BILLING_API_URL"), "/")
	if base == "" {
		base = "https://api.re8ch.com/payment"
	}
	ctx, cancel := context.WithTimeout(ctx, 8*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, base+"/v1"+path, nil)
	if err != nil {
		return errors.New("invalid Billing authority URL")
	}
	req.Header.Set("Authorization", "Bearer "+id.Token)
	req.Header.Set("Accept", "application/json")
	client := &http.Client{Transport: tracedInfrastructureTransport(http.DefaultTransport, base, "billing.native.http"), CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := client.Do(req)
	if err != nil {
		return errors.New("Billing authority unavailable")
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("Billing authority rejected request (HTTP %d)", resp.StatusCode)
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, (1<<20)+1))
	if err != nil || len(data) > 1<<20 || json.Unmarshal(data, result) != nil {
		return errors.New("invalid Billing authority response")
	}
	return nil
}

func nativeCreditsWallets(ctx context.Context, id identity) (map[string]any, error) {
	var inventory struct {
		Wallets []struct {
			ID    string `json:"id"`
			Kind  string `json:"ownerKind"`
			Owner string `json:"ownerRef"`
		} `json:"wallets"`
	}
	if err := nativeBillingRead(ctx, id, "/credits/wallets", &inventory); err != nil {
		return nil, err
	}
	if inventory.Wallets == nil {
		return nil, errors.New("invalid native wallet inventory")
	}
	wallets := make([]map[string]any, 0, len(inventory.Wallets))
	for _, item := range inventory.Wallets {
		if !(item.Kind == "personal" && item.Owner == id.Subject) && !(item.Kind == "organization" && item.Owner == id.Tenant) {
			continue
		}
		var position struct {
			ID      string `json:"id"`
			Kind    string `json:"owner_kind"`
			Owner   string `json:"owner_ref"`
			Unit    string `json:"unit"`
			Balance string `json:"balance"`
		}
		if err := nativeBillingRead(ctx, id, "/credit-ledger/wallets/"+url.PathEscape(item.ID), &position); err != nil {
			return nil, err
		}
		if _, err := strconv.ParseInt(position.Balance, 10, 64); err != nil {
			return nil, errors.New("invalid exact wallet balance")
		}
		if position.ID != item.ID || position.Kind != item.Kind || position.Owner != item.Owner || position.Unit == "" || position.Balance == "" {
			return nil, errors.New("invalid native wallet identity")
		}
		wallets = append(wallets, map[string]any{"id": position.ID, "ownerKind": position.Kind, "ownerRef": position.Owner, "unit": position.Unit, "balance": position.Balance})
	}
	return map[string]any{"wallets": wallets}, nil
}
