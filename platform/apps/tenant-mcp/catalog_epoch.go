package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"sort"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

// Describe the actual tools returned by this runtime, including the static
// platform lane. This is a descriptor digest, never a claim of client refresh.
func catalogEpochMiddleware(next mcp.MethodHandler) mcp.MethodHandler {
	return func(ctx context.Context, method string, request mcp.Request) (mcp.Result, error) {
		result, err := next(ctx, method, request)
		listed, ok := result.(*mcp.ListToolsResult)
		if err != nil || method != "tools/list" || !ok {
			return result, err
		}
		copyResult := *listed
		copyResult.Tools = make([]*mcp.Tool, 0, len(listed.Tools))
		var descriptors []string
		for _, tool := range listed.Tools {
			if provenance, ok := tool.Meta["re8ch.com/catalog"].(map[string]any); ok {
				if tenant, scoped := provenance["tenantRef"].(string); scoped {
					caller, verified := ctx.Value(identityKey{}).(identity)
					if !verified || caller.Tenant != tenant {
						continue
					}
				}
			}
			copyTool := *tool
			copyTool.Meta = mcp.Meta{}
			for key, value := range tool.Meta {
				copyTool.Meta[key] = value
			}
			raw, _ := json.Marshal(tool.InputSchema)
			digest := sha256.Sum256(raw)
			copyTool.Meta["re8ch.com/input-schema-sha256"] = hex.EncodeToString(digest[:])
			raw, _ = json.Marshal(&copyTool)
			descriptors = append(descriptors, string(raw))
			copyResult.Tools = append(copyResult.Tools, &copyTool)
		}
		sort.Strings(descriptors)
		raw, _ := json.Marshal(descriptors)
		digest := sha256.Sum256(raw)
		copyResult.Meta = mcp.Meta{}
		for key, value := range listed.Meta {
			copyResult.Meta[key] = value
		}
		copyResult.Meta["re8ch.com/catalog"] = map[string]any{
			"descriptorEpoch": "sha256:" + hex.EncodeToString(digest[:]),
			"scope":           "returned-page", "complete": listed.NextCursor == "",
			"consumerAcknowledged": false,
			"refresh":              "refresh tools/list after tools/list_changed; reconnect if the client retains a tool snapshot",
		}
		return &copyResult, nil
	}
}
