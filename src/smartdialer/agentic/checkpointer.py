"""Persistent thread checkpoint store backed by SQLAlchemy (PostgreSQL & SQLite)."""
import json
import logging
import uuid
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.models.agentic import AgentCheckpointRecord

logger = logging.getLogger(__name__)


class AgentCheckpointStore:
    """Persists latest thread context across bounded investigation sweeps."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self.session_factory = session_factory

    async def load_latest(self, thread_id: str) -> Optional[Dict[str, Any]]:
        async with self.session_factory() as session:
            row = (
                await session.execute(
                    select(AgentCheckpointRecord)
                    .where(AgentCheckpointRecord.thread_id == thread_id)
                    .order_by(AgentCheckpointRecord.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            try:
                return json.loads(row.state_json)
            except Exception:
                return None

    async def save(self, thread_id: str, state_summary: Dict[str, Any]) -> str:
        checkpoint_id = f"ckpt_{uuid.uuid4().hex[:12]}"
        async with self.session_factory() as session:
            session.add(
                AgentCheckpointRecord(
                    thread_id=thread_id,
                    checkpoint_id=checkpoint_id,
                    state_json=json.dumps(state_summary, default=str),
                )
            )
            await session.commit()
        return checkpoint_id
