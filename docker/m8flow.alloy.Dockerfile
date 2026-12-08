# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

FROM grafana/alloy:v1.22.0

# The upstream image is Ubuntu 24.04. Apply the repository's current security
# updates for gnupg2 and OpenSSL without changing Alloy's entrypoint or user.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*
