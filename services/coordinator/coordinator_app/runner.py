from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings, get_settings
from .db import create_session_factory
from .models import OutboxEvent, StepRecord, utcnow
from .orchestrator import process_incoming_event, recover_expired_runs
from .tasks import dispatch_step_to_celery

logger = logging.getLogger(__name__)


def fetch_pending_outbox(session_factory: sessionmaker[Session], limit: int) -> list[tuple[int, str, str, str, str]]:
    with session_factory() as session:
        rows = session.execute(
            select(OutboxEvent)
            .where(OutboxEvent.published.is_(False))
            .order_by(OutboxEvent.id.asc())
            .limit(limit)
        ).scalars().all()
        return [
            (row.id, row.event_id, row.topic, row.partition_key, row.payload_json)
            for row in rows
        ]


def mark_outbox_published(session_factory: sessionmaker[Session], outbox_id: int) -> None:
    with session_factory() as session, session.begin():
        row = session.get(OutboxEvent, outbox_id)
        if row is not None and not row.published:
            row.published = True
            row.published_at = utcnow()


def dispatch_pending_steps(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    dispatcher: Callable[[str, str | None], str] = dispatch_step_to_celery,
) -> int:
    """Publish un-dispatched PENDING steps (and reclaim expired ones) to Celery ai.steps."""
    stale_cutoff = utcnow() - timedelta(seconds=settings.stale_step_timeout_seconds)
    with session_factory() as session:
        rows = session.execute(
            select(StepRecord)
            .where(
                StepRecord.status == "PENDING",
                (StepRecord.celery_dispatched.is_(False)) | (StepRecord.updated_at <= stale_cutoff),
            )
            .order_by(StepRecord.created_at.asc())
            .limit(settings.outbox_batch_size)
        ).scalars().all()
        step_ids = [row.step_id for row in rows]

    dispatched = 0
    for step_id in step_ids:
        try:
            dispatcher(step_id, settings.celery_queue)
        except Exception as exc:
            logger.warning("Celery dispatch failed step_id=%s err=%s", step_id, type(exc).__name__)
            break
        with session_factory() as session, session.begin():
            row = session.get(StepRecord, step_id)
            if row is not None and row.status == "PENDING":
                row.celery_dispatched = True
                row.updated_at = utcnow()
        dispatched += 1
    return dispatched


def handle_kafka_batch(
    session_factory: sessionmaker[Session],
    settings: Settings,
    records: list[tuple[str, bytes]],
) -> int:
    processed = 0
    with session_factory() as session, session.begin():
        for topic, raw_bytes in records:
            if len(raw_bytes) > 262_144:
                logger.warning("Ignored oversized Kafka message topic=%s size=%s", topic, len(raw_bytes))
                continue
            try:
                payload = json.loads(raw_bytes.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise TypeError("Kafka message is not a JSON object")
            except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
                logger.warning("Ignored malformed JSON on topic=%s err=%s", topic, type(exc).__name__)
                continue
            if process_incoming_event(session, topic, payload, settings):
                processed += 1
    return processed


def recover_runs(session_factory: sessionmaker[Session], settings: Settings) -> None:
    with session_factory() as session, session.begin():
        recover_expired_runs(session, settings)


async def run_orchestrator(settings: Settings | None = None) -> None:
    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
    from aiokafka.errors import KafkaError

    cfg = settings or get_settings()
    engine, session_factory = create_session_factory(cfg.db_url)
    topics = (
        cfg.ui_commands_topic,
        cfg.agent_events_topic,
        cfg.bank_events_topic,
        cfg.knowledge_events_topic,
    )

    try:
        while True:
            producer = AIOKafkaProducer(
                bootstrap_servers=cfg.kafka_bootstrap,
                enable_idempotence=True,
                acks="all",
                request_timeout_ms=5_000,
            )
            consumer = AIOKafkaConsumer(
                *topics,
                bootstrap_servers=cfg.kafka_bootstrap,
                group_id=cfg.kafka_group_id,
                enable_auto_commit=False,
                auto_offset_reset="earliest",
                max_partition_fetch_bytes=262_144,
            )
            try:
                await producer.start()
                await consumer.start()
                logger.info("Coordinator orchestrator connected bootstrap=%s topics=%s", cfg.kafka_bootstrap, topics)
                while True:
                    pending_outbox = await asyncio.to_thread(
                        fetch_pending_outbox, session_factory, cfg.outbox_batch_size
                    )
                    for outbox_id, _event_id, topic, partition_key, payload_json in pending_outbox:
                        async with asyncio.timeout(10):
                            await producer.send_and_wait(
                                topic,
                                payload_json.encode("utf-8"),
                                key=partition_key.encode("utf-8"),
                            )
                        await asyncio.to_thread(mark_outbox_published, session_factory, outbox_id)

                    await asyncio.to_thread(dispatch_pending_steps, session_factory, cfg)
                    await asyncio.to_thread(recover_runs, session_factory, cfg)

                    batches = await consumer.getmany(
                        timeout_ms=int(cfg.poll_interval_seconds * 1000),
                        max_records=cfg.outbox_batch_size,
                    )
                    if batches:
                        records: list[tuple[str, bytes]] = []
                        for tp, messages in batches.items():
                            for msg in messages:
                                records.append((tp.topic, msg.value))
                        await asyncio.to_thread(handle_kafka_batch, session_factory, cfg, records)
                        await consumer.commit()
            except asyncio.CancelledError:
                raise
            except (KafkaError, OSError, TimeoutError) as exc:
                logger.warning("Coordinator Kafka loop disconnected err=%s", type(exc).__name__)
                await asyncio.sleep(2)
            finally:
                await consumer.stop()
                await producer.stop()
    finally:
        engine.dispose()
