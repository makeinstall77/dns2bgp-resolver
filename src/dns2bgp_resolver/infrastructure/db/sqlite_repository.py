from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

from sqlalchemy import and_, delete, func, literal, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from dns2bgp_resolver.application.errors import DomainAlreadyExistsError
from dns2bgp_resolver.application.ports.repository import (
    AutoSyncResult,
    DEFAULT_SYNC_INTERVAL_KEY,
    DEFAULT_SYNC_INTERVAL_SECONDS,
    DOMAIN_LISTS_SEEDED_KEY,
    DomainListCreate,
    DomainListUpdate,
    DomainRepository,
    SUPPRESS_IPV6_AUTO_DEFAULT_KEY,
    SUPPRESS_IPV6_MANUAL_DEFAULT_KEY,
    SyncPendingConfirmation,
    SyncPreview,
)
from dns2bgp_resolver.domain import (
    Domain,
    DomainList,
    DomainName,
    IpAddress,
    PassiveHit,
    ResolvedAddress,
    StaticPrefix,
)
from dns2bgp_resolver.infrastructure.db.models import (
    AddressRow,
    AppSettingRow,
    AutoExcludeKeywordRow,
    Base,
    DomainListRow,
    DomainRow,
    PassiveHitRow,
    StaticPrefixRow,
    SyncPendingConfirmationRow,
)

logger = logging.getLogger(__name__)

_BATCH_SIZE = 500
_SQLITE_BUSY_TIMEOUT_MS = 30_000

# asyncpg/PG18 rejects integer 1 for boolean columns; SQLite accepted it.
# Bind a real bool and CAST so both dialects store TRUE, not an int.
_SQL_BOOL_TRUE = "CAST(:enabled AS BOOLEAN)"
_SQL_BOOL_TRUE_PARAMS = {"enabled": True}


def _ensure_aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _normalize_suppress_ipv6(raw: object) -> str:
    if raw in (None, "", "default"):
        return "default"
    if raw in (True, 1, "1", "on", "true", "True"):
        return "on"
    if raw in (False, 0, "0", "off", "false", "False"):
        return "off"
    text = str(raw).strip().lower()
    if text in ("default", "on", "off"):
        return text
    return "default"


def _normalize_route_policy(raw: object) -> str:
    text = str(raw or "announce").strip().lower()
    return "direct" if text == "direct" else "announce"


def _row_to_domain(row: DomainRow) -> Domain:
    return Domain(
        id=row.id,
        name=DomainName(row.name),
        source=row.source,  # type: ignore[arg-type]
        list_id=row.list_id,
        enabled=row.enabled,
        match_mode=getattr(row, "match_mode", None) or "suffix",  # type: ignore[arg-type]
        suppress_ipv6=_normalize_suppress_ipv6(getattr(row, "suppress_ipv6", "default")),  # type: ignore[arg-type]
        route_policy=_normalize_route_policy(getattr(row, "route_policy", "announce")),  # type: ignore[arg-type]
        created_at=_ensure_aware(row.created_at),
        next_resolve_at=_ensure_aware(row.next_resolve_at),
        last_resolved_at=_ensure_aware(row.last_resolved_at),
        last_error=row.last_error,
        addresses=[
            ResolvedAddress(ip=IpAddress(a.ip), ttl_seconds=a.ttl_seconds) for a in row.addresses
        ],
    )


def _row_to_static_prefix(row: StaticPrefixRow) -> StaticPrefix:
    return StaticPrefix(
        id=row.id,
        cidr=row.cidr,
        name=row.name,
        enabled=row.enabled,
        route_policy=_normalize_route_policy(getattr(row, "route_policy", "announce")),  # type: ignore[arg-type]
        created_at=_ensure_aware(row.created_at),
    )


def _row_to_domain_list(row: DomainListRow) -> DomainList:
    return DomainList(
        id=row.id,
        name=row.name,
        type=row.type,  # type: ignore[arg-type]
        url=row.url,
        file_content=row.file_content,
        enabled=row.enabled,
        sync_interval=row.sync_interval,
        last_sync_at=_ensure_aware(row.last_sync_at),
        created_at=_ensure_aware(row.created_at),
    )


def _row_to_pending(
    row: SyncPendingConfirmationRow, *, load_names: bool = True
) -> SyncPendingConfirmation:
    names: frozenset[str] = frozenset()
    if load_names:
        names = frozenset(json.loads(row.target_names))
    return SyncPendingConfirmation(
        token=row.token,
        list_id=row.list_id,
        list_name=row.list_name,
        target_names=names,
        would_add=row.would_add,
        would_remove=row.would_remove,
        current_count=row.current_count,
        created_at=_ensure_aware(row.created_at) or row.created_at,
        expires_at=_ensure_aware(row.expires_at) or row.expires_at,
    )


class SqlAlchemyDomainRepository(DomainRepository):
    """Works with SQLite and PostgreSQL via SQLAlchemy async URL."""

    def __init__(self, database_url: str) -> None:
        connect_args: dict[str, float] = {}
        if database_url.startswith("sqlite"):
            connect_args["timeout"] = 30.0
        self._engine = create_async_engine(database_url, echo=False, connect_args=connect_args)
        self._session_factory = async_sessionmaker(
            self._engine, class_=AsyncSession, expire_on_commit=False
        )
        self._write_lock = asyncio.Lock()

    @property
    def sync_in_progress(self) -> bool:
        return self._write_lock.locked()

    async def _configure_sqlite(self, conn) -> None:
        await conn.execute(text(f"PRAGMA busy_timeout={_SQLITE_BUSY_TIMEOUT_MS}"))
        await conn.execute(text("PRAGMA journal_mode=WAL"))
        await conn.execute(text("PRAGMA synchronous=NORMAL"))

    async def initialize(self) -> None:
        async with self._engine.begin() as conn:
            if conn.dialect.name == "sqlite":
                await self._configure_sqlite(conn)
            await conn.run_sync(Base.metadata.create_all)
            if conn.dialect.name == "sqlite":
                result = await conn.execute(text("PRAGMA table_info(domains)"))
                columns = {row[1] for row in result.fetchall()}
                if "source" not in columns:
                    await conn.execute(
                        text(
                            "ALTER TABLE domains ADD COLUMN source VARCHAR(16) "
                            "NOT NULL DEFAULT 'manual'"
                        )
                    )
                    await conn.execute(
                        text("CREATE INDEX IF NOT EXISTS ix_domains_source ON domains (source)")
                    )
                if "list_id" not in columns:
                    await conn.execute(text("ALTER TABLE domains ADD COLUMN list_id INTEGER"))
                    await conn.execute(
                        text("CREATE INDEX IF NOT EXISTS ix_domains_list_id ON domains (list_id)")
                    )
                if "match_mode" not in columns:
                    await conn.execute(
                        text(
                            "ALTER TABLE domains ADD COLUMN match_mode VARCHAR(16) "
                            "NOT NULL DEFAULT 'suffix'"
                        )
                    )
                if "suppress_ipv6" not in columns:
                    await conn.execute(
                        text(
                            "ALTER TABLE domains ADD COLUMN suppress_ipv6 VARCHAR(8) "
                            "NOT NULL DEFAULT 'default'"
                        )
                    )
                else:
                    await conn.execute(
                        text(
                            "UPDATE domains SET suppress_ipv6 = 'default' "
                            "WHERE typeof(suppress_ipv6) = 'integer' "
                            "OR lower(CAST(suppress_ipv6 AS TEXT)) "
                            "NOT IN ('default', 'on', 'off')"
                        )
                    )
                if "route_policy" not in columns:
                    await conn.execute(
                        text(
                            "ALTER TABLE domains ADD COLUMN route_policy VARCHAR(8) "
                            "NOT NULL DEFAULT 'announce'"
                        )
                    )
                result = await conn.execute(text("PRAGMA table_info(static_prefixes)"))
                sp_columns = {row[1] for row in result.fetchall()}
                if "route_policy" not in sp_columns:
                    await conn.execute(
                        text(
                            "ALTER TABLE static_prefixes ADD COLUMN route_policy VARCHAR(8) "
                            "NOT NULL DEFAULT 'announce'"
                        )
                    )
            elif conn.dialect.name == "postgresql":
                result = await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = 'domains' AND column_name = 'source'"
                    )
                )
                if result.fetchone() is None:
                    await conn.execute(
                        text(
                            "ALTER TABLE domains ADD COLUMN source VARCHAR(16) "
                            "NOT NULL DEFAULT 'manual'"
                        )
                    )
                result = await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = 'domains' AND column_name = 'list_id'"
                    )
                )
                if result.fetchone() is None:
                    await conn.execute(text("ALTER TABLE domains ADD COLUMN list_id INTEGER"))
                result = await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = 'domains' AND column_name = 'match_mode'"
                    )
                )
                if result.fetchone() is None:
                    await conn.execute(
                        text(
                            "ALTER TABLE domains ADD COLUMN match_mode VARCHAR(16) "
                            "NOT NULL DEFAULT 'suffix'"
                        )
                    )
                result = await conn.execute(
                    text(
                        "SELECT data_type FROM information_schema.columns "
                        "WHERE table_name = 'domains' AND column_name = 'suppress_ipv6'"
                    )
                )
                col = result.fetchone()
                if col is None:
                    await conn.execute(
                        text(
                            "ALTER TABLE domains ADD COLUMN suppress_ipv6 VARCHAR(8) "
                            "NOT NULL DEFAULT 'default'"
                        )
                    )
                elif col[0] == "boolean":
                    await conn.execute(
                        text(
                            "ALTER TABLE domains ALTER COLUMN suppress_ipv6 "
                            "DROP DEFAULT"
                        )
                    )
                    await conn.execute(
                        text(
                            "ALTER TABLE domains ALTER COLUMN suppress_ipv6 "
                            "TYPE VARCHAR(8) USING 'default'"
                        )
                    )
                    await conn.execute(
                        text(
                            "ALTER TABLE domains ALTER COLUMN suppress_ipv6 "
                            "SET DEFAULT 'default'"
                        )
                    )
                else:
                    await conn.execute(
                        text(
                            "UPDATE domains SET suppress_ipv6 = 'default' "
                            "WHERE suppress_ipv6 NOT IN ('default', 'on', 'off')"
                        )
                    )
                result = await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = 'domains' AND column_name = 'route_policy'"
                    )
                )
                if result.fetchone() is None:
                    await conn.execute(
                        text(
                            "ALTER TABLE domains ADD COLUMN route_policy VARCHAR(8) "
                            "NOT NULL DEFAULT 'announce'"
                        )
                    )
                result = await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = 'static_prefixes' "
                        "AND column_name = 'route_policy'"
                    )
                )
                if result.fetchone() is None:
                    await conn.execute(
                        text(
                            "ALTER TABLE static_prefixes ADD COLUMN route_policy "
                            "VARCHAR(8) NOT NULL DEFAULT 'announce'"
                        )
                    )

            # Legacy route_policy value 'vpn' → 'announce' (both dialects).
            await conn.execute(
                text("UPDATE domains SET route_policy = 'announce' WHERE route_policy = 'vpn'")
            )
            await conn.execute(
                text(
                    "UPDATE static_prefixes SET route_policy = 'announce' "
                    "WHERE route_policy = 'vpn'"
                )
            )

    async def close(self) -> None:
        await self._engine.dispose()

    async def add(self, domain: Domain) -> Domain:
        row = DomainRow(
            name=str(domain.name),
            source=domain.source,
            list_id=domain.list_id,
            enabled=domain.enabled,
            match_mode=domain.match_mode,
            suppress_ipv6=domain.suppress_ipv6,
            route_policy=_normalize_route_policy(domain.route_policy),
        )
        async with self._session_factory() as session:
            session.add(row)
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise DomainAlreadyExistsError(str(domain.name)) from exc
            await session.refresh(row)
            return _row_to_domain(row)

    async def remove(self, name: DomainName) -> bool:
        async with self._session_factory() as session:
            result = await session.execute(select(DomainRow).where(DomainRow.name == str(name)))
            row = result.scalar_one_or_none()
            if row is None:
                return False
            # Passive hits key off the rule name; drop them with the domain so
            # orphaned CDN edges cannot keep /24 aggregates in bird forever.
            await session.execute(
                delete(PassiveHitRow).where(PassiveHitRow.matched_name == str(name))
            )
            await session.delete(row)
            await session.commit()
            return True

    async def get(self, name: DomainName) -> Domain | None:
        async with self._session_factory() as session:
            result = await session.execute(select(DomainRow).where(DomainRow.name == str(name)))
            row = result.scalar_one_or_none()
            return _row_to_domain(row) if row else None

    async def get_by_id(self, domain_id: int) -> Domain | None:
        async with self._session_factory() as session:
            result = await session.execute(select(DomainRow).where(DomainRow.id == domain_id))
            row = result.scalar_one_or_none()
            return _row_to_domain(row) if row else None

    async def list_all(self) -> list[Domain]:
        async with self._session_factory() as session:
            result = await session.execute(select(DomainRow).order_by(DomainRow.name))
            rows = result.scalars().all()
            return [_row_to_domain(r) for r in rows]

    async def list_manual(
        self, *, offset: int = 0, limit: int | None = None
    ) -> tuple[list[Domain], int]:
        async with self._session_factory() as session:
            base = select(DomainRow).where(DomainRow.source == "manual")
            count_result = await session.execute(
                select(func.count()).select_from(base.subquery())
            )
            total = count_result.scalar_one()
            query = base.order_by(DomainRow.name).offset(offset)
            if limit is not None:
                query = query.limit(limit)
            result = await session.execute(query)
            rows = result.scalars().all()
            return [_row_to_domain(r) for r in rows], total

    async def search_auto(
        self, query: str, *, offset: int = 0, limit: int = 50
    ) -> tuple[list[Domain], int]:
        async with self._session_factory() as session:
            base = select(DomainRow).where(DomainRow.source == "auto")
            if query:
                pattern = f"%{query.lower()}%"
                base = base.where(func.lower(DomainRow.name).like(pattern))
            count_result = await session.execute(
                select(func.count()).select_from(base.subquery())
            )
            total = count_result.scalar_one()
            result = await session.execute(
                base.order_by(DomainRow.name).offset(offset).limit(limit)
            )
            rows = result.scalars().all()
            return [_row_to_domain(r) for r in rows], total

    async def sync_auto_domains(self, names: set[str]) -> AutoSyncResult:
        async with self._session_factory() as session:
            result = await session.execute(select(DomainListRow.id).limit(1))
            list_id = result.scalar_one_or_none()
        if list_id is None:
            return await self._sync_domains_legacy(names)
        return await self.sync_list_domains(list_id, names)

    async def sync_list_domains(self, list_id: int, names: set[str]) -> AutoSyncResult:
        async with self._write_lock:
            async with self._session_factory() as session:
                manual_result = await session.execute(
                    select(DomainRow.name).where(DomainRow.source == "manual")
                )
                manual_names = {row[0] for row in manual_result.fetchall()}

            skipped_manual = len(names & manual_names)
            target = names - manual_names

            async with self._engine.begin() as conn:
                if conn.dialect.name == "sqlite":
                    await self._configure_sqlite(conn)

                await conn.execute(
                    text(
                        "CREATE TEMP TABLE IF NOT EXISTS sync_target "
                        "(name VARCHAR(253) PRIMARY KEY)"
                    )
                )
                await conn.execute(text("DELETE FROM sync_target"))
                target_list = sorted(target)
                for offset in range(0, len(target_list), _BATCH_SIZE):
                    batch = target_list[offset : offset + _BATCH_SIZE]
                    await conn.execute(
                        text("INSERT INTO sync_target (name) VALUES (:name)"),
                        [{"name": name} for name in batch],
                    )

                remove_result = await conn.execute(
                    text(
                        "DELETE FROM domains WHERE source = 'auto' AND list_id = :list_id "
                        "AND name NOT IN (SELECT name FROM sync_target)"
                    ),
                    {"list_id": list_id},
                )
                removed = remove_result.rowcount if remove_result.rowcount >= 0 else 0

                add_result = await conn.execute(
                    text(
                        "INSERT INTO domains (name, source, list_id, enabled, match_mode, "
                        "suppress_ipv6, route_policy) "
                        f"SELECT t.name, 'auto', :list_id, {_SQL_BOOL_TRUE}, "
                        "'suffix', 'default', 'announce' "
                        "FROM sync_target t "
                        "WHERE NOT EXISTS (SELECT 1 FROM domains d WHERE d.name = t.name)"
                    ),
                    {"list_id": list_id, **_SQL_BOOL_TRUE_PARAMS},
                )
                added = add_result.rowcount if add_result.rowcount >= 0 else 0

            return AutoSyncResult(
                added=added,
                removed=removed,
                skipped_manual=skipped_manual,
            )

    async def _sync_domains_legacy(self, names: set[str]) -> AutoSyncResult:
        async with self._write_lock:
            async with self._session_factory() as session:
                manual_result = await session.execute(
                    select(DomainRow.name).where(DomainRow.source == "manual")
                )
                manual_names = {row[0] for row in manual_result.fetchall()}

            skipped_manual = len(names & manual_names)
            target = names - manual_names

            async with self._engine.begin() as conn:
                if conn.dialect.name == "sqlite":
                    await self._configure_sqlite(conn)

                await conn.execute(
                    text(
                        "CREATE TEMP TABLE IF NOT EXISTS sync_target "
                        "(name VARCHAR(253) PRIMARY KEY)"
                    )
                )
                await conn.execute(text("DELETE FROM sync_target"))
                target_list = sorted(target)
                for offset in range(0, len(target_list), _BATCH_SIZE):
                    batch = target_list[offset : offset + _BATCH_SIZE]
                    await conn.execute(
                        text("INSERT INTO sync_target (name) VALUES (:name)"),
                        [{"name": name} for name in batch],
                    )

                remove_result = await conn.execute(
                    text(
                        "DELETE FROM domains WHERE source = 'auto' "
                        "AND name NOT IN (SELECT name FROM sync_target)"
                    )
                )
                removed = remove_result.rowcount if remove_result.rowcount >= 0 else 0

                add_result = await conn.execute(
                    text(
                        "INSERT INTO domains (name, source, enabled, match_mode, "
                        "suppress_ipv6, route_policy) "
                        f"SELECT t.name, 'auto', {_SQL_BOOL_TRUE}, "
                        "'suffix', 'default', 'announce' "
                        "FROM sync_target t "
                        "WHERE NOT EXISTS (SELECT 1 FROM domains d WHERE d.name = t.name)"
                    ),
                    {**_SQL_BOOL_TRUE_PARAMS},
                )
                added = add_result.rowcount if add_result.rowcount >= 0 else 0

            return AutoSyncResult(
                added=added,
                removed=removed,
                skipped_manual=skipped_manual,
            )

    async def exclude_manual_names(self, names: set[str]) -> set[str]:
        if not names:
            return set()
        async with self._session_factory() as session:
            manual_result = await session.execute(
                select(DomainRow.name).where(DomainRow.source == "manual")
            )
            manual_names = {row[0] for row in manual_result.fetchall()}
        return names - manual_names

    async def preview_list_sync(self, list_id: int, names: set[str]) -> SyncPreview:
        """Count-only dry-run; does not materialize target_names."""
        async with self._session_factory() as session:
            manual_result = await session.execute(
                select(DomainRow.name).where(DomainRow.source == "manual")
            )
            manual_names = {row[0] for row in manual_result.fetchall()}

            current_result = await session.execute(
                select(DomainRow.name).where(
                    DomainRow.source == "auto", DomainRow.list_id == list_id
                )
            )
            current = {row[0] for row in current_result.fetchall()}

        skipped_manual = len(names & manual_names)
        target = names - manual_names
        would_add = len(target - current)
        would_remove = len(current - target)
        return SyncPreview(
            list_id=list_id,
            current_count=len(current),
            target_count=len(target),
            would_add=would_add,
            would_remove=would_remove,
            skipped_manual=skipped_manual,
        )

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
        # Avoid sorted() copy — order does not matter for later frozenset apply.
        payload = json.dumps(list(target_names))
        async with self._session_factory() as session:
            existing = await session.execute(
                select(SyncPendingConfirmationRow).where(
                    SyncPendingConfirmationRow.list_id == list_id
                )
            )
            old = existing.scalar_one_or_none()
            if old is not None:
                await session.delete(old)
                await session.flush()
            row = SyncPendingConfirmationRow(
                token=token,
                list_id=list_id,
                list_name=list_name,
                target_names=payload,
                would_add=would_add,
                would_remove=would_remove,
                current_count=current_count,
                created_at=created_at,
                expires_at=expires_at,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _row_to_pending(row)

    async def get_sync_pending(self, token: str) -> SyncPendingConfirmation | None:
        async with self._session_factory() as session:
            row = await session.get(SyncPendingConfirmationRow, token)
            return _row_to_pending(row) if row else None

    async def get_sync_pending_by_list(self, list_id: int) -> SyncPendingConfirmation | None:
        async with self._session_factory() as session:
            result = await session.execute(
                select(SyncPendingConfirmationRow).where(
                    SyncPendingConfirmationRow.list_id == list_id
                )
            )
            row = result.scalar_one_or_none()
            return _row_to_pending(row) if row else None

    async def get_sync_pending_meta(self, list_id: int) -> SyncPendingConfirmation | None:
        async with self._session_factory() as session:
            result = await session.execute(
                select(SyncPendingConfirmationRow).where(
                    SyncPendingConfirmationRow.list_id == list_id
                )
            )
            row = result.scalar_one_or_none()
            return _row_to_pending(row, load_names=False) if row else None

    async def delete_sync_pending(self, token: str) -> bool:
        async with self._session_factory() as session:
            row = await session.get(SyncPendingConfirmationRow, token)
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
            return True

    async def cleanup_expired_sync_pending(self, now: datetime) -> int:
        async with self._session_factory() as session:
            result = await session.execute(
                delete(SyncPendingConfirmationRow).where(
                    SyncPendingConfirmationRow.expires_at <= now
                )
            )
            await session.commit()
            return int(result.rowcount or 0)

    async def clear_list_domains(self, list_id: int) -> int:
        async with self._write_lock:
            async with self._session_factory() as session:
                domain_ids = select(DomainRow.id).where(
                    DomainRow.source == "auto", DomainRow.list_id == list_id
                )
                await session.execute(
                    delete(AddressRow).where(AddressRow.domain_id.in_(domain_ids))
                )
                result = await session.execute(
                    delete(DomainRow).where(
                        DomainRow.source == "auto", DomainRow.list_id == list_id
                    )
                )
                await session.commit()
                return int(result.rowcount or 0)

    async def list_domain_lists(self) -> list[DomainList]:
        async with self._session_factory() as session:
            result = await session.execute(select(DomainListRow).order_by(DomainListRow.name))
            return [_row_to_domain_list(r) for r in result.scalars().all()]

    async def get_domain_list(self, list_id: int) -> DomainList | None:
        async with self._session_factory() as session:
            row = await session.get(DomainListRow, list_id)
            return _row_to_domain_list(row) if row else None

    async def add_domain_list(self, data: DomainListCreate) -> DomainList:
        row = DomainListRow(
            name=data.name,
            type=data.type,
            url=data.url,
            file_content=data.file_content,
            enabled=data.enabled,
            sync_interval=data.sync_interval,
        )
        async with self._session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _row_to_domain_list(row)

    async def update_domain_list(self, list_id: int, data: DomainListUpdate) -> DomainList | None:
        async with self._session_factory() as session:
            row = await session.get(DomainListRow, list_id)
            if row is None:
                return None
            if data.name is not None:
                row.name = data.name
            if data.enabled is not None:
                row.enabled = data.enabled
            if data.unset_sync_interval:
                row.sync_interval = None
            elif data.sync_interval is not None:
                row.sync_interval = data.sync_interval
            if data.url is not None:
                row.url = data.url
            if data.file_content is not None:
                row.file_content = data.file_content
            await session.commit()
            await session.refresh(row)
            return _row_to_domain_list(row)

    async def remove_domain_list(self, list_id: int) -> bool:
        async with self._session_factory() as session:
            row = await session.get(DomainListRow, list_id)
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
            return True

    async def mark_list_synced(self, list_id: int, synced_at: datetime) -> None:
        async with self._session_factory() as session:
            row = await session.get(DomainListRow, list_id)
            if row is None:
                return
            row.last_sync_at = synced_at
            await session.commit()

    async def get_default_sync_interval(self) -> int:
        async with self._session_factory() as session:
            row = await session.get(AppSettingRow, DEFAULT_SYNC_INTERVAL_KEY)
            if row is None:
                return DEFAULT_SYNC_INTERVAL_SECONDS
            try:
                return int(row.value)
            except ValueError:
                return DEFAULT_SYNC_INTERVAL_SECONDS

    async def set_default_sync_interval(self, seconds: int) -> None:
        async with self._session_factory() as session:
            row = await session.get(AppSettingRow, DEFAULT_SYNC_INTERVAL_KEY)
            if row is None:
                session.add(AppSettingRow(key=DEFAULT_SYNC_INTERVAL_KEY, value=str(seconds)))
            else:
                row.value = str(seconds)
            await session.commit()

    async def _get_bool_setting(self, key: str, *, default: bool = True) -> bool:
        async with self._session_factory() as session:
            row = await session.get(AppSettingRow, key)
            if row is None:
                return default
            return row.value.strip().lower() in ("1", "true", "yes", "on")

    async def _set_bool_setting(self, key: str, value: bool) -> None:
        text = "1" if value else "0"
        async with self._session_factory() as session:
            row = await session.get(AppSettingRow, key)
            if row is None:
                session.add(AppSettingRow(key=key, value=text))
            else:
                row.value = text
            await session.commit()

    async def get_suppress_ipv6_defaults(self) -> tuple[bool, bool]:
        manual = await self._get_bool_setting(SUPPRESS_IPV6_MANUAL_DEFAULT_KEY, default=True)
        auto = await self._get_bool_setting(SUPPRESS_IPV6_AUTO_DEFAULT_KEY, default=True)
        return manual, auto

    async def set_suppress_ipv6_manual_default(self, enabled: bool) -> None:
        await self._set_bool_setting(SUPPRESS_IPV6_MANUAL_DEFAULT_KEY, enabled)

    async def set_suppress_ipv6_auto_default(self, enabled: bool) -> None:
        await self._set_bool_setting(SUPPRESS_IPV6_AUTO_DEFAULT_KEY, enabled)

    async def seed_domain_list(
        self,
        *,
        name: str,
        list_type: str,
        url: str | None,
        sync_interval: int,
    ) -> DomainList | None:
        async with self._session_factory() as session:
            seeded = await session.get(AppSettingRow, DOMAIN_LISTS_SEEDED_KEY)
            existing = await session.execute(select(DomainListRow.id).limit(1))
            has_lists = existing.scalar_one_or_none() is not None

            if seeded is not None:
                if not has_lists:
                    return None
                result = await session.execute(select(DomainListRow).limit(1))
                return _row_to_domain_list(result.scalar_one())

            if has_lists:
                session.add(AppSettingRow(key=DOMAIN_LISTS_SEEDED_KEY, value="1"))
                await session.commit()
                result = await session.execute(select(DomainListRow).limit(1))
                return _row_to_domain_list(result.scalar_one())

            setting = await session.get(AppSettingRow, DEFAULT_SYNC_INTERVAL_KEY)
            if setting is None:
                session.add(
                    AppSettingRow(
                        key=DEFAULT_SYNC_INTERVAL_KEY,
                        value=str(sync_interval),
                    )
                )
            session.add(AppSettingRow(key=DOMAIN_LISTS_SEEDED_KEY, value="1"))
            list_row = DomainListRow(
                name=name,
                type=list_type,
                url=url,
                enabled=True,
            )
            session.add(list_row)
            await session.flush()

            await session.execute(
                text(
                    "UPDATE domains SET list_id = :list_id "
                    "WHERE source = 'auto' AND list_id IS NULL"
                ),
                {"list_id": list_row.id},
            )
            await session.commit()
            await session.refresh(list_row)
            return _row_to_domain_list(list_row)

    async def list_exclude_keywords(self) -> list[str]:
        async with self._session_factory() as session:
            result = await session.execute(
                select(AutoExcludeKeywordRow.keyword).order_by(AutoExcludeKeywordRow.keyword)
            )
            return list(result.scalars().all())

    async def add_exclude_keyword(self, keyword: str) -> bool:
        normalized = keyword.strip().lower()
        if not normalized:
            return False
        async with self._session_factory() as session:
            existing = await session.execute(
                select(AutoExcludeKeywordRow).where(
                    AutoExcludeKeywordRow.keyword == normalized
                )
            )
            if existing.scalar_one_or_none() is not None:
                return False
            session.add(AutoExcludeKeywordRow(keyword=normalized))
            await session.commit()
            return True

    async def remove_exclude_keyword(self, keyword: str) -> bool:
        normalized = keyword.strip().lower()
        async with self._session_factory() as session:
            result = await session.execute(
                select(AutoExcludeKeywordRow).where(
                    AutoExcludeKeywordRow.keyword == normalized
                )
            )
            row = result.scalar_one_or_none()
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
            return True

    def _due_filter(self, now: datetime):
        return (
            DomainRow.enabled.is_(True),
            DomainRow.source == "manual",
            (DomainRow.next_resolve_at.is_(None)) | (DomainRow.next_resolve_at <= now),
        )

    async def list_due(self, now: datetime, *, limit: int | None = None) -> list[Domain]:
        if self.sync_in_progress:
            logger.debug("skipping list_due while auto sync is in progress")
            return []
        async with self._session_factory() as session:
            # Manual exact + suffix: resolve the stored apex (youtube.com for
            # *.youtube.com). Auto domains stay dnstap-only.
            query = (
                select(DomainRow)
                .where(*self._due_filter(now))
                .order_by(DomainRow.next_resolve_at.asc().nullsfirst(), DomainRow.name)
            )
            if limit is not None:
                query = query.limit(limit)
            result = await session.execute(query)
            rows = result.scalars().all()
            return [_row_to_domain(r) for r in rows]

    async def count_due(self, now: datetime) -> int:
        if self.sync_in_progress:
            return 0
        async with self._session_factory() as session:
            return int(
                await session.scalar(
                    select(func.count()).select_from(DomainRow).where(*self._due_filter(now))
                )
                or 0
            )

    async def list_index_names(self) -> list[str]:
        async with self._session_factory() as session:
            result = await session.execute(
                select(DomainRow.name).where(DomainRow.enabled.is_(True))
            )
            return list(result.scalars().all())

    async def list_index_rules(self) -> list[tuple[str, str, str]]:
        async with self._session_factory() as session:
            result = await session.execute(
                select(
                    DomainRow.name, DomainRow.match_mode, DomainRow.route_policy
                ).where(DomainRow.enabled.is_(True))
            )
            return [
                (name, mode or "suffix", _normalize_route_policy(policy))
                for name, mode, policy in result.all()
            ]

    async def list_ipv6_suppress_names(self) -> list[str]:
        from dns2bgp_resolver.domain import filter_suppress_names_manual_priority

        manual_default, auto_default = await self.get_suppress_ipv6_defaults()
        # Only load rows that can affect the suppress export (not all ~100k domains).
        suppress_clause = or_(
            DomainRow.suppress_ipv6 == "on",
            and_(
                DomainRow.suppress_ipv6 == "default",
                DomainRow.source == "manual",
                literal(manual_default),
            ),
            and_(
                DomainRow.suppress_ipv6 == "default",
                DomainRow.source == "auto",
                literal(auto_default),
            ),
        )
        allow_clause = and_(
            DomainRow.source == "manual",
            or_(
                DomainRow.suppress_ipv6 == "off",
                and_(DomainRow.suppress_ipv6 == "default", literal(not manual_default)),
            ),
        )
        async with self._session_factory() as session:
            suppress_result = await session.execute(
                select(DomainRow.name, DomainRow.source).where(
                    DomainRow.enabled.is_(True), suppress_clause
                )
            )
            suppress_pairs = [(name, source) for name, source in suppress_result.all()]
            allow_result = await session.execute(
                select(DomainRow.name).where(DomainRow.enabled.is_(True), allow_clause)
            )
            manual_allow = list(allow_result.scalars().all())
            return filter_suppress_names_manual_priority(
                suppress_names=suppress_pairs,
                manual_allow_names=manual_allow,
            )

    async def set_suppress_ipv6(self, domain_id: int, mode: str) -> Domain | None:
        normalized = _normalize_suppress_ipv6(mode)
        if normalized not in ("default", "on", "off"):
            normalized = "default"
        async with self._session_factory() as session:
            row = await session.get(DomainRow, domain_id)
            if row is None:
                return None
            row.suppress_ipv6 = normalized
            await session.commit()
            await session.refresh(row)
            return _row_to_domain(row)

    async def set_route_policy(self, domain_id: int, policy: str) -> Domain | None:
        normalized = _normalize_route_policy(policy)
        async with self._session_factory() as session:
            row = await session.get(DomainRow, domain_id)
            if row is None:
                return None
            if row.source != "manual" and normalized == "direct":
                return None
            row.route_policy = normalized
            await session.commit()
            await session.refresh(row)
            return _row_to_domain(row)

    async def set_static_prefix_route_policy(
        self, prefix_id: int, policy: str
    ) -> StaticPrefix | None:
        normalized = _normalize_route_policy(policy)
        async with self._session_factory() as session:
            row = await session.get(StaticPrefixRow, prefix_id)
            if row is None:
                return None
            row.route_policy = normalized
            await session.commit()
            await session.refresh(row)
            return _row_to_static_prefix(row)

    async def replace_addresses(
        self,
        domain_id: int,
        addresses: list[ResolvedAddress],
        *,
        resolved_at: datetime,
        next_resolve_at: datetime,
        error: str | None = None,
    ) -> Domain:
        async with self._session_factory() as session:
            row = await session.get(DomainRow, domain_id)
            if row is None:
                raise ValueError(f"domain id not found: {domain_id}")

            by_ip = {a.ip: a for a in row.addresses}
            new_by_ip = {str(a.ip): a for a in addresses}
            for ip, addr_row in list(by_ip.items()):
                if ip not in new_by_ip:
                    row.addresses.remove(addr_row)
            for ip, addr in new_by_ip.items():
                existing = by_ip.get(ip)
                if existing is not None:
                    existing.ttl_seconds = addr.ttl_seconds
                    existing.last_seen = resolved_at
                else:
                    row.addresses.append(
                        AddressRow(
                            ip=ip,
                            family=addr.ip.family,
                            ttl_seconds=addr.ttl_seconds,
                            first_seen=resolved_at,
                            last_seen=resolved_at,
                        )
                    )
            row.last_resolved_at = resolved_at
            row.next_resolve_at = next_resolve_at
            row.last_error = error
            await session.commit()
            await session.refresh(row)
            return _row_to_domain(row)

    async def mark_resolve_error(
        self,
        domain_id: int,
        *,
        error: str,
        next_resolve_at: datetime,
    ) -> None:
        async with self._session_factory() as session:
            row = await session.get(DomainRow, domain_id)
            if row is None:
                return
            row.last_error = error
            row.next_resolve_at = next_resolve_at
            await session.commit()

    async def all_active_ips(self) -> list[str]:
        async with self._session_factory() as session:
            result = await session.execute(
                select(AddressRow.ip)
                .join(DomainRow)
                .where(DomainRow.enabled.is_(True))
                .where(DomainRow.source == "manual")
                .where(AddressRow.family == 4)
            )
            return list(result.scalars().all())

    async def all_active_ips_with_policy(self) -> list[tuple[str, str]]:
        async with self._session_factory() as session:
            result = await session.execute(
                select(AddressRow.ip, DomainRow.route_policy)
                .join(DomainRow)
                .where(DomainRow.enabled.is_(True))
                .where(DomainRow.source == "manual")
                .where(AddressRow.family == 4)
            )
            return [
                (ip, _normalize_route_policy(policy)) for ip, policy in result.all()
            ]

    async def add_static_prefix(self, prefix: StaticPrefix) -> StaticPrefix:
        row = StaticPrefixRow(
            cidr=prefix.cidr,
            name=prefix.name,
            enabled=prefix.enabled,
            route_policy=_normalize_route_policy(prefix.route_policy),
        )
        async with self._session_factory() as session:
            session.add(row)
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise DomainAlreadyExistsError(prefix.cidr) from exc
            await session.refresh(row)
            return _row_to_static_prefix(row)

    async def remove_static_prefix(self, cidr: str) -> bool:
        from ipaddress import ip_network

        normalized = str(ip_network(cidr, strict=False))
        async with self._session_factory() as session:
            result = await session.execute(
                select(StaticPrefixRow).where(StaticPrefixRow.cidr == normalized)
            )
            row = result.scalar_one_or_none()
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
            return True

    async def list_static_prefixes(self) -> list[StaticPrefix]:
        async with self._session_factory() as session:
            result = await session.execute(
                select(StaticPrefixRow).order_by(StaticPrefixRow.cidr)
            )
            return [_row_to_static_prefix(r) for r in result.scalars().all()]

    async def upsert_passive_hit(
        self, ip: str, matched_name: str, *, seen_at: datetime
    ) -> bool:
        async with self._session_factory() as session:
            result = await session.execute(select(PassiveHitRow).where(PassiveHitRow.ip == ip))
            row = result.scalar_one_or_none()
            if row is None:
                session.add(
                    PassiveHitRow(
                        ip=ip,
                        matched_name=matched_name,
                        first_seen=seen_at,
                        last_seen=seen_at,
                    )
                )
                await session.commit()
                return True
            row.matched_name = matched_name
            row.last_seen = seen_at
            await session.commit()
            return False

    async def list_passive_ips(self) -> list[str]:
        async with self._session_factory() as session:
            result = await session.execute(select(PassiveHitRow.ip))
            return list(result.scalars().all())

    async def count_passive_ips(self) -> int:
        async with self._session_factory() as session:
            return int(
                await session.scalar(select(func.count()).select_from(PassiveHitRow)) or 0
            )

    async def count_passive_announce_ips(self) -> int:
        async with self._session_factory() as session:
            return int(
                await session.scalar(
                    select(func.count())
                    .select_from(PassiveHitRow)
                    .join(DomainRow, DomainRow.name == PassiveHitRow.matched_name)
                    .where(
                        DomainRow.enabled.is_(True),
                        DomainRow.route_policy != "direct",
                    )
                )
                or 0
            )

    async def count_active_manual_ips(self) -> int:
        async with self._session_factory() as session:
            return int(
                await session.scalar(
                    select(func.count())
                    .select_from(AddressRow)
                    .join(DomainRow, DomainRow.id == AddressRow.domain_id)
                    .where(
                        DomainRow.enabled.is_(True),
                        DomainRow.source == "manual",
                    )
                )
                or 0
            )

    async def count_static_prefixes(self) -> tuple[int, int]:
        async with self._session_factory() as session:
            total = int(
                await session.scalar(select(func.count()).select_from(StaticPrefixRow)) or 0
            )
            enabled = int(
                await session.scalar(
                    select(func.count())
                    .select_from(StaticPrefixRow)
                    .where(StaticPrefixRow.enabled.is_(True))
                )
                or 0
            )
            return total, enabled

    async def list_passive_ips_with_policy(self) -> list[tuple[str, str]]:
        """Passive IPs still tied to an enabled domain, with that domain's policy.

        Orphan hits (domain removed) are omitted so they cannot keep CDN /24s
        in the bird pool after remove.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(PassiveHitRow.ip, DomainRow.route_policy)
                .join(DomainRow, DomainRow.name == PassiveHitRow.matched_name)
                .where(DomainRow.enabled.is_(True))
            )
            return [
                (ip, _normalize_route_policy(policy)) for ip, policy in result.all()
            ]

    async def purge_orphan_passive_hits(self) -> int:
        """Delete passive hits whose matched_name no longer exists as a domain."""
        async with self._session_factory() as session:
            result = await session.execute(
                delete(PassiveHitRow).where(
                    ~PassiveHitRow.matched_name.in_(select(DomainRow.name))
                )
            )
            await session.commit()
            return int(result.rowcount or 0)

    async def enforce_passive_limits(
        self,
        *,
        max_ips: int = 0,
        older_than: datetime | None = None,
    ) -> int:
        deleted = 0
        async with self._session_factory() as session:
            if older_than is not None:
                result = await session.execute(
                    delete(PassiveHitRow).where(PassiveHitRow.last_seen < older_than)
                )
                deleted += int(result.rowcount or 0)
            if max_ips > 0:
                count = int(
                    await session.scalar(select(func.count()).select_from(PassiveHitRow))
                    or 0
                )
                excess = count - max_ips
                if excess > 0:
                    oldest = await session.execute(
                        select(PassiveHitRow.id)
                        .order_by(PassiveHitRow.last_seen.asc())
                        .limit(excess)
                    )
                    ids = list(oldest.scalars().all())
                    if ids:
                        result = await session.execute(
                            delete(PassiveHitRow).where(PassiveHitRow.id.in_(ids))
                        )
                        deleted += int(result.rowcount or 0)
            if deleted:
                await session.commit()
            return deleted

    async def list_passive_hits(self, *, limit: int = 100) -> list[PassiveHit]:
        async with self._session_factory() as session:
            result = await session.execute(
                select(PassiveHitRow)
                .order_by(PassiveHitRow.last_seen.desc())
                .limit(limit)
            )
            return [
                PassiveHit(
                    ip=r.ip,
                    matched_name=r.matched_name,
                    first_seen=_ensure_aware(r.first_seen),
                    last_seen=_ensure_aware(r.last_seen),
                )
                for r in result.scalars().all()
            ]


# Alias for clarity in composition root
SqliteDomainRepository = SqlAlchemyDomainRepository
