import CrossReviewSpec.Spec

open CrossReviewSpec

private def bJson (b : Bool) : String := if b then "true" else "false"

private def ccNat : CountClass → Nat
  | .zero => 0
  | .pos => 2

private def stageLabelStr : StageLabel → String
  | .none => "none"
  | .passed => "passed"
  | .failed => "failed"

private def ciStr : CiStatus → String
  | .clean => "clean"
  | .pending => "pending"
  | .failing => "failing"

private def mergeStr : MergeStatus → String
  | .clean => "clean"
  | .blocked => "blocked"
  | .unknown => "unknown"

private def workerStr : WorkerState → String
  | .idle => "idle"
  | .reviewing => "reviewing"
  | .remediating => "remediating"
  | .unblocking => "unblocking"

private def actionStr : PlannedAction → String
  | .skip => "skip"
  | .healReviewed => "heal_reviewed"
  | .review => "review"
  | .remediate => "remediate"
  | .unblock => "unblock"
  | .escalateProtected => "escalate_protected"

private def dispatchStr : DaemonDispatch → String
  | .inFlightSkip => "in_flight_skip"
  | .idleSkip => "idle_skip"
  | .dispatchReview => "dispatch_review"
  | .dispatchRemediate => "dispatch_remediate"
  | .dispatchUnblock => "dispatch_unblock"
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
    s!"{bJson s.hasAuthorModel},{bJson s.lblReviewed},{bJson s.lblReviewFailed}," ++
    s!"\"{stageLabelStr s.stage2}\",\"{stageLabelStr s.unblock}\"," ++
    s!"{bJson s.touchesProtected},{ccNat s.reviewFindings}," ++
    s!"\"{ciStr s.ci}\",\"{mergeStr s.mergeStatus}\",{bJson s.trustedReviewPosted},\"{workerStr s.worker}\"," ++
    s!"\"{pNoRem}\",\"{pRem}\",\"{pAllowFail}\",\"{dNoRem}\",\"{dRem}\",\"{gate}\"," ++
    s!"{hub},{hubOverride},{pot},\"{sigDisp}\"" ++
  "]"

private def columnsJson : String :=
  "[\"isOpen\",\"isDraft\",\"sameRepoSafeHead\",\"baseMatches\"," ++
  "\"hasAuthorModel\",\"lblReviewed\",\"lblReviewFailed\",\"stage2\",\"unblock\"," ++
  "\"touchesProtected\",\"reviewFindings\",\"ci\",\"mergeStatus\",\"trustedReviewPosted\",\"worker\"," ++
  "\"planNoRem\",\"planRem\",\"planAllowFailed\",\"dispatchNoRem\",\"dispatchRem\",\"gate\"," ++
  "\"hubMerge\",\"hubMergeOverride\",\"potential\",\"sigtermDispatch\"]"

def main (args : List String) : IO Unit := do
  let bools := [false, true]
  let counts := [CountClass.zero, CountClass.pos]
  let stageLabels := [StageLabel.none, StageLabel.passed, StageLabel.failed]
  let cis := [CiStatus.clean, CiStatus.pending, CiStatus.failing]
  let merges := [MergeStatus.clean, MergeStatus.blocked, MergeStatus.unknown]
  let activeWorkers := [WorkerState.reviewing, WorkerState.remediating, WorkerState.unblocking]
  let mut rows : Array String := #[]

  -- Slice 1 (10,368 rows): 100% exhaustive over the entire eligible idle state space.
  for bm in bools do
    for ham in bools do
      for lrev in bools do
        for lrf in bools do
          for s2 in stageLabels do
            for ub in stageLabels do
              for tp in bools do
                for trp in bools do
                  for rf in counts do
                    for ci in cis do
                      for ms in merges do
                        rows := rows.push (renderRow {
                          isOpen := true, isDraft := false, sameRepoSafeHead := true,
                          baseMatches := bm, hasAuthorModel := ham,
                          lblReviewed := lrev, lblReviewFailed := lrf,
                          stage2 := s2, unblock := ub, touchesProtected := tp,
                          reviewFindings := rf, ci := ci, mergeStatus := ms,
                          trustedReviewPosted := trp, worker := .idle
                        })

  -- Slice 2 (7,776 rows): 100% exhaustive over all active worker states & SIGTERM recovery
  -- on eligible target-base Author-model PRs.
  for w in activeWorkers do
    for lrev in bools do
      for lrf in bools do
        for s2 in stageLabels do
          for ub in stageLabels do
            for tp in bools do
              for trp in bools do
                for rf in counts do
                  for ci in cis do
                    for ms in merges do
                      rows := rows.push (renderRow {
                        isOpen := true, isDraft := false, sameRepoSafeHead := true,
                        baseMatches := true, hasAuthorModel := true,
                        lblReviewed := lrev, lblReviewFailed := lrf,
                        stage2 := s2, unblock := ub, touchesProtected := tp,
                        reviewFindings := rf, ci := ci, mergeStatus := ms,
                        trustedReviewPosted := trp, worker := w
                      })

  -- Slice 3 (1,792 rows): All ineligible (isOpen, isDraft, sameRepoSafeHead) guard combinations
  -- across baseMatches, hasAuthorModel, review labels, protected paths, findings, and clean/dirty CI+merge.
  let ineligibleTriples := [
    (false, false, false), (false, false, true), (false, true, false), (false, true, true),
    (true, false, false), (true, true, false), (true, true, true)
  ]
  for (io, idr, srsh) in ineligibleTriples do
    for bm in bools do
      for ham in bools do
        for lrev in bools do
          for lrf in bools do
            for tp in bools do
              for trp in bools do
                for rf in counts do
                  for dirty in bools do
                    rows := rows.push (renderRow {
                      isOpen := io, isDraft := idr, sameRepoSafeHead := srsh,
                      baseMatches := bm, hasAuthorModel := ham,
                      lblReviewed := lrev, lblReviewFailed := lrf,
                      stage2 := if dirty then .failed else .none,
                      unblock := if dirty then .failed else .none,
                      touchesProtected := tp, reviewFindings := rf,
                      ci := if dirty then .failing else .clean,
                      mergeStatus := if dirty then .blocked else .clean,
                      trustedReviewPosted := trp, worker := .idle
                    })

  let payload := "{\"columns\":" ++ columnsJson ++ ",\"rows\":[\n  " ++
    String.intercalate ",\n  " rows.toList ++ "\n]}\n"
  match args with
  | outPath :: _ => IO.FS.writeFile outPath payload
  | [] => IO.print payload
