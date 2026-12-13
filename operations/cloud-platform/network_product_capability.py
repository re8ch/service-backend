"""Admin capability delegating a reviewed caller installation to the Rust owner."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from jsonschema import Draft202012Validator
from runtime import OperationError

TOOL = {
    'name': 'network.product.delivery',
    'description': 'Plan, submit an idempotent native delivery, or read its durable job status. Start requires requestID and exact approved digest; status requires jobRef and reads no cluster credentials. No default target or backend SSA fallback.',
    'inputSchema': {'type': 'object', 'additionalProperties': False, 'properties': {
        'installationRef': {'type': 'string', 'pattern': '^[a-z0-9][a-z0-9-]{0,62}$'},
        'recipeRevision': {'type': 'string', 'maxLength': 64, 'pattern': '^[0-9a-f]{64}$'},
        'phase': {'enum': ['plan', 'reconcile', 'start', 'status']},
        'requestID': {'type': 'string', 'pattern': '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'},
        'jobRef': {'type': 'string', 'pattern': '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'},
        'expectedDigest': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'},
        'approve': {'type': 'boolean'}}, 'required': ['installationRef', 'phase']},
    'annotations': {'readOnlyHint': False, 'destructiveHint': True, 'idempotentHint': True},
}


BINDING_SCHEMA = {'type': 'object', 'additionalProperties': False,
    'required': ['clusterRef', 'targetUID', 'profile', 'releaseDir', 'installationDir', 'configFile', 'stateDir'],
    'properties': {**{key: {'type': 'string', 'minLength': 1} for key in ['clusterRef', 'profile', 'namespace', 'releaseDir', 'installationDir', 'configFile', 'stateDir']},
                   'targetUID': {'type': 'string', 'pattern': '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'},
                   'dockerNetwork': {'type': 'string', 'minLength': 1}}}


def validate_binding(binding, installation_ref):
    if list(Draft202012Validator(BINDING_SCHEMA).iter_errors(binding)):
        raise ValueError('invalid reviewed installation binding')
    if (binding['profile'] in ('legacy-adoption', 'customer')) == ('namespace' in binding):
        raise ValueError('per-resource product profiles reject synthetic namespace scope; other profiles require namespace')
    if any(not Path(binding[key]).is_absolute() for key in ['releaseDir', 'installationDir', 'configFile', 'stateDir']):
        raise ValueError('reviewed binding paths must be absolute')
    if os.getenv('NETWORK_PRODUCT_NATIVE_ONLY') == 'true':
        expected = {'releaseDir': '/opt/pillars-network', 'installationDir': '/opt/pillars-network',
                    'configFile': '/etc/re8ch-network-product/' + installation_ref + '.json',
                    'stateDir': '/var/lib/pillars-network/' + installation_ref}
        if binding.get('dockerNetwork') or any(binding[key] != value for key, value in expected.items()):
            raise ValueError('native runtime accepts only image assets and reviewed mounted config/state')
    return binding


def revision_config(binding, installation, active, revision):
    """Select an immutable, operator-mounted customer revision; never accept paths from callers."""
    root = Path(binding['configFile']).parent / 'revisions' / installation / revision
    path = root / 'config.json'
    candidate = json.loads(path.read_bytes())
    original = active['customer']
    customer = candidate['customer']
    files = {'baselineRecipeFile': 'baseline-recipe.json', 'recipeFile': 'recipe.json',
             'catalogFile': 'catalog.json'}
    allowed = set(files) | {'recipeSha256', 'catalogSha256'}
    if ({k: v for k, v in candidate.items() if k != 'customer'} !=
            {k: v for k, v in active.items() if k != 'customer'} or
            {k: v for k, v in original.items() if k not in allowed} !=
            {k: v for k, v in customer.items() if k not in allowed}):
        raise ValueError('revision changed installation identity or settings')
    for field, name in files.items():
        if customer[field] != str(root / name):
            raise ValueError('revision artifact path differs')
    def digest(name):
        return 'sha256:' + hashlib.sha256((root / name).read_bytes()).hexdigest()
    if (customer['recipeSha256'] != 'sha256:' + revision or
            digest('recipe.json') != customer['recipeSha256'] or
            digest('catalog.json') != customer['catalogSha256'] or
            digest('baseline-recipe.json') != original['recipeSha256']):
        raise ValueError('revision commitment differs')
    return str(path)


def call(service, args):
    if list(Draft202012Validator(TOOL['inputSchema']).iter_errors(args)):
        raise OperationError('INVALID_ARGUMENT', 'invalid network product request')
    phase = args['phase']
    if phase in ('reconcile', 'start') and (args.get('approve') is not True or not args.get('expectedDigest')):
        raise OperationError('APPROVAL_REQUIRED', 'exact reviewed digest and explicit approval required')
    if phase in ('plan', 'status') and (args.get('approve') or args.get('expectedDigest')):
        raise OperationError('INVALID_ARGUMENT', 'read-only phases cannot accept execution approval')
    if (phase == 'start') != ('requestID' in args) or (phase == 'status') != ('jobRef' in args):
        raise OperationError('INVALID_ARGUMENT', 'start requires requestID; status requires jobRef; other phases reject them')
    file = os.getenv('NETWORK_PRODUCT_BINDINGS_FILE')
    if not file:
        raise OperationError('NETWORK_PRODUCT_UNCONFIGURED', 'no reviewed network installation binding deployed; no default target')
    try:
        binding = validate_binding(json.loads(Path(file).read_text())['installations'][args['installationRef']], args['installationRef'])
        # Identity remains the active service/caller binding; configuration and target
        # must be explicitly reviewed, rather than derived from production inventory.
        if binding['clusterRef'] != service.cluster_ref:
            raise ValueError()
        config = json.loads(Path(binding['configFile']).read_text())
        if config.get('profile', 'foundation') != binding['profile']:
            raise ValueError()
        if binding['profile'] == 'legacy-adoption':
            if config.get('policy', {}).get('targetUID') != binding['targetUID']:
                raise ValueError()
        elif binding['profile'] == 'customer':
            customer = config.get('customer')
            if not isinstance(customer, dict) or customer.get('targetUID') != binding['targetUID']:
                raise ValueError()
        elif config.get('namespace', 'pillars-system') != binding['namespace']:
            raise ValueError()
        selected = binding['configFile']
        if 'recipeRevision' in args:
            if not args['installationRef'].replace('-', '').isalnum():
                raise ValueError('invalid installation')
            if phase == 'status' or binding['profile'] != 'customer' or binding.get('dockerNetwork'):
                raise OperationError('INVALID_ARGUMENT', 'revision requires a native customer plan or submission')
            selected = revision_config(binding, args['installationRef'], config, args['recipeRevision'])
        adapter = Path(__file__).with_name('network_product.py')
        if not adapter.exists():
            adapter = Path(__file__).parents[1] / 'delivery/network_product.py'
        base = [sys.executable, str(adapter), '--release-dir', binding['releaseDir'], '--installation-dir', binding['installationDir'],
                '--state-dir', binding['stateDir']]
        if phase != 'status':
            base += ['--kubeconfig', service.kubeconfig, '--config', selected]
        if binding.get('dockerNetwork'):
            base += ['--docker-network', binding['dockerNetwork']]
        with tempfile.TemporaryDirectory(prefix='network-product-receipt-') as tmp:
            if (phase != 'status' and 'recipeRevision' not in args and
                    args['installationRef'] == 'pillars-re8ch-network' and
                    binding['clusterRef'] == 're8ch' and binding['profile'] == 'customer' and
                    os.getenv('NETWORK_PRODUCT_NATIVE_ONLY') == 'true'):
                from network_customer_release import materialize
                base[base.index('--config') + 1] = materialize(service, config, Path(tmp))
            receipt = Path(tmp) / 'receipt.json'
            def invoke(phase, extra=()):
                env = dict(os.environ)
                if hasattr(service.kubeconfig, 'server_override'):
                    env['KUBERNETES_SERVER_OVERRIDE'] = service.kubeconfig.server_override
                try:
                    result = subprocess.run([*base[:2], phase, *base[2:], '--receipt', str(receipt), *extra], env=env,
                                            capture_output=True, text=True, timeout=30 if phase in ('start', 'status') else 1800)
                except subprocess.TimeoutExpired:
                    recovery = ('read status or retry the same requestID; never create a replacement request' if phase == 'start'
                                else 'retry the same read-only jobRef status' if phase == 'status'
                                else 'inspect the retained native checkpoint before any further submission')
                    raise OperationError('NETWORK_PRODUCT_OUTCOME_UNKNOWN',
                                         recovery, retryable=phase in ('start', 'status')) from None
                if result.returncode:
                    raise OperationError('NETWORK_PRODUCT_FAILED', 'native product operation failed; no backend writer fallback')
                return json.loads(receipt.read_text())
            if phase in ('start', 'status'):
                if binding['profile'] != 'customer':
                    raise OperationError('INVALID_ARGUMENT', 'asynchronous delivery requires the explicit customer profile')
                extra = (['--request-id', args['requestID'], '--approve', '--expect-digest', args['expectedDigest']]
                         if phase == 'start' else ['--job-ref', args['jobRef']])
                # Rust owns submission, idempotency and durable state. Do not plan
                # on a retry/status read: the active worker owns the writer claim.
                result = invoke(phase, extra)
                if result.get('jobRef') != args.get('requestID', args.get('jobRef')):
                    raise OperationError('NETWORK_PRODUCT_FAILED', 'native job reference differs from the exact request')
                return {'installationRef': args['installationRef'], 'clusterRef': service.cluster_ref,
                        'targetUID': binding['targetUID'], 'phase': phase, 'productReceipt': result}
            plan = invoke('plan')
            if plan['targetUID'] != binding['targetUID']:
                raise OperationError('NETWORK_PRODUCT_TARGET_CHANGED', 'live cluster UID differs from reviewed installation binding')
            if args['phase'] == 'plan':
                result = plan
            else:
                if plan['digest'] != args['expectedDigest']:
                    raise OperationError('PLAN_DIGEST_CHANGED', 'replan and approve the current immutable network product digest')
                result = invoke('reconcile', ['--approve', '--expect-digest', args['expectedDigest']])
            return {'installationRef': args['installationRef'], 'clusterRef': service.cluster_ref, 'targetUID': binding['targetUID'], 'phase': args['phase'], 'productReceipt': result}
    except (KeyError, ValueError, OSError, subprocess.SubprocessError):
        raise OperationError('NETWORK_PRODUCT_BINDING_INVALID', 'reviewed binding or native product dependency unavailable') from None
