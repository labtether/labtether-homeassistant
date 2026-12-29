#!/usr/bin/env bash
set -Eeuo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
selector="${repo_root}/scripts/ci/select-qa-contracts.sh"
tmp_dir="$(mktemp -d "${TMPDIR:-/tmp}/labtether-qa-selector-test.XXXXXX")"
cleanup() {
  rm -rf -- "${tmp_dir}"
}
trap cleanup EXIT

printf '%s\n' "custom_components/labtether/api.py" > "${tmp_dir}/files"
: > "${tmp_dir}/out"
output="$(GITHUB_OUTPUT="${tmp_dir}/out" "${selector}" --files-from "${tmp_dir}/files")"
grep -Fq "QA contract ha-disposable-tls:" <<< "${output}"
grep -Fxq "checks_required=true" "${tmp_dir}/out"
grep -Fxq "test_scope=full" "${tmp_dir}/out"
grep -Fq '"python-label":"3.12"' "${tmp_dir}/out"
grep -Fq '"python-label":"3.14"' "${tmp_dir}/out"

: > "${tmp_dir}/out"
output="$(GITHUB_OUTPUT="${tmp_dir}/out" "${selector}" --mode full)"
grep -Fq "QA contract ha-disposable-tls:" <<< "${output}"
grep -Fxq "test_scope=full" "${tmp_dir}/out"
grep -Fq '"python-label":"3.12"' "${tmp_dir}/out"
grep -Fq '"python-label":"3.14"' "${tmp_dir}/out"

output="$("${selector}" --base 0000000000000000000000000000000000000000 --head HEAD)"
grep -Fq "QA contract ha-disposable-tls:" <<< "${output}"

printf '%s\n' "README.md" "docs/development.md" "docs/qa/2026-07-15-home-assistant-full-qa.md" > "${tmp_dir}/files"
: > "${tmp_dir}/out"
output="$(GITHUB_OUTPUT="${tmp_dir}/out" "${selector}" --files-from "${tmp_dir}/files")"
grep -Fq "No slow QA contracts selected" <<< "${output}"
grep -Fxq "checks_required=false" "${tmp_dir}/out"
grep -Fxq "test_scope=full" "${tmp_dir}/out"
grep -Fq '"python-label":"3.12"' "${tmp_dir}/out"
grep -Fq '"python-label":"3.14"' "${tmp_dir}/out"

printf 'broken\trow\n' > "${tmp_dir}/bad-manifest"
if "${selector}" --files-from "${tmp_dir}/files" --manifest "${tmp_dir}/bad-manifest" >/dev/null 2>&1; then
  echo "malformed QA manifest was accepted" >&2
  exit 1
fi

echo "QA contract selector tests passed"
