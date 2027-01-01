FROM alpine:3.22

# One tool per layer: Harbor uploads run per layer, so these transfer in parallel.
RUN apk add --no-cache python3 py3-pip openssh-client ca-certificates curl
RUN apk add --no-cache kubectl
RUN apk add --no-cache helm
RUN apk add --no-cache cosign
RUN apk add --no-cache github-cli
COPY operations/cloud-platform/requirements-observability.txt /tmp/requirements-observability.txt
RUN pip3 install --no-cache-dir --target=/app/python -r /tmp/requirements-observability.txt
ENV PYTHONPATH=/app/python
COPY operations/cloud-platform/re8ch_observability.py /app/re8ch_observability.py
COPY clusters/re8ch/components/ai-operations/ai_operations_mcp.py /app/ai_operations_mcp.py
COPY clusters/re8ch/components/ai-operations/grafana_exploration.py /app/grafana_exploration.py
COPY clusters/re8ch/components/ai-operations/grafana_capabilities.json /app/grafana_capabilities.json
COPY clusters/re8ch/components/ai-operations/harbor_integration.py /app/harbor_integration.py
COPY clusters/re8ch/components/ai-operations/harbor_supply_chain.py /app/harbor_supply_chain.py
COPY clusters/re8ch/components/ai-operations/tenant_infrastructure.py /app/tenant_infrastructure.py
COPY clusters/re8ch/components/ai-operations/tenant_control_controller.py /app/tenant_control_controller.py
COPY clusters/re8ch/components/ai-operations/invocation_token_issuer.py /app/invocation_token_issuer.py
COPY clusters/re8ch/components/ai-operations/eighti_invocation.py /app/eighti_invocation.py
COPY clusters/re8ch/components/ai-operations/tenant_provider_reconciler.py /app/tenant_provider_reconciler.py
COPY clusters/re8ch/components/ai-operations/alignment_mcp.py /app/alignment_mcp.py
COPY clusters/re8ch/components/ai-operations/agent_federation_controller.py /app/agent_federation_controller.py
COPY clusters/re8ch/components/ai-operations/agent_product_worker.py /app/agent_product_worker.py
COPY clusters/re8ch/components/ai-operations/agent_product_scope.json /app/agent_product_scope.json
COPY clusters/re8ch/components/ai-operations/agent_town_supervisor.py /app/agent_town_supervisor.py
COPY clusters/re8ch/components/ai-operations/tenant_claims.py /app/tenant_claims.py
COPY operations/tenant-broker/contracts.py /app/tenant_claim_contracts.py
COPY operations/registry-promotion-broker/registry_promotion_runtime.py /app/registry-promotion-broker/registry_promotion_runtime.py
COPY operations/registry-promotion-broker/server.py /app/registry-promotion-broker/server.py
COPY operations/registry-promotion-broker/provider.py /app/registry-promotion-broker/provider.py
COPY operations/releases/registry_promotion_client.py /app/registry_promotion_client.py
RUN addgroup -S re8ch && adduser -S -G re8ch -h /var/lib/re8ch-ai-operations re8ch \
    && mkdir -p /etc/re8ch-ai-operations/kubeconfigs /var/lib/re8ch-ai-operations \
    && chown -R re8ch:re8ch /var/lib/re8ch-ai-operations
USER re8ch
EXPOSE 19443
ENTRYPOINT ["python3", "/app/ai_operations_mcp.py"]

COPY operations/cloud-platform/native_gitops_auth.py /app/native_gitops_auth.py
