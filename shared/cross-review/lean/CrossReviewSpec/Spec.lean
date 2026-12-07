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

/-- Live daemon worker state for a pull request. -/
inductive WorkerState where
  | idle
  | reviewing
  deriving DecidableEq, Repr, Inhabited

/-- Pure Stage-1 planner output corresponding to `crossreview.plan_pr_action`. -/
inductive PlannedAction where
  | skip
  | healReviewed
  | review
  deriving DecidableEq, Repr, Inhabited

/-- Daemon dispatch decision combining `WorkScheduler` in-flight guard and `planAction`. -/
inductive DaemonDispatch where
  | inFlightSkip
  | idleSkip
  | dispatchReview
  deriving DecidableEq, Repr, Inhabited

/-- GitHub `cross-review/threads` commit status state. -/
inductive GateStatus where
  | pendingReview
  | pendingActive
  | failure
  | success
  deriving DecidableEq, Repr, Inhabited

/-- Complete abstract state of a pull request across GitHub and the Stage-1 review daemon. -/
structure PrState where
  isOpen : Bool
  isDraft : Bool
  sameRepoOwner : Bool
  baseMatches : Bool
  notProtectedHead : Bool
  hasAuthorModel : Bool
  lblReviewed : Bool
  lblReviewFailed : Bool
  unresolvedThreads : CountClass
  unaddressedOffDiff : CountClass
  trustedReviewPosted : Bool
  worker : WorkerState
  deriving DecidableEq, Repr, Inhabited

/-- True when a PR fails any static eligibility guard (closed, fork/non-owner, wrong base,
    protected head branch, draft, or no Author-model marker). -/
def ineligible (s : PrState) : Bool :=
  !s.isOpen || !s.sameRepoOwner || !s.baseMatches || !s.notProtectedHead || s.isDraft || !s.hasAuthorModel

/-- Pure Stage-1 planner (`crossreview.plan_pr_action`). -/
def planAction (s : PrState) (allowFailed : Bool) : PlannedAction :=
  if ineligible s then
    .skip
  else if !allowFailed && s.lblReviewFailed then
    .skip
  else if s.lblReviewed then
    .skip
  else if s.trustedReviewPosted then
    .healReviewed
  else
    .review

/-- Raw-`Nat` planner to prove quotient bisimulation over arbitrary counts. -/
def planActionNat
    (isOpen isDraft sameRepoOwner baseMatches notProtectedHead hasAuthorModel : Bool)
    (lblReviewed lblReviewFailed trustedReviewPosted : Bool)
    (_unresolvedThreads _unaddressedOffDiff : Nat)
    (allowFailed : Bool) : PlannedAction :=
  if !isOpen || !sameRepoOwner || !baseMatches || !notProtectedHead || isDraft || !hasAuthorModel then
    .skip
  else if !allowFailed && lblReviewFailed then
    .skip
  else if lblReviewed then
    .skip
  else if trustedReviewPosted then
    .healReviewed
  else
    .review

/-- Daemon scheduler dispatch guard (`watch.py`). -/
def daemonDispatch (s : PrState) : DaemonDispatch :=
  match s.worker with
  | .reviewing => .inFlightSkip
  | .idle =>
    match planAction s false with
    | .skip => .idleSkip
    | .healReviewed | .review => .dispatchReview

/-- Desired `cross-review/threads` commit status (`crossreview._desired_gate_status`). -/
def desiredGateStatus (s : PrState) : GateStatus :=
  match s.worker with
  | .reviewing => .pendingActive
  | .idle =>
    if s.lblReviewFailed then
      .failure
    else if s.hasAuthorModel && s.baseMatches && !s.lblReviewed then
      .pendingReview
    else if s.hasAuthorModel && s.baseMatches && s.lblReviewed && !s.trustedReviewPosted then
      .failure
    else if s.unresolvedThreads.isPos then
      .failure
    else if s.unaddressedOffDiff.isPos then
      .failure
    else
      .success

/-- Raw-`Nat` commit status function for quotient homomorphism proof. -/
def desiredGateStatusNat
    (hasAuthorModel baseMatches lblReviewed lblReviewFailed trustedReviewPosted : Bool)
    (unresolvedThreads unaddressedOffDiff : Nat)
    (worker : WorkerState) : GateStatus :=
  match worker with
  | .reviewing => .pendingActive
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

/-- Autonomous hub merge gate (`shared/hub-merge-gate.sh` on non-protected, clean-ancestry PRs). -/
def hubMergeAllowed (s : PrState) (allowUnreviewed : Bool) : Bool :=
  s.isOpen
  && !s.isDraft
  && s.baseMatches
  && !s.unresolvedThreads.isPos
  && !s.unaddressedOffDiff.isPos
  && !s.lblReviewFailed
  && (allowUnreviewed || !s.hasAuthorModel || (s.lblReviewed && s.trustedReviewPosted))

/-- Monotone potential function bounded in `{0, 1}` measuring remaining autonomous work. -/
def potential (s : PrState) : Nat :=
  if ineligible s || s.lblReviewFailed || s.lblReviewed then 0 else 1

/-- State-machine transition events (autonomous Stage-1 review, OS signals, and author/operator actions). -/
inductive Event where
  | startReview
  | finishReviewZeroFindings
  | finishReviewWithFindings (inlinePos offDiffPos : Bool)
  | healAlreadyPosted
  | failReview
  | sigtermInterrupt
  | resolveAllFindings
  | operatorClearReviewFailed
  deriving DecidableEq, Repr

/-- Deterministic transition function modeling the Stage-1 zero-tool review protocol. -/
def step (s : PrState) (ev : Event) : PrState :=
  match ev with
  | .startReview =>
    match daemonDispatch s with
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
  | .finishReviewWithFindings inlinePos offDiffPos =>
    if s.worker == .reviewing then
      { s with
        worker := .idle
        trustedReviewPosted := true
        lblReviewed := true
        lblReviewFailed := false
        unresolvedThreads := if inlinePos then .pos else s.unresolvedThreads
        unaddressedOffDiff := if offDiffPos then .pos else s.unaddressedOffDiff }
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
  | .sigtermInterrupt =>
    { s with worker := .idle }
  | .resolveAllFindings =>
    { s with
      worker := .idle
      unresolvedThreads := .zero
      unaddressedOffDiff := .zero }
  | .operatorClearReviewFailed =>
    { s with lblReviewFailed := false, trustedReviewPosted := false }

end CrossReviewSpec
