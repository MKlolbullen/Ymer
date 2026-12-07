"""Persistent specification, build and release lineage.

Revision ID: 0027
Revises: 0026
"""

import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lineage_edges",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("anchor_page_id", sa.UUID(), nullable=False),
        sa.Column("source_type", sa.String(20), nullable=False),
        sa.Column("source_id", sa.UUID(), nullable=False),
        sa.Column("target_type", sa.String(20), nullable=False),
        sa.Column("target_id", sa.UUID(), nullable=False),
        sa.Column("relation", sa.String(30), nullable=False),
        sa.Column("run_id", sa.UUID(), nullable=True),
        sa.Column("release_id", sa.UUID(), nullable=True),
        sa.Column("proposal_id", sa.UUID(), nullable=True),
        sa.Column("created_by_agent", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lineage_edges")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_lineage_edges_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["anchor_page_id", "workspace_id"],
            ["pages.id", "pages.workspace_id"],
            name="fk_lineage_anchor_same_workspace",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["factory_runs.id"],
            name=op.f("fk_lineage_edges_run_id_factory_runs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["release_id"],
            ["factory_releases.id"],
            name=op.f("fk_lineage_edges_release_id_factory_releases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["proposal_id"],
            ["proposals.id"],
            name=op.f("fk_lineage_edges_proposal_id_proposals"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "source_type IN ('page', 'run', 'release', 'proposal')"
            " AND target_type IN ('page', 'run', 'release', 'proposal')",
            name=op.f("ck_lineage_edges_node_types"),
        ),
        sa.CheckConstraint(
            "relation IN ('generated_by', 'updated_by', 'derived_from', 'evidence_for')",
            name=op.f("ck_lineage_edges_relation"),
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "source_type",
            "source_id",
            "target_type",
            "target_id",
            "relation",
            name="uq_lineage_edge",
        ),
    )
    for side in ("source", "target"):
        op.create_index(
            f"ix_lineage_{side}",
            "lineage_edges",
            ["workspace_id", f"{side}_type", f"{side}_id", "created_at"],
        )
    # Backfill only relationships explicitly recorded by the old domain models.
    op.execute("""
        INSERT INTO lineage_edges
          (workspace_id, anchor_page_id, source_type, source_id, target_type, target_id,
           relation, proposal_id, created_by_agent, created_at)
        SELECT p.workspace_id, p.id, 'page', p.id, 'proposal', q.id,
               CASE WHEN q.kind = 'rename_page' THEN 'updated_by' ELSE 'generated_by' END,
               q.id, q.source_run_id IS NOT NULL, coalesce(q.reviewed_at, q.updated_at)
        FROM proposals q
        JOIN pages p ON p.id = q.result_page_id AND p.workspace_id = q.workspace_id
        WHERE q.status = 'accepted'
        ON CONFLICT ON CONSTRAINT uq_lineage_edge DO NOTHING
    """)
    op.execute("""
        INSERT INTO lineage_edges
          (workspace_id, anchor_page_id, source_type, source_id, target_type, target_id,
           relation, run_id, proposal_id, created_by_agent, created_at)
        SELECT p.workspace_id, p.id, 'page', p.id, 'run', r.id,
               'generated_by', r.id, q.id, true, coalesce(q.reviewed_at, q.updated_at)
        FROM proposals q
        JOIN pages p ON p.id = q.result_page_id AND p.workspace_id = q.workspace_id
        JOIN factory_runs r ON r.id = q.source_run_id
        JOIN pages f ON f.id = r.factory_id AND f.workspace_id = q.workspace_id
        WHERE q.status = 'accepted' AND q.kind = 'create_page'
        ON CONFLICT ON CONSTRAINT uq_lineage_edge DO NOTHING
    """)
    op.execute("""
        INSERT INTO lineage_edges
          (workspace_id, anchor_page_id, source_type, source_id, target_type, target_id,
           relation, run_id, created_by_agent, created_at)
        SELECT p.workspace_id, p.id, 'page', p.id, 'run', r.id,
               'updated_by', r.id, true, coalesce(r.finished_at, r.created_at)
        FROM factory_runs r JOIN pages p ON p.id = r.factory_id
        WHERE r.status = 'passed'
        ON CONFLICT ON CONSTRAINT uq_lineage_edge DO NOTHING
    """)
    op.execute("""
        INSERT INTO lineage_edges
          (workspace_id, anchor_page_id, source_type, source_id, target_type, target_id,
           relation, release_id, created_by_agent, created_at)
        SELECT p.workspace_id, p.id, 'release', l.id, 'page', p.id,
               'derived_from', l.id, false, l.created_at
        FROM factory_releases l JOIN pages p ON p.id = l.factory_id
        ON CONFLICT ON CONSTRAINT uq_lineage_edge DO NOTHING
    """)
    op.execute("""
        INSERT INTO lineage_edges
          (workspace_id, anchor_page_id, source_type, source_id, target_type, target_id,
           relation, run_id, release_id, created_by_agent, created_at)
        SELECT p.workspace_id, p.id, 'release', l.id, 'run', r.id,
               'generated_by', r.id, l.id, true, l.created_at
        FROM factory_releases l
        JOIN pages p ON p.id = l.factory_id
        JOIN factory_runs r ON r.id = l.run_id AND r.factory_id = l.factory_id
        ON CONFLICT ON CONSTRAINT uq_lineage_edge DO NOTHING
    """)


def downgrade() -> None:
    op.drop_table("lineage_edges")
