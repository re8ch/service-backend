-- Inputs are authenticated and correlated by the customer before this decision.
inductive Status where
  | pending | failed | verified
  deriving DecidableEq

def verdict (failed ready consumer cleanup : Bool) : Status :=
  if failed then .failed
  else if ready && consumer && cleanup then .verified
  else .pending

theorem verifiedIff (f r c k : Bool) :
    verdict f r c k = .verified ↔
      f = false ∧ r = true ∧ c = true ∧ k = true := by
  cases f <;> cases r <;> cases c <;> cases k <;> decide

theorem failureWins (r c k : Bool) : verdict true r c k = .failed := by
  simp [verdict]

def main : IO Unit := do
  for f in [false, true] do
    for r in [false, true] do
      for c in [false, true] do
        for k in [false, true] do
          IO.println (match verdict f r c k with
            | .failed => "failed"
            | .pending => "pending"
            | .verified => "verified")
