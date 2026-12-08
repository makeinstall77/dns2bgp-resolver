from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)


class NetworkControlError(RuntimeError):
    pass


@dataclass(frozen=True)
class NetworkControlResult:
    ok: bool
    output: str
    error: str | None = None


class NetworkControlAdapter:
    """Shell bridge to nexus /opt/scripts net-control helpers (via sudo -n)."""

    def __init__(
        self,
        *,
        sudo: str = "sudo",
        steer_script: str = "/opt/scripts/net-control-steer.sh",
        wan_script: str = "/opt/scripts/net-control-wan.sh",
        transport_script: str = "/opt/scripts/trunk-transport.sh",
        snapshot_script: str = "/usr/local/sbin/notify-net-snapshot.sh",
        timeout_sec: float = 30.0,
    ) -> None:
        self._sudo = sudo
        self._steer = steer_script
        self._wan = wan_script
        self._transport = transport_script
        self._snapshot = snapshot_script
        self._timeout = timeout_sec

    async def _run(self, *argv: str) -> NetworkControlResult:
        cmd = [self._sudo, "-n", *argv]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_b, stderr_b = await asyncio.wait_for(
                    proc.communicate(), timeout=self._timeout
                )
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return NetworkControlResult(
                    ok=False, output="", error=f"timeout after {self._timeout}s"
                )
        except FileNotFoundError as exc:
            return NetworkControlResult(ok=False, output="", error=str(exc))
        except OSError as exc:
            return NetworkControlResult(ok=False, output="", error=str(exc))

        out = (stdout_b or b"").decode("utf-8", errors="replace").strip()
        err = (stderr_b or b"").decode("utf-8", errors="replace").strip()
        if proc.returncode != 0:
            detail = err or out or f"exit {proc.returncode}"
            logger.warning("net-control failed: %s → %s", cmd, detail)
            return NetworkControlResult(ok=False, output=out, error=detail)
        return NetworkControlResult(ok=True, output=out or "OK")

    async def snapshot(self) -> NetworkControlResult:
        return await self._run(self._snapshot)

    async def steer(self, mode: str) -> NetworkControlResult:
        if mode not in {"status", "auto", "main", "backup"}:
            return NetworkControlResult(ok=False, output="", error=f"bad steer {mode}")
        return await self._run(self._steer, mode)

    async def wan(self, mode: str) -> NetworkControlResult:
        if mode not in {"status", "auto", "ppp0", "wan1"}:
            return NetworkControlResult(ok=False, output="", error=f"bad wan {mode}")
        return await self._run(self._wan, mode)

    async def transport(self, spec: str) -> NetworkControlResult:
        # status|auto|main:MODE|backup:MODE|both:MODE
        allowed_prefixes = ("status", "auto", "main:", "backup:", "both:")
        if spec not in {"status", "auto"} and not any(
            spec.startswith(p) for p in ("main:", "backup:", "both:")
        ):
            return NetworkControlResult(
                ok=False, output="", error=f"bad transport {spec}"
            )
        if spec.startswith(("main:", "backup:", "both:")):
            mode = spec.split(":", 1)[1]
            if mode not in {"hy2-wg", "hy2-socks", "xhttp-socks"}:
                return NetworkControlResult(
                    ok=False, output="", error=f"bad transport mode {mode}"
                )
        _ = allowed_prefixes
        return await self._run(self._transport, spec)
