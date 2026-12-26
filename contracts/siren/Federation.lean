-- Run with lean +leanprover/lean4:v4.28.0 --run contracts/siren/Federation.lean
structure Binding where
  issuer : String
  subject : String
  org : Nat
  user : Nat
  deriving DecidableEq, Repr

-- Only the trusted connector can supply a verified issuer/subject and native user.
-- Neither email, login, nor historical authLabels constitutes a receipt.
def align (expected : Binding) (viewer : Bool) (receipt previous : Option Binding) :
    Option Binding :=
  if expected.issuer ≠ "" ∧ expected.subject ≠ "" ∧ expected.org > 1 ∧
     expected.user > 0 ∧ viewer = true ∧ receipt = some expected ∧
     (previous = none ∨ previous = some expected)
  then some expected else none

theorem sound (b x : Binding) (v : Bool) (r p : Option Binding)
    (h : align b v r p = some x) :
    x = b ∧ r = some x ∧ v = true ∧ x.org > 1 ∧ x.user > 0 ∧
    (p = none ∨ p = some x) := by
  unfold align at h
  split at h
  · cases h
    grind
  · contradiction

theorem noTransfer (b old x : Binding) (v : Bool) (r : Option Binding)
    (h : align b v r (some old) = some x) : x = old := by
  have hs := sound _ _ _ _ _ h
  grind

theorem idempotent (b x : Binding) (v : Bool) (r p : Option Binding)
    (h : align b v r p = some x) : align b v r (some x) = some x := by
  unfold align at *
  split at h
  · cases h
    simp_all
  · contradiction

theorem complete (b : Binding) (hi : b.issuer ≠ "") (hs : b.subject ≠ "")
    (ho : b.org > 1) (hu : b.user > 0) :
    align b true (some b) none = some b := by
  simp [align, hi, hs, ho, hu]

theorem noReceipt (b : Binding) (v : Bool) (p : Option Binding) :
    align b v none p = none := by simp [align]

def main : IO Unit := do
  let b : Binding := ⟨"issuer", "subject", 2, 7⟩
  let cases := [none, some b, some {b with issuer := "other"},
    some {b with subject := "other"}, some {b with org := 3}, some {b with user := 8}]
  for v in [false, true] do
    for r in cases do
      for p in cases do
        IO.println (align b v r p).isSome

namespace Delegation

structure Scope where
  principal : Binding
  tenant : String
  provider : String
  account : String
  resource : String
  deriving DecidableEq

inductive Operation where
  | getObject | putObject | deleteObject
  deriving DecidableEq

structure Grant where
  scope : Scope
  epoch : Nat
  operations : List Operation
  active : Bool
  member : Bool

structure Request where
  scope : Scope
  epoch : Nat
  op : Operation
  receipt : Option Binding

-- History is keyed by attachment, survives revocation and comes from the authority.
def permits (g : Grant) (prior : Option Scope) (q : Request) : Bool :=
  decide (g.active = true ∧ g.epoch > 0 ∧ q.epoch = g.epoch ∧
    q.scope = g.scope ∧ (prior = none ∨ prior = some g.scope) ∧
    g.scope.tenant ≠ "" ∧ g.scope.provider = "aws" ∧
    g.scope.account ≠ "" ∧ g.scope.resource ≠ "" ∧
    align g.scope.principal g.member q.receipt (prior.map Scope.principal) =
      some g.scope.principal ∧
    g.operations = [.getObject] ∧ q.op = .getObject)

theorem exactScope (g : Grant) (p : Option Scope) (q : Request)
    (h : permits g p q = true) :
    q.scope = g.scope ∧ q.receipt = some g.scope.principal ∧
    q.epoch = g.epoch ∧ g.active = true ∧ g.member = true ∧ g.operations = [.getObject] ∧
    q.op = .getObject := by
  simp only [permits, decide_eq_true_eq] at h
  obtain ⟨ha, _, he, hs, _, _, _, _, _, hb, hops, hop⟩ := h
  exact ⟨hs, (sound _ _ _ _ _ hb).2.1, he, ha, (sound _ _ _ _ _ hb).2.2.1, hops, hop⟩

theorem noReassignment (g : Grant) (old : Scope) (q : Request)
    (h : permits g (some old) q = true) : q.scope = old := by
  simp only [permits, decide_eq_true_eq] at h
  obtain ⟨_, _, _, hs, hp, _⟩ := h
  exact hs.trans (Option.some.inj (hp.resolve_left (by simp))).symm

def revoke (g : Grant) : Grant := { g with active := false, epoch := g.epoch + 1 }

theorem revoked (g : Grant) (p : Option Scope) (q : Request) :
    permits (revoke g) p q = false := by simp [permits, revoke]

theorem staleAfterRenewal (g : Grant) (p : Option Scope) (q : Request)
    (old : q.epoch = g.epoch) :
    permits { revoke g with active := true } p q = false := by
  simp [permits, revoke, old]

-- Independent provider and transport observations cannot grant access.
def eligible (g : Grant) (p : Option Scope) (q : Request)
    (providerAllows reachable : Bool) : Bool :=
  permits g p q && providerAllows && reachable

theorem barriers (g : Grant) (p : Option Scope) (q : Request) (a r : Bool)
    (h : eligible g p q a r = true) :
    permits g p q = true ∧ a = true ∧ r = true := by
  simpa [eligible, and_assoc] using h

private def target : Scope :=
  ⟨⟨"issuer", "reader", 2, 7⟩, "demo", "aws", "123456789012", "arn:aws:s3:::demo/pilot/fixture"⟩
private def grant : Grant := ⟨target, 1, [.getObject], true, true⟩
private def read : Request := ⟨target, 1, .getObject, some target.principal⟩
private def bound := some target

#guard eligible grant bound read true true
#guard !eligible grant bound read false true
#guard !eligible grant bound read true false
#guard !eligible (revoke grant) bound read true true
#guard !permits { revoke grant with active := true } bound read
#guard permits { revoke grant with active := true } bound { read with epoch := 2 }
#guard !permits { grant with member := false } bound read
#guard !permits grant bound { read with receipt := none }
#guard !permits grant bound { read with receipt := some { target.principal with subject := "other" } }
#guard !permits grant bound { read with op := .putObject }
#guard !permits { grant with operations := [.getObject, .deleteObject] } bound read
#guard !permits grant (some { target with account := "999999999999" }) read
#guard [ { target with tenant := "other" }, { target with provider := "other" },
         { target with account := "999999999999" }, { target with resource := "other" },
         { target with principal := { target.principal with org := 3 } } ].all
  (fun s => !permits grant bound { read with scope := s })

end Delegation
