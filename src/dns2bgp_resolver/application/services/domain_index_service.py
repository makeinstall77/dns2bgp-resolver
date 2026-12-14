from __future__ import annotations

import logging

from dns2bgp_resolver.application.ports.ipv6_policy import Ipv6Policy
from dns2bgp_resolver.application.ports.repository import DomainRepository
from dns2bgp_resolver.domain import RoutePolicy
from dns2bgp_resolver.domain.domain_index import DomainIndex

logger = logging.getLogger(__name__)


class DomainIndexService:
    """Rebuilds / incrementally updates the hot-path DomainIndex from the repository."""

    def __init__(
        self,
        repository: DomainRepository,
        index: DomainIndex,
        ipv6_policy: Ipv6Policy | None = None,
    ) -> None:
        self._repository = repository
        self._index = index
        self._ipv6_policy = ipv6_policy

    @property
    def index(self) -> DomainIndex:
        return self._index

    async def refresh_ipv6_policy(self) -> None:
        """Re-export dnsdist suppress list without rebuilding DomainIndex."""
        if self._ipv6_policy is None:
            return
        names = await self._repository.list_ipv6_suppress_names()
        await self._ipv6_policy.apply(self._index, suppress_names=names)

    async def _apply_ipv6(self) -> None:
        await self.refresh_ipv6_policy()

    async def rebuild(self) -> int:
        rules = await self._repository.list_index_rules()
        size = self._index.rebuild(rules=rules)
        logger.info("domain index rebuilt: %d name(s)", size)
        await self._apply_ipv6()
        return size

    async def upsert_rule(
        self,
        name: str,
        *,
        mode: str = "suffix",
        policy: RoutePolicy = "announce",
    ) -> None:
        """Single-domain index update + refresh IPv6 suppress export."""
        self._index.upsert_rule(name, mode=mode, policy=policy)
        await self._apply_ipv6()

    async def remove_name(self, name: str) -> None:
        """Drop one name from the index + refresh IPv6 suppress export."""
        self._index.remove_name(name)
        await self._apply_ipv6()
