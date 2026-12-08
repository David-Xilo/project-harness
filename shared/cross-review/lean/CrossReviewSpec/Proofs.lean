import CrossReviewSpec.Spec

namespace CrossReviewSpec

theorem countClass_fromCount_isPos (n : Nat) :
    (CountClass.fromCount n).isPos = (n != 0) := by
  cases n <;> rfl

theorem countClass_add_isPos (u o : Nat) :
    (CountClass.fromCount (u + o)).isPos = (u != 0 || o != 0) := by
  cases u <;> cases o <;> simp [CountClass.fromCount, CountClass.isPos]

private theorem stageLabel_ofFlags_eq_none (p f : Bool) :
    (StageLabel.ofFlags p f == .none) = (!p && !f) := by
  cases p <;> cases f <;> rfl

private theorem stageLabel_ofFlags_isFailed (p f : Bool) :
    (StageLabel.ofFlags p f).isFailed = f := by
  cases p <;> cases f <;> rfl

private theorem ciStatus_ofFlags_eq_pending (p f : Bool) :
    (CiStatus.ofFlags p f == .pending) = p := by
  cases p <;> cases f <;> rfl

private theorem ciStatus_ofFlags_eq_failing (p f : Bool) :
    (CiStatus.ofFlags p f == .failing) = (!p && f) := by
  cases p <;> cases f <;> rfl

private theorem mergeStatus_ofFlags_eq_unknown (u c b : Bool) :
    (MergeStatus.ofFlags u c b == .unknown) = (!c && u) := by
  cases u <;> cases c <;> cases b <;> rfl

private theorem mergeStatus_ofFlags_eq_blocked (u c b : Bool) :
    (MergeStatus.ofFlags u c b == .blocked) = (c || (!u && b)) := by
  cases u <;> cases c <;> cases b <;> rfl

/-- Quotient bisimulation for `planAction` over arbitrary `Nat` counts, raw Stage-2/Stage-3
    stop-label flags, raw CodeQL + GitHub Actions CI flags, and raw GitHub mergeability flags. -/
theorem planActionNat_eq_quotient
    (isOpen isDraft sameRepoSafeHead baseMatches hasAuthorModel : Bool)
    (lblReviewed lblReviewFailed lblRemediated lblRemediationFailed lblUnblocked lblUnblockFailed : Bool)
    (touchesProtected findingsTouchProtected trustedReviewPosted : Bool)
    (codeqlPending codeqlFailing actionsPending actionsFailing : Bool)
    (mergeUnknown mergeConflicting mergeBehind : Bool)
    (u o : Nat) (w : WorkerState) (allowFailed remediateEnabled : Bool) :
    planActionNat isOpen isDraft sameRepoSafeHead baseMatches hasAuthorModel
      lblReviewed lblReviewFailed lblRemediated lblRemediationFailed lblUnblocked lblUnblockFailed
      touchesProtected findingsTouchProtected trustedReviewPosted
      codeqlPending codeqlFailing actionsPending actionsFailing
      mergeUnknown mergeConflicting mergeBehind u o allowFailed remediateEnabled =
    planAction {
      isOpen, isDraft, sameRepoSafeHead, baseMatches, hasAuthorModel,
      lblReviewed, lblReviewFailed,
      stage2 := StageLabel.ofFlags lblRemediated lblRemediationFailed,
      unblock := StageLabel.ofFlags lblUnblocked lblUnblockFailed,
      touchesProtected, findingsTouchProtected,
      reviewFindings := CountClass.fromCount (u + o),
      ci := CiStatus.ofFlags (codeqlPending || actionsPending) (codeqlFailing || actionsFailing),
      mergeStatus := MergeStatus.ofFlags mergeUnknown mergeConflicting mergeBehind,
      trustedReviewPosted, worker := w
    } allowFailed remediateEnabled := by
  simp only [planActionNat, planAction, ineligible, hasReviewFindings, hasUnblockBlocker,
    waitingForChecks, countClass_add_isPos, stageLabel_ofFlags_eq_none, stageLabel_ofFlags_isFailed,
    ciStatus_ofFlags_eq_pending, ciStatus_ofFlags_eq_failing,
    mergeStatus_ofFlags_eq_unknown, mergeStatus_ofFlags_eq_blocked]

/-- Quotient bisimulation for `desiredGateStatus` over arbitrary `Nat` counts. -/
theorem desiredGateStatusNat_eq_quotient
    (io idr srsh bm ham lrev lrf tp ftp trp : Bool)
    (s2 ub : StageLabel) (ci : CiStatus) (ms : MergeStatus)
    (u o : Nat) (w : WorkerState) :
    desiredGateStatusNat ham bm lrev lrf trp u o w =
    desiredGateStatus {
      isOpen := io, isDraft := idr, sameRepoSafeHead := srsh, baseMatches := bm,
      hasAuthorModel := ham, lblReviewed := lrev, lblReviewFailed := lrf,
      stage2 := s2, unblock := ub, touchesProtected := tp, findingsTouchProtected := ftp,
      reviewFindings := CountClass.fromCount (u + o),
      ci := ci, mergeStatus := ms, trustedReviewPosted := trp, worker := w
    } := by
  cases w <;> cases u <;> cases o <;>
    simp [desiredGateStatusNat, desiredGateStatus, CountClass.fromCount, CountClass.isPos]

/-- Stop labels absorb automation: `cross-review-failed` stops all stages; when `cross-reviewed`
    is present, remediation disabled, `cross-remediation-failed`, or having both Stage-2 and Stage-3
    stop labels guarantees `.skip`. -/
theorem stop_labels_block_automation (s : PrState) (re : Bool)
    (h : s.lblReviewFailed = true
      ∨ (s.lblReviewed = true ∧ (re = false ∨ s.stage2 = .failed ∨ (s.stage2.isStop = true ∧ s.unblock.isStop = true)))) :
    planAction s false re = .skip := by
  unfold planAction
  rcases h with hlrf | ⟨hlrev, hrest⟩
  · simp [hlrf]
  · rcases hrest with rfl | hs2f | ⟨hs2s, hubs⟩
    · simp [hlrev]
    · simp [hlrev, hs2f, StageLabel.isFailed]
    · cases hs2 : s.stage2 <;> cases hub : s.unblock <;>
        simp_all [StageLabel.isStop, StageLabel.isFailed]

/-- Stage-2 failure (`cross-remediation-failed`) blocks Stage-3 unblock automation. -/
theorem stage2_failure_blocks_unblock (s : PrState) (af re : Bool)
    (hf : s.stage2 = .failed) :
    planAction s af re ≠ .unblock := by
  unfold planAction
  simp only [hf, StageLabel.isFailed]
  repeat' (first | split | simp_all)

/-- Pending trusted CI or `UNKNOWN` GitHub mergeability parks Stage 2 and Stage 3 before spending
    their single bounded pass. -/
theorem pending_ci_or_unknown_merge_waits (s : PrState) (af re : Bool)
    (hlrev : s.lblReviewed = true)
    (hw : s.ci = .pending ∨ s.mergeStatus = .unknown) :
    planAction s af re = .skip := by
  have hwait : waitingForChecks s = true := by
    unfold waitingForChecks
    rcases hw with h | h <;> simp [h]
  unfold planAction
  simp [hlrev, hwait]

/-- Executable protected diffs and protected-path findings block Stage-2 remediation, while ANY
    protected diff (`touchesProtected`) or protected CI/CodeQL finding blocks Stage-3 unblocking. -/
theorem protected_paths_block_remediation_and_unblock (s : PrState) (af re : Bool) :
    (s.findingsTouchProtected = true → planAction s af re ≠ .remediate) ∧
    (s.touchesProtected = true → planAction s af re ≠ .unblock) ∧
    (s.ci = .failing → s.findingsTouchProtected = true → planAction s af re ≠ .unblock) := by
  refine ⟨?_, ?_, ?_⟩
  · intro hp
    unfold planAction
    simp only [hp]
    repeat' (first | split | simp_all)
  · intro hp
    unfold planAction
    simp only [hp]
    repeat' (first | split | simp_all)
  · intro hci hp
    unfold planAction
    simp only [hci, hp]
    repeat' (first | split | simp_all)

/-- A PR whose diff touches a protected path is ALWAYS rejected by the autonomous hub merge gate,
    even when `findingsTouchProtected = false`. -/
theorem hub_merge_rejects_protected_diff (s : PrState) (allowUnreviewed : Bool)
    (hp : s.touchesProtected = true) :
    hubMergeAllowed s allowUnreviewed = false := by
  simp [hubMergeAllowed, hp]

/-- A PR touching doc-only protected files (`touchesProtected = true`) whose findings target only
    non-protected files (`findingsTouchProtected = false`) still dispatches Stage-2 remediation
    (while `hubMergeAllowed` remains `false`). -/
theorem protected_diff_allows_remediation_when_findings_clean (s : PrState)
    (he : ineligible s = false)
    (hlrf : s.lblReviewFailed = false)
    (hlrev : s.lblReviewed = true)
    (htrp : s.trustedReviewPosted = true)
    (hwc : waitingForChecks s = false)
    (hs2 : s.stage2 = .none)
    (hrf : hasReviewFindings s = true)
    (htp : s.touchesProtected = true)
    (hftp : s.findingsTouchProtected = false) :
    planAction s false true = .remediate ∧ hubMergeAllowed s false = false := by
  constructor
  · unfold planAction
    simp [he, hlrf, hlrev, htrp, hwc, hs2, hrf, hftp]
  · exact hub_merge_rejects_protected_diff s false htp

/-- Mutual exclusion: any in-flight worker blocks duplicate daemon dispatch. -/
theorem in_flight_blocks_daemon_dispatch (s : PrState) (re : Bool) (h : s.worker ≠ .idle) :
    daemonDispatch s re = .inFlightSkip := by
  cases hw : s.worker <;> simp_all [daemonDispatch]

/-- `SIGTERM` shutdown interruption never poisons stop labels or alters planned action. -/
theorem sigterm_never_poisons_stop_labels (s : PrState) (re : Bool) :
    (step s .sigtermInterrupt).worker = .idle ∧
    (step s .sigtermInterrupt).lblReviewFailed = s.lblReviewFailed ∧
    (step s .sigtermInterrupt).lblReviewed = s.lblReviewed ∧
    (step s .sigtermInterrupt).stage2 = s.stage2 ∧
    (step s .sigtermInterrupt).unblock = s.unblock ∧
    planAction (step s .sigtermInterrupt) false re = planAction s false re := by
  rcases s with ⟨io, idr, srsh, bm, ham, lrev, lrf, s2, ub, tp, ftp, rf, ci, ms, trp, w⟩
  exact ⟨rfl, rfl, rfl, rfl, rfl, rfl⟩

/-- Starting review, remediation, or unblock and receiving `SIGTERM` before completion recovers
    the exact pre-start dispatch decision on the next daemon poll. -/
theorem sigterm_after_start_recovers_dispatch (s : PrState) (re : Bool) (hw : s.worker = .idle) :
    daemonDispatch (step (step s (.startReview re)) .sigtermInterrupt) re = daemonDispatch s re ∧
    daemonDispatch (step (step s .startRemediate) .sigtermInterrupt) true = daemonDispatch s true ∧
    daemonDispatch (step (step s .startUnblock) .sigtermInterrupt) true = daemonDispatch s true := by
  rcases s with ⟨io, idr, srsh, bm, ham, lrev, lrf, s2, ub, tp, ftp, rf, ci, ms, trp, w⟩
  simp only at hw
  subst hw
  refine ⟨?_, ?_, ?_⟩
  · cases hd : daemonDispatch ⟨io, idr, srsh, bm, ham, lrev, lrf, s2, ub, tp, ftp, rf, ci, ms, trp, .idle⟩ re <;>
      simp [step, hd]
  · cases hd : daemonDispatch ⟨io, idr, srsh, bm, ham, lrev, lrf, s2, ub, tp, ftp, rf, ci, ms, trp, .idle⟩ true <;>
      simp [step, hd]
  · cases hd : daemonDispatch ⟨io, idr, srsh, bm, ham, lrev, lrf, s2, ub, tp, ftp, rf, ci, ms, trp, .idle⟩ true <;>
      simp [step, hd]

/-- Autonomous potential is globally bounded by 3 (at most 1 Stage-1 review + 1 Stage-2
    review remediation + 1 Stage-3 conflict/behind/CI unblock). -/
theorem potential_le_three (s : PrState) (re : Bool) : potential s re ≤ 3 := by
  unfold potential
  repeat' (first | split | decide)

/-- Zero potential characterizes idle non-actionable states. -/
theorem potential_eq_zero_iff_idleSkip (s : PrState) (re : Bool) (hw : s.worker = .idle) :
    potential s re = 0 ↔ daemonDispatch s re = .idleSkip := by
  unfold potential daemonDispatch planAction
  simp only [hw]
  cases hi : ineligible s <;> cases hlrf : s.lblReviewFailed <;> simp
  cases hlrev : s.lblReviewed <;> simp
  · cases re <;> cases s.trustedReviewPosted <;> simp
  · cases re <;> simp
    cases s.trustedReviewPosted <;> simp
    cases waitingForChecks s <;> simp
    cases hs2 : s.stage2 <;> cases hrf : hasReviewFindings s <;>
      cases hub : s.unblock <;> cases hbl : hasUnblockBlocker s <;>
      cases hftp : s.findingsTouchProtected <;>
      cases htp : s.touchesProtected <;> cases hci : s.ci <;> simp [StageLabel.isFailed]

private theorem dispatchReview_facts (s : PrState) (re : Bool) (h : daemonDispatch s re = .dispatchReview) :
    s.worker = .idle ∧
    ineligible s = false ∧
    s.lblReviewFailed = false ∧
    s.lblReviewed = false := by
  unfold daemonDispatch at h
  cases hw : s.worker <;> simp only [hw] at h
  · cases hp : planAction s false re <;> simp only [hp] at h <;> try cases h
    · unfold planAction at hp; repeat' (first | split at hp | simp_all)
    · unfold planAction at hp; repeat' (first | split at hp | simp_all)
  · cases h
  · cases h
  · cases h

private theorem dispatchRemediate_facts (s : PrState) (h : daemonDispatch s true = .dispatchRemediate) :
    s.worker = .idle ∧
    ineligible s = false ∧
    s.lblReviewFailed = false ∧
    s.lblReviewed = true ∧
    s.trustedReviewPosted = true ∧
    waitingForChecks s = false ∧
    s.stage2 = .none ∧
    hasReviewFindings s = true ∧
    s.findingsTouchProtected = false := by
  unfold daemonDispatch at h
  cases hw : s.worker <;> simp only [hw] at h
  · cases hp : planAction s false true <;> simp only [hp] at h <;> try cases h
    unfold planAction at hp
    repeat' (first | split at hp | simp_all)
  · cases h
  · cases h
  · cases h

private theorem dispatchUnblock_facts (s : PrState) (h : daemonDispatch s true = .dispatchUnblock) :
    s.worker = .idle ∧
    ineligible s = false ∧
    s.lblReviewFailed = false ∧
    s.lblReviewed = true ∧
    s.trustedReviewPosted = true ∧
    waitingForChecks s = false ∧
    hasReviewFindings s = false ∧
    s.stage2.isFailed = false ∧
    s.unblock = .none ∧
    hasUnblockBlocker s = true ∧
    s.touchesProtected = false := by
  unfold daemonDispatch at h
  cases hw : s.worker <;> simp only [hw] at h
  · cases hp : planAction s false true <;> simp only [hp] at h <;> try cases h
    unfold planAction at hp
    repeat' (first | split at hp | simp_all)
  · cases h
  · cases h
  · cases h

private theorem dispatchEscalate_facts (s : PrState) (h : daemonDispatch s true = .dispatchEscalateProtected) :
    s.worker = .idle ∧
    ineligible s = false ∧
    s.lblReviewFailed = false ∧
    s.lblReviewed = true ∧
    s.trustedReviewPosted = true ∧
    waitingForChecks s = false ∧
    ((s.stage2 = .none ∧ hasReviewFindings s = true) ∨
     (hasReviewFindings s = false ∧ s.stage2.isFailed = false ∧ s.unblock = .none ∧ hasUnblockBlocker s = true)) := by
  unfold daemonDispatch at h
  cases hw : s.worker <;> simp only [hw] at h
  · cases hp : planAction s false true <;> simp only [hp] at h <;> try cases h
    unfold planAction at hp
    repeat' (first | split at hp | simp_all)
  · cases h
  · cases h
  · cases h

private theorem potential_le_two_when_reviewed (s : PrState) (re : Bool) (hlrev : s.lblReviewed = true) :
    potential s re ≤ 2 := by
  unfold potential
  simp only [hlrev, Bool.not_true, Bool.false_eq_true, ↓reduceIte]
  repeat' (first | split | decide)

/-- Every Stage-1 completion strictly decreases `potential` (guaranteeing at most 1 review round). -/
theorem stage1_completions_strictly_decrease_potential (s : PrState) (re : Bool)
    (hd : daemonDispatch s re = .dispatchReview) :
    potential (step (step s (.startReview re)) .finishReviewZeroFindings) re < potential s re ∧
    (∀ fp, potential (step (step s (.startReview re)) (.finishReviewWithFindings fp)) re < potential s re) ∧
    (s.trustedReviewPosted = true → potential (step (step s (.startReview re)) .healAlreadyPosted) re < potential s re) ∧
    potential (step (step s (.startReview re)) .failReview) re < potential s re := by
  obtain ⟨_, hi, hlrf, hlrev⟩ := dispatchReview_facts s re hd
  have hstep1 : step s (.startReview re) = { s with worker := .reviewing } := by
    dsimp only [step]; rw [hd]
  have hpot : potential s re = if re then 3 else 1 := by
    unfold potential; simp [hi, hlrf, hlrev]
  refine ⟨?_, ?_, ?_, ?_⟩
  · rw [hstep1, hpot]
    cases re
    · simp [step, potential]
    · have hle := potential_le_two_when_reviewed
        (step { s with worker := .reviewing } .finishReviewZeroFindings) true (by simp [step])
      simp only [↓reduceIte]; omega
  · intro fp
    rw [hstep1, hpot]
    cases re
    · simp [step, potential]
    · have hle := potential_le_two_when_reviewed
        (step { s with worker := .reviewing } (.finishReviewWithFindings fp)) true (by simp [step])
      simp only [↓reduceIte]; omega
  · intro htrp
    rw [hstep1, hpot]
    cases re
    · simp [step, potential, htrp]
    · have hle := potential_le_two_when_reviewed
        (step { s with worker := .reviewing } .healAlreadyPosted) true (by simp [step, htrp])
      simp only [↓reduceIte]; omega
  · rw [hstep1, hpot]
    cases re <;> simp [step, potential]

/-- Every Stage-2 completion strictly decreases `potential` (even if CI or merge blockers remain
    for the single Stage-3 unblock pass). -/
theorem stage2_completions_strictly_decrease_potential (s : PrState) :
    (daemonDispatch s true = .dispatchRemediate →
      potential (step (step s .startRemediate) .finishRemediate) true < potential s true ∧
      potential (step (step s .startRemediate) .failRemediate) true < potential s true) ∧
    (daemonDispatch s true = .dispatchEscalateProtected →
      potential (step s .escalateProtected) true < potential s true) := by
  constructor
  · intro hd
    obtain ⟨_, hi, hlrf, hlrev, htrp, hwc, hs2, hrf, _⟩ := dispatchRemediate_facts s hd
    have hstep1 : step s .startRemediate = { s with worker := .remediating } := by
      dsimp only [step]; rw [hd]
    have hpot_s : potential s true = if s.unblock == .none && hasUnblockBlocker s then 2 else 1 := by
      unfold potential; simp [hi, hlrf, hlrev, htrp, hwc, hs2, hrf]
    constructor
    · rw [hstep1, hpot_s]
      have hfin : step { s with worker := .remediating } .finishRemediate =
          { s with worker := .idle, stage2 := .passed, reviewFindings := .zero } := rfl
      rw [hfin]
      have hpot_fin : potential { s with worker := .idle, stage2 := .passed, reviewFindings := .zero } true =
          if s.unblock == .none && hasUnblockBlocker s then 1 else 0 := by
        have hi' : ineligible { s with worker := .idle, stage2 := .passed, reviewFindings := .zero } = false := hi
        have hwc' : waitingForChecks { s with worker := .idle, stage2 := .passed, reviewFindings := .zero } = false := hwc
        have hbl' : hasUnblockBlocker { s with worker := .idle, stage2 := .passed, reviewFindings := .zero } =
            hasUnblockBlocker s := rfl
        have hrf' : hasReviewFindings { s with worker := .idle, stage2 := .passed, reviewFindings := .zero } = false := rfl
        unfold potential
        rw [hi', hwc', hrf', hbl']
        simp [hlrf, hlrev, htrp, StageLabel.isFailed]
      rw [hpot_fin]
      cases s.unblock <;> cases hasUnblockBlocker s <;> decide
    · rw [hstep1, hpot_s]
      have hfail : step { s with worker := .remediating } .failRemediate =
          { s with worker := .idle, stage2 := .failed } := rfl
      rw [hfail]
      have hpot_fail : potential { s with worker := .idle, stage2 := .failed } true = 0 := by
        have hi' : ineligible { s with worker := .idle, stage2 := .failed } = false := hi
        have hwc' : waitingForChecks { s with worker := .idle, stage2 := .failed } = false := hwc
        unfold potential
        rw [hi', hwc']
        simp [hlrf, hlrev, htrp, StageLabel.isFailed]
      rw [hpot_fail]
      cases s.unblock <;> cases hasUnblockBlocker s <;> decide
  · intro hd
    obtain ⟨_, hi, hlrf, hlrev, htrp, hwc, hcases⟩ := dispatchEscalate_facts s hd
    rcases hcases with ⟨hs2, hrf⟩ | ⟨hrf, hs2f, hub, hbl⟩
    · have hesc : step s .escalateProtected = { s with worker := .idle, stage2 := .failed } := by
        dsimp only [step]; rw [hd]; simp [hs2, hrf]
      have hpot_s : potential s true = if s.unblock == .none && hasUnblockBlocker s then 2 else 1 := by
        unfold potential; simp [hi, hlrf, hlrev, htrp, hwc, hs2, hrf]
      have hpot_esc : potential { s with worker := .idle, stage2 := .failed } true = 0 := by
        have hi' : ineligible { s with worker := .idle, stage2 := .failed } = false := hi
        have hwc' : waitingForChecks { s with worker := .idle, stage2 := .failed } = false := hwc
        unfold potential
        rw [hi', hwc']
        simp [hlrf, hlrev, htrp, StageLabel.isFailed]
      rw [hesc, hpot_esc, hpot_s]
      cases s.unblock <;> cases hasUnblockBlocker s <;> decide
    · have hesc : step s .escalateProtected = { s with worker := .idle, unblock := .failed } := by
        dsimp only [step]; rw [hd]; simp [hrf]
      have hpot_s : potential s true = 1 := by
        unfold potential; simp [hi, hlrf, hlrev, htrp, hwc, hrf, hs2f, hub, hbl]
      have hpot_esc : potential { s with worker := .idle, unblock := .failed } true = 0 := by
        have hi' : ineligible { s with worker := .idle, unblock := .failed } = false := hi
        have hwc' : waitingForChecks { s with worker := .idle, unblock := .failed } = false := hwc
        have hrf' : hasReviewFindings { s with worker := .idle, unblock := .failed } = false := hrf
        unfold potential
        rw [hi', hwc', hrf']
        simp [hlrf, hlrev, htrp]
      rw [hesc, hpot_esc, hpot_s]
      decide

/-- Every Stage-3 unblock completion strictly drops `potential` from `1` to `0`, proving single-pass
    boundedness with zero conflict/CI loops. -/
theorem stage3_completions_strictly_decrease_potential (s : PrState)
    (hd : daemonDispatch s true = .dispatchUnblock) :
    potential (step (step s .startUnblock) .finishUnblock) true < potential s true ∧
    potential (step (step s .startUnblock) .failUnblock) true < potential s true := by
  obtain ⟨_, hi, hlrf, hlrev, htrp, hwc, hrf, hs2f, hub, hbl, _⟩ := dispatchUnblock_facts s hd
  have hstep1 : step s .startUnblock = { s with worker := .unblocking } := by
    dsimp only [step]; rw [hd]
  have hpot_s : potential s true = 1 := by
    unfold potential; simp [hi, hlrf, hlrev, htrp, hwc, hrf, hs2f, hub, hbl]
  constructor
  · rw [hstep1, hpot_s]
    have hfin : step { s with worker := .unblocking } .finishUnblock =
        { s with worker := .idle, unblock := .passed, ci := .clean, mergeStatus := .clean } := rfl
    rw [hfin]
    have hi' : ineligible { s with worker := .idle, unblock := .passed, ci := .clean, mergeStatus := .clean } = false := hi
    have hrf' : hasReviewFindings { s with worker := .idle, unblock := .passed, ci := .clean, mergeStatus := .clean } = false := hrf
    unfold potential
    rw [hi', hrf']
    simp [hlrf, hlrev, htrp, waitingForChecks, hasUnblockBlocker]
  · rw [hstep1, hpot_s]
    have hfail : step { s with worker := .unblocking } .failUnblock =
        { s with worker := .idle, unblock := .failed } := rfl
    rw [hfail]
    have hi' : ineligible { s with worker := .idle, unblock := .failed } = false := hi
    have hwc' : waitingForChecks { s with worker := .idle, unblock := .failed } = false := hwc
    have hrf' : hasReviewFindings { s with worker := .idle, unblock := .failed } = false := hrf
    unfold potential
    rw [hi', hwc', hrf']
    simp [hlrf, hlrev, htrp]

/-- Post-remediation conflict liveness + strict single-pass bound: a non-protected PR that already
    completed Stage 2 (`cross-remediated`) and later hits a base-branch conflict dispatches exactly
    one Stage-3 unblock pass, and even a second subsequent conflict halts in `.idleSkip`. -/
theorem post_remediation_conflict_triggers_unblock_once (s : PrState)
    (he : ineligible s = false)
    (hlrf : s.lblReviewFailed = false)
    (hlrev : s.lblReviewed = true)
    (htrp : s.trustedReviewPosted = true)
    (hs2 : s.stage2 = .passed)
    (hub : s.unblock = .none)
    (htp : s.touchesProtected = false)
    (hrf : s.reviewFindings = .zero)
    (hci : s.ci = .clean)
    (hw : s.worker = .idle) :
    let sConf := step s .baseBranchConflict
    let sDone := step (step sConf .startUnblock) .finishUnblock
    daemonDispatch sConf true = .dispatchUnblock ∧
    sDone.unblock = .passed ∧
    desiredGateStatus sDone = .success ∧
    daemonDispatch sDone true = .idleSkip ∧
    daemonDispatch (step sDone .baseBranchConflict) true = .idleSkip := by
  simp only [ineligible] at he
  dsimp only
  have hdisp : daemonDispatch (step s .baseBranchConflict) true = .dispatchUnblock := by
    simp [step, daemonDispatch, planAction, ineligible, waitingForChecks, hasReviewFindings,
      hasUnblockBlocker, StageLabel.isFailed, CountClass.isPos, he, hlrf, hlrev, htrp, hs2, hub, htp, hrf, hci, hw]
  have hstart : step (step s .baseBranchConflict) .startUnblock =
      { step s .baseBranchConflict with worker := .unblocking } := by
    dsimp only [step]
    change (match daemonDispatch (step s .baseBranchConflict) true with
      | .dispatchUnblock => { step s .baseBranchConflict with worker := .unblocking }
      | _ => step s .baseBranchConflict) = _
    rw [hdisp]
    rfl
  refine ⟨hdisp, ?_, ?_, ?_, ?_⟩
  · rw [hstart]; rfl
  · rw [hstart]
    simp [step, desiredGateStatus, CountClass.isPos, hlrf, hlrev, htrp, hrf]
  · rw [hstart]
    simp [step, daemonDispatch, planAction, ineligible, waitingForChecks, hasReviewFindings,
      hasUnblockBlocker, StageLabel.isFailed, CountClass.isPos, he, hlrf, hlrev, htrp, hs2, hrf]
  · rw [hstart]
    simp [step, daemonDispatch, planAction, ineligible, waitingForChecks, hasReviewFindings,
      hasUnblockBlocker, StageLabel.isFailed, CountClass.isPos, he, hlrf, hlrev, htrp, hs2, hrf]

/-- Clean zero-finding review immediately achieves `.success` on a PR with no prior findings,
    clean CI, and clean mergeability. -/
theorem zero_finding_review_achieves_green (s : PrState) (re : Bool)
    (hd : daemonDispatch s re = .dispatchReview)
    (hrf : s.reviewFindings = .zero)
    (hci : s.ci = .clean)
    (hms : s.mergeStatus = .clean) :
    let s' := step (step s (.startReview re)) .finishReviewZeroFindings
    s'.lblReviewed = true ∧ desiredGateStatus s' = .success ∧ daemonDispatch s' re = .idleSkip := by
  have hstep1 : step s (.startReview re) = { s with worker := .reviewing } := by
    dsimp only [step]; rw [hd]
  dsimp only
  rw [hstep1]
  simp [step, desiredGateStatus, daemonDispatch, planAction, waitingForChecks, hasReviewFindings,
    hasUnblockBlocker, hrf, hci, hms, CountClass.isPos]

/-- Successful Stage-2 remediation achieves `.success` on the review-thread gate and sets
    `stage2 = .passed` (halting Stage 2; halting all automation when CI and merge are clean). -/
theorem successful_remediation_achieves_green (s : PrState)
    (hd : daemonDispatch s true = .dispatchRemediate)
    (hci : s.ci = .clean)
    (hms : s.mergeStatus = .clean) :
    let s' := step (step s .startRemediate) .finishRemediate
    s'.stage2 = .passed ∧ desiredGateStatus s' = .success ∧ daemonDispatch s' true = .idleSkip := by
  obtain ⟨_, _, hlrf, hlrev, htrp, _, _, _, _⟩ := dispatchRemediate_facts s hd
  have hstep1 : step s .startRemediate = { s with worker := .remediating } := by
    dsimp only [step]; rw [hd]
  dsimp only
  rw [hstep1]
  simp [step, desiredGateStatus, daemonDispatch, planAction, waitingForChecks, hasReviewFindings,
    hasUnblockBlocker, hlrf, hlrev, htrp, hci, hms, CountClass.isPos]

/-- Successful Stage-3 unblock achieves `.success`, clean CI/merge, and halts further automation. -/
theorem successful_unblock_achieves_green (s : PrState)
    (hd : daemonDispatch s true = .dispatchUnblock) :
    let s' := step (step s .startUnblock) .finishUnblock
    s'.unblock = .passed ∧ desiredGateStatus s' = .success ∧ daemonDispatch s' true = .idleSkip := by
  obtain ⟨_, _, hlrf, hlrev, htrp, _, hrf, _, _, _, _⟩ := dispatchUnblock_facts s hd
  have hstep1 : step s .startUnblock = { s with worker := .unblocking } := by
    dsimp only [step]; rw [hd]
  have hrfZero : s.reviewFindings = .zero := by
    cases h : s.reviewFindings
    · rfl
    · simp [hasReviewFindings, CountClass.isPos, h] at hrf
  dsimp only
  rw [hstep1]
  simp [step, desiredGateStatus, daemonDispatch, planAction, waitingForChecks,
    hasReviewFindings, hasUnblockBlocker, hlrf, hlrev, htrp, hrfZero, CountClass.isPos]

/-- Merge-gate status safety: `cross-review/threads == success` is impossible while a worker is
    active, when review failed, before a required cross-review ran, when `cross-reviewed` is set
    with zero trusted reviews posted, or while any inline or off-diff finding remains unresolved. -/
theorem gate_success_safety (s : PrState) (h : desiredGateStatus s = .success) :
    s.worker = .idle ∧
    s.lblReviewFailed = false ∧
    (s.hasAuthorModel = true → s.baseMatches = true → s.lblReviewed = true ∧ s.trustedReviewPosted = true) ∧
    s.reviewFindings = .zero := by
  unfold desiredGateStatus at h
  cases hw : s.worker <;> simp only [hw] at h
  · cases hlrf : s.lblReviewFailed <;> simp only [hlrf] at h
    · cases hrf : s.reviewFindings <;> simp only [hrf, CountClass.isPos] at h
      · cases ham : s.hasAuthorModel <;> cases hbm : s.baseMatches <;>
          cases hlrev : s.lblReviewed <;> cases htrp : s.trustedReviewPosted <;>
          simp_all
      · cases ham : s.hasAuthorModel <;> cases hbm : s.baseMatches <;>
          cases hlrev : s.lblReviewed <;> cases htrp : s.trustedReviewPosted <;>
          simp_all
    · cases h
  · cases h
  · cases h
  · cases h

/-- A `cross-reviewed` label without a trusted posted review can never pass the status gate. -/
theorem empty_label_never_passes_gate (s : PrState)
    (_hw : s.worker = .idle)
    (ham : s.hasAuthorModel = true)
    (hbm : s.baseMatches = true)
    (hNoRev : s.trustedReviewPosted = false) :
    desiredGateStatus s ≠ .success := by
  intro h
  have ⟨_, _, hrev, _⟩ := gate_success_safety s h
  have ⟨_, htrp⟩ := hrev ham hbm
  simp [hNoRev] at htrp

/-- Resolution liveness: once Stage 1 review succeeded and a trusted review was posted when
    required, resolving all review findings guarantees `desiredGateStatus = .success`. -/
theorem resolution_achieves_green (s : PrState)
    (hRev : s.lblReviewed = true)
    (hNoFail : s.lblReviewFailed = false)
    (hPosted : s.hasAuthorModel = true → s.baseMatches = true → s.trustedReviewPosted = true) :
    desiredGateStatus (step s .resolveAllFindings) = .success := by
  unfold step desiredGateStatus
  simp only [hRev, hNoFail, CountClass.isPos]
  cases ham : s.hasAuthorModel <;> cases hbm : s.baseMatches <;> simp
  exact hPosted ham hbm

/-- Hub autonomous merge gate is unconditionally at least as strong as `desiredGateStatus = .success`
    on idle PRs (guaranteeing no protected paths, clean CI/CodeQL, clean mergeability, no failure
    stop labels, a real posted review for `Author-model:` PRs, and zero unresolved findings). -/
theorem hub_merge_implies_gate_success_and_clean_labels (s : PrState)
    (hw : s.worker = .idle)
    (hcr : s.hasAuthorModel = true ∨ s.lblReviewed = true)
    (hm : hubMergeAllowed s false = true) :
    desiredGateStatus s = .success ∧
    s.touchesProtected = false ∧
    s.ci = .clean ∧
    s.mergeStatus = .clean ∧
    s.lblReviewed = true ∧
    (s.hasAuthorModel = true → s.trustedReviewPosted = true) ∧
    s.lblReviewFailed = false ∧
    s.stage2.isFailed = false ∧
    s.unblock.isFailed = false ∧
    s.reviewFindings = .zero := by
  simp only [hubMergeAllowed, Bool.and_eq_true, Bool.not_eq_true', Bool.or_eq_true,
    beq_iff_eq, Bool.false_eq_true, false_or] at hm
  obtain ⟨⟨⟨⟨⟨⟨⟨⟨⟨⟨_, _⟩, _⟩, htp⟩, hrf⟩, hlrf⟩, hs2f⟩, hubf⟩, hci⟩, hms⟩, hauth⟩ := hm
  have hrfZero : s.reviewFindings = .zero := by
    cases h : s.reviewFindings
    · rfl
    · simp [CountClass.isPos, h] at hrf
  have hlrev : s.lblReviewed = true := by
    rcases hcr with ham | hrev
    · rcases hauth with hna | ⟨hrev, _⟩
      · simp [ham] at hna
      · exact hrev
    · exact hrev
  have htrpImpl : s.hasAuthorModel = true → s.trustedReviewPosted = true := by
    intro ham
    rcases hauth with hna | ⟨_, htrp⟩
    · simp [ham] at hna
    · exact htrp
  refine ⟨?_, htp, hci, hms, hlrev, htrpImpl, hlrf, hs2f, hubf, hrfZero⟩
  unfold desiredGateStatus
  simp only [hw, hlrf, hlrev, hrfZero, CountClass.isPos]
  cases ham : s.hasAuthorModel <;> cases hbm : s.baseMatches <;> simp
  exact htrpImpl ham

/-- Autonomous hub merge always rejects PRs with failing or pending CI/CodeQL checks. -/
theorem hub_merge_rejects_unclean_ci (s : PrState) (allowUnreviewed : Bool)
    (hUnclean : s.ci ≠ .clean) :
    hubMergeAllowed s allowUnreviewed = false := by
  cases h : s.ci <;> simp_all [hubMergeAllowed]

/-- Autonomous hub merge always rejects PRs with merge conflicts, required behind-base status,
    or `UNKNOWN` mergeability. -/
theorem hub_merge_rejects_unclean_merge (s : PrState) (allowUnreviewed : Bool)
    (hUnclean : s.mergeStatus ≠ .clean) :
    hubMergeAllowed s allowUnreviewed = false := by
  cases h : s.mergeStatus <;> simp_all [hubMergeAllowed]

/-- Autonomous hub merge always rejects PRs carrying any failure stop label. -/
theorem hub_merge_rejects_failure_stop_labels (s : PrState) (allowUnreviewed : Bool)
    (hFail : s.lblReviewFailed = true ∨ s.stage2 = .failed ∨ s.unblock = .failed) :
    hubMergeAllowed s allowUnreviewed = false := by
  rcases hFail with h | h | h <;> simp [hubMergeAllowed, h, StageLabel.isFailed]

/-- Autonomous hub merge always rejects `Author-model:` PRs with no trusted posted review,
    even when `cross-reviewed` is present and unresolved counts are zero. -/
theorem hub_merge_rejects_empty_label (s : PrState)
    (ham : s.hasAuthorModel = true)
    (hNoRev : s.trustedReviewPosted = false) :
    hubMergeAllowed s false = false := by
  simp [hubMergeAllowed, ham, hNoRev]

end CrossReviewSpec
