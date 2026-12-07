import CrossReviewSpec.Spec

namespace CrossReviewSpec

theorem countClass_fromCount_isPos (n : Nat) :
    (CountClass.fromCount n).isPos = (n != 0) := by
  cases n <;> rfl

/-- Quotient bisimulation for `planAction` over arbitrary `Nat` counts. -/
theorem planActionNat_eq_quotient
    (isOpen isDraft sameRepoOwner baseMatches notProtectedHead hasAuthorModel : Bool)
    (lblReviewed lblReviewFailed trustedReviewPosted : Bool)
    (u o : Nat) (w : WorkerState) (allowFailed : Bool) :
    planActionNat isOpen isDraft sameRepoOwner baseMatches notProtectedHead hasAuthorModel
      lblReviewed lblReviewFailed trustedReviewPosted u o allowFailed =
    planAction {
      isOpen, isDraft, sameRepoOwner, baseMatches, notProtectedHead, hasAuthorModel,
      lblReviewed, lblReviewFailed,
      unresolvedThreads := CountClass.fromCount u,
      unaddressedOffDiff := CountClass.fromCount o,
      trustedReviewPosted, worker := w
    } allowFailed := by
  simp [planActionNat, planAction, ineligible]

/-- Quotient bisimulation for `desiredGateStatus` over arbitrary `Nat` counts. -/
theorem desiredGateStatusNat_eq_quotient
    (io idr sro bm nph ham lrev lrf trp : Bool)
    (u o : Nat) (w : WorkerState) :
    desiredGateStatusNat ham bm lrev lrf trp u o w =
    desiredGateStatus {
      isOpen := io, isDraft := idr, sameRepoOwner := sro, baseMatches := bm,
      notProtectedHead := nph, hasAuthorModel := ham,
      lblReviewed := lrev, lblReviewFailed := lrf,
      unresolvedThreads := CountClass.fromCount u,
      unaddressedOffDiff := CountClass.fromCount o,
      trustedReviewPosted := trp, worker := w
    } := by
  cases w <;> cases u <;> cases o <;>
    simp [desiredGateStatusNat, desiredGateStatus, CountClass.fromCount, CountClass.isPos]

/-- Stop labels absorb automation: once `cross-reviewed` or `cross-review-failed` is present,
    automatic planning always returns `.skip`. -/
theorem stop_labels_block_automation (s : PrState)
    (h : s.lblReviewed = true ∨ s.lblReviewFailed = true) :
    planAction s false = .skip := by
  unfold planAction
  cases hi : ineligible s <;> cases hlrf : s.lblReviewFailed <;> cases hlrev : s.lblReviewed <;> simp_all

/-- Mutual exclusion: an in-flight review blocks duplicate daemon dispatch. -/
theorem in_flight_blocks_daemon_dispatch (s : PrState) (h : s.worker ≠ .idle) :
    daemonDispatch s = .inFlightSkip := by
  cases hw : s.worker <;> simp_all [daemonDispatch]

/-- `SIGTERM` shutdown interruption never poisons `cross-review-failed` or alters planned action. -/
theorem sigterm_never_poisons_stop_labels (s : PrState) :
    (step s .sigtermInterrupt).worker = .idle ∧
    (step s .sigtermInterrupt).lblReviewFailed = s.lblReviewFailed ∧
    (step s .sigtermInterrupt).lblReviewed = s.lblReviewed ∧
    planAction (step s .sigtermInterrupt) false = planAction s false := by
  rcases s with ⟨io, idr, sro, bm, nph, ham, lrev, lrf, u, o, trp, w⟩
  exact ⟨rfl, rfl, rfl, rfl⟩

/-- Starting a review and receiving `SIGTERM` before completion recovers the exact pre-start
    dispatch decision on the next daemon poll (zero lost or poisoned PRs across restarts). -/
theorem sigterm_after_start_recovers_dispatch (s : PrState) (hw : s.worker = .idle) :
    daemonDispatch (step (step s .startReview) .sigtermInterrupt) = daemonDispatch s := by
  rcases s with ⟨io, idr, sro, bm, nph, ham, lrev, lrf, u, o, trp, w⟩
  simp only at hw
  subst hw
  cases hd : daemonDispatch ⟨io, idr, sro, bm, nph, ham, lrev, lrf, u, o, trp, .idle⟩ <;>
    simp [step, daemonDispatch, planAction, ineligible] at hd ⊢ <;> simp [hd]

/-- Autonomous potential is globally bounded by 1 (strictly at most 1 review round per PR). -/
theorem potential_le_one (s : PrState) : potential s ≤ 1 := by
  unfold potential
  cases (ineligible s || s.lblReviewFailed || s.lblReviewed) <;> simp

/-- Zero potential characterizes idle non-actionable states. -/
theorem potential_eq_zero_iff_idleSkip (s : PrState) (hw : s.worker = .idle) :
    potential s = 0 ↔ daemonDispatch s = .idleSkip := by
  unfold potential daemonDispatch planAction
  simp only [hw]
  cases hi : ineligible s <;> cases hlrf : s.lblReviewFailed <;>
    cases hlrev : s.lblReviewed <;> cases htrp : s.trustedReviewPosted <;> simp

private theorem dispatchReview_facts (s : PrState) (h : daemonDispatch s = .dispatchReview) :
    s.worker = .idle ∧
    ineligible s = false ∧
    s.lblReviewFailed = false ∧
    s.lblReviewed = false := by
  unfold daemonDispatch planAction at h
  cases hw : s.worker
  · simp only [hw] at h
    cases hi : ineligible s <;> cases hlrf : s.lblReviewFailed <;>
      cases hlrev : s.lblReviewed <;> cases htrp : s.trustedReviewPosted <;> simp_all
  · simp [hw] at h

/-- Every autonomous completion transition strictly drops `potential s` from `1` to `0`,
    proving single-round termination with zero re-review loops. -/
theorem autonomous_completions_strictly_decrease_potential (s : PrState)
    (hd : daemonDispatch s = .dispatchReview) :
    potential (step (step s .startReview) .finishReviewZeroFindings) < potential s ∧
    (∀ ip op, potential (step (step s .startReview) (.finishReviewWithFindings ip op)) < potential s) ∧
    (s.trustedReviewPosted = true → potential (step (step s .startReview) .healAlreadyPosted) < potential s) ∧
    potential (step (step s .startReview) .failReview) < potential s := by
  obtain ⟨_, hi, hlrf, hlrev⟩ := dispatchReview_facts s hd
  have hstep1 : step s .startReview = { s with worker := .reviewing } := by simp [step, hd]
  refine ⟨?_, ?_, ?_, ?_⟩
  · rw [hstep1]
    unfold step potential
    change (if (ineligible s || false || true) = true then 0 else 1) < _
    simp [hi, hlrf, hlrev]
  · intro ip op
    rw [hstep1]
    unfold step potential
    change (if (ineligible s || false || true) = true then 0 else 1) < _
    simp [hi, hlrf, hlrev]
  · intro htrp
    rw [hstep1]
    unfold step potential
    simp only [BEq.rfl, htrp, Bool.true_and, ↓reduceIte]
    change (if (ineligible s || false || true) = true then 0 else 1) < _
    simp [hi, hlrf, hlrev]
  · rw [hstep1]
    unfold step potential
    change (if (ineligible s || true || s.lblReviewed) = true then 0 else 1) < _
    simp [hi, hlrf, hlrev]

/-- Clean zero-finding review immediately achieves `.success` on a PR with no prior unresolved threads. -/
theorem zero_finding_review_achieves_green (s : PrState)
    (hd : daemonDispatch s = .dispatchReview)
    (hu : s.unresolvedThreads = .zero)
    (ho : s.unaddressedOffDiff = .zero) :
    let s' := step (step s .startReview) .finishReviewZeroFindings
    s'.lblReviewed = true ∧ desiredGateStatus s' = .success ∧ daemonDispatch s' = .idleSkip := by
  have hstep1 : step s .startReview = { s with worker := .reviewing } := by simp [step, hd]
  dsimp only
  rw [hstep1]
  simp [step, desiredGateStatus, daemonDispatch, planAction, hu, ho, CountClass.isPos]

/-- Merge-gate status safety: `cross-review/threads == success` is impossible while a worker is
    active, when review failed, before a required cross-review ran, when `cross-reviewed` is set
    with zero trusted reviews posted, or while any inline or off-diff finding remains unresolved. -/
theorem gate_success_safety (s : PrState) (h : desiredGateStatus s = .success) :
    s.worker = .idle ∧
    s.lblReviewFailed = false ∧
    (s.hasAuthorModel = true → s.baseMatches = true → s.lblReviewed = true ∧ s.trustedReviewPosted = true) ∧
    s.unresolvedThreads = .zero ∧
    s.unaddressedOffDiff = .zero := by
  rcases s with ⟨io, idr, sro, bm, nph, ham, lrev, lrf, u, o, trp, w⟩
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
  rcases s with ⟨io, idr, sro, bm, nph, ham', lrev, lrf, u, o, trp, w⟩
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
  rcases s with ⟨io, idr, sro, bm, nph, ham, lrev, lrf, u, o, trp, w⟩
  simp only at hRev hNoFail hPosted
  subst hRev hNoFail
  cases ham <;> cases bm <;> cases trp <;>
    simp_all [step, desiredGateStatus, CountClass.isPos]

/-- Hub autonomous merge gate is unconditionally at least as strong as `desiredGateStatus = .success`
    on idle PRs (guaranteeing a real posted review for `Author-model:` PRs, zero unresolved inline
    threads, and zero unaddressed off-diff findings). -/
theorem hub_merge_implies_gate_success_and_clean_labels (s : PrState)
    (hw : s.worker = .idle)
    (hcr : s.hasAuthorModel = true ∨ s.lblReviewed = true)
    (hm : hubMergeAllowed s false = true) :
    desiredGateStatus s = .success ∧
    s.lblReviewed = true ∧
    (s.hasAuthorModel = true → s.trustedReviewPosted = true) ∧
    s.lblReviewFailed = false ∧
    s.unresolvedThreads = .zero ∧
    s.unaddressedOffDiff = .zero := by
  rcases s with ⟨io, idr, sro, bm, nph, ham, lrev, lrf, u, o, trp, w⟩
  simp only at hw hcr
  subst hw
  cases io <;> cases idr <;> cases bm <;> cases ham <;> cases lrev <;>
    cases lrf <;> cases trp <;> cases u <;> cases o <;>
    simp_all [hubMergeAllowed, desiredGateStatus, CountClass.isPos]

/-- Autonomous hub merge always rejects `Author-model:` PRs with no trusted posted review,
    even when `cross-reviewed` is present and unresolved counts are zero. -/
theorem hub_merge_rejects_empty_label (s : PrState)
    (ham : s.hasAuthorModel = true)
    (hNoRev : s.trustedReviewPosted = false) :
    hubMergeAllowed s false = false := by
  rcases s with ⟨io, idr, sro, bm, nph, ham', lrev, lrf, u, o, trp, w⟩
  simp only at ham hNoRev
  subst ham hNoRev
  cases io <;> cases idr <;> cases bm <;> cases lrev <;> cases lrf <;> cases u <;> cases o <;>
    simp [hubMergeAllowed, CountClass.isPos]

end CrossReviewSpec
