package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/stdlib"
)

const catalogNotificationChannel = "re8ch_mcp_catalog"
const catalogReconcileInterval = 30 * time.Second

type catalogNotificationStream interface {
	WaitForNotification(context.Context) (*pgconn.Notification, error)
}

func catalogTenantSignal(tenant string) string {
	sum := sha256.Sum256([]byte(tenant))
	return hex.EncodeToString(sum[:])
}

func (s *server) refreshCatalogSignal(ctx context.Context, signal string) bool {
	if s.catalogServers == nil {
		return true
	}
	if signal != "" {
		if len(signal) != 64 {
			return false
		}
		if _, err := hex.DecodeString(signal); err != nil {
			return false
		}
	}
	refresh, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	return s.catalogServers.refreshCatalogMatching(refresh, s, func(tenant string) bool { return signal == "" || catalogTenantSignal(tenant) == signal })
}

func (s *server) openCatalogNotifications(ctx context.Context) (*pgx.Conn, error) {
	var enabled bool
	err := s.catalogAuthority.QueryRowContext(ctx, `SELECT EXISTS(SELECT 1 FROM pg_catalog.pg_trigger WHERE tgname='mcp_active_revision_notify' AND tgrelid='bifurcate.mcp_active_revisions'::regclass AND tgenabled<>'D')`).Scan(&enabled)
	if err != nil {
		return nil, err
	}
	if !enabled {
		return nil, errors.New("Catalog commit notifications are not installed")
	}
	pooled, err := s.catalogAuthority.Conn(ctx)
	if err != nil {
		return nil, err
	}
	var config *pgx.ConnConfig
	err = pooled.Raw(func(raw any) error {
		driver, ok := raw.(*stdlib.Conn)
		if !ok {
			return errors.New("Catalog listener requires PostgreSQL")
		}
		config = driver.Conn().Config()
		// A connected pgx config holds the original connection's notification
		// buffer callback. The dedicated listener must install its own buffer.
		config.OnNotification = nil
		return nil
	})
	pooled.Close()
	if err != nil {
		return nil, err
	}
	listener, err := pgx.ConnectConfig(ctx, config)
	if err != nil {
		return nil, err
	}
	if _, err = listener.Exec(ctx, "LISTEN "+catalogNotificationChannel); err != nil {
		listener.Close(context.Background())
		return nil, err
	}
	return listener, nil
}

func (s *server) consumeCatalogNotifications(ctx context.Context, stream catalogNotificationStream) error {
	return s.consumeCatalogStream(ctx, stream, catalogReconcileInterval)
}

func (s *server) consumeCatalogStream(ctx context.Context, stream catalogNotificationStream, interval time.Duration) error {
	// LISTEN must be established before the snapshot: a commit racing reconnect
	// is either in the snapshot or queued on this connection (or both).
	s.refreshCatalogSignal(ctx, "")
	nextReconcile := time.Now().Add(interval)
	for ctx.Err() == nil {
		if !time.Now().Before(nextReconcile) {
			s.pollCatalogProjection(ctx)
			nextReconcile = time.Now().Add(interval)
		}
		wait, cancel := context.WithDeadline(ctx, nextReconcile)
		notification, err := stream.WaitForNotification(wait)
		cancel()
		if err != nil {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			if errors.Is(err, context.DeadlineExceeded) {
				s.pollCatalogProjection(ctx)
				nextReconcile = time.Now().Add(interval)
				continue
			}
			return err
		}
		if notification != nil && notification.Channel == catalogNotificationChannel {
			s.refreshCatalogSignal(ctx, notification.Payload)
		}
	}
	return ctx.Err()
}

func (s *server) watchCatalog(ctx context.Context) {
	if s.catalogAuthority == nil {
		return
	}
	for ctx.Err() == nil {
		connect, cancel := context.WithTimeout(ctx, 5*time.Second)
		listener, err := s.openCatalogNotifications(connect)
		cancel()
		if err == nil {
			s.consumeCatalogNotifications(ctx, listener)
			closeCtx, closeCancel := context.WithTimeout(context.Background(), time.Second)
			listener.Close(closeCtx)
			closeCancel()
		} else {
			// Compatibility until the additive notification migration is installed.
			// Poll snapshots independently, so another replica's ack cannot hide them.
			poll, pollCancel := context.WithTimeout(ctx, 10*time.Second)
			s.pollCatalogProjection(poll)
			pollCancel()
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(time.Second):
		}
	}
}
