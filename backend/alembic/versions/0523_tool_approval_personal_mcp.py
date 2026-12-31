"""A parked call records whether it used the run person's own MCP connection.

A shared agent bound to each person's own account still asks before writes.
The person whose credentials the call uses may approve or reject it without
organization-wide `approvals:decide`. The mark is stored when the call parks,
from the personal binding, never inferred from the tool name.

Existing rows stay false. A call parked before this column cannot be told
apart from an organization connection, so it keeps the queue rule until it
is decided or expires.

Revision ID: 0523_tool_approval_personal_mcp
Revises: 0522_model_member_assertion
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0523_tool_approval_personal_mcp"
down_revision: str | None = "0522_model_member_assertion"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tool_approvals",
        sa.Column("personal_mcp", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("tool_approvals", "personal_mcp")
