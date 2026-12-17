# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from m8flow_core.models.tenant import M8flowTenantModel
from m8flow_backend.models.host_base import HostBase


class DataStoreModel(HostBase):
    """One shared JSON document per tenant and BPMN data-store identifier."""

    __tablename__ = "m8flow_data_store"
    __table_args__ = (CheckConstraint("version > 0", name="ck_m8flow_data_store_version"),)

    m8f_tenant_id: Mapped[str] = mapped_column(
        String(255), ForeignKey(M8flowTenantModel.__table__.c.id), primary_key=True,
    )
    store_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    document: Mapped[Any] = mapped_column(JSON(none_as_null=False), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
