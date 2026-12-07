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

/-- Abstract CodeQL / external CI security-check status (`pending` dominates `failing` so Stage-2
    waits until CodeQL analysis finishes before spending its single remediation pass). -/
inductive CodeqlStatus where
  | clean
  | pending
  | failing
  deriving DecidableEq, Repr, Inhabited

namespace CodeqlStatus

def ofFlags (pending failing : Bool) : CodeqlStatus :=
  if pending then .pending else if failing then .failing else .clean

end CodeqlStatus

/-- Live daemon worker state for a pull request. -/
inductive WorkerState where
  | idle
  | reviewing
  | remediating
  deriving DecidableEq, Repr, Inhabited

/-- Pure 2-stage planner output corresponding to `crossreview.plan_pr_action`. -/
inductive PlannedAction where
  | skip
  | healReviewed
  | review
  | remediate
  | escalateProtected
  deriving DecidableEq, Repr, Inhabited

/-- Daemon dispatch decision combining `WorkScheduler` in-flight guard and `planAction`. -/
inductive DaemonDispatch where
  | inFlightSkip
  | idleSkip
  | dispatchReview
  | dispatchRemediate
  | dispatchEscalateProtected
  deriving DecidableEq, Repr, Inhabited

/-- GitHub `cross-review/threads` commit status state. -/
inductive GateStatus where
  | pendingReview
  | pendingActive
  | failure
  | success
  deriving DecidableEq, Repr, Inhabited

/-- Complete abstract state of a pull request across GitHub and the 2-stage review daemon. -/
structure PrState where
  isOpen : Bool
  isDraft : Bool
  sameRepoSafeHead : Bool
  baseMatches : Bool
  hasAuthorModel : Bool
  lblReviewed : Bool
  lblReviewFailed : Bool
  lblStage2Stop : Bool
  touchesProtected : Bool
  findingsTouchProtected : Bool
  unresolvedThreads : CountClass
  unaddressedOffDiff : CountClass
  codeql : CodeqlStatus
  trustedReviewPosted : Bool
  worker : WorkerState
  deriving DecidableEq, Repr, Inhabited

/-- True when a PR fails any static eligibility guard (closed, fork/non-owner or protected head
    branch, wrong base, draft, or no Author-model marker). -/
def ineligible (s : PrState) : Bool :=
  !s.isOpen || !s.sameRepoSafeHead || !s.baseMatches || s.isDraft || !s.hasAuthorModel

/-- True when any unresolved inline thread, unaddressed off-diff finding, or failing CodeQL alert remains. -/
def hasFindings (s : PrState) : Bool :=
  s.unresolvedThreads.isPos || s.unaddressedOffDiff.isPos || s.codeql == .failing

/-- Pure 2-stage planner (`crossreview.plan_pr_action`). -/
def planAction (s : PrState) (allowFailed : Bool) (remediateEnabled : Bool) : PlannedAction :=
  if ineligible s then
    .skip
  else if !allowFailed && s.lblReviewFailed then
    .skip
  else if s.lblReviewed then
    if remediateEnabled && s.trustedReviewPosted && !s.lblStage2Stop then
      if s.codeql == .pending then
        .skip
      else if hasFindings s then
        if s.findingsTouchProtected then .escalateProtected else .remediate
      else
        .skip
    else
      .skip
  else if s.trustedReviewPosted then
    .healReviewed
  else
    .review

/-- Raw-`Nat` + raw-flag planner to prove quotient bisimulation over arbitrary counts and CodeQL flags. -/
def planActionNat
    (isOpen isDraft sameRepoSafeHead baseMatches hasAuthorModel : Bool)
    (lblReviewed lblReviewFailed lblStage2Stop _touchesProtected findingsTouchProtected trustedReviewPosted : Bool)
    (codeqlPending codeqlFailing : Bool)
    (unresolvedThreads unaddressedOffDiff : Nat)
    (allowFailed remediateEnabled : Bool) : PlannedAction :=
  if !isOpen || !sameRepoSafeHead || !baseMatches || isDraft || !hasAuthorModel then
    .skip
  else if !allowFailed && lblReviewFailed then
    .skip
  else if lblReviewed then
    if remediateEnabled && trustedReviewPosted && !lblStage2Stop then
      if codeqlPending then
        .skip
      else if unresolvedThreads != 0 || unaddressedOffDiff != 0 || codeqlFailing then
        if findingsTouchProtected then .escalateProtected else .remediate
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
  | .reviewing | .remediating => .inFlightSkip
  | .idle =>
    match planAction s false remediateEnabled with
    | .skip => .idleSkip
    | .healReviewed | .review => .dispatchReview
    | .remediate => .dispatchRemediate
    | .escalateProtected => .dispatchEscalateProtected

/-- Desired `cross-review/threads` commit status (`crossreview._desired_gate_status`). -/
def desiredGateStatus (s : PrState) : GateStatus :=
  match s.worker with
  | .reviewing | .remediating => .pendingActive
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
  | .reviewing | .remediating => .pendingActive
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
  && !s.unresolvedThreads.isPos
  && !s.unaddressedOffDiff.isPos
  && !s.lblReviewFailed
  && s.codeql == .clean
  && (allowUnreviewed || !s.hasAuthorModel || (s.lblReviewed && s.trustedReviewPosted))

/-- Monotone potential function bounded in `{0, 1, 2}` measuring remaining autonomous work. -/
def potential (s : PrState) (remediateEnabled : Bool) : Nat :=
  if ineligible s || s.lblReviewFailed then
    0
  else if !s.lblReviewed then
    if remediateEnabled then 2 else 1
  else if remediateEnabled && s.trustedReviewPosted && !s.lblStage2Stop && s.codeql != .pending && hasFindings s then
    1
  else
    0

/-- State-machine transition events (Stage 1 review, Stage 2 remediation/escalation, OS signals, author/operator actions). -/
inductive Event where
  | startReview (remediateEnabled : Bool)
  | finishReviewZeroFindings
  | finishReviewWithFindings (inlinePos offDiffPos : Bool)
  | healAlreadyPosted
  | failReview
  | startRemediate
  | finishRemediate
  | failRemediate
  | escalateProtected
  | sigtermInterrupt
  | resolveAllFindings
  | operatorClearReviewFailed
  deriving DecidableEq, Repr

/-- Deterministic transition function modeling the bounded 2-stage cross-review protocol. -/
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
  | .startRemediate =>
    match daemonDispatch s true with
    | .dispatchRemediate => { s with worker := .remediating }
    | _ => s
  | .finishRemediate =>
    if s.worker == .remediating then
      { s with
        worker := .idle
        lblStage2Stop := true
        unresolvedThreads := .zero
        unaddressedOffDiff := .zero }
    else s
  | .failRemediate =>
    if s.worker == .remediating then
      { s with worker := .idle, lblStage2Stop := true }
    else s
  | .escalateProtected =>
    match daemonDispatch s true with
    | .dispatchEscalateProtected => { s with worker := .idle, lblStage2Stop := true }
    | _ => s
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
