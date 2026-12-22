"""Register Feishu and Lark webhook bots and bind cards to native messages."""

import sqlalchemy as sa

from alembic import op

revision = "0500_feishu_channel"
down_revision = "0499_artifact_files"
branch_labels = None
depends_on = None

_EXISTING = "'slack', 'telegram', 'mattermost', 'teams', 'discord', 'sms', 'email', 'imessage', 'matrix', 'google_chat', 'whatsapp'"


def _surfaces(values: str) -> None:
    op.drop_constraint("ck_exposure_surface", "agent_exposures", type_="check")
    op.create_check_constraint("ck_exposure_surface", "agent_exposures", f"surface IN ({values})")


def upgrade() -> None:
    op.add_column("channel_bots", sa.Column("feishu_edition", sa.String(8)))
    op.add_column("channel_bots", sa.Column("feishu_app_id", sa.String(64)))
    op.add_column("channel_bots", sa.Column("feishu_tenant_key", sa.String(128)))
    op.add_column("channel_prompts", sa.Column("native_message_id", sa.String(128)))
    _surfaces(_EXISTING + ", 'feishu'")


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM channel_bots WHERE platform = 'feishu') THEN
                RAISE EXCEPTION 'Remove Feishu/Lark channel registrations before downgrading';
            END IF;
        END $$;
    """)
    _surfaces(_EXISTING)
    op.drop_column("channel_prompts", "native_message_id")
    op.drop_column("channel_bots", "feishu_tenant_key")
    op.drop_column("channel_bots", "feishu_app_id")
    op.drop_column("channel_bots", "feishu_edition")
