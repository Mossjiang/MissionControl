#!/usr/bin/env bash
# Scan issue/skill drafts for references that should not enter a public repo.
# Prints only file:line and a pattern label; never prints the matched text.
set -uo pipefail

if [ "$#" -eq 0 ]; then
  echo "usage: $0 <path> [path...]" >&2
  exit 2
fi

paths=("$@")
exclude=(
  --exclude-dir=.git
  --exclude-dir=.venv
  --exclude-dir=node_modules
  --exclude-dir=runs
  --exclude-dir=spikes
  --exclude-dir=.ua
  --exclude-dir=dist
  --exclude-dir=__pycache__
)

patterns=(
  "absolute-mnt|/mnt/[a-zA-Z]/"
  "absolute-home|/home/[^/ ]+/"
  "windows-absolute|[A-Za-z]:\\\\"
  "jira-url|https?://[^ )]*jira[^ )]*"
  "credential-assignment|(JIRA_PASSWORD|ANTHROPIC_AUTH_TOKEN|AUTOMODEL_API_KEY|API_KEY|SECRET|PASSWORD)[[:space:]]*="
  "ticket-key|\\bERPB-[0-9]+"
)

found=0
for entry in "${patterns[@]}"; do
  label="${entry%%|*}"
  pattern="${entry#*|}"
  matches=$(grep -RInE "${exclude[@]}" -m 50 -- "${pattern}" "${paths[@]}" 2>/dev/null || true)
  if [ -n "$matches" ]; then
    found=1
    printf '%s\n' "$matches" | awk -F: -v label="$label" '{print $1":"$2" [" label "]"}'
  fi
done

if [ "$found" -eq 1 ]; then
  echo "public-reference scan: REVIEW REQUIRED" >&2
  exit 1
fi

echo "public-reference scan: clean"
