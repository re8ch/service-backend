#!/usr/bin/env python3
"""Synthetic CAS cold/hot latency and concurrent tenant isolation benchmark."""
import argparse
import concurrent.futures
import json
import statistics
import time

from dependency_closure import KINDS, Resolver, canonical, digest, preflight


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--iterations', type=int, default=100)
    args = parser.parse_args()
    if not 2 <= args.iterations <= 10000:
        parser.error('iterations must be between 2 and 10000')
    blobs = {}

    def add(kind, dependencies):
        raw = canonical({'id': kind, 'kind': kind, 'repository': 're8ch/service-backend',
                         'workflow': '.github/workflows/unified-release.yml', 'revision': '1' * 40,
                         'valueDigest': digest(kind.encode()), 'dependencies': dependencies})
        key = digest(raw)
        blobs[key] = raw
        return key

    root = add('contract', [add(k, []) for k in sorted(KINDS - {'contract'})])
    product = digest(b'unchanged signed product')

    def tenant(i):
        scope = {'organization': f'tenant-{i}', 'namespace': f'tenant-{i}',
                 'cluster': 're8ch', 'clusterBindingDigest': digest(b'cluster-binding')}
        count = 0

        def load(ref):
            nonlocal count
            count += 1
            return blobs[ref]

        resolver = Resolver(load)
        start = time.perf_counter_ns()
        lock = resolver.resolve(root, product, scope)
        cold = (time.perf_counter_ns() - start) / 1e6
        cold_fetches = count
        start = time.perf_counter_ns()
        assert resolver.resolve(root, product, scope) == lock
        hot = (time.perf_counter_ns() - start) / 1e6
        assert count == cold_fetches == len(blobs)
        proof_calls = 0

        def observe(node, target):
            nonlocal proof_calls
            proof_calls += 1
            return {'scope': target, 'valueDigest': node['valueDigest'], 'revision': node['revision'],
                    'observedAt': 100, 'permitted': True, 'driftFree': True}

        for attempt in ('cold', 'hot'):
            report = preflight(lock, observe, attempt_id=f'{attempt}-{i}', now=100)
            assert report['ready'] and report['scope'] == scope
        assert proof_calls == 10
        return cold, hot, lock['lockDigest']

    start = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(tenant, range(args.iterations)))
    assert len({row[2] for row in rows}) == args.iterations
    report = {'synthetic': True, 'tenants': len(rows), 'workers': 8,
              'wallSeconds': time.perf_counter() - start, 'coldBlobReads': 8, 'hotBlobReads': 0,
              'runtimeProofReadsPerAttempt': 5}
    for index, name in enumerate(('cold', 'hot')):
        values = sorted(row[index] for row in rows)
        report[name + 'Ms'] = {'median': statistics.median(values), 'p95': values[int(len(values) * .95) - 1]}
    print(json.dumps(report, sort_keys=True))


if __name__ == '__main__':
    main()
