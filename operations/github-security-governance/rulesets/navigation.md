# Default branch navigation canary

[Issue 5435](https://github.com/re8ch/service-backend/issues/5435) tracks the Re8ch organization trial. Review the pinned source and verify the workflow exists on the default branch before applying the declaration. It targets only re8ch/service-backend. Existing approvals and unrelated rules are unchanged.

Start in evaluate mode. Compare the returned organization, repository ID, workflow, default branch, empty bypass list and enforcement. Retain the returned ruleset ID in the Issue. Check Rule Insights for a normal change, deletion, rejected nested instructions, manual merge, direct write, Dependabot, release App and emergency recovery. Follow POLICY.md before activation. No organization or repository outside the explicit target inherits this trial.

For rollback, read the recorded organization ruleset and verify its ID, name, scope and current revision against the receipt. If the configuration has drifted, stop and reconcile. Set only this rule to disabled with the same conditions and rules, then verify disabled state and recheck the prior branch protections. Keep the existing automatic merge policy active.

Pipe a fresh authenticated GET of the organization ruleset into
`python3 operations/github-security-governance/rulesets/navigation_readback.py`.
It prints the verified trial ID or fails on owner, target, bypass or rule drift.
Never treat a successful POST as evidence of the effective policy.
