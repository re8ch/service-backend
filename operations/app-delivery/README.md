# Verified draft delivery

The protected default branch checks signed product commits against the exact workflow blob, job receipt and current claim. Only peer-reviewed commits from a successful run are eligible. Product code and artifacts are never executed here. The only product write is a draft pull request. No approval, merge or deployment is performed.

The repository secret CENTRAL_DRAFT_TARGETS holds one to three entries in a JSON array. Each entry supplies repo (short name in the organization), id (numeric repository ID) and pin (the 40-character Git blob ID of the reviewed owner-dispatch workflow). Update the pin only after reviewing all transitive references. Keep the inventory private. Remove the secret to deactivate publishing.

Each target uses separate short-lived installation tokens scoped to one repository. The Delivery token can read Actions and contents and write pull requests. The Collaboration token reads issues. The broker revokes each token at the end of the scan. Inspect the source product workflow privately on failure. Check the claim, handoff, current branch, run attempt, latest issue and competing PRs before taking further action. A stale receipt cannot authorize another model turn.
