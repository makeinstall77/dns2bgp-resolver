from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from dns2bgp_resolver.application.ports.clock import Clock
from dns2bgp_resolver.application.ports.dns_resolver import DnsResolver
from dns2bgp_resolver.application.ports.repository import DomainRepository
from dns2bgp_resolver.application.ports.route_exporter import RouteExporter
from dns2bgp_resolver.config import DnstapSettings, RefreshSettings
from dns2bgp_resolver.domain import (
    Domain,
    DomainName,
    ip_to_prefix32,
    is_announcable_ipv4,
    is_announcable_prefix,
    summarize_prefixes,
)

if TYPE_CHECKING:
    from dns2bgp_resolver.application.commands.dto import ExportSummary, ResolveSummary

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ExportPoolSnapshot:
    """Last successful export pool sizes (for status without full re-scan)."""

    manual_ips: int
    passive_ips: int
    static_enabled: int
    unique_prefixes: int


class ResolvePipeline:
    """Orchestrates resolve → persist → coalesced export-if-changed."""

    def __init__(
        self,
        repository: DomainRepository,
        resolver: DnsResolver,
        exporter: RouteExporter,
        clock: Clock,
        refresh: RefreshSettings,
        *,
        export_path: str,
        export_min_interval: float = 60.0,
        dnstap: DnstapSettings | None = None,
    ) -> None:
        self._repository = repository
        self._resolver = resolver
        self._exporter = exporter
        self._clock = clock
        self._refresh = refresh
        self._dnstap = dnstap or DnstapSettings()
        self._export_path = export_path
        self._export_min_interval = max(0.0, float(export_min_interval))
        self._export_dirty = False
        self._last_export_mono: float | None = None
        self._export_lock = asyncio.Lock()
        self._flush_task: asyncio.Task[None] | None = None
        self._resolve_concurrency = max(1, int(refresh.resolve_concurrency))
        self._resolve_batch_size = max(1, int(refresh.resolve_batch_size))
        self._pool_snapshot: ExportPoolSnapshot | None = None

    @property
    def pool_snapshot(self) -> ExportPoolSnapshot | None:
        return self._pool_snapshot

    def _next_resolve_delay(self, ttl_seconds: int | None) -> timedelta:
        if ttl_seconds is None or ttl_seconds <= 0:
            interval = self._refresh.max_interval
        else:
            interval = min(ttl_seconds, self._refresh.max_interval)
        interval = max(interval, self._refresh.min_interval)
        return timedelta(seconds=interval)

    async def resolve_one(self, name: DomainName) -> ResolveSummary:
        from dns2bgp_resolver.application.commands.dto import ResolveSummary

        domain = await self._repository.get(name)
        if domain is None or domain.id is None:
            return ResolveSummary(
                domain=str(name),
                addresses=[],
                changed=False,
                exported=False,
                error=f"domain not found: {name}",
            )
        return await self._resolve_domain(domain)

    async def resolve_all(self) -> list[ResolveSummary]:
        items, _ = await self._repository.list_manual()
        domains = [d for d in items if d.enabled and d.id is not None]
        return await self._resolve_many(domains)

    async def resolve_due(self) -> list[ResolveSummary]:
        now = self._clock.now()
        due = await self._repository.list_due(now, limit=self._resolve_batch_size)
        due = [d for d in due if d.id is not None]
        return await self._resolve_many(due)

    async def _resolve_many(self, domains: list[Domain]) -> list[ResolveSummary]:
        if not domains:
            return []
        if self._resolve_concurrency == 1 or len(domains) == 1:
            return [await self._resolve_domain(d) for d in domains]

        sem = asyncio.Semaphore(self._resolve_concurrency)

        async def _one(domain: Domain) -> ResolveSummary:
            async with sem:
                return await self._resolve_domain(domain)

        return list(await asyncio.gather(*(_one(d) for d in domains)))

    async def _resolve_domain(self, domain: Domain) -> ResolveSummary:
        from dns2bgp_resolver.application.commands.dto import ResolveSummary

        assert domain.id is not None
        now = self._clock.now()
        old_ips = {str(a.ip) for a in domain.addresses}

        try:
            resolved = await self._resolver.resolve_a(domain.name)
        except Exception as exc:  # noqa: BLE001 — surface as domain error
            logger.warning("resolve failed for %s: %s", domain.name, exc)
            next_at = now + self._next_resolve_delay(None)
            await self._repository.mark_resolve_error(
                domain.id, error=str(exc), next_resolve_at=next_at
            )
            return ResolveSummary(
                domain=str(domain.name),
                addresses=sorted(old_ips),
                changed=False,
                exported=False,
                error=str(exc),
            )

        kept = [a for a in resolved if is_announcable_ipv4(a.ip.value)]
        dropped = len(resolved) - len(kept)
        if dropped:
            logger.info(
                "dropped %d non-announcable address(es) for %s",
                dropped,
                domain.name,
            )
        resolved = kept

        min_ttl = min((a.ttl_seconds for a in resolved), default=self._refresh.max_interval)
        next_at = now + self._next_resolve_delay(min_ttl)
        updated = await self._repository.replace_addresses(
            domain.id,
            resolved,
            resolved_at=now,
            next_resolve_at=next_at,
            error=None,
        )
        new_ips = {str(a.ip) for a in updated.addresses}
        changed = new_ips != old_ips
        exported = False
        if changed:
            exported = await self._request_export()

        return ResolveSummary(
            domain=str(domain.name),
            addresses=sorted(new_ips),
            changed=changed,
            exported=exported,
            error=None,
        )

    async def _request_export(self) -> bool:
        """Mark pool dirty; export now only if min interval elapsed."""
        self._export_dirty = True
        return await self._flush_export(force=False)

    def _schedule_flush(self, delay: float) -> None:
        if self._flush_task is not None and not self._flush_task.done():
            return

        async def _run() -> None:
            try:
                await asyncio.sleep(delay)
                await self._flush_export(force=False)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("deferred bird export failed")

        self._flush_task = asyncio.create_task(_run(), name="bird-export-flush")

    async def _flush_export(self, *, force: bool) -> bool:
        async with self._export_lock:
            if not force and not self._export_dirty:
                return False

            now = time.monotonic()
            if not force and self._last_export_mono is not None and self._export_min_interval > 0:
                elapsed = now - self._last_export_mono
                remaining = self._export_min_interval - elapsed
                if remaining > 0:
                    self._schedule_flush(remaining)
                    logger.debug(
                        "bird export deferred (%.1fs remaining, dirty=%s)",
                        remaining,
                        self._export_dirty,
                    )
                    return False

            summary = await self._write_export()
            self._export_dirty = False
            self._last_export_mono = now
            if summary.skipped:
                logger.error(
                    "bird export skipped (%s); keeping on-disk routes",
                    summary.skip_reason or "safety",
                )
                return False
            logger.info("bird export flushed (%d prefix(es))", summary.prefix_count)
            return True

    async def _write_export(self, *, allow_empty: bool = False) -> ExportSummary:
        from dns2bgp_resolver.application.commands.dto import ExportSummary

        announce: set[str] = set()
        direct: set[str] = set()
        manual_ann = 0
        passive_ann = 0
        static_enabled = 0

        for ip, policy in await self._repository.all_active_ips_with_policy():
            if not is_announcable_ipv4(ip):
                continue
            prefix = ip_to_prefix32(ip)
            if policy == "direct":
                direct.add(prefix)
            else:
                announce.add(prefix)
                manual_ann += 1

        for ip, policy in await self._repository.list_passive_ips_with_policy():
            if not is_announcable_ipv4(ip):
                continue
            prefix = ip_to_prefix32(ip)
            if policy == "direct":
                direct.add(prefix)
            else:
                announce.add(prefix)
                passive_ann += 1

        for static in await self._repository.list_static_prefixes():
            if not static.enabled or not is_announcable_prefix(static.cidr):
                continue
            static_enabled += 1
            if static.route_policy == "direct":
                direct.add(static.cidr)
            else:
                announce.add(static.cidr)

        ordered = summarize_prefixes(announce, exclude=direct)
        written = await self._exporter.export(ordered, allow_empty=allow_empty)
        if not written:
            return ExportSummary(
                prefix_count=len(ordered),
                path=self._export_path,
                skipped=True,
                skip_reason="refused empty wipe of non-empty bird file",
            )
        self._pool_snapshot = ExportPoolSnapshot(
            manual_ips=manual_ann,
            passive_ips=passive_ann,
            static_enabled=static_enabled,
            unique_prefixes=len(ordered),
        )
        return ExportSummary(prefix_count=len(ordered), path=self._export_path)

    async def enforce_passive_limits(self) -> int:
        """Apply configured TTL/cap on passive_hits. Return deleted count."""
        max_ips = max(0, int(self._dnstap.max_passive_ips))
        ttl = max(0, int(self._dnstap.passive_ttl_seconds))
        older_than = None
        if ttl > 0:
            older_than = self._clock.now() - timedelta(seconds=ttl)
        if max_ips <= 0 and older_than is None:
            return 0
        deleted = await self._repository.enforce_passive_limits(
            max_ips=max_ips,
            older_than=older_than,
        )
        if deleted:
            logger.info("enforced passive limits: deleted %d hit(s)", deleted)
        return deleted

    async def record_passive_hit(self, ip: str, matched_name: str) -> bool:
        """Record dnstap observation; export if new IP. Return True if new."""
        if not is_announcable_ipv4(ip):
            return False
        now = self._clock.now()
        is_new = await self._repository.upsert_passive_hit(ip, matched_name, seen_at=now)
        if is_new:
            # Cap after insert so a fresh hit is kept preferentially over oldest.
            await self.enforce_passive_limits()
            await self._request_export()
        return is_new

    async def export_routes(self, *, allow_empty: bool = False) -> ExportSummary:
        """Immediate export (CLI/API/startup). Resets coalescing timer."""
        async with self._export_lock:
            summary = await self._write_export(allow_empty=allow_empty)
            self._export_dirty = False
            self._last_export_mono = time.monotonic()
            return summary

    async def export_after_mutation(self, *, allow_empty: bool = False) -> ExportSummary:
        """Re-export pool after add/remove without resolving.

        Pass allow_empty=True for explicit user clear/remove commands that may
        intentionally empty the bird include file.
        """
        return await self.export_routes(allow_empty=allow_empty)

    async def flush_pending_export(self) -> None:
        """Flush deferred export if any (e.g. on shutdown)."""
        if self._flush_task is not None and not self._flush_task.done():
            self._flush_task.cancel()
            try:
                await self._flush_task
            except asyncio.CancelledError:
                pass
            self._flush_task = None
        if self._export_dirty:
            await self._flush_export(force=True)
