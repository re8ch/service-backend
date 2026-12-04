"""Durable, create-once verification requests, separate from execution attempts."""
import contextlib
import datetime as dt
import hashlib
import json
import sqlite3
import urllib.error
import uuid


class VerificationPending(Exception):
    def __init__(self, report):
        self.report = report


class NoopComparison:
    def __init__(self, database, consumer, *, now=None):
        self.database, self.consumer = database, consumer
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))

    def for_request(self, key):
        if not isinstance(key, str) or not 8 <= len(key) <= 256:
            raise ValueError('bounded verification idempotency key required')
        return lambda transaction: self.compare(transaction, key)

    def compare(self, transaction, key):
        attempt = transaction['attempts'][-1]
        identity = json.dumps({'transactionDigest': transaction['transactionDigest'],
                               'attempt': attempt, 'inputs': transaction['inputs']}, sort_keys=True, separators=(',', ':'))
        snapshot = hashlib.sha256(identity.encode()).hexdigest()
        request_id = hashlib.sha256((transaction['transactionId'] + '\n' + key).encode()).hexdigest()
        with contextlib.closing(sqlite3.connect(self.database, timeout=5)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS release_noop_verifications '
                       '(request_id TEXT PRIMARY KEY, transaction_id TEXT NOT NULL, snapshot TEXT NOT NULL, submitted INTEGER NOT NULL, '
                       'live_snapshot TEXT, failure INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, report TEXT, run_ref TEXT)')
            db.commit()
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT snapshot,submitted,live_snapshot,failure FROM release_noop_verifications WHERE request_id=?', (request_id,)).fetchone()
            if row and (row[0] != snapshot or row[3]):
                db.rollback()
                raise ValueError('verification key changed or failed; inspect status before using a new key')
            if row is None:
                db.execute('INSERT INTO release_noop_verifications(request_id,transaction_id,snapshot,submitted,created_at) VALUES(?,?,?,0,?)', (request_id, transaction['transactionId'], snapshot, self.now().timestamp()))
            evidence = transaction.get('verification', {})
            try:
                stamp = dt.datetime.fromisoformat(evidence['observedAt'].replace('Z', '+00:00'))
                fresh = 0 <= (self.now() - stamp).total_seconds() <= 60
            except (KeyError, ValueError, TypeError):
                fresh = False
            if row and not row[1] and not fresh:
                db.rollback()
                self.record(db, request_id, {'state': 'Blocked', 'blockers': ['consumer-proof-expired']}, failed=True)
                raise ValueError('original proof expired; inspect status before using a new key')
            # A key that already chose a fresh verification keeps that identity.
            refresh = bool(row and row[1]) or not fresh
            create = refresh and (row is None or not row[1])
            if create:
                db.execute('UPDATE release_noop_verifications SET submitted=1 WHERE request_id=?', (request_id,))
            db.commit()  # Persist the claim BEFORE any remote submission.
            verification = {'id': request_id if refresh else '', 'allowCreate': create}
            try:
                report = self.consumer(transaction, verification)
            except (ValueError, urllib.error.HTTPError) as error:
                if isinstance(error, ValueError) or 400 <= error.code < 500:
                    self.record(db, request_id, {'state': 'Blocked', 'blockers': ['trusted-comparison-or-consumer-denied']}, failed=True)
                    raise ValueError('trusted no-op comparison or consumer verification denied') from None
                pending = {'pending': True, 'state': 'OutcomeUnknown', 'verificationId': request_id}
                self.record(db, request_id, pending)
                raise VerificationPending(self.view(db, request_id)) from None
            except Exception:
                # A lost response may follow a successful create. Same-key polls
                # never grant submission again.
                self.record(db, request_id, {'pending': True, 'state': 'OutcomeUnknown', 'verificationId': request_id})
                raise VerificationPending(self.view(db, request_id)) from None
            db.execute('BEGIN IMMEDIATE')
            latest = db.execute('SELECT live_snapshot,failure,report,run_ref FROM release_noop_verifications WHERE request_id=?', (request_id,)).fetchone()
            prior = json.loads(latest[2] or '{}')
            prior_ref = latest[3] or prior.get('runRef')
            actual_ref = report.get('evidenceRef') or report.get('runRef')
            changed_run = (prior_ref and actual_ref and self.has_uid(prior_ref)
                           and self.has_uid(actual_ref) and prior_ref != actual_ref)
            if (latest[1] or changed_run or not report.get('snapshotDigest')
                    or latest[0] and report['snapshotDigest'] != latest[0]):
                db.rollback()
                self.record(db, request_id, {'state': 'Blocked', 'blockers': ['live-snapshot-changed']}, failed=True)
                raise ValueError('live comparison changed during verification')
            bound_ref = actual_ref if self.has_uid(actual_ref) else prior_ref or actual_ref
            db.execute('UPDATE release_noop_verifications SET live_snapshot=?,run_ref=? WHERE request_id=?', (report['snapshotDigest'], bound_ref, request_id))
            db.commit()
            if report.get('pending'):
                pending = {'pending': True, 'state': report.get('state', 'Pending'), 'verificationId': request_id,
                           'runRef': bound_ref}
                self.record(db, request_id, pending)
                raise VerificationPending(self.view(db, request_id))
            proof = dict(report)
            proof.pop('snapshotDigest', None)
            try:
                stamp = dt.datetime.fromisoformat(proof['observedAt'].replace('Z', '+00:00'))
                if not 0 <= (self.now() - stamp).total_seconds() <= 60:
                    raise ValueError('verification proof expired; explicit new key required')
            except (KeyError, ValueError, TypeError):
                self.record(db, request_id, {'state': 'Blocked', 'blockers': ['consumer-proof-expired']}, failed=True)
                raise ValueError('fresh real consumer verification required') from None
            self.record(db, request_id, {'state': 'ProofAvailable', 'verificationId': request_id, 'runRef': proof.get('evidenceRef')})
            return proof

    @staticmethod
    def has_uid(reference):
        try:
            uuid.UUID(reference.rsplit('/', 1)[-1])
            return True
        except (AttributeError, ValueError):
            return False

    @staticmethod
    def record(db, request_id, report, *, failed=False):
        with db:
            changed = db.execute('UPDATE release_noop_verifications SET report=?,failure=MAX(failure,?) WHERE request_id=? AND (failure=0 OR ?=1)',
                                 (json.dumps(report), int(failed), request_id, int(failed))).rowcount
            if not changed:
                raise ValueError('verification was concurrently blocked')

    def view(self, db, request_id):
        created, report, run_ref = db.execute('SELECT created_at,report,run_ref FROM release_noop_verifications WHERE request_id=?', (request_id,)).fetchone()
        return {**json.loads(report or '{}'), **({'runRef': run_ref} if run_ref else {}), 'elapsedSeconds': max(0, round(self.now().timestamp() - created, 3))}

    def status(self, transaction_id):
        with contextlib.closing(sqlite3.connect(self.database, timeout=5)) as db:
            try:
                row = db.execute('SELECT request_id FROM release_noop_verifications WHERE transaction_id=? ORDER BY created_at DESC LIMIT 1', (transaction_id,)).fetchone()
            except sqlite3.OperationalError:
                return None
            return self.view(db, row[0]) if row else None
