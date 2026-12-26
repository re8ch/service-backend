import json
import unittest
from network_ownership import assert_platform_writable, guard_kubectl, check_live_ownership, NetworkProductOwned


def obj(owner=False):
    return {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy', 'metadata': {'name': 'app', 'namespace': 'app', **({'annotations': {'infra.pillars.io/installation': 'cluster-uid'}} if owner else {})}, 'spec': {}}


class OwnershipTests(unittest.TestCase):
    def test_live_owner_cannot_be_erased_by_unlabelled_patch_or_delete(self):
        for args in [['patch', 'networkpolicy', 'app', '-p', '{"spec":{}}'], ['delete', 'networkpolicy', 'app']]:
            with self.assertRaises(NetworkProductOwned):
                guard_kubectl(args, None, lambda args, body: json.dumps(obj(True)))

    def test_no_kind_or_namespace_wide_prohibition(self):
        guard_kubectl(['apply', '-f', '-'], json.dumps(obj()), lambda args, body: json.dumps(obj()))
        assert_platform_writable({'metadata': {'annotations': {'delivery.re8ch.com/release-id': 'main-application-http-route'}}})

    def test_product_markers_and_manager_are_not_spoofable_optouts(self):
        for value in [obj(True), {'metadata': {'managedFields': [{'manager': 'pillars-installer'}]}}, {'items': [obj(), obj(True)]}]:
            with self.assertRaises(NetworkProductOwned):
                assert_platform_writable(value)

    def test_ssa_force_and_desired_marker_block_before_write(self):
        with self.assertRaises(NetworkProductOwned):
            guard_kubectl(['apply', '--server-side', '--force-conflicts', '-f', '-'], json.dumps(obj()), lambda args, body: json.dumps(obj(True)))
        with self.assertRaises(NetworkProductOwned):
            guard_kubectl(['apply', '-f', '-'], json.dumps(obj(True)), lambda args, body: '')

    def test_exact_legacy_network_owner_blocks_backend_only(self):
        for v in [{'metadata': {'annotations': {'delivery.re8ch.com/release-id': 'networking-helm-cilium-kube-system'}}}, {'metadata': {'managedFields': [{'manager': 're8ch-release/networking-helm-cilium-kube-system'}]}}]:
            with self.assertRaises(NetworkProductOwned):
                assert_platform_writable(v)
        assert_platform_writable({'metadata': {'managedFields': [{'manager': 're8ch-release/main-app'}]}})

    def test_controller_ancestry_requires_exact_uid_and_refuses_product(self):
        child = {'metadata': {'name': 'pod', 'namespace': 'app', 'ownerReferences': [{'apiVersion': 'apps/v1', 'kind': 'ReplicaSet', 'name': 'rs', 'uid': 'rs-uid'}]}}
        for parent in [{'metadata': {'uid': 'other'}}, {'metadata': {'uid': 'rs-uid', 'annotations': {'infra.pillars.io/installation': 'cluster'}}}]:
            with self.assertRaises(NetworkProductOwned):
                check_live_ownership(child, lambda args, body: json.dumps(parent))
        check_live_ownership(child, lambda args, body: json.dumps({'metadata': {'uid': 'rs-uid'}}))

    def test_live_lookup_uses_the_actual_named_namespace(self):
        calls = []
        guard_kubectl(['apply', '-n', 'custom', '-f', '-'], json.dumps(obj()), lambda args, body: calls.append(args) or '{}')
        assert calls[0][-2:] == ['--namespace', 'custom']

    def test_unbounded_manifest_or_collection_mutation_rejected(self):
        for args in [['apply', '-f', 'uninspected.yaml'], ['delete', 'networkpolicies', '--all']]:
            with self.assertRaises(NetworkProductOwned):
                guard_kubectl(args, None, lambda args, body: '')


if __name__ == '__main__':
    unittest.main()
