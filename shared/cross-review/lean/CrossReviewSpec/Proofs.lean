import CrossReviewSpec.Spec

namespace CrossReviewSpec

theorem countClass_fromCount_isPos (n : Nat) :
    (CountClass.fromCount n).isPos = (n != 0) := by
  cases n <;> rfl

/-- Quotient bisimulation for `planAction`: arbitrary natural-number thread and finding
    counts reduce without loss of precision to `CountClass` (`zero` vs `pos`). -/
theorem planActionNat_eq_quotient
    (isOpen isDraft sameRepoOwner baseMatches notProtectedHead hasAuthorModel remediateEnabled : Bool)
    (lblReviewed lblReviewFailed lblRemediated lblRemediationFailed trustedReviewPosted : Bool)
    (u a o : Nat) (w : WorkerState) (allowFailed : Bool) :
    planActionNat isOpen isDraft sameRepoOwner baseMatches notProtectedHead hasAuthorModel remediateEnabled
      lblReviewed lblReviewFailed lblRemediated lblRemediationFailed trustedReviewPosted u a o allowFailed =
    planAction {
      isOpen, isDraft, sameRepoOwner, baseMatches, notProtectedHead, hasAuthorModel, remediateEnabled,
      lblReviewed, lblReviewFailed, lblRemediated, lblRemediationFailed,
      unanswered := CountClass.fromCount u,
      answeredUnresolved := CountClass.fromCount a,
      unaddressedOffDiff := CountClass.fromCount o,
      trustedReviewPosted, worker := w
    } allowFailed := by
  cases u <;> cases a <;> cases o <;>
    simp [planActionNat, planAction, ineligible, CountClass.fromCount, CountClass.isPos]

/-- Quotient bisimulation for `desiredGateStatus` over arbitrary `Nat` counts. -/
theorem desiredGateStatusNat_eq_quotient
    (io idr sro bm nph ham re lrev lrf lrem lremf trp : Bool)
    (u a o : Nat) (w : WorkerState) :
    desiredGateStatusNat ham bm lrev lrf u a o w =
    desiredGateStatus {
      isOpen := io, isDraft := idr, sameRepoOwner := sro, baseMatches := bm,
      notProtectedHead := nph, hasAuthorModel := ham, remediateEnabled := re,
      lblReviewed := lrev, lblReviewFailed := lrf, lblRemediated := lrem,
      lblRemediationFailed := lremf,
      unanswered := CountClass.fromCount u,
      answeredUnresolved := CountClass.fromCount a,
      unaddressedOffDiff := CountClass.fromCount o,
      trustedReviewPosted := trp, worker := w
    } := by
  cases w <;> cases u <;> cases a <;> cases o <;>
    simp [desiredGateStatusNat, desiredGateStatus, CountClass.fromCount, CountClass.isPos]

/-- Stop labels absorb automation: once `(cross-reviewed ∧ cross-remediated)` or either
    failure stop label is present, automatic planning always returns `.skip`. -/
theorem stop_labels_block_automation (s : PrState)
    (h : (s.lblReviewed = true ∧ s.lblRemediated = true) ∨ s.lblReviewFailed = true ∨ s.lblRemediationFailed = true) :
    planAction s false = .skip := by
  unfold planAction
  cases hi : ineligible s <;>
    cases hlrf : s.lblReviewFailed <;>
    cases hlremf : s.lblRemediationFailed <;>
    cases hlrev : s.lblReviewed <;>
    cases hlrem : s.lblRemediated <;>
    simp_all

/-- Mutual exclusion: an in-flight worker blocks ALL daemon dispatches, including `fastFinish`. -/
theorem in_flight_blocks_all_daemon_dispatch (s : PrState) (h : s.worker ≠ .idle) :
    daemonDispatch s = .inFlightSkip := by
  cases hw : s.worker <;> simp_all [daemonDispatch]

/-- `SIGTERM` shutdown interruption never poisons durable stop labels or alters planned action. -/
theorem sigterm_never_poisons_stop_labels (s : PrState) :
    (step s .sigtermInterrupt).worker = .idle ∧
    (step s .sigtermInterrupt).lblReviewFailed = s.lblReviewFailed ∧
    (step s .sigtermInterrupt).lblRemediationFailed = s.lblRemediationFailed ∧
    planAction (step s .sigtermInterrupt) false = planAction s false := by
  rcases s with ⟨io, idr, sro, bm, nph, ham, re, lrev, lrf, lrem, lremf, u, a, o, trp, w⟩
  simp [step, planAction, ineligible]

/-- Starting a worker and receiving `SIGTERM` before completion recovers the exact pre-start
    dispatch decision on the next daemon poll (zero lost or poisoned PRs across restarts). -/
theorem sigterm_after_start_recovers_dispatch (s : PrState) (hw : s.worker = .idle) :
    daemonDispatch (step (step s .startReview) .sigtermInterrupt) = daemonDispatch s ∧
    daemonDispatch (step (step s .startRemediate) .sigtermInterrupt) = daemonDispatch s := by
  rcases s with ⟨io, idr, sro, bm, nph, ham, re, lrev, lrf, lrem, lremf, u, a, o, trp, w⟩
  simp only at hw
  subst hw
  constructor
  · cases hd : daemonDispatch ⟨io, idr, sro, bm, nph, ham, re, lrev, lrf, lrem, lremf, u, a, o, trp, .idle⟩ <;>
      simp [step, daemonDispatch, planAction, ineligible] at hd ⊢ <;> simp [hd]
  · cases hd : daemonDispatch ⟨io, idr, sro, bm, nph, ham, re, lrev, lrf, lrem, lremf, u, a, o, trp, .idle⟩ <;>
      simp [step, daemonDispatch, planAction, ineligible] at hd ⊢ <;> simp [hd]

/-- Autonomous potential is globally bounded by 2 (at most 1 review round + 1 remediation round). -/
theorem potential_le_two (s : PrState) : potential s ≤ 2 := by
  unfold potential
  cases ineligible s <;>
    cases s.lblReviewFailed <;>
    cases s.lblRemediationFailed <;>
    cases s.lblReviewed <;>
    cases s.lblRemediated <;>
    cases s.trustedReviewPosted <;>
    cases s.remediateEnabled <;>
    simp

/-- Zero potential characterizes idle non-actionable states. -/
theorem potential_eq_zero_iff_idleSkip (s : PrState) (hw : s.worker = .idle) :
    potential s = 0 ↔ daemonDispatch s = .idleSkip := by
  unfold potential daemonDispatch planAction
  simp only [hw]
  cases hi : ineligible s <;>
    cases hlrf : s.lblReviewFailed <;>
    cases hlremf : s.lblRemediationFailed <;>
    cases hlrev : s.lblReviewed <;>
    cases hlrem : s.lblRemediated <;>
    cases htrp : s.trustedReviewPosted <;>
    cases hre : s.remediateEnabled <;>
    cases hu : s.unanswered <;>
    cases ha : s.answeredUnresolved <;>
    cases ho : s.unaddressedOffDiff <;>
    simp

private theorem ineligible_preserved
    (s : PrState) (w : WorkerState) (lrev lrf lrem lremf trp : Bool) (u a o : CountClass) :
    ineligible { s with
      worker := w, lblReviewed := lrev, lblReviewFailed := lrf,
      lblRemediated := lrem, lblRemediationFailed := lremf,
      trustedReviewPosted := trp, unanswered := u,
      answeredUnresolved := a, unaddressedOffDiff := o } = ineligible s := rfl

private theorem dispatchReview_facts (s : PrState) (h : daemonDispatch s = .dispatchReview) :
    s.worker = .idle ∧
    ineligible s = false ∧
    s.lblReviewFailed = false ∧
    s.lblRemediationFailed = false ∧
    s.lblReviewed = false ∧
    s.trustedReviewPosted = false := by
  unfold daemonDispatch planAction at h
  cases hw : s.worker
  · simp only [hw] at h
    cases hi : ineligible s <;>
      cases hlrf : s.lblReviewFailed <;>
      cases hlremf : s.lblRemediationFailed <;>
      cases hlrev : s.lblReviewed <;>
      cases hlrem : s.lblRemediated <;>
      cases htrp : s.trustedReviewPosted <;>
      cases hre : s.remediateEnabled <;>
      cases hu : s.unanswered <;>
      cases ho : s.unaddressedOffDiff <;>
      simp_all
  · simp [hw] at h
  · simp [hw] at h

private theorem dispatchStage2_facts (s : PrState)
    (h : daemonDispatch s = .dispatchRemediate ∨ ∃ b, daemonDispatch s = .dispatchFastFinish b) :
    s.worker = .idle ∧
    ineligible s = false ∧
    s.lblReviewFailed = false ∧
    s.lblRemediationFailed = false ∧
    (s.lblReviewed && s.lblRemediated) = false ∧
    (!s.lblReviewed && !s.trustedReviewPosted) = false ∧
    s.remediateEnabled = true := by
  unfold daemonDispatch planAction at h
  cases hw : s.worker
  · simp only [hw] at h
    cases hi : ineligible s <;>
      cases hlrf : s.lblReviewFailed <;>
      cases hlremf : s.lblRemediationFailed <;>
      cases hlrev : s.lblReviewed <;>
      cases hlrem : s.lblRemediated <;>
      cases htrp : s.trustedReviewPosted <;>
      cases hre : s.remediateEnabled <;>
      cases hu : s.unanswered <;>
      cases ho : s.unaddressedOffDiff <;>
      simp_all
  · simp [hw] at h
  · simp [hw] at h

/-- Every autonomous Stage 1 and Stage 2 completion transition strictly decreases `potential s`,
    proving termination in at most 2 rounds with zero infinite ping-pong loops. -/
theorem autonomous_completions_strictly_decrease_potential (s : PrState) :
    (daemonDispatch s = .dispatchReview →
      potential (step (step s .startReview) .finishReviewZeroFindings) < potential s) ∧
    (∀ ip op, daemonDispatch s = .dispatchReview →
      potential (step (step s .startReview) (.finishReviewWithFindings ip op)) < potential s) ∧
    (daemonDispatch s = .dispatchReview →
      potential (step (step s .startReview) .failReview) < potential s) ∧
    (∀ b, daemonDispatch s = .dispatchFastFinish b →
      potential (step s .finishFast) < potential s) ∧
    (daemonDispatch s = .dispatchRemediate →
      potential (step (step s .startRemediate) .finishRemediate) < potential s) ∧
    (daemonDispatch s = .dispatchRemediate →
      potential (step (step s .startRemediate) .escalateRemediate) < potential s) := by
  refine ⟨?_, ?_, ?_, ?_, ?_, ?_⟩
  · intro hd
    obtain ⟨_, hi, hlrf, hlremf, hlrev, htrp⟩ := dispatchReview_facts s hd
    have hstep1 : step s .startReview = { s with worker := .reviewing } := by simp [step, hd]
    rw [hstep1]
    unfold step potential
    simp only [BEq.rfl, ↓reduceIte, ineligible_preserved, hi, hlrf, hlremf, hlrev, htrp]
    cases s.remediateEnabled <;> cases (!s.unanswered.isPos && !s.answeredUnresolved.isPos && !s.unaddressedOffDiff.isPos) <;> simp
  · intro ip op hd
    obtain ⟨_, hi, hlrf, hlremf, hlrev, htrp⟩ := dispatchReview_facts s hd
    have hstep1 : step s .startReview = { s with worker := .reviewing } := by simp [step, hd]
    rw [hstep1]
    unfold step potential
    simp only [BEq.rfl, ↓reduceIte, ineligible_preserved, hi, hlrf, hlremf, hlrev, htrp]
    cases s.remediateEnabled <;> simp
  · intro hd
    obtain ⟨_, hi, hlrf, hlremf, hlrev, htrp⟩ := dispatchReview_facts s hd
    have hstep1 : step s .startReview = { s with worker := .reviewing } := by simp [step, hd]
    rw [hstep1]
    unfold step potential
    change (if ineligible s = true then 0 else _) < _
    simp only [hi, hlrf, hlremf, hlrev, htrp]
    cases s.remediateEnabled <;> simp
  · intro b hd
    obtain ⟨_, hi, hlrf, hlremf, hboth, hneedrev, hre⟩ := dispatchStage2_facts s (.inr ⟨b, hd⟩)
    have hstep : step s .finishFast = { s with answeredUnresolved := .zero, lblReviewed := true, lblRemediated := true, lblRemediationFailed := false } := by
      simp [step, hd]
    rw [hstep]
    unfold potential
    change (if ineligible s = true then 0 else _) < _
    simp [hi, hlrf, hlremf, hboth, hneedrev, hre]
  · intro hd
    obtain ⟨_, hi, hlrf, hlremf, hboth, hneedrev, hre⟩ := dispatchStage2_facts s (.inl hd)
    have hstep1 : step s .startRemediate = { s with worker := .remediating } := by simp [step, hd]
    rw [hstep1]
    unfold step potential
    change (if ineligible s = true then 0 else _) < _
    simp [hi, hlrf, hlremf, hboth, hneedrev, hre]
  · intro hd
    obtain ⟨_, hi, hlrf, hlremf, hboth, hneedrev, hre⟩ := dispatchStage2_facts s (.inl hd)
    have hstep1 : step s .startRemediate = { s with worker := .remediating } := by simp [step, hd]
    rw [hstep1]
    unfold step potential
    change (if ineligible s = true then 0 else _) < _
    simp [hi, hlrf, hlremf, hboth, hneedrev, hre]

/-- Merge-gate status safety: `cross-review/threads == success` is impossible while a worker is
    active, when review failed, before a required cross-review ran, or while any inline or
    off-diff finding remains unresolved. -/
theorem gate_success_safety (s : PrState) (h : desiredGateStatus s = .success) :
    s.worker = .idle ∧
    s.lblReviewFailed = false ∧
    (s.hasAuthorModel = true → s.baseMatches = true → s.lblReviewed = true) ∧
    s.unanswered = .zero ∧
    s.answeredUnresolved = .zero ∧
    s.unaddressedOffDiff = .zero := by
  rcases s with ⟨io, idr, sro, bm, nph, ham, re, lrev, lrf, lrem, lremf, u, a, o, trp, w⟩
  cases w <;> cases lrf <;> cases ham <;> cases bm <;> cases lrev <;>
    cases u <;> cases a <;> cases o <;>
    simp_all [desiredGateStatus, CountClass.isPos]

/-- Manual resolution liveness (PR #21 regression guarantee): even if automated Stage 2
    escalated (`lblRemediationFailed = true`), once Stage 1 review succeeded and all inline
    and off-diff findings are resolved, `desiredGateStatus` evaluates to `.success`. -/
theorem manual_resolution_achieves_green_even_after_escalation (s : PrState)
    (hRev : s.lblReviewed = true) (hNoRevFail : s.lblReviewFailed = false) :
    desiredGateStatus (step s .manualResolveAll) = .success := by
  rcases s with ⟨io, idr, sro, bm, nph, ham, re, lrev, lrf, lrem, lremf, u, a, o, trp, w⟩
  simp only at hRev hNoRevFail
  subst hRev hNoRevFail
  simp [step, desiredGateStatus, CountClass.isPos]

/-- Hub autonomous merge gate is strictly stronger than `desiredGateStatus = .success`:
    for any idle cross-reviewed PR with zero off-diff findings, `hubMergeAllowed s false = true`
    guarantees `cross-reviewed`, `cross-remediated`, zero failure labels, and green gate status. -/
theorem hub_merge_implies_gate_success_and_clean_labels (s : PrState)
    (hw : s.worker = .idle)
    (hod : s.unaddressedOffDiff = .zero)
    (hcr : s.hasAuthorModel = true ∨ s.lblReviewed = true)
    (hm : hubMergeAllowed s false = true) :
    desiredGateStatus s = .success ∧
    s.lblReviewed = true ∧
    s.lblRemediated = true ∧
    s.lblReviewFailed = false ∧
    s.lblRemediationFailed = false := by
  rcases s with ⟨io, idr, sro, bm, nph, ham, re, lrev, lrf, lrem, lremf, u, a, o, trp, w⟩
  simp only at hw hod hcr
  subst hw hod
  cases io <;> cases idr <;> cases bm <;> cases ham <;> cases lrev <;>
    cases lrf <;> cases lrem <;> cases lremf <;> cases u <;> cases a <;>
    simp_all [hubMergeAllowed, desiredGateStatus, CountClass.isPos]

/-- Stage 2 completion (both full remediation and fast-finish) heals any missing Stage 1
    `cross-reviewed` label, sets `cross-remediated`, clears `cross-review/threads` to `.success`,
    and reaches a terminal `.idleSkip` state. -/
theorem stage2_completion_achieves_ready_and_green (s : PrState) :
    (daemonDispatch s = .dispatchRemediate →
      let s' := step (step s .startRemediate) .finishRemediate
      s'.lblReviewed = true ∧ s'.lblRemediated = true ∧
      desiredGateStatus s' = .success ∧ daemonDispatch s' = .idleSkip) ∧
    (∀ b, daemonDispatch s = .dispatchFastFinish b →
      let s' := step s .finishFast
      s'.lblReviewed = true ∧ s'.lblRemediated = true ∧
      desiredGateStatus s' = .success ∧ daemonDispatch s' = .idleSkip) := by
  constructor
  · intro hd
    obtain ⟨_, _, hlrf, _, _, _, _⟩ := dispatchStage2_facts s (.inl hd)
    have hstep1 : step s .startRemediate = { s with worker := .remediating } := by simp [step, hd]
    dsimp only
    rw [hstep1]
    simp [step, desiredGateStatus, daemonDispatch, planAction, hlrf, CountClass.isPos]
  · intro b hd
    have hzero : s.unanswered = .zero ∧ s.unaddressedOffDiff = .zero := by
      unfold daemonDispatch planAction at hd
      cases hw : s.worker
      · simp only [hw] at hd
        cases hi : ineligible s <;> cases hlrf : s.lblReviewFailed <;>
          cases hlremf : s.lblRemediationFailed <;> cases hlrev : s.lblReviewed <;>
          cases hlrem : s.lblRemediated <;> cases htrp : s.trustedReviewPosted <;>
          cases hre : s.remediateEnabled <;> cases hu : s.unanswered <;>
          cases ho : s.unaddressedOffDiff <;> simp_all
      · simp [hw] at hd
      · simp [hw] at hd
    obtain ⟨hw, _, hlrf, _, _, _, _⟩ := dispatchStage2_facts s (.inr ⟨b, hd⟩)
    obtain ⟨hu, ho⟩ := hzero
    have hstep : step s .finishFast = { s with answeredUnresolved := .zero, lblReviewed := true, lblRemediated := true, lblRemediationFailed := false } := by
      simp [step, hd]
    dsimp only
    rw [hstep]
    simp [desiredGateStatus, daemonDispatch, planAction, hw, hlrf, hu, ho, CountClass.isPos]

end CrossReviewSpec
