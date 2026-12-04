#!/bin/sh

# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

set -eu

SRC="${SRC:-/host_attachments}"
DST="${1:-/data/slack_attachments}"

echo "Syncing Slack attachments..."
echo "  from: $SRC"
echo "  to:   $DST"

mkdir -p "$DST"

cp -f "$SRC"/* "$DST"/ 2>/dev/null || true

echo "Done."
