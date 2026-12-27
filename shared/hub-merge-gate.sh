#!/usr/bin/env bash
# Deterministic eligibility and safety gate for autonomous PR merges.
# Checks PR metadata, unresolved review threads, protected paths, hold-merge,
# optional diff size limit, attribution/operator-action markers, and (when --repo-dir
# is given) git cleanliness, HEAD match, and ancestry/mergeability before any check
# script runs or gh pr merge is invoked.
#
# Usage:
#   hub-merge-gate.sh [--pr-json <file>] [--repo-dir <dir>] [--base <branch>]
#                     [--max-lines <N>] [--allow-path <glob>]... [--deny-path <glob>]...
#                     [--expected-owner <login>] [--require-cross-review] [--allow-unreviewed]
#                     [--allow-base-drift] [--skip-git] [<pr-number>]
#
# --max-lines defaults to 0 (unlimited); pass a positive integer to cap lines.
# --allow-base-drift lets a clean PR pass when origin/<base> moved ahead after
# verifying common ancestry and a conflict-free git merge-tree against origin/<base>.
#
# Exit 0 on PASS (prints "PASS <headRefOid>"), exit 1 on REJECT (prints reasons),
# exit 2 on usage or missing tool error.
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true

usage() {
  sed -n '2,19s/^# \{0,1\}//p' "$0" >&2
  exit 2
}

command -v jq >/dev/null 2>&1 || { echo "error: jq is required" >&2; exit 2; }

pr_json=""
repo_dir=""
base_branch=""
max_lines=0
skip_git=0
allow_base_drift=0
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
      [[ $# -ge 2 && -n "$2" && "$2" != -* ]] || usage
      base_branch="$2"
      shift 2
      ;;
    --max-lines)
      [[ $# -ge 2 && "$2" =~ ^(0|[1-9][0-9]*)$ ]] || usage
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
    --allow-base-drift)
      allow_base_drift=1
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
live_files_fetch_failed=0
live_nwo=""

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
  awk '{s += $1} END {print s + 0}' <<< "$raw"
}

if [[ -n "$pr_json" ]]; then
  [[ -f "$pr_json" ]] || { echo "error: missing --pr-json file: $pr_json" >&2; exit 2; }
  payload="$(cat "$pr_json")"
  jq -e 'type == "object"' <<< "$payload" >/dev/null 2>&1 || {
    echo "error: invalid PR JSON payload: $pr_json" >&2
    exit 2
  }
else
  [[ "$pr_number" =~ ^[1-9][0-9]*$ ]] || usage
  command -v gh >/dev/null 2>&1 || { echo "error: gh is required without --pr-json" >&2; exit 2; }
  if [[ -n "$repo_dir" ]]; then
    payload="$(cd "$repo_dir" && gh pr view "$pr_number" --json state,isDraft,isCrossRepository,url,headRepository,headRepositoryOwner,baseRefName,headRefOid,mergeable,mergeStateStatus,additions,deletions,changedFiles,files,body,labels,reviews,comments,statusCheckRollup)"
    if [[ -z "$base_branch" ]]; then
      base_branch="$(cd "$repo_dir" && gh repo view --json defaultBranchRef --jq '.defaultBranchRef.name')"
    fi
  else
    payload="$(gh pr view "$pr_number" --json state,isDraft,isCrossRepository,url,headRepository,headRepositoryOwner,baseRefName,headRefOid,mergeable,mergeStateStatus,additions,deletions,changedFiles,files,body,labels,reviews,comments,statusCheckRollup)"
    if [[ -z "$base_branch" ]]; then
      base_branch="$(gh repo view --json defaultBranchRef --jq '.defaultBranchRef.name')"
    fi
  fi
  jq -e 'type == "object"' <<< "$payload" >/dev/null 2>&1 || {
    echo "error: invalid PR JSON payload from gh" >&2
    exit 2
  }
  # Always fetch paginated REST pulls/<n>/files in live mode: gh pr view caps at
  # 100 entries and omits previous_filename on renames. Fail closed on error.
  live_files_fetch_failed=0
  if [[ -n "$repo_dir" ]]; then
    live_nwo="$(cd "$repo_dir" && gh repo view --json nameWithOwner --jq '.nameWithOwner')" || live_nwo=""
  else
    live_nwo="$(gh repo view --json nameWithOwner --jq '.nameWithOwner')" || live_nwo=""
  fi
  if [[ "$live_nwo" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ && "$pr_number" =~ ^[0-9]+$ ]]; then
    if paged_files="$(gh api --paginate "repos/$live_nwo/pulls/$pr_number/files?per_page=100" | jq -s 'if all(type == "array") then ((add // []) | map(if type == "object" then {path: (.filename // ""), previous_filename} else . end)) else error("expected array pages") end' 2>/dev/null)"; then
      payload="$(jq -s '.[0] + {files: .[1]}' <(printf '%s' "$payload") <(printf '%s' "$paged_files"))"
    else
      live_files_fetch_failed=1
    fi
  else
    live_files_fetch_failed=1
  fi
  live_unresolved_checked=1
  if ! live_unresolved_count="$(query_live_unresolved_threads 2>/dev/null)"; then
    live_unresolved_error=1
  fi
fi

# Non-overridable protected paths: a PR that edits rules, CI, build manifests,
# build-time code-exec files, deploy/release/install scripts, git hooks, or
# check scripts must never run unattended checks or auto-merge.
is_protected_path() {
  local p="$1"
  if [[ -z "$p" || "$p" == *$'\n'* || "$p" == *$'\r'* || "$p" =~ [[:cntrl:]] ]]; then
    return 0
  fi
  case "$p" in
    AGENTS.md | */AGENTS.md | CLAUDE.md | */CLAUDE.md | GEMINI.md | */GEMINI.md) return 0 ;;
    .github | */.github | .github/* | */.github/*) return 0 ;;
    .githooks | */.githooks | .githooks/* | */.githooks/*) return 0 ;;
    .claude | */.claude | .claude/* | */.claude/*) return 0 ;;
    .claude-plugin | */.claude-plugin | .claude-plugin/* | */.claude-plugin/*) return 0 ;;
    .agents | */.agents | .agents/* | */.agents/*) return 0 ;;
    .agent | */.agent | .agent/* | */.agent/*) return 0 ;;
    .gemini | */.gemini | .gemini/* | */.gemini/*) return 0 ;;
    .harness | */.harness | .harness/* | */.harness/*) return 0 ;;
    .mcp.json | */.mcp.json | .gitmodules | */.gitmodules) return 0 ;;
    third-party-skills/sources.tsv | */third-party-skills/sources.tsv) return 0 ;;
    Makefile | */Makefile | makefile | */makefile | GNUmakefile | */GNUmakefile | *.mk) return 0 ;;
    build.rs | */build.rs | lakefile.* | */lakefile.* | lake-manifest.json | */lake-manifest.json | lean-toolchain | */lean-toolchain | rust-toolchain | */rust-toolchain | rust-toolchain.toml | */rust-toolchain.toml) return 0 ;;
    .cargo/config | */.cargo/config | .cargo/config.toml | */.cargo/config.toml) return 0 ;;
    package.json | */package.json | package-lock.json | */package-lock.json | pnpm-lock.yaml | */pnpm-lock.yaml | yarn.lock | */yarn.lock) return 0 ;;
    pyproject.toml | */pyproject.toml | uv.lock | */uv.lock | poetry.lock | */poetry.lock | Cargo.toml | */Cargo.toml | Cargo.lock | */Cargo.lock | go.mod | */go.mod | go.sum | */go.sum) return 0 ;;
    vite.config.* | */vite.config.* | vitest.config.* | */vitest.config.* | playwright.config.* | */playwright.config.* | openapi-ts.config.* | */openapi-ts.config.* | *openapi-ts*) return 0 ;;
    release | */release | release/* | */release/*) return 0 ;;
    deploy | */deploy | deploy/* | */deploy/*) return 0 ;;
    public-allow.txt | */public-allow.txt | public-files.txt | */public-files.txt | public-binaries.txt | */public-binaries.txt | oss/allowlist.txt | */oss/allowlist.txt) return 0 ;;
    install.sh | */install.sh | scripts/install*.sh | */scripts/install*.sh) return 0 ;;
    *doc-budget* | *hub-merge-gate* | *harness-lint* | *crossreview* | shared/cross-review/* | */shared/cross-review/*) return 0 ;;
    scripts/check* | */scripts/check* | tools/check* | */tools/check* | check.sh | */check.sh | scripts/preflight* | */scripts/preflight*) return 0 ;;
    scripts/lean-check* | */scripts/lean-check* | scripts/hygiene* | */scripts/hygiene* | ffi/gate.sh | */ffi/gate.sh | scripts/hubtest.py | */scripts/hubtest.py | tools/levels.ts | */tools/levels.ts) return 0 ;;
    scripts/float* | */scripts/float* | scripts/linkcheck* | */scripts/linkcheck* | scripts/vaultcheck* | */scripts/vaultcheck* | scripts/operatordocs* | */scripts/operatordocs* | scripts/versions* | */scripts/versions* | scripts/imagepins* | */scripts/imagepins* | scripts/golangci-lint* | */scripts/golangci-lint*) return 0 ;;
    *paper.env* | *live.env* | secrets.env | */secrets.env | write.token | */write.token) return 0 ;;
    /* | -* | . | ./* | */. | */./* | .. | ../* | */.. | */../* | *//* | *\\*) return 0 ;;
  esac
  return 1
}

is_safe_branch_name() {
  local b="$1"
  [[ "$b" =~ ^[A-Za-z0-9._/-]+$ && "$b" != -* && "$b" != /* && "$b" != */ && "$b" != *..* && "$b" != *'@{'* ]]
}

lower() {
  printf '%s' "$1" | tr '[:upper:]' '[:lower:]'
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

state="$(jq -r 'if (.state | type) == "string" then (.state | ascii_upcase) else "" end' <<< "$payload")"
is_draft="$(jq -r '
  if (.isDraft == true) or (.draft == true) then "true"
  elif (.isDraft == false) or (.draft == false) then "false"
  else "missing"
  end
' <<< "$payload")"
is_cross_repo="$(jq -r '
  if .isCrossRepository == true then "true"
  elif .isCrossRepository == false then "false"
  else ""
  end
' <<< "$payload")"
head_repo_null="$(jq -r 'if ((.head | type) == "object") and (.head | has("repo")) and (.head.repo == null) then "true" else "false" end' <<< "$payload")"
base_repo_full="$(jq -r '
  if (.base.repo.full_name | type) == "string" and (.base.repo.full_name | length) > 0 then .base.repo.full_name
  elif (.baseRepository.nameWithOwner | type) == "string" and (.baseRepository.nameWithOwner | length) > 0 then .baseRepository.nameWithOwner
  elif (.url | type) == "string" then (.url | capture("^https?://github\\.com/(?<slug>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/[0-9]+(?:/.*)?$")? | .slug // "")
  else ""
  end
' <<< "$payload")"
if [[ -z "$base_repo_full" && -n "$live_nwo" ]]; then
  base_repo_full="$live_nwo"
fi
head_repo_full="$(jq -r '
  if (.head.repo.full_name | type) == "string" and (.head.repo.full_name | length) > 0 then .head.repo.full_name
  elif (.headRepository.nameWithOwner | type) == "string" and (.headRepository.nameWithOwner | length) > 0 then .headRepository.nameWithOwner
  elif ((.headRepositoryOwner.login | type) == "string" and (.headRepositoryOwner.login | length) > 0 and (.headRepository.name | type) == "string" and (.headRepository.name | length) > 0) then (.headRepositoryOwner.login + "/" + .headRepository.name)
  else ""
  end
' <<< "$payload")"
base_owner="$(jq -r '
  if (.base.repo.owner.login | type) == "string" and (.base.repo.owner.login | length) > 0 then .base.repo.owner.login
  elif (.baseRepository.owner.login | type) == "string" and (.baseRepository.owner.login | length) > 0 then .baseRepository.owner.login
  else ""
  end
' <<< "$payload")"
if [[ -z "$base_owner" && "$base_repo_full" == */* ]]; then
  base_owner="${base_repo_full%%/*}"
fi
head_owner="$(jq -r '
  if (.head.repo.owner.login | type) == "string" and (.head.repo.owner.login | length) > 0 then .head.repo.owner.login
  elif (.headRepositoryOwner.login | type) == "string" and (.headRepositoryOwner.login | length) > 0 then .headRepositoryOwner.login
  else ""
  end
' <<< "$payload")"
if [[ -z "$head_owner" && "$head_repo_full" == */* ]]; then
  head_owner="${head_repo_full%%/*}"
fi
pr_base="$(jq -r '
  if (.baseRefName | type) == "string" then .baseRefName
  elif (.base.ref | type) == "string" then .base.ref
  else ""
  end
' <<< "$payload")"
head_oid="$(jq -r '
  if (.headRefOid | type) == "string" then .headRefOid
  elif (.head.sha | type) == "string" then .head.sha
  else ""
  end
' <<< "$payload")"
mergeable="$(jq -r 'if (.mergeable | type) == "string" then (.mergeable | ascii_upcase) else "" end' <<< "$payload")"
merge_state_status="$(jq -r 'if (.mergeStateStatus | type) == "string" then (.mergeStateStatus | ascii_upcase) else "" end' <<< "$payload")"
additions="$(jq -r 'if (.additions | type) == "number" and (.additions >= 0) and ((.additions | tostring) | test("^[0-9]+$")) then (.additions | tostring) else "" end' <<< "$payload")"
deletions="$(jq -r 'if (.deletions | type) == "number" and (.deletions >= 0) and ((.deletions | tostring) | test("^[0-9]+$")) then (.deletions | tostring) else "" end' <<< "$payload")"
changed_files="$(jq -r '
  (if has("changedFiles") then .changedFiles elif has("changed_files") then .changed_files else null end) as $cf |
  if $cf == null then ""
  elif ($cf | type) == "number" and ($cf >= 0) and (($cf | tostring) | test("^[0-9]+$")) then ($cf | tostring)
  else "invalid"
  end
' <<< "$payload")"
body="$(jq -r 'if (.body | type) == "string" then .body else "" end' <<< "$payload")"

[[ "$state" == "OPEN" ]] || reject "PR state is '${state:-missing}', not OPEN"
[[ "$is_draft" == "false" ]] || reject "PR is draft or missing draft status"
[[ "$head_oid" =~ ^[0-9a-f]{40}$ ]] || reject "missing or invalid headRefOid: $head_oid"

if [[ -z "$pr_base" ]]; then
  reject "missing base branch in PR metadata"
elif ! is_safe_branch_name "$pr_base"; then
  reject "invalid base branch name: $pr_base"
elif [[ -n "$base_branch" && "$pr_base" != "$base_branch" ]]; then
  reject "base branch is '$pr_base', expected '$base_branch'"
fi

effective_base="${base_branch:-$pr_base}"
base_name_valid=0
if [[ -z "$effective_base" ]]; then
  reject "missing base branch (--base or baseRefName)"
elif ! is_safe_branch_name "$effective_base"; then
  reject "invalid base branch name: $effective_base"
else
  base_name_valid=1
fi

if [[ "$is_cross_repo" == "true" ]]; then
  reject "PR is from a fork repository (isCrossRepository=true)"
elif [[ "$head_repo_null" == "true" ]]; then
  reject "PR is from a fork or deleted head repository"
elif [[ -n "$base_repo_full" && -n "$head_repo_full" ]]; then
  if [[ ! "$base_repo_full" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ || ! "$head_repo_full" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
    reject "invalid repository slug metadata: base='$base_repo_full' head='$head_repo_full'"
  elif [[ "$(lower "$base_repo_full")" != "$(lower "$head_repo_full")" ]]; then
    reject "fork PR: head repo '$head_repo_full' does not match base repo '$base_repo_full'"
  elif [[ -n "$live_nwo" && "$(lower "$base_repo_full")" != "$(lower "$live_nwo")" ]]; then
    reject "base repo '$base_repo_full' does not match target repo '$live_nwo'"
  elif [[ -n "$base_owner" && -n "$head_owner" && "$(lower "$base_owner")" != "$(lower "$head_owner")" ]]; then
    reject "fork PR: head owner '$head_owner' does not match base owner '$base_owner'"
  fi
elif [[ "$is_cross_repo" == "false" ]]; then
  if [[ -n "$base_owner" && -n "$head_owner" && "$(lower "$base_owner")" != "$(lower "$head_owner")" ]]; then
    reject "fork PR: head owner '$head_owner' does not match base owner '$base_owner'"
  elif [[ -n "$head_repo_full" && -n "$live_nwo" && "$(lower "$head_repo_full")" != "$(lower "$live_nwo")" ]]; then
    reject "fork PR: head repo '$head_repo_full' does not match target repo '$live_nwo'"
  fi
else
  reject "missing repository/owner metadata; cannot verify same-owner repository"
fi

if [[ "$mergeable" == "CONFLICTING" || "$merge_state_status" == "DIRTY" ]]; then
  reject "PR has merge conflicts (mergeable=${mergeable:-?}, mergeStateStatus=${merge_state_status:-?})"
elif [[ "$mergeable" == "UNKNOWN" || "$merge_state_status" == "UNKNOWN" ]]; then
  reject "PR mergeability is UNKNOWN (GitHub still computing merge state)"
elif [[ "$merge_state_status" == "BEHIND" ]]; then
  reject "PR branch is BEHIND base branch and requires update before merge"
fi

if [[ "$additions" =~ ^[0-9]+$ && "$deletions" =~ ^[0-9]+$ ]]; then
  if ((${#additions} > 15 || ${#deletions} > 15)); then
    reject "diff size (+$additions/-$deletions) exceeds max $max_lines"
  else
    total_lines=$((10#$additions + 10#$deletions))
    if ((max_lines > 0 && total_lines > 10#$max_lines)); then
      reject "diff size $total_lines lines (+$additions/-$deletions) exceeds max $max_lines"
    fi
  fi
else
  reject "missing or invalid additions/deletions metadata"
fi

if ((live_files_fetch_failed)); then
  reject "could not fetch paginated PR file list from GitHub REST API"
fi
files_is_array="$(jq -r 'if (.files | type) == "array" then "true" else "false" end' <<< "$payload")"
file_count=0
if [[ "$files_is_array" != "true" ]]; then
  reject "PR payload missing files array"
else
  file_count="$(jq -r '.files | length | tostring' <<< "$payload")"
  bad_file_entries="$(jq -r '
    [.files[] |
      if type == "string" then (. == "")
      elif type == "object" then (
        ((.path // .filename) | type) != "string" or ((.path // .filename) == "")
        or (has("previous_filename") and .previous_filename != null and ((.previous_filename | type) != "string" or .previous_filename == ""))
      )
      else true
      end
    ] | map(select(.)) | length
  ' <<< "$payload")"
  if [[ "$bad_file_entries" != "0" ]]; then
    reject "PR contains $bad_file_entries invalid or empty file entry/entries"
  fi
  while IFS= read -r -d '' fpath; do
    if is_protected_path "$fpath"; then
      reject "touches protected path: $fpath"
    fi
    if [[ ${#deny_paths[@]} -gt 0 ]] && matches_any_glob "$fpath" "${deny_paths[@]}"; then
      reject "matches denied path rule: $fpath"
    fi
    if [[ ${#allow_paths[@]} -gt 0 ]] && ! matches_any_glob "$fpath" "${allow_paths[@]}"; then
      reject "outside allowed paths: $fpath"
    fi
  done < <(jq -j '
    .files[] |
    (if type == "string" then [.]
     elif type == "object" then [(.path // .filename // empty), (.previous_filename // empty)]
     else [] end)[] |
    select(type == "string" and length > 0) |
    . + "\u0000"
  ' <<< "$payload")
fi

if [[ "$files_is_array" == "true" ]] && ((10#$file_count == 0)); then
  reject "PR lists zero changed files"
fi
if [[ ! "$changed_files" =~ ^[0-9]+$ ]]; then
  reject "missing or invalid changedFiles metadata"
elif ((${#changed_files} > 15)); then
  reject "changedFiles count out of range: $changed_files"
elif [[ "$files_is_array" == "true" ]] && ((10#$file_count != 10#$changed_files)); then
  reject "PR changed file count ($changed_files) does not match listed files ($file_count)"
fi

# Reject PRs with unresolved review comments (live GraphQL check or offline payload fields).
if ((live_unresolved_checked)); then
  if ((live_unresolved_error)); then
    reject "could not verify unresolved review threads via GitHub GraphQL"
  elif ((live_unresolved_count > 0)); then
    reject "PR has $live_unresolved_count unresolved review thread(s)"
  fi
else
  unresolved_threads="$(jq -r '
    if (.unresolvedReviewThreads | type) == "number" then
      .unresolvedReviewThreads
    elif (.reviewThreads | type) == "array" then
      [.reviewThreads[] | select((.isResolved // false) == false)] | length
    else
      0
    end
  ' <<< "$payload")"
  if [[ ! "$unresolved_threads" =~ ^[0-9]+$ ]]; then
    reject "invalid unresolved review thread count: $unresolved_threads"
  elif ((unresolved_threads > 0)); then
    reject "PR has $unresolved_threads unresolved review thread(s)"
  fi
fi

# Reject PRs with unaddressed off-diff cross-review findings or failing cross-review/threads status.
off_diff_or_gate_failure="$(jq -r --arg expected_owner "$expected_owner" --argjson live_mode "$live_unresolved_checked" '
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
      ((.authorAssociation // "") != "NONE")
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
          ((.state // "" | ascii_upcase) != "PENDING")
          and ((.body // "") | is_cross_review_body)
          and ((.body // "") | contains("Not on a line of the diff:"))
          and ($ack == "" or (.submittedAt // "") > $ack)
        )
    ] | length) > 0 then
      "PR has unaddressed off-diff review finding(s)"
    else
      ""
    end
  end
' <<< "$payload")"
if [[ -n "$off_diff_or_gate_failure" ]]; then
  reject "$off_diff_or_gate_failure"
fi

# Reject PRs with failing or pending external checks (CodeQL, CI workflows, status contexts) in statusCheckRollup.
# Deduplicate superseded re-runs on the same head commit by (workflowName, name) for CheckRuns and context for StatusContexts.
external_ci_failure="$(jq -r '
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
' <<< "$payload")"
while IFS= read -r ci_reason; do
  [[ -n "$ci_reason" ]] || continue
  reject "$ci_reason"
done <<<"$external_ci_failure"

# Reject PRs carrying hold-merge or failure stop labels, and require completed cross-model
# review when Author-model: or --require-cross-review applies (unless --allow-unreviewed).
has_cross_reviewed=0
has_hold_merge=0
while IFS= read -r lbl; do
  [[ -n "$lbl" ]] || continue
  lbl_lc="$(lower "$lbl")"
  case "$lbl_lc" in
    cross-reviewed)
      has_cross_reviewed=1
      ;;
    hold-merge)
      has_hold_merge=1
      ;;
    cross-review-failed | cross-remediation-failed | cross-unblock-failed)
      reject "PR carries failure stop label: $lbl"
      ;;
  esac
done < <(jq -r '(.labels // [])[] | if type == "string" then . else (.name // "") end' <<< "$payload")

if ((has_hold_merge)); then
  reject "PR carries hold-merge label"
fi

# Strip fenced code blocks once via here-string (no pipe, so >64 KiB bodies cannot SIGPIPE under pipefail).
unfenced_body="$(awk '
  BEGIN { fc = ""; fl = 0 }
  {
    line = $0
    sub(/\r$/, "", line)
    if (fc != "") {
      s = line
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", s)
      if (length(s) >= fl && s ~ ("^" fc "+$")) {
        fc = ""; fl = 0
      }
      next
    }
    if (match(line, /^[[:space:]]*(```+|~~~+)/)) {
      m = substr(line, RSTART, RLENGTH)
      sub(/^[[:space:]]+/, "", m)
      ch = substr(m, 1, 1)
      info = substr(line, RSTART + RLENGTH)
      if (ch == "`" && index(info, "`") > 0) {
        print line
        next
      }
      fc = ch; fl = length(m)
      next
    }
    print line
  }
' <<< "$body")"

found_authors=()
while IFS= read -r amodel; do
  [[ -n "$amodel" ]] || continue
  found_authors+=("$amodel")
done < <(awk '
  {
    line = $0
    gsub(/^[[:space:]]+|[[:space:]]+$/, "", line)
    if (match(line, /^([-*+][[:space:]]+)?[*_`]*[Aa][Uu][Tt][Hh][Oo][Rr]-[Mm][Oo][Dd][Ee][Ll][*_`]*[[:space:]]*:[*_`[:space:]]*[A-Za-z0-9_-]+[*_`]*$/)) {
      sub(/^([-*+][[:space:]]+)?[*_`]*[Aa][Uu][Tt][Hh][Oo][Rr]-[Mm][Oo][Dd][Ee][Ll][*_`]*[[:space:]]*:[*_`[:space:]]*/, "", line)
      sub(/[*_`]*$/, "", line)
      val = tolower(line)
      if (!(val in seen)) {
        seen[val] = 1
        print val
      }
    }
  }
' <<< "$unfenced_body")

body_has_author_model=0
expected_review_mark=""
if ((${#found_authors[@]} > 1)); then
  body_has_author_model=1
  reject "PR body names more than one Author-model"
elif ((${#found_authors[@]} == 1)); then
  body_has_author_model=1
  case "${found_authors[0]}" in
    claude) expected_review_mark="**Gemini's review** of" ;;
    gemini) expected_review_mark="**Claude's review** of" ;;
    *) reject "PR names unsupported Author-model: ${found_authors[0]}" ;;
  esac
fi

if ((!allow_unreviewed)) && ((require_cross_review || body_has_author_model)); then
  if ((!has_cross_reviewed)); then
    reject "PR has not completed cross-model review (missing 'cross-reviewed' label)"
  else
    has_trusted_review="$(jq -r \
      --arg expected_owner "$expected_owner" \
      --arg expected_mark "$expected_review_mark" \
      --argjson live_mode "$live_unresolved_checked" '
      def is_cross_review_body:
        if $expected_mark != "" then
          startswith($expected_mark)
        else
          (startswith("**Gemini'\''s review** of") or startswith("**Claude'\''s review** of"))
        end;
      def is_bot_reviewer:
        ((.author.login // "") | ascii_downcase | (. == "claude" or . == "claude[bot]" or . == "github-actions" or . == "github-actions[bot]"));
      def is_trusted_review_author:
        if $expected_owner != "" then
          (((.author.login // "") | ascii_downcase) == ($expected_owner | ascii_downcase))
        elif $live_mode == 1 then
          (((.authorAssociation // "") == "OWNER")
           or ((.authorAssociation // "") == "MEMBER")
           or ((.authorAssociation // "") == "COLLABORATOR"))
        else
          (((.authorAssociation // "") != "NONE")
           and ((is_bot_reviewer | not)
                or ((.authorAssociation // "") == "OWNER")
                or ((.authorAssociation // "") == "MEMBER")
                or ((.authorAssociation // "") == "COLLABORATOR")))
        end;
      if (.trustedReviewPosted | type) == "boolean" then
        .trustedReviewPosted
      else
        [
          (.reviews // [])[]
          | select(
              ((.state // "" | ascii_upcase) != "PENDING")
              and is_trusted_review_author
              and ((.body // "") | is_cross_review_body)
            )
        ] | length > 0
      end
    ' <<< "$payload")"
    if [[ "$has_trusted_review" != "true" ]]; then
      reject "PR carries 'cross-reviewed' label but no trusted review was posted"
    fi
  fi
fi

# Reject PR bodies containing forbidden session-URL or tool-attribution footers (unfenced).
if grep -qiE 'claude\.ai/code/session_|Generated[[:space:]]+(by|with)[[:space:]]+\[Claude[[:space:]]+Code\]|<!-- claude-projects-attribution:|^[[:space:]]*Co-Authored-By:' <<< "$unfenced_body"; then
  reject "PR body contains forbidden attribution or session-URL footer"
fi

# Reject PR bodies that explicitly leave work or unrun checks to the operator (here-string avoids SIGPIPE).
if grep -qiE 'check(s)? not run|skipped check|waiting on (the )?operator|operator action required|TODO\(operator\)|crosses gate|hard line' <<< "$body"; then
  reject "PR body indicates unrun checks or operator action"
fi

if [[ -n "$repo_dir" ]] && ((!skip_git)); then
  if [[ ! -d "$repo_dir" ]] || ! git -C "$repo_dir" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    reject "not a git worktree: $repo_dir"
  else
    wt_top="$(git -C "$repo_dir" rev-parse --show-toplevel 2>/dev/null || true)"
    wt_real="$(cd "$repo_dir" && pwd -P)"
    wt_top_real="$([[ -n "$wt_top" && -d "$wt_top" ]] && (cd "$wt_top" && pwd -P) || true)"
    if [[ -z "$wt_top_real" || "$wt_real" != "$wt_top_real" ]]; then
      reject "repo-dir must be the git worktree root: $repo_dir"
    fi
    if [[ -n "$(git -C "$repo_dir" status --porcelain)" ]]; then
      reject "worktree is dirty: $repo_dir"
    fi
    wt_head="$(git -C "$repo_dir" rev-parse HEAD 2>/dev/null || true)"
    if [[ "$wt_head" != "$head_oid" ]]; then
      reject "worktree HEAD (${wt_head:0:7}) does not match PR head (${head_oid:0:7})"
    fi
    if ((base_name_valid)) && [[ "$head_oid" =~ ^[0-9a-f]{40}$ ]]; then
      if ! git -C "$repo_dir" rev-parse --verify "origin/$effective_base^{commit}" >/dev/null 2>&1; then
        reject "missing base ref origin/$effective_base"
      else
        if ! git -C "$repo_dir" merge-base --is-ancestor "origin/$effective_base" "$head_oid" 2>/dev/null; then
          if ((allow_base_drift)); then
            if ! git -C "$repo_dir" merge-base "origin/$effective_base" "$head_oid" >/dev/null 2>&1; then
              reject "PR head (${head_oid:0:7}) shares no common ancestor with origin/$effective_base"
            else
              mt_rc=0
              git -C "$repo_dir" merge-tree --write-tree "origin/$effective_base" "$head_oid" >/dev/null 2>&1 || mt_rc=$?
              if ((mt_rc == 1)); then
                reject "PR head (${head_oid:0:7}) conflicts with origin/$effective_base"
              elif ((mt_rc != 0)); then
                reject "PR head (${head_oid:0:7}) does not contain origin/$effective_base (merge-tree exit $mt_rc)"
              fi
            fi
          else
            reject "PR head (${head_oid:0:7}) does not contain origin/$effective_base"
          fi
        fi
        # Catch protected-path renames/deletes directly from git diff (--no-renames lists both old and new paths).
        if git -C "$repo_dir" merge-base "origin/$effective_base" "$head_oid" >/dev/null 2>&1; then
          while IFS= read -r -d '' gpath; do
            [[ -n "$gpath" ]] || continue
            if is_protected_path "$gpath"; then
              reject "git diff touches protected path: $gpath"
            fi
            if [[ ${#deny_paths[@]} -gt 0 ]] && matches_any_glob "$gpath" "${deny_paths[@]}"; then
              reject "git diff matches denied path rule: $gpath"
            fi
            if [[ ${#allow_paths[@]} -gt 0 ]] && ! matches_any_glob "$gpath" "${allow_paths[@]}"; then
              reject "git diff outside allowed paths: $gpath"
            fi
          done < <(git -C "$repo_dir" diff --no-renames --name-only -z "origin/$effective_base...$head_oid" 2>/dev/null)
        fi
      fi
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
