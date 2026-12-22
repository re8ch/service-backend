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

structure Target where
  provider : String
  account : String
  resource : String
  deriving DecidableEq

inductive Operation where
  | observe | attach | delete
  deriving DecidableEq

structure Grant where
  principal : Binding
  target : Target
  operations : List Operation
  epoch : Nat
  revoked : Bool

-- The connector supplies the current epoch and grant independently of the request.
def permits (g : Grant) (current : Nat) (actor : Binding) (viewer : Bool)
    (receipt previous : Option Binding) (target : Target) (op : Operation) : Bool :=
  decide (align actor viewer receipt previous = some actor ∧
    actor = g.principal ∧ target = g.target ∧
    target.provider ≠ "" ∧ target.account ≠ "" ∧ target.resource ≠ "" ∧
    g.revoked = false ∧ current = g.epoch ∧ op ∈ g.operations ∧ op ≠ .delete)

theorem exactScope (g : Grant) (n : Nat) (a : Binding) (v : Bool)
    (r p : Option Binding) (t : Target) (op : Operation)
    (h : permits g n a v r p t op = true) :
    a = g.principal ∧ r = some a ∧ (p = none ∨ p = some a) ∧
    t = g.target ∧ n = g.epoch ∧ op ∈ g.operations ∧ op ≠ .delete := by
  unfold permits at h
  have hs := of_decide_eq_true h
  have hb := sound _ _ _ _ _ hs.1
  grind

theorem revoked (g : Grant) (n : Nat) (a : Binding) (v : Bool)
    (r p : Option Binding) (t : Target) (op : Operation) :
    permits {g with revoked := true} n a v r p t op = false := by
  simp [permits]

private def actor : Binding := ⟨"issuer", "subject", 2, 7⟩
private def bucket : Target := ⟨"provider", "account", "bucket"⟩
private def grant : Grant := ⟨actor, bucket, [.observe, .delete], 4, false⟩
private def probe := permits grant 4 actor true (some actor) none

example : probe bucket .observe = true := by decide
example : probe bucket .attach = false := by decide
example : probe bucket .delete = false := by decide
example : probe {bucket with account := "other"} .observe = false := by decide
example : permits grant 5 actor true (some actor) none bucket .observe = false := by decide
example : permits grant 4 actor true (some actor) (some {actor with org := 3})
    bucket .observe = false := by decide

end Delegation
