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
  | .healReviewed => "heal_reviewed"
  | .review => "review"
  | .remediate => "remediate"
  | .escalateProtected => "escalate_protected"

private def dispatchStr : DaemonDispatch → String
  | .inFlightSkip => "in_flight_skip"
  | .idleSkip => "idle_skip"
  | .dispatchReview => "dispatch_review"
  | .dispatchRemediate => "dispatch_remediate"
  | .dispatchEscalateProtected => "dispatch_escalate_protected"

private def gateStr : GateStatus → String
  | .pendingReview => "pending_review"
  | .pendingActive => "pending_active"
  | .failure => "failure"
  | .success => "success"

private def renderVector (s : PrState) : String :=
  let pNoRem := actionStr (planAction s false false)
  let pRem := actionStr (planAction s false true)
  let pAllowFail := actionStr (planAction s true true)
  let dNoRem := dispatchStr (daemonDispatch s false)
  let dRem := dispatchStr (daemonDispatch s true)
  let gate := gateStr (desiredGateStatus s)
  let hub := bJson (hubMergeAllowed s false)
  let hubOverride := bJson (hubMergeAllowed s true)
  let pot := toString (potential s true)
  let afterSig := step s .sigtermInterrupt
  let sigDisp := dispatchStr (daemonDispatch afterSig true)
  "{" ++
    s!"\"isOpen\":{bJson s.isOpen}," ++
    s!"\"isDraft\":{bJson s.isDraft}," ++
    s!"\"sameRepoSafeHead\":{bJson s.sameRepoSafeHead}," ++
    s!"\"baseMatches\":{bJson s.baseMatches}," ++
    s!"\"hasAuthorModel\":{bJson s.hasAuthorModel}," ++
    s!"\"lblReviewed\":{bJson s.lblReviewed}," ++
    s!"\"lblReviewFailed\":{bJson s.lblReviewFailed}," ++
    s!"\"lblStage2Stop\":{bJson s.lblStage2Stop}," ++
    s!"\"touchesProtected\":{bJson s.touchesProtected}," ++
    s!"\"unresolvedThreads\":{ccNat s.unresolvedThreads}," ++
    s!"\"unaddressedOffDiff\":{ccNat s.unaddressedOffDiff}," ++
    s!"\"trustedReviewPosted\":{bJson s.trustedReviewPosted}," ++
    s!"\"worker\":\"{workerStr s.worker}\"," ++
    s!"\"planNoRem\":\x22{pNoRem}\x22," ++
    s!"\"planRem\":\x22{pRem}\x22," ++
    s!"\"planAllowFailed\":\x22{pAllowFail}\x22," ++
    s!"\"dispatchNoRem\":\x22{dNoRem}\x22," ++
    s!"\"dispatchRem\":\x22{dRem}\x22," ++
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
  for io in bools do
    for idr in bools do
      for srsh in bools do
        for bm in bools do
          for ham in bools do
            for lrev in bools do
              for lrf in bools do
                for ls2 in bools do
                  for tp in bools do
                    for trp in bools do
                      for u in counts do
                        for o in counts do
                          for w in workers do
                            rows := rows.push (renderVector {
                              isOpen := io, isDraft := idr, sameRepoSafeHead := srsh,
                              baseMatches := bm, hasAuthorModel := ham,
                              lblReviewed := lrev, lblReviewFailed := lrf,
                              lblStage2Stop := ls2, touchesProtected := tp,
                              unresolvedThreads := u, unaddressedOffDiff := o,
                              trustedReviewPosted := trp, worker := w
                            })
  let payload := "[\n  " ++ String.intercalate ",\n  " rows.toList ++ "\n]\n"
  match args with
  | outPath :: _ => IO.FS.writeFile outPath payload
  | [] => IO.print payload
