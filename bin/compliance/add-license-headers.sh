#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
# SPDX-License-Identifier: Apache-2.0
#
# Adds the m8flow SPDX copyright and license header to source files, in the
# comment style of each file type. Files that already have one are left alone.
#
# Usage: bin/compliance/add-license-headers.sh <file>...
#          e.g. bin/compliance/add-license-headers.sh $(git diff --name-only --diff-filter=A main)
#        bin/compliance/add-license-headers.sh --all     header every source file
#        bin/compliance/add-license-headers.sh --check   list source files without
#                                                        a header; exit 1 if any

set -euo pipefail

REUSE_VERSION="5.0.2"

# Tracked source files that must carry a header, relative to the repository
# root. Files without comment syntax (JSON, BPMN, images, lockfiles) and
# Markdown are covered by REUSE.toml instead. Merged Alembic migrations are
# immutable (AGENTS.md); new ones get the header from migrations/script.py.mako.
source_files() {
  git ls-files -- \
    '*.py' '*.ts' '*.tsx' '*.js' '*.mjs' '*.cjs' '*.java' '*.sh' '*.ps1' \
    '*.css' '*.html' '*.ftl' '*.mako' '*.yml' '*.yaml' '*.toml' '*Dockerfile' '*/bin/*' \
    ':!:*/migrations/versions/*' ':!:*/target/*' ':!:REUSE.toml'
}

has_header() {
  grep -q 'SPDX-FileCopyrightText' "$1" && grep -q 'SPDX-License-Identifier' "$1"
}

case "${1:-}" in
  "") echo "Usage: $0 <file>... | --all | --check" >&2; exit 2 ;;
  --check)
    cd "$(git rev-parse --show-toplevel)"
    missing=0
    while IFS= read -r file; do
      [[ -f "${file}" ]] && ! has_header "${file}" && { echo "No SPDX header: ${file}"; missing=1; }
    done < <(source_files)
    [[ ${missing} -eq 0 ]] && echo "Every source file has an SPDX header."
    exit "${missing}" ;;
  --all) cd "$(git rev-parse --show-toplevel)"; mapfile -t candidates < <(source_files) ;;
  *) candidates=("$@") ;;
esac

files=()
for file in "${candidates[@]}"; do
  [[ -f "${file}" ]] || continue
  # No comment syntax: REUSE.toml declares their license instead of a
  # .license sidecar file.
  case "${file}" in
    *.json|*.lock|*.png|*.jpg|*.jpeg|*.gif|*.webp|*.ico|*.svg|*.woff|*.woff2|*.ttf|*.eot|*.zip|*.whl|*.bpmn|*.dmn|*.xml) continue ;;
  esac
  has_header "${file}" && continue
  files+=("${file}")
done
[[ ${#files[@]} -eq 0 ]] && { echo "Every file already has a header."; exit 0; }

# A leading UTF-8 BOM hides a shebang from reuse, which would then put the
# header above it and leave the BOM mid-file (a Python SyntaxError).
printf '%s\0' "${files[@]}" | xargs -0 -n 200 sed -i '1s/^\xEF\xBB\xBF//'

# Reads NUL-separated paths from stdin. Batches keep each command line short
# enough for Windows.
annotate() {
  xargs -0 -n 200 uvx "reuse==${REUSE_VERSION}" annotate --copyright "AOT Technologies Inc." \
    --year "$(date +%Y)" --license Apache-2.0 --copyright-prefix spdx "$@"
}

# reuse doesn't recognize Dockerfiles named `*.Dockerfile` or extensionless
# scripts, so give those `#` comments.
hash_style=() others=()
for file in "${files[@]}"; do
  base="${file##*/}"
  if [[ "${base}" == *Dockerfile || "${base}" != *.* ]]; then
    hash_style+=("${file}")
  else
    others+=("${file}")
  fi
done
[[ ${#hash_style[@]} -gt 0 ]] && printf '%s\0' "${hash_style[@]}" | annotate --style python
[[ ${#others[@]} -gt 0 ]] && printf '%s\0' "${others[@]}" | annotate --skip-unrecognised
exit 0
