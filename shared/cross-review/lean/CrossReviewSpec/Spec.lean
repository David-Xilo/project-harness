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

def add : CountClass → CountClass → CountClass
  | .zero, .zero => .zero
  | _, _ => .pos

end CountClass

/-- Live daemon worker state for a pull request. -/
inductive WorkerState where
  | idle
  | reviewing
  | remediating
  deriving DecidableEq, Repr, Inhabited

/-- Pure planner output corresponding to `crossreview.plan_pr_action`. -/
inductive PlannedAction where
  | skip
  | review
  | fastFinish (hasThreadsToResolve : Bool)
  | remediate
  deriving DecidableEq, Repr, Inhabited

/-- Daemon dispatch decision combining `WorkScheduler` in-flight guard and `planAction`. -/
inductive DaemonDispatch where
  | inFlightSkip
  | idleSkip
  | dispatchReview
  | dispatchFastFinish (hasThreadsToResolve : Bool)
  | dispatchRemediate
  deriving DecidableEq, Repr, Inhabited

/-- GitHub `cross-review/threads` commit status state. -/
inductive GateStatus where
  | pendingReview
  | pendingActive
  | failure
  | success
  deriving DecidableEq, Repr, Inhabited

/-- Complete abstract state of a pull request across GitHub and the local watcher daemon. -/
structure PrState where
  isOpen : Bool
  isDraft : Bool
  sameRepoOwner : Bool
  baseMatches : Bool
  notProtectedHead : Bool
  hasAuthorModel : Bool
  remediateEnabled : Bool
  lblReviewed : Bool
  lblReviewFailed : Bool
  lblRemediated : Bool
  lblRemediationFailed : Bool
  unanswered : CountClass
  answeredUnresolved : CountClass
  unaddressedOffDiff : CountClass
  trustedReviewPosted : Bool
  worker : WorkerState
  deriving DecidableEq, Repr, Inhabited

/-- True when a PR fails any static eligibility guard (closed, fork/non-owner, wrong base,
    protected head branch, draft, or no Author-model marker). -/
def ineligible (s : PrState) : Bool :=
  !s.isOpen || !s.sameRepoOwner || !s.baseMatches || !s.notProtectedHead || s.isDraft || !s.hasAuthorModel

/-- Pure lifecycle planner (`crossreview.plan_pr_action`). -/
def planAction (s : PrState) (allowFailed : Bool) : PlannedAction :=
  if ineligible s then
    .skip
  else if !allowFailed && s.lblReviewFailed then
    .skip
  else if !allowFailed && s.lblRemediationFailed then
    .skip
  else if s.lblReviewed && s.lblRemediated then
    .skip
  else if !s.lblReviewed && !s.trustedReviewPosted then
    .review
  else if !s.remediateEnabled then
    .skip
  else
    match s.unanswered, s.unaddressedOffDiff with
    | .zero, .zero => .fastFinish s.answeredUnresolved.isPos
    | _, _ => .remediate

/-- Pure raw-`Nat` planner to prove quotient bisimulation over arbitrary thread counts. -/
def planActionNat
    (isOpen isDraft sameRepoOwner baseMatches notProtectedHead hasAuthorModel remediateEnabled : Bool)
    (lblReviewed lblReviewFailed lblRemediated lblRemediationFailed trustedReviewPosted : Bool)
    (unanswered answeredUnresolved unaddressedOffDiff : Nat)
    (allowFailed : Bool) : PlannedAction :=
  if !isOpen || !sameRepoOwner || !baseMatches || !notProtectedHead || isDraft || !hasAuthorModel then
    .skip
  else if !allowFailed && lblReviewFailed then
    .skip
  else if !allowFailed && lblRemediationFailed then
    .skip
  else if lblReviewed && lblRemediated then
    .skip
  else if !lblReviewed && !trustedReviewPosted then
    .review
  else if !remediateEnabled then
    .skip
  else if unanswered == 0 && unaddressedOffDiff == 0 then
    .fastFinish (answeredUnresolved != 0)
  else
    .remediate

/-- Daemon scheduler + `fast_items` dispatch guard (`watch.py`). -/
def daemonDispatch (s : PrState) : DaemonDispatch :=
  match s.worker with
  | .reviewing | .remediating => .inFlightSkip
  | .idle =>
    match planAction s false with
    | .skip => .idleSkip
    | .review => .dispatchReview
    | .fastFinish b => .dispatchFastFinish b
    | .remediate => .dispatchRemediate

/-- Desired `cross-review/threads` commit status (`crossreview._desired_gate_status` + active worker phase). -/
def desiredGateStatus (s : PrState) : GateStatus :=
  match s.worker with
  | .reviewing | .remediating => .pendingActive
  | .idle =>
    if s.lblReviewFailed then
      .failure
    else if s.hasAuthorModel && s.baseMatches && !s.lblReviewed then
      .pendingReview
    else if s.unanswered.isPos || s.answeredUnresolved.isPos then
      .failure
    else if s.unaddressedOffDiff.isPos then
      .failure
    else
      .success

/-- Raw-`Nat` commit status function for quotient homomorphism proof. -/
def desiredGateStatusNat
    (hasAuthorModel baseMatches lblReviewed lblReviewFailed : Bool)
    (unanswered answeredUnresolved unaddressedOffDiff : Nat)
    (worker : WorkerState) : GateStatus :=
  match worker with
  | .reviewing | .remediating => .pendingActive
  | .idle =>
    if lblReviewFailed then
      .failure
    else if hasAuthorModel && baseMatches && !lblReviewed then
      .pendingReview
    else if unanswered + answeredUnresolved != 0 then
      .failure
    else if unaddressedOffDiff != 0 then
      .failure
    else
      .success

/-- Autonomous hub merge gate (`shared/hub-merge-gate.sh` on non-protected, clean-ancestry PRs). -/
def hubMergeAllowed (s : PrState) (allowUnreviewed : Bool) : Bool :=
  s.isOpen
  && !s.isDraft
  && s.baseMatches
  && !s.unanswered.isPos
  && !s.answeredUnresolved.isPos
  && !s.lblReviewFailed
  && !s.lblRemediationFailed
  && (allowUnreviewed || !(s.hasAuthorModel || s.lblReviewed) || (s.lblReviewed && s.lblRemediated))

/-- Monotone potential function bounded in `{0, 1, 2}` measuring remaining autonomous stages. -/
def potential (s : PrState) : Nat :=
  if ineligible s then
    0
  else if s.lblReviewFailed || s.lblRemediationFailed || (s.lblReviewed && s.lblRemediated) then
    0
  else if !s.lblReviewed && !s.trustedReviewPosted then
    if s.remediateEnabled then 2 else 1
  else if s.remediateEnabled then
    1
  else
    0

/-- State-machine transition events (autonomous stages, OS signals, and operator actions). -/
inductive Event where
  | startReview
  | finishReviewZeroFindings
  | finishReviewWithFindings (inlinePos offDiffPos : Bool)
  | failReview
  | startRemediate
  | finishFast
  | finishRemediate
  | escalateRemediate
  | sigtermInterrupt
  | manualResolveAll
  | operatorClearReviewFailed
  | operatorClearRemediationFailed
  deriving DecidableEq, Repr

/-- Deterministic transition function modeling the full-duplex review & remediation protocol. -/
def step (s : PrState) (ev : Event) : PrState :=
  match ev with
  | .startReview =>
    match daemonDispatch s with
    | .dispatchReview => { s with worker := .reviewing }
    | _ => s
  | .finishReviewZeroFindings =>
    if s.worker == .reviewing then
      let cleanAll := !s.unanswered.isPos && !s.answeredUnresolved.isPos && !s.unaddressedOffDiff.isPos
      { s with
        worker := .idle
        trustedReviewPosted := true
        lblReviewed := true
        lblReviewFailed := false
        lblRemediated := cleanAll
        lblRemediationFailed := false }
    else s
  | .finishReviewWithFindings inlinePos offDiffPos =>
    if s.worker == .reviewing then
      { s with
        worker := .idle
        trustedReviewPosted := true
        lblReviewed := true
        lblReviewFailed := false
        lblRemediated := false
        lblRemediationFailed := false
        unanswered := if inlinePos then .pos else s.unanswered
        unaddressedOffDiff := if offDiffPos then .pos else s.unaddressedOffDiff }
    else s
  | .failReview =>
    if s.worker == .reviewing then
      { s with worker := .idle, lblReviewFailed := true }
    else s
  | .startRemediate =>
    match daemonDispatch s with
    | .dispatchRemediate => { s with worker := .remediating }
    | _ => s
  | .finishFast =>
    match daemonDispatch s with
    | .dispatchFastFinish _ =>
      { s with
        answeredUnresolved := .zero
        lblReviewed := true
        lblRemediated := true
        lblRemediationFailed := false }
    | _ => s
  | .finishRemediate =>
    if s.worker == .remediating then
      { s with
        worker := .idle
        unanswered := .zero
        answeredUnresolved := .zero
        unaddressedOffDiff := .zero
        lblReviewed := true
        lblRemediated := true
        lblRemediationFailed := false }
    else s
  | .escalateRemediate =>
    if s.worker == .remediating then
      { s with worker := .idle, lblRemediationFailed := true }
    else s
  | .sigtermInterrupt =>
    { s with worker := .idle }
  | .manualResolveAll =>
    { s with
      worker := .idle
      unanswered := .zero
      answeredUnresolved := .zero
      unaddressedOffDiff := .zero }
  | .operatorClearReviewFailed =>
    { s with lblReviewFailed := false, trustedReviewPosted := false }
  | .operatorClearRemediationFailed =>
    { s with lblRemediationFailed := false }

end CrossReviewSpec
