#!/usr/bin/env python3
"""Fixed signed first-install profiles executed only by an audited native owner.

The normal root workflow remains existing-only. This entry consumes no uploaded
manifests, role rules, API URL or commands and uses the same bounded Executor.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

import yaml

from operation_materialize import hydrate, request, state_configmap_name, state_patch, replay_state, replay_decision
from ssa_executor import Executor as SharedExecutor, Store, load_archive, atomic_json
import eighti_private_receipts as receipts
import catalog_release as catalog
import kubevirt_initial as kubevirt
from merchant import pilot_release as pilot, tenant_limit
from unified_bundle import canonical, compile_bundle, digest, object_identity, validate_schema

ROOT = Path(__file__).resolve().parents[2]
DESKTOP_ACCESS = 'initial-catalog-desktop-access'
DESKTOP_NAMESPACE = 're8ch-desktop'
DESKTOP_WINDOW = 'audit://re8ch/service-backend/6076/desktop-access-window'
CERT_ZONE = 'initial-invocation-certificate'
CERT_ID = 'cert-manager.io/Certificate/tenant-infrastructure/eighti-invocation'
RESTORE_GROUP = 'initial-catalog-group-restore'
RETIRE_GROUP = 'initial-catalog-group-retire-r2'
RETIRE_ID = 'rbac.authorization.k8s.io/RoleBinding/payments/customer-catalog-image'
GUARD_UPGRADE = 'initial-catalog-image-guard-r5'
CATALOG_PROFILES = {RESTORE_GROUP, RETIRE_GROUP, GUARD_UPGRADE}
CATALOG_LOCK = catalog.lock()
CATALOG_IMAGES = {CATALOG_LOCK['target'], CATALOG_LOCK['rollback']}
CATALOG_APPROVAL = f"issue://re8ch/service-backend/{CATALOG_LOCK['issue']}"
GUARD_ID = 'admissionregistration.k8s.io/ValidatingAdmissionPolicy/_/re8ch-customer-catalog-image'
CATALOG_GUARD = 'initial-catalog-image-guard'
CATALOG_IMAGE = 'initial-customer-catalog-access'
PILLARS = 'initial-pillars-identity'
CENTURION_PROXY = 'initial-centurion-proxy'
CENTURION_IMAGE = 'initial-centurion-image'
CENTURION_RPC = 'initial-centurion-rpc'
CENTURION_GENERATION = {CENTURION_IMAGE: 1, CENTURION_PROXY: 2, CENTURION_RPC: 3}
CENTURION = 'initial-centurion-r640'
PENROSE_SOURCE = "initial-penrose-source-r2"
SIREN_ACCESS = {
    'initial-siren-score': 'sha256:b21d5d584abfc3a6a7afa3ae05a1bd0b0f6d76df76c50356990fbdacf58bc0b2',
    'initial-siren-capacity': 'sha256:b3587054683038d1f83faec018f854cdb3f4131f25dca865ee391ff5350ac4cf',
    'initial-siren-admit': 'sha256:c2005262f7a9081abe1132f7c9d9786bf591b6f8221431ee92ce18ed8faa805f',
}
SIREN_CONTROLLER = 'initial-siren-controller-source'
SIREN_CUTOVER = {
    'initial-siren-retire-score': 'sha256:e6b18fad1d786e1663acdf24b27d659cbcfe1a9d106b3a7a96d9a7118e0870a9',
    'initial-siren-retire-capacity': 'sha256:d4752748986babcffbbd096f436dd9620c260956b095dfe63b7cb705c72e0a6b',
    'initial-siren-controller-source': 'sha256:f31359169ff1a89cbee3e98a73f41d21f0daec8c2c492b668da77435549d63f0',
}
MERCHANT_QUOTA = 'initial-merchant-quota'
MERCHANT_QUOTA_ID = 'kyverno.io/ClusterPolicy/_/generate-tenant-resource-boundaries'
MERCHANT_QUOTA_SOURCE = 'sha256:77d77911299b3bf1064325f6bbd6a9d862201d0f1f09e092d4e5f43da5fc0c90'
MERCHANT_QUOTA_TARGET = 'sha256:bbd6311e9463c82f9abe57d0e0a69fa81d27745a8b3ac5c9c416ea6751d4b9e5'
SIREN_PLACEMENT = 'initial-siren-placement'
SIREN_PROOF_V2 = 'initial-siren-proof-v2'
SIREN_POLICY_ID = 'kyverno.io/ClusterPolicy/_/audit-placement-class-contract'
SIREN_PROOF = 'initial-siren-proof'
INPUT_AUTH = 'initial-input-auth-egress'
SIREN_PROVIDER = 'initial-siren-provider'
PROVIDER_NS = 'observability-system'
PROVIDER_NAME = 'ops-lens-siren-provider'
NUCLIO_OBSERVER = 'initial-nuclio-observer'
SIREN_SETTLEMENT = 'initial-siren-settlement'
READER_CERT = 'initial-reader-certificate'
READER_CERT_ID = 'cert-manager.io/Certificate/storage-fabric/workload-inputs-reader'
READER_PROFILES = ('initial-reader-storage', 'initial-reader-seed', 'initial-reader-runtime')
WRITER_SPACE = 'initial-siren-writer-space'
WRITER_ACCOUNT = 'initial-siren-writer-account'
WRITER_NS = 'siren-payment-executor'
WRITER_NAME = 'siren-payment-credential-writer'
PAYMENT_TARGETS = 'initial-siren-payment-targets'
SOURCE_SPACE = 'initial-source-custody-space'
SOURCE_CUSTODY = 'initial-source-custody-access'
SOURCE_ACCESS = 'initial-source-broker-access'
SOURCE_ENTRY = 'initial-source-entry-access'
SOURCE_NS = 'runtime-source-custody'
MERCHANT_PAIR = 'initial-merchant-pair'
STEEL_RUNTIME = 'initial-steel-trial-runtime'
STEEL_ACCESS = 'initial-steel-trial-access'
MERCHANT_ACCESS = 'initial-merchant-runtime-access'
MERCHANT_CHAT = 'initial-merchant-console-v2'
MERCHANT_ACTION = 'initial-merchant-console-v3'
MERCHANT_OPERATOR = 'initial-merchant-console-v4'
MERCHANT_CLOUD = 'initial-merchant-cloud'
EXPOSURE_ACCESS = 'initial-public-exposure-access'
VNC_PROFILES = {
    'initial-vnc-network': ('vnc-network.yaml', 're8ch-merchant'),
    'initial-vnc-access': ('vnc-access.yaml', 're8ch-desktop'),
}
VNC_NETWORK = 'initial-vnc-network'
VNC_PREDECESSOR = 'sha256:0f038f63c651db1336805df9241f0c3dfbb87eb3b5dcfbca25d4431b7845612b'
VNC_IDENTITIES = {
    'cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-pilot-vnc': '70c260b3-dcae-452e-a7b5-9b81289f2861',
    'core/ConfigMap/re8ch-merchant/ssa-state-platform-root-initial-vnc-network': '6099191b-dbec-4ab8-9ad8-b6f87b407b1e',
}
REGISTRY_PROMOTION = 'initial-registry-promotion'
PROMOTION_SOURCE = 'operations/registry-promotion-broker/staging/service.yaml'
CREATE_ONLY_PROFILES = {REGISTRY_PROMOTION, 'initial-vnc-access', pilot.INGRESS} | (set(kubevirt.PROFILES) - {kubevirt.PLACEMENT}) | {DESKTOP_ACCESS, 'initial-desktop-bindings', 'initial-direct-relay','initial-meta-wed2c','initial-merchant-web','initial-merchant-metricool', 'initial-merchant-relay', 'initial-merchant-social', 'initial-merchant-origins', 'initial-merchant-assets', 'initial-merchant-signin', 'initial-merchant-workspaces', 'initial-merchant-identity-egress', MERCHANT_CLOUD, MERCHANT_OPERATOR, MERCHANT_ACTION, MERCHANT_CHAT, MERCHANT_ACCESS, MERCHANT_PAIR, STEEL_RUNTIME, STEEL_ACCESS, SOURCE_SPACE, SOURCE_CUSTODY, SOURCE_ACCESS, SOURCE_ENTRY, EXPOSURE_ACCESS, SIREN_PROVIDER, SIREN_SETTLEMENT, WRITER_SPACE, WRITER_ACCOUNT} | {PAYMENT_TARGETS} | set(READER_PROFILES) | set(SIREN_ACCESS) | {'initial-input-grant-access',INPUT_AUTH, NUCLIO_OBSERVER,'initial-siren-payment-guard','initial-siren-preflight-access', 'initial-eclipse-create', 'initial-eclipse-access', 'initial-farseer-access', 'initial-compocv-processor-access', SIREN_PROOF_V2, SIREN_CONTROLLER, SIREN_PROOF, PENROSE_SOURCE, CENTURION, receipts.PROFILE, 'initial-certificate-placement', PILLARS, CATALOG_IMAGE, CATALOG_GUARD, 'initial-tenant-workload-account'}
SEED_PROFILES = CREATE_ONLY_PROFILES | {kubevirt.PLACEMENT}
PROFILES = {
    **kubevirt.PROFILES,
    GUARD_UPGRADE: ('catalog-image-guard.yaml', 'payments'),
    CATALOG_GUARD: ('catalog-image-guard.yaml', 'payments'),
    CERT_ZONE: ('invocation-certificate.yaml','tenant-infrastructure'),
    receipts.PROFILE: ('eighti-receipts.yaml','observability-ai'),
    RESTORE_GROUP: ('customer-catalog-access.yaml','payments'),
    RETIRE_GROUP: ('customer-catalog-access.yaml','payments'),
    CATALOG_IMAGE: ('customer-catalog-access.yaml', 'payments'),
    PILLARS: ('pillars-identity.yaml', 'tenant-infrastructure'),
    'initial-receipt-namespace': ('agent-receipts-namespace.yaml', 'tenant-infrastructure'),
    'initial-receipt-writer': ('agent-receipts.yaml', 're8ch-agent-receipts'),
    'initial-invocation-rest-access': ('invocation-rest-access.yaml', 'supabase-billing'),
    'initial-catalog-approval-access': ('catalog-approval-access.yaml', 'supabase-pg-re8ch'),
    'initial-catalog-invocation-access': ('catalog-invocation-access.yaml', 'supabase-pg-re8ch'),
    'initial-catalog-native-mcp-access': ('catalog-native-mcp-access.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-catalog-supplier-access': ('eighti-catalog-supplier-access.yaml', 'supabase-pg-re8ch'),
    'initial-certificate-placement': ('certificate-placement.yaml', 'kube-system'),
    'initial-eighti-plugin-route': ('eighti-plugin-route.yaml', 'tenant-infrastructure'),
    'initial-eighti-invocation-tls': ('eighti-invocation-tls.yaml', 'tenant-infrastructure'),
    'initial-eighti-openapi-access': ('eighti-openapi-access.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-metered-access': ('eighti-metered-access.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-resolver-access': ('eighti-resolver-access.yaml', 'supabase-pg-re8ch'),
    'initial-harbor-dispatch-access': ('harbor-dispatch-access.yaml', 'supabase-identity'),
    'initial-harbor-session-access': ('harbor-session-access.yaml', 'supabase-identity'),
    'initial-harbor-review-access': ('harbor-review-access.yaml', 'supabase-identity'),
    'initial-harbor-membership-access': ('harbor-membership-access.yaml', 'supabase-identity'),
    'initial-eighti-publish-access': ('eighti-publish-access.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-install-input': ('eighti-install-input.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-inbox-v1-access': ('eighti-inbox-v1-access.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-hive-v1-access': ('eighti-hive-v1-access.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-hive-v2-access': ('eighti-hive-v2-access.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-mesh-v1-access': ('eighti-mesh-v1-access.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-renew-v1-access': ('eighti-renew-v1-access.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-peer-v1-access': ('eighti-peer-v1-access.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-maildiag-v1-access': ('eighti-maildiag-v1-access.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-mailcheck-v1-access': ('eighti-mailcheck-v1-access.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-install-v2-access': ('eighti-install-v2-access.yaml', 'supabase-pg-re8ch'),
    'initial-eighti-install-access': ('eighti-install-access.yaml', 'supabase-pg-re8ch'),
    'initial-receiver-membership': ('receiver-membership.yaml', 'tenant-infrastructure'),
    'initial-billing-provider-access': ('billing-provider-access.yaml', 'supabase-pg-re8ch'),
    'initial-agent-channel-access': ('agent-channel-access.yaml', 'supabase-identity'),
    'initial-oauth-client-repair': ('oauth-client-repair.yaml', 'supabase-identity'),
    'initial-workload-executor-access': ('workload-executor-access.yaml', 'tenant-infrastructure'),
    'initial-workload-images-access': ('workload-images-access.yaml', 'tenant-infrastructure'),
    'initial-personal-database': ('personal-database.yaml', 'tenant-infrastructure'),
    'initial-merchant-exposure-limit': ('merchant-exposure-limit.yaml', 'tenant-infrastructure'),
    'initial-personal-network': ('personal-network.yaml', 'tenant-infrastructure'),
    'initial-centurion-owner-access': ('centurion-owner-access.yaml', 're8ch-centurion'),
    'initial-centurion-retire-access': ('centurion-retire-access.yaml', 'supabase-identity'),
    'initial-agent-enrollment-access': ('agent-enrollment-access.yaml', 'supabase-identity'),
    WRITER_SPACE: ('siren-writer-space.yaml', 'tenant-infrastructure'),
    WRITER_ACCOUNT: ('siren-writer-account.yaml', WRITER_NS),
    PAYMENT_TARGETS: ('siren-payment-targets.yaml', 'payments'),
    SOURCE_SPACE: ('source-custody-space.yaml', 'tenant-infrastructure'),
    SOURCE_CUSTODY: ('source-custody-access.yaml', SOURCE_NS),
    SOURCE_ACCESS: ('source-broker-access.yaml', 'tenant-infrastructure'),
    SOURCE_ENTRY: ('source-entry-access.yaml', 'tenant-infrastructure'),
    MERCHANT_PAIR: ('merchant-pair.yaml', 'ai-operations'),
    STEEL_RUNTIME: ('steel-trial-runtime.yaml', 'ai-operations'),
    STEEL_ACCESS: ('steel-trial-access.yaml', 'ai-operations'),
    MERCHANT_ACCESS: ('merchant-runtime-access.yaml', 'ai-operations'),
    MERCHANT_CHAT: ('merchant-console-v2.yaml', 'ai-operations'),
    MERCHANT_ACTION: ('merchant-console-v3.yaml', 'ai-operations'),
    MERCHANT_OPERATOR: ('merchant-console-v4.yaml', 'ai-operations'),
    'initial-merchant-identity-egress': ('merchant-identity-egress.yaml', 're8ch-default'),
    'initial-merchant-workspaces': ('merchant-workspaces', 're8ch-merchant'),
    'initial-merchant-signin': ('merchant-signin.yaml', 're8ch-merchant'),
    'initial-merchant-assets': ('merchant-assets.yaml', 're8ch-merchant'),
    'initial-merchant-origins': ('merchant-origins.yaml', 're8ch-merchant'),
    'initial-merchant-social': ('merchant-social.yaml', 're8ch-merchant'),
    'initial-merchant-relay': ('merchant-relay.yaml', 're8ch-merchant'),
    DESKTOP_ACCESS: ('catalog-desktop-access.yaml', DESKTOP_NAMESPACE),
    'initial-desktop-bindings': ('desktop-bindings.yaml', 'tenant-infrastructure'),
    **VNC_PROFILES,
    **pilot.PROFILES, **tenant_limit.PROFILES,
    'initial-direct-relay': ('merchant-direct-relay.yaml', 're8ch-merchant'),
    'initial-meta-wed2c': ('merchant-meta-a-wed2c.yaml', 're8ch-merchant'),
    'initial-merchant-web': ('merchant-direct-web.yaml', 're8ch-merchant'),
    'initial-merchant-metricool': ('merchant-metricool.yaml', 're8ch-merchant'),
    MERCHANT_CLOUD: ('merchant-cloud.yaml', 're8ch-default'),
    EXPOSURE_ACCESS: ('public-exposure-access.yaml', 'tenant-infrastructure'),
    'initial-siren-payment-guard': ('siren-payment-guard.yaml', 'payments'),
    INPUT_AUTH: ('input-auth-egress.yaml', 'tenant-infrastructure'),
    SIREN_PROVIDER: ('siren-provider.yaml', PROVIDER_NS),
    NUCLIO_OBSERVER: ('nuclio-observer.yaml', 'nuclio'),
    'initial-input-grant-access': ('input-grant-access.yaml', 'auth'),
    'initial-siren-preflight-access': ('siren-preflight-access.yaml', 'supabase-pg-re8ch'),
    'initial-node-device-access': ('node-device-access.yaml', 'supabase-identity'),
    'initial-sign-in-feedback-access': ('sign-in-feedback-access.yaml', 'supabase-identity'),
    'initial-resource-tree-access': ('resource-tree-access.yaml', 'supabase-identity'),
    'initial-agent-key-access': ('agent-key-access.yaml', 'supabase-identity'),
    'initial-tenant-agent-migrations': ('tenant-agent-migrations.yaml', 'supabase-identity'),
    'initial-penrose-authentication': ('authentication-penrose.yaml', 'kube-system'),
    'initial-identity-supplier-transfer': ('identity-supplier-transfer.yaml', 'kube-system'),
    CENTURION_PROXY: ('centurion-image.json', 're8ch-centurion'),
    CENTURION_RPC: ('centurion-rpc.json', 're8ch-centurion'),
    CENTURION_IMAGE: ('centurion-image.json', 're8ch-centurion'),
    CENTURION: ('centurion-r640.yaml', 're8ch-centurion'),
    'initial-siren-score': ('siren-score.yaml', 'scheduler-system'),
    'initial-siren-capacity': ('siren-capacity.yaml', 'scheduling-system'),
    'initial-siren-admit': ('siren-admit.yaml', 'kyverno'),
    'initial-siren-retire-score': ('siren-retire-score.yaml', 'scheduler-system'),
    'initial-siren-retire-capacity': ('siren-retire-capacity.yaml', 'scheduling-system'),
    'initial-siren-controller-source': ('siren-controller-source.yaml', 'scheduling-system'),
    MERCHANT_QUOTA: ('merchant-quota.yaml', 'kyverno'),
    SIREN_PLACEMENT: ('siren-placement.yaml', 'kyverno'),
    SIREN_PROOF_V2: ('siren-proof-v2.yaml', 'scheduler-system'),
    SIREN_PROOF: ('siren-proof.yaml', 'scheduler-system'),
    PENROSE_SOURCE: ('penrose-source.yaml', 'scheduling-system'),
    SIREN_SETTLEMENT: ('siren-settlement.yaml', 'supabase-pg-re8ch'),
    READER_CERT: ('reader-certificate.yaml', 'storage-fabric'),
    **{name: (name[8:]+'.yaml', 'storage-fabric') for name in READER_PROFILES},
    REGISTRY_PROMOTION: (PROMOTION_SOURCE, 'tenant-infrastructure'),
    'initial-compocv-processor-access': ('compocv-processor-access.yaml', 'compocv'),
    'initial-farseer-access': ('farseer-access.yaml', 're8ch-farseer'),
    'initial-eclipse-create': ('eclipse-create.yaml', 're8ch-default'),
    'initial-eclipse-access': ('eclipse-access.yaml', 're8ch-default'),
    'initial-tenant-workload-account': ('tenant-workload-account.yaml', 're8ch-default'),
    'initial-installation-reviewer': ('installation-reviewer.yaml', 'auth'),
    'initial-agent-event-route-state': ('agent-event-route-state.yaml', 'tenant-infrastructure'),
    'initial-agent-runtime-metadata-read': ('agent-runtime-metadata-read.yaml', 're8ch-default'),
    'initial-agent-town-egress-access': ('agent-town-egress-access.yaml', 'egress-fabric'),
    'initial-cube-network-activation-r2-access': ('cube-network-activation-r2-access.json', 'cube-trial'),
    'initial-cube-network-activation-r3-access': ('cube-network-activation-r3-access.json', 'cube-trial'),
    'initial-agent-town-pump-custody-access': ('agent-town-pump-custody-access.yaml', 'credential-broker'),
    'initial-agent-town-pump-api-egress': ('agent-town-pump-api-egress.yaml', 'tenant-infrastructure'),
    'initial-network-customer-artifact': ('network-customer-artifact.yaml', 'ai-operations'),
    'initial-agent-town-immutable-oidc-subject': ('agent-town-immutable-oidc-subject.yaml', 'kube-system'),
    'initial-cube-network-activation-access': ('cube-network-activation-runtime-access.yaml', 'cube-trial'),
    'initial-tenant-api-cube-access': ('tenant-api-cube-access.yaml', 'cube-trial'),
    'initial-tenant-api-aurora-key-read': ('tenant-api-aurora-key-read.yaml', 'tenant-infrastructure'),
    'initial-authentication-config-handoff': ('authentication-config-handoff.yaml', 'kube-system'),
    'initial-agent-custody-route-access': ('agent-custody-route-access.yaml', 'tenant-infrastructure'),
    'initial-agent-town-codex-access': ('agent-town-codex-runtime-access.yaml', 'tenant-infrastructure'),
    'initial-cube-egress-maintenance-access': ('cube-egress-maintenance-runtime-access.yaml', 'cube-trial'),
    'initial-journal-install': ('release-transaction-journal-bootstrap.yaml', 'ai-operations'),
    'initial-projection-consumer': ('release-projection-consumer-bootstrap.yaml', 'api-conformance-runners'),
    'initial-conformance-crd-handoff': ('release-projection-controller-bootstrap.yaml', 'api-conformance-system'),
    'initial-identity-cli-access': ('identity-access-supabase-identity-executor-access.yaml', 'supabase-identity'),
    'initial-broker-network': ('broker-network-bootstrap.yaml', 'tenant-infrastructure'),
    'initial-user-hub-access': ('user-hub-runtime-access.yaml', 'auth'),
    'initial-projection-controller': ('release-projection-controller-bootstrap.yaml', 'api-conformance-system'),
}
import receiver_initial as receiver
PROFILES.update(receiver.PROFILES)
from independent_runtime_bootstrap import PROFILES as RUNTIME_PROFILES
PROFILES.update({name: ('independent_runtime_bootstrap.py', namespace) for name, namespace in RUNTIME_PROFILES.items()})

REGISTRY = 'oci://ghcr.io/re8ch/service-backend-release/platform-root-'
WORKFLOW = '.github/workflows/platform-root-bootstrap.yml'
OWNER_CREDENTIAL = 'X509SHA256=9606ff2724c7cf23573d0cc9e678193571fa73b3a11c090ba442e458d28701f1'
KUBECONFIG = '/etc/rancher/k3s/k3s.yaml'
STATE_ROOT = Path('/var/lib/re8ch-platform-initial')


BROKER_POLICY = 'networking.k8s.io/NetworkPolicy/tenant-infrastructure/agent-federation-controller'

SUPERVISOR_BINDING = 'rbac.authorization.k8s.io/RoleBinding/tenant-infrastructure/observability-chart-birfucate-metering-agent-town-supervisor'

from tenant_api_worker_access import PROFILES as WORKER_PROFILES

CUSTOMER_ARTIFACT_PROFILE='initial-network-customer-artifact'
METADATA_PROFILE='initial-agent-runtime-metadata-read'
EGRESS_PROFILE='initial-agent-town-egress-access'
R2_PROFILE='initial-cube-network-activation-r2-access'
R3_PROFILE='initial-cube-network-activation-r3-access'
EVENT_STATE_PROFILE='initial-agent-event-route-state'
PUMP_CUSTODY_PROFILE='initial-agent-town-pump-custody-access'
PUMP_EGRESS_PROFILE='initial-agent-town-pump-api-egress'
EXACT_APPROVALS={'initial-merchant-exposure-limit':'issue://re8ch/service-backend/5973',SIREN_PROVIDER:'issue://re8ch/service-backend/5806',WRITER_SPACE:'issue://re8ch/service-backend/5803',WRITER_ACCOUNT:'issue://re8ch/service-backend/5803',PAYMENT_TARGETS:'issue://re8ch/service-backend/5791','initial-input-grant-access':'issue://re8ch/service-backend/5757',INPUT_AUTH:'issue://re8ch/service-backend/5757',NUCLIO_OBSERVER:'issue://re8ch/service-backend/5746','initial-siren-payment-guard':'issue://re8ch/service-backend/5751','initial-personal-database':'issue://re8ch/service-backend/5694','initial-personal-network':'issue://re8ch/service-backend/5659','initial-workload-images-access':'issue://re8ch/service-backend/5639','initial-workload-executor-access':'issue://re8ch/service-backend/5667','initial-centurion-owner-access':'issue://re8ch/service-backend/5577','initial-eighti-inbox-v1-access':'issue://re8ch/service-backend/5558','initial-eighti-hive-v1-access':'issue://re8ch/service-backend/6143','initial-eighti-hive-v2-access':'issue://re8ch/service-backend/6152','initial-eighti-mesh-v1-access':'issue://re8ch/service-backend/6140','initial-eighti-renew-v1-access':'issue://re8ch/service-backend/6138','initial-eighti-peer-v1-access':'issue://re8ch/service-backend/6032','initial-eighti-maildiag-v1-access':'issue://re8ch/service-backend/6038','initial-eighti-mailcheck-v1-access':'issue://re8ch/service-backend/6036',receipts.PROFILE:'issue://re8ch/service-backend/5519',CERT_ZONE:'issue://re8ch/service-backend/5514',RESTORE_GROUP:CATALOG_APPROVAL,RETIRE_GROUP:CATALOG_APPROVAL,GUARD_UPGRADE:CATALOG_APPROVAL,CATALOG_GUARD:'issue://re8ch/service-backend/5472',CATALOG_IMAGE:'issue://re8ch/service-backend/5460',PILLARS:'issue://re8ch/service-backend/5438','initial-invocation-rest-access':'issue://re8ch/service-backend/5309','initial-catalog-approval-access':'issue://re8ch/service-backend/5313','initial-catalog-invocation-access':'issue://re8ch/service-backend/5303','initial-catalog-native-mcp-access':'issue://re8ch/service-backend/5298','initial-eighti-catalog-supplier-access':'issue://re8ch/service-backend/5465','initial-certificate-placement':'issue://re8ch/service-backend/5511','initial-eighti-plugin-route':'issue://re8ch/service-backend/5509','initial-eighti-invocation-tls':'issue://re8ch/service-backend/5506','initial-eighti-openapi-access':'issue://re8ch/service-backend/5682','initial-eighti-metered-access':'issue://re8ch/service-backend/5489','initial-eighti-resolver-access':'issue://re8ch/service-backend/5476','initial-harbor-dispatch-access':'issue://re8ch/service-backend/5271','initial-harbor-session-access':'issue://re8ch/service-backend/5268','initial-harbor-review-access':'issue://re8ch/service-backend/5265','initial-receiver-membership':'issue://re8ch/service-backend/5261','initial-eighti-install-v2-access':'issue://re8ch/service-backend/5257','initial-eighti-install-input':'issue://re8ch/service-backend/5250','initial-eighti-install-access':'issue://re8ch/service-backend/5240','initial-harbor-membership-access':'issue://re8ch/service-backend/5237','initial-eighti-publish-access':'issue://re8ch/service-backend/5231','initial-billing-provider-access':'issue://re8ch/service-backend/5227','initial-agent-channel-access':'issue://re8ch/service-backend/5217','initial-receipt-writer':'issue://re8ch/service-backend/5167','initial-receipt-namespace':'issue://re8ch/service-backend/5167','initial-oauth-client-repair':'issue://re8ch/service-backend/5157','initial-centurion-retire-access':'issue://re8ch/service-backend/5555','initial-agent-enrollment-access':'issue://re8ch/service-backend/5552','initial-node-device-access':'issue://re8ch/service-backend/5709','initial-sign-in-feedback-access':'issue://re8ch/service-backend/5833','initial-resource-tree-access':'issue://re8ch/service-backend/5839','initial-siren-preflight-access':'issue://re8ch/service-backend/5722','initial-agent-key-access':'issue://re8ch/service-backend/5540','initial-tenant-agent-migrations':'issue://re8ch/service-backend/5141','initial-installation-reviewer':'issue://re8ch/service-backend/4863','initial-identity-supplier-transfer':'issue://re8ch/service-backend/4544',EVENT_STATE_PROFILE:'issue://re8ch/service-backend/4526',METADATA_PROFILE:'issue://re8ch/service-backend/4497',EGRESS_PROFILE:'issue://8iops/agent-gitops/827',R2_PROFILE:'issue://8iops/agent-gitops/829',R3_PROFILE:'issue://8iops/agent-gitops/845',PUMP_CUSTODY_PROFILE:'issue://re8ch/service-backend/4514',PUMP_EGRESS_PROFILE:'issue://re8ch/service-backend/4514'}

EXACT_APPROVALS['initial-vnc-access'] = 'issue://re8ch/service-backend/6080'
EXACT_APPROVALS[VNC_NETWORK] = 'issue://re8ch/service-backend/6090'
EXACT_APPROVALS[READER_CERT] = 'issue://re8ch/service-backend/5777'
EXACT_APPROVALS.update(dict.fromkeys((SOURCE_SPACE, SOURCE_CUSTODY, SOURCE_ACCESS), 'issue://re8ch/service-backend/5843'))
EXACT_APPROVALS[SOURCE_ENTRY] = 'issue://re8ch/service-backend/5851'
EXACT_APPROVALS[MERCHANT_PAIR] = 'issue://re8ch/service-backend/5959'
EXACT_APPROVALS[STEEL_RUNTIME] = 'issue://re8ch/service-backend/5950'
EXACT_APPROVALS[STEEL_ACCESS] = 'issue://re8ch/service-backend/5948'
EXACT_APPROVALS[MERCHANT_ACCESS] = 'issue://re8ch/service-backend/5961'
EXACT_APPROVALS[MERCHANT_CHAT] = 'issue://re8ch/service-backend/5963'
EXACT_APPROVALS[MERCHANT_ACTION] = 'issue://re8ch/service-backend/5965'
EXACT_APPROVALS[MERCHANT_OPERATOR] = 'issue://re8ch/service-backend/5967'
EXACT_APPROVALS['initial-merchant-identity-egress'] = 'issue://re8ch/service-backend/5969'
EXACT_APPROVALS['initial-merchant-workspaces'] = 'issue://re8ch/service-backend/5990'
EXACT_APPROVALS['initial-merchant-signin'] = 'issue://re8ch/service-backend/5993'
EXACT_APPROVALS['initial-merchant-assets'] = 'issue://re8ch/service-backend/5997'
EXACT_APPROVALS['initial-merchant-origins'] = 'issue://re8ch/service-backend/6000'
EXACT_APPROVALS[MERCHANT_QUOTA] = 'issue://re8ch/service-backend/6003'
EXACT_APPROVALS['initial-merchant-social'] = 'issue://re8ch/service-backend/6005'
EXACT_APPROVALS['initial-merchant-relay'] = 'issue://re8ch/service-backend/6014'
EXACT_APPROVALS.update(dict.fromkeys(tenant_limit.PROFILES, 'issue://re8ch/service-backend/6113'))
EXACT_APPROVALS[pilot.INGRESS] = 'issue://re8ch/service-backend/6101'
EXACT_APPROVALS.update(dict.fromkeys(pilot.EXISTING, 'issue://re8ch/service-backend/6107'))
EXACT_APPROVALS[DESKTOP_ACCESS] = 'issue://re8ch/service-backend/6076'
EXACT_APPROVALS['initial-desktop-bindings'] = 'issue://re8ch/service-backend/6077'
EXACT_APPROVALS['initial-direct-relay'] = 'issue://re8ch/service-backend/6125'
EXACT_APPROVALS['initial-meta-wed2c'] = 'issue://re8ch/service-backend/6128'
EXACT_APPROVALS['initial-merchant-web'] = 'issue://re8ch/service-backend/6121'
EXACT_APPROVALS['initial-merchant-metricool'] = 'issue://re8ch/service-backend/6042'
EXACT_APPROVALS[MERCHANT_CLOUD] = 'issue://re8ch/service-backend/5969'
EXACT_APPROVALS[EXPOSURE_ACCESS] = 'issue://re8ch/service-backend/5859'
EXACT_APPROVALS[SIREN_SETTLEMENT] = 'issue://re8ch/service-backend/5793'
EXACT_APPROVALS.update(dict.fromkeys(READER_PROFILES, 'issue://re8ch/service-backend/5769'))
EXACT_APPROVALS[CENTURION_PROXY] = 'issue://re8ch/service-backend/5547'
EXACT_APPROVALS[CENTURION_RPC] = 'issue://re8ch/service-backend/5557'
EXACT_APPROVALS[CENTURION_IMAGE] = 'issue://re8ch/service-backend/5545'
EXACT_APPROVALS[CENTURION] = 'issue://re8ch/service-backend/5539'
EXACT_APPROVALS['initial-penrose-authentication']='issue://re8ch/service-backend/5582'
EXACT_APPROVALS.update(dict.fromkeys(SIREN_ACCESS, 'issue://re8ch/service-backend/5584'))
EXACT_APPROVALS.update(dict.fromkeys(SIREN_CUTOVER, 'issue://re8ch/service-backend/5586'))
EXACT_APPROVALS.update(dict.fromkeys([SIREN_PLACEMENT, SIREN_PROOF_V2], 'issue://re8ch/service-backend/5588'))
EXACT_APPROVALS[SIREN_PROOF] = 'issue://re8ch/service-backend/5584'
EXACT_APPROVALS.update(dict.fromkeys(kubevirt.PROFILES, 'issue://re8ch/service-backend/6065'))
EXACT_APPROVALS[PENROSE_SOURCE] = 'issue://re8ch/service-backend/5578'
EXACT_APPROVALS[REGISTRY_PROMOTION] = 'issue://re8ch/service-backend/6191'
EXACT_APPROVALS['initial-compocv-processor-access'] = 'issue://re8ch/service-backend/6183'
EXACT_APPROVALS['initial-farseer-access'] = 'issue://re8ch/service-backend/6168'
EXACT_APPROVALS['initial-eclipse-create'] = 'issue://re8ch/service-backend/5604'
EXACT_APPROVALS['initial-eclipse-access'] = 'issue://re8ch/service-backend/5597'
EXACT_APPROVALS['initial-tenant-workload-account'] = 'issue://re8ch/service-backend/5488'
EXACT_APPROVALS.update(dict.fromkeys(receiver.PROFILES, 'issue://re8ch/service-backend/5175'))
EXACT_APPROVALS.update({name: 'issue://re8ch/service-backend/4665' for name in RUNTIME_PROFILES})

def egress_namespace(executor,expected=None):
    value=json.loads(executor.command(['kubectl','get','namespace','egress-fabric','-o','json']).stdout)
    uid=value.get('metadata',{}).get('uid')
    if value.get('kind')!='Namespace' or value.get('metadata',{}).get('name')!='egress-fabric' or not uid or value.get('metadata',{}).get('deletionTimestamp') or (expected and uid!=expected):
        raise ValueError('the existing egress namespace identity must be preserved')
    return uid

AUTH_PROFILES={'initial-penrose-authentication','initial-authentication-config-handoff','initial-agent-town-immutable-oidc-subject','initial-identity-supplier-transfer'}
ACTIVATION_PROFILE='initial-cube-network-activation-access'

ROUTE_PROFILE='initial-agent-custody-route-access'
ROUTE_ID='gateway.networking.k8s.io/HTTPRoute/tenant-infrastructure/agent-session-custody'

def existing_custody_route(executor, expected_uid=None):
    value=json.loads(executor.command(['kubectl','get','httproute.gateway.networking.k8s.io','agent-session-custody','-n','tenant-infrastructure','-o','json']).stdout)
    meta=value.get('metadata',{})
    if (value.get('apiVersion')!='gateway.networking.k8s.io/v1' or value.get('kind')!='HTTPRoute'
        or meta.get('name')!='agent-session-custody' or meta.get('namespace')!='tenant-infrastructure'
        or not meta.get('uid') or (expected_uid is not None and meta['uid']!=expected_uid)):
        raise ValueError('pre-existing custody route is missing or was replaced')
    return {'object':ROUTE_ID,'uid':meta['uid']}


EXISTING_TARGETS={**tenant_limit.EXISTING,
                  **pilot.EXISTING, READER_CERT:(READER_CERT_ID,'reader_certificate_uid'),
                  CERT_ZONE:(CERT_ID,'invocation_certificate_uid'),RESTORE_GROUP:(RETIRE_ID,'catalog_group_uid'),RETIRE_GROUP:(RETIRE_ID,'catalog_group_uid'),GUARD_UPGRADE:(GUARD_ID,'catalog_guard_uid'),'initial-agent-town-codex-access':(SUPERVISOR_BINDING,'supervisor_binding_uid'),
                  'initial-broker-network':(BROKER_POLICY,'broker_policy_uid'),
                  'initial-identity-cli-access':('rbac.authorization.k8s.io/Role/supabase-identity/identity-access-domain-supabase-identity','identity_role_uid'),
                  'initial-user-hub-access':('rbac.authorization.k8s.io/Role/auth/auth-gateway-runtime-release','user_hub_role_uid')}


def merchant_quota_version(executor, desired):
    live = json.loads(executor.command(['kubectl', 'get', 'clusterpolicy', 'generate-tenant-resource-boundaries',
                                       '--show-managed-fields', '-o', 'json']).stdout)
    meta, spec = live['metadata'], live['spec']
    owners = [(f['manager'], f['operation']) for f in meta['managedFields']
              if 'f:rules' in f.get('fieldsV1', {}).get('f:spec', {})]
    if (object_identity(live) != MERCHANT_QUOTA_ID or meta.get('deletionTimestamp')
            or meta.get('uid') != desired['metadata']['uid']
            or owners != [('siren-penrose', 'Update')]
            or digest(canonical(spec)) != MERCHANT_QUOTA_SOURCE
            or digest(canonical({**spec, **desired['spec']})) != MERCHANT_QUOTA_TARGET):
        raise ValueError('quota owner, source or destination changed')
    return meta['resourceVersion']


class Executor(SharedExecutor):
    """The shared executor with one fixed policy's existing-object precondition."""
    def with_audit(self, objects, operation, *, artifact_digest=None):
        audited=SharedExecutor.with_audit(objects,operation,artifact_digest=artifact_digest)
        if getattr(self,'initial_profile',None) in {ACTIVATION_PROFILE,R2_PROFILE,R3_PROFILE}:
            self.activation_audited_objects=audited
            self.activation_audited_operation=operation['operationId']
            self.activation_boundary_complete=False
            self.activation_r2_complete=False
            self.activation_r3_complete=False
        return audited

    def create_exact_seed(self, items, manager, dry_run, force, existing):
        # An SSA upsert could adopt a racing object. Use atomic create even after a clean preview.
        expected = self.create_only_expected
        if (force or existing or manager != 're8ch-release/platform-root-' + self.initial_profile
                or any(expected.get(object_identity(item)) != item for item in items)):
            raise ValueError('profile requires the exact create-only seed')
        for item in items:
            if self.initial_profile == kubevirt.FOUNDATION and item['kind'] == 'Node':
                # This signed member is strictly existing-only. CAS one absent label,
                # omitting generic delivery annotations and disallowing automatic retries.
                live = kubevirt.pilot(self, unbound=True)
                if live['uid'] != self.kubevirt_pilot_uid:
                    raise ValueError('pilot node replaced after preview')
                patch = kubevirt.pilot_identity()
                patch['metadata'].update(uid=live['uid'], resourceVersion=live['resourceVersion'])
                super().apply([patch], manager, dry_run)
                if not dry_run:
                    if kubevirt.pilot(self)['uid'] != self.kubevirt_pilot_uid:
                        raise ValueError('pilot node replaced during installation')
                    self.create_only_uids[object_identity(item)] = live['uid']
                continue
            args = ['kubectl', 'create', '--field-manager=' + manager, '-f', '-', '-o', 'json']
            if dry_run:
                args.append('--dry-run=server')
            if self.initial_profile == pilot.INGRESS and item['kind'] == 'CiliumNetworkPolicy':
                if pilot.preflight(self, pilot.INGRESS, self.pilot_window) != self.pilot_source:
                    raise ValueError('desktop isolation changed after preview')
            if self.initial_profile == DESKTOP_ACCESS and not dry_run and item['kind'] != 'ConfigMap':
                if desktop_prerequisites(self, DESKTOP_WINDOW) != self.desktop_prerequisites:
                    raise ValueError('desktop access identity changed after planning')
            if self.initial_profile == 'initial-input-grant-access' and item['kind'] == 'Role':
                check_input_bindings(self, installed=False)
            if self.initial_profile in {WRITER_SPACE, WRITER_ACCOUNT}:
                check_writer_boundary(self,self.initial_profile)
            if self.initial_profile == SIREN_PROVIDER:
                require_unbound_provider(self)
            if self.initial_profile == SOURCE_CUSTODY:
                readback(self, SOURCE_SPACE)
            if self.initial_profile == PAYMENT_TARGETS:
                readback(self, 'initial-siren-payment-guard')
            if self.initial_profile == receipts.PROFILE and item['kind'] == 'Secret':
                result = receipts.create(self, args, item)
            else:
                if self.initial_profile == receipts.PROFILE and item['kind'] == 'Job':
                    receipts.preflight(self, self.receipt_window)
                result = json.loads(self.command(args, json.dumps(item), timeout=120).stdout)
            if object_identity(result) != object_identity(item) or result['apiVersion'] != item['apiVersion']:
                raise ValueError('unexpected initial resource')
            if self.initial_profile in {DESKTOP_ACCESS, pilot.INGRESS}:
                for field in ('spec', 'specs', 'rules', 'subjects', 'roleRef'):
                    if result.get(field) != item.get(field):
                        raise ValueError('desktop admission changed network or executor authority')
            if self.initial_profile in {SIREN_PROVIDER,WRITER_ACCOUNT,'initial-tenant-workload-account'} and item['kind'] == 'ServiceAccount':
                if result.get('automountServiceAccountToken') is not False or result.get('imagePullSecrets') or result.get('secrets'):
                    raise ValueError('unexpected tenant workload service account defaults')
            if item['kind'] == 'Tenant' and result.get('spec') != item['spec']:
                raise ValueError('unexpected Pillars tenant spec')
            if self.initial_profile == kubevirt.FOUNDATION and item['kind'] == 'Namespace':
                labels = result['metadata'].get('labels', {})
                if labels.get('tenancy.re8ch.com/tenant') or labels.get('pod-security.kubernetes.io/enforce') != 'privileged':
                    raise ValueError('unexpected KubeVirt namespace admission')
            if self.initial_profile not in {WRITER_SPACE, SOURCE_SPACE, kubevirt.FOUNDATION} and item['kind'] == 'Namespace' and result['metadata'].get('labels', {}).get('tenancy.re8ch.com/tenant') != 'pillars-infra':
                raise ValueError('unexpected Pillars namespace owner')
            if not dry_run:
                uid = result['metadata'].get('uid')
                if not isinstance(uid, str) or not uid:
                    raise ValueError('missing initial resource UID')
                item['metadata']['uid'] = uid
                self.create_only_uids[object_identity(item)] = uid
            self.record_job_ssa(item, dry_run, 'accepted')

    def apply(self, objects, field_manager, dry_run, force_objects=None, require_existing=False):
        profile=getattr(self,'initial_profile',None)
        if profile == VNC_NETWORK:
            if (set(force_objects or ()) != set(VNC_IDENTITIES)
                    or field_manager != 're8ch-release/platform-root-initial-vnc-network'):
                raise ValueError('merchant VNC migration scope changed')
            for item in objects:
                item['metadata'].update(vnc_version(self, item))
        if profile == 'initial-merchant-exposure-limit':
            for item in objects:
                if item['kind'] != 'Tenant':
                    continue
                live = json.loads(self.command(['kubectl','get','tenants.tenancy.re8ch.com','re8ch','-o','json']).stdout)
                meta, spec = live['metadata'], live['spec']
                if (meta['uid'] != item['metadata']['uid'] or meta.get('deletionTimestamp')
                        or spec.get('lifecycle') != 'Active'
                        or spec.get('exposurePolicy',{}).get('maxPublicEndpoints',5) not in (5,7)):
                    raise ValueError('unexpected re8ch tenant or exposure limit')
                item['metadata']['resourceVersion'] = meta['resourceVersion']
        if profile in {'initial-personal-network','initial-personal-database'}:
            for item in objects:
                if item['kind'] != 'Tenant':
                    continue
                live = json.loads(self.command(['kubectl','get','tenants.tenancy.re8ch.com','personal-standard','-o','json']).stdout)
                added = 'personal-standard-database' if profile == 'initial-personal-database' else 'personal-standard-network'
                prior = [g for g in item['spec']['grants'] if g['name'] != added]
                meta = live['metadata']
                if (meta['uid'] != item['metadata']['uid'] or meta.get('deletionTimestamp')
                        or live['spec'].get('lifecycle') != 'Active' or live['spec']['grants'] != prior):
                    raise ValueError('personal tenant identity or grants changed before publication')
                item['metadata']['resourceVersion'] = meta['resourceVersion']
        if profile in SIREN_CUTOVER and profile != SIREN_CONTROLLER:
            for item in objects:
                if item['kind'] != 'Role':
                    continue
                meta = item['metadata']
                live = json.loads(self.command(['kubectl', 'get', 'role', meta['name'],
                                               '-n', meta['namespace'], '-o', 'json']).stdout)
                reduced = [{**rule, 'verbs': ['get']} for rule in live['rules'] if 'get' in rule['verbs']]
                if (meta.get('uid') != live['metadata']['uid'] or reduced != item['rules']
                        or len(reduced) != len(live['rules']) or live['metadata'].get('deletionTimestamp')):
                    raise ValueError('legacy scheduling role changed before retirement')
                meta['resourceVersion'] = live['metadata']['resourceVersion']
        if profile == MERCHANT_QUOTA:
            for item in objects:
                if object_identity(item) != MERCHANT_QUOTA_ID:
                    continue
                if (field_manager != 're8ch-release/platform-root-initial-merchant-quota'
                        or set(force_objects or ()) != {MERCHANT_QUOTA_ID}
                        or set(item['spec']) != {'rules'}):
                    raise ValueError('invalid merchant quota authority')
                item['metadata']['resourceVersion'] = merchant_quota_version(self, item)
        if profile == SIREN_PLACEMENT:
            for item in objects:
                if object_identity(item) != SIREN_POLICY_ID:
                    continue
                live = json.loads(self.command(['kubectl', 'get', 'clusterpolicy',
                                               'audit-placement-class-contract', '-o', 'json']).stdout)
                if (item['metadata'].get('uid') != live['metadata']['uid']
                        or digest(canonical(live['spec'])) != 'sha256:c4ca18a97b516c289b0afe6c68cc5be217684bbf5263a887704318d6920fefc8'
                        or live['metadata'].get('deletionTimestamp')):
                    raise ValueError('original placement policy changed before adoption')
                item['metadata']['resourceVersion'] = live['metadata']['resourceVersion']
        if profile in CENTURION_GENERATION:
            if profile == CENTURION_RPC:
                baseline = centurion_baseline()
            for item in objects:
                if item['kind'] != 'StatefulSet':
                    continue
                meta = item['metadata']
                live = json.loads(self.command(['kubectl', 'get', 'statefulset', meta['name'],
                                               '-n', meta['namespace'], '-o', 'json']).stdout)
                if (live['metadata']['uid'] != meta['uid'] or live['metadata']['generation'] != CENTURION_GENERATION[profile]
                        or live['metadata'].get('deletionTimestamp')):
                    raise ValueError('Centurion workload drift or replacement')
                if profile == CENTURION_RPC:
                    original = baseline[meta['name']]
                    current = live['spec']['template']['spec']
                    for key, expected in original['spec']['template']['spec'].items():
                        actual = [{'name': c['name'], 'image': c['image']} for c in current[key]]
                        if actual != expected:
                            raise ValueError('Centurion runtime image drift')
                meta['resourceVersion'] = live['metadata']['resourceVersion']
        if profile == kubevirt.PLACEMENT:
            if (field_manager != 're8ch-release/platform-root-' + profile
                    or set(force_objects or ()) != {kubevirt.DEPLOYMENT} or require_existing):
                raise ValueError('invalid KubeVirt placement authority')
            for item in objects:
                if item['kind'] == 'ConfigMap':
                    self.create_exact_seed([item], field_manager, dry_run, set(), False)
                    continue
                patch, = kubevirt.objects(profile)
                if self.create_only_expected.get(kubevirt.DEPLOYMENT) != item or item['spec'] != patch['spec']:
                    raise ValueError('unexpected KubeVirt placement patch')
                uid = self.placement_uid
                # Send only the pinned required affinity, never delivery annotations.
                patch['metadata'].update(kubevirt.placement_version(self, uid))
                super().apply([patch], field_manager, dry_run, force_objects)
                if not dry_run:
                    kubevirt.placement_version(self, uid, installed=True)
                    item['metadata']['uid'] = uid
                    self.create_only_uids[kubevirt.DEPLOYMENT] = uid
            return
        if profile in CREATE_ONLY_PROFILES:
            return self.create_exact_seed(objects, field_manager, dry_run, force_objects, require_existing)
        if profile in RUNTIME_PROFILES:
            import independent_runtime_bootstrap as runtime
            import runtime_projection_metadata as metadata
            if force_objects or require_existing or not getattr(self, 'runtime_binding', None):
                raise ValueError('fixed runtime seed requires its no-force dependency proof')
            for item in objects:
                source_item=item
                identity=object_identity(item)
                # The accepted-state object is handled by the unchanged bounded executor.
                desired=next((d for d in runtime.desired_objects(profile) if object_identity(d)==identity),None)
                if desired is None:
                    if identity!='core/ConfigMap/'+RUNTIME_PROFILES[profile]+'/'+state_configmap_name('platform-root-'+profile):
                        raise ValueError('unknown object cannot enter the fixed runtime executor')
                    super().apply([item],field_manager,dry_run,force_objects,require_existing)
                    continue
                live=runtime.get(self,desired)
                expected=self.runtime_binding['existing'].get(identity)
                if live is not None:
                    if not expected or live.get('metadata',{}).get('uid') != expected:
                        raise ValueError('runtime seed target appeared or changed after the reviewed plan')
                    runtime.check_live(desired,live,uid=expected,metadata_only=item['kind']=='Secret')
                    item=json.loads(json.dumps(item))
                    item['metadata'].update({k:live['metadata'][k] for k in ('uid','resourceVersion')})
                elif expected:
                    raise ValueError('runtime seed target disappeared after the reviewed plan')
                if item['kind']=='Secret':
                    if field_manager != metadata.MANAGER:
                        raise ValueError('projection must use the reviewed future owner field manager')
                    # Never send an empty SSA for an existing projection: that
                    # can prune keys owned by an earlier invocation's manager.
                    observed=live['metadata'] if live is not None else metadata.request(item['metadata']['name'],desired=item,dry_run=dry_run)
                    if not dry_run:
                        self.runtime_binding['existing'][identity]=observed['uid']
                        source_item['metadata']['uid']=observed['uid']
                else:
                    super().apply([item],field_manager,dry_run,force_objects,require_existing)
                    if not dry_run:
                        self.runtime_binding['existing'][identity]=item['metadata']['uid']
                        source_item['metadata']['uid']=item['metadata']['uid']
            return None
        if profile==ACTIVATION_PROFILE:
            from cube_network_activation_access import apply_boundary,apply_reconcile_slice
            if dry_run:
                objects=apply_boundary(self,objects,True,field_manager)
            else:
                objects=apply_reconcile_slice(self,objects,field_manager)
        if profile==R2_PROFILE:
            from cube_network_activation_r2_access import apply_slice
            objects=apply_slice(self,objects,field_manager,dry_run)
        if profile==R3_PROFILE:
            from cube_network_activation_r3_access import apply_slice
            objects=apply_slice(self,objects,field_manager,dry_run)
        if profile==EGRESS_PROFILE:
            egress_namespace(self,getattr(self,'egress_namespace_uid',None))
        if profile in WORKER_PROFILES:
            from tenant_api_worker_access import verify
            if not getattr(self,'worker_dependencies',None):raise ValueError('existing worker dependency proof required')
            verify(self,profile,self.worker_dependencies)
        if profile==ROUTE_PROFILE:
            if not getattr(self,'custody_route_uid',None):raise ValueError('existing route UID proof required')
            existing_custody_route(self,self.custody_route_uid)
        if profile in EXISTING_TARGETS:
            target,attribute=EXISTING_TARGETS[profile]
            guarded=[]
            for item in objects:
                if object_identity(item)==target:
                    if profile in tenant_limit.PROFILES:
                        tenant_limit.patch(self, profile, item, field_manager, force_objects, dry_run)
                        continue
                    if profile in pilot.EXISTING:
                        pilot.guard_patch(self, profile, item, field_manager, force_objects, dry_run=dry_run)
                        continue
                    item=json.loads(json.dumps(item))
                    if profile == CERT_ZONE:
                        if item['spec'] != invocation_spec('eighti-invocation.re8ch.com'):
                            raise ValueError('unexpected invocation certificate destination')
                        item['metadata'].update(invocation_version(self))
                    elif profile in {RESTORE_GROUP, RETIRE_GROUP}:
                        version, delivery = catalog_retirement(self, after=profile == RESTORE_GROUP)
                        if delivery != self.catalog_delivery or item.get('subjects') != catalog_binding_subjects(profile) or item['roleRef'] != {'apiGroup':'rbac.authorization.k8s.io','kind':'Role','name':'customer-catalog-image'}:
                            raise ValueError('unexpected Catalog retirement request')
                        item['metadata'].update(version)
                    elif profile == READER_CERT:
                        item['metadata'].update(reader_certificate_version(self, item))
                    elif profile == GUARD_UPGRADE:
                        if digest(canonical(item['spec'])) != catalog_destination():
                            raise ValueError('unexpected guard destination')
                        item['metadata'].update(catalog_guard_version(self))
                    elif profile in {'initial-identity-cli-access','initial-user-hub-access'}:
                        from identity_cli_access import verify_existing
                        _,observed=verify_existing(self,item,profile)
                        if getattr(self,attribute,observed['uid'])!=observed['uid']:
                            raise ValueError('existing identity Role was replaced')
                        item['metadata'].update(observed)
                    else:
                        if getattr(self,attribute,None):
                            item['metadata']['uid']=getattr(self,attribute)
                        item=self.with_existing_versions([item])[0]
                    setattr(self,attribute,item['metadata']['uid'])
                guarded.append(item)
            objects=guarded
        return super().apply(objects,field_manager,dry_run,force_objects,require_existing)


def invocation_spec(host):
    return {'secretName': 'eighti-invocation-tls', 'privateKey': {'rotationPolicy': 'Always'},
            'dnsNames': [host], 'issuerRef': {'name': 're8ch-service-dns01',
            'kind': 'ClusterIssuer', 'group': 'cert-manager.io'}}


def invocation_version(executor):
    live = json.loads(executor.command(['kubectl', 'get', 'certificate', 'eighti-invocation',
                                        '-n', 'tenant-infrastructure', '-o', 'json']).stdout)
    meta = live['metadata']
    annotations = meta.get('annotations', {})
    if (meta.get('uid') != '5f3c8a50-1f71-4774-9ccd-c3a4a5920dcf'
            or meta.get('generation') != 1 or meta.get('deletionTimestamp')
            or annotations.get('delivery.re8ch.com/release-id') != 'platform-root-initial-eighti-invocation-tls'
            or annotations.get('delivery.re8ch.com/artifact-digest') != 'sha256:fc0d2bb94935dd0bed14428483e974b92bd5c0bce8aaa445b1bad00ad8f2f014'
            or live['spec'] != invocation_spec('eighti-invocation.service.re8ch.com')
            or not any(c['type'] == 'Ready' and c['status'] == 'False' and c['reason'] == 'DoesNotExist'
                       for c in live['status']['conditions'])):
        raise ValueError('invocation certificate changed or already issued')
    return {key: meta[key] for key in ('uid', 'resourceVersion')}


def centurion_baseline():
    return {d['metadata']['name']: d for d in objects(CENTURION_IMAGE) if d['kind'] == 'StatefulSet'}


def objects(profile):
    if profile not in PROFILES:
        raise ValueError('unknown fixed initial profile')
    filename, namespace = PROFILES[profile]
    if profile == REGISTRY_PROMOTION:
        docs = list(yaml.safe_load_all((ROOT / PROMOTION_SOURCE).read_text()))
    elif profile in pilot.PROFILES:
        docs = [pilot.policy(profile)]
    elif profile in tenant_limit.PROFILES:
        docs = [tenant_limit.desired(profile)]
    elif profile in kubevirt.PROFILES:
        docs = kubevirt.objects(profile)
    elif profile == 'initial-merchant-workspaces':
        from merchant.workspaces import infrastructure, portal_policy
        docs = infrastructure() + [portal_policy()]
    elif profile == MERCHANT_PAIR:
        import merchant_pair
        docs = merchant_pair.objects()
    elif profile == MERCHANT_CHAT:
        base = ROOT/'operations/releases'
        docs = [yaml.safe_load((base/'platform-root-seed'/filename).read_text())]
        docs[0]['data'] = {'controller.mjs': (base/'merchant/controller-v2.mjs').read_text(),
                           'console.html': (base/'merchant/console.html').read_text()}
    elif profile == MERCHANT_ACTION:
        base = ROOT/'operations/releases'
        docs = [yaml.safe_load((base/'platform-root-seed'/filename).read_text())]
        docs[0]['data'] = {'controller.mjs': (base/'merchant/controller-v3.mjs').read_text(),
                           'console.html': (base/'merchant/console.html').read_text()}
    elif profile == MERCHANT_OPERATOR:
        base = ROOT/'operations/releases'
        docs = [yaml.safe_load((base/'platform-root-seed'/filename).read_text())]
        docs[0]['data'] = {'controller.mjs': (base/'merchant/controller-v4.mjs').read_text(),
                           'console.html': (base/'merchant/console-v4.html').read_text()}
    elif profile == MERCHANT_CLOUD:
        base = ROOT/'operations/releases'
        docs = list(yaml.safe_load_all((base/'platform-root-seed'/filename).read_text()))
        docs[0]['data'] = {'controller.mjs': (base/'merchant/controller-v5.mjs').read_text(),
                           'console.html': (base/'merchant/console-v4.html').read_text(),
                           'cloud.mjs': (base/'merchant/cloud.mjs').read_text()}
    elif profile in CENTURION_GENERATION:
        seeds = ROOT/'operations/releases/platform-root-seed'
        lock = json.loads((seeds/'centurion-image.json').read_text())
        if digest(canonical(lock)) != 'sha256:87b941733bfa35448125422ace635334ac3ccfd3ddc4746026c30f4dd41801ac':
            raise ValueError('Centurion image lock changed')
        if profile == CENTURION_RPC:
            release = json.loads((seeds/filename).read_text())
            if digest(canonical(release)) != 'sha256:c26bfbc63790cc89aab558c0a0e95a3efb5645f8854dfbc230bbe547ee1c802e':
                raise ValueError('Centurion RPC release changed')
            lock['image'] = release['image']
        docs = []
        for base in objects(CENTURION):
            if base['kind'] != 'StatefulSet':
                continue
            name = base['metadata']['name']
            containers = {key: [{'name': container, 'image': lock['image']}]
                          for key, container in [('containers', 'codex'), ('initContainers', 'acceptance')]}
            if profile == CENTURION_PROXY:
                proxy = 'http://mihomos-node-cn-local.egress-fabric.svc.cluster.local:17891'
                env = [{'name': key, 'value': proxy} for key in ('HTTPS_PROXY', 'https_proxy')]
                containers = {'containers': [{'name': 'codex', 'env': env}]}
            docs.append({'apiVersion': 'apps/v1', 'kind': 'StatefulSet',
                         'metadata': {'namespace': namespace, 'name': name, 'uid': lock['uids'][name]},
                         'spec': {'template': {'spec': containers}}})
    elif profile in receiver.PROFILES:
        docs=receiver.desired_objects(profile)
    elif profile in RUNTIME_PROFILES:
        from independent_runtime_bootstrap import desired_objects
        docs=desired_objects(profile)
    elif profile==METADATA_PROFILE:
        from agent_runtime_metadata_read import desired_object
        docs=[desired_object()]
    elif profile==R2_PROFILE:
        from cube_network_activation_r2_access import desired_objects
        docs=desired_objects()
    elif profile==R3_PROFILE:
        from cube_network_activation_r3_access import desired_objects
        docs=desired_objects()
    elif profile==CUSTOMER_ARTIFACT_PROFILE:
        from network_customer_artifact_projection import secret_object
        docs=[secret_object()]
    elif profile in AUTH_PROFILES:
        from authentication_config_handoff import desired_object
        docs=[desired_object(profile)]
    else:
        docs = [d for d in yaml.safe_load_all((ROOT/'operations/releases/platform-root-seed'/filename).read_text()) if d]
    if profile=='initial-conformance-crd-handoff':
        docs=[d for d in docs if d['kind']=='CustomResourceDefinition' and d['metadata']['name']=='apiconformanceruns.conformance.re8ch.com']
    if profile in pilot.PROFILES:
        expected = {pilot.RECEIVER if profile in (pilot.INGRESS, pilot.RETIRE) else pilot.ISOLATION}
    elif profile in receiver.PROFILES or profile in kubevirt.PROFILES:
        expected={object_identity(d) for d in docs}
    elif profile in RUNTIME_PROFILES:
        from independent_runtime_bootstrap import desired_objects
        expected={object_identity(d) for d in desired_objects(profile)}
    elif profile==METADATA_PROFILE:
        from agent_runtime_metadata_read import ROLE_ID
        expected={ROLE_ID}
    elif profile==R2_PROFILE:
        expected={'admissionregistration.k8s.io/ValidatingAdmissionPolicy/_/'+n for n in ('cube-network-activation-release-boundary','cube-egress-maintenance-release-boundary')}|{'rbac.authorization.k8s.io/Role/cube-trial/agent-runtime-exact-cube-network-activation'}
    elif profile in {GUARD_UPGRADE, CATALOG_GUARD}:
        expected = {'admissionregistration.k8s.io/'+kind+'/_/re8ch-customer-catalog-image'
                    for kind in ('ValidatingAdmissionPolicy','ValidatingAdmissionPolicyBinding')}
        catalog.guard_spec(docs, CATALOG_LOCK)
        if profile == GUARD_UPGRADE:
            docs = [d for d in docs if d['kind'] == 'ValidatingAdmissionPolicy']
            expected = {GUARD_ID}
    elif profile in {CATALOG_IMAGE, RESTORE_GROUP, RETIRE_GROUP}:
        expected = {'core/ConfigMap/payments/ssa-state-main-commerce-billing-customer-catalog',
                    'rbac.authorization.k8s.io/Role/payments/customer-catalog-image',
                    'rbac.authorization.k8s.io/RoleBinding/payments/customer-catalog-image'}
        if digest(canonical(docs)) != 'sha256:c6aa86e7ec11c12b56972c91d9fcba4b9247ab637a6ea7cb3ac683cab36f1b39':
            raise ValueError('customer catalog grant differs from approved inventory')
        if profile in {RESTORE_GROUP, RETIRE_GROUP}:
            docs = [(d if profile == RESTORE_GROUP else dict(d, subjects=[])) for d in docs if d['kind']=='RoleBinding']
            docs[0]['metadata'].setdefault('annotations', {})[catalog.GENERATION] = catalog.marker(CATALOG_LOCK)
            expected = {RETIRE_ID}
    elif profile == 'initial-merchant-exposure-limit':
        if digest(canonical(docs)) != 'sha256:b370224aea5971a07adaf4d569c0d5dcf787ce3c24f6e65d6312eb206d88eefa':
            raise ValueError('unexpected tenant exposure limit')
        expected = {'tenancy.re8ch.com/Tenant/_/re8ch'}
    elif profile in {'initial-personal-network','initial-personal-database'}:
        approved = {'initial-personal-network': 'sha256:99041f80098ef364de2fce32379d8b7c3e9a0118f7f24cc37746380c9a3373f6',
                    'initial-personal-database': 'sha256:858a238e5f7ca86868f616840080e769e980c0a069b62412e66446528bb2e06f'}
        if digest(canonical(docs)) != approved[profile]:
            raise ValueError('personal tenant grants differ from reviewed inventory')
        expected={'tenancy.re8ch.com/Tenant/_/personal-standard'}
    elif profile == PILLARS:
        if digest(canonical(docs)) != 'sha256:0982cdea3080e8423f04f8337bdb297962a8e8cf1f81201c8d5bc071eb75d3a5':
            raise ValueError('Pillars seed differs from reviewed inventory')
        expected={'core/Namespace/_/pillars-infra-identity', 'tenancy.re8ch.com/Tenant/_/pillars-infra'}
    elif profile=='initial-receipt-namespace':
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:cc34bf8f3591be2cc5cbf465dc5df0c7bbd1ff0a54090f7c899f782e293aa165':
            raise ValueError('receipt access differs from approved scope')
        expected={object_identity(d) for d in docs}
    elif profile=='initial-receipt-writer':
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:9a8b9a7ab4da2113af4c088a6d05a933b1fcb562030965a4436d4469aee51f23':
            raise ValueError('receipt access differs from approved scope')
        expected={object_identity(d) for d in docs}
    elif profile=='initial-invocation-rest-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-billing/customer-invocation-rest-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:c155a084859167ab3c0ecf1975906e609ece4296a29c31f5f8a7f46e43ead2bf':
            raise ValueError('customer resolver grant differs from approved scope')
    elif profile=='initial-catalog-approval-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-catalog-approval-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:a8bc0544c304b98b1853e6988e3b4d21999b2a8cd0e9dac2a79973e5f252b840':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-catalog-invocation-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-catalog-invocation-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:25c256e5e5b65ab171db1583d79a7b182fce483fd7e9a57bedcebe5ceacd8a43':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-catalog-native-mcp-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-catalog-native-mcp-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:c6511fae70744027ffa56e330aeab978cf35d9eee2b10dc87cfddf7d6f698b9a':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-catalog-supplier-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-catalog-supplier-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:d0187b75287923296c22715853571524c6aaa41192138118eab18595c56bd176':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-certificate-placement':
        expected={'helm.cattle.io/HelmChartConfig/kube-system/cert-manager'}
        if digest(canonical(docs))!='sha256:ae258f21a0d62efd303b9d1797e787369570fec041a96b1d0e47462c34844f50':
            raise ValueError('certificate reconciliation placement differs from approved scope')
    elif profile == CERT_ZONE:
        expected = {CERT_ID}
        if len(docs) != 1 or docs[0]['spec'] != invocation_spec('eighti-invocation.re8ch.com'):
            raise ValueError('certificate zone change exceeds scope')
    elif profile=='initial-eighti-plugin-route':
        expected={'gateway.networking.k8s.io/HTTPRoute/tenant-infrastructure/eighti-plugin-mcp'}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:6d8721baa4eb1da1566f5dda862d9c26215b316db8d13949e04521accfaf682b':
            raise ValueError('8i plugin route differs from approved scope')
    elif profile == receipts.PROFILE:
        expected = {'batch/Job/observability-ai/eighti-receipts-v1', 'core/Secret/observability-ai/eighti-receipts-v1'}
        if digest(canonical(docs)) != 'sha256:ce8f5c54f04765530d2c59f16c1f4c880a5905bfdb26fbc996e69ade553ee0ba':
            raise ValueError('unexpected metering template')
    elif profile=='initial-eighti-invocation-tls':
        expected={'core/Service/tenant-infrastructure/eighti-invocation',
                  'networking.k8s.io/NetworkPolicy/tenant-infrastructure/eighti-invocation',
                  'cert-manager.io/Certificate/tenant-infrastructure/eighti-invocation'}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:8a2ef1572e170d0fc55802df16f965c8f522df7d82c446b4c919c6e7f7cd0bc9':
            raise ValueError('8i invocation transport differs from approved scope')
    elif profile=='initial-eighti-openapi-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-openapi-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:f0d79fccfd6393b8c64ae824843105ae1bb63c7aec24f1b42500a77e93e66d1a':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-metered-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-metered-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:a9cb1d2a0c8bb5b85c6c935aeffc6a7507009fd550a0c9725f1b5435bdd62c35':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-resolver-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-resolver-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:58933bd9e82f3bb066e80a0b7d7b5d2a0af86bc3de2c3e6f23035970cf66b967':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-harbor-dispatch-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-identity/customer-harbor-dispatch-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:f97660f41a7d376540006c823b20a76583029ef5ddd719fd06e2505d6035a377':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-harbor-session-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-identity/customer-harbor-session-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:4148cbbac1c16f647d235065f70b1ebdc0c79282de8314cdd345a0124dea6288':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-harbor-review-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-identity/customer-harbor-review-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:5f632ee62ef8e1f24aa83e97adf93f0aa78a1cf3b0d479e431ef2042b5db7a83':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-harbor-membership-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-identity/customer-harbor-membership-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:8ff38a9585aa1c23dba1add3e5b918b798300e8a585c2d3c8e001f782520734b':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-publish-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-publish-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:5d2f56a6d3bb57106e3100ddc62e9a0d1267bab1e2f1de02d1822101076bc9e8':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-install-input':
        expected={'core/ConfigMap/supabase-pg-re8ch/billing-eighti-install-input-v1'}
        if digest(canonical(docs))!='sha256:1cb68f5a991daa6d0bf2b3ff1e0aaf623da0728096a40374d7b100990bbae47d':
            raise ValueError('8i installation identity differs from reviewed installation')
    elif profile=='initial-eighti-inbox-v1-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-inbox-v1-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:8def908652b31f5860898e5644020d6110e766beaa0c04088b03df8b7aebcf1e':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-hive-v1-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-hive-v1-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:cd6aff9e12b8ffade7161f4c194443c0b9a3ea7c0de75583d3421177dd9abdce':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-hive-v2-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-hive-v2-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:e3b44ea8f6cd5d258a1cdadbb6552d513c8d66965c6146095d6b29083b641c03':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-mesh-v1-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-mesh-v1-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:38782c938cb04989becf4d66467cd738b178cfb5cb0f90ce9fac05063684fff2':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-peer-v1-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-peer-v1-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:c18c32a720df4905c81b2021693020a967fd9904c7b0aac16aa0a6ea14ff417b':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-maildiag-v1-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-maildiag-v1-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:76d02a64bbee8cbea38184b36556d9b73e2bc8afc9c6ba5119c34dd3f99a2e74':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-mailcheck-v1-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-mailcheck-v1-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:d5138e65aa2ab529fb1326da70142c60cf2885ab953fbeb5a0b1c07a0e00291c':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-renew-v1-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-renew-v1-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:bf842e894c9710d1009d42ea5b6a1676d20666f6e52f8d30755639800c5a6aed':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-install-v2-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-install-v2-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:6fb73ccf64878933c1ec9e1587c3f142d337d7701324c33f19a394acf8a01f06':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-eighti-install-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-eighti-install-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:166b742ffe4b979e7f72ad7e61b153510a2503529eea94c4f7c305df3e5b834b':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-receiver-membership':
        expected={'cilium.io/CiliumNetworkPolicy/tenant-infrastructure/session-custody-membership'}
        if digest(canonical(docs))!='sha256:566ca089883557c83fa4d44c1411233b786c2adad9af072b16e1e76b59540de1':
            raise ValueError('receiver membership policy differs from approved scope')
    elif profile=='initial-billing-provider-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-billing-provider-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:3eb6f7af756a8657ab1d133cdf620519057c9913cabaedff790ee0c2371529aa':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-agent-channel-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-identity/customer-agent-channel-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:09e1c10e6a73ba43f2dfa36372d7a7b2b462ce6bee14f9394371c52f78c6b639':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-oauth-client-repair':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-identity/customer-oauth-client-repair'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:d43470a029336872a3f9b03b43a95db11f90aae7155d7fd3e629dca37e0c1f16':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-centurion-owner-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/re8ch-centurion/agent-runtime-exact-centurion'
                  for kind in ('Role','RoleBinding')}
        expected.add('core/ConfigMap/re8ch-centurion/ssa-state-agent-runtime-exact-centurion')
        expected.update('core/Secret/re8ch-centurion/'+name+'-login' for name in
                        json.loads((ROOT/'operations/releases/platform-root-seed/centurion-image.json').read_text())['uids'])
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:ffa13cd1cb2f2c61e6bbdf70366a89927f473a8114a9b3356d65ede14506bf03':
            raise ValueError('Centurion release access differs from approved scope')
    elif profile=='initial-centurion-retire-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-identity/customer-centurion-retire-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:b3b2b82c4bc49a5d4d37079f77a4ee1eb7989c6d3cb0783562860fde1f46a5ee':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile in {WRITER_SPACE, WRITER_ACCOUNT}:
        fixed = ({'apiVersion':'v1','kind':'Namespace','metadata':{'name':WRITER_NS,
                  'labels':{'pod-security.kubernetes.io/enforce':'restricted'}}}
                 if profile == WRITER_SPACE else
                 {'apiVersion':'v1','kind':'ServiceAccount','metadata':{'name':WRITER_NAME,'namespace':WRITER_NS},
                  'automountServiceAccountToken':False})
        if docs != [fixed]:
            raise ValueError('only exact unbound writer identity permitted')
        expected = {object_identity(fixed)}
    elif profile == SOURCE_SPACE:
        fixed = {'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {
            'name': SOURCE_NS, 'labels': {'pod-security.kubernetes.io/enforce': 'restricted'}}}
        if docs != [fixed]:
            raise ValueError('only the exact source custody namespace permitted')
        expected = {object_identity(fixed)}
    elif profile == SOURCE_CUSTODY:
        expected = {'rbac.authorization.k8s.io/' + kind + '/' + SOURCE_NS + '/' + name
                    for kind in ('Role', 'RoleBinding') for name in ('runtime-source-broker', 'harbor-supply-chain')}
        if digest(canonical(sorted(docs, key=object_identity))) != 'sha256:fb238f85b80f10071b9d927fb67fae1232a288428db0221610ca9b63d02d5602':
            raise ValueError('source custody access differs from reviewed scope')
    elif profile == SOURCE_ACCESS:
        release = 'agent-runtime-exact-runtime-source-broker'
        expected = {'core/ConfigMap/tenant-infrastructure/ssa-state-' + release,
                    'rbac.authorization.k8s.io/Role/tenant-infrastructure/' + release,
                    'rbac.authorization.k8s.io/RoleBinding/tenant-infrastructure/' + release,
                    'rbac.authorization.k8s.io/ClusterRole/_/runtime-source-broker-token-review',
                    'rbac.authorization.k8s.io/ClusterRoleBinding/_/runtime-source-broker-token-review'}
        if digest(canonical(sorted(docs, key=object_identity))) != 'sha256:902f9b96789907d81592aaea8649b902cab0ebf4b7659325387b774c14a229d2':
            raise ValueError('source broker access differs from reviewed scope')
    elif profile == SOURCE_ENTRY:
        expected = {'rbac.authorization.k8s.io/' + kind + '/tenant-infrastructure/agent-runtime-exact-runtime-source-broker-entry'
                    for kind in ('Role', 'RoleBinding')}
        if digest(canonical(sorted(docs, key=object_identity))) != 'sha256:188667340b60f9d71d903166465b8fe5811c42b5075c74cd50ab7e8ceded9e34':
            raise ValueError('source entry access differs from reviewed scope')
    elif profile == MERCHANT_PAIR:
        expected = {'core/ConfigMap/ai-operations/merchant-console',
                    'networking.k8s.io/NetworkPolicy/ai-operations/merchant-private',
                    'cilium.io/CiliumNetworkPolicy/ai-operations/merchant-private'}
        expected.update(f'{kind}/ai-operations/merchant-{slot}' for slot in ('a', 'b')
                        for kind in ('apps/Deployment', 'core/PersistentVolumeClaim'))
        if digest(canonical(sorted(docs, key=object_identity))) != 'sha256:9c8b7040b733a4d3b9a3b7c3cdf31d1babf0d05d028ca28c71f6629bf85cde42':
            raise ValueError('Merchant workspaces differ from reviewed inventory')
    elif profile == STEEL_RUNTIME:
        expected = {'apps/Deployment/ai-operations/steel-trial',
                    'networking.k8s.io/NetworkPolicy/ai-operations/steel-trial'}
        if digest(canonical(sorted(docs, key=object_identity))) != 'sha256:d8aef283b02a32ef103a7354ebb259e85b8dddb4a839d38d60770ec30a1e1058':
            raise ValueError('Steel trial differs from the reviewed offline pair')
    elif profile == STEEL_ACCESS:
        release = 'agent-runtime-exact-steel-trial'
        expected = {'core/ConfigMap/ai-operations/ssa-state-' + release,
                    'rbac.authorization.k8s.io/Role/ai-operations/' + release,
                    'rbac.authorization.k8s.io/RoleBinding/ai-operations/' + release}
        if digest(canonical(sorted(docs, key=object_identity))) != 'sha256:571cc6e421ca058d721f75fda08f644fbf10c164cfc82704aabe80fe7b8ff5ea':
            raise ValueError('Steel trial grants differ from reviewed scope')
    elif profile == MERCHANT_CHAT:
        expected = {'core/ConfigMap/ai-operations/merchant-console-v2'}
        if digest(canonical(docs)) != 'sha256:f4e56fce085a3f1979450ef1dfd20fa741cf6e3acd3efb09c1253b64a507e936':
            raise ValueError('Merchant chat differs from reviewed scope')
    elif profile == MERCHANT_ACTION:
        expected = {'core/ConfigMap/ai-operations/merchant-console-v3'}
        if digest(canonical(docs)) != 'sha256:9edd8295b180832a832c6c500ba363ea059b9e838385f700db5546c4ea7c75c7':
            raise ValueError('Merchant chat differs from reviewed scope')
    elif profile == MERCHANT_OPERATOR:
        expected = {'core/ConfigMap/ai-operations/merchant-console-v4'}
        if digest(canonical(docs)) != 'sha256:46f8d7da8eb4c620c96320ce03ea7d9d0509aa51369879a615124a9c07d82a59':
            raise ValueError('Merchant chat differs from reviewed scope')
    elif profile == 'initial-merchant-identity-egress':
        expected = {'cilium.io/CiliumNetworkPolicy/re8ch-default/merchant-identity-egress'}
        if digest(canonical(docs)) != 'sha256:c0b73b4d7b37b2b983151efe4283b0b5b65084207e573c7eda06b00a751fbab4':
            raise ValueError('Merchant identity egress differs from reviewed scope')
    elif profile == 'initial-merchant-workspaces':
        if digest(canonical(docs)) != 'sha256:d4134c2e02067140653122cf18e3fd34e48d3fa60ff5062c97ec2f35aebee29d':
            raise ValueError('Merchant workspace inventory differs from reviewed scope')
        expected = {object_identity(d) for d in docs}
    elif profile == 'initial-merchant-signin':
        if digest(canonical(docs)) != 'sha256:e7bccf88fab459f06f85d4d7203a4b1c99d7a500226f209d8ed9e8a0db08df70':
            raise ValueError('Merchant login redirects differ from reviewed scope')
        expected = {'cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-'+platform+'-a-signin'
                    for platform in ('jd','admitad')}
    elif profile == 'initial-merchant-assets':
        if digest(canonical(docs)) != 'sha256:677bae203b9756f13ee4d615e84b545e5ed5566bd1c14cc46cd1ac21850b00cc':
            raise ValueError('Merchant render assets differ from reviewed scope')
        expected = {'cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-'+platform+'-a-assets'
                    for platform in ('wed2c', 'jd', 'amazon', 'ebay', 'metricool', 'taobao', 'cj', 'hypersku', 'litcommerce')}
    elif profile == 'initial-merchant-origins':
        if digest(canonical(docs)) != 'sha256:cdaba7cd30566212f81d35e79a9dcb88fd7a425aab4fa23c249d707090b887f0':
            raise ValueError('Merchant required origins differ from reviewed scope')
        expected = {'cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-'+platform+'-a-origins'
                    for platform in ('wed2c', 'jd', 'amazon', 'cj', 'admitad', 'channable')}
    elif profile == 'initial-merchant-social':
        if digest(canonical(docs)) != 'sha256:94a63303698d9c09e74fd178bce4ca0ed1c6a15e488ce4cd608244fa74fbd627':
            raise ValueError('Merchant required origins differ from reviewed scope')
        expected = {'cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-'+platform+'-a-social'
                    for platform in ('meta', 'youtube', 'instagram', 'tiktok')}
    elif profile == 'initial-merchant-relay':
        if digest(canonical(docs)) != 'sha256:eec179c6ac4f66173c11c6063295af587784ef85e1fc345c4d403356c3e39569':
            raise ValueError('Merchant required origins differ from reviewed scope')
        expected = {'cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-'+platform+'-a-relay'
                    for platform in ('meta', 'youtube', 'instagram', 'tiktok')} | {'cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-relay'}
    elif profile == DESKTOP_ACCESS:
        if digest(canonical(docs)) != 'sha256:6052e23cd4614f35960dea74a0390ce03275bc8ca0f99e41b22f9ee61660760e':
            raise ValueError('Catalog desktop policy or executor authority differs from review')
        expected = {'cilium.io/CiliumNetworkPolicy/re8ch-desktop/catalog-desktop-isolation',
                    'rbac.authorization.k8s.io/Role/re8ch-desktop/catalog-desktop-executor',
                    'rbac.authorization.k8s.io/RoleBinding/re8ch-desktop/catalog-desktop-executor'}
    elif profile == 'initial-desktop-bindings':
        if digest(canonical(docs)) != 'sha256:a58583924f500a1067e47be5b1a6e6e2a5ea9eb97e043eff20160a27898acf36':
            raise ValueError('desktop identity binding differs from the reviewed resources')
        expected = {'core/ConfigMap/tenant-infrastructure/catalog-desktop-bindings',
                    'rbac.authorization.k8s.io/Role/tenant-infrastructure/catalog-desktop-bindings',
                    'rbac.authorization.k8s.io/RoleBinding/tenant-infrastructure/catalog-desktop-bindings'}
    elif profile == 'initial-vnc-network':
        if digest(canonical(docs)) != 'sha256:905ce94b13d0ab78dbf2804bff6450fb6b0f9e2f46f3084de31d490a5d75d3ae':
            raise ValueError('merchant VNC policy differs from reviewed scope')
        expected = {'cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-pilot-vnc'}
    elif profile == 'initial-vnc-access':
        if digest(canonical(docs)) != 'sha256:2ff2c8e5a6fc045b1b67ca8fb8b8a9d54a4e0826a1a57d9a26c458a3632bd3af':
            raise ValueError('merchant VNC grant differs from reviewed scope')
        expected = {'rbac.authorization.k8s.io/Role/re8ch-desktop/merchant-pilot-vnc',
                    'rbac.authorization.k8s.io/RoleBinding/re8ch-desktop/merchant-pilot-vnc'}
    elif profile == 'initial-direct-relay':
        if digest(canonical(docs)) != 'sha256:a5cf38f7ba9f7df61501203d8fee1dc08cd1a5cd32894ae8df3d3554d3652a15':
            raise ValueError('direct merchant relay policy pair changed')
        expected = {'cilium.io/CiliumNetworkPolicy/re8ch-merchant/' + name
                    for name in ('merchant-direct-relay', 'merchant-relay-direct')}
    elif profile == 'initial-meta-wed2c':
        if digest(canonical(docs)) != 'sha256:4e4e8f982172febfda161586c5fcb70ded218b756864427a0d149293388b612b':
            raise ValueError('Meta A WED2C policy changed')
        expected = {'cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-meta-a-wed2c'}
    elif profile == 'initial-merchant-web':
        if digest(canonical(docs)) != 'sha256:fb9d4534cdacd67563a4ab3217b60a9f2e08265a6e502aff92e86ed573d8e322':
            raise ValueError('direct merchant web policy changed')
        expected = {'cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-direct-web'}
    elif profile == 'initial-merchant-metricool':
        if digest(canonical(docs)) != 'sha256:f408983e390ad2d90703df4b116d0a4d6e460d5b3a95353cf26a9b22bab11dc6':
            raise ValueError('Metricool listener policy differs from reviewed scope')
        expected = {'cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-metricool-a-relay',
                    'cilium.io/CiliumNetworkPolicy/re8ch-merchant/merchant-relay-metricool-a'}
    elif profile == MERCHANT_CLOUD:
        expected = {'cert-manager.io/Certificate/re8ch-default/merchant-mcp-a',
                    'cert-manager.io/Certificate/re8ch-default/merchant-mcp-b',
                    'cilium.io/CiliumNetworkPolicy/re8ch-default/merchant-workspace-private',
                    'core/ConfigMap/re8ch-default/merchant-console-v5',
                    'core/Service/re8ch-default/merchant-mcp-a',
                    'core/Service/re8ch-default/merchant-mcp-b',
                    'networking.k8s.io/NetworkPolicy/re8ch-default/merchant-workspace-private'}
        if digest(canonical(sorted(docs,key=object_identity))) != 'sha256:32db295e834fdd7645e951aba959ce6c0e18744727d53caa5a551d947c58f9e1':
            raise ValueError('Merchant cloud differs from reviewed scope')
    elif profile == MERCHANT_ACCESS:
        release = 'agent-runtime-exact-merchant-pair'
        expected = {'core/ConfigMap/ai-operations/ssa-state-' + release,
                    'rbac.authorization.k8s.io/Role/ai-operations/' + release,
                    'rbac.authorization.k8s.io/RoleBinding/ai-operations/' + release}
        if digest(canonical(sorted(docs, key=object_identity))) != 'sha256:feb76a82478e3f6c080b9c07f7930f22267a96f55cc9be9384491f4883b80dc1':
            raise ValueError('Merchant pair grants differ from reviewed scope')
    elif profile == EXPOSURE_ACCESS:
        release = 'agent-runtime-exact-public-exposure'
        expected = {'admissionregistration.k8s.io/ValidatingAdmissionPolicy/_/public-exposure-route-boundary',
                    'admissionregistration.k8s.io/ValidatingAdmissionPolicyBinding/_/public-exposure-route-boundary',
                    'core/ConfigMap/tenant-infrastructure/ssa-state-' + release,
                    'rbac.authorization.k8s.io/ClusterRole/_/public-exposure',
                    'rbac.authorization.k8s.io/ClusterRoleBinding/_/public-exposure',
                    'rbac.authorization.k8s.io/Role/tenant-infrastructure/' + release,
                    'rbac.authorization.k8s.io/RoleBinding/tenant-infrastructure/' + release}
        if digest(canonical(sorted(docs, key=object_identity))) != 'sha256:becc8a51c2bfc07076887fba4717a757b7b96d7cd329bdb80bf24d9c15858255':
            raise ValueError('public exposure access differs from reviewed scope')
    elif profile == PAYMENT_TARGETS:
        targets = [{'apiVersion': 'v1', 'kind': 'Secret', 'type': 'Opaque',
                    'metadata': {'name': 'siren-' + provider + '-live', 'namespace': 'payments'}}
                   for provider in ('stripe', 'paypal')]
        if docs != targets:
            raise ValueError('only two empty Siren payment targets permitted')
        expected = {object_identity(item) for item in targets}
    elif profile=='initial-siren-payment-guard':
        expected={'admissionregistration.k8s.io/'+kind+'/_/siren-payment-credential-writer'
                  for kind in ('ValidatingAdmissionPolicy','ValidatingAdmissionPolicyBinding')}
        expected.add('rbac.authorization.k8s.io/Role/payments/siren-payment-credential-writer')
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:d64936d70dddabb0e4e716cc72e67f473f52b77283a176b8852e1d6ffb0e3071':
            raise ValueError('Siren payment guard differs from approved scope')
    elif profile == INPUT_AUTH:
        expected = {'cilium.io/CiliumNetworkPolicy/tenant-infrastructure/workload-input-auth'}
        if digest(canonical(docs)) != 'sha256:16fc18768062674993744ba73914021de25d7a4a7115f19097bff5dc9b9cdae3':
            raise ValueError('Workload decision egress differs from approved scope')
    elif profile == SIREN_PROVIDER:
        fixed = {'apiVersion': 'v1', 'kind': 'ServiceAccount',
                 'metadata': {'name': PROVIDER_NAME, 'namespace': PROVIDER_NS},
                 'automountServiceAccountToken': False}
        if docs != [fixed]:
            raise ValueError('only exact Siren provider identity permitted')
        expected = {object_identity(fixed)}
    elif profile == NUCLIO_OBSERVER:
        expected = {'core/ServiceAccount/nuclio/nuclio-' + name + '-observer'
                    for name in ('controller', 'dashboard')}
        expected.update('rbac.authorization.k8s.io/' + kind + '/nuclio/nuclio-' + name + '-observer'
                        for kind in ('Role', 'RoleBinding') for name in ('runtime', 'pod'))
        if digest(canonical(sorted(docs, key=object_identity))) != 'sha256:800e7d0b70758f52bddd925182fc11e70978acca954b3d1a024a081ed696e920':
            raise ValueError('Nuclio observer inventory differs from approved scope')
    elif profile == 'initial-input-grant-access':
        expected = {'core/ConfigMap/auth/workload-input-grants',
                    'core/ConfigMap/auth/ssa-state-identity-access-workload-inputs',
                    'rbac.authorization.k8s.io/Role/auth/identity-access-workload-inputs',
                    'rbac.authorization.k8s.io/RoleBinding/auth/identity-access-workload-inputs'}
        if digest(canonical(sorted(docs, key=object_identity))) != 'sha256:a401b47c9a951e111eb02485e9f1e69a6f357275619292fd892c4285516be000':
            raise ValueError('workload input grant access differs from approved scope')
    elif profile=='initial-siren-preflight-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-pg-re8ch/customer-siren-preflight-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:90bf46626b396726faaf47100843f169901ec7ad5b5d00f74132273f404dbbfd':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-node-device-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-identity/customer-node-device-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:180227c670151faaeb544e0cc80d07ac0c20e05fb13ea5313ff87de054b9d5f2':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-sign-in-feedback-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-identity/customer-sign-in-feedback-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:6c3e06a36a5d534d2a096bb3b113bb5b830b43bc35e4a6e2222fa2ffb603c9f2':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-resource-tree-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-identity/customer-resource-tree-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:c98123004bfb61d9b5045b80d98219bf4b3a40876fe9dd06aafb7fbae0fdba41':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-agent-enrollment-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-identity/customer-agent-enrollment-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:98591a2bd716eba2898212de729453a4e8d54a65ef3c66ac6c6709bd73058393':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-agent-key-access':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-identity/customer-agent-key-access'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:46c6b7ac9c1a44305d8b73f7cb25f9d7db26be1c9b9fb868a45497e903de8b79':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile=='initial-tenant-agent-migrations':
        expected={'rbac.authorization.k8s.io/'+kind+'/supabase-identity/customer-tenant-agent-migrations'
                  for kind in ('Role','RoleBinding')}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:6bbc21d6f81294d65a8515baefe3b0ee113c4b32a7b0d9983ed969eac2e98274':
            raise ValueError('customer migration grant differs from approved scope')
    elif profile in CENTURION_GENERATION:
        expected = {object_identity(d) for d in objects(CENTURION) if d['kind'] == 'StatefulSet'}
    elif profile == CENTURION:
        members = 'aurora eclipse magnetar nebula pulsar quasar redshift solaris supernova zenith'.split()
        expected = {f'{kind}/re8ch-centurion/centurion-{member}' for member in members
                    for kind in ('core/ServiceAccount', 'core/Service', 'apps/StatefulSet')}
        if digest(canonical(sorted(docs, key=object_identity))) != 'sha256:8231a16826c85a824f9f1ed1784957223107ca1235c5741d5171d7808417e61e':
            raise ValueError('Centurion acceptance inventory changed')
    elif profile in SIREN_CUTOVER:
        if digest(canonical(docs)) != SIREN_CUTOVER[profile]:
            raise ValueError('Siren cutover differs from the approved inventory')
        expected = {object_identity(item) for item in docs}
        if profile != SIREN_CONTROLLER and any(
                d['kind'] != 'Role' or not d['metadata'].get('uid') or
                any(rule['verbs'] != ['get'] for rule in d['rules']) for d in docs):
            raise ValueError('retired scheduling roles must be UID-bound and read-only')
    elif profile == MERCHANT_QUOTA:
        expected = {MERCHANT_QUOTA_ID}
        if digest(canonical(docs)) != 'sha256:0941060f965f5db9ab2b8599106b33c4744a916b8c89e2a8775b2ffb726cb3e4':
            raise ValueError('unexpected merchant quota projection')
    elif profile == SIREN_PLACEMENT:
        expected = {SIREN_POLICY_ID}
        if digest(canonical(docs)) != 'sha256:13faaa09889987e7b60b8cb88fcfee6cbd6765983f7bfaef6279e9e5e89a32a9' or docs[0]['spec']['validationFailureAction'] != 'Audit':
            raise ValueError('only the reviewed Siren placement audit is allowed')
    elif profile == SIREN_PROOF_V2:
        expected = {'batch/Job/scheduler-system/siren-scheduling-proof-5588'}
        if digest(canonical(docs)) != 'sha256:8ff0b57100abcbee2412694a4f193caa8915dd999e5d6f653672d64035b86508':
            raise ValueError('only the reviewed second scheduling proof is allowed')
    elif profile == SIREN_PROOF:
        expected = {'batch/Job/scheduler-system/siren-scheduling-proof-5584'}
        if digest(canonical(docs)) != 'sha256:ee46687301cd44d26525e3c6de638b0d0d881b8d5a15984cd1c45d9ccd45b0b2':
            raise ValueError('only the reviewed short-lived scheduling proof is allowed')
    elif profile in SIREN_ACCESS:
        name = profile.removeprefix('initial-')
        expected = {f'core/ConfigMap/{namespace}/ssa-state-{name}',
                    f'rbac.authorization.k8s.io/Role/{namespace}/{name}',
                    f'rbac.authorization.k8s.io/RoleBinding/{namespace}/{name}'}
        if digest(canonical(docs)) != SIREN_ACCESS[profile]:
            raise ValueError('Siren access must match the exact reviewed names and verbs')
    elif profile == PENROSE_SOURCE:
        expected = {
            'core/ConfigMap/scheduling-system/penrose-controller-source-g84b7f4526',
            'rbac.authorization.k8s.io/Role/scheduling-system/penrose-source-g84b7f4526',
            'rbac.authorization.k8s.io/RoleBinding/scheduling-system/penrose-source-g84b7f4526',
        }
        if digest(canonical(docs)) != 'sha256:7fe8f22b4b0be155353947f403637b7e93d533dbcca8a3a2559dd22705aa398f':
            raise ValueError('Penrose source seed must grant only exact-name get and patch')
    elif profile == READER_CERT:
        expected = {READER_CERT_ID}
        if digest(canonical(docs)) != 'sha256:b0e492b17e6dba0b0275aeb9a968ca7685cdaada60877b49ad2041afb225690e':
            raise ValueError('fixed reader certificate changed')
    elif profile == SIREN_SETTLEMENT:
        if digest(canonical(docs)) != 'sha256:739a183111b146133ab8afeddbe81dd2f69afe452715708fb8988d3984fc354f':
            raise ValueError('Siren settlement installer drift')
        expected = {kind + '/supabase-pg-re8ch/billing-siren-settlement-636'
                    for kind in ('batch/Job', 'core/ConfigMap', 'core/PersistentVolumeClaim')}
    elif profile == 'initial-reader-storage':
        if digest(canonical(docs)) != 'sha256:39994e9e586ab4036e799018cc17645f03f1c78e0be694ea5673e98b60c90f30':
            raise ValueError('fixed reader inventory changed')
        expected = {'cert-manager.io/Certificate/storage-fabric/workload-inputs-reader',
                    'core/PersistentVolumeClaim/storage-fabric/workload-inputs-fixture',
                    'networking.k8s.io/NetworkPolicy/storage-fabric/workload-inputs-fixture'}
    elif profile == 'initial-reader-seed':
        if digest(canonical(docs)) != 'sha256:8cf3a1d6e3fb0a749a73117e0623fc5121fb90920fa1a72feb7e9e30fbdd46e3':
            raise ValueError('fixed reader inventory changed')
        expected = {'batch/Job/storage-fabric/workload-inputs-fixture-v1'}
    elif profile == 'initial-reader-runtime':
        if digest(canonical(docs)) != 'sha256:6480fea4481418369eed9bdc5ff51ad24d5dcb0162c5bf8393936a9545a09bed':
            raise ValueError('fixed reader inventory changed')
        expected = {'apps/Deployment/storage-fabric/workload-inputs-reader',
                    'core/ConfigMap/storage-fabric/workload-inputs-reader-a31caf62a8107bed',
                    'core/Service/storage-fabric/workload-inputs-reader',
                    'networking.k8s.io/NetworkPolicy/storage-fabric/workload-inputs-reader'}
    elif profile == REGISTRY_PROMOTION:
        expected = {'core/Service/tenant-infrastructure/registry-promotion',
                    'apps/Deployment/tenant-infrastructure/registry-promotion',
                    'core/PersistentVolumeClaim/tenant-infrastructure/registry-promotion-state',
                    'networking.k8s.io/NetworkPolicy/tenant-infrastructure/registry-promotion-ingress'}
        if digest(canonical(docs)) != 'sha256:0320e4450c4b4a74417a350b504ebe40b4803a63c00ca9cc0324506272779245':
            raise ValueError('registry promotion private inventory drifted')
    elif profile == 'initial-compocv-processor-access':
        expected = {'core/ConfigMap/compocv/ssa-state-main-delivery-products-compocv-processor',
                    'rbac.authorization.k8s.io/Role/compocv/main-delivery-products-compocv-processor',
                    'rbac.authorization.k8s.io/RoleBinding/compocv/main-delivery-products-compocv-processor'}
        if digest(canonical(docs)) != 'sha256:b8ea2d70eec3f2d4bcda2596ef7eff3484f6e377c6cf2b624ecd4005bd6f81a4':
            raise ValueError('CompoCV processor access drifted')
    elif profile == 'initial-farseer-access':
        expected = {'core/ConfigMap/re8ch-farseer/ssa-state-main-delivery-products-re8ch-farseer-api',
                    'core/ServiceAccount/re8ch-farseer/farseer-runtime',
                    'rbac.authorization.k8s.io/Role/re8ch-farseer/main-delivery-products-re8ch-farseer-api',
                    'rbac.authorization.k8s.io/RoleBinding/re8ch-farseer/main-delivery-products-re8ch-farseer-api'}
        if digest(canonical(docs)) != 'sha256:4dc1cd2e1fdb4f2b176eb3ba7ca2a42aa4658a1d5cfa907777700f6bd0425c16':
            raise ValueError('Farseer delivery access drifted')
    elif profile == 'initial-eclipse-create':
        expected = {'rbac.authorization.k8s.io/Role/re8ch-default/main-delivery-products-re8ch-eclipse-create',
                    'rbac.authorization.k8s.io/RoleBinding/re8ch-default/main-delivery-products-re8ch-eclipse-create'}
        if digest(canonical(docs)) != 'sha256:c9c078ad1aa0e33b97a2826e923d66c217c1f632927e3972e36b5b9e45252d52':
            raise ValueError('Eclipse named creation permissions drifted')
    elif profile == 'initial-eclipse-access':
        expected = {'core/ConfigMap/re8ch-default/ssa-state-main-delivery-products-re8ch-eclipse',
                    'rbac.authorization.k8s.io/Role/re8ch-default/main-delivery-products-re8ch-eclipse',
                    'rbac.authorization.k8s.io/RoleBinding/re8ch-default/main-delivery-products-re8ch-eclipse'}
        if digest(canonical(docs)) != 'sha256:8a3d8f22c7d69f796d21c83b721721d7973403a072c55c08d5af78d530a53e0a':
            raise ValueError('Eclipse release permissions drifted')
    elif profile == 'initial-tenant-workload-account':
        expected = {'core/ServiceAccount/re8ch-default/tenant-workload'}
        if docs != [{'apiVersion': 'v1', 'kind': 'ServiceAccount',
                     'metadata': {'name': 'tenant-workload', 'namespace': 're8ch-default'},
                     'automountServiceAccountToken': False}]:
            raise ValueError('tenant workload identity must be tokenless and unbound')
    elif profile=='initial-workload-executor-access':
        expected = {
            'core/ConfigMap/tenant-infrastructure/ssa-state-agent-runtime-exact-workload-executor',
            'rbac.authorization.k8s.io/Role/tenant-infrastructure/agent-runtime-exact-workload-executor',
            'rbac.authorization.k8s.io/RoleBinding/tenant-infrastructure/agent-runtime-exact-workload-executor',
            'rbac.authorization.k8s.io/ClusterRole/_/catalog-workload-executor',
            'rbac.authorization.k8s.io/ClusterRole/_/catalog-registry-pull',
            'rbac.authorization.k8s.io/ClusterRole/_/catalog-tenant-delegation',
            'rbac.authorization.k8s.io/ClusterRoleBinding/_/catalog-tenant-delegation',
        }
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:dea4bc14af94f20c7dc3331e85e586e6c476924d65f5fffb00fef429fc3e8eb0':
            raise ValueError('workload executor access differs from reviewed role scope')
    elif profile=='initial-workload-images-access':
        expected = {
            'core/ConfigMap/tenant-infrastructure/ssa-state-agent-runtime-exact-workload-images',
            'rbac.authorization.k8s.io/Role/tenant-infrastructure/agent-runtime-exact-workload-images',
            'rbac.authorization.k8s.io/RoleBinding/tenant-infrastructure/agent-runtime-exact-workload-images',
        }
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:ef8a132284aab489578464a0d955c402766840b0a62c7c30cefcb8da31c1b7be':
            raise ValueError('workload image access differs from reviewed role scope')
    elif profile=='initial-installation-reviewer':
        expected={"core/ServiceAccount/auth/biziops-installation-reviewer","rbac.authorization.k8s.io/ClusterRole/_/biziops-installation-reviewer","rbac.authorization.k8s.io/ClusterRoleBinding/_/biziops-installation-reviewer"}
        if digest(canonical(sorted(docs,key=object_identity)))!='sha256:36adecccb22c62b56eeb3ef473040be6f33f6d7dd8441b5ebf79e622504718dd':
            raise ValueError('installation verifier must have TokenReview create only')
    elif profile==EVENT_STATE_PROFILE:
        expected={'core/ConfigMap/tenant-infrastructure/ssa-state-agent-runtime-exact-agent-custody-route'}|{'rbac.authorization.k8s.io/'+kind+'/tenant-infrastructure/agent-event-route-state-release' for kind in ('Role','RoleBinding')}
    elif profile==PUMP_CUSTODY_PROFILE:
        expected={'rbac.authorization.k8s.io/'+kind+'/credential-broker/agent-town-pump-custody-read' for kind in ('Role','RoleBinding')}
    elif profile==PUMP_EGRESS_PROFILE:
        expected={'cilium.io/CiliumNetworkPolicy/tenant-infrastructure/agent-town-pump-api-egress','core/ServiceAccount/tenant-infrastructure/agent-town-pump'}
    elif profile==R3_PROFILE:
        expected={'admissionregistration.k8s.io/ValidatingAdmissionPolicy/_/'+n for n in ('cube-network-activation-release-boundary','cube-egress-maintenance-release-boundary')}|{'rbac.authorization.k8s.io/Role/cube-trial/agent-runtime-exact-cube-network-activation'}
    elif profile==EGRESS_PROFILE:
        expected={'admissionregistration.k8s.io/'+k+'/_/agent-town-egress-release-boundary' for k in ('ValidatingAdmissionPolicy','ValidatingAdmissionPolicyBinding')}|{'rbac.authorization.k8s.io/'+k+'/egress-fabric/agent-runtime-exact-agent-town-egress' for k in ('Role','RoleBinding')}|{'core/ConfigMap/egress-fabric/ssa-state-agent-runtime-exact-agent-town-egress'}
    elif profile==CUSTOMER_ARTIFACT_PROFILE:
        from network_customer_artifact_projection import SECRET_ID
        expected={SECRET_ID}
    elif profile in AUTH_PROFILES:
        from authentication_config_handoff import CM_ID
        expected={CM_ID}
    elif profile == 'initial-journal-install':
        expected = {f'{group}/{kind}/ai-operations/{name}' for group, kind, name in [
            ('apps','Deployment','re8ch-release-journal'), ('core','PersistentVolumeClaim','re8ch-release-journal'),
            ('core','Service','re8ch-release-journal'), ('core','ServiceAccount','re8ch-release-journal'),
            ('networking.k8s.io','NetworkPolicy','re8ch-release-journal'),
            ('rbac.authorization.k8s.io','Role','main-tenant-runtime-ai-operations')]}
    elif profile==ACTIVATION_PROFILE:
        expected={f'{group}/{kind}/{ns}/{name}' for group,kind,ns,name in [
            ('admissionregistration.k8s.io','ValidatingAdmissionPolicy','_','cube-egress-maintenance-release-boundary'),
            ('admissionregistration.k8s.io','ValidatingAdmissionPolicy','_','cube-network-activation-release-boundary'),
            ('admissionregistration.k8s.io','ValidatingAdmissionPolicyBinding','_','cube-network-activation-release-boundary'),
            ('core','ServiceAccount','cube-trial','cube-network-agent-activation'),
            ('core','ConfigMap','cube-trial','agent-runtime-cube-network-activation-state'),
            ('core','ConfigMap','cube-trial','ssa-state-agent-runtime-exact-cube-network-activation'),
            *[('rbac.authorization.k8s.io',k,'cube-trial',n) for k in ('Role','RoleBinding') for n in ('cube-network-agent-activation','agent-runtime-exact-cube-network-activation')]]}
    elif profile in WORKER_PROFILES:
        ns=PROFILES[profile][1]
        name='tenant-api-cube-maintenance' if profile=='initial-tenant-api-cube-access' else 'tenant-api-aurora-model-read'
        kinds=('RoleBinding',) if profile=='initial-tenant-api-cube-access' else ('Role','RoleBinding')
        expected={'rbac.authorization.k8s.io/'+kind+'/'+ns+'/'+name for kind in kinds}
    elif profile==ROUTE_PROFILE:
        expected={'rbac.authorization.k8s.io/'+kind+'/tenant-infrastructure/agent-custody-route-release' for kind in ('Role','RoleBinding')}
    elif profile=='initial-projection-consumer':
        expected = {f'{group}/{kind}/api-conformance-runners/release-projection-consumer' for group, kind in
                    [('core','ServiceAccount'), ('rbac.authorization.k8s.io','Role'), ('rbac.authorization.k8s.io','RoleBinding')]}
    elif profile in EXISTING_TARGETS and profile!='initial-agent-town-codex-access':
        expected = {EXISTING_TARGETS[profile][0]}
    elif profile=='initial-agent-town-codex-access':
        expected = {f'{group}/{kind}/tenant-infrastructure/{name}' for group, kind, name in [
            ('core','PersistentVolumeClaim','agent-town-codex-home'),
            ('core','ServiceAccount','agent-town-codex'),
            ('core','ConfigMap','agent-town-codex-config'),
            ('core','ConfigMap','ssa-state-agent-runtime-exact-agent-town-codex'),
            ('rbac.authorization.k8s.io','Role','agent-runtime-exact-agent-town-codex'),
            ('rbac.authorization.k8s.io','RoleBinding','agent-runtime-exact-agent-town-codex'),
            ('rbac.authorization.k8s.io','RoleBinding','observability-chart-birfucate-metering-agent-town-supervisor'),
            ('core','Secret','agent-town-codex-aurora'),
            ('rbac.authorization.k8s.io','Role','agent-town-codex-model-credential'),
            ('rbac.authorization.k8s.io','RoleBinding','agent-town-codex-model-credential')]}
    elif profile=='initial-cube-egress-maintenance-access':
        expected = {f'{group}/{kind}/{namespace}/{name}' for group, kind, namespace, name in [
            ('admissionregistration.k8s.io','ValidatingAdmissionPolicy','_','cube-egress-maintenance-release-boundary'),
            ('admissionregistration.k8s.io','ValidatingAdmissionPolicyBinding','_','cube-egress-maintenance-release-boundary'),
            ('core','ConfigMap','cube-trial','ssa-state-agent-runtime-exact-cube-egress-maintenance'),
            ('rbac.authorization.k8s.io','Role','cube-trial','agent-runtime-exact-cube-egress-maintenance'),
            ('rbac.authorization.k8s.io','RoleBinding','cube-trial','agent-runtime-exact-cube-egress-maintenance')]}
    elif profile=='initial-conformance-crd-handoff':
        from crd_ownership_handoff import IDENTITY
        expected={IDENTITY}
    else:
        expected = {'apiextensions.k8s.io/CustomResourceDefinition/_/apiconformanceruns.conformance.re8ch.com',
                    'core/ConfigMap/api-conformance-system/api-conformance-code-c7m4gf45g6',
                    'rbac.authorization.k8s.io/Role/api-conformance-system/agent-runtime-domain-api-conformance-system'}
    if profile=='initial-user-hub-access':
        expected.add('core/ConfigMap/auth/ssa-state-user-hub-runtime')
    if len(docs) != len(expected) or {object_identity(d) for d in docs} != expected:
        raise ValueError('fixed initial inventory differs')
    state = {'apiVersion':'v1','kind':'ConfigMap','metadata':{
        'namespace':namespace,'name':state_configmap_name('platform-root-'+profile),
        'labels':{'delivery.re8ch.com/state':'accepted','delivery.re8ch.com/authority-domain':'platform-root'}}}
    if profile == MERCHANT_QUOTA:
        state['data'] = {'penrose-source': 'https://github.com/siren-observer/penrose/blob/'
                         'df2bc6e467bd63259b1863f4456584da35149879/platform/scheduling-fabric/governance/policies/kyverno.yaml'}
    if profile==ACTIVATION_PROFILE:
        state['data']={'executor-guard.json':json.dumps({'policy':'typed-json-patch-ownership-v2','guardSourceDigest':digest((ROOT/'operations/releases/network_ownership.py').read_bytes())},sort_keys=True,separators=(',',':'))}
    if profile in CATALOG_PROFILES:
        state['metadata']['annotations']={catalog.GENERATION:catalog.marker(CATALOG_LOCK)}
    if profile==ACTIVATION_PROFILE:
        state['data']['activation-executor.json']=json.dumps({name:digest((ROOT/'operations/releases'/name).read_bytes()) for name in ('cube_network_activation_access.py','activation_zero_write_recovery.py','platform_root_initial.py')},sort_keys=True,separators=(',',':'))
    if profile==R2_PROFILE:
        state['data']={'r2-executor.json':json.dumps({name:digest((ROOT/'operations/releases'/name).read_bytes()) for name in ('cube_network_activation_r2_access.py','cube-network-activation-r2-access.json','network_ownership.py')},sort_keys=True,separators=(',',':'))}
    if profile==R3_PROFILE:
        state['data']={'r3-executor.json':json.dumps({name:digest((ROOT/'operations/releases'/name).read_bytes()) for name in ('cube_network_activation_r3_access.py','cube-network-activation-r3-access.json','network_ownership.py')},sort_keys=True,separators=(',',':'))}
    if profile==METADATA_PROFILE:
        from agent_runtime_metadata_read import journal_object
        state=journal_object()
    elif profile==CUSTOMER_ARTIFACT_PROFILE:
        from network_customer_artifact_projection import journal_object
        state=journal_object()
    elif profile in AUTH_PROFILES:
        from authentication_config_handoff import journal_object
        state=journal_object(profile)
    return sorted(docs+[state],key=object_identity)


def contract(profile):
    docs = objects(profile)
    name = 'platform-root-'+profile
    result={'apiVersion':'delivery.re8ch.com/v1alpha1','kind':'ReleaseContract','metadata':{'name':name},'spec':{
        'authorityDomain':'platform-root','target':{'cluster':'re8ch','namespace':PROFILES[profile][1]},
        'source':{'renderer':'kustomize','revision':digest(canonical(docs)),'repository':'re8ch/service-backend',
                  'path':('operations/releases/agent_runtime_metadata_read.py' if profile==METADATA_PROFILE else 'operations/releases/cube_network_activation_r3_access.py' if profile==R3_PROFILE else 'operations/releases/cube_network_activation_r2_access.py' if profile==R2_PROFILE else 'operations/releases/network_customer_artifact_projection.py' if profile==CUSTOMER_ARTIFACT_PROFILE else 'clusters/re8ch/components/ops' if profile in AUTH_PROFILES else 'operations/releases/platform-root-seed/'+PROFILES[profile][0])},
        'provenance':{'repository':'re8ch/service-backend','workflow':WORKFLOW,'ref':'refs/heads/main',
            'environment':'release-executor-platform-root','audience':'https://kube-api.re8ch.com/release-executor-platform-root',
            'signer':'https://github.com/re8ch/service-backend/'+WORKFLOW+'@refs/heads/main',
            'issuer':'https://token.actions.githubusercontent.com'},
        'authorization':{'fieldManager':('re8ch-auth-config-self-service' if profile in AUTH_PROFILES else 're8ch-release/main-tenant-runtime-ai-operations' if profile=='initial-journal-install'
                                         else 're8ch-release/platform-root-'+profile),
            'resources':sorted({object_identity(d).split('/')[0]+'/'+d['kind'] for d in docs}),
            'objectNames':sorted({d['metadata']['name'] for d in docs}),'allowClusterScoped':profile in {*tenant_limit.PROFILES,'initial-merchant-exposure-limit',SOURCE_SPACE,SOURCE_ACCESS,EXPOSURE_ACCESS,WRITER_SPACE,'initial-siren-payment-guard',PILLARS,CATALOG_GUARD,'initial-personal-network','initial-personal-database','initial-workload-executor-access','initial-receipt-namespace','initial-installation-reviewer','initial-projection-controller','initial-cube-egress-maintenance-access',ACTIVATION_PROFILE,R2_PROFILE,R3_PROFILE,EGRESS_PROFILE},'requireExisting':False,
            'forceConflictObjects':[object_identity(d) for d in docs if (d['kind']=='Role' and profile not in WORKER_PROFILES|set(receiver.PROFILES)|{ROUTE_PROFILE,ACTIVATION_PROFILE,METADATA_PROFILE,R2_PROFILE,R3_PROFILE,EGRESS_PROFILE,PUMP_CUSTODY_PROFILE,EVENT_STATE_PROFILE,'initial-receipt-writer','initial-workload-executor-access','initial-workload-images-access','initial-centurion-owner-access','initial-centurion-retire-access','initial-agent-enrollment-access','initial-node-device-access','initial-sign-in-feedback-access','initial-resource-tree-access','initial-siren-preflight-access','initial-agent-key-access','initial-tenant-agent-migrations','initial-invocation-rest-access','initial-catalog-approval-access',CATALOG_IMAGE,'initial-catalog-invocation-access','initial-catalog-native-mcp-access','initial-eighti-catalog-supplier-access','initial-eighti-openapi-access','initial-eighti-metered-access','initial-eighti-resolver-access','initial-harbor-dispatch-access','initial-harbor-session-access','initial-harbor-review-access','initial-harbor-membership-access','initial-eighti-publish-access','initial-eighti-inbox-v1-access','initial-eighti-hive-v1-access','initial-eighti-hive-v2-access','initial-eighti-mesh-v1-access','initial-eighti-renew-v1-access','initial-eighti-peer-v1-access','initial-eighti-maildiag-v1-access','initial-eighti-mailcheck-v1-access','initial-eighti-install-v2-access','initial-eighti-install-access','initial-billing-provider-access','initial-agent-channel-access','initial-oauth-client-repair'}) or (profile=='initial-broker-network' and object_identity(d)==BROKER_POLICY) or (profile=='initial-agent-town-codex-access' and object_identity(d)==SUPERVISOR_BINDING)]},
        'inventory':{'digest':digest(canonical([object_identity(d) for d in docs]))},
        'lifecycle':{'prune':False,'healthTimeoutSeconds':300,'protectedKinds':['Namespace','Secret','PersistentVolumeClaim'],
                     'deletionAllowlist':[]}}}
    if profile in {'initial-personal-network','initial-personal-database'}:
        result['spec']['authorization']['forceConflictObjects'] = ['tenancy.re8ch.com/Tenant/_/personal-standard']
    if profile == READER_CERT:
        result['spec']['authorization']['fieldManager'] = 're8ch-release/platform-root-initial-reader-storage'
        result['spec']['authorization']['forceConflictObjects'] = [READER_CERT_ID]
    if profile == SIREN_SETTLEMENT:
        result['spec']['lifecycle']['stages'] = [
            {'name': 'runtime', 'kinds': ['ConfigMap', 'PersistentVolumeClaim']},
            {'name': 'health-acceptance', 'kinds': ['Job']}]
    if profile == REGISTRY_PROMOTION:
        result['spec']['source']['path'] = PROMOTION_SOURCE
        result['spec']['lifecycle']['stages'] = [
            {'name': 'cluster-rbac', 'kinds': ['NetworkPolicy']},
            {'name': 'runtime', 'kinds': ['ConfigMap', 'PersistentVolumeClaim', 'Service']},
            {'name': 'health-acceptance', 'kinds': ['Deployment']}]
    if profile == MERCHANT_PAIR:
        result['spec']['lifecycle']['stages'] = [
            {'name': 'cluster-rbac', 'kinds': ['NetworkPolicy', 'CiliumNetworkPolicy']},
            {'name': 'runtime', 'kinds': ['ConfigMap', 'PersistentVolumeClaim']},
            {'name': 'health-acceptance', 'kinds': ['Deployment']}]
    if profile in {'initial-reader-runtime', STEEL_RUNTIME}:
        result['spec']['lifecycle']['stages'] = [
            {'name': 'runtime', 'kinds': ['ConfigMap', 'NetworkPolicy', 'Service']},
            {'name': 'health-acceptance', 'kinds': ['Deployment']}]
    if profile == 'initial-merchant-workspaces':
        result['spec']['source']['path']='operations/releases/merchant/workspaces.py'
    if profile in kubevirt.PROFILES:
        kubevirt.lifecycle(profile, result['spec'])
    if profile in tenant_limit.PROFILES:
        result['spec']['source']['path'] = 'operations/releases/merchant/tenant_limit.py'
    if profile in pilot.PROFILES:
        result['spec']['source']['path'] = 'operations/releases/merchant/pilot_release.py'
        if profile in pilot.EXISTING:
            result['spec']['authorization']['fieldManager'] = pilot.manager(profile)
    if profile == VNC_NETWORK:
        result['spec']['authorization']['forceConflictObjects'] = sorted(VNC_IDENTITIES)
    if profile in SEED_PROFILES:
        result['spec']['authorization']['forceConflictObjects'] = [kubevirt.DEPLOYMENT] if profile == kubevirt.PLACEMENT else []
    if profile in CENTURION_GENERATION:
        result['spec']['authorization']['forceConflictObjects'] = [
            object_identity(d) for d in docs if d['kind'] == 'StatefulSet']
    if profile in receiver.PROFILES:
        result['spec']['source']['path']=receiver.SOURCE+'/'+receiver.PROFILES[profile][0]
    if profile in RUNTIME_PROFILES:
        from independent_runtime_bootstrap import INVENTORY
        result['spec']['source']['path']='operations/releases/independent_runtime_bootstrap.py'
        result['spec']['authorization']['forceConflictObjects']=[]
        if profile==INVENTORY:
            from runtime_projection_metadata import MANAGER
            result['spec']['authorization']['fieldManager']=MANAGER
    if profile == receipts.PROFILE:
        result['spec']['lifecycle']['stages'] = [
            {'name': 'runtime', 'kinds': ['ConfigMap', 'Secret']},
            {'name': 'health-acceptance', 'kinds': ['Job']}]
    if profile == CERT_ZONE:
        result['spec']['authorization']['fieldManager'] = 're8ch-release/platform-root-initial-eighti-invocation-tls'
    if profile == MERCHANT_QUOTA:
        result['spec']['authorization'].update(allowClusterScoped=True, forceConflictObjects=[MERCHANT_QUOTA_ID])
    if profile == SIREN_PLACEMENT:
        result['spec']['authorization'].update(allowClusterScoped=True, forceConflictObjects=[SIREN_POLICY_ID])
    if profile in {RESTORE_GROUP, RETIRE_GROUP}:
        result['spec']['authorization']['forceConflictObjects'] = [RETIRE_ID]
    if profile == GUARD_UPGRADE:
        result['spec']['authorization'].update(allowClusterScoped=True, forceConflictObjects=[GUARD_ID])
    if profile=='initial-conformance-crd-handoff':
        from crd_ownership_handoff import policy, NEW_MANAGER, POLICY_PATH
        locked=policy()
        result['spec']['source']['path']=POLICY_PATH
        result['spec']['source']['revision']=digest(canonical({'objects':docs,'handoff':locked}))
        result['spec']['authorization'].update(fieldManager=NEW_MANAGER,allowClusterScoped=True,
            ownershipHandoff={'policyPath':POLICY_PATH,'policyDigest':digest(canonical(locked))})
    return result


def generate(check=False):
    from compile_broker_network_seed import generate as broker_generate
    broker_generate(check)
    for profile in PROFILES:
        path=ROOT/'contracts/releases/platform-root'/(profile+'.yaml')
        expected=yaml.safe_dump(contract(profile),sort_keys=False)
        if check:
            if not path.is_file() or path.read_text()!=expected:
                raise ValueError('fixed initial contract drift')
        else:
            path.parent.mkdir(parents=True,exist_ok=True);path.write_text(expected)


def compile_profile(profile, output):
    generate(check=True)
    archive, metadata=compile_bundle(contract(profile),yaml.safe_dump_all(objects(profile),sort_keys=False).encode())
    output.mkdir(parents=True,exist_ok=True)
    (output/'release.bundle').write_bytes(archive)
    metadata['payloadDigest']=digest(archive)
    (output/'bundle-metadata.json').write_bytes(canonical(metadata))
    return metadata


def validate_bundle(profile,bundle,metadata):
    generate(check=True)
    manifest,docs=load_archive(bundle)
    value=contract(profile)
    if docs!=objects(profile) or manifest['contractDigest']!=digest(canonical(value)):
        raise ValueError('signed initial bundle differs from fixed merged source')
    if json.loads(metadata.read_text())!={**manifest,'payloadDigest':digest(bundle.read_bytes())}:
        raise ValueError('initial bundle metadata differs')
    return value


def verified_source(revision,publisher_run, *, run=subprocess.run):
    if not re.fullmatch('[0-9a-f]{40}',revision) or not re.fullmatch('[1-9][0-9]*',publisher_run):
        raise ValueError('exact merged source and publisher run required')
    head=run(['git','rev-parse','HEAD'],cwd=ROOT,text=True,capture_output=True,check=True).stdout.strip()
    dirty=run(['git','status','--porcelain','--untracked-files=all'],cwd=ROOT,text=True,capture_output=True,check=True).stdout
    if head!=revision or dirty:
        raise ValueError('initializer checkout must be clean at the reviewed source revision')


# #6252: this Catalog promotion only, until 2027-01-02 17:00 UTC. Each step ends with its receipt.
CATALOG_WINDOW = 'audit://re8ch/service-backend/6252/catalog-metrics-window'
CATALOG_OWNER = 'X509SHA256=c6c6cf8b4dc2c55329557c18b654d4f1e7a6cfd0da560f3761c88e05b4a85c88'
CATALOG_OWNER_STEPS = {
    GUARD_UPGRADE: 'sha256:e2bcaf99ef9048ba32fc259407c666bd26e683d15f53d961f53cf2629298be8a',
    RESTORE_GROUP: 'sha256:4ba8e8fe67c3ed3add649bf1def78f82910c1603cd9e2d7fa4ca669be5499cdd',
    RETIRE_GROUP: 'sha256:1320fc134868c8a7f4fe5877bb80d60443313f6483dcdff7e783e211fb818cd3',
}


def catalog_step_open(profile):
    # The receipt of an earlier promotion stays in place. This one's receipt ends the exception.
    receipt = json.loads((STATE_ROOT/profile/'receipt.json').read_text())
    return receipt['profile'] == profile and receipt['approvalRef'] != CATALOG_APPROVAL


def owner_target(executor, profile=None, window=None, source=None):
    review={'apiVersion':'authentication.k8s.io/v1','kind':'SelfSubjectReview'}
    identity=json.loads(executor.command(['kubectl','create','--raw','/apis/authentication.k8s.io/v1/selfsubjectreviews','-f','-'],json.dumps(review)).stdout)['status']['userInfo']
    credentials = identity.get('extra',{}).get('authentication.kubernetes.io/credential-id')
    single_use = (profile in CATALOG_OWNER_STEPS and source == CATALOG_OWNER_STEPS[profile]
                  and window == CATALOG_WINDOW and 1798897800 <= time.time() < 1798909200
                  and catalog_step_open(profile))
    if identity.get('username')!='system:admin' or not (
            credentials == [OWNER_CREDENTIAL] or (single_use and credentials == [CATALOG_OWNER])):
        raise ValueError('initial establishment requires the exact reviewed native owner identity')
    binding=json.loads((ROOT/'platform/cloud-platform/cluster-bindings.json').read_text())['clusters']['re8ch']
    service=json.loads(executor.command(['kubectl','get','service','kubernetes','-n','default','-o','json']).stdout)
    if service['metadata']['uid']!=binding['apiServiceRef']['uid']:
        raise ValueError('initial target is not the exact reviewed main cluster')
    return {'clusterRef':'re8ch','apiServiceUID':binding['apiServiceRef']['uid'],
            'actor':identity['username'],'credentialDigest':credentials[0]}


def catalog_binding_subjects(profile):
    return next(d['subjects'] for d in objects(profile) if d['kind'] == 'RoleBinding')


def catalog_guard_version(executor):
    # Recheck immediately before each SSA. Bind the write to this exact read.
    for d in objects(CATALOG_GUARD):
        kind = d['kind']
        if kind == 'ConfigMap':
            continue
        live = json.loads(executor.command(['kubectl','get',kind,d['metadata']['name'],'-o','json']).stdout)
        meta = live['metadata']
        if object_identity(live) != object_identity(d) or meta.get('deletionTimestamp'):
            raise ValueError('invalid catalog guard target')
        if kind == 'ValidatingAdmissionPolicyBinding':
            if live['spec'] != d['spec'] or meta['uid'] != '0f910836-707c-469b-929e-8eb284d5039f':
                raise ValueError('catalog guard binding drift')
        else:
            if (meta['uid'] != 'a3e03df4-ac8b-4c7f-b826-e582c4a735e3' or not meta.get('resourceVersion')
                    or digest(canonical(live['spec'])) not in {
                        CATALOG_LOCK['previousGuard'],
                        catalog_destination()}):
                raise ValueError('catalog guard identity or spec drift')
            observed = {'uid':meta['uid'], 'resourceVersion':meta['resourceVersion']}
    return observed


CATALOG_RELEASE = 'main-commerce-billing-customer-catalog'
def catalog_destination():
    docs = list(yaml.safe_load_all((ROOT/'operations/releases/platform-root-seed/catalog-image-guard.yaml').read_text()))
    return catalog.guard_spec(docs, CATALOG_LOCK)


def catalog_retirement(executor, *, after=False):
    verify_catalog_guard(executor)

    def read(kind, name, uid=None):
        obj = json.loads(executor.command(['kubectl','get',kind,name,'-n','payments','-o','json']).stdout)
        meta = obj['metadata']
        if (obj['kind'] != kind or meta['name'] != name or meta['namespace'] != 'payments'
                or meta.get('deletionTimestamp') or (uid and meta['uid'] != uid)):
            raise ValueError('Catalog retirement identity drift')
        return obj

    deployment = read('Deployment','re8ch-catalog','a100e25c-102d-491b-9f02-86f1f6023b76')
    spec, status = deployment['spec'], deployment['status']
    containers = spec['template']['spec']['containers']
    annotations = deployment['metadata']['annotations']
    artifact = annotations['delivery.re8ch.com/artifact-digest']
    if (len(containers) != 1 or containers[0]['name'] != 'catalog' or containers[0]['image'] not in CATALOG_IMAGES
            or annotations['delivery.re8ch.com/release-id'] != CATALOG_RELEASE
            or spec.get('paused') or spec['replicas'] < 1 or status.get('unavailableReplicas')
            or status['observedGeneration'] != deployment['metadata']['generation']
            or any(status.get(key) != spec['replicas'] for key in ('replicas','updatedReplicas','readyReplicas','availableReplicas'))):
        raise ValueError('Catalog rollout or rollback incomplete')
    data = read('ConfigMap',state_configmap_name(CATALOG_RELEASE))['data']
    state, result = (json.loads(data[key]) for key in ('accepted-state.json','last-result.json'))
    if (state['releaseId'] != CATALOG_RELEASE or state['blocked'] is not False
            or state['inventory'] != ['apps/Deployment/payments/re8ch-catalog'] or state['acceptedDigest'] != artifact
            or state['appliedDigest'] != artifact or result['observedDigest'] != artifact
            or result['releaseId'] != CATALOG_RELEASE or result['operationId'] != state['lastOperationId']
            or result['outcome'] not in {'healthy','rolled-back','applied'}
            or result['application']['status'] != 'complete'):
        raise ValueError('Catalog delivery receipt incomplete')
    source = {d['kind']:d for d in objects(CATALOG_IMAGE)}
    role = read('Role','customer-catalog-image','23ed7405-f444-4e1d-aeb1-9a10a6249ed5')
    binding = read('RoleBinding','customer-catalog-image','b24f2b0f-d1ed-4117-bbb8-5099b669840e')
    meta = binding['metadata']
    if getattr(executor, 'initial_profile', None) in {RESTORE_GROUP, RETIRE_GROUP}:
        observed = meta.get('annotations', {}).get(catalog.GENERATION)
        if not after and observed != catalog.marker(CATALOG_LOCK):
            raise ValueError('Catalog grant belongs to another occurrence')
    if (role['rules'] != source['Role']['rules'] or binding['roleRef'] != source['RoleBinding']['roleRef']
            or binding.get('subjects',[]) != ([] if after else source['RoleBinding']['subjects'])
            or not meta.get('resourceVersion')):
        raise ValueError('Catalog release group drift')
    return {'uid':meta['uid'],'resourceVersion':meta['resourceVersion']}, {
        'image':containers[0]['image'],'artifact':artifact,'operation':result['operationId']}


def verify_catalog_guard(executor):
    for item in objects(CATALOG_GUARD):
        if item['kind'] == 'ConfigMap':
            continue
        obj = json.loads(executor.command(['kubectl', 'get', item['kind'], item['metadata']['name'], '-o', 'json']).stdout)
        if (obj.get('spec') != item['spec'] or obj.get('metadata', {}).get('deletionTimestamp')
                or object_identity(obj) != object_identity(item)):
            raise ValueError('catalog admission missing or altered')
        if item['kind'] == 'ValidatingAdmissionPolicy':
            status = obj.get('status', {})
            if (not obj['metadata'].get('generation') or status.get('observedGeneration') != obj['metadata']['generation']
                    or 'typeChecking' not in status or status['typeChecking'].get('expressionWarnings')):
                raise ValueError('catalog admission pending type check or expression warnings')


def reader_certificate_version(executor, desired):
    original = READER_PROFILES[0]
    receipt = json.loads((STATE_ROOT/original/'receipt.json').read_text())
    uid = next(item['uid'] for item in receipt['objects'] if item['object'] == READER_CERT_ID)
    live = json.loads(executor.command(['kubectl', 'get', 'certificate', 'workload-inputs-reader',
                                        '-n', 'storage-fabric', '--show-managed-fields', '-o', 'json']).stdout)
    meta = live['metadata']
    # Atomic create records Update ownership even when the later SSA manager has the same name.
    owners = []
    annotations = {'f:delivery.re8ch.com/artifact-digest', 'f:delivery.re8ch.com/release-id'}
    for manager in meta.get('managedFields', []):
        fields = manager.get('fieldsV1', {})
        owned = annotations.intersection(fields.get('f:metadata', {}).get('f:annotations', {}))
        spec = fields.get('f:spec', {})
        if owned or 'f:dnsNames' in spec:
            owners.append((manager.get('manager'), manager.get('operation'), owned, 'f:dnsNames' in spec))
    if owners != [('re8ch-release/platform-root-initial-reader-storage', 'Update', annotations, True)]:
        raise ValueError('reader certificate owner drift')
    baseline = next(d for d in objects(original) if d['kind'] == 'Certificate')['spec']
    if (receipt['outcome'] != 'applied' or receipt['profile'] != original
            or receipt['contractDigest'] != digest(canonical(contract(original)))
            or not uid or meta.get('uid') != uid or getattr(executor, 'reader_certificate_uid', uid) != uid
            or not meta.get('resourceVersion') or meta.get('generation') != 1 or meta.get('deletionTimestamp')
            or meta['annotations'].get('delivery.re8ch.com/artifact-digest') != receipt['acceptedDigest']
            or meta['annotations'].get('delivery.re8ch.com/release-id') != 'platform-root-' + original
            or live['spec'] != baseline
            or desired['spec'] != dict(baseline, dnsNames=['workload-inputs-reader.re8ch.com'])
            or not any(c['type'] == 'Ready' and c['status'] == 'False' and c['reason'] == 'DoesNotExist'
                       for c in live['status']['conditions'])):
        raise ValueError('reader certificate changed or already issued')
    if executor.command(['kubectl', 'get', 'secret', 'workload-inputs-reader-tls', '-n', 'storage-fabric',
                         '--ignore-not-found', '-o', 'name']).stdout.strip():
        raise ValueError('reader TLS target already exists')
    return {key: meta[key] for key in ('uid', 'resourceVersion')}


def reader_dependencies(executor, profile):
    def live(kind, name):
        value = json.loads(executor.command(['kubectl', 'get', kind, name, '-n', 'storage-fabric', '-o', 'json']).stdout)
        if not value['metadata'].get('uid') or value['metadata'].get('deletionTimestamp'):
            raise ValueError('reader prerequisite unavailable')
        return value

    if profile == READER_PROFILES[0] and executor.command([
            'kubectl', 'get', 'secret', 'workload-inputs-reader-tls', '-n', 'storage-fabric',
            '--ignore-not-found', '-o', 'name']).stdout.strip():
        raise ValueError('TLS target already exists')
    storage = live('storageclass', 'cephfs-r640')
    issuer = live('clusterissuer', 're8ch-service-dns01')
    def ready(obj, condition='Ready'):
        return any(c['type'] == condition and c['status'] == 'True'
                   for c in obj.get('status', {}).get('conditions', []))

    if storage['reclaimPolicy'] != 'Retain' or storage['provisioner'] != 'rook-ceph.cephfs.csi.ceph.com' or not ready(issuer):
        raise ValueError('retained storage and ready issuer required')
    binding = {'storage': storage['metadata']['uid'], 'issuer': issuer['metadata']['uid']}
    for prior in READER_PROFILES[:READER_PROFILES.index(profile)]:
        receipt = json.loads((STATE_ROOT/prior/'receipt.json').read_text())
        if (receipt['outcome'] != 'applied' or receipt['profile'] != prior
                or receipt['contractDigest'] != digest(canonical(contract(prior)))
                or receipt['readerDependencies'] != binding):
            raise ValueError('reader initial receipt drift')
        uids = {item['object']: item['uid'] for item in receipt['objects']}
        readback(executor, prior, expected_uids=uids, reader_successor=True)
        binding[prior] = uids
    if profile != READER_PROFILES[0]:
        pvc = live('persistentvolumeclaim', 'workload-inputs-fixture')
        cert = live('certificate', 'workload-inputs-reader')
        if pvc.get('status', {}).get('phase') != 'Bound' or not ready(cert):
            raise ValueError('fixture claim and certificate not ready')
    if profile == READER_PROFILES[-1]:
        seed = live('job', 'workload-inputs-fixture-v1')
        if not ready(seed, 'Complete') or seed['status'].get('active'):
            raise ValueError('fixture Job not complete')
    return binding


def siren_settlement_dependencies(executor):
    bindings = {}
    for kind, name, namespace, uid in [
        ('namespace', 'supabase-pg-re8ch', None, '65a296e5-81ad-4af1-96f5-ae38504c54ee'),
        ('serviceaccount', 'supabase-billing-schema-migrator', 'supabase-pg-re8ch', '4cb4b365-f2e8-4801-aa44-0a11fabf3e5d'),
        ('service', 'pg-re8ch-primary', 'pigsty-external', 'd6854917-5735-4b48-b703-11d1bd97cf4e'),
        ('storageclass', 'rbd-r640', None, '172e501a-42f6-47d9-b9f2-bb287e25f2f4'),
    ]:
        args = ['kubectl', 'get', kind, name, '-o', 'json']
        if namespace:
            args.extend(['-n', namespace])
        obj = json.loads(executor.command(args).stdout)
        if obj['metadata']['uid'] != uid or obj['metadata'].get('deletionTimestamp'):
            raise ValueError('Siren installation target has changed')
        if kind == 'storageclass' and (obj['reclaimPolicy'] != 'Retain' or obj['provisioner'] != 'rook-ceph.rbd.csi.ceph.com'):
            raise ValueError('Siren rollback volume must be retained')
        bindings[kind] = uid
    return bindings


def desktop_prerequisites(executor, ownership_ref):
    if ownership_ref != DESKTOP_WINDOW:
        raise ValueError('reviewed desktop access window required')
    def get(*args):
        return json.loads(executor.command(['kubectl', 'get', *args, '-o', 'json']).stdout)['metadata']
    ns = get('namespace', DESKTOP_NAMESPACE)
    sa = get('serviceaccount', 'workload-executor', '-n', 'tenant-infrastructure')
    if (ns.get('labels', {}).get('tenancy.re8ch.com/tenant') != 're8ch'
            or any(m.get('deletionTimestamp') or not m.get('uid') for m in (ns, sa))):
        raise ValueError('desktop namespace or private executor identity unavailable')
    # The deny policy selects every endpoint. Never install over existing workloads.
    for resource in ('pods', 'virtualmachines.kubevirt.io', 'virtualmachineinstances.kubevirt.io'):
        if kubevirt.inventory(executor, resource, '-n', DESKTOP_NAMESPACE):
            raise ValueError('desktop access requires an idle dedicated namespace')
    for binding in kubevirt.inventory(executor, 'rolebindings', '-n', DESKTOP_NAMESPACE):
        ref = binding['roleRef']
        if ref['kind'] == 'Role' and ref['name'] == 'catalog-desktop-executor':
            raise ValueError('another binding already references the desktop role')
    return {'namespaceUID': ns['uid'], 'executorUID': sa['uid']}


def vnc_version(executor, item):
    """Migrate only the original create manager to SSA for this one revision."""
    identity = object_identity(item)
    meta = item['metadata']
    obj = json.loads(executor.command(['kubectl', 'get', item['kind'], meta['name'],
                                       '-n', 're8ch-merchant', '--show-managed-fields', '-o', 'json']).stdout)
    live = obj['metadata']
    fields = [{k:v for k,v in entry.items() if k != 'time'}
              for entry in live.get('managedFields', []) if not entry.get('subresource')]
    expected = {
        'CiliumNetworkPolicy': 'sha256:963d6c1c8fe620db02b2b8c1e1e7c3599e1f421d3193e57155aa380f8eab1ee5',
        'ConfigMap': 'sha256:3504541ca0bf966bd49d2ec2acd00fd40fe602e8d6e965ef59cee9cc2b87dc9b',
    }
    if (identity not in VNC_IDENTITIES or object_identity(obj) != identity
            or live.get('uid') != VNC_IDENTITIES[identity] or live.get('deletionTimestamp')
            or live.get('annotations', {}).get('delivery.re8ch.com/artifact-digest') != VNC_PREDECESSOR
            or digest(canonical(fields)) != expected[item['kind']]):
        raise ValueError('merchant VNC original manager or identity changed')
    if item['kind'] == 'CiliumNetworkPolicy':
        if obj.get('specs') or digest(canonical(obj.get('spec'))) != 'sha256:66db5fd4fadadcb21720635c037f9384b20532aa26289901776d92e02fbacb1d':
            raise ValueError('merchant VNC policy drift')
    else:
        state = json.loads(obj['data']['accepted-state.json'])
        if (state.get('acceptedDigest') != VNC_PREDECESSOR or state.get('appliedDigest') != VNC_PREDECESSOR
                or state.get('blocked') or state.get('suspended')):
            raise ValueError('merchant VNC predecessor changed')
    return {'uid': live['uid'], 'resourceVersion': live['resourceVersion']}


def promotion_dependencies(executor, revision):
    import runtime_projection_metadata as projections

    # Check only provider ownership metadata. The issuer keeps all material.
    binding = projections.request('registry-promotion-binding')
    labels = {'provider': 'harbor', 'tenant': 'compocv', 'project': 'compocv', 'type': 'robot',
              'plan': 'build-push', 'repository': 'processor-compocv-api'}
    if not binding or any(binding['labels'].get('credentials.re8ch.com/' + key) != value
                          for key, value in labels.items()):
        raise ValueError('dedicated CompoCV provider projection required')
    cmd = ['kubectl', 'get', 'configmap', '-n', 'tenant-infrastructure']
    if executor.command(cmd + ['registry-promotion-approval', '--ignore-not-found', '-o', 'name']).stdout.strip():
        raise ValueError('approval must be absent during registry bootstrap')
    policy = json.loads(executor.command(cmd + ['registry-promotion-policy', '-o', 'json']).stdout)
    meta = policy['metadata']
    expected = {'repository': 're8ch/service-backend', 'workflow': '.github/workflows/compocv-processor-promotion.yml',
                'workflowSha': revision, 'environment': 'production'}
    if (meta.get('deletionTimestamp') or meta.get('namespace') != 'tenant-infrastructure'
            or meta.get('name') != 'registry-promotion-policy' or not meta.get('uid')
            or not meta.get('resourceVersion') or not re.fullmatch('[0-9a-f]{40}', revision)
            or json.loads(policy['data']['policy.json']) != expected):
        raise ValueError('registry promotion policy must pin the exact reviewed workflow revision')
    return {'providerUid': binding['uid'], 'providerVersion': binding['resourceVersion'],
            'policyUid': meta['uid'], 'policyVersion': meta['resourceVersion']}


def vnc_preflight(executor, profile, ownership_ref):
    window = ('6090/merchant-vnc-l4-window' if profile == VNC_NETWORK else '6080/merchant-vnc-window')
    if ownership_ref != 'audit://re8ch/service-backend/' + window:
        raise ValueError('reviewed merchant VNC window required')

    def live(kind, name, uid, namespace=None):
        scope = ['-n', namespace] if namespace else []
        obj = json.loads(executor.command(['kubectl', 'get', kind, name, *scope, '-o', 'json']).stdout)
        meta = obj['metadata']
        if meta.get('uid') != uid or meta.get('deletionTimestamp'):
            raise ValueError('merchant VNC prerequisite replaced or terminating')
        return obj

    merchant, desktop = 're8ch-merchant', 're8ch-desktop'
    for ns, uid in [(merchant, 'd6efa9c8-88f2-4ca5-aae4-21dea1bb91d0'), (desktop, 'b068f182-3fee-4f0b-8bb3-95d6e671299b')]:
        if live('namespace', ns, uid)['metadata']['labels'].get('tenancy.re8ch.com/tenant') != 're8ch':
            raise ValueError('merchant VNC tenant mismatch')
    portal = 'merchant-portal'
    sa = live('serviceaccount', portal, 'dc746776-acf8-48ab-b9b7-2866733d6018', merchant)
    deploy = live('deployment', portal, 'c44fdc17-3fcb-4efd-b263-6e1c8e7839d9', merchant)['spec']
    pod = deploy['template']['spec']
    labels = deploy['template']['metadata']['labels']
    if (sa.get('automountServiceAccountToken') is not False or pod.get('automountServiceAccountToken') is not False
            or pod.get('serviceAccountName') != portal or deploy['replicas'] != 1 or deploy['strategy']['type'] != 'Recreate'
            or pod['nodeSelector'].get('kubernetes.io/hostname') != 'r640' or labels.get('app') != portal
            or labels.get('resource_ref') != 'ecd636e33a475cb508d2b81cd09446e8'):
        raise ValueError('merchant portal isolation mismatch')
    pvc = live('pvc', 'catalog-662f6c7993fb8e3fe5802b98-linux', '9d77b2b7-f54a-4412-9c39-46078342ed2d', desktop)
    if pvc['status']['phase'] != 'Bound':
        raise ValueError('merchant VNC disk unavailable')
    if profile == VNC_NETWORK:
        for item in objects(profile):
            vnc_version(executor, item)
    if profile == 'initial-vnc-access':
        readback(executor, 'initial-vnc-network')


def prepare(profile,oci_digest,revision,publisher_run,approval_ref,ownership_ref,artifact,executor,*,recover_empty=False, recover_foundation=False, recover_schema=False):
    if (profile not in PROFILES or not re.fullmatch('sha256:[0-9a-f]{64}',oci_digest)
            or approval_ref!=(EXACT_APPROVALS[profile] if profile in EXACT_APPROVALS else 'issue://re8ch/service-backend/4480' if profile==CUSTOMER_ARTIFACT_PROFILE else 'issue://re8ch/service-backend/4471' if profile==ACTIVATION_PROFILE else 'issue://re8ch/service-backend/4472' if profile=='initial-agent-town-immutable-oidc-subject' else 'issue://re8ch/service-backend/4468' if profile in WORKER_PROFILES else 'issue://re8ch/service-backend/4462' if profile==ROUTE_PROFILE else 'issue://re8ch/service-backend/4459' if profile in AUTH_PROFILES else 'issue://re8ch/service-backend/3797' if profile=='initial-user-hub-access' else 'issue://re8ch/service-backend/4140')
            or not re.fullmatch(r'audit://[A-Za-z0-9/_:-]+',ownership_ref)):
        raise ValueError('fixed initial profile, digest, owner approval and audited ownership reference required')
    value=validate_bundle(profile,artifact/'release.bundle',artifact/'bundle-metadata.json')
    signatures=executor.command(['cosign','verify','--certificate-identity',value['spec']['provenance']['signer'],
        '--certificate-oidc-issuer',value['spec']['provenance']['issuer'],
        '--certificate-github-workflow-sha',revision,(REGISTRY+profile).removeprefix('oci://')+'@'+oci_digest],timeout=120)
    claims=json.loads(signatures.stdout)
    if not any(c.get('critical',{}).get('identity',{}).get('docker-reference')==(REGISTRY+profile).removeprefix('oci://')
               and c.get('critical',{}).get('image',{}).get('docker-manifest-digest')==oci_digest for c in claims):
        raise ValueError('signature does not bind the fixed initial repository and digest')
    from publisher_receipt import verify_completed_receipt
    completion=verify_completed_receipt(profile,oci_digest,revision,publisher_run,executor.command)
    target=owner_target(executor, profile, ownership_ref, value['spec']['source']['revision'])
    if profile == 'initial-direct-relay' and ownership_ref != 'audit://re8ch/service-backend/6125/merchant-direct-relay':
        raise ValueError('direct merchant relay requires its own ownership window')
    if profile == 'initial-meta-wed2c' and ownership_ref != 'audit://re8ch/service-backend/6128/merchant-meta-a-wed2c':
        raise ValueError('Meta A WED2C requires its own ownership window')
    if profile == 'initial-merchant-web' and ownership_ref != 'audit://re8ch/service-backend/6121/merchant-direct-web':
        raise ValueError('direct merchant policy requires its own ownership window')
    if profile in pilot.PROFILES:
        executor.pilot_window = ownership_ref
        executor.pilot_source = pilot.preflight(executor, profile, ownership_ref)
    if profile in VNC_PROFILES:
        vnc_preflight(executor, profile, ownership_ref)
    if profile == 'initial-desktop-bindings':
        if ownership_ref != 'audit://re8ch/service-backend/6077/desktop-binding-window':
            raise ValueError('reviewed desktop binding window required')
        binding = next(obj['data'] for obj in objects(profile) if obj.get('immutable') is True)
        for kind, name, uid in [
            ('persistentvolumeclaims', 'catalog-662f6c7993fb8e3fe5802b98-linux', binding['catalog-662f6c7993fb8e3fe5802b98.disk']),
            ('ciliumnetworkpolicies.cilium.io', 'catalog-desktop-isolation', binding['policy.uid']),
        ]:
            current = json.loads(executor.command(['kubectl','get',kind,name,'-n','re8ch-desktop','-o','json']).stdout)
            if current['metadata']['uid'] != uid or current['metadata'].get('deletionTimestamp'):
                raise ValueError('desktop prerequisite changed')
    if profile == MERCHANT_QUOTA:
        if ownership_ref != 'audit://re8ch/service-backend/6003/merchant-quota-window':
            raise ValueError('reviewed merchant quota window required')
        merchant_quota_version(executor, next(d for d in objects(profile) if object_identity(d) == MERCHANT_QUOTA_ID))
    if profile == CATALOG_IMAGE:
        verify_catalog_guard(executor)
    if profile == receipts.PROFILE:
        receipts.preflight(executor, ownership_ref)
    if profile == PAYMENT_TARGETS:
        readback(executor, 'initial-siren-payment-guard')
    if profile == SIREN_PROVIDER:
        require_unbound_provider(executor)
    if (profile in SEED_PROFILES or profile in {'initial-eighti-mailcheck-v1-access', 'initial-eighti-maildiag-v1-access'}) and not (profile == PAYMENT_TARGETS and recover_empty) and not (profile == kubevirt.FOUNDATION and recover_foundation):
        for item in objects(profile):
            if profile == kubevirt.PLACEMENT and object_identity(item) == kubevirt.DEPLOYMENT:
                continue
            if profile == kubevirt.FOUNDATION and item == kubevirt.pilot_identity():
                continue
            if executor.command(['kubectl', 'get', '-f', '-', '--ignore-not-found', '-o', 'name' if profile == PAYMENT_TARGETS else 'json'],
                                json.dumps(item)).stdout.strip():
                raise ValueError('initial target already exists; adoption forbidden')
    existing=[]
    if profile in EXISTING_TARGETS:
        existing_target,attribute=EXISTING_TARGETS[profile]
        desired=next(d for d in objects(profile) if object_identity(d)==existing_target)
        if profile in tenant_limit.PROFILES:
            executor.limit_window = ownership_ref
            if recover_schema and profile == tenant_limit.SCHEMA:
                # Reconstruct the signed pre-write plan. The current CRD is
                # validated separately against the complete post-write spec.
                executor.limit_source = {"uid": tenant_limit.CRD_UID, "resourceVersion": "308068212"}
            else:
                executor.limit_source = tenant_limit.source(executor, profile, ownership_ref)
            current = {'metadata': executor.limit_source}
        elif profile in pilot.EXISTING:
            current = {'metadata': executor.pilot_source}
        elif profile == CERT_ZONE:
            current = {'metadata': invocation_version(executor)}
        elif profile in {RESTORE_GROUP, RETIRE_GROUP}:
            version, executor.catalog_delivery = catalog_retirement(executor, after=profile == RESTORE_GROUP)
            current = {'metadata':version}
        elif profile == READER_CERT:
            current = {'metadata': reader_certificate_version(executor, desired)}
        elif profile == GUARD_UPGRADE:
            current = {'metadata':catalog_guard_version(executor)}
        elif profile in {'initial-identity-cli-access','initial-user-hub-access'}:
            from identity_cli_access import verify_existing
            role_binding,observed=verify_existing(executor,desired,profile)
            current=json.loads(json.dumps(desired));current['metadata'].update(observed)
        else:
            current=executor.with_existing_versions([desired])[0]
        setattr(executor,attribute,current['metadata']['uid'])
        existing=[{'object':existing_target,'uid':current['metadata']['uid']}]
    body={'profile':profile,'artifactDigest':oci_digest,'sourceRevision':revision,'publisherRun':publisher_run,
          'approvalRef':approval_ref,'ownershipRef':ownership_ref,'target':target,
          'inventory':[object_identity(d) for d in objects(profile)],
          'contractDigest':digest(canonical(value)),'runtimeWriter':('typed-runtime-metadata-projection' if profile==METADATA_PROFILE else 'typed-activation-r3-authority-projection' if profile==R3_PROFILE else 'typed-activation-r2-authority-projection' if profile==R2_PROFILE else 'typed-customer-artifact-projection' if profile==CUSTOMER_ARTIFACT_PROFILE else 'typed-authentication-config-reconciler' if profile in AUTH_PROFILES else 'bounded-cloud-ssa'),
          'publisherRunAttempt':completion['runAttempt'],'publisherReceiptDigest':completion['receiptPredicateDigest'],
          'executionIdentity':'audited-native-owner','ownershipMode':'owner-reviewed-initial-establishment','publisherIdentity':value['spec']['provenance']['signer']}
    if profile in tenant_limit.PROFILES:
        body['tenantResourceVersion'] = executor.limit_source['resourceVersion']
    if profile == DESKTOP_ACCESS:
        body['desktopPrerequisites'] = desktop_prerequisites(executor, ownership_ref)
        executor.desktop_prerequisites = body['desktopPrerequisites']
    if profile in kubevirt.PROFILES:
        if profile == kubevirt.FOUNDATION and recover_foundation:
            if ownership_ref != kubevirt.WINDOW:
                raise ValueError('original KubeVirt owner window required')
            body['kubevirtDependencies'] = {'nodeUID': kubevirt.pilot(executor)['uid']}
        else:
            body['kubevirtDependencies'] = kubevirt.dependencies(executor, profile, ownership_ref, STATE_ROOT, contract, readback)
        if profile == kubevirt.PLACEMENT:
            executor.placement_uid = body['kubevirtDependencies'][kubevirt.OPERATOR][kubevirt.DEPLOYMENT]
        executor.kubevirt_pilot_uid = body['kubevirtDependencies']['nodeUID']
    if profile == SIREN_SETTLEMENT:
        body['settlementDependencies'] = siren_settlement_dependencies(executor)
    if profile in {WRITER_SPACE, WRITER_ACCOUNT}:
        body['writerNamespaceUID'] = check_writer_boundary(executor,profile)
    if profile in READER_PROFILES:
        body['readerDependencies'] = reader_dependencies(executor, profile)
    if profile==R2_PROFILE:
        from cube_network_activation_r2_access import binding
        body['existingActivationR2']=binding(executor)
        executor.activation_r2_binding=body['existingActivationR2']
    if profile==R3_PROFILE:
        from cube_network_activation_r3_access import binding
        body['existingActivationR3']=binding(executor)
        executor.activation_r3_binding=body['existingActivationR3']
    if profile==EGRESS_PROFILE:
        body['existingNamespaceUID']=egress_namespace(executor)
        executor.egress_namespace_uid=body['existingNamespaceUID']
    if profile==ACTIVATION_PROFILE:
        from cube_network_activation_access import binding
        body['existingActivation']=binding(executor)
        executor.activation_binding=body['existingActivation']
    if profile in WORKER_PROFILES:
        from tenant_api_worker_access import binding
        body['existingWorkerAccess']=binding(executor,profile)
        executor.worker_dependencies=body['existingWorkerAccess']
    if profile==ROUTE_PROFILE:
        body['existingRoute']=existing_custody_route(executor)
        executor.custody_route_uid=body['existingRoute']['uid']
    if profile == NUCLIO_OBSERVER:
        require_unused_nuclio_observers(executor)
    if profile == 'initial-input-grant-access':
        check_input_bindings(executor, installed=False)
    if profile=='initial-siren-payment-guard':
        require_unbound_siren_role(executor)
    if profile=='initial-receipt-writer':
        body['receiptBoundary']=receipt_boundary(executor)
    if profile in {RESTORE_GROUP, RETIRE_GROUP}:
        body['catalogDelivery'] = executor.catalog_delivery
    if profile == REGISTRY_PROMOTION:
        body['promotionDependencies'] = promotion_dependencies(executor, revision)
    if existing:
        body['existingObjects']=existing
    if profile in {'initial-identity-cli-access','initial-user-hub-access'}:
        body['identityAccess']=role_binding
    if profile=='initial-conformance-crd-handoff':
        from crd_ownership_handoff import plan_binding
        body['ownershipHandoff'],observed_stage=plan_binding(executor)
    if profile in AUTH_PROFILES:
        from authentication_config_handoff import prepare as handoff_prepare
        return handoff_prepare(executor,body,revision,profile)
    if profile==METADATA_PROFILE:
        from agent_runtime_metadata_read import prepare as metadata_prepare
        return metadata_prepare(executor,body,revision)
    if profile==CUSTOMER_ARTIFACT_PROFILE:
        from network_customer_artifact_projection import prepare as customer_prepare
        return customer_prepare(executor,body,revision)
    if profile in RUNTIME_PROFILES:
        from independent_runtime_bootstrap import binding
        body['runtimeBinding']=binding(executor,profile)
        executor.runtime_binding=json.loads(json.dumps(body['runtimeBinding']))
    return {**body,'planHash':digest(canonical(body))}


def canonical_optional_empty(document, desired):
    """Kubernetes omits these optional empty maps/lists on GET."""
    value=json.loads(json.dumps(document))
    field={'ConfigMap':'data','Secret':'data','RoleBinding':'subjects'}.get(value.get('kind'))
    if field and field in desired and desired[field] in ({},[]) and value.get(field) is None:
        value[field]=[] if field=='subjects' else {}
    return value


def require_unused_nuclio_observers(executor):
    # A binding can refer to an absent account or Role, including from another namespace.
    accounts = {'nuclio-controller-observer', 'nuclio-dashboard-observer'}
    roles = {'nuclio-runtime-observer', 'nuclio-pod-observer'}
    for kind in ('rolebindings', 'clusterrolebindings'):
        scope = ['--all-namespaces'] if kind == 'rolebindings' else []
        result = json.loads(executor.command([
            'kubectl', 'get', kind + '.rbac.authorization.k8s.io', *scope, '-o', 'json'
        ]).stdout)
        if not isinstance(result.get('items'), list) or result.get('metadata', {}).get('continue'):
            raise ValueError('incomplete Nuclio binding inventory')
        for binding in result['items']:
            ns = binding['metadata'].get('namespace')
            ref = binding['roleRef']
            if ns == 'nuclio' and ref['kind'] == 'Role' and ref['name'] in roles:
                raise ValueError('Nuclio observer Role already referenced')
            for subject in binding.get('subjects') or []:
                if ((subject['kind'] == 'ServiceAccount' and (subject.get('namespace') or ns) == 'nuclio'
                     and subject['name'] in accounts)
                        or (subject['kind'] == 'User' and subject['name'] in
                            {'system:serviceaccount:nuclio:' + account for account in accounts})):
                    raise ValueError('Nuclio observer identity already bound')


def check_input_bindings(executor, *, installed):
    # Creating a Role also activates any preexisting bindings to its name.
    result = json.loads(executor.command([
        'kubectl', 'get', 'rolebindings.rbac.authorization.k8s.io', '-n', 'auth', '-o', 'json'
    ]).stdout)
    if not isinstance(result.get('items'), list) or result.get('metadata', {}).get('continue'):
        raise ValueError('incomplete input grant RoleBinding inventory')
    name = 'identity-access-workload-inputs'
    refs = [item['metadata']['name'] for item in result['items']
            if item['roleRef']['kind'] == 'Role' and item['roleRef']['name'] == name]
    if refs != ([name] if installed else []):
        raise ValueError('unexpected binding to input policy publisher')


def require_unbound_provider(executor):
    names = {'system:serviceaccounts:' + PROVIDER_NS,
             'system:serviceaccount:' + PROVIDER_NS + ':' + PROVIDER_NAME}
    for resource in ('rolebindings', 'clusterrolebindings'):
        result = json.loads(executor.command(['kubectl', 'get', resource + '.rbac.authorization.k8s.io',
                                              '--all-namespaces', '-o', 'json']).stdout)
        if not isinstance(result.get('items'), list) or result.get('metadata', {}).get('continue'):
            raise ValueError('incomplete provider binding inventory')
        for binding in result['items']:
            for subject in binding.get('subjects') or []:
                namespace = subject.get('namespace') or binding['metadata'].get('namespace')
                if subject['name'] in names or (subject['kind'] == 'ServiceAccount'
                        and subject['name'] == PROVIDER_NAME and namespace == PROVIDER_NS):
                    raise ValueError('Siren provider must remain unbound')


def check_writer_boundary(executor, profile):
    require_unbound_siren_role(executor)
    for resource in ('rolebindings', 'clusterrolebindings'):
        result = json.loads(executor.command(['kubectl','get',resource+'.rbac.authorization.k8s.io',
                                              '--all-namespaces','-o','json']).stdout)
        if not isinstance(result.get('items'), list) or result.get('metadata',{}).get('continue'):
            raise ValueError('incomplete writer binding inventory')
        for binding in result['items']:
            for subject in binding.get('subjects') or []:
                if ((subject['kind']=='ServiceAccount'
                     and subject.get('namespace', binding['metadata'].get('namespace'))==WRITER_NS)
                    or subject['name'] in {'system:serviceaccounts:'+WRITER_NS,
                                           'system:serviceaccount:'+WRITER_NS+':'+WRITER_NAME}):
                    raise ValueError('isolated writer must remain unbound')
    if profile == WRITER_ACCOUNT:
        receipt = json.loads((STATE_ROOT/WRITER_SPACE/'receipt.json').read_text())
        if (receipt['profile'] != WRITER_SPACE or receipt['outcome'] != 'applied'
                or receipt['acceptedDigest'] != receipt['artifactDigest']
                or receipt['contractDigest'] != digest(canonical(contract(WRITER_SPACE)))):
            raise ValueError('writer namespace receipt mismatch')
        uids = {item['object']:item['uid'] for item in receipt['objects']}
        readback(executor,WRITER_SPACE,uids)
        return uids['core/Namespace/_/'+WRITER_NS]


def require_unbound_siren_role(executor):
    # Even a dormant RoleBinding would activate on first installation of its Role.
    result = json.loads(executor.command([
        'kubectl', 'get', 'rolebindings.rbac.authorization.k8s.io', '-n', 'payments', '-o', 'json'
    ]).stdout)
    if not isinstance(result.get('items'), list) or result.get('metadata', {}).get('continue'):
        raise ValueError('incomplete payments RoleBinding inventory')
    for item in result['items']:
        ref = item['roleRef']
        if ref['kind'] == 'Role' and ref['name'] == 'siren-payment-credential-writer':
            raise ValueError('Siren payment guard requires an unbound Role')


def receipt_boundary(executor):
    identities={}
    for desired in objects('initial-receipt-namespace'):
        kind=desired['kind']
        if kind=='ConfigMap':
            continue
        name=desired['metadata']['name']
        live=json.loads(executor.command(['kubectl','get',kind,name,'-o','json']).stdout)
        metadata=live['metadata']
        if not metadata.get('uid') or metadata.get('deletionTimestamp') or metadata.get('name')!=name or live['kind']!=kind:
            raise ValueError('invalid receipt boundary identity')
        identities[kind]=metadata['uid']
        if kind=='Namespace':
            if live['status']['phase']!='Active' or metadata['labels']['pod-security.kubernetes.io/enforce']!='restricted':
                raise ValueError('receipt namespace is not active and restricted')
            continue
        spec=desired['spec']
        if kind=='ValidatingAdmissionPolicy':
            spec['matchConstraints'].update(matchPolicy='Equivalent',namespaceSelector={},objectSelector={})
        if live['spec']!=spec:
            raise ValueError('receipt admission policy differs from reviewed scope')
    return identities


def readback(executor, profile, expected_uids=None, *, reader_successor=False, placement_successor=False):
    """Prove each fixed desired field; RBAC authority is compared without defaults."""
    if profile in RUNTIME_PROFILES:
        from independent_runtime_bootstrap import readback as runtime_readback
        return runtime_readback(executor,profile,expected_uids)
    def contains(actual, desired):
        if isinstance(desired, dict):
            return isinstance(actual, dict) and all(key in actual and contains(actual[key], value) for key, value in desired.items())
        if isinstance(desired, list):
            return isinstance(actual, list) and len(actual) == len(desired) and all(contains(a, b) for a, b in zip(actual, desired))
        return actual == desired
    if profile in WORKER_PROFILES:
        from tenant_api_worker_access import verify
        verify(executor,profile,getattr(executor,'worker_dependencies',None))
    if profile==ROUTE_PROFILE:
        existing_custody_route(executor,getattr(executor,'custody_route_uid',None))
    identities = []
    for desired in objects(profile):
        meta = desired['metadata']
        kind = 'tenants.tenancy.re8ch.com' if desired['kind'] == 'Tenant' and desired['apiVersion'].startswith('tenancy.re8ch.com/') else desired['kind']
        live = canonical_optional_empty(json.loads(executor.command(['kubectl','get',kind,meta['name'],*(['-n',meta['namespace']] if meta.get('namespace') else []),'-o','json']).stdout), desired)
        if profile in kubevirt.PROFILES:
            if live['metadata'].get('deletionTimestamp'):
                raise ValueError('KubeVirt target terminating')
            if placement_successor and profile == kubevirt.OPERATOR and kind == 'Deployment':
                kubevirt.affinity(desired)[kubevirt.REQUIRED] = kubevirt.affinity(kubevirt.objects(kubevirt.PLACEMENT)[0])[kubevirt.REQUIRED]
            # scheduling/v1 omits a false globalDefault on GET.
            if profile == kubevirt.FOUNDATION and kind == 'PriorityClass':
                if live.setdefault('globalDefault', False) is not False:
                    raise ValueError('KubeVirt priority must remain non-default')
            if kind == 'Namespace' and live['metadata'].get('labels', {}).get('tenancy.re8ch.com/tenant'):
                raise ValueError('KubeVirt namespace has a tenant owner')
        if profile in tenant_limit.PROFILES and desired['kind'] != 'ConfigMap':
            tenant_limit.verify(live, profile, tenant_limit.LIMITS[profile][1])
        if profile in {'initial-meta-wed2c', 'initial-merchant-web', 'initial-direct-relay'} and kind == 'CiliumNetworkPolicy':
            if live.get('spec') != desired['spec'] or live.get('specs') or live['metadata'].get('deletionTimestamp'):
                raise ValueError('direct merchant web policy readback changed')
        if profile in pilot.PROFILES and kind == 'CiliumNetworkPolicy':
            pilot.exact(live, desired)
        if profile in {DESKTOP_ACCESS, VNC_NETWORK} and (live['metadata'].get('deletionTimestamp')
                or kind == 'CiliumNetworkPolicy' and (live.get('spec') != desired['spec'] or live.get('specs'))):
            raise ValueError('desktop isolation or authority changed')
        if profile == MERCHANT_QUOTA and desired['kind'] == 'ClusterPolicy':
            if digest(canonical(live['spec'])) != MERCHANT_QUOTA_TARGET:
                raise ValueError('quota policy readback differs from the reviewed destination')
        if expected_uids is not None and live.get('metadata',{}).get('uid') != expected_uids.get(object_identity(desired)):
            raise ValueError('applied object was replaced: '+object_identity(desired))
        if profile == 'initial-input-grant-access':
            if live['metadata'].get('deletionTimestamp'):
                raise ValueError('input grant bootstrap target is being removed')
            if kind == 'Role':
                check_input_bindings(executor, installed=True)
            if kind == 'ConfigMap' and (live.get('data') or live.get('binaryData') or live.get('immutable')):
                raise ValueError('input grant bootstrap requires empty mutable ConfigMaps')
        if profile == READER_CERT and kind == 'Certificate' and live['metadata']['uid'] != executor.reader_certificate_uid:
            raise ValueError('reader certificate was replaced')
        if reader_successor and profile == READER_PROFILES[0] and kind == 'Certificate':
            # Keep the original claim and UID proofs. Only a signed, accepted name change supersedes its spec.
            change = json.loads((STATE_ROOT/READER_CERT/'receipt.json').read_text())
            if (change['outcome'] != 'applied' or change['profile'] != READER_CERT
                    or change['contractDigest'] != digest(canonical(contract(READER_CERT)))
                    or change['acceptedDigest'] != live['metadata']['annotations']['delivery.re8ch.com/artifact-digest']
                    or {'object': READER_CERT_ID, 'uid': live['metadata']['uid']} not in change['objects']):
                raise ValueError('reader certificate receipt differs')
            desired = next(d for d in objects(READER_CERT) if d['kind'] == 'Certificate')
        if profile in {SIREN_PROVIDER, WRITER_ACCOUNT} and kind == 'ServiceAccount':
            if (live.get('automountServiceAccountToken') is not False or live.get('secrets')
                    or live.get('imagePullSecrets') or live['metadata'].get('deletionTimestamp')):
                raise ValueError('unexpected isolated writer credentials' if profile == WRITER_ACCOUNT
                                 else 'unexpected provider credentials')
            if profile == SIREN_PROVIDER:
                require_unbound_provider(executor)
            else:
                check_writer_boundary(executor, profile)
        if profile == WRITER_SPACE and kind == 'Namespace' and live['metadata'].get('deletionTimestamp'):
            raise ValueError('writer namespace terminating')
        if profile in {SOURCE_SPACE, SOURCE_CUSTODY, SOURCE_ACCESS, SOURCE_ENTRY} and live['metadata'].get('deletionTimestamp'):
            raise ValueError('source custody target terminating')
        if profile == EXPOSURE_ACCESS and live['metadata'].get('deletionTimestamp'):
            raise ValueError('public exposure access target terminating')
        if profile == PAYMENT_TARGETS and kind == 'Secret':
            if live.get('immutable') or any(live['metadata'].get(k) for k in
                    ('labels','annotations','ownerReferences','finalizers','deletionTimestamp')):
                raise ValueError('Siren bootstrap target metadata drift')
        if profile == 'initial-siren-payment-guard':
            if live['metadata'].get('deletionTimestamp'):
                raise ValueError('Siren payment guard is being removed')
            if kind == 'Role':
                require_unbound_siren_role(executor)
            if kind in {'ValidatingAdmissionPolicy', 'ValidatingAdmissionPolicyBinding'}:
                if kind == 'ValidatingAdmissionPolicy':
                    desired['spec']['matchConstraints'].update(
                        matchPolicy='Equivalent', namespaceSelector={}, objectSelector={})
                if live['spec'] != desired['spec']:
                    raise ValueError('Siren payment admission scope drift')
        if profile == CENTURION_PROXY and desired['kind'] == 'StatefulSet':
            # SSA merges env by name. Keep strict list checks for every other field.
            codex = live['spec']['template']['spec']['containers'][0]
            codex['env'] = sorted((e for e in codex['env'] if e['name'] in {'HTTPS_PROXY', 'https_proxy'}),
                                  key=lambda e: e['name'])
        if not live.get('metadata', {}).get('uid') or not contains(live, desired):
            raise ValueError('fixed initial readback differs: '+object_identity(desired))
        if profile=='initial-broker-network' and desired['kind']=='NetworkPolicy':
            if live.get('spec')!=desired['spec'] or live['metadata']['uid']!=getattr(executor,'broker_policy_uid',None):
                raise ValueError('fixed broker network policy differs or was replaced')
        if desired['kind']=='ConfigMap' and 'data' in desired:
            actual_data=live.get('data')
            if profile in {ACTIVATION_PROFILE,R2_PROFILE,R3_PROFILE} and meta['name']==state_configmap_name('platform-root-'+profile):
                allowed=set(desired['data'])|{'accepted-state.json','initial-existing-activation.json','initial-existing-r2.json','initial-existing-r3.json','last-result.json'}
                exact=isinstance(actual_data,dict) and not set(actual_data)-allowed and all(actual_data.get(k)==v for k,v in desired['data'].items())
            else:
                exact=actual_data==desired['data']
            if not exact or live.get('binaryData'):
                raise ValueError('initial controller code bytes differ')
        if profile == receipts.PROFILE and desired['kind'] == 'Secret':
            if live.get('data') != receipts.projection(executor.receipt_window):
                raise ValueError('receipt projection changed')
        elif desired['kind']=='Secret' and live.get('data',{})!=desired.get('data',{}):
            raise ValueError('initial Secret custody changed')
        if desired['kind']=='CustomResourceDefinition' and profile in (tenant_limit.SCHEMA, tenant_limit.REVERT):
            # tenant_limit.verify above checks the full normalized spec and
            # exact CEL. The signed object describes only the field delta.
            ready = {c['type'] for c in live.get('status', {}).get('conditions', []) if c['status'] == 'True'}
            if not {'Established', 'NamesAccepted'} <= ready:
                raise ValueError('tenant schema is not established')
        elif desired['kind']=='CustomResourceDefinition':
            if [(v['name'],v.get('schema')) for v in live['spec']['versions']] != [(v['name'],v.get('schema')) for v in desired['spec']['versions']]:
                raise ValueError('initial CRD schema differs')
        if profile in {'initial-identity-cli-access','initial-user-hub-access'} and desired['kind']=='Role' and live['metadata']['uid']!=getattr(executor,EXISTING_TARGETS[profile][1],None):
            raise ValueError('existing identity Role was replaced')
        if profile in {RESTORE_GROUP, RETIRE_GROUP} and object_identity(desired) == RETIRE_ID:
            if catalog_retirement(executor, after=profile == RETIRE_GROUP)[1] != executor.catalog_delivery:
                raise ValueError('Catalog changed during retirement')
        if profile=='initial-agent-town-codex-access' and object_identity(desired)==SUPERVISOR_BINDING and live['metadata']['uid']!=getattr(executor,'supervisor_binding_uid',None):
            raise ValueError('existing supervisor writer binding was replaced')
        if (desired['kind'] in {'Role','RoleBinding'} or
                (profile == kubevirt.OPERATOR and desired['kind'] in {'ClusterRole', 'ClusterRoleBinding'})):
            if profile == kubevirt.OPERATOR and live.get('aggregationRule') is not None:
                raise ValueError('unexpected KubeVirt role aggregation')
            for field in ['rules','subjects','roleRef']:
                if live.get(field) != desired.get(field):
                    raise ValueError('fixed initial RBAC authority differs')
            if any(k.startswith('rbac.authorization.kubernetes.io/aggregate-to-') for k in live['metadata'].get('labels', {})):
                raise ValueError('initial RBAC aggregation is forbidden')
        identities.append({'object':object_identity(desired),'uid':live['metadata']['uid']})
    return identities


# An access revision must name its accepted predecessor in the reviewed change.
ACCESS_PREDECESSORS = {
    VNC_NETWORK: VNC_PREDECESSOR,
    'initial-eighti-openapi-access': 'sha256:8c4a17528d432afd580a2c2949145da2bc735fb8f4a6d79f77d380b8ff29ea71',
    'initial-workload-executor-access': 'sha256:04f78bffaeace02059c41c045e3512daa42726baad62e942264cbeb710073d57',
}


def access_revision(profile, accepted, target, inventory):
    if profile not in ACCESS_PREDECESSORS or accepted.get('acceptedDigest') == target:
        return None
    predecessor = ACCESS_PREDECESSORS[profile]
    if accepted.get('appliedDigest') != predecessor or accepted.get('acceptedDigest') != predecessor:
        raise ValueError('unexpected access revision predecessor')
    refs = accepted.get('objectRefs', [])
    uids = {object_identity(dict(apiVersion=r['apiVersion'], kind=r['kind'], metadata=r)): r.get('uid') for r in refs}
    if (sorted(uids) != sorted(inventory) or len(refs) != len(uids) or not uids
            or sorted(accepted.get('inventory', [])) != sorted(inventory) or not all(uids.values())):
        raise ValueError('access revision requires unchanged inventory and recorded identities')
    return uids


def verify_access_uids(executor, profile, uids):
    for doc in objects(profile):
        meta = doc['metadata']
        args = ['kubectl','get',doc['kind'],meta['name'],'-o','json']
        if meta.get('namespace'):
            args.extend(['-n',meta['namespace']])
        live = json.loads(executor.command(args).stdout)['metadata']
        if live.get('deletionTimestamp') or live.get('uid') != uids.get(object_identity(doc)):
            raise ValueError('access revision target was replaced or is deleting')


def execute(profile,oci_digest,revision,publisher_run,approval_ref,ownership_ref,artifact,plan_hash=None,*,executor=None):
    # Only an opaque, node-owned reference is selected. No credential values are returned.
    os.environ['KUBECONFIG']=KUBECONFIG
    os.environ.pop('EXECUTOR_AUDIENCE',None)
    executor=executor or Executor()
    if (profile in CENTURION_GENERATION or profile in EXISTING_TARGETS or profile in SEED_PROFILES or profile in {VNC_NETWORK,ROUTE_PROFILE,ACTIVATION_PROFILE,EGRESS_PROFILE,R2_PROFILE,R3_PROFILE} or profile in WORKER_PROFILES or profile in RUNTIME_PROFILES) and type(executor).apply is not Executor.apply:
        raise ValueError('fixed existing-object executor guard is required')
    if profile in CENTURION_GENERATION or profile in EXISTING_TARGETS or profile in SEED_PROFILES or profile in {VNC_NETWORK,ROUTE_PROFILE,ACTIVATION_PROFILE,EGRESS_PROFILE,R2_PROFILE,R3_PROFILE} or profile in WORKER_PROFILES or profile in RUNTIME_PROFILES:
        executor.initial_profile=profile
    if profile in SEED_PROFILES:
        executor.create_only_uids = {}
        desired = SharedExecutor.with_audit(objects(profile), {
            'releaseId': 'platform-root-' + profile, 'bundle': {'digest': oci_digest}})
        executor.create_only_expected = {object_identity(item): item for item in desired}
    verified_source(revision,publisher_run)
    plan=prepare(profile,oci_digest,revision,publisher_run,approval_ref,ownership_ref,artifact,executor)
    if plan_hash is None:
        return plan
    if plan_hash!=plan['planHash']:
        raise ValueError('initial apply requires the exact reviewed current plan hash')
    root=STATE_ROOT/profile
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    with (STATE_ROOT/'native-owner.lock').open('a+') as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        if profile == REGISTRY_PROMOTION and promotion_dependencies(executor, revision) != plan['promotionDependencies']:
            raise ValueError('registry promotion ownership changed after preview')
        if profile in kubevirt.PROFILES and kubevirt.dependencies(
                executor, profile, ownership_ref, STATE_ROOT, contract, readback) != plan['kubevirtDependencies']:
            raise ValueError('KubeVirt dependencies changed after preview')
        if profile == SIREN_SETTLEMENT and siren_settlement_dependencies(executor) != plan['settlementDependencies']:
            raise ValueError('Siren installation target changed after plan')
        if profile in READER_PROFILES and reader_dependencies(executor, profile) != plan['readerDependencies']:
            raise ValueError('reader dependency changed after plan')
        if profile == NUCLIO_OBSERVER:
            require_unused_nuclio_observers(executor)
        if profile=='initial-siren-payment-guard':
            require_unbound_siren_role(executor)
        if profile=='initial-receipt-writer' and receipt_boundary(executor)!=plan['receiptBoundary']:
            raise ValueError('receipt admission boundary replaced after plan')
        if profile==METADATA_PROFILE:
            from agent_runtime_metadata_read import execute as metadata_execute
            return metadata_execute(executor,plan,contract(profile),root)
        if profile==CUSTOMER_ARTIFACT_PROFILE:
            from network_customer_artifact_projection import execute as customer_execute
            return customer_execute(executor,plan,contract(profile),root)
        if profile in AUTH_PROFILES:
            from authentication_config_handoff import execute as auth_handoff_execute
            return auth_handoff_execute(executor,plan,contract(profile),root,profile)
        if profile=='initial-conformance-crd-handoff':
            from crd_ownership_handoff import execute as handoff_execute
            return handoff_execute(executor,plan,contract(profile),root)
        if (root/'in-flight.json').exists():
            if profile!=ACTIVATION_PROFILE or not (root/'zero-write-recovery.json').is_file():
                raise ValueError('prior initial outcome requires audited reconciliation; do not retry')
            from activation_zero_write_recovery import consume
            root=consume(root,plan,executor,objects(profile))
        value=contract(profile);release=value['metadata']['name'];namespace=value['spec']['target']['namespace']
        state_name=state_configmap_name(release)
        original=None
        # A missing exact state object is valid only for first installation.
        result=executor.command(['kubectl','get','configmap',state_name,'-n',namespace,'--ignore-not-found','-o','json'])
        if result.stdout.strip():
            original=json.loads(result.stdout)
        else:
            original={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':state_name,'namespace':namespace},'data':{}}
        original_path=root/'original-state.json';atomic_json(original_path,original)
        accepted_before=json.loads(original.get('data',{}).get('accepted-state.json','null'))
        access_uids = None
        if profile == VNC_NETWORK and not accepted_before:
            raise ValueError('VNC revision requires accepted state')
        if profile in CATALOG_PROFILES and not accepted_before:
            raise ValueError('Catalog requires the existing accepted state')
        if accepted_before:
            if profile in WORKER_PROFILES and json.loads(original.get('data',{}).get('initial-existing-worker.json','null'))!=plan['existingWorkerAccess']:
                raise ValueError('accepted worker dependency identity changed or is missing')
            if profile==ROUTE_PROFILE and json.loads(original.get('data',{}).get('initial-existing-route.json','null'))!=plan['existingRoute']:
                raise ValueError('accepted custody route was replaced or its UID binding is missing')
            if profile in EXISTING_TARGETS:
                target,attribute=EXISTING_TARGETS[profile]
                bindings=json.loads(original.get('data',{}).get('initial-existing-objects.json','{}'))
                if set(bindings)!={target} or not isinstance(bindings[target],str) or not bindings[target]:
                    raise ValueError('durable existing-object identity binding is missing')
                if getattr(executor,attribute,bindings[target])!=bindings[target]:
                    raise ValueError('accepted existing object was replaced')
                setattr(executor,attribute,bindings[target])
            contract_path=ROOT/'contracts/releases/platform-root'/(profile+'.yaml')
            _,accepted_before,_=replay_state(original_path,contract_path)
            if (replay_decision(original_path,contract_path)!='eligible'
                    or accepted_before.get('clusterRef','re8ch')!='re8ch'
                    or accepted_before.get('healthyDigest') not in {None,accepted_before['appliedDigest']}):
                raise ValueError('initial receipt is not eligible for reconciliation')
            if profile in ACCESS_PREDECESSORS:
                access_uids = access_revision(profile, accepted_before, oci_digest, plan['inventory'])
            if access_uids:
                if profile == VNC_NETWORK:
                    if access_uids != VNC_IDENTITIES or value['spec']['authorization']['forceConflictObjects'] != sorted(VNC_IDENTITIES):
                        raise ValueError('merchant VNC revision scope changed')
                elif value['spec']['authorization']['forceConflictObjects']:
                    raise ValueError('access revisions cannot force ownership')
                verify_access_uids(executor, profile, access_uids)
            elif profile not in CATALOG_PROFILES or not catalog.advance(profile, original, accepted_before, CATALOG_LOCK):
                if (accepted_before.get('acceptedDigest')!=oci_digest
                        or accepted_before.get('payloadDigest')!=digest((artifact/'release.bundle').read_bytes())
                        or accepted_before.get('appliedDigest')!=oci_digest):
                    raise ValueError('initial establishment already accepted another digest; use the steady-state writer')
                if profile in RUNTIME_PROFILES:
                    try:
                        uids=json.loads(original['data']['initial-runtime-identities.json'])
                        dependencies=json.loads(original['data']['initial-runtime-dependencies.json'])
                    except (KeyError,ValueError,TypeError):
                        raise ValueError('runtime seed accepted identity receipt is missing') from None
                    if dependencies!=plan['runtimeBinding']['dependencies']:
                        raise ValueError('runtime seed dependency identity changed')
                    evidence=readback(executor,profile,expected_uids=uids)
                else:
                    evidence=readback(executor,profile)
                return {**plan,'outcome':'no-op','acceptedDigest':oci_digest,'objects':evidence,
                        'consumerVerified':False,'runtimeHealthVerified':False,'ownershipReturnRequired':True}
        original_path=root/'original-state.json';atomic_json(original_path,original)
        context={'GITHUB_REPOSITORY':'re8ch/service-backend','GITHUB_REF':'refs/heads/main','GITHUB_SHA':revision,'GITHUB_RUN_ID':publisher_run}
        # These fields identify the verified artifact publisher, not this native execution.
        with environment(context):
            for phase in ['preview','apply']:
                state=root/phase;hydrate(original_path,state,release)
                operation_path=root/(phase+'-operation.json')
                request(ROOT/'contracts/releases/platform-root'/(profile+'.yaml'),artifact/'bundle-metadata.json',state,
                        REGISTRY+profile,oci_digest,operation_path,action='reconcile' if profile in RUNTIME_PROFILES else 'force-reconcile',
                        force_objects=value['spec']['authorization']['forceConflictObjects'],approval_ref=approval_ref)
                operation=json.loads(operation_path.read_text())
                if phase=='apply':
                    if access_uids:
                        verify_access_uids(executor, profile, access_uids)
                    atomic_json(root/'in-flight.json',plan)
                executor.apply_only=True
                if phase=='preview':
                    _, preview_objects, _=executor.validate(value,operation,artifact/'release.bundle',Store(state,release))
                    executor.apply(executor.with_audit(preview_objects,operation),value['spec']['authorization']['fieldManager'],
                                   dry_run=True,force_objects=set(value['spec']['authorization']['forceConflictObjects']),require_existing=False)
                    result={'outcome':'previewed','operationId':operation['operationId'],'mutation':False}
                else:
                    result=executor.reconcile(value,operation,artifact/'release.bundle',state,verify_signature=False)
                atomic_json(root/(phase+'-result.json'),result)
                if result['outcome'] not in ({'previewed'} if phase=='preview' else {'applied'}):
                    raise ValueError('initial executor did not prove '+phase+' success')
        if profile==R2_PROFILE:
            from cube_network_activation_r2_access import verify_dependencies
            verify_dependencies(executor)
        if profile==R3_PROFILE:
            from cube_network_activation_r3_access import verify_dependencies
            verify_dependencies(executor)
        if profile==EGRESS_PROFILE:
            egress_namespace(executor,executor.egress_namespace_uid)
        if profile==ACTIVATION_PROFILE:
            from cube_network_activation_access import initialize_state,verify
            initialize_state(executor);verify(executor)
        if profile in pilot.PROFILES:
            meta = pilot.policy(profile)['metadata']
            executor.command(['kubectl', 'wait', '--for=condition=Valid', '--timeout=30s',
                              'ciliumnetworkpolicy/' + meta['name'], '-n', meta['namespace']])
        if profile in SEED_PROFILES:
            evidence=readback(executor,profile,expected_uids=executor.create_only_uids)
        elif profile in RUNTIME_PROFILES:
            evidence=readback(executor,profile,expected_uids=executor.runtime_binding['existing'])
        elif access_uids:
            evidence=readback(executor,profile,expected_uids=access_uids)
        else:
            evidence=readback(executor,profile)
        # Same bounded persistence primitive used by protected delivery workflows.
        live=json.loads(executor.command(['kubectl','get','configmap',state_name,'-n',namespace,'-o','json']).stdout)
        atomic_json(original_path,live)
        patch=root/'state-patch.json'
        state_patch(original_path,root/'apply',release,root/'apply-result.json',patch)
        if profile in RUNTIME_PROFILES:
            patch_value=json.loads(patch.read_text())
            patch_value['data']['initial-runtime-identities.json']=json.dumps({e['object']:e['uid'] for e in evidence},sort_keys=True)
            patch_value['data']['initial-runtime-dependencies.json']=json.dumps(plan['runtimeBinding']['dependencies'],sort_keys=True)
            atomic_json(patch,patch_value)
        if profile in EXISTING_TARGETS:
            target,attribute=EXISTING_TARGETS[profile]
            state_patch_value=json.loads(patch.read_text())
            state_patch_value['data']['initial-existing-objects.json']=json.dumps({target:getattr(executor,attribute)},sort_keys=True)
            atomic_json(patch,state_patch_value)
        if profile==ACTIVATION_PROFILE:
            patch_value=json.loads(patch.read_text());patch_value['data']['initial-existing-activation.json']=json.dumps(plan['existingActivation'],sort_keys=True);atomic_json(patch,patch_value)
        if profile==R2_PROFILE:
            patch_value=json.loads(patch.read_text());patch_value['data']['initial-existing-r2.json']=json.dumps(plan['existingActivationR2'],sort_keys=True);atomic_json(patch,patch_value)
        if profile==R3_PROFILE:
            patch_value=json.loads(patch.read_text());patch_value['data']['initial-existing-r3.json']=json.dumps(plan['existingActivationR3'],sort_keys=True);atomic_json(patch,patch_value)
        if profile in WORKER_PROFILES:
            patch_value=json.loads(patch.read_text());patch_value['data']['initial-existing-worker.json']=json.dumps(plan['existingWorkerAccess'],sort_keys=True);atomic_json(patch,patch_value)
        if profile==ROUTE_PROFILE:
            patch_value=json.loads(patch.read_text());patch_value['data']['initial-existing-route.json']=json.dumps(plan['existingRoute'],sort_keys=True);atomic_json(patch,patch_value)
        executor.command(['kubectl','patch','configmap',state_name,'-n',namespace,'--type=merge','--patch-file',str(patch)])
        confirmed=json.loads(executor.command(['kubectl','get','configmap',state_name,'-n',namespace,'-o','json']).stdout)
        accepted=json.loads(confirmed['data']['accepted-state.json'])
        if profile in WORKER_PROFILES and json.loads(confirmed['data'].get('initial-existing-worker.json','null'))!=plan['existingWorkerAccess']:
            raise ValueError('worker dependency identity was not durably read back')
        if profile==ROUTE_PROFILE and json.loads(confirmed['data'].get('initial-existing-route.json','null'))!=plan['existingRoute']:
            raise ValueError('custody route UID binding was not durably read back')
        if profile in EXISTING_TARGETS and json.loads(confirmed['data'].get('initial-existing-objects.json','{}'))!={EXISTING_TARGETS[profile][0]:getattr(executor,EXISTING_TARGETS[profile][1])}:
            raise ValueError('existing object identity was not durably read back')
        if profile==ACTIVATION_PROFILE:
            from cube_network_activation_access import verify
            verify(executor)
            if json.loads(confirmed['data'].get('initial-existing-activation.json','null'))!=plan['existingActivation']:
                raise ValueError('activation identity commitment was not persisted')
        if profile in RUNTIME_PROFILES:
            if (json.loads(confirmed['data'].get('initial-runtime-identities.json','null'))!={e['object']:e['uid'] for e in evidence}
                    or json.loads(confirmed['data'].get('initial-runtime-dependencies.json','null'))!=plan['runtimeBinding']['dependencies']):
                raise ValueError('runtime seed identity receipt was not durably read back')
        if accepted['appliedDigest']!=oci_digest:
            raise ValueError('initial accepted digest was not durably read back')
        receipt={**plan,'outcome':'applied','operationId':operation['operationId'],
                 'acceptedDigest':oci_digest,'objects':evidence,'consumerVerified':False,'runtimeHealthVerified':False,'ownershipReturnRequired':True}
        atomic_json(root/'receipt.json',receipt)
        (root/'in-flight.json').unlink()
        return receipt


def finalization(profile, oci_digest, revision, publisher_run, approval_ref, ownership_ref,
                 artifact, executor_revision, recovery_hash=None, *, executor=None):
    """Finalize only a proved complete first apply; never reapply desired objects."""
    foundation = profile == kubevirt.FOUNDATION
    schema = profile == tenant_limit.SCHEMA
    empty = profile == PAYMENT_TARGETS
    if empty:
        import siren_empty_recovery as repair
    elif not foundation and not schema and profile != 'initial-agent-town-codex-access':
        raise ValueError('finalization is limited to the reviewed Codex bootstrap')
    os.environ['KUBECONFIG']=KUBECONFIG
    os.environ.pop('EXECUTOR_AUDIENCE',None)
    verified_source(executor_revision,publisher_run)
    executor=executor or Executor()
    executor.initial_profile=profile
    plan=prepare(profile,oci_digest,revision,publisher_run,approval_ref,ownership_ref,artifact,executor,**({"recover_empty":True} if empty else {"recover_foundation":True} if foundation else {"recover_schema":True} if schema else {}))
    root=STATE_ROOT/profile
    with (STATE_ROOT/'native-owner.lock').open('a+') as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        admission=root/'in-flight.json'
        archived=root/'finalized-in-flight.json'
        if admission.exists() and archived.exists():
            raise ValueError('ambiguous finalization admission')
        original=json.loads((admission if admission.exists() else archived).read_text())
        if original != plan:
            raise ValueError('finalization differs from the original admitted plan')
        value=contract(profile); release=value['metadata']['name']; namespace=value['spec']['target']['namespace']
        operation=json.loads((root/'apply-operation.json').read_text())
        result=json.loads((root/'apply-result.json').read_text())
        store=Store(root/'apply',release); state=store.state()
        validate_schema(operation,'release-operation.schema.json')
        validate_schema(result,'release-operation-result.schema.json')
        validate_schema(state,'release-accepted-state.schema.json')
        manifest,_=load_archive(artifact/'release.bundle')
        inventory=sorted(plan['inventory']); request_digest=digest(canonical(operation))
        expected_github={'repository':'re8ch/service-backend','workflow':value['spec']['provenance']['workflow'],
                         'ref':'refs/heads/main','commit':revision,'runId':publisher_run,
                         'environment':value['spec']['provenance']['environment'],'audience':value['spec']['provenance']['audience']}
        if (operation['releaseId'] != release or operation.get('target') != value['spec']['target']['cluster']+'/'+namespace
                or operation.get('contractDigest') != digest(canonical(value)) or operation.get('github') != expected_github
                or operation.get('action') != 'force-reconcile' or operation.get('approvalRef') != approval_ref
                or set(operation.get('forceConflictObjects',[])) != set(value['spec']['authorization']['forceConflictObjects'])
                or operation.get('previousApprovedDigest') is not None
                or operation['bundle']['reference'] != REGISTRY+profile
                or operation['bundle']['digest'] != oci_digest
                or operation['bundle']['payloadDigest'] != digest((artifact/'release.bundle').read_bytes())
                or result != store.result(operation['operationId'])
                or result.get('operationId') != operation['operationId'] or result.get('requestDigest') != request_digest
                or result.get('releaseId') != release or result.get('outcome') != 'applied'
                or result.get('approvedDigest') != oci_digest or result.get('observedDigest') != oci_digest
                or result.get('health',{}).get('status') != 'unknown'
                or result.get('application') != {'status':'complete','attemptedInventory':inventory,'appliedInventory':inventory}
                or manifest['inventory'] != inventory or result['inventoryDigest'] != manifest['inventoryDigest']):
            raise ValueError('finalization requires the exact complete apply result')
        if (state.get('releaseId') != release or state.get('clusterRef') != value['spec']['target']['cluster']
                or state.get('sequence') != operation['sequence'] or state.get('history') != []
                or state.get('lastOperationId') != operation['operationId']
                or state.get('requestDigest') != request_digest or state.get('bundleReference') != REGISTRY+profile
                or state.get('payloadDigest') != operation['bundle']['payloadDigest']
                or state.get('inventory') != inventory or state.get('inventoryDigest') != manifest['inventoryDigest']
                or state.get('appliedDigest') != oci_digest or state.get('acceptedDigest') != oci_digest
                or state.get('blocked') is not False or state.get('suspended') or 'healthyDigest' in state):
            raise ValueError('finalization local accepted state differs from the complete apply')
        if schema:
            tenant_limit.verify_schema_evidence(root, plan, operation)
        original_state=state
        state=json.loads(json.dumps(state))
        recorded_existing={item['object']:item['uid'] for item in plan.get('existingObjects',[])}
        if foundation:
            if (plan['planHash'] != 'sha256:2453ec0041c9dd82595b6300f7b7be27002f093bf425326efe02dd349a51c984'
                    or operation['operationId'] != '68c00891-c0ef-4b3f-9ffc-252ff15cd814'):
                raise ValueError('only the original KubeVirt foundation operation is recoverable')
            recorded_existing[object_identity(kubevirt.pilot_identity())] = plan['kubevirtDependencies']['nodeUID']
        refs=state.get('objectRefs',[])
        for ref in refs:
            identity=object_identity({'apiVersion':ref['apiVersion'],'kind':ref['kind'],'metadata':{'name':ref['name'],**({'namespace':ref['namespace']} if 'namespace' in ref else {})}})
            if not ref.get('uid') and identity in recorded_existing:
                ref['uid']=recorded_existing[identity]
        uids={object_identity({'apiVersion':r['apiVersion'],'kind':r['kind'],
             'metadata':{'name':r['name'],**({'namespace':r['namespace']} if 'namespace' in r else {})}}):r.get('uid') for r in refs}
        if len(refs)!=len(inventory) or set(uids)!=set(inventory) or any(not isinstance(u,str) or not u for u in uids.values()):
            raise ValueError('complete recorded object UID inventory required')
        if foundation and uids[object_identity(kubevirt.pilot_identity())] != plan['kubevirtDependencies']['nodeUID']:
            raise ValueError('KubeVirt pilot binding differs')
        if empty:
            if plan['planHash'] != repair.PLAN or operation['operationId'] != repair.OPERATION or archived.exists():
                raise ValueError('only the original in-flight empty target operation is recoverable')
            readback(executor,'initial-siren-payment-guard')
            require_unbound_siren_role(executor)
            evidence=repair.check(executor,uids)
        else:
            evidence=readback(executor,profile,uids)
        state_name=state_configmap_name(release)
        live=json.loads(executor.command(['kubectl','get','configmap',state_name,'-n',namespace,'-o','json']).stdout)
        if live['metadata'].get('uid') != uids['core/ConfigMap/'+namespace+'/'+state_name] or not live['metadata'].get('resourceVersion'):
            raise ValueError('finalization state object was replaced')
        existing=live.get('data',{})
        if schema:
            tenant_limit.verify_schema_state(live, oci_digest, archived=archived.exists())
        if empty:
            repair.verify(live,repair.STATE)
        if foundation and (live.get('binaryData') or (existing and (
                set(existing) != {'accepted-state.json','last-result.json'}
                or json.loads(existing['accepted-state.json']) != state
                or json.loads(existing['last-result.json']) != result))):
            raise ValueError('unexpected KubeVirt foundation state')
        bindings={} if empty or foundation else {EXISTING_TARGETS[profile][0]:getattr(executor,EXISTING_TARGETS[profile][1])}
        accepted=json.loads(existing.get('accepted-state.json','null'))
        if accepted is not None and (accepted!=state or json.loads(existing.get('last-result.json','null'))!=result
                or json.loads(existing.get('initial-existing-objects.json','{}' if foundation else 'null'))!=bindings):
            raise ValueError('finalization refuses another accepted outcome')
        if foundation:
            checkpoint={**plan,'outcome':'applied','operationId':operation['operationId'],
                        'acceptedDigest':oci_digest,'objects':evidence,'consumerVerified':False,
                        'runtimeHealthVerified':False,'ownershipReturnRequired':True}
            if (root/'receipt.json').exists() and (accepted is None or json.loads((root/'receipt.json').read_text()) != checkpoint):
                raise ValueError('conflicting foundation receipt')
        recovery={'schemaVersion':'delivery.re8ch.com/initial-finalization/v1alpha1','profile':profile,
                  'originalPlanHash':plan['planHash'],'executorRevision':executor_revision,
                  'sourceRevision':revision,'artifactDigest':oci_digest,'operationId':operation['operationId'],
                  'resultDigest':digest(canonical(result)),'originalAcceptedStateDigest':digest(canonical(original_state)),
                  'acceptedStateDigest':digest(canonical(state)),
                  'objects':evidence,'stateUID':live['metadata']['uid'],'stateResourceVersion':live['metadata']['resourceVersion'],
                  'alreadyPersisted':accepted is not None,'mutation':'accepted-state-only',
                  'consumerVerified':False,'runtimeHealthVerified':False}
        if empty:
            recovery['mutation']='remove-two-delivery-annotations-and-finalize-empty-targets'
        recovery['planHash']=digest(canonical(recovery))
        if recovery_hash is None:
            return recovery
        if recovery_hash != recovery['planHash']:
            raise ValueError('finalization requires the exact current recovery plan hash')
        if empty:
            readback(executor,'initial-siren-payment-guard')
            require_unbound_siren_role(executor)
            repair.check(executor,uids,apply=True)
            readback(executor,profile,uids)
        # Preserve all admission and original operation files. Only this release's
        # state envelope can be patched, guarded by the observed UID and version.
        if accepted is None:
            snapshot=root/'finalization-state.json'; atomic_json(snapshot,live)
            patch=root/'finalization-patch.json'
            normalized=root/'finalization-local'
            atomic_json(normalized/'state'/(release+'.json'),state)
            state_patch(snapshot,normalized,release,root/'apply-result.json',patch)
            payload=json.loads(patch.read_text())
            payload.setdefault('metadata',{})['uid']=live['metadata']['uid']
            payload['metadata']['resourceVersion']=live['metadata']['resourceVersion']
            payload['data']['accepted-state.json']=json.dumps(state,sort_keys=True,separators=(',',':'))
            if not empty and not foundation:
                payload['data']['initial-existing-objects.json']=json.dumps(bindings,sort_keys=True)
            atomic_json(patch,payload)
            executor.command(['kubectl','patch','configmap',state_name,'-n',namespace,'--type=merge','--patch-file',str(patch)])
        confirmed=json.loads(executor.command(['kubectl','get','configmap',state_name,'-n',namespace,'-o','json']).stdout)
        if schema:
            tenant_limit.verify_schema_state(confirmed, oci_digest, archived=True)
            readback(executor, profile, uids)
        if (confirmed['metadata']['uid']!=live['metadata']['uid']
                or json.loads(confirmed.get('data',{}).get('accepted-state.json','null'))!=state
                or json.loads(confirmed.get('data',{}).get('last-result.json','null'))!=result
                or json.loads(confirmed.get('data',{}).get('initial-existing-objects.json','{}' if empty or foundation else 'null'))!=bindings):
            raise ValueError('finalization durable readback differs')
        receipt={**recovery,'outcome':'finalized','ownershipReturnRequired':True}
        if foundation:
            atomic_json(root/'receipt.json',checkpoint)
        atomic_json(root/'finalization-receipt.json',receipt)
        if admission.exists():
            admission.replace(archived)
        return receipt


@contextlib.contextmanager
def environment(values):
    before={key:os.environ.get(key) for key in values}
    os.environ.update(values)
    try:yield
    finally:
        for key,value in before.items():
            if value is None:os.environ.pop(key,None)
            else:os.environ[key]=value


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['generate','check','compile','validate','plan','apply','finalize-plan','finalize','activation-recover-plan','activation-recover'])
    parser.add_argument('--profile',choices=PROFILES)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--artifact',type=Path)
    parser.add_argument('--digest')
    parser.add_argument('--revision')
    parser.add_argument('--publisher-run')
    parser.add_argument('--approval-ref')
    parser.add_argument('--ownership-ref')
    parser.add_argument('--plan-hash')
    parser.add_argument('--executor-revision')
    args=parser.parse_args()
    if args.command in {'generate','check'}:generate(args.command=='check')
    elif args.command=='compile':print(json.dumps(compile_profile(args.profile,args.output)))
    elif args.command=='validate':validate_bundle(args.profile,args.artifact/'release.bundle',args.artifact/'bundle-metadata.json')
    else:
        if args.command in {'finalize-plan','finalize'} and not args.executor_revision:
            parser.error('finalization requires the exact reviewed executor revision')
        if args.command in {'apply','finalize'} and not args.plan_hash:parser.error('apply requires --plan-hash')
        if args.artifact:parser.error('native plan/apply accepts only a fixed digest pull, never a local artifact')
        if args.profile not in PROFILES or not re.fullmatch(r'sha256:[0-9a-f]{64}',args.digest or ''):
            parser.error('exact fixed profile and OCI digest required')
        with tempfile.TemporaryDirectory(prefix='re8ch-fixed-initial-') as temporary:
            artifact=Path(temporary)/'artifact'
            artifact.mkdir(mode=0o700)
            subprocess.run(['gitops','artifact','pull',REGISTRY+args.profile+'@'+args.digest,'--output',str(artifact)],check=True)
            if args.command in {'activation-recover-plan','activation-recover'}:
                if args.profile!=ACTIVATION_PROFILE or (args.command=='activation-recover' and not args.plan_hash):
                    parser.error('fixed activation recovery and exact recovery plan hash required')
                executor=Executor();executor.initial_profile=ACTIVATION_PROFILE
                verified_source(args.revision,args.publisher_run)
                plan=prepare(args.profile,args.digest,args.revision,args.publisher_run,args.approval_ref,args.ownership_ref,artifact,executor)
                root=STATE_ROOT/ACTIVATION_PROFILE
                from activation_zero_write_recovery import authorize
                with (STATE_ROOT/'native-owner.lock').open('a+') as lock:
                    fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
                    result=authorize(root,plan,executor,objects(ACTIVATION_PROFILE),args.plan_hash if args.command=='activation-recover' else None)
                print(json.dumps(result,sort_keys=True));return
            if args.command in {'finalize-plan','finalize'}:
                print(json.dumps(finalization(args.profile,args.digest,args.revision,args.publisher_run,args.approval_ref,args.ownership_ref,
                    artifact,args.executor_revision,args.plan_hash if args.command=='finalize' else None),sort_keys=True))
                return
            print(json.dumps(execute(args.profile,args.digest,args.revision,args.publisher_run,args.approval_ref,args.ownership_ref,
                                     artifact,args.plan_hash if args.command=='apply' else None),sort_keys=True))


if __name__=='__main__':main()
