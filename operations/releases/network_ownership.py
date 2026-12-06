"""Reject platform writes to objects owned by the independent network product.

Ownership is per object, never inferred from an API group, kind or namespace.
Legacy bounded SSA objects without a product marker retain their old writer.
"""
import json
from pathlib import Path

LEGACY = json.loads(Path(__file__).with_name("network-legacy-ownership.json").read_text())["releases"]
LEGACY_RELEASES = {x["releaseId"] for x in LEGACY}
LEGACY_MANAGERS = {x["fieldManager"] for x in LEGACY}

ANNOTATION = 'infra.pillars.io/installation'
MANAGERS = {'pillars-installer'} | LEGACY_MANAGERS


class NetworkProductOwned(ValueError):
    pass


def assert_platform_writable(value, resolve=None, depth=0, seen=None):
    if not isinstance(value, dict):
        raise ValueError('ownership read must return an object')
    if isinstance(value.get('items'), list):
        for item in value['items']:
            assert_platform_writable(item, resolve, depth, seen)
    meta = value.get('metadata') or {}
    if ((meta.get('annotations') or {}).get(ANNOTATION)
            or (meta.get('annotations') or {}).get('delivery.re8ch.com/release-id') in LEGACY_RELEASES
            or any(item.get('manager') in MANAGERS for item in meta.get('managedFields', []))):
        raise NetworkProductOwned('network product owns this object; use its approved native product operation, no backend SSA fallback')
    owners = meta.get('ownerReferences') or []
    if owners:
        if resolve is None or depth >= 8:
            raise NetworkProductOwned('ownership ancestry cannot be established; refusing backend write')
        seen = set() if seen is None else set(seen)
        for ref in owners:
            uid = ref.get('uid')
            if not uid or uid in seen:
                raise NetworkProductOwned('ownership ancestry cycle or missing UID')
            owner = resolve(ref, meta.get('namespace'))
            if not isinstance(owner, dict) or (owner.get('metadata') or {}).get('uid') != uid:
                raise NetworkProductOwned('ownership ancestor missing or replaced; refusing backend write')
            assert_platform_writable(owner, resolve, depth + 1, seen | {uid})


def check_live_ownership(value, read):
    def resolve(ref, namespace):
        api, kind, name = ref.get('apiVersion'), ref.get('kind'), ref.get('name')
        if not all(isinstance(x, str) and x and '/' not in x for x in [kind, name]) or not isinstance(api, str):
            raise NetworkProductOwned('invalid ownership ancestor')
        resource = kind + ('.' + api.split('/', 1)[0] if '/' in api else '')
        args = ['get', resource, name, '--ignore-not-found', '-o', 'json', '--show-managed-fields=true']
        if namespace:
            args += ['--namespace', namespace]
        body = read(args, None)
        return json.loads(body) if body.strip() else None
    assert_platform_writable(value, resolve)



def named_api_path(path):
    from urllib.parse import urlsplit
    parts = urlsplit(path).path.strip('/').split('/')
    base = 3 if parts[0] == 'apis' else 2 if parts[0] == 'api' else 0
    rest = parts[base:]
    if len(rest) in {3, 5} and rest[-1] in {'status', 'scale', 'finalize', 'eviction', 'binding'}:
        parts = parts[:-1]
        rest = rest[:-1]
    if not base or not (len(rest) == 2 or (len(rest) == 4 and rest[0] == 'namespaces')):
        raise NetworkProductOwned('bulk or unknown API mutation target unsupported')
    return '/' + '/'.join(parts)


def guard_kubectl(argv, stdin, read):
    """Check desired and live objects before known bounded kubectl write forms."""
    if not argv:
        return
    if argv[0].startswith('-'):
        raise NetworkProductOwned('use the bound cluster target and verb-first bounded arguments')
    if argv[0] == 'rollout' and len(argv) > 1 and argv[1] in {'status', 'history'}:
        return
    if argv[0] in {'rollout', 'set', 'edit', 'run', 'debug'}:
        raise NetworkProductOwned('unbounded mutation command unsupported; use typed exact-target operation')
    if argv[0] not in {'apply', 'patch', 'delete', 'replace', 'create', 'annotate', 'label', 'scale'}:
        return
    verb = argv[0]
    namespace = None
    for index, arg in enumerate(argv):
        if arg in {'--namespace', '-n'} and index + 1 < len(argv):
            namespace = argv[index + 1]
        elif arg.startswith(('--namespace=', '-n=')):
            namespace = arg.split('=', 1)[1]
    if any(x in argv for x in ['--all', '--all-namespaces', '-l', '--selector', '--field-selector']) or any(x.startswith(('--selector=', '--field-selector=')) for x in argv):
        raise NetworkProductOwned('bulk backend writes are unsupported; require exact targets')
    if '-f' in argv:
        filename = argv[argv.index('-f') + 1]
        if filename != '-' or not stdin:
            raise NetworkProductOwned('backend manifest writes require inline reviewed objects for ownership checks')
        # kubectl accepts YAML too; callers render reviewed manifests, not shell scripts.
        import yaml
        docs = list(yaml.safe_load_all(stdin))
        for doc in docs:
            if not isinstance(doc, dict):
                raise NetworkProductOwned('invalid bounded manifest')
            if doc.get('kind') == 'DeleteOptions':
                continue
            if doc.get('kind', '').endswith('List') or isinstance(doc.get('items'), list):
                raise NetworkProductOwned('bulk List writes are unsupported; require exact targets')
            check_live_ownership(doc, read)
        if not any(x.startswith('--raw=') for x in argv):
            for doc in docs:
                read_args = ['get', '-f', '-', '--ignore-not-found', '-o', 'json', '--show-managed-fields=true']
                if namespace:
                    read_args += ['--namespace', namespace]
                result = read(read_args, json.dumps(doc))
                if result.strip():
                    check_live_ownership(json.loads(result), read)
            return
    raw = next((x.split('=', 1)[1] for x in argv if x.startswith('--raw=')), None)
    if raw:
        result = read(['get', '--raw=' + named_api_path(raw)], None)
    else:
        if len(argv) < 3 or argv[2].startswith('-'):
            raise NetworkProductOwned('backend writes require one explicit named target')
        args = ['get', argv[1], argv[2], '--ignore-not-found', '-o', 'json', '--show-managed-fields=true']
        if namespace:
            args += ['--namespace', namespace]
        result = read(args, None)
        if verb == 'patch' and '-p' in argv:
            assert_platform_writable(json.loads(argv[argv.index('-p') + 1]))
    if result.strip():
        check_live_ownership(json.loads(result), read)
