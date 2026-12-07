import CrossReviewSpec.Spec

open CrossReviewSpec

private def bJson (b : Bool) : String := if b then "true" else "false"

private def ccNat : CountClass → Nat
  | .zero => 0
  | .pos => 2

private def codeqlStr : CodeqlStatus → String
  | .clean => "clean"
  | .pending => "pending"
  | .failing => "failing"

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

private def renderRow (s : PrState) : String :=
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
  "[" ++
    s!"{bJson s.isOpen},{bJson s.isDraft},{bJson s.sameRepoSafeHead},{bJson s.baseMatches}," ++
    s!"{bJson s.hasAuthorModel},{bJson s.lblReviewed},{bJson s.lblReviewFailed},{bJson s.lblStage2Stop}," ++
    s!"{bJson s.touchesProtected},{ccNat s.unresolvedThreads},{ccNat s.unaddressedOffDiff}," ++
    s!"\"{codeqlStr s.codeql}\",{bJson s.trustedReviewPosted},\"{workerStr s.worker}\"," ++
    s!"\"{pNoRem}\",\"{pRem}\",\"{pAllowFail}\",\"{dNoRem}\",\"{dRem}\",\"{gate}\"," ++
    s!"{hub},{hubOverride},{pot},\"{sigDisp}\"" ++
  "]"

private def columnsJson : String :=
  "[\"isOpen\",\"isDraft\",\"sameRepoSafeHead\",\"baseMatches\"," ++
  "\"hasAuthorModel\",\"lblReviewed\",\"lblReviewFailed\",\"lblStage2Stop\"," ++
  "\"touchesProtected\",\"unresolvedThreads\",\"unaddressedOffDiff\"," ++
  "\"codeql\",\"trustedReviewPosted\",\"worker\"," ++
  "\"planNoRem\",\"planRem\",\"planAllowFailed\",\"dispatchNoRem\",\"dispatchRem\",\"gate\"," ++
  "\"hubMerge\",\"hubMergeOverride\",\"potential\",\"sigtermDispatch\"]"

def main (args : List String) : IO Unit := do
  let bools := [false, true]
  let counts := [CountClass.zero, CountClass.pos]
  let codeqls := [CodeqlStatus.clean, CodeqlStatus.pending, CodeqlStatus.failing]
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
                          for cq in codeqls do
                            for w in workers do
                              rows := rows.push (renderRow {
                                isOpen := io, isDraft := idr, sameRepoSafeHead := srsh,
                                baseMatches := bm, hasAuthorModel := ham,
                                lblReviewed := lrev, lblReviewFailed := lrf,
                                lblStage2Stop := ls2, touchesProtected := tp,
                                unresolvedThreads := u, unaddressedOffDiff := o,
                                codeql := cq, trustedReviewPosted := trp, worker := w
                              })
  let payload := "{\"columns\":" ++ columnsJson ++ ",\"rows\":[\n  " ++
    String.intercalate ",\n  " rows.toList ++ "\n]}\n"
  match args with
  | outPath :: _ => IO.FS.writeFile outPath payload
  | [] => IO.print payload
