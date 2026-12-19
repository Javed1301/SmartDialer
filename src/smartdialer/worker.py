"""Standalone background worker process running Outbox Dispatcher, Recovery, and optional Scheduler."""
import asyncio
import logging
import signal
import sys

from smartdialer.api.dependencies import get_container
from smartdialer.core.config import get_settings
from smartdialer.core.logging import configure_logging
from smartdialer.metrics.registry import WORKER_UP

logger = logging.getLogger(__name__)


async def run_worker() -> None:
    """Boot background SmartDialer worker services and block until termination signal."""
    settings = get_settings()
    configure_logging(level=settings.log_level, log_format=settings.log_format)
    settings.validate_production_secrets()

    container = get_container(settings.database_url)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except NotImplementedError:
                # Windows ProactorEventLoop does not support add_signal_handler
                signal.signal(sig, lambda *_args: loop.call_soon_threadsafe(stop_event.set))

    logger.info(
        "Starting SmartDialer worker (env=%s, db=%s, scheduler=%s)",
        settings.app_env,
        settings.database_url.split("@")[-1],
        settings.enable_campaign_scheduler,
    )

    await container.recovery_service.start(interval_seconds=settings.recovery_interval_seconds)
    WORKER_UP.labels(worker="recovery_service").set(1)

    await container.outbox_dispatcher.start(
        interval_seconds=settings.outbox_poll_interval_seconds,
        batch_size=settings.outbox_batch_size,
    )

    if settings.enable_campaign_scheduler:
        await container.campaign_scheduler.start(
            interval_seconds=settings.scheduler_interval_seconds
        )

    if settings.enable_agent_sweep:
        await container.agentic_service.start(
            interval_seconds=settings.agent_sweep_interval_seconds
        )

    try:
        await stop_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        logger.info("Shutting down SmartDialer worker services...")
        await container.agentic_service.stop()
        await container.campaign_scheduler.stop()
        await container.outbox_dispatcher.stop()
        await container.recovery_service.stop()
        WORKER_UP.labels(worker="recovery_service").set(0)
        await container.engine.dispose()
        logger.info("SmartDialer worker shutdown complete.")


def main() -> None:
    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
