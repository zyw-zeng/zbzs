"""Add live sessions, device signals, playback tasks and incidents."""

import sqlalchemy as sa
from alembic import op

revision = "0002_runtime"
down_revision = "0001_foundation"
branch_labels = None
depends_on = None



def upgrade():
    op.create_table('runtime_requests',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('user_id', sa.String(length=36), nullable=False),
    sa.Column('operation', sa.String(length=100), nullable=False),
    sa.Column('key', sa.String(length=128), nullable=False),
    sa.Column('digest', sa.String(length=64), nullable=False),
    sa.Column('resource_id', sa.String(length=36), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('user_id', 'operation', 'key', name='uq_runtime_request_actor_operation_key')
    )
    op.create_table('live_sessions',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('workspace_id', sa.String(length=36), nullable=False),
    sa.Column('room_id', sa.String(length=36), nullable=False),
    sa.Column('device_id', sa.String(length=36), nullable=False),
    sa.Column('room_label', sa.String(length=120), nullable=False),
    sa.Column('platform_room_key', sa.String(length=128), nullable=False),
    sa.Column('platform_session_id', sa.String(length=128), nullable=True),
    sa.Column('source', sa.String(length=24), nullable=False),
    sa.Column('source_owner', sa.String(length=36), nullable=True),
    sa.Column('source_expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('user_id', sa.String(length=36), nullable=False),
    sa.Column('controller_session_id', sa.String(length=36), nullable=False),
    sa.Column('mode', sa.String(length=24), nullable=False),
    sa.Column('status', sa.String(length=24), nullable=False),
    sa.Column('generation', sa.Integer(), nullable=False),
    sa.Column('lease_id', sa.String(length=36), nullable=True),
    sa.Column('lease_expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('stop_confirmation', sa.String(length=32), nullable=True),
    sa.ForeignKeyConstraint(['controller_session_id'], ['auth_sessions.id'], ),
    sa.ForeignKeyConstraint(['device_id'], ['live_devices.id'], ),
    sa.ForeignKeyConstraint(['room_id'], ['live_rooms.id'], ),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_live_session_workspace_start', 'live_sessions', ['workspace_id', 'started_at'], unique=False)
    op.create_index('uq_live_session_device_active', 'live_sessions', ['device_id'], unique=True, sqlite_where=sa.text("status IN ('starting', 'active', 'paused', 'stopping')"), postgresql_where=sa.text("status IN ('starting', 'active', 'paused', 'stopping')"))
    op.create_index('uq_live_session_room_active', 'live_sessions', ['platform_room_key'], unique=True, sqlite_where=sa.text("status IN ('starting', 'active', 'paused', 'stopping')"), postgresql_where=sa.text("status IN ('starting', 'active', 'paused', 'stopping')"))
    op.create_table('runtime_device_signals',
    sa.Column('device_id', sa.String(length=36), nullable=False),
    sa.Column('workspace_id', sa.String(length=36), nullable=False),
    sa.Column('connection_id', sa.String(length=36), nullable=False),
    sa.Column('usb_ready', sa.Boolean(), nullable=False),
    sa.Column('route', sa.String(length=100), nullable=True),
    sa.Column('seen_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('send_sequence', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['device_id'], ['live_devices.id'], ),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], ),
    sa.PrimaryKeyConstraint('device_id')
    )
    op.create_index(op.f('ix_runtime_device_signals_workspace_id'), 'runtime_device_signals', ['workspace_id'], unique=False)
    op.create_table('comment_events',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('text', sa.String(length=400), nullable=False),
    sa.Column('source', sa.String(length=24), nullable=False),
    sa.Column('source_message_id', sa.String(length=128), nullable=True),
    sa.Column('source_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('decision', sa.String(length=32), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['live_sessions.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('session_id', 'source', 'source_message_id', name='uq_comment_source_message')
    )
    op.create_index(op.f('ix_comment_events_session_id'), 'comment_events', ['session_id'], unique=False)
    op.create_table('live_incidents',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('code', sa.String(length=64), nullable=False),
    sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['live_sessions.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_live_incidents_session_id'), 'live_incidents', ['session_id'], unique=False)
    op.create_table('playback_tasks',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('comment_id', sa.String(length=36), nullable=False),
    sa.Column('generation', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=24), nullable=False),
    sa.Column('status', sa.String(length=24), nullable=False),
    sa.Column('answer', sa.Text(), nullable=False),
    sa.Column('faq_revision', sa.Integer(), nullable=False),
    sa.Column('config_revision', sa.Integer(), nullable=False),
    sa.Column('voice_profile_id', sa.String(length=64), nullable=True),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('audio_sha256', sa.String(length=64), nullable=False),
    sa.Column('audio_size', sa.Integer(), nullable=False),
    sa.Column('duration_ms', sa.Integer(), nullable=False),
    sa.Column('generation_worker', sa.String(length=36), nullable=True),
    sa.Column('generation_expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['comment_id'], ['comment_events.id'], ),
    sa.ForeignKeyConstraint(['session_id'], ['live_sessions.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('comment_id')
    )
    op.create_index(op.f('ix_playback_tasks_session_id'), 'playback_tasks', ['session_id'], unique=False)
    op.create_table('playback_receipts',
    sa.Column('event_id', sa.String(length=64), nullable=False),
    sa.Column('task_id', sa.String(length=36), nullable=False),
    sa.Column('device_id', sa.String(length=36), nullable=False),
    sa.Column('ack_seq', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=24), nullable=False),
    sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['device_id'], ['live_devices.id'], ),
    sa.ForeignKeyConstraint(['task_id'], ['playback_tasks.id'], ),
    sa.PrimaryKeyConstraint('event_id'),
    sa.UniqueConstraint('task_id', 'device_id', 'ack_seq', name='uq_playback_receipt_sequence')
    )
    op.create_index(op.f('ix_playback_receipts_task_id'), 'playback_receipts', ['task_id'], unique=False)



def downgrade():
    op.drop_table('playback_receipts')
    op.drop_table('playback_tasks')
    op.drop_table('live_incidents')
    op.drop_table('comment_events')
    op.drop_table('runtime_device_signals')
    op.drop_table('live_sessions')
    op.drop_table('runtime_requests')
