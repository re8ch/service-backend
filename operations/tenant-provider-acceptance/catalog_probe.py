"""Read-only direct Catalog OAuth probe before aggregate cutover."""
import json
import os
import sys
from cutover import CATALOG, protected_resource, tool_names, call_tool, snapshot
from run import MCP, AcceptanceError, require


def main():
    try:
        token = os.getenv('TENANT_ACCESS_TOKEN', '')
        require(bool(token), 'TENANT_ACCESS_TOKEN is required in the protected environment')
        metadata = protected_resource(CATALOG)
        client = MCP(CATALOG, token, 're8ch')
        names = tool_names(client)
        status = call_tool(client, names, 'tenant_access_status', {})
        require(status.get('authenticated') is True and status.get('tenantAuthorized') is True,
                'Catalog invocation did not verify tenant membership')
        require(status.get('organizationRef') == 're8ch', 'Catalog returned another active organization')
        denied = client.call('tools/call', {'name': 'platform_database_governance_inventory', 'arguments': {}})
        require(isinstance(denied, dict) and denied.get('isError') is True,
                'non-Admin organization unexpectedly invoked Admin database governance')
        print(json.dumps({'resource': metadata['resource'], 'authenticatedInvocation': True,
                          'organizationVerified': True, 'adminInvocationDenied': True,
                          'tools': snapshot(names), 'writeOperations': 0}, sort_keys=True))
        return 0
    except AcceptanceError as error:
        print('FAIL ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
