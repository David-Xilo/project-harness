import CrossReviewSpec.Spec

open CrossReviewSpec

private def bJson (b : Bool) : String := if b then "true" else "false"

private def ccNat : CountClass → Nat
  | .zero => 0
  | .pos => 2

private def workerStr : WorkerState → String
  | .idle => "idle"
  | .reviewing => "reviewing"
  | .remediating => "remediating"

private def actionStr : PlannedAction → String
  | .skip => "skip"
  | .review => "review"
  | .fastFinish true => "fast_finish_resolve"
  | .fastFinish false => "fast_finish_clean"
  | .remediate => "remediate"

private def dispatchStr : DaemonDispatch → String
  | .inFlightSkip => "in_flight_skip"
  | .idleSkip => "idle_skip"
  | .dispatchReview => "dispatch_review"
  | .dispatchFastFinish true => "dispatch_fast_resolve"
  | .dispatchFastFinish false => "dispatch_fast_clean"
  | .dispatchRemediate => "dispatch_remediate"

private def gateStr : GateStatus → String
  | .pendingReview => "pending_review"
  | .pendingActive => "pending_active"
  | .failure => "failure"
  | .success => "success"

private def renderVector (s : PrState) : String :=
  let pFalse := actionStr (planAction s false)
  let pTrue := actionStr (planAction s true)
  let disp := dispatchStr (daemonDispatch s)
  let gate := gateStr (desiredGateStatus s)
  let hub := bJson (hubMergeAllowed s false)
  let hubOverride := bJson (hubMergeAllowed s true)
  let pot := toString (potential s)
  let afterSig := step s .sigtermInterrupt
  let sigDisp := dispatchStr (daemonDispatch afterSig)
  "{" ++
    s!"\"isOpen\":{bJson s.isOpen}," ++
    s!"\"isDraft\":{bJson s.isDraft}," ++
    s!"\"sameRepoOwner\":{bJson s.sameRepoOwner}," ++
    s!"\"baseMatches\":{bJson s.baseMatches}," ++
    s!"\"notProtectedHead\":{bJson s.notProtectedHead}," ++
    s!"\"hasAuthorModel\":{bJson s.hasAuthorModel}," ++
    s!"\"remediateEnabled\":{bJson s.remediateEnabled}," ++
    s!"\"lblReviewed\":{bJson s.lblReviewed}," ++
    s!"\"lblReviewFailed\":{bJson s.lblReviewFailed}," ++
    s!"\"lblRemediated\":{bJson s.lblRemediated}," ++
    s!"\"lblRemediationFailed\":{bJson s.lblRemediationFailed}," ++
    s!"\"unanswered\":{ccNat s.unanswered}," ++
    s!"\"answeredUnresolved\":{ccNat s.answeredUnresolved}," ++
    s!"\"unaddressedOffDiff\":{ccNat s.unaddressedOffDiff}," ++
    s!"\"trustedReviewPosted\":{bJson s.trustedReviewPosted}," ++
    s!"\"worker\":\"{workerStr s.worker}\"," ++
    s!"\"plan\":\x22{pFalse}\x22," ++
    s!"\"planAllowFailed\":\x22{pTrue}\x22," ++
    s!"\"dispatch\":\x22{disp}\x22," ++
    s!"\"gate\":\x22{gate}\x22," ++
    s!"\"hubMerge\":{hub}," ++
    s!"\"hubMergeOverride\":{hubOverride}," ++
    s!"\"potential\":{pot}," ++
    s!"\"sigtermDispatch\":\x22{sigDisp}\x22" ++
  "}"

def main (args : List String) : IO Unit := do
  let bools := [false, true]
  let counts := [CountClass.zero, CountClass.pos]
  let workers := [WorkerState.idle, WorkerState.reviewing, WorkerState.remediating]
  let mut rows : Array String := #[]
  -- 1. Exhaustive sweep over all cross-review lifecycle combinations on valid open PRs (2^7 * 2^3 * 3 = 3,072 states)
  for ham in bools do
    for re in bools do
      for lrev in bools do
        for lrf in bools do
          for lrem in bools do
            for lremf in bools do
              for trp in bools do
                for u in counts do
                  for a in counts do
                    for o in counts do
                      for w in workers do
                        rows := rows.push (renderVector {
                          isOpen := true, isDraft := false, sameRepoOwner := true,
                          baseMatches := true, notProtectedHead := true,
                          hasAuthorModel := ham, remediateEnabled := re,
                          lblReviewed := lrev, lblReviewFailed := lrf,
                          lblRemediated := lrem, lblRemediationFailed := lremf,
                          unanswered := u, answeredUnresolved := a, unaddressedOffDiff := o,
                          trustedReviewPosted := trp, worker := w
                        })
  -- 2. Boundary guard sweep over closed, draft, fork/stranger, wrong-base, and protected-head PRs
  for io in bools do
    for idr in bools do
      for sro in bools do
        for bm in bools do
          for nph in bools do
            if !(io && !idr && sro && bm && nph) then
              for lrev in bools do
                for u in counts do
                  rows := rows.push (renderVector {
                    isOpen := io, isDraft := idr, sameRepoOwner := sro,
                    baseMatches := bm, notProtectedHead := nph,
                    hasAuthorModel := true, remediateEnabled := true,
                    lblReviewed := lrev, lblReviewFailed := false,
                    lblRemediated := false, lblRemediationFailed := false,
                    unanswered := u, answeredUnresolved := .zero, unaddressedOffDiff := .zero,
                    trustedReviewPosted := false, worker := .idle
                  })
  let payload := "[\n  " ++ String.intercalate ",\n  " rows.toList ++ "\n]\n"
  match args with
  | outPath :: _ => IO.FS.writeFile outPath payload
  | [] => IO.print payload
