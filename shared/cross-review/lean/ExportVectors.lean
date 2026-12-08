import CrossReviewSpec.Spec

open CrossReviewSpec

private def bInt (b : Bool) : String := if b then "1" else "0"

private def ccNat : CountClass → Nat
  | .zero => 0
  | .pos => 2

private def stageLabelIdx : StageLabel → Nat
  | .none => 0
  | .passed => 1
  | .failed => 2

private def ciIdx : CiStatus → Nat
  | .clean => 0
  | .pending => 1
  | .failing => 2

private def mergeIdx : MergeStatus → Nat
  | .clean => 0
  | .blocked => 1
  | .unknown => 2

private def workerIdx : WorkerState → Nat
  | .idle => 0
  | .reviewing => 1
  | .remediating => 2
  | .unblocking => 3

private def actionIdx : PlannedAction → Nat
  | .skip => 0
  | .healReviewed => 1
  | .review => 2
  | .remediate => 3
  | .unblock => 4
  | .escalateProtected => 5

private def dispatchIdx : DaemonDispatch → Nat
  | .inFlightSkip => 0
  | .idleSkip => 1
  | .dispatchReview => 2
  | .dispatchRemediate => 3
  | .dispatchUnblock => 4
  | .dispatchEscalateProtected => 5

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
  let pot := potential s true
  let afterSig := step s .sigtermInterrupt
  let sigDisp := dispatchIdx (daemonDispatch afterSig true)
  "[" ++
    s!"{bInt s.isOpen},{bInt s.isDraft},{bInt s.sameRepoSafeHead},{bInt s.baseMatches}," ++
    s!"{bInt s.hasAuthorModel},{bInt s.lblReviewed},{bInt s.lblReviewFailed}," ++
    s!"{stageLabelIdx s.stage2},{stageLabelIdx s.unblock}," ++
    s!"{bInt s.touchesProtected},{bInt s.findingsTouchProtected},{ccNat s.reviewFindings}," ++
    s!"{ciIdx s.ci},{mergeIdx s.mergeStatus},{bInt s.trustedReviewPosted},{workerIdx s.worker}," ++
    s!"{pNoRem},{pRem},{pAllowFail},{dNoRem},{dRem},{gate}," ++
    s!"{hub},{hubOverride},{pot},{sigDisp}" ++
  "]"

private def columnsJson : String :=
  "[\"isOpen\",\"isDraft\",\"sameRepoSafeHead\",\"baseMatches\"," ++
  "\"hasAuthorModel\",\"lblReviewed\",\"lblReviewFailed\",\"stage2\",\"unblock\"," ++
  "\"touchesProtected\",\"findingsTouchProtected\",\"reviewFindings\"," ++
  "\"ci\",\"mergeStatus\",\"trustedReviewPosted\",\"worker\"," ++
  "\"planNoRem\",\"planRem\",\"planAllowFailed\",\"dispatchNoRem\",\"dispatchRem\",\"gate\"," ++
  "\"hubMerge\",\"hubMergeOverride\",\"potential\",\"sigtermDispatch\"]"

private def enumsJson : String :=
  "{\"stage2\":[\"none\",\"passed\",\"failed\"]," ++
  "\"unblock\":[\"none\",\"passed\",\"failed\"]," ++
  "\"ci\":[\"clean\",\"pending\",\"failing\"]," ++
  "\"mergeStatus\":[\"clean\",\"blocked\",\"unknown\"]," ++
  "\"worker\":[\"idle\",\"reviewing\",\"remediating\",\"unblocking\"]," ++
  "\"planNoRem\":[\"skip\",\"heal_reviewed\",\"review\",\"remediate\",\"unblock\",\"escalate_protected\"]," ++
  "\"planRem\":[\"skip\",\"heal_reviewed\",\"review\",\"remediate\",\"unblock\",\"escalate_protected\"]," ++
  "\"planAllowFailed\":[\"skip\",\"heal_reviewed\",\"review\",\"remediate\",\"unblock\",\"escalate_protected\"]," ++
  "\"dispatchNoRem\":[\"in_flight_skip\",\"idle_skip\",\"dispatch_review\",\"dispatch_remediate\",\"dispatch_unblock\",\"dispatch_escalate_protected\"]," ++
  "\"dispatchRem\":[\"in_flight_skip\",\"idle_skip\",\"dispatch_review\",\"dispatch_remediate\",\"dispatch_unblock\",\"dispatch_escalate_protected\"]," ++
  "\"sigtermDispatch\":[\"in_flight_skip\",\"idle_skip\",\"dispatch_review\",\"dispatch_remediate\",\"dispatch_unblock\",\"dispatch_escalate_protected\"]," ++
  "\"gate\":[\"pending_review\",\"pending_active\",\"failure\",\"success\"]}"

def main (args : List String) : IO Unit := do
  let bools := [false, true]
  let counts := [CountClass.zero, CountClass.pos]
  let stageLabels := [StageLabel.none, StageLabel.passed, StageLabel.failed]
  let cis := [CiStatus.clean, CiStatus.pending, CiStatus.failing]
  let merges := [MergeStatus.clean, MergeStatus.blocked, MergeStatus.unknown]
  let activeWorkers := [WorkerState.reviewing, WorkerState.remediating, WorkerState.unblocking]
  let mut rows : Array String := #[]

  -- Slice 1 (20,736 rows): 100% exhaustive over the entire eligible idle state space,
  -- including decoupled `touchesProtected` vs `findingsTouchProtected`.
  for bm in bools do
    for ham in bools do
      for lrev in bools do
        for lrf in bools do
          for s2 in stageLabels do
            for ub in stageLabels do
              for tp in bools do
                for ftp in bools do
                  for trp in bools do
                    for rf in counts do
                      for ci in cis do
                        for ms in merges do
                          rows := rows.push (renderRow {
                            isOpen := true, isDraft := false, sameRepoSafeHead := true,
                            baseMatches := bm, hasAuthorModel := ham,
                            lblReviewed := lrev, lblReviewFailed := lrf,
                            stage2 := s2, unblock := ub, touchesProtected := tp,
                            findingsTouchProtected := ftp, reviewFindings := rf,
                            ci := ci, mergeStatus := ms, trustedReviewPosted := trp, worker := .idle
                          })

  -- Slice 2 (7,776 rows): 100% exhaustive over all active worker states & SIGTERM recovery
  -- on eligible target-base Author-model PRs.
  for w in activeWorkers do
    for lrev in bools do
      for lrf in bools do
        for s2 in stageLabels do
          for ub in stageLabels do
            for ftp in bools do
              for trp in bools do
                for rf in counts do
                  for ci in cis do
                    for ms in merges do
                      rows := rows.push (renderRow {
                        isOpen := true, isDraft := false, sameRepoSafeHead := true,
                        baseMatches := true, hasAuthorModel := true,
                        lblReviewed := lrev, lblReviewFailed := lrf,
                        stage2 := s2, unblock := ub, touchesProtected := ftp,
                        findingsTouchProtected := ftp, reviewFindings := rf,
                        ci := ci, mergeStatus := ms, trustedReviewPosted := trp, worker := w
                      })

  -- Slice 3 (1,792 rows): All ineligible (isOpen, isDraft, sameRepoSafeHead) guard combinations.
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
              for ftp in bools do
                for trp in bools do
                  for rf in counts do
                    rows := rows.push (renderRow {
                      isOpen := io, isDraft := idr, sameRepoSafeHead := srsh,
                      baseMatches := bm, hasAuthorModel := ham,
                      lblReviewed := lrev, lblReviewFailed := lrf,
                      stage2 := .none, unblock := .none,
                      touchesProtected := tp, findingsTouchProtected := ftp, reviewFindings := rf,
                      ci := .clean, mergeStatus := .clean,
                      trustedReviewPosted := trp, worker := .idle
                    })

  let payload := "{\"columns\":" ++ columnsJson ++ ",\"enums\":" ++ enumsJson ++ ",\"rows\":[\n  " ++
    String.intercalate ",\n  " rows.toList ++ "\n]}\n"
  match args with
  | outPath :: _ => IO.FS.writeFile outPath payload
  | [] => IO.print payload
