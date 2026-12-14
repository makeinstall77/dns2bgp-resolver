from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

from dns2bgp_resolver.domain import (
    Domain,
    DomainList,
    DomainName,
    PassiveHit,
    ResolvedAddress,
    StaticPrefix,
)


DEFAULT_SYNC_INTERVAL_KEY = "default_sync_interval"
DEFAULT_SYNC_INTERVAL_SECONDS = 86400
DOMAIN_LISTS_SEEDED_KEY = "domain_lists_seeded"
SUPPRESS_IPV6_MANUAL_DEFAULT_KEY = "suppress_ipv6_manual_default"
SUPPRESS_IPV6_AUTO_DEFAULT_KEY = "suppress_ipv6_auto_default"


@dataclass(frozen=True, slots=True)
class AutoSyncResult:
    added: int
    removed: int
    skipped_manual: int


@dataclass(frozen=True, slots=True)
class SyncPreview:
    list_id: int
    current_count: int
    target_count: int
    would_add: int
    would_remove: int
    skipped_manual: int


@dataclass(frozen=True, slots=True)
class SyncPendingConfirmation:
    token: str
    list_id: int
    list_name: str
    target_names: frozenset[str]
    would_add: int
    would_remove: int
    current_count: int
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class DomainListCreate:
    name: str
    type: str
    url: str | None = None
    file_content: str | None = None
    enabled: bool = True
    sync_interval: int | None = None


@dataclass(frozen=True, slots=True)
class DomainListUpdate:
    name: str | None = None
    enabled: bool | None = None
    sync_interval: int | None = None
    url: str | None = None
    file_content: str | None = None
    unset_sync_interval: bool = False


class DomainRepository(ABC):
    """Persistence port — SQLite now, PostgreSQL (or any store) later."""

    @abstractmethod
    async def initialize(self) -> None:
        """Prepare schema / connection."""

    @abstractmethod
    async def close(self) -> None:
        """Release resources."""

    @abstractmethod
    async def add(self, domain: Domain) -> Domain:
        """Insert domain; raise DomainAlreadyExistsError if duplicate."""

    @abstractmethod
    async def remove(self, name: DomainName) -> bool:
        """Delete domain, its addresses, and passive hits for that rule name."""

    @abstractmethod
    async def get(self, name: DomainName) -> Domain | None:
        ...

    @abstractmethod
    async def get_by_id(self, domain_id: int) -> Domain | None:
        ...

    @abstractmethod
    async def list_all(self) -> list[Domain]:
        ...

    @abstractmethod
    async def list_manual(
        self, *, offset: int = 0, limit: int | None = None
    ) -> tuple[list[Domain], int]:
        ...

    @abstractmethod
    async def search_auto(
        self, query: str, *, offset: int = 0, limit: int = 50
    ) -> tuple[list[Domain], int]:
        ...

    @abstractmethod
    async def sync_auto_domains(self, names: set[str]) -> AutoSyncResult:
        """Replace auto domain set; skip names that exist as manual."""

    @abstractmethod
    async def sync_list_domains(self, list_id: int, names: set[str]) -> AutoSyncResult:
        """Replace domains for one list; skip names that exist as manual."""

    @abstractmethod
    async def preview_list_sync(self, list_id: int, names: set[str]) -> SyncPreview:
        """Dry-run of sync_list_domains without mutating."""

    @abstractmethod
    async def save_sync_pending(
        self,
        *,
        token: str,
        list_id: int,
        list_name: str,
        target_names: set[str],
        would_add: int,
        would_remove: int,
        current_count: int,
        created_at: datetime,
        expires_at: datetime,
    ) -> SyncPendingConfirmation:
        """Upsert pending confirmation for list_id (one open pending per list)."""

    @abstractmethod
    async def get_sync_pending(self, token: str) -> SyncPendingConfirmation | None:
        ...

    @abstractmethod
    async def get_sync_pending_by_list(self, list_id: int) -> SyncPendingConfirmation | None:
        ...

    @abstractmethod
    async def delete_sync_pending(self, token: str) -> bool:
        ...

    @abstractmethod
    async def cleanup_expired_sync_pending(self, now: datetime) -> int:
        """Delete expired pending rows. Return count removed."""

    @abstractmethod
    async def clear_list_domains(self, list_id: int) -> int:
        """Remove all domains belonging to list_id. Return count removed."""

    @abstractmethod
    async def list_domain_lists(self) -> list[DomainList]:
        ...

    @abstractmethod
    async def get_domain_list(self, list_id: int) -> DomainList | None:
        ...

    @abstractmethod
    async def add_domain_list(self, data: DomainListCreate) -> DomainList:
        ...

    @abstractmethod
    async def update_domain_list(self, list_id: int, data: DomainListUpdate) -> DomainList | None:
        ...

    @abstractmethod
    async def remove_domain_list(self, list_id: int) -> bool:
        """Delete list and its domains."""

    @abstractmethod
    async def mark_list_synced(self, list_id: int, synced_at: datetime) -> None:
        ...

    @abstractmethod
    async def get_default_sync_interval(self) -> int:
        ...

    @abstractmethod
    async def set_default_sync_interval(self, seconds: int) -> None:
        ...

    @abstractmethod
    async def get_suppress_ipv6_defaults(self) -> tuple[bool, bool]:
        """Return (manual_default, auto_default)."""

    @abstractmethod
    async def set_suppress_ipv6_manual_default(self, enabled: bool) -> None:
        ...

    @abstractmethod
    async def set_suppress_ipv6_auto_default(self, enabled: bool) -> None:
        """Set auto default (hosts with mode=default inherit this)."""

    @abstractmethod
    async def list_exclude_keywords(self) -> list[str]:
        ...

    @abstractmethod
    async def add_exclude_keyword(self, keyword: str) -> bool:
        """Return False if keyword already exists."""

    @abstractmethod
    async def remove_exclude_keyword(self, keyword: str) -> bool:
        """Return False if keyword not found."""

    @abstractmethod
    async def list_due(self, now: datetime, *, limit: int | None = None) -> list[Domain]:
        """Enabled *manual* domains with next_resolve_at <= now (or never resolved)."""

    @abstractmethod
    async def count_due(self, now: datetime) -> int:
        """Count of enabled manual domains due for resolve."""

    @abstractmethod
    async def list_index_names(self) -> list[str]:
        """All enabled domain names for the in-memory match index."""

    @abstractmethod
    async def list_index_rules(self) -> list[tuple[str, str, str]]:
        """Enabled (name, match_mode, route_policy) for the in-memory match index."""

    @abstractmethod
    async def list_ipv6_suppress_names(self) -> list[str]:
        """Enabled domain names that should suppress AAAA (dnsdist export)."""

    @abstractmethod
    async def exclude_manual_names(self, names: set[str]) -> set[str]:
        """Return names with manual-domain collisions removed."""

    @abstractmethod
    async def set_suppress_ipv6(self, domain_id: int, mode: str) -> Domain | None:
        """Set suppress mode: default | on | off. Return None if missing."""

    @abstractmethod
    async def set_route_policy(self, domain_id: int, policy: str) -> Domain | None:
        """Set route_policy announce|direct (manual only for direct). Return None if missing/denied."""

    @abstractmethod
    async def set_static_prefix_route_policy(
        self, prefix_id: int, policy: str
    ) -> StaticPrefix | None:
        """Set static prefix route_policy announce|direct."""

    @abstractmethod
    async def replace_addresses(
        self,
        domain_id: int,
        addresses: list[ResolvedAddress],
        *,
        resolved_at: datetime,
        next_resolve_at: datetime,
        error: str | None = None,
    ) -> Domain:
        """Replace address set for a domain (replace-set policy)."""

    @abstractmethod
    async def mark_resolve_error(
        self,
        domain_id: int,
        *,
        error: str,
        next_resolve_at: datetime,
    ) -> None:
        ...

    @abstractmethod
    async def all_active_ips(self) -> list[str]:
        """IPv4 addresses for enabled *manual* domains (active resolve)."""

    @abstractmethod
    async def all_active_ips_with_policy(self) -> list[tuple[str, str]]:
        """(ip, route_policy) for enabled manual exact domains."""

    @abstractmethod
    async def add_static_prefix(self, prefix: StaticPrefix) -> StaticPrefix:
        ...

    @abstractmethod
    async def remove_static_prefix(self, cidr: str) -> bool:
        ...

    @abstractmethod
    async def list_static_prefixes(self) -> list[StaticPrefix]:
        ...

    @abstractmethod
    async def upsert_passive_hit(
        self, ip: str, matched_name: str, *, seen_at: datetime
    ) -> bool:
        """Insert or refresh passive hit. Return True if IP is new."""

    @abstractmethod
    async def list_passive_ips(self) -> list[str]:
        """All stored passive IPs (including orphans)."""

    @abstractmethod
    async def count_passive_ips(self) -> int:
        """Number of stored passive IPs (including orphans)."""

    @abstractmethod
    async def count_passive_announce_ips(self) -> int:
        """Passive IPs joined to enabled non-direct domains."""

    @abstractmethod
    async def count_active_manual_ips(self) -> int:
        """IPv4 address rows for enabled manual domains."""

    @abstractmethod
    async def count_static_prefixes(self) -> tuple[int, int]:
        """Return (total, enabled) static prefix counts."""

    @abstractmethod
    async def list_passive_ips_with_policy(self) -> list[tuple[str, str]]:
        """Passive IPs joined to an enabled domain: (ip, route_policy)."""

    @abstractmethod
    async def purge_orphan_passive_hits(self) -> int:
        """Delete passive hits with no matching domain row. Return deleted count."""

    @abstractmethod
    async def enforce_passive_limits(
        self,
        *,
        max_ips: int = 0,
        older_than: datetime | None = None,
    ) -> int:
        """Delete stale and/or excess oldest passive hits. Return deleted count."""

    @abstractmethod
    async def list_passive_hits(self, *, limit: int = 100) -> list[PassiveHit]:
        ...

    @abstractmethod
    async def get_sync_pending_meta(self, list_id: int) -> SyncPendingConfirmation | None:
        """Pending row for list without loading target_names into memory."""
