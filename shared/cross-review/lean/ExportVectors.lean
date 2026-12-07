import CrossReviewSpec.Spec

open CrossReviewSpec

private def bInt (b : Bool) : String := if b then "1" else "0"

private def ccNat : CountClass → Nat
  | .zero => 0
  | .pos => 2

private def codeqlIdx : CodeqlStatus → Nat
  | .clean => 0
  | .pending => 1
  | .failing => 2

private def workerIdx : WorkerState → Nat
  | .idle => 0
  | .reviewing => 1
  | .remediating => 2

private def actionIdx : PlannedAction → Nat
  | .skip => 0
  | .healReviewed => 1
  | .review => 2
  | .remediate => 3
  | .escalateProtected => 4

private def dispatchIdx : DaemonDispatch → Nat
  | .inFlightSkip => 0
  | .idleSkip => 1
  | .dispatchReview => 2
  | .dispatchRemediate => 3
  | .dispatchEscalateProtected => 4

private def gateIdx : GateStatus → Nat
  | .pendingReview => 0
  | .pendingActive => 1
  | .failure => 2
  | .success => 3

private def renderRow (s : PrState) : String :=
  let pNoRem := actionIdx (planAction s false false)
  let pRem := actionIdx (planAction s false true)
  let pAllowFail := actionIdx (planAction s true true)
  let dNoRem := dispatchIdx (daemonDispatch s false)
  let dRem := dispatchIdx (daemonDispatch s true)
  let gate := gateIdx (desiredGateStatus s)
  let hub := bInt (hubMergeAllowed s false)
  let hubOverride := bInt (hubMergeAllowed s true)
  let pot := toString (potential s true)
  let afterSig := step s .sigtermInterrupt
  let sigDisp := dispatchIdx (daemonDispatch afterSig true)
  "[" ++
    s!"{bInt s.isOpen},{bInt s.isDraft},{bInt s.sameRepoSafeHead},{bInt s.baseMatches}," ++
    s!"{bInt s.hasAuthorModel},{bInt s.lblReviewed},{bInt s.lblReviewFailed},{bInt s.lblStage2Stop}," ++
    s!"{bInt s.touchesProtected},{bInt s.findingsTouchProtected},{ccNat s.unresolvedThreads},{ccNat s.unaddressedOffDiff}," ++
    s!"{codeqlIdx s.codeql},{bInt s.trustedReviewPosted},{workerIdx s.worker}," ++
    s!"{pNoRem},{pRem},{pAllowFail},{dNoRem},{dRem},{gate}," ++
    s!"{hub},{hubOverride},{pot},{sigDisp}" ++
  "]"

private def enumsJson : String :=
  "{\"codeql\":[\"clean\",\"pending\",\"failing\"]," ++
  "\"worker\":[\"idle\",\"reviewing\",\"remediating\"]," ++
  "\"planNoRem\":[\"skip\",\"heal_reviewed\",\"review\",\"remediate\",\"escalate_protected\"]," ++
  "\"planRem\":[\"skip\",\"heal_reviewed\",\"review\",\"remediate\",\"escalate_protected\"]," ++
  "\"planAllowFailed\":[\"skip\",\"heal_reviewed\",\"review\",\"remediate\",\"escalate_protected\"]," ++
  "\"dispatchNoRem\":[\"in_flight_skip\",\"idle_skip\",\"dispatch_review\",\"dispatch_remediate\",\"dispatch_escalate_protected\"]," ++
  "\"dispatchRem\":[\"in_flight_skip\",\"idle_skip\",\"dispatch_review\",\"dispatch_remediate\",\"dispatch_escalate_protected\"]," ++
  "\"gate\":[\"pending_review\",\"pending_active\",\"failure\",\"success\"]," ++
  "\"sigtermDispatch\":[\"in_flight_skip\",\"idle_skip\",\"dispatch_review\",\"dispatch_remediate\",\"dispatch_escalate_protected\"]}"

private def columnsJson : String :=
  "[\"isOpen\",\"isDraft\",\"sameRepoSafeHead\",\"baseMatches\"," ++
  "\"hasAuthorModel\",\"lblReviewed\",\"lblReviewFailed\",\"lblStage2Stop\"," ++
  "\"touchesProtected\",\"findingsTouchProtected\",\"unresolvedThreads\",\"unaddressedOffDiff\"," ++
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
                    for ftp in bools do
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
                                  findingsTouchProtected := ftp,
                                  unresolvedThreads := u, unaddressedOffDiff := o,
                                  codeql := cq, trustedReviewPosted := trp, worker := w
                                })
  let payload := "{\"enums\":" ++ enumsJson ++ ",\"columns\":" ++ columnsJson ++ ",\"rows\":[\n  " ++
    String.intercalate ",\n  " rows.toList ++ "\n]}\n"
  match args with
  | outPath :: _ => IO.FS.writeFile outPath payload
  | [] => IO.print payload
