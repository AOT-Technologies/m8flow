# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from m8flow_backend.models.host_base import HostBase


class DmnLibraryEntry(HostBase):
    """A tenant's shared DMN file and its editable draft."""

    __tablename__ = "m8flow_dmn_library"

    m8f_tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    working_xml: Mapped[str] = mapped_column(Text, nullable=False)
    working_revision: Mapped[str] = mapped_column(String(32), nullable=False)
    # Kept when the entry is deleted, so a version number never names two contents.
    latest_version: Mapped[int | None] = mapped_column(Integer)
    deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DmnLibraryVersion(HostBase):
    """One published version. Rows are inserted once and never updated."""

    __tablename__ = "m8flow_dmn_library_version"

    m8f_tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    dmn_xml: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    published_by: Mapped[str] = mapped_column(String(255), nullable=False)
