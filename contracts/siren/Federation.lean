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
