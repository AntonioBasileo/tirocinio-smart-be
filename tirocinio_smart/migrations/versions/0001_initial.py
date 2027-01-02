"""The tables of the application.

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# The types as MySQL has them; the other dialect is the SQLite of the tests.
ID = sa.Uuid(native_uuid=False)  # CHAR(32).
DATE_TIME = sa.DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql")
PRECISE_TIME = sa.Time().with_variant(mysql.TIME(fsp=6), "mysql")
LONG_TEXT = sa.Text().with_variant(mysql.LONGTEXT(), "mysql")
UNSIGNED = sa.Integer().with_variant(mysql.INTEGER(unsigned=True), "mysql")
SMALL_UNSIGNED = sa.SmallInteger().with_variant(mysql.SMALLINT(unsigned=True), "mysql")


def upgrade() -> None:
    op.create_table(
        "tirocinio_smart_appsettings",
        sa.Column("id", SMALL_UNSIGNED, nullable=False, autoincrement=False),
        sa.Column("version", UNSIGNED, nullable=False),
        sa.Column("feedback", sa.Boolean(), nullable=False),
        sa.Column("proposals", sa.Boolean(), nullable=False),
        sa.Column("recommendations", sa.Boolean(), nullable=False),
        sa.Column("trainee_code_required", sa.Boolean(), nullable=False),
        sa.Column("register_max_hours_per_day", SMALL_UNSIGNED, nullable=True),
        sa.Column("register_weekends_allowed", sa.Boolean(), nullable=False),
        sa.Column("register_entry_deadline_days", SMALL_UNSIGNED, nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("id = 1", name="app_settings_single_row"),
        sa.CheckConstraint(
            "register_entry_deadline_days IS NULL OR register_entry_deadline_days BETWEEN 0 AND 365",
            name="entry_deadline_days_range",
        ),
        sa.CheckConstraint(
            "register_max_hours_per_day IS NULL OR register_max_hours_per_day BETWEEN 1 AND 24",
            name="max_hours_per_day_range",
        ),
    )
    op.create_table(
        "tirocinio_smart_hostorganization",
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("vat_number", sa.String(20), nullable=False),
        sa.Column("city", sa.String(100), nullable=True),
        sa.Column("website", sa.String(200), nullable=True),
        sa.Column("description", LONG_TEXT, nullable=True),
        sa.Column("agreement_status", sa.String(16), nullable=False),
        sa.Column("id", ID, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("vat_number"),
    )
    op.create_table(
        "tirocinio_smart_internshiphourssettings",
        sa.Column("id", SMALL_UNSIGNED, nullable=False, autoincrement=False),
        sa.Column("hours", UNSIGNED, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("hours > 0", name="default_hours_positive"),
        sa.CheckConstraint("id = 1", name="hours_settings_single_row"),
    )
    op.create_table(
        "tirocinio_smart_loginthrottle",
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("account", sa.String(64), nullable=False),
        sa.Column("attempts", UNSIGNED, nullable=False),
        sa.Column("expires_at", DATE_TIME, nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_index(
        "ix_tirocinio_smart_loginthrottle_account", "tirocinio_smart_loginthrottle", ["account"]
    )
    op.create_index(
        "ix_tirocinio_smart_loginthrottle_expires_at",
        "tirocinio_smart_loginthrottle",
        ["expires_at"],
    )
    op.create_table(
        "tirocinio_smart_oauthclient",
        sa.Column("client_id", sa.String(100), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("redirect_uris", LONG_TEXT, nullable=False),
        sa.PrimaryKeyConstraint("client_id"),
    )
    op.create_table(
        "tirocinio_smart_user",
        sa.Column("password", sa.String(128), nullable=False),
        sa.Column("last_login", DATE_TIME, nullable=True),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("first_name", sa.String(100), nullable=False),
        sa.Column("last_name", sa.String(100), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("host_organization_id", ID, nullable=True),
        sa.Column("is_superuser", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("session_epoch", UNSIGNED, nullable=False),
        sa.Column("temporary_password_expires_at", DATE_TIME, nullable=True),
        sa.Column("id", ID, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["host_organization_id"], ["tirocinio_smart_hostorganization.id"]),
        sa.CheckConstraint(
            "(role = 'HOST_TUTOR' AND host_organization_id IS NOT NULL) OR (role <> 'HOST_TUTOR' AND host_organization_id IS NULL)",
            name="only_host_tutors_have_an_organization",
        ),
        sa.UniqueConstraint("email"),
    )
    op.create_index(
        "ix_tirocinio_smart_user_host_organization_id",
        "tirocinio_smart_user",
        ["host_organization_id"],
    )
    op.create_table(
        "tirocinio_smart_accesstoken",
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("user_id", ID, nullable=False),
        sa.Column("client_id", sa.String(100), nullable=False),
        sa.Column("scope", sa.String(100), nullable=False),
        sa.Column("expires_at", DATE_TIME, nullable=False),
        sa.Column("session_epoch", UNSIGNED, nullable=False),
        sa.PrimaryKeyConstraint("checksum"),
        sa.ForeignKeyConstraint(
            ["client_id"], ["tirocinio_smart_oauthclient.client_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["tirocinio_smart_user.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_tirocinio_smart_accesstoken_client_id", "tirocinio_smart_accesstoken", ["client_id"]
    )
    op.create_index(
        "ix_tirocinio_smart_accesstoken_expires_at", "tirocinio_smart_accesstoken", ["expires_at"]
    )
    op.create_index(
        "ix_tirocinio_smart_accesstoken_user_id", "tirocinio_smart_accesstoken", ["user_id"]
    )
    op.create_table(
        "tirocinio_smart_authorizationcode",
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("user_id", ID, nullable=False),
        sa.Column("client_id", sa.String(100), nullable=False),
        sa.Column("redirect_uri", LONG_TEXT, nullable=False),
        sa.Column("code_challenge", sa.String(128), nullable=False),
        sa.Column("code_challenge_method", sa.String(10), nullable=False),
        sa.Column("scope", sa.String(100), nullable=False),
        sa.Column("expires_at", DATE_TIME, nullable=False),
        sa.Column("session_epoch", UNSIGNED, nullable=False),
        sa.Column("authenticated_at", DATE_TIME, nullable=False),
        sa.PrimaryKeyConstraint("checksum"),
        sa.ForeignKeyConstraint(
            ["client_id"], ["tirocinio_smart_oauthclient.client_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["tirocinio_smart_user.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_tirocinio_smart_authorizationcode_client_id",
        "tirocinio_smart_authorizationcode",
        ["client_id"],
    )
    op.create_index(
        "ix_tirocinio_smart_authorizationcode_expires_at",
        "tirocinio_smart_authorizationcode",
        ["expires_at"],
    )
    op.create_index(
        "ix_tirocinio_smart_authorizationcode_user_id",
        "tirocinio_smart_authorizationcode",
        ["user_id"],
    )
    op.create_table(
        "tirocinio_smart_loginsession",
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("user_id", ID, nullable=False),
        sa.Column("session_epoch", UNSIGNED, nullable=False),
        sa.Column("authenticated_at", DATE_TIME, nullable=False),
        sa.Column("expires_at", DATE_TIME, nullable=False),
        sa.PrimaryKeyConstraint("digest"),
        sa.ForeignKeyConstraint(["user_id"], ["tirocinio_smart_user.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_tirocinio_smart_loginsession_expires_at", "tirocinio_smart_loginsession", ["expires_at"]
    )
    op.create_index(
        "ix_tirocinio_smart_loginsession_user_id", "tirocinio_smart_loginsession", ["user_id"]
    )
    op.create_table(
        "tirocinio_smart_offer",
        sa.Column("host_organization_id", ID, nullable=False),
        sa.Column("host_tutor_id", ID, nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", LONG_TEXT, nullable=False),
        sa.Column("required_hours", UNSIGNED, nullable=False),
        sa.Column("hard_skills", sa.JSON(), nullable=False),
        sa.Column("soft_skills", sa.JSON(), nullable=False),
        sa.Column("location", sa.String(200), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("skills_search", LONG_TEXT, nullable=False),
        sa.Column("id", ID, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["host_organization_id"], ["tirocinio_smart_hostorganization.id"]),
        sa.ForeignKeyConstraint(["host_tutor_id"], ["tirocinio_smart_user.id"]),
        sa.CheckConstraint("required_hours > 0", name="offer_hours_positive"),
    )
    op.create_index(
        "ix_tirocinio_smart_offer_host_organization_id",
        "tirocinio_smart_offer",
        ["host_organization_id"],
    )
    op.create_index(
        "ix_tirocinio_smart_offer_host_tutor_id", "tirocinio_smart_offer", ["host_tutor_id"]
    )
    op.create_table(
        "tirocinio_smart_refreshtoken",
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("user_id", ID, nullable=False),
        sa.Column("client_id", sa.String(100), nullable=False),
        sa.Column("scope", sa.String(100), nullable=False),
        sa.Column("family", ID, nullable=False),
        sa.Column("access_checksum", sa.String(64), nullable=False),
        sa.Column("session_epoch", UNSIGNED, nullable=False),
        sa.Column("authenticated_at", DATE_TIME, nullable=False),
        sa.Column("revoked_at", DATE_TIME, nullable=True),
        sa.PrimaryKeyConstraint("checksum"),
        sa.ForeignKeyConstraint(
            ["client_id"], ["tirocinio_smart_oauthclient.client_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["tirocinio_smart_user.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_tirocinio_smart_refreshtoken_access_checksum",
        "tirocinio_smart_refreshtoken",
        ["access_checksum"],
    )
    op.create_index(
        "ix_tirocinio_smart_refreshtoken_authenticated_at",
        "tirocinio_smart_refreshtoken",
        ["authenticated_at"],
    )
    op.create_index(
        "ix_tirocinio_smart_refreshtoken_client_id", "tirocinio_smart_refreshtoken", ["client_id"]
    )
    op.create_index(
        "ix_tirocinio_smart_refreshtoken_family", "tirocinio_smart_refreshtoken", ["family"]
    )
    op.create_index(
        "ix_tirocinio_smart_refreshtoken_user_id", "tirocinio_smart_refreshtoken", ["user_id"]
    )
    op.create_table(
        "tirocinio_smart_traineeprofile",
        sa.Column("user_id", ID, nullable=False),
        sa.Column("trainee_code", sa.String(20), nullable=True),
        sa.Column("hard_skills", sa.JSON(), nullable=False),
        sa.Column("soft_skills", sa.JSON(), nullable=False),
        sa.Column("promoter_tutor_id", ID, nullable=True),
        sa.PrimaryKeyConstraint("user_id"),
        sa.ForeignKeyConstraint(["promoter_tutor_id"], ["tirocinio_smart_user.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["tirocinio_smart_user.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("trainee_code"),
    )
    op.create_index(
        "ix_tirocinio_smart_traineeprofile_promoter_tutor_id",
        "tirocinio_smart_traineeprofile",
        ["promoter_tutor_id"],
    )
    op.create_table(
        "tirocinio_smart_internship",
        sa.Column("trainee_id", ID, nullable=False),
        sa.Column("promoter_tutor_id", ID, nullable=False),
        sa.Column("offer_id", ID, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("required_hours", UNSIGNED, nullable=False),
        sa.Column("requested_at", DATE_TIME, nullable=False),
        sa.Column("started_at", DATE_TIME, nullable=True),
        sa.Column("completed_at", DATE_TIME, nullable=True),
        sa.Column("interrupted_at", DATE_TIME, nullable=True),
        sa.Column("interruption_reason", LONG_TEXT, nullable=True),
        sa.Column("rejection_reason", LONG_TEXT, nullable=True),
        sa.Column("rejected_by", sa.String(16), nullable=True),
        sa.Column("open_trainee_id", ID, nullable=True),
        sa.Column("id", ID, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["offer_id"], ["tirocinio_smart_offer.id"]),
        sa.ForeignKeyConstraint(["promoter_tutor_id"], ["tirocinio_smart_user.id"]),
        sa.ForeignKeyConstraint(["trainee_id"], ["tirocinio_smart_user.id"]),
        sa.UniqueConstraint("open_trainee_id"),
    )
    op.create_index(
        "ix_tirocinio_smart_internship_offer_id", "tirocinio_smart_internship", ["offer_id"]
    )
    op.create_index(
        "ix_tirocinio_smart_internship_promoter_tutor_id",
        "tirocinio_smart_internship",
        ["promoter_tutor_id"],
    )
    op.create_index(
        "ix_tirocinio_smart_internship_trainee_id", "tirocinio_smart_internship", ["trainee_id"]
    )
    op.create_table(
        "tirocinio_smart_proposal",
        sa.Column("trainee_id", ID, nullable=False),
        sa.Column("promoter_tutor_id", ID, nullable=False),
        sa.Column("offer_id", ID, nullable=False),
        sa.Column("message", LONG_TEXT, nullable=True),
        sa.Column("created_at", DATE_TIME, nullable=False),
        sa.Column("id", ID, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["offer_id"], ["tirocinio_smart_offer.id"]),
        sa.ForeignKeyConstraint(["promoter_tutor_id"], ["tirocinio_smart_user.id"]),
        sa.ForeignKeyConstraint(["trainee_id"], ["tirocinio_smart_user.id"]),
    )
    op.create_index(
        "ix_tirocinio_smart_proposal_offer_id", "tirocinio_smart_proposal", ["offer_id"]
    )
    op.create_index(
        "ix_tirocinio_smart_proposal_promoter_tutor_id",
        "tirocinio_smart_proposal",
        ["promoter_tutor_id"],
    )
    op.create_index(
        "ix_tirocinio_smart_proposal_trainee_id", "tirocinio_smart_proposal", ["trainee_id"]
    )
    op.create_table(
        "tirocinio_smart_feedback",
        sa.Column("internship_id", ID, nullable=False),
        sa.Column("author_id", ID, nullable=False),
        sa.Column("text", LONG_TEXT, nullable=False),
        sa.Column("created_at", DATE_TIME, nullable=False),
        sa.Column("id", ID, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["author_id"], ["tirocinio_smart_user.id"]),
        sa.ForeignKeyConstraint(["internship_id"], ["tirocinio_smart_internship.id"]),
    )
    op.create_index(
        "ix_tirocinio_smart_feedback_author_id", "tirocinio_smart_feedback", ["author_id"]
    )
    op.create_index(
        "ix_tirocinio_smart_feedback_internship_id", "tirocinio_smart_feedback", ["internship_id"]
    )
    op.create_table(
        "tirocinio_smart_notification",
        sa.Column("user_id", ID, nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("internship_id", ID, nullable=True),
        sa.Column("offer_id", ID, nullable=True),
        sa.Column("promoter_tutor_id", ID, nullable=True),
        sa.Column("host_organization_id", ID, nullable=True),
        sa.Column("host_tutor_id", ID, nullable=True),
        sa.Column("administrator_id", ID, nullable=True),
        sa.Column("actor_id", ID, nullable=True),
        sa.Column("created_at", DATE_TIME, nullable=False),
        sa.Column("read_at", DATE_TIME, nullable=True),
        sa.Column("id", ID, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["actor_id"], ["tirocinio_smart_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["administrator_id"], ["tirocinio_smart_user.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["host_organization_id"], ["tirocinio_smart_hostorganization.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["host_tutor_id"], ["tirocinio_smart_user.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["internship_id"], ["tirocinio_smart_internship.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["offer_id"], ["tirocinio_smart_offer.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["promoter_tutor_id"], ["tirocinio_smart_user.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["tirocinio_smart_user.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("internship_id", "type", name="one_notification_per_type"),
    )
    op.create_index(
        "ix_tirocinio_smart_notification_actor_id", "tirocinio_smart_notification", ["actor_id"]
    )
    op.create_index(
        "ix_tirocinio_smart_notification_administrator_id",
        "tirocinio_smart_notification",
        ["administrator_id"],
    )
    op.create_index(
        "ix_tirocinio_smart_notification_host_organization_id",
        "tirocinio_smart_notification",
        ["host_organization_id"],
    )
    op.create_index(
        "ix_tirocinio_smart_notification_host_tutor_id",
        "tirocinio_smart_notification",
        ["host_tutor_id"],
    )
    op.create_index(
        "ix_tirocinio_smart_notification_internship_id",
        "tirocinio_smart_notification",
        ["internship_id"],
    )
    op.create_index(
        "ix_tirocinio_smart_notification_offer_id", "tirocinio_smart_notification", ["offer_id"]
    )
    op.create_index(
        "ix_tirocinio_smart_notification_promoter_tutor_id",
        "tirocinio_smart_notification",
        ["promoter_tutor_id"],
    )
    op.create_index(
        "ix_tirocinio_smart_notification_user_id", "tirocinio_smart_notification", ["user_id"]
    )
    op.create_table(
        "tirocinio_smart_registerentry",
        sa.Column("internship_id", ID, nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("start_time", PRECISE_TIME, nullable=False),
        sa.Column("end_time", PRECISE_TIME, nullable=False),
        sa.Column("minutes", UNSIGNED, nullable=False),
        sa.Column("activity", sa.String(1000), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("rejection_reason", LONG_TEXT, nullable=True),
        sa.Column("created_by_id", ID, nullable=False),
        sa.Column("approved_at", DATE_TIME, nullable=True),
        sa.Column("version", UNSIGNED, nullable=False),
        sa.Column("id", ID, nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["created_by_id"], ["tirocinio_smart_user.id"]),
        sa.ForeignKeyConstraint(["internship_id"], ["tirocinio_smart_internship.id"]),
        sa.CheckConstraint("end_time > start_time", name="entry_end_after_start"),
    )
    op.create_index(
        "ix_tirocinio_smart_registerentry_created_by_id",
        "tirocinio_smart_registerentry",
        ["created_by_id"],
    )
    op.create_index(
        "registerentry_internship_date_idx",
        "tirocinio_smart_registerentry",
        ["internship_id", "date", "start_time"],
    )


def downgrade() -> None:
    op.drop_table("tirocinio_smart_registerentry")
    op.drop_table("tirocinio_smart_notification")
    op.drop_table("tirocinio_smart_feedback")
    op.drop_table("tirocinio_smart_proposal")
    op.drop_table("tirocinio_smart_internship")
    op.drop_table("tirocinio_smart_traineeprofile")
    op.drop_table("tirocinio_smart_refreshtoken")
    op.drop_table("tirocinio_smart_offer")
    op.drop_table("tirocinio_smart_loginsession")
    op.drop_table("tirocinio_smart_authorizationcode")
    op.drop_table("tirocinio_smart_accesstoken")
    op.drop_table("tirocinio_smart_user")
    op.drop_table("tirocinio_smart_oauthclient")
    op.drop_table("tirocinio_smart_loginthrottle")
    op.drop_table("tirocinio_smart_internshiphourssettings")
    op.drop_table("tirocinio_smart_hostorganization")
    op.drop_table("tirocinio_smart_appsettings")
