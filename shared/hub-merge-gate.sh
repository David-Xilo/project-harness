#!/usr/bin/env bash
# Deterministic eligibility and safety gate for autonomous Hub merges.
# Checks PR metadata, unresolved review threads, protected paths, diff size,
# operator-action markers, and (when --repo-dir is given) git ancestry and clean
# worktree HEAD before any check script runs or gh pr merge is invoked.
#
# Usage:
#   hub-merge-gate.sh [--pr-json <file>] [--repo-dir <dir>] [--base <branch>]
#                     [--max-lines <N>] [--allow-path <glob>]... [--deny-path <glob>]...
#                     [--expected-owner <login>] [--require-cross-review] [--allow-unreviewed]
#                     [--skip-git] [<pr-number>]
#
# Exit 0 on PASS (prints "PASS <headRefOid>"), exit 1 on REJECT (prints reasons),
# exit 2 on usage or missing tool error.
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true

usage() {
  sed -n '2,13s/^# \{0,1\}//p' "$0" >&2
  exit 2
}

command -v jq >/dev/null 2>&1 || { echo "error: jq is required" >&2; exit 2; }

pr_json=""
repo_dir=""
base_branch=""
max_lines=400
skip_git=0
require_cross_review=0
allow_unreviewed=0
expected_owner=""
allow_paths=()
deny_paths=()
pr_number=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --pr-json)
      [[ $# -ge 2 ]] || usage
      pr_json="$2"
      shift 2
      ;;
    --repo-dir)
      [[ $# -ge 2 ]] || usage
      repo_dir="$2"
      shift 2
      ;;
    --base)
      [[ $# -ge 2 ]] || usage
      base_branch="$2"
      shift 2
      ;;
    --max-lines)
      [[ $# -ge 2 && "$2" =~ ^[1-9][0-9]*$ ]] || usage
      max_lines="$2"
      shift 2
      ;;
    --allow-path)
      [[ $# -ge 2 ]] || usage
      allow_paths+=("$2")
      shift 2
      ;;
    --deny-path)
      [[ $# -ge 2 ]] || usage
      deny_paths+=("$2")
      shift 2
      ;;
    --expected-owner)
      [[ $# -ge 2 ]] || usage
      expected_owner="$2"
      shift 2
      ;;
    --require-cross-review)
      require_cross_review=1
      shift
      ;;
    --allow-unreviewed)
      allow_unreviewed=1
      shift
      ;;
    --skip-git)
      skip_git=1
      shift
      ;;
    -h | --help)
      usage
      ;;
    -*)
      usage
      ;;
    *)
      [[ -z "$pr_number" ]] || usage
      pr_number="$1"
      shift
      ;;
  esac
done

live_unresolved_checked=0
live_unresolved_count=0
live_unresolved_error=0

query_live_unresolved_threads() {
  local nwo owner name raw
  if [[ -n "$repo_dir" ]]; then
    nwo="$(cd "$repo_dir" && gh repo view --json nameWithOwner --jq '.nameWithOwner')" || return 1
  else
    nwo="$(gh repo view --json nameWithOwner --jq '.nameWithOwner')" || return 1
  fi
  [[ "$nwo" == */* ]] || return 1
  owner="${nwo%%/*}"
  name="${nwo#*/}"
  raw="$(
    gh api graphql --paginate \
      -f owner="$owner" \
      -f name="$name" \
      -F number="$pr_number" \
      -f query='query($owner:String!,$name:String!,$number:Int!,$endCursor:String){repository(owner:$owner,name:$name){pullRequest(number:$number){reviewThreads(first:100,after:$endCursor){pageInfo{hasNextPage endCursor}nodes{isResolved}}}}}' \
      --jq '[.data.repository.pullRequest.reviewThreads.nodes[] | select(.isResolved == false)] | length'
  )" || return 1
  printf '%s\n' "$raw" | awk '{s += $1} END {print s + 0}'
}

if [[ -n "$pr_json" ]]; then
  [[ -f "$pr_json" ]] || { echo "error: missing --pr-json file: $pr_json" >&2; exit 2; }
  payload="$(cat "$pr_json")"
else
  [[ -n "$pr_number" ]] || usage
  command -v gh >/dev/null 2>&1 || { echo "error: gh is required without --pr-json" >&2; exit 2; }
  if [[ -n "$repo_dir" ]]; then
    payload="$(cd "$repo_dir" && gh pr view "$pr_number" --json state,isDraft,baseRefName,headRefOid,mergeable,mergeStateStatus,additions,deletions,files,body,labels,reviews,comments,statusCheckRollup)"
    if [[ -z "$base_branch" ]]; then
      base_branch="$(cd "$repo_dir" && gh repo view --json defaultBranchRef --jq '.defaultBranchRef.name')"
    fi
  else
    payload="$(gh pr view "$pr_number" --json state,isDraft,baseRefName,headRefOid,mergeable,mergeStateStatus,additions,deletions,files,body,labels,reviews,comments,statusCheckRollup)"
    if [[ -z "$base_branch" ]]; then
      base_branch="$(gh repo view --json defaultBranchRef --jq '.defaultBranchRef.name')"
    fi
  fi
  live_unresolved_checked=1
  if ! live_unresolved_count="$(query_live_unresolved_threads 2>/dev/null)"; then
    live_unresolved_error=1
  fi
fi

# Non-overridable protected paths: a PR that edits rules, CI, build manifests,
# git hooks, or check scripts must never run unattended checks or auto-merge.
is_protected_path() {
  local p="$1"
  case "$p" in
    AGENTS.md | */AGENTS.md | CLAUDE.md | */CLAUDE.md) return 0 ;;
    .github/* | .githooks/* | .claude/* | .agents/*) return 0 ;;
    Makefile | */Makefile | GNUmakefile | */GNUmakefile) return 0 ;;
    package.json | */package.json | package-lock.json | */package-lock.json) return 0 ;;
    pyproject.toml | */pyproject.toml | Cargo.toml | */Cargo.toml | go.mod | */go.mod) return 0 ;;
    *doc-budget* | *hub-merge-gate* | *harness-lint* | *crossreview* | shared/cross-review/*) return 0 ;;
    scripts/check* | */scripts/check* | check.sh | */check.sh) return 0 ;;
    /* | -* | .. | ../* | */.. | */../*) return 0 ;;
  esac
  return 1
}

matches_any_glob() {
  local p="$1"
  shift
  local g
  for g in "$@"; do
    # shellcheck disable=SC2254
    case "$p" in
      $g) return 0 ;;
    esac
  done
  return 1
}

reasons=()
reject() { reasons+=("$1"); }

state="$(printf '%s' "$payload" | jq -r '.state // "OPEN"')"
is_draft="$(printf '%s' "$payload" | jq -r 'if .isDraft == null then "true" else (.isDraft | tostring) end')"
pr_base="$(printf '%s' "$payload" | jq -r '.baseRefName // ""')"
head_oid="$(printf '%s' "$payload" | jq -r '.headRefOid // ""')"
mergeable="$(printf '%s' "$payload" | jq -r '.mergeable // "" | ascii_upcase')"
merge_state_status="$(printf '%s' "$payload" | jq -r '.mergeStateStatus // "" | ascii_upcase')"
additions="$(printf '%s' "$payload" | jq -r '.additions // 0')"
deletions="$(printf '%s' "$payload" | jq -r '.deletions // 0')"
body="$(printf '%s' "$payload" | jq -r '.body // ""')"

[[ "$state" == "OPEN" ]] || reject "PR state is $state, not OPEN"
[[ "$is_draft" == "false" ]] || reject "PR is draft"
[[ "$head_oid" =~ ^[0-9a-f]{40}$ ]] || reject "missing or invalid headRefOid: $head_oid"
if [[ -n "$base_branch" && "$pr_base" != "$base_branch" ]]; then
  reject "base branch is '$pr_base', expected '$base_branch'"
fi
if [[ "$mergeable" == "CONFLICTING" || "$merge_state_status" == "DIRTY" ]]; then
  reject "PR has merge conflicts (mergeable=${mergeable:-?}, mergeStateStatus=${merge_state_status:-?})"
elif [[ "$mergeable" == "UNKNOWN" || "$merge_state_status" == "UNKNOWN" ]]; then
  reject "PR mergeability is UNKNOWN (GitHub still computing merge state)"
elif [[ "$merge_state_status" == "BEHIND" ]]; then
  reject "PR branch is BEHIND base branch and requires update before merge"
fi

total_lines=$((additions + deletions))
if ((total_lines > max_lines)); then
  reject "diff size $total_lines lines (+$additions/-$deletions) exceeds max $max_lines"
fi

file_count=0
while IFS= read -r fpath; do
  [[ -n "$fpath" ]] || continue
  file_count=$((file_count + 1))
  if is_protected_path "$fpath"; then
    reject "touches protected path: $fpath"
  fi
  if [[ ${#deny_paths[@]} -gt 0 ]] && matches_any_glob "$fpath" "${deny_paths[@]}"; then
    reject "matches denied path rule: $fpath"
  fi
  if [[ ${#allow_paths[@]} -gt 0 ]] && ! matches_any_glob "$fpath" "${allow_paths[@]}"; then
    reject "outside allowed paths: $fpath"
  fi
done < <(printf '%s' "$payload" | jq -r '(.files // [])[] | if type == "string" then . else (.path // "") end')

if ((file_count == 0)); then
  reject "PR lists zero changed files"
fi

# Reject PRs with unresolved review comments (live GraphQL check or offline payload fields).
if ((live_unresolved_checked)); then
  if ((live_unresolved_error)); then
    reject "could not verify unresolved review threads via GitHub GraphQL"
  elif ((live_unresolved_count > 0)); then
    reject "PR has $live_unresolved_count unresolved review thread(s)"
  fi
else
  unresolved_threads="$(printf '%s' "$payload" | jq -r '
    if (.unresolvedReviewThreads | type) == "number" then
      .unresolvedReviewThreads
    elif (.reviewThreads | type) == "array" then
      [.reviewThreads[] | select(.isResolved == false)] | length
    else
      0
    end
  ')"
  if ((unresolved_threads > 0)); then
    reject "PR has $unresolved_threads unresolved review thread(s)"
  fi
fi

# Reject PRs with unaddressed off-diff cross-review findings or failing cross-review/threads status.
off_diff_or_gate_failure="$(printf '%s' "$payload" | jq -r --arg expected_owner "$expected_owner" --argjson live_mode "$live_unresolved_checked" '
  def is_cross_review_body:
    startswith("**Gemini'\''s review** of") or startswith("**Claude'\''s review** of");
  def unfenced_lines:
    split("\n")
    | reduce .[] as $line ({fence: null, flen: 0, out: []};
        . as $st |
        if $st.fence != null then
          ($line | gsub("^[ \t\r]+|[ \t\r]+$"; "")) as $s |
          if (($s | length) >= $st.flen) and ($s | test("^" + $st.fence + "+$")) then
            .fence = null | .flen = 0
          else . end
        elif ($line | test("^[ \t]*(`{3,}|~{3,})")) then
          ($line | capture("^[ \t]*(?<m>`{3,}|~{3,})(?<info>.*)$")) as $c |
          if ($c.m[0:1] == "`") and ($c.info | contains("`")) then
            .out += [$line]
          else
            .fence = $c.m[0:1] | .flen = ($c.m | length)
          end
        else
          .out += [$line]
        end
      )
    | .out;
  def is_off_diff_ack:
    unfenced_lines
    | any(
        ((gsub("(`+)(?:(?!\\1).)*?\\1"; "") | contains("<!-- cross-remediated-summary -->")))
        or ((gsub("^[ \t\r]+|[ \t\r]+$"; "")) | test("^([-*+][ \t]+)?[*_]*Off-diff-ack[*_]*[ \t]*:[*_ \t]*[^ \t\r*_]"; "i"))
      );
  def is_trusted_ack_author:
    if $expected_owner != "" then
      (((.author.login // "") | ascii_downcase) == ($expected_owner | ascii_downcase))
    elif $live_mode == 1 then
      (((.authorAssociation // "") == "OWNER")
       or ((.authorAssociation // "") == "MEMBER")
       or ((.authorAssociation // "") == "COLLABORATOR"))
    else
      true
    end;
  def ack_ts:
    [
      ((.comments // [])[] | select(is_trusted_ack_author and ((.body // "") | is_off_diff_ack)) | (.createdAt // "")),
      ((.reviews // [])[] | select(is_trusted_ack_author and (((.body // "") | is_cross_review_body) | not) and ((.body // "") | is_off_diff_ack)) | (.submittedAt // ""))
    ] | max // "";
  if (.unaddressedOffDiffFindings | type) == "number" and .unaddressedOffDiffFindings > 0 then
    "PR has \(.unaddressedOffDiffFindings) unaddressed off-diff review finding(s)"
  elif ([(.statusCheckRollup // [])[] | select((.context // "") == "cross-review/threads" and ((.state // "") == "FAILURE" or (.state // "") == "ERROR"))] | length) > 0 then
    "PR status check cross-review/threads is failing"
  else
    (ack_ts) as $ack |
    if ([
      (.reviews // [])[]
      | select(
          ((.body // "") | is_cross_review_body)
          and ((.body // "") | contains("Not on a line of the diff:"))
          and ($ack == "" or (.submittedAt // "") > $ack)
        )
    ] | length) > 0 then
      "PR has unaddressed off-diff review finding(s)"
    else
      ""
    end
  end
')"
if [[ -n "$off_diff_or_gate_failure" ]]; then
  reject "$off_diff_or_gate_failure"
fi

# Reject PRs with failing or pending external checks (CodeQL, CI workflows, status contexts) in statusCheckRollup.
# Deduplicate superseded re-runs on the same head commit by (workflowName, name) for CheckRuns and context for StatusContexts.
external_ci_failure="$(printf '%s' "$payload" | jq -r '
  def ext_raw:
    [(.statusCheckRollup // [])[] | select((.context // "") != "cross-review/threads")];
  def latest_check_runs:
    [ext_raw[] | select((.context // "") == "")]
    | group_by([(.workflowName // "" | ascii_downcase), (.name // "" | ascii_downcase)])
    | map(max_by([(.startedAt // ""), (.completedAt // "")]));
  def latest_status_contexts:
    [ext_raw[] | select((.context // "") != "")]
    | group_by(.context | ascii_downcase)
    | map(max_by(.startedAt // ""));
  def ext_checks: latest_check_runs + latest_status_contexts;
  def is_pending:
    if (.context // "") != "" then
      ((.state // "" | ascii_upcase) | (. == "PENDING" or . == "EXPECTED"))
    else
      ((.status // "" | ascii_upcase) | (. == "QUEUED" or . == "IN_PROGRESS" or . == "WAITING" or . == "PENDING" or . == "REQUESTED"))
    end;
  def is_failing:
    if (.context // "") != "" then
      ((.state // "" | ascii_upcase) | (. == "FAILURE" or . == "ERROR"))
    else
      ((.conclusion // "" | ascii_upcase) | (. == "FAILURE" or . == "TIMED_OUT" or . == "ACTION_REQUIRED" or . == "STARTUP_FAILURE" or . == "CANCELLED"))
    end;
  def chk_name:
    if ((.workflowName // "") != "" and (.name // "") != "") then
      "\(.workflowName) / \(.name)"
    else
      (.name // .context // "check")
    end;
  (ext_checks | map(select(is_failing) | chk_name) | unique) as $fail |
  (ext_checks | map(select((is_failing | not) and is_pending) | chk_name) | unique) as $pend |
  [
    (if ($fail | length) > 0 then "PR has failing check(s): \($fail[:5] | join(", "))" else empty end),
    (if ($pend | length) > 0 then "PR has pending check(s): \($pend[:5] | join(", "))" else empty end)
  ] | .[]
')"
while IFS= read -r ci_reason; do
  [[ -n "$ci_reason" ]] || continue
  reject "$ci_reason"
done <<<"$external_ci_failure"

# Reject PRs carrying cross-review-failed, and require completed cross-model review
# when Author-model: or --require-cross-review applies (unless --allow-unreviewed).
has_cross_reviewed=0
while IFS= read -r lbl; do
  [[ -n "$lbl" ]] || continue
  case "$lbl" in
    cross-reviewed)
      has_cross_reviewed=1
      ;;
    cross-review-failed | cross-remediation-failed | cross-unblock-failed)
      reject "PR carries failure stop label: $lbl"
      ;;
  esac
done < <(printf '%s' "$payload" | jq -r '(.labels // [])[] | if type == "string" then . else (.name // "") end')

body_has_author_model=0
if printf '%s\n' "$body" | awk '
  /^[[:space:]]*(```|~~~)/ { fence = !fence; next }
  !fence && tolower($0) ~ /^[[:space:]]*[-*+]?[[:space:]]*[*_`]*author-model[*_`]*[[:space:]]*:/ { found = 1; exit }
  END { exit(found ? 0 : 1) }
'; then
  body_has_author_model=1
fi

if ((!allow_unreviewed)) && ((require_cross_review || body_has_author_model)); then
  if ((!has_cross_reviewed)); then
    reject "PR has not completed cross-model review (missing 'cross-reviewed' label)"
  else
    has_trusted_review="$(printf '%s' "$payload" | jq -r --arg expected_owner "$expected_owner" --argjson live_mode "$live_unresolved_checked" '
      def is_cross_review_body:
        startswith("**Gemini'\''s review** of") or startswith("**Claude'\''s review** of");
      def is_bot_reviewer:
        ((.author.login // "") | (. == "claude" or . == "claude[bot]" or . == "github-actions" or . == "github-actions[bot]"));
      def is_trusted_review_author:
        if is_bot_reviewer then
          true
        elif $expected_owner != "" then
          (((.author.login // "") | ascii_downcase) == ($expected_owner | ascii_downcase))
        elif $live_mode == 1 then
          (((.authorAssociation // "") == "OWNER")
           or ((.authorAssociation // "") == "MEMBER")
           or ((.authorAssociation // "") == "COLLABORATOR"))
        else
          ((.authorAssociation // "") != "NONE")
        end;
      if (.trustedReviewPosted | type) == "boolean" then
        .trustedReviewPosted
      else
        [
          (.reviews // [])[]
          | select(
              ((.state // "") != "PENDING")
              and (
                (is_trusted_review_author and ((.body // "") | is_cross_review_body))
                or (
                  ((.author.login // "") | (. == "claude" or . == "claude[bot]"))
                  and ((((.body // "") | length) > 0) or ((.state // "") | (. == "COMMENTED" or . == "CHANGES_REQUESTED" or . == "APPROVED")))
                )
              )
            )
        ] | length > 0
      end
    ')"
    if [[ "$has_trusted_review" != "true" ]]; then
      reject "PR carries 'cross-reviewed' label but no trusted review was posted"
    fi
  fi
fi

# Reject PR bodies that explicitly leave work or unrun checks to the operator.
if printf '%s\n' "$body" | grep -qiE 'check(s)? not run|skipped check|waiting on (the )?operator|operator action required|TODO\(operator\)|crosses gate|hard line'; then
  reject "PR body indicates unrun checks or operator action"
fi

if [[ -n "$repo_dir" ]] && ((!skip_git)); then
  if [[ -n "$(git -C "$repo_dir" status --porcelain)" ]]; then
    reject "worktree is dirty: $repo_dir"
  fi
  wt_head="$(git -C "$repo_dir" rev-parse HEAD 2>/dev/null || true)"
  if [[ "$wt_head" != "$head_oid" ]]; then
    reject "worktree HEAD (${wt_head:0:7}) does not match PR head (${head_oid:0:7})"
  fi
  if [[ -n "$base_branch" ]]; then
    if ! git -C "$repo_dir" merge-base --is-ancestor "origin/$base_branch" "$head_oid" 2>/dev/null; then
      reject "PR head (${head_oid:0:7}) does not contain origin/$base_branch"
    fi
  fi
fi

if [[ ${#reasons[@]} -gt 0 ]]; then
  for r in "${reasons[@]}"; do
    echo "REJECT   $r"
  done
  exit 1
fi

echo "PASS     $head_oid ($file_count files, +$additions/-$deletions)"
exit 0
