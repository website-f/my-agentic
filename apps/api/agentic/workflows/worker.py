"""Temporal worker entrypoint: `python -m agentic.workflows.worker`."""

import asyncio
import logging
import signal
import tempfile
from datetime import timedelta
from pathlib import Path

from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
)
from temporalio.worker import Worker

from ..brain import embed
from ..channels import poller, wa_watch
from ..core.config import settings
from ..pulse import watch as pulse_watch
from .activities import pong
from .agent_activities import (
    broadcast_reply,
    task_apply_approval,
    task_expire_approval,
    task_finish,
    task_start,
    task_step,
)
from .agent_workflows import AgentTaskWorkflow, BroadcastRepliesWorkflow
from .brain_activities import (
    brain_dream_due,
    brain_dream_run,
    brain_dream_tick,
    brain_learn_chat,
    brain_learn_task,
)
from .brain_workflows import DreamTickWorkflow, DreamWorkflow, LearnFromChatWorkflow
from .builder_activities import builder_run
from .builder_workflows import BuildFromDocsWorkflow
from .channel_activities import deliver_one
from .channel_workflows import DeliverWorkflow
from .document_activities import file_extract, workflow_run_tick
from .document_workflows import FileExtractWorkflow, WorkflowRunWorkflow
from .engine_activities import check_all_providers
from .hours_activities import deferred_start
from .hours_workflows import DeferredStartWorkflow
from .intake_activities import intake_fail, intake_finish, intake_pending, intake_read
from .intake_workflows import IntakeWorkflow
from .knowledge_activities import knowledge_index
from .knowledge_workflows import KnowledgeIndexWorkflow
from .linked_workflows import LinkedSyncTickWorkflow, LinkedSyncWorkflow, linked_sync, linked_tick
from .mail_workflows import MailPendingWorkflow, MailSyncTickWorkflow, mail_pending, mail_tick
from .mailbackup_workflows import MailBackupWorkflow, mail_backup_round  # P109
from .minutes_activities import (
    minutes_fail,
    minutes_prepare,
    minutes_purge,
    minutes_transcribe,
    minutes_write,
)
from .minutes_workflows import MeetingMinutesWorkflow, MinutesPurgeWorkflow
from .reconcile_activities import liveness_reconcile
from .reconcile_workflows import LivenessReconcileWorkflow
from .skill_activities import skill_eval, skill_reflect, skill_reflect_chat
from .skill_workflows import SkillEvalWorkflow
from .system import PingWorkflow, ProviderHealthWorkflow
from .teams_activities import (
    heartbeat_tick,
    meeting_close,
    meeting_plan,
    meeting_round_done,
    meeting_turn,
    schedule_attempt,
    schedule_claim,
    schedule_finish,
    task_collect_children,
    task_meeting_result,
)
from .teams_workflows import HeartbeatWorkflow, MeetingWorkflow, ScheduledTaskWorkflow
from .whatsapp_workflows import WhatsAppInboundWorkflow, whatsapp_inbound

log = logging.getLogger("agentic.worker")

WORKFLOWS = [
    PingWorkflow,
    ProviderHealthWorkflow,
    AgentTaskWorkflow,
    BroadcastRepliesWorkflow,
    LearnFromChatWorkflow,
    DreamTickWorkflow,
    DreamWorkflow,
    SkillEvalWorkflow,
    DeliverWorkflow,
    MeetingWorkflow,
    HeartbeatWorkflow,
    ScheduledTaskWorkflow,
    FileExtractWorkflow,
    WorkflowRunWorkflow,
    KnowledgeIndexWorkflow,
    DeferredStartWorkflow,
    MeetingMinutesWorkflow,
    MinutesPurgeWorkflow,
    LivenessReconcileWorkflow,
    BuildFromDocsWorkflow,
    IntakeWorkflow,
    WhatsAppInboundWorkflow,
    MailPendingWorkflow,
    MailSyncTickWorkflow,
    LinkedSyncWorkflow,
    LinkedSyncTickWorkflow,
    MailBackupWorkflow,
]
ACTIVITIES = [
    pong,
    whatsapp_inbound,
    check_all_providers,
    task_start,
    task_step,
    task_apply_approval,
    task_expire_approval,
    task_finish,
    broadcast_reply,
    brain_learn_task,
    brain_learn_chat,
    brain_dream_tick,
    brain_dream_due,
    brain_dream_run,
    skill_reflect,
    skill_reflect_chat,
    skill_eval,
    deliver_one,
    task_collect_children,
    task_meeting_result,
    meeting_plan,
    meeting_turn,
    meeting_round_done,
    meeting_close,
    heartbeat_tick,
    schedule_claim,
    schedule_attempt,
    schedule_finish,
    file_extract,
    workflow_run_tick,
    knowledge_index,
    deferred_start,
    minutes_prepare,
    minutes_transcribe,
    minutes_write,
    minutes_fail,
    minutes_purge,
    liveness_reconcile,
    builder_run,
    intake_pending,
    intake_read,
    intake_finish,
    intake_fail,
    mail_pending,
    mail_tick,
    linked_sync,
    linked_tick,
    mail_backup_round,
]


# Recurring jobs of features that were removed: their schedules are deleted on start, so they
# never fire a workflow this worker no longer serves (P102: Money's payment reminders).
RETIRED_SCHEDULES = ("money-reminders",)


async def ensure_schedules(client: Client) -> None:
    """Idempotent: create the recurring jobs this worker serves if they do not exist."""
    jobs = [
        ("provider-health", ProviderHealthWorkflow.run, timedelta(minutes=30)),
        # Hourly tick; each workspace dreams once, at settings.dream_hour in its own time zone.
        ("brain-dream", DreamTickWorkflow.run, timedelta(hours=1)),
        # P7: agents with heartbeat on pick up queued work during work hours.
        ("agent-heartbeat", HeartbeatWorkflow.run, timedelta(hours=1)),
        # Meeting recordings: delete audio past its retention days and abandoned uploads.
        ("minutes-purge", MinutesPurgeWorkflow.run, timedelta(hours=24)),
        # P21: relaunch runs whose workflow is gone, flag silent runs (teams/reconcile.py).
        ("liveness-reconcile", LivenessReconcileWorkflow.run, timedelta(minutes=10)),
        # P34: Outlook mail: drain webhook work, renew subscriptions, poll every 3 min when
        # webhooks are unavailable (microsoft/sync.py).
        ("mail-sync", MailSyncTickWorkflow.run, timedelta(minutes=1)),
        # P80: linked SharePoint / OneDrive folders, each synced every few hours.
        ("linked-sync", LinkedSyncTickWorkflow.run, timedelta(minutes=30)),
    ]
    for schedule_id, run, every in jobs:
        try:
            await client.create_schedule(
                schedule_id,
                Schedule(
                    action=ScheduleActionStartWorkflow(
                        run, id=schedule_id, task_queue=settings.temporal_task_queue
                    ),
                    spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=every)]),
                    policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
                ),
            )
            log.info("created schedule %s (every %s)", schedule_id, every)
        except ScheduleAlreadyRunningError:
            pass
    for schedule_id in RETIRED_SCHEDULES:
        try:
            await client.get_schedule_handle(schedule_id).delete()
            log.info("deleted retired schedule %s", schedule_id)
        except Exception:  # noqa: BLE001 - already gone (the usual case)
            log.debug("retired schedule %s not there", schedule_id)
    await resync_user_schedules()


async def resync_user_schedules() -> None:
    """Postgres is the truth for schedules: mirror every row into Temporal on start, so a
    restore (or a lost Temporal database) never leaves recurring work silently stopped."""
    from sqlalchemy import select

    from ..agents import dispatch
    from ..assistants import access as assistant_access
    from ..core.db import SessionLocal
    from ..models import Schedule

    async with SessionLocal() as db:
        # P30: assistants of people whose role has no assistants.use pause for real first, so
        # their schedules, channels and workflows (which read the stored status) stop too.
        try:
            if paused := await assistant_access.settle_existing(db):
                await db.commit()
                log.info("paused %d assistants whose owners' roles no longer have them", paused)
        except Exception:  # noqa: BLE001 - never stop the worker over this
            await db.rollback()
            log.warning("could not settle dormant assistants", exc_info=True)
        rows = (await db.scalars(select(Schedule))).all()
    for s in rows:
        try:
            await dispatch.upsert_schedule(s.id, s.cron, s.timezone, s.enabled, s.name)
        except Exception:  # noqa: BLE001 - one bad row must not stop the worker
            log.warning("could not sync schedule %s", s.id, exc_info=True)
    if rows:
        log.info("synced %d user schedules", len(rows))


async def _connect() -> Client:
    delay = 1.0
    while True:
        try:
            return await Client.connect(
                settings.temporal_address, namespace=settings.temporal_namespace
            )
        except Exception as e:  # noqa: BLE001 - Temporal may still be booting
            log.warning(
                "Temporal not reachable at %s (%s); retrying in %.0fs",
                settings.temporal_address,
                e,
                delay,
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 15)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    client = await _connect()
    await ensure_schedules(client)
    asyncio.create_task(embed.warm())  # noqa: RUF006 - fire and forget; logs its own failure
    if settings.worker_slots < settings.worker_max_activities:
        log.warning(
            "running %d steps at once, not %d: the database pool (%d + %d) serves no more",
            settings.worker_slots,
            settings.worker_max_activities,
            settings.db_pool_size,
            settings.db_max_overflow,
        )
    worker = Worker(
        client,
        task_queue=settings.temporal_task_queue,
        workflows=WORKFLOWS,
        activities=ACTIVITIES,
        # Bounded so the database pool (2 connections per busy step) never runs dry. P96:
        # several worker replicas may poll the same queue (docker-compose.vps.yml).
        max_concurrent_activities=settings.worker_slots,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows dev shells
            pass
    log.info("worker polling task queue %s", settings.temporal_task_queue)
    async with worker:
        beat = asyncio.create_task(_heartbeat(stop))
        telegram = asyncio.create_task(poller.run(stop))
        pulse = asyncio.create_task(pulse_watch.run(stop))  # My Agentic: Grey Pulse PDFs
        wa = asyncio.create_task(wa_watch.run(stop))  # My Agentic: WhatsApp session health
        await stop.wait()
        beat.cancel()
        telegram.cancel()
        pulse.cancel()
        wa.cancel()


async def _heartbeat(stop: asyncio.Event) -> None:
    """Touch a file the container healthcheck reads; stale file = unhealthy worker."""
    path = Path(tempfile.gettempdir()) / "worker-alive"
    while not stop.is_set():
        path.touch()
        await asyncio.sleep(15)


if __name__ == "__main__":
    asyncio.run(main())
