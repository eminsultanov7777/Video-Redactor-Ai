"""Jobs, job steps and job logs (milestone M1).

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-20
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('jobs',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('type', sa.String(length=64), nullable=False),
    sa.Column('status', sa.String(length=24), nullable=False),
    sa.Column('version', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('priority', sa.Integer(), server_default=sa.text('100'), nullable=False),
    sa.Column('project_id', sa.String(length=40), nullable=True),
    sa.Column('payload_json', sa.Text(), server_default=sa.text("'{}'"), nullable=False),
    sa.Column('result_json', sa.Text(), nullable=True),
    sa.Column('retry_policy', sa.String(length=16), nullable=False),
    sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('max_attempts', sa.Integer(), server_default=sa.text('3'), nullable=False),
    sa.Column('lease_owner', sa.String(length=64), nullable=True),
    sa.Column('lease_expires_at', sa.String(length=27), nullable=True),
    sa.Column('heartbeat_at', sa.String(length=27), nullable=True),
    sa.Column('progress', sa.Float(), server_default=sa.text('0'), nullable=False),
    sa.Column('progress_note', sa.String(length=200), nullable=True),
    sa.Column('cancel_requested', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('error_redacted', sa.Text(), nullable=True),
    sa.Column('retry_of', sa.String(length=40), nullable=True),
    sa.Column('idempotency_key', sa.String(length=128), nullable=True),
    sa.Column('created_at', sa.String(length=27), nullable=False),
    sa.Column('started_at', sa.String(length=27), nullable=True),
    sa.Column('finished_at', sa.String(length=27), nullable=True),
    sa.CheckConstraint("retry_policy IN ('resume', 'fail', 'verify')", name=op.f('ck_jobs_retry_policy')),
    sa.CheckConstraint("status <> 'running' OR (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)", name=op.f('ck_jobs_running_has_lease')),
    sa.CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'interrupted', 'needs_verification')", name=op.f('ck_jobs_status')),
    sa.CheckConstraint('attempts >= 0 AND max_attempts >= 1', name=op.f('ck_jobs_attempts')),
    sa.CheckConstraint('cancel_requested IN (0, 1)', name=op.f('ck_jobs_cancel_requested_bool')),
    sa.CheckConstraint('json_valid(payload_json)', name=op.f('ck_jobs_payload_json_valid')),
    sa.CheckConstraint('progress >= 0 AND progress <= 1', name=op.f('ck_jobs_progress_range')),
    sa.CheckConstraint('result_json IS NULL OR json_valid(result_json)', name=op.f('ck_jobs_result_json_valid')),
    sa.ForeignKeyConstraint(['retry_of'], ['jobs.id'], name=op.f('fk_jobs_retry_of_jobs')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_jobs')),
    sa.UniqueConstraint('idempotency_key', name=op.f('uq_jobs_idempotency_key'))
    )
    with op.batch_alter_table('jobs', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_jobs_created_at'), ['created_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_jobs_status_priority_created_at'), ['status', 'priority', 'created_at'], unique=False)

    op.create_table('job_logs',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('job_id', sa.String(length=40), nullable=False),
    sa.Column('ts', sa.String(length=27), nullable=False),
    sa.Column('level', sa.String(length=8), nullable=False),
    sa.Column('message_redacted', sa.Text(), nullable=False),
    sa.CheckConstraint("level IN ('info', 'warning', 'error')", name=op.f('ck_job_logs_level')),
    sa.ForeignKeyConstraint(['job_id'], ['jobs.id'], name=op.f('fk_job_logs_job_id_jobs')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_job_logs'))
    )
    with op.batch_alter_table('job_logs', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_job_logs_job_id_id'), ['job_id', 'id'], unique=False)

    op.create_table('job_steps',
    sa.Column('job_id', sa.String(length=40), nullable=False),
    sa.Column('name', sa.String(length=64), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('output_path', sa.Text(), nullable=True),
    sa.Column('sha256', sa.String(length=64), nullable=True),
    sa.Column('size_bytes', sa.Integer(), nullable=True),
    sa.Column('started_at', sa.String(length=27), nullable=False),
    sa.Column('finished_at', sa.String(length=27), nullable=True),
    sa.CheckConstraint("status IN ('running', 'succeeded')", name=op.f('ck_job_steps_status')),
    sa.CheckConstraint('(output_path IS NULL) = (sha256 IS NULL)', name=op.f('ck_job_steps_output_hash_pair')),
    sa.ForeignKeyConstraint(['job_id'], ['jobs.id'], name=op.f('fk_job_steps_job_id_jobs')),
    sa.PrimaryKeyConstraint('job_id', 'name', name=op.f('pk_job_steps'))
    )


def downgrade() -> None:
    op.drop_table('job_steps')
    with op.batch_alter_table('job_logs', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_job_logs_job_id_id'))

    op.drop_table('job_logs')
    with op.batch_alter_table('jobs', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_jobs_status_priority_created_at'))
        batch_op.drop_index(batch_op.f('ix_jobs_created_at'))

    op.drop_table('jobs')
