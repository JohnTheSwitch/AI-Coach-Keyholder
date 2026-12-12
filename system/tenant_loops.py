"""
system/tenant_loops.py

Staggered periodic loops for the active tenants (v0.39 Phase E2). One supervisor reconciles the registry with the running loops:

- a tenant that is ACTIVE gets a runtime (built on a worker thread) and ONE loop; a suspended, removed or failed tenant has its loop stopped and its runtime dropped;
- loop start offsets are spread evenly over the interval (`interval * index / count`), so N tenants never hit Chaster in the same second;
- before every cycle the loop re-checks the registry: the moment a tenant stops being managed (the wearer leaves, the keyholder suspends or removes) its next
  cycle does not run and the loop ends. A runtime that cannot be built is retried after a back-off and never affects the other tenants;
- one tenant's exception stays inside its own loop.

Tenant zero is not handled here (it keeps the existing loop).
"""

from __future__ import annotations

import asyncio
import logging

from system.tenant_factory import TenantFactory, TenantRuntime
from tenancy.registry import TenantRegistry

from infrastructure.decision_log import about_wearer
from infrastructure.pass_errors import log_pass_failure

logger = logging.getLogger("ai_coach_keyholder.system.tenant_loops")

__all__ = ["TenantLoopSupervisor", "stagger_offsets"]

BUILD_RETRY_SECONDS = 300


def stagger_offsets(count: int, interval_seconds: float) -> list[float]:
    """Start offsets that spread `count` loops evenly over one interval."""
    if count < 1:
        return []
    return [interval_seconds * i / count for i in range(count)]


class TenantLoopSupervisor:
    def __init__(self, *, registry: TenantRegistry, factory: TenantFactory, interval_seconds: float = 60.0,
                 reconcile_seconds: float = 30.0, archiver=None) -> None:
        if interval_seconds <= 0 or reconcile_seconds <= 0:
            raise ValueError("intervals must be positive")
        self._registry = registry
        self._factory = factory
        self._interval = float(interval_seconds)
        self._reconcile_seconds = float(reconcile_seconds)
        self._tasks: dict[str, asyncio.Task] = {}
        self.runtimes: dict[str, TenantRuntime] = {}
        self._retry_at: dict[str, float] = {}
        self._build_locks: dict[str, asyncio.Lock] = {}
        self._answering: set[str] = set()            # tenants whose own Chaster message is being answered right now
        self._ending: set[asyncio.Task] = set()      # loops that end by themselves after that message (D157)
        self._archiver = archiver          # tenancy.archive.TenantArchiver (Phase E6)

    async def run(self) -> None:
        try:
            while True:
                try:
                    await self.reconcile()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log_pass_failure(logger, "Reconciling the tenant loops failed; will retry.")
                await asyncio.sleep(self._reconcile_seconds)
        finally:
            await self.stop_all()

    async def reconcile(self) -> None:
        """Brings the running loops in line with the registry (callable on its own; the supervisor also calls it periodically)."""
        desired = [t for t in self._registry.managed_tenants() if not t.is_tenant_zero]
        wanted_ids = {t.id for t in desired}
        for tenant_id in [i for i in self._tasks if i not in wanted_ids or self._tasks[i].done()]:
            await self._stop(tenant_id)
        for tenant_id in [i for i in self.runtimes if i not in wanted_ids]:      # e.g. built for a message, then removed
            self.runtimes.pop(tenant_id, None)
        if self._archiver is not None:
            try:
                await asyncio.to_thread(self._archiver.archive_pending, is_running=lambda i: i in self._tasks or i in self.runtimes)
            except Exception:
                logger.exception("Archiving removed tenants failed; will retry.")
        new = [t for t in desired if t.id not in self._tasks]
        loop_time = asyncio.get_running_loop().time()
        offsets = stagger_offsets(len(new), self._interval)
        for tenant, offset in zip(sorted(new, key=lambda t: t.id), offsets):
            if self._retry_at.get(tenant.id, 0.0) > loop_time:
                continue
            runtime = await self.get_or_build(tenant.id)
            if runtime is None:
                self._retry_at[tenant.id] = loop_time + BUILD_RETRY_SECONDS
                continue
            self._tasks[tenant.id] = asyncio.create_task(self._loop(runtime, offset), name=f"tenant-{tenant.id}")

    async def get_or_build(self, tenant_id: str) -> TenantRuntime | None:
        """The ONE runtime of a managed tenant, shared by its periodic loop and its message routing (built at most once at a time).
        None when the tenant is not managed or cannot be built right now."""
        if not self._registry.is_managed(tenant_id):
            return None
        lock = self._build_locks.setdefault(tenant_id, asyncio.Lock())
        async with lock:
            runtime = self.runtimes.get(tenant_id)
            if runtime is not None:
                return runtime
            try:
                with about_wearer(tenant_id):
                    runtime = await asyncio.to_thread(self._factory.build, tenant_id)
            except Exception:
                logger.exception("Tenant %s could not be started.", tenant_id)
                return None
            self.runtimes[tenant_id] = runtime
            return runtime

    async def stop_tenant(self, tenant_id: str) -> None:
        """Stops a tenant's loop and drops its runtime at once (used when the wearer leaves or changes their time zone). Asked for by their own
        Chaster message, the loop is the very task that still has to send the answer: cancelled, the answer and every later message of that
        poll were lost (found 2026-12-10, D157). It then ends by itself once the messages it already took are answered; nothing else runs."""
        task = self._tasks.get(tenant_id)
        if tenant_id in self._answering and task is not None:
            self._tasks.pop(tenant_id, None)
            self.runtimes.pop(tenant_id, None)
            self._ending.add(task)
            task.add_done_callback(self._ending.discard)
            return
        await self._stop(tenant_id)

    async def stop_all(self) -> None:
        for tenant_id in list(self._tasks):
            await self._stop(tenant_id)
        for task in list(self._ending):
            task.cancel()
        if self._ending:
            await asyncio.gather(*self._ending, return_exceptions=True)

    @property
    def running(self) -> list[str]:
        return sorted(i for i, t in self._tasks.items() if not t.done())

    # ------------------------------------------------------------------ internals

    async def _loop(self, runtime: TenantRuntime, offset: float) -> None:
        with about_wearer(runtime.tenant_id):                            # D155: every line of this wearer's loop names them
            await self._run_loop(runtime, offset)

    async def _run_loop(self, runtime: TenantRuntime, offset: float) -> None:
        await asyncio.sleep(offset)
        waited = 0
        while True:
            if not self._registry.is_managed(runtime.tenant_id):         # immediate disable: no further cycle for this tenant
                logger.info("Tenant %s is no longer managed; its loop ends.", runtime.tenant_id)
                return
            # D171: what they sent while the PC was off is handled BEFORE any deadline is judged (the owner's own rule since 2026-11-10, on Discord). Before, the
            # first cycle judged a check-in or a task as missed although the answer was waiting in the chat.
            read = await self._poll_chat(runtime)
            if asyncio.current_task() in self._ending:
                return
            if not read and waited is not None and waited < self.START_TRIES:
                waited += 1
                await asyncio.sleep(self._interval)
                continue
            if waited:
                logger.warning("Tenant %s: their chat could be read only after %d tries%s.", runtime.tenant_id, waited, "" if read else ", and still can't be; deadlines go on")
            waited = None
            try:
                await asyncio.to_thread(runtime.cycle)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("A cycle of tenant %s failed; will retry next interval.", runtime.tenant_id)
            await self._deliver_notifications(runtime)
            await asyncio.sleep(self._interval)

    START_TRIES = 5                    # rounds the first cycle waits for a chat that can't be read yet (no network right after the PC starts)

    async def _poll_chat(self, runtime: TenantRuntime) -> bool:
        """Phase E5: the tenant's own Chaster chat, polled once per cycle (so it inherits the stagger). A failure stays in this tenant. False only when the chat
        could not be read."""
        poller = getattr(runtime, "chat_poller", None)
        adapter = getattr(runtime, "chat_adapter", None)
        if poller is None or adapter is None or not self._registry.is_managed(runtime.tenant_id):
            return True
        try:
            from application.models import more_follows
            messages = await asyncio.to_thread(poller.poll_once)
            for i, message in enumerate(messages):
                if not self._registry.is_managed(runtime.tenant_id):           # they left with an earlier message of this poll
                    return True
                follows = any(getattr(m, "user_id", None) == getattr(message, "user_id", None) for m in messages[i + 1:])   # D189: answered together
                self._answering.add(runtime.tenant_id)
                token = more_follows.set(follows)
                try:
                    await adapter.handle_incoming_message(message)
                except Exception:
                    logger.exception("Handling a Chaster chat message of tenant %s failed.", runtime.tenant_id)
                finally:
                    more_follows.reset(token)
                    self._answering.discard(runtime.tenant_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Chaster chat polling of tenant %s failed.", runtime.tenant_id)
            return False
        return getattr(poller, "read_ok", True)

    async def _deliver_notifications(self, runtime: TenantRuntime) -> None:
        """Parity 3: the tenant's own notification queue, delivered once per cycle (so it inherits the stagger). Nothing goes out for a tenant
        that is no longer managed, and a failure stays in this tenant."""
        dispatcher = getattr(runtime, "notifications", None)
        if dispatcher is None or not self._registry.is_managed(runtime.tenant_id):
            return
        try:
            await dispatcher.run_once(runtime.clock.now())
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Delivering the notices of tenant %s failed.", runtime.tenant_id)

    async def _stop(self, tenant_id: str) -> None:
        task = self._tasks.pop(tenant_id, None)
        self.runtimes.pop(tenant_id, None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("The loop of tenant %s had ended with an error.", tenant_id)
