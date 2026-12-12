"""share_url: one link per (owner, filename) instead of per filename

Before this, two users could not both share a file with the same name, and the
lookup by filename alone handed one user another user's link.

Revision ID: 7c1e4b2d9a10
Revises: 2a02384ab925
Create Date: 2026-12-12 14:20:00

"""

from typing import Sequence, Union

from alembic import op

revision: str = "7c1e4b2d9a10"
down_revision: Union[str, None] = "2a02384ab925"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint("share_url_filename_key", "share_url", type_="unique")
    op.create_unique_constraint(
        "uq_share_url_owner_filename", "share_url", ["owner_id", "filename"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_share_url_owner_filename", "share_url", type_="unique")
    op.create_unique_constraint("share_url_filename_key", "share_url", ["filename"])
