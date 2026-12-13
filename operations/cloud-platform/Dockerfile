FROM --platform=$BUILDPLATFORM docker.io/library/golang:1.26.10-alpine AS network-planner
ARG TARGETOS TARGETARCH
WORKDIR /src
COPY operations/cloud-platform/network-planner/ ./
RUN go test ./... && CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH go build -trimpath -o /network-planner .

FROM python:3.12-alpine
ARG TARGETARCH
LABEL org.opencontainers.image.source="https://github.com/re8ch/service-backend"
RUN addgroup -S re8ch && adduser -S -G re8ch -u 65532 re8ch && apk add --no-cache kubectl openssh-client tini
WORKDIR /app
RUN pip install --no-cache-dir PyYAML==6.0.2 jsonschema==4.23.0 schemathesis==4.29.1
COPY operations/cloud-platform/requirements-observability.txt /tmp/requirements-observability.txt
RUN pip install --no-cache-dir -r /tmp/requirements-observability.txt
COPY operations/cloud-platform/re8ch_observability.py ./
COPY operations/cloud-platform/runtime.py operations/cloud-platform/server.py operations/cloud-platform/plugin_capabilities.py operations/cloud-platform/plugin_http_conformance.py operations/cloud-platform/plugin_http_transport.py operations/cloud-platform/anatomy-operation-authority.json operations/cloud-platform/storage-read-projection.json operations/cloud-platform/mihomos_capabilities.py operations/cloud-platform/mihomo-controller-openapi.json operations/cloud-platform/plugin-operation-tools.json ./
COPY operations/ssh-broker/runtime.py ./ssh_broker_runtime.py
COPY operations/ssh-broker/server.py ./ssh_broker_server.py
COPY operations/cloud-platform/anatomy_diff_operation.py ./
COPY operations/cloud-platform/cilium_cidr_operation.py ./
COPY operations/cloud-platform/network_native_mutations.py operations/cloud-platform/network_product_capability.py ./
COPY operations/delivery/network_product.py operations/delivery/prepare_network_product.py ./
COPY operations/cloud-platform/network_customer_release.py ./
RUN python /app/network_customer_release.py
RUN python /app/prepare_network_product.py --destination /opt/pillars-network --arch "${TARGETARCH:-amd64}"
ENV NETWORK_PRODUCT_NATIVE_ONLY=true PILLARS_BUNDLE_CACHE_DIR=/opt/pillars-network/bundle-cache
COPY operations/cloud-platform/stalwart_admin.py operations/cloud-platform/stalwart_bootstrap.py operations/cloud-platform/stalwart_authority.py ./
COPY operations/cloud-platform/cluster_bindings.py operations/cloud-platform/github_authority.py ./
COPY operations/cloud-platform/transaction_journal_proxy.py operations/cloud-platform/transaction_observer.py operations/cloud-platform/transaction_live_observation.py operations/cloud-platform/transaction_consumer_runtime.py operations/cloud-platform/transaction_noop_readback.py ./
COPY operations/cloud-platform/cluster_execution_proxy.py ./
COPY operations/releases/http_stream.py operations/releases/network_ownership.py operations/releases/network-legacy-ownership.json ./
COPY operations/cloud-platform/network-planner/operations.json ./network-planner/operations.json
COPY --from=network-planner /network-planner ./network-planner/network-planner
COPY operations/plugin-capabilities/openapi/apis_anatomy.re8ch.com_v1alpha1.json ./anatomy-native-openapi.json
COPY operations/plugin-capabilities/openapi/apis_cilium.io_v2.json ./cilium-native-openapi.json
COPY operations/plugin-capabilities/openapi/apis_networking.advfab.org_v1alpha1.json operations/plugin-capabilities/openapi/apis_networking.advfab.org_v1alpha2.json operations/plugin-capabilities/openapi/apis_networking.re8ch.com_v1alpha1.json operations/plugin-capabilities/openapi/apis_networking.re8ch.com_v1alpha2.json ./
COPY operations/workspace-controller/workspace.py ./workspace.py
COPY inventory/ /etc/re8ch-platform/inventory/
COPY catalogs/ /srv/service-backend/catalogs/
COPY workspace/ /srv/service-backend/workspace/
COPY indexes/projects.json /srv/service-backend/indexes/projects.json
COPY schemas/ /srv/service-backend/schemas/
COPY operations/gitops-intent/ /srv/service-backend/operations/gitops-intent/
COPY operations/releases/unified_bundle.py operations/releases/dependency_closure.py operations/releases/transaction_consumer.py /srv/service-backend/operations/releases/
COPY operations/releases/transaction-closures/ /srv/service-backend/operations/releases/transaction-closures/
COPY operations/releases/transaction-observations/ /srv/service-backend/operations/releases/transaction-observations/
COPY contracts/releases/main-domain/ /srv/service-backend/contracts/releases/main-domain/
COPY contracts/releases/api-conformance-runner-projection.yaml /srv/service-backend/contracts/releases/api-conformance-runner-projection.yaml
USER 65532:65532
EXPOSE 19443
ENTRYPOINT ["/sbin/tini", "--", "python", "/app/server.py"]

COPY operations/cloud-platform/native_gitops_auth.py /app/native_gitops_auth.py
