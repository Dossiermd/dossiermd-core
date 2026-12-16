"""Site-operator accounts — a SEPARATE credential store from patient ``User`` logins.

The admin console (the standalone ``admin/`` app) authenticates against this table,
never against patient ``users``. Keeping the two realms distinct means an admin
credential and a patient credential share no table, no token audience, and no code
path — a compromised patient login can never reach the operator console, and vice
versa.

``AdminRole`` is stored ``native_enum=False`` (varchar) so adding a role never needs
a migration, mirroring the project's high-churn-enum convention.
"""

from __future__ import annotations

import enum

from sqlalchemy import Boolean, DateTime, Enum, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class AdminRole(str, enum.Enum):
    """Operator privilege tiers. Rank order: support < admin < super_admin."""

    super_admin = "super_admin"  # everything, incl. managing other admins
    admin = "admin"  # manage flags / patient users / data sources, view audit
    support = "support"  # read-only console access


# Higher rank == more privilege. Used by ``require_admin_role``.
ADMIN_ROLE_RANK: dict[AdminRole, int] = {
    AdminRole.support: 0,
    AdminRole.admin: 1,
    AdminRole.super_admin: 2,
}


class AdminUser(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "admin_users"

    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(200))
    role: Mapped[AdminRole] = mapped_column(
        Enum(AdminRole, native_enum=False, length=32),
        default=AdminRole.admin,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Same stateless-JWT revocation signal as patient User.token_version: bumped on
    # password change / deactivation so previously-issued admin tokens stop validating.
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_login_at: Mapped[object | None] = mapped_column(DateTime(timezone=True), default=None)
