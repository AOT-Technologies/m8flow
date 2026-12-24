# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from m8flow_backend.models.host_base import HostBase

CANCEL_REASON_MAX_LENGTH = 2000


class ProcessInstanceCancellationModel(HostBase):
    """Who cancelled a process instance, when, and why.

    Core records ``process_instance_cancel_requested`` with the acting user but
    has nowhere to keep a reason, so the host stores it here, one row per
    accepted cancel. Schema matches
    migrations/versions/process_instance_cancellation.py -- keep in sync.
    """

    __tablename__ = "m8flow_process_instance_cancellation"
    # Explicit name: the ix_host_<table>_<column> convention exceeds PostgreSQL's 63 characters.
    __table_args__ = (
        Index("ix_m8flow_pi_cancellation_tenant_instance", "m8f_tenant_id", "process_instance_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    m8f_tenant_id: Mapped[str] = mapped_column(String(255), nullable=False)
    process_instance_id: Mapped[int] = mapped_column(Integer, nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
