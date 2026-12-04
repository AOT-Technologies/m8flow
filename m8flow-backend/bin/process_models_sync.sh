#!/bin/sh

# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

set -e

echo "Syncing process models to MinIO..."
mkdir -p /cache
rclone copy minio:m8flow-process-models /cache --config /config/rclone/rclone.conf || true
rclone sync /cache minio:m8flow-process-models --config /config/rclone/rclone.conf
echo "Done."
