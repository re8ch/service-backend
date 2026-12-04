"""Generate the exact shared Lease authority and identity-bound CAS admission."""
from pathlib import Path
import yaml

from writer_fence import NAME, NAMESPACE, PROTOCOL
from platform_root_bootstrap import GROUP
from main_domain_profile import profiles


def declarations():
    groups = sorted({entry['execution']['kubernetesGroup'] for entry in profiles().values()} | {
        GROUP, 're8ch:release-executor:auth-gateway', 're8ch:release-executor:api-conformance',
        're8ch:release-executor:ceph-infra', 're8ch:release-executor:ceph-runtime',
        're8ch:release-reconciler:data-storage', 're8ch:platform-bootstrap:tenant-infrastructure'})
    owner = "request.userInfo.username == 'system:admin' && 'authentication.kubernetes.io/credential-id' in request.userInfo.extra && request.userInfo.extra['authentication.kubernetes.io/credential-id'] == ['X509SHA256=9606ff2724c7cf23573d0cc9e678193571fa73b3a11c090ba442e458d28701f1']"
    activation = ("(" + owner + f" && oldObject.metadata.annotations['{PROTOCOL}'] == 'disabled' && object.metadata.annotations['{PROTOCOL}'] == 'shared-v1' && object.metadata.annotations.size() == oldObject.metadata.annotations.size() && oldObject.metadata.annotations.all(k, k == '{PROTOCOL}' || (k in object.metadata.annotations && object.metadata.annotations[k] == oldObject.metadata.annotations[k]))"
                  + " && (!has(oldObject.spec.holderIdentity) || oldObject.spec.holderIdentity == '')"
                  + " && (!has(object.spec.holderIdentity) || object.spec.holderIdentity == ''))")
    name = 'bounded-cloud-ssa-writer'
    metadata = {'name': name, 'namespace': NAMESPACE}
    role = {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'Role', 'metadata': metadata,
            'rules': [{'apiGroups': ['coordination.k8s.io'], 'resources': ['leases'],
                       'resourceNames': [NAME], 'verbs': ['get', 'patch', 'update']}]}
    binding = {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'RoleBinding', 'metadata': metadata,
               'roleRef': {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Role', 'name': name},
               'subjects': [{'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Group', 'name': group} for group in groups]}
    policy = {'apiVersion': 'admissionregistration.k8s.io/v1', 'kind': 'ValidatingAdmissionPolicy',
        'metadata': {'name': name}, 'spec': {'failurePolicy': 'Fail',
            'matchConstraints': {'resourceRules': [{'apiGroups': ['coordination.k8s.io'], 'apiVersions': ['v1'],
                'operations': ['CREATE', 'UPDATE', 'DELETE'], 'resources': ['leases']}]},
            'matchConditions': [{'name': 'reviewed-writer', 'expression':
                repr(groups) + ".exists(g, g in request.userInfo.groups) || (request.userInfo.username == 'system:admin' && 'authentication.kubernetes.io/credential-id' in request.userInfo.extra && request.userInfo.extra['authentication.kubernetes.io/credential-id'] == ['X509SHA256=9606ff2724c7cf23573d0cc9e678193571fa73b3a11c090ba442e458d28701f1'])"}],
            'validations': [
                {'expression': f"request.operation == 'UPDATE' && object.metadata.name == '{NAME}' && object.metadata.namespace == '{NAMESPACE}'",
                 'message': 'writers may update only the existing cluster writer Lease'},
                {'expression': f"(oldObject.metadata.annotations['{PROTOCOL}'] == 'shared-v1' && object.metadata.annotations == oldObject.metadata.annotations) || " + activation,
                 'message': 'only the exact reviewed owner may enable an empty disabled writer fence'},
                {'expression': "((!has(oldObject.spec.holderIdentity) || oldObject.spec.holderIdentity == '') && object.spec.holderIdentity == request.userInfo.username) || (oldObject.spec.holderIdentity == request.userInfo.username && (!has(object.spec.holderIdentity) || object.spec.holderIdentity == ''))" + ' || ' + activation,
                 'message': 'writer may claim an empty Lease or release only its own identity'},
            ]}}
    policy_binding = {'apiVersion': 'admissionregistration.k8s.io/v1', 'kind': 'ValidatingAdmissionPolicyBinding',
        'metadata': {'name': name}, 'spec': {'policyName': name, 'validationActions': ['Deny']}}
    return [policy, policy_binding, role, binding]


if __name__ == '__main__':
    Path(__file__).with_name('writer-fence-access.yaml').write_text(yaml.safe_dump_all(declarations(), sort_keys=False))
