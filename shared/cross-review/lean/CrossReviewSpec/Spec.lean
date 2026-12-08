namespace CrossReviewSpec

/-- Abstract thread/finding cardinality class (`0` vs `>= 1`), proven isomorphic via
    homomorphism to unbounded `Nat` counts in `Proofs.lean`. -/
inductive CountClass where
  | zero
  | pos
  deriving DecidableEq, Repr, Inhabited

namespace CountClass

def fromCount (n : Nat) : CountClass :=
  if n == 0 then .zero else .pos

def isPos : CountClass → Bool
  | .zero => false
  | .pos => true

end CountClass

/-- Outcome stop-label state for Stage 2 (`cross-remediated` / `cross-remediation-failed`)
    and Stage 3 (`cross-unblocked` / `cross-unblock-failed`). Failure dominates pass. -/
inductive StageLabel where
  | none
  | passed
  | failed
  deriving DecidableEq, Repr, Inhabited

namespace StageLabel

def ofFlags (passed failed : Bool) : StageLabel :=
  if failed then .failed else if passed then .passed else .none

def isStop : StageLabel → Bool
  | .none => false
  | .passed | .failed => true

def isFailed : StageLabel → Bool
  | .failed => true
  | .none | .passed => false

end StageLabel

/-- Abstract trusted CI / CodeQL status (`pending` dominates `failing` so automation
    waits until trusted checks finish before spending a bounded remediation or unblock pass). -/
inductive CiStatus where
  | clean
  | pending
  | failing
  deriving DecidableEq, Repr, Inhabited

namespace CiStatus

def ofFlags (pending failing : Bool) : CiStatus :=
  if pending then .pending else if failing then .failing else .clean

end CiStatus

/-- Abstract GitHub mergeability state (`unknown` waits for GitHub computation;
    `blocked` covers both merge conflicts (`CONFLICTING`/`DIRTY`) and required
    behind-base updates (`mergeStateStatus == "BEHIND"`), while `clean` is mergeable). -/
inductive MergeStatus where
  | clean
  | blocked
  | unknown
  deriving DecidableEq, Repr, Inhabited

namespace MergeStatus

def ofFlags (unknown conflicting behind : Bool) : MergeStatus :=
  if conflicting then .blocked
  else if unknown then .unknown
  else if behind then .blocked
  else .clean

end MergeStatus

/-- Live daemon worker state for a pull request. -/
inductive WorkerState where
  | idle
  | reviewing
  | remediating
  | unblocking
  deriving DecidableEq, Repr, Inhabited

/-- Pure bounded 3-stage planner output corresponding to `crossreview.plan_pr_action`. -/
inductive PlannedAction where
  | skip
  | healReviewed
  | review
  | remediate
  | unblock
  | escalateProtected
  deriving DecidableEq, Repr, Inhabited

/-- Daemon dispatch decision combining `WorkScheduler` in-flight guard and `planAction`. -/
inductive DaemonDispatch where
  | inFlightSkip
  | idleSkip
  | dispatchReview
  | dispatchRemediate
  | dispatchUnblock
  | dispatchEscalateProtected
  deriving DecidableEq, Repr, Inhabited

/-- GitHub `cross-review/threads` commit status state. -/
inductive GateStatus where
  | pendingReview
  | pendingActive
  | failure
  | success
  deriving DecidableEq, Repr, Inhabited

/-- Complete abstract state of a pull request across GitHub and the bounded 3-stage daemon. -/
structure PrState where
  isOpen : Bool
  isDraft : Bool
  sameRepoSafeHead : Bool
  baseMatches : Bool
  hasAuthorModel : Bool
  lblReviewed : Bool
  lblReviewFailed : Bool
  stage2 : StageLabel
  unblock : StageLabel
  touchesProtected : Bool
  findingsTouchProtected : Bool
  reviewFindings : CountClass
  ci : CiStatus
  mergeStatus : MergeStatus
  trustedReviewPosted : Bool
  worker : WorkerState
  deriving DecidableEq, Repr, Inhabited

/-- True when a PR fails any static eligibility guard (closed, fork/non-owner or protected head
    branch, wrong base, draft, or no Author-model marker). -/
def ineligible (s : PrState) : Bool :=
  !s.isOpen || !s.sameRepoSafeHead || !s.baseMatches || s.isDraft || !s.hasAuthorModel

/-- True when any unresolved inline review thread or unaddressed off-diff finding remains. -/
def hasReviewFindings (s : PrState) : Bool :=
  s.reviewFindings.isPos

/-- True when a trusted CI/CodeQL failure or merge conflict / required behind-base blocker exists. -/
def hasUnblockBlocker (s : PrState) : Bool :=
  s.ci == .failing || s.mergeStatus == .blocked

/-- True while trusted CI is still running or GitHub has not finished computing mergeability. -/
def waitingForChecks (s : PrState) : Bool :=
  s.ci == .pending || s.mergeStatus == .unknown

/-- Pure bounded 3-stage planner (`crossreview.plan_pr_action`):
    - Stage 1: read-only cross-model review (`review` / `healReviewed`)
    - Stage 2: single-pass review-finding remediation (`remediate`, folding any merge blockers)
    - Stage 3: single-pass post-review/post-remediation blocker resolution (`unblock` for conflicts,
      required behind-base merges, and failing trusted CI/CodeQL checks once review findings are clear)
    Stage 2 escalates executable protected diffs and protected-path findings (`findingsTouchProtected`)
    while allowing doc-only protected diffs (`touchesProtected`) when findings target non-protected files;
    Stage 3 escalates any protected diff (`touchesProtected`) or protected CI/CodeQL finding;
    and `touchesProtected` always keeps `hubMergeAllowed` false for manual operator merge. -/
def planAction (s : PrState) (allowFailed : Bool) (remediateEnabled : Bool) : PlannedAction :=
  if ineligible s then
    .skip
  else if !allowFailed && s.lblReviewFailed then
    .skip
  else if s.lblReviewed then
    if remediateEnabled && s.trustedReviewPosted then
      if waitingForChecks s then
        .skip
      else if s.stage2 == .none && hasReviewFindings s then
        if s.findingsTouchProtected then .escalateProtected else .remediate
      else if !hasReviewFindings s && !s.stage2.isFailed && s.unblock == .none && hasUnblockBlocker s then
        if s.touchesProtected || (s.ci == .failing && s.findingsTouchProtected) then
          .escalateProtected
        else
          .unblock
      else
        .skip
    else
      .skip
  else if s.trustedReviewPosted then
    .healReviewed
  else
    .review

/-- Raw-`Nat` + raw-flag planner to prove quotient bisimulation over arbitrary counts, labels,
    CodeQL + GitHub Actions CI flags, and GitHub `(mergeable, mergeStateStatus)` flags. -/
def planActionNat
    (isOpen isDraft sameRepoSafeHead baseMatches hasAuthorModel : Bool)
    (lblReviewed lblReviewFailed lblRemediated lblRemediationFailed lblUnblocked lblUnblockFailed : Bool)
    (touchesProtected findingsTouchProtected trustedReviewPosted : Bool)
    (codeqlPending codeqlFailing actionsPending actionsFailing : Bool)
    (mergeUnknown mergeConflicting mergeBehind : Bool)
    (unresolvedThreads unaddressedOffDiff : Nat)
    (allowFailed remediateEnabled : Bool) : PlannedAction :=
  let stage2None := !lblRemediated && !lblRemediationFailed
  let stage2Failed := lblRemediationFailed
  let unblockNone := !lblUnblocked && !lblUnblockFailed
  let reviewPos := unresolvedThreads != 0 || unaddressedOffDiff != 0
  let ciPend := codeqlPending || actionsPending
  let ciFail := !ciPend && (codeqlFailing || actionsFailing)
  let mergeUnk := !mergeConflicting && mergeUnknown
  let mergeBlk := mergeConflicting || (!mergeUnknown && mergeBehind)
  if !isOpen || !sameRepoSafeHead || !baseMatches || isDraft || !hasAuthorModel then
    .skip
  else if !allowFailed && lblReviewFailed then
    .skip
  else if lblReviewed then
    if remediateEnabled && trustedReviewPosted then
      if ciPend || mergeUnk then
        .skip
      else if stage2None && reviewPos then
        if findingsTouchProtected then .escalateProtected else .remediate
      else if !reviewPos && !stage2Failed && unblockNone && (ciFail || mergeBlk) then
        if touchesProtected || (ciFail && findingsTouchProtected) then
          .escalateProtected
        else
          .unblock
      else
        .skip
    else
      .skip
  else if trustedReviewPosted then
    .healReviewed
  else
    .review

/-- Daemon scheduler dispatch guard (`watch.py`). -/
def daemonDispatch (s : PrState) (remediateEnabled : Bool) : DaemonDispatch :=
  match s.worker with
  | .reviewing | .remediating | .unblocking => .inFlightSkip
  | .idle =>
    match planAction s false remediateEnabled with
    | .skip => .idleSkip
    | .healReviewed | .review => .dispatchReview
    | .remediate => .dispatchRemediate
    | .unblock => .dispatchUnblock
    | .escalateProtected => .dispatchEscalateProtected

/-- Desired `cross-review/threads` commit status (`crossreview._desired_gate_status`). -/
def desiredGateStatus (s : PrState) : GateStatus :=
  match s.worker with
  | .reviewing | .remediating | .unblocking => .pendingActive
  | .idle =>
    if s.lblReviewFailed then
      .failure
    else if s.hasAuthorModel && s.baseMatches && !s.lblReviewed then
      .pendingReview
    else if s.hasAuthorModel && s.baseMatches && s.lblReviewed && !s.trustedReviewPosted then
      .failure
    else if s.reviewFindings.isPos then
      .failure
    else
      .success

/-- Raw-`Nat` commit status function for quotient homomorphism proof. -/
def desiredGateStatusNat
    (hasAuthorModel baseMatches lblReviewed lblReviewFailed trustedReviewPosted : Bool)
    (unresolvedThreads unaddressedOffDiff : Nat)
    (worker : WorkerState) : GateStatus :=
  match worker with
  | .reviewing | .remediating | .unblocking => .pendingActive
  | .idle =>
    if lblReviewFailed then
      .failure
    else if hasAuthorModel && baseMatches && !lblReviewed then
      .pendingReview
    else if hasAuthorModel && baseMatches && lblReviewed && !trustedReviewPosted then
      .failure
    else if unresolvedThreads != 0 then
      .failure
    else if unaddressedOffDiff != 0 then
      .failure
    else
      .success

/-- Autonomous hub merge gate (`shared/hub-merge-gate.sh` on clean-ancestry PRs). -/
def hubMergeAllowed (s : PrState) (allowUnreviewed : Bool) : Bool :=
  s.isOpen
  && !s.isDraft
  && s.baseMatches
  && !s.touchesProtected
  && !s.reviewFindings.isPos
  && !s.lblReviewFailed
  && !s.stage2.isFailed
  && !s.unblock.isFailed
  && s.ci == .clean
  && s.mergeStatus == .clean
  && (allowUnreviewed || !s.hasAuthorModel || (s.lblReviewed && s.trustedReviewPosted))

/-- Monotone potential function bounded in `{0, 1, 2, 3}` measuring remaining autonomous passes
    (at most 1 Stage-1 review + 1 Stage-2 review remediation + 1 Stage-3 conflict/behind/CI unblock). -/
def potential (s : PrState) (remediateEnabled : Bool) : Nat :=
  if ineligible s || s.lblReviewFailed then
    0
  else if !s.lblReviewed then
    if remediateEnabled then 3 else 1
  else if remediateEnabled && s.trustedReviewPosted && !waitingForChecks s then
    if s.stage2 == .none && hasReviewFindings s then
      if s.unblock == .none && hasUnblockBlocker s then 2 else 1
    else if !hasReviewFindings s && !s.stage2.isFailed && s.unblock == .none && hasUnblockBlocker s then
      1
    else
      0
  else
    0

/-- State-machine transition events (Stage 1 review, Stage 2 remediation, Stage 3 unblock,
    protected-path escalation, OS signals, base-branch drift, and author/operator actions). -/
inductive Event where
  | startReview (remediateEnabled : Bool)
  | finishReviewZeroFindings
  | finishReviewWithFindings (findingsPos : Bool)
  | healAlreadyPosted
  | failReview
  | startRemediate
  | finishRemediate
  | failRemediate
  | startUnblock
  | finishUnblock
  | failUnblock
  | escalateProtected
  | sigtermInterrupt
  | resolveAllFindings
  | baseBranchConflict
  | operatorClearReviewFailed
  deriving DecidableEq, Repr

/-- Deterministic transition function modeling the bounded 3-stage cross-review protocol. -/
def step (s : PrState) (ev : Event) : PrState :=
  match ev with
  | .startReview re =>
    match daemonDispatch s re with
    | .dispatchReview => { s with worker := .reviewing }
    | _ => s
  | .finishReviewZeroFindings =>
    if s.worker == .reviewing then
      { s with
        worker := .idle
        trustedReviewPosted := true
        lblReviewed := true
        lblReviewFailed := false }
    else s
  | .finishReviewWithFindings findingsPos =>
    if s.worker == .reviewing then
      { s with
        worker := .idle
        trustedReviewPosted := true
        lblReviewed := true
        lblReviewFailed := false
        reviewFindings := if findingsPos then .pos else s.reviewFindings }
    else s
  | .healAlreadyPosted =>
    if s.worker == .reviewing && s.trustedReviewPosted then
      { s with
        worker := .idle
        lblReviewed := true
        lblReviewFailed := false }
    else s
  | .failReview =>
    if s.worker == .reviewing then
      { s with worker := .idle, lblReviewFailed := true }
    else s
  | .startRemediate =>
    match daemonDispatch s true with
    | .dispatchRemediate => { s with worker := .remediating }
    | _ => s
  | .finishRemediate =>
    if s.worker == .remediating then
      { s with
        worker := .idle
        stage2 := .passed
        reviewFindings := .zero }
    else s
  | .failRemediate =>
    if s.worker == .remediating then
      { s with worker := .idle, stage2 := .failed }
    else s
  | .startUnblock =>
    match daemonDispatch s true with
    | .dispatchUnblock => { s with worker := .unblocking }
    | _ => s
  | .finishUnblock =>
    if s.worker == .unblocking then
      { s with
        worker := .idle
        unblock := .passed
        ci := .clean
        mergeStatus := .clean }
    else s
  | .failUnblock =>
    if s.worker == .unblocking then
      { s with worker := .idle, unblock := .failed }
    else s
  | .escalateProtected =>
    match daemonDispatch s true with
    | .dispatchEscalateProtected =>
      if s.stage2 == .none && hasReviewFindings s then
        { s with worker := .idle, stage2 := .failed }
      else
        { s with worker := .idle, unblock := .failed }
    | _ => s
  | .sigtermInterrupt =>
    { s with worker := .idle }
  | .resolveAllFindings =>
    { s with
      worker := .idle
      reviewFindings := .zero }
  | .baseBranchConflict =>
    { s with mergeStatus := .blocked }
  | .operatorClearReviewFailed =>
    { s with lblReviewFailed := false, trustedReviewPosted := false }

end CrossReviewSpec
