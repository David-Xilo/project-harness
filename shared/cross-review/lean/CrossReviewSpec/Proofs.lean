import CrossReviewSpec.Spec

namespace CrossReviewSpec

theorem countClass_fromCount_isPos (n : Nat) :
    (CountClass.fromCount n).isPos = (n != 0) := by
  cases n <;> rfl

/-- Quotient bisimulation for `planAction` over arbitrary `Nat` counts and raw CodeQL flags. -/
theorem planActionNat_eq_quotient
    (isOpen isDraft sameRepoSafeHead baseMatches hasAuthorModel : Bool)
    (lblReviewed lblReviewFailed lblStage2Stop touchesProtected findingsTouchProtected trustedReviewPosted : Bool)
    (codeqlPending codeqlFailing : Bool)
    (u o : Nat) (w : WorkerState) (allowFailed remediateEnabled : Bool) :
    planActionNat isOpen isDraft sameRepoSafeHead baseMatches hasAuthorModel
      lblReviewed lblReviewFailed lblStage2Stop touchesProtected findingsTouchProtected trustedReviewPosted
      codeqlPending codeqlFailing u o allowFailed remediateEnabled =
    planAction {
      isOpen, isDraft, sameRepoSafeHead, baseMatches, hasAuthorModel,
      lblReviewed, lblReviewFailed, lblStage2Stop, touchesProtected, findingsTouchProtected,
      unresolvedThreads := CountClass.fromCount u,
      unaddressedOffDiff := CountClass.fromCount o,
      codeql := CodeqlStatus.ofFlags codeqlPending codeqlFailing,
      trustedReviewPosted, worker := w
    } allowFailed remediateEnabled := by
  cases codeqlPending <;> cases codeqlFailing <;> cases u <;> cases o <;>
    simp [planActionNat, planAction, ineligible, hasFindings,
      CountClass.fromCount, CountClass.isPos, CodeqlStatus.ofFlags]

/-- Quotient bisimulation for `desiredGateStatus` over arbitrary `Nat` counts. -/
theorem desiredGateStatusNat_eq_quotient
    (io idr srsh bm ham lrev lrf ls2 tp ftp trp : Bool)
    (cq : CodeqlStatus) (u o : Nat) (w : WorkerState) :
    desiredGateStatusNat ham bm lrev lrf trp u o w =
    desiredGateStatus {
      isOpen := io, isDraft := idr, sameRepoSafeHead := srsh, baseMatches := bm,
      hasAuthorModel := ham, lblReviewed := lrev, lblReviewFailed := lrf,
      lblStage2Stop := ls2, touchesProtected := tp, findingsTouchProtected := ftp,
      unresolvedThreads := CountClass.fromCount u,
      unaddressedOffDiff := CountClass.fromCount o,
      codeql := cq, trustedReviewPosted := trp, worker := w
    } := by
  cases w <;> cases u <;> cases o <;>
    simp [desiredGateStatusNat, desiredGateStatus, CountClass.fromCount, CountClass.isPos]

/-- Stop labels absorb automation: `cross-review-failed` stops all stages, and once
    `cross-reviewed` is accompanied by either Stage-2 stop label (`cross-remediated` or
    `cross-remediation-failed`) — or when remediation is disabled — planning returns `.skip`. -/
theorem stop_labels_block_automation (s : PrState) (re : Bool)
    (h : s.lblReviewFailed = true ∨ (s.lblReviewed = true ∧ (re = false ∨ s.lblStage2Stop = true))) :
    planAction s false re = .skip := by
  unfold planAction
  cases hi : ineligible s <;> cases hlrf : s.lblReviewFailed <;>
    cases hlrev : s.lblReviewed <;> cases hls2 : s.lblStage2Stop <;>
    cases re <;> simp_all

/-- Pending CodeQL analysis parks Stage 2 before spending the single remediation pass. -/
theorem codeql_pending_waits_before_stage2 (s : PrState) (af re : Bool)
    (hlrev : s.lblReviewed = true) (hp : s.codeql = .pending) :
    planAction s af re = .skip := by
  unfold planAction
  cases hi : ineligible s <;> cases af <;> cases hlrf : s.lblReviewFailed <;>
    cases re <;> cases htrp : s.trustedReviewPosted <;> cases hls2 : s.lblStage2Stop <;>
    simp_all

/-- Findings targeting protected paths can NEVER invoke an autonomous remediation agent. -/
theorem protected_paths_block_remediation (s : PrState) (af re : Bool)
    (hp : s.findingsTouchProtected = true) :
    planAction s af re ≠ .remediate := by
  unfold planAction
  cases hi : ineligible s <;> cases af <;> cases hlrf : s.lblReviewFailed <;>
    cases hlrev : s.lblReviewed <;> cases re <;> cases htrp : s.trustedReviewPosted <;>
    cases hls2 : s.lblStage2Stop <;> cases hcq : s.codeql <;> cases hf : hasFindings s <;> simp_all

/-- Autonomous hub merge always rejects PRs whose diff touches a protected path,
    even when findings are non-protected and Stage 2 is permitted to fix non-protected files. -/
theorem hub_merge_rejects_protected_diff (s : PrState) (allowUnreviewed : Bool)
    (hp : s.touchesProtected = true) :
    hubMergeAllowed s allowUnreviewed = false := by
  rcases s with ⟨io, idr, srsh, bm, ham, lrev, lrf, ls2, tp, ftp, u, o, cq, trp, w⟩
  simp only at hp
  subst hp
  cases io <;> cases idr <;> cases bm <;> simp [hubMergeAllowed]

/-- When a reviewed PR touches a protected file in its diff but none of the findings target
    protected paths, Stage 2 plans `.remediate` while hub auto-merge remains blocked. -/
theorem protected_diff_allows_remediation_when_findings_clean (s : PrState)
    (hi : ineligible s = false)
    (hlrf : s.lblReviewFailed = false)
    (hlrev : s.lblReviewed = true)
    (htrp : s.trustedReviewPosted = true)
    (hls2 : s.lblStage2Stop = false)
    (hcq : s.codeql ≠ .pending)
    (hf : hasFindings s = true)
    (htp : s.touchesProtected = true)
    (hftp : s.findingsTouchProtected = false) :
    planAction s false true = .remediate ∧ hubMergeAllowed s false = false := by
  constructor
  · unfold planAction
    cases hc : s.codeql <;> simp_all
  · exact hub_merge_rejects_protected_diff s false htp

/-- Mutual exclusion: an in-flight review or remediation blocks duplicate daemon dispatch. -/
theorem in_flight_blocks_daemon_dispatch (s : PrState) (re : Bool) (h : s.worker ≠ .idle) :
    daemonDispatch s re = .inFlightSkip := by
  cases hw : s.worker <;> simp_all [daemonDispatch]

/-- `SIGTERM` shutdown interruption never poisons stop labels or alters planned action. -/
theorem sigterm_never_poisons_stop_labels (s : PrState) (re : Bool) :
    (step s .sigtermInterrupt).worker = .idle ∧
    (step s .sigtermInterrupt).lblReviewFailed = s.lblReviewFailed ∧
    (step s .sigtermInterrupt).lblReviewed = s.lblReviewed ∧
    (step s .sigtermInterrupt).lblStage2Stop = s.lblStage2Stop ∧
    planAction (step s .sigtermInterrupt) false re = planAction s false re := by
  rcases s with ⟨io, idr, srsh, bm, ham, lrev, lrf, ls2, tp, ftp, u, o, cq, trp, w⟩
  exact ⟨rfl, rfl, rfl, rfl, rfl⟩

/-- Starting a review or remediation and receiving `SIGTERM` before completion recovers the exact
    pre-start dispatch decision on the next daemon poll (zero lost or poisoned PRs across restarts). -/
theorem sigterm_after_start_recovers_dispatch (s : PrState) (re : Bool) (hw : s.worker = .idle) :
    daemonDispatch (step (step s (.startReview re)) .sigtermInterrupt) re = daemonDispatch s re ∧
    daemonDispatch (step (step s .startRemediate) .sigtermInterrupt) true = daemonDispatch s true := by
  rcases s with ⟨io, idr, srsh, bm, ham, lrev, lrf, ls2, tp, ftp, u, o, cq, trp, w⟩
  simp only at hw
  subst hw
  constructor
  · cases hd : daemonDispatch ⟨io, idr, srsh, bm, ham, lrev, lrf, ls2, tp, ftp, u, o, cq, trp, .idle⟩ re <;>
      simp [step, daemonDispatch, planAction, ineligible, hasFindings] at hd ⊢ <;> simp [hd]
  · cases hd : daemonDispatch ⟨io, idr, srsh, bm, ham, lrev, lrf, ls2, tp, ftp, u, o, cq, trp, .idle⟩ true <;>
      simp [step, daemonDispatch, planAction, ineligible, hasFindings] at hd ⊢ <;> simp [hd]

/-- Autonomous potential is globally bounded by 2 (at most 1 Stage-1 review + 1 Stage-2 remediation). -/
theorem potential_le_two (s : PrState) (re : Bool) : potential s re ≤ 2 := by
  unfold potential
  cases (ineligible s || s.lblReviewFailed) <;> cases s.lblReviewed <;> cases re <;>
    cases s.trustedReviewPosted <;> cases s.lblStage2Stop <;> cases s.codeql <;>
    cases hasFindings s <;> simp

/-- Zero potential characterizes idle non-actionable states. -/
theorem potential_eq_zero_iff_idleSkip (s : PrState) (re : Bool) (hw : s.worker = .idle) :
    potential s re = 0 ↔ daemonDispatch s re = .idleSkip := by
  unfold potential daemonDispatch planAction
  simp only [hw]
  cases hi : ineligible s <;> cases hlrf : s.lblReviewFailed <;>
    cases hlrev : s.lblReviewed <;> cases re <;>
    cases htrp : s.trustedReviewPosted <;> cases hls2 : s.lblStage2Stop <;>
    cases hcq : s.codeql <;> cases hf : hasFindings s <;> cases hftp : s.findingsTouchProtected <;> simp

private theorem dispatchReview_facts (s : PrState) (re : Bool) (h : daemonDispatch s re = .dispatchReview) :
    s.worker = .idle ∧
    ineligible s = false ∧
    s.lblReviewFailed = false ∧
    s.lblReviewed = false := by
  unfold daemonDispatch planAction at h
  cases hw : s.worker
  · simp only [hw] at h
    cases hi : ineligible s <;> cases hlrf : s.lblReviewFailed <;>
      cases hlrev : s.lblReviewed <;> cases re <;>
      cases htrp : s.trustedReviewPosted <;> cases hls2 : s.lblStage2Stop <;>
      cases hcq : s.codeql <;> cases hf : hasFindings s <;> cases hftp : s.findingsTouchProtected <;> simp_all
  · simp [hw] at h
  · simp [hw] at h

private theorem dispatchRemediate_facts (s : PrState) (h : daemonDispatch s true = .dispatchRemediate) :
    s.worker = .idle ∧
    ineligible s = false ∧
    s.lblReviewFailed = false ∧
    s.lblReviewed = true ∧
    s.trustedReviewPosted = true ∧
    s.lblStage2Stop = false ∧
    s.findingsTouchProtected = false ∧
    s.codeql ≠ .pending ∧
    hasFindings s = true := by
  unfold daemonDispatch planAction at h
  cases hw : s.worker
  · simp only [hw] at h
    cases hi : ineligible s <;> cases hlrf : s.lblReviewFailed <;>
      cases hlrev : s.lblReviewed <;> cases htrp : s.trustedReviewPosted <;>
      cases hls2 : s.lblStage2Stop <;> cases hcq : s.codeql <;>
      cases hf : hasFindings s <;> cases hftp : s.findingsTouchProtected <;> simp_all
  · simp [hw] at h
  · simp [hw] at h

private theorem dispatchEscalate_facts (s : PrState) (h : daemonDispatch s true = .dispatchEscalateProtected) :
    s.worker = .idle ∧
    ineligible s = false ∧
    s.lblReviewFailed = false ∧
    s.lblReviewed = true ∧
    s.trustedReviewPosted = true ∧
    s.lblStage2Stop = false ∧
    s.findingsTouchProtected = true ∧
    s.codeql ≠ .pending ∧
    hasFindings s = true := by
  unfold daemonDispatch planAction at h
  cases hw : s.worker
  · simp only [hw] at h
    cases hi : ineligible s <;> cases hlrf : s.lblReviewFailed <;>
      cases hlrev : s.lblReviewed <;> cases htrp : s.trustedReviewPosted <;>
      cases hls2 : s.lblStage2Stop <;> cases hcq : s.codeql <;>
      cases hf : hasFindings s <;> cases hftp : s.findingsTouchProtected <;> simp_all
  · simp [hw] at h
  · simp [hw] at h

/-- Every Stage-1 completion strictly decreases `potential` (guaranteeing at most 1 review round). -/
theorem stage1_completions_strictly_decrease_potential (s : PrState) (re : Bool)
    (hd : daemonDispatch s re = .dispatchReview) :
    potential (step (step s (.startReview re)) .finishReviewZeroFindings) re < potential s re ∧
    (∀ ip op, potential (step (step s (.startReview re)) (.finishReviewWithFindings ip op)) re < potential s re) ∧
    (s.trustedReviewPosted = true → potential (step (step s (.startReview re)) .healAlreadyPosted) re < potential s re) ∧
    potential (step (step s (.startReview re)) .failReview) re < potential s re := by
  obtain ⟨_, hi, hlrf, hlrev⟩ := dispatchReview_facts s re hd
  have hstep1 : step s (.startReview re) = { s with worker := .reviewing } := by simp [step, hd]
  simp only [ineligible] at hi
  refine ⟨?_, ?_, ?_, ?_⟩
  · rw [hstep1]
    cases re
    · simp [step, potential, ineligible, hi, hlrf, hlrev]
    · cases s.lblStage2Stop <;> cases s.unresolvedThreads <;> cases s.unaddressedOffDiff <;> cases s.codeql <;>
        simp [step, potential, ineligible, hasFindings, CountClass.isPos, hi, hlrf, hlrev]
  · intro ip op
    rw [hstep1]
    cases re
    · simp [step, potential, ineligible, hi, hlrf, hlrev]
    · cases ip <;> cases op <;> cases s.lblStage2Stop <;>
        cases s.unresolvedThreads <;> cases s.unaddressedOffDiff <;> cases s.codeql <;>
        simp [step, potential, ineligible, hasFindings, CountClass.isPos, hi, hlrf, hlrev]
  · intro htrp
    rw [hstep1]
    cases re
    · simp [step, potential, ineligible, hi, hlrf, hlrev, htrp]
    · cases s.lblStage2Stop <;> cases s.unresolvedThreads <;> cases s.unaddressedOffDiff <;> cases s.codeql <;>
        simp [step, potential, ineligible, hasFindings, CountClass.isPos, hi, hlrf, hlrev, htrp]
  · rw [hstep1]
    cases re <;> simp [step, potential, ineligible, hi, hlrf, hlrev]

/-- Every Stage-2 remediation or protected-path escalation strictly drops `potential` from `1` to `0`,
    proving single-pass Stage-2 termination with zero remediation loops. -/
theorem stage2_completions_strictly_decrease_potential (s : PrState) :
    (daemonDispatch s true = .dispatchRemediate →
      potential (step (step s .startRemediate) .finishRemediate) true < potential s true ∧
      potential (step (step s .startRemediate) .failRemediate) true < potential s true) ∧
    (daemonDispatch s true = .dispatchEscalateProtected →
      potential (step s .escalateProtected) true < potential s true) := by
  constructor
  · intro hd
    obtain ⟨_, hi, hlrf, hlrev, htrp, hls2, _, hcq, hf⟩ := dispatchRemediate_facts s hd
    have hstep1 : step s .startRemediate = { s with worker := .remediating } := by simp [step, hd]
    simp only [ineligible] at hi
    simp only [hasFindings] at hf
    have hcqNe : (s.codeql != .pending) = true := by cases h : s.codeql <;> simp_all
    constructor
    · rw [hstep1]
      simp [step, potential, ineligible, hasFindings, hi, hlrf, hlrev, htrp, hls2, hcqNe, hf]
    · rw [hstep1]
      simp [step, potential, ineligible, hasFindings, hi, hlrf, hlrev, htrp, hls2, hcqNe, hf]
  · intro hd
    obtain ⟨_, hi, hlrf, hlrev, htrp, hls2, _, hcq, hf⟩ := dispatchEscalate_facts s hd
    simp only [ineligible] at hi
    simp only [hasFindings] at hf
    have hcqNe : (s.codeql != .pending) = true := by cases h : s.codeql <;> simp_all
    simp [step, hd, potential, ineligible, hasFindings, hi, hlrf, hlrev, htrp, hls2, hcqNe, hf]

/-- Clean zero-finding review immediately achieves `.success` on a PR with no prior findings or failing CodeQL. -/
theorem zero_finding_review_achieves_green (s : PrState) (re : Bool)
    (hd : daemonDispatch s re = .dispatchReview)
    (hu : s.unresolvedThreads = .zero)
    (ho : s.unaddressedOffDiff = .zero)
    (hc : s.codeql = .clean) :
    let s' := step (step s (.startReview re)) .finishReviewZeroFindings
    s'.lblReviewed = true ∧ desiredGateStatus s' = .success ∧ daemonDispatch s' re = .idleSkip := by
  have hstep1 : step s (.startReview re) = { s with worker := .reviewing } := by simp [step, hd]
  dsimp only
  rw [hstep1]
  simp [step, desiredGateStatus, daemonDispatch, planAction, hasFindings, hu, ho, hc, CountClass.isPos]

/-- Successful Stage-2 remediation immediately achieves `.success` and halts further automation. -/
theorem successful_remediation_achieves_green (s : PrState)
    (hd : daemonDispatch s true = .dispatchRemediate) :
    let s' := step (step s .startRemediate) .finishRemediate
    s'.lblStage2Stop = true ∧ desiredGateStatus s' = .success ∧ daemonDispatch s' true = .idleSkip := by
  obtain ⟨_, _, hlrf, hlrev, htrp, _, _, _, _⟩ := dispatchRemediate_facts s hd
  have hstep1 : step s .startRemediate = { s with worker := .remediating } := by simp [step, hd]
  dsimp only
  rw [hstep1]
  simp [step, desiredGateStatus, daemonDispatch, planAction, hlrf, hlrev, htrp, CountClass.isPos]

/-- Merge-gate status safety: `cross-review/threads == success` is impossible while a worker is
    active, when review failed, before a required cross-review ran, when `cross-reviewed` is set
    with zero trusted reviews posted, or while any inline or off-diff finding remains unresolved. -/
theorem gate_success_safety (s : PrState) (h : desiredGateStatus s = .success) :
    s.worker = .idle ∧
    s.lblReviewFailed = false ∧
    (s.hasAuthorModel = true → s.baseMatches = true → s.lblReviewed = true ∧ s.trustedReviewPosted = true) ∧
    s.unresolvedThreads = .zero ∧
    s.unaddressedOffDiff = .zero := by
  rcases s with ⟨io, idr, srsh, bm, ham, lrev, lrf, ls2, tp, ftp, u, o, cq, trp, w⟩
  cases w <;> cases lrf <;> cases ham <;> cases bm <;> cases lrev <;> cases trp <;>
    cases u <;> cases o <;>
    simp_all [desiredGateStatus, CountClass.isPos]

/-- A `cross-reviewed` label without a trusted posted review can never pass the status gate. -/
theorem empty_label_never_passes_gate (s : PrState)
    (hw : s.worker = .idle)
    (ham : s.hasAuthorModel = true)
    (hbm : s.baseMatches = true)
    (hNoRev : s.trustedReviewPosted = false) :
    desiredGateStatus s ≠ .success := by
  rcases s with ⟨io, idr, srsh, bm, ham', lrev, lrf, ls2, tp, ftp, u, o, cq, trp, w⟩
  simp only at hw ham hbm hNoRev
  subst hw ham hbm hNoRev
  cases lrf <;> cases lrev <;> cases u <;> cases o <;>
    simp [desiredGateStatus]

/-- Resolution liveness: once Stage 1 review succeeded (`lblReviewed = true`, `lblReviewFailed = false`)
    and a trusted review was actually posted when required, resolving all inline and off-diff findings
    guarantees `desiredGateStatus = .success`. -/
theorem resolution_achieves_green (s : PrState)
    (hRev : s.lblReviewed = true)
    (hNoFail : s.lblReviewFailed = false)
    (hPosted : s.hasAuthorModel = true → s.baseMatches = true → s.trustedReviewPosted = true) :
    desiredGateStatus (step s .resolveAllFindings) = .success := by
  rcases s with ⟨io, idr, srsh, bm, ham, lrev, lrf, ls2, tp, ftp, u, o, cq, trp, w⟩
  simp only at hRev hNoFail hPosted
  subst hRev hNoFail
  cases ham <;> cases bm <;> cases trp <;>
    simp_all [step, desiredGateStatus, CountClass.isPos]

/-- Hub autonomous merge gate is unconditionally at least as strong as `desiredGateStatus = .success`
    on idle PRs (guaranteeing no protected paths, clean CodeQL/external checks, a real posted review
    for `Author-model:` PRs, zero unresolved inline threads, and zero unaddressed off-diff findings). -/
theorem hub_merge_implies_gate_success_and_clean_labels (s : PrState)
    (hw : s.worker = .idle)
    (hcr : s.hasAuthorModel = true ∨ s.lblReviewed = true)
    (hm : hubMergeAllowed s false = true) :
    desiredGateStatus s = .success ∧
    s.touchesProtected = false ∧
    s.codeql = .clean ∧
    s.lblReviewed = true ∧
    (s.hasAuthorModel = true → s.trustedReviewPosted = true) ∧
    s.lblReviewFailed = false ∧
    s.unresolvedThreads = .zero ∧
    s.unaddressedOffDiff = .zero := by
  rcases s with ⟨io, idr, srsh, bm, ham, lrev, lrf, ls2, tp, ftp, u, o, cq, trp, w⟩
  simp only at hw hcr
  subst hw
  cases io <;> cases idr <;> cases bm <;> cases ham <;> cases lrev <;>
    cases lrf <;> cases tp <;> cases cq <;> cases trp <;> cases u <;> cases o <;>
    simp_all [hubMergeAllowed, desiredGateStatus, CountClass.isPos]

/-- Autonomous hub merge always rejects PRs with failing or pending CodeQL/external checks. -/
theorem hub_merge_rejects_unclean_codeql (s : PrState) (allowUnreviewed : Bool)
    (hUnclean : s.codeql ≠ .clean) :
    hubMergeAllowed s allowUnreviewed = false := by
  rcases s with ⟨io, idr, srsh, bm, ham, lrev, lrf, ls2, tp, ftp, u, o, cq, trp, w⟩
  cases cq <;> simp_all [hubMergeAllowed]

/-- Autonomous hub merge always rejects `Author-model:` PRs with no trusted posted review,
    even when `cross-reviewed` is present and unresolved counts are zero. -/
theorem hub_merge_rejects_empty_label (s : PrState)
    (ham : s.hasAuthorModel = true)
    (hNoRev : s.trustedReviewPosted = false) :
    hubMergeAllowed s false = false := by
  rcases s with ⟨io, idr, srsh, bm, ham', lrev, lrf, ls2, tp, ftp, u, o, cq, trp, w⟩
  simp only at ham hNoRev
  subst ham hNoRev
  cases io <;> cases idr <;> cases bm <;> cases lrev <;> cases lrf <;>
    cases tp <;> cases cq <;> cases u <;> cases o <;>
    simp [hubMergeAllowed, CountClass.isPos]

end CrossReviewSpec
