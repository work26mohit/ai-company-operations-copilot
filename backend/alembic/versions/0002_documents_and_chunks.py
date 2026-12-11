"""Documents and document_chunks tables for Phase 2 knowledge ingestion.

Revision ID: 0002_documents_and_chunks
Revises: 0001_initial_auth
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002_documents_and_chunks"
down_revision: str | Sequence[str] | None = "0001_initial_auth"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create documents table, document_chunks table, and faiss_id sequence."""
    op.execute(sa.text("CREATE SEQUENCE document_chunks_faiss_id_seq START WITH 1 INCREMENT BY 1"))

    op.create_table(
        "documents",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("sanitized_filename", sa.String(length=255), nullable=False),
        sa.Column("file_type", sa.String(length=16), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("file_size", sa.BigInteger(), nullable=False),
        sa.Column("sha256_checksum", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("processing_status", sa.String(length=32), nullable=False),
        sa.Column("processing_error", sa.Text(), nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("embedding_provider", sa.String(length=64), nullable=True),
        sa.Column("embedding_model", sa.String(length=128), nullable=True),
        sa.Column("embedding_dimension", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "processing_status IN ('uploaded', 'queued', 'processing', 'completed', 'failed')",
            name="ck_documents_document_status_valid",
        ),
        sa.CheckConstraint(
            "file_type IN ('pdf', 'docx', 'csv', 'txt')",
            name="ck_documents_document_type_valid",
        ),
        sa.ForeignKeyConstraint(
            ["owner_user_id"],
            ["users.id"],
            name="fk_documents_owner_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_documents"),
        sa.UniqueConstraint("storage_key", name="uq_documents_storage_key"),
        sa.UniqueConstraint("owner_user_id", "sha256_checksum", name="uq_documents_owner_checksum"),
    )
    op.create_index("ix_documents_owner_user_id", "documents", ["owner_user_id"], unique=False)
    op.create_index("ix_documents_sha256_checksum", "documents", ["sha256_checksum"], unique=False)
    op.create_index(
        "ix_documents_owner_status",
        "documents",
        ["owner_user_id", "processing_status"],
        unique=False,
    )
    op.create_index(
        "ix_documents_owner_created",
        "documents",
        ["owner_user_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "document_chunks",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column(
            "faiss_vector_id",
            sa.BigInteger(),
            server_default=sa.text("nextval('document_chunks_faiss_id_seq')"),
            nullable=False,
        ),
        sa.Column("chunk_text", sa.Text(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("section_title", sa.String(length=255), nullable=True),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_document_chunks_document_id_documents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_user_id"],
            ["users.id"],
            name="fk_document_chunks_owner_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_document_chunks"),
        sa.UniqueConstraint("document_id", "chunk_index", name="uq_document_chunks_doc_idx"),
        sa.UniqueConstraint("faiss_vector_id", name="uq_document_chunks_faiss_vector_id"),
    )
    op.create_index("ix_document_chunks_document_id", "document_chunks", ["document_id"], unique=False)
    op.create_index(
        "ix_document_chunks_owner_user_id",
        "document_chunks",
        ["owner_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_document_chunks_owner_doc",
        "document_chunks",
        ["owner_user_id", "document_id"],
        unique=False,
    )


def downgrade() -> None:
    """Drop document_chunks, documents, and faiss_id sequence."""
    op.drop_index("ix_document_chunks_owner_doc", table_name="document_chunks")
    op.drop_index("ix_document_chunks_owner_user_id", table_name="document_chunks")
    op.drop_index("ix_document_chunks_document_id", table_name="document_chunks")
    op.drop_table("document_chunks")

    op.drop_index("ix_documents_owner_created", table_name="documents")
    op.drop_index("ix_documents_owner_status", table_name="documents")
    op.drop_index("ix_documents_sha256_checksum", table_name="documents")
    op.drop_index("ix_documents_owner_user_id", table_name="documents")
    op.drop_table("documents")

    op.execute(sa.text("DROP SEQUENCE IF EXISTS document_chunks_faiss_id_seq"))
