from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)


class NetworkControlError(RuntimeError):
    pass


@dataclass(frozen=True)
class NetworkControlResult:
    ok: bool
    output: str
    error: str | None = None


_TRANSPORT_MODES = frozenset({"hy2", "xhttp"})
_TRANSPORT_LEGACY = {
    "hy2-wg": "hy2",
    "hy2-socks": "hy2",
    "xhttp-socks": "xhttp",
}


def normalize_transport_mode(mode: str) -> str:
    """Map snapshot/callback modes to hy2 | xhttp (pass-through if already canonical)."""
    return _TRANSPORT_LEGACY.get(mode, mode)


@dataclass(frozen=True)
class SnapshotFields:
    raw: str
    main_transport: str = "?"
    backup_transport: str = "?"
    wg: str = "?"
    side: str = "?"
    socks_active: str = "?"
    socks_pin: str = "none"
    datapath: str = "?"


class NetworkControlAdapter:
    """Shell bridge to nexus /opt/scripts net-control helpers (via sudo -n)."""

    def __init__(
        self,
        *,
        sudo: str = "sudo",
        steer_script: str = "/opt/scripts/net-control-steer.sh",
        wan_script: str = "/opt/scripts/net-control-wan.sh",
        transport_script: str = "/opt/scripts/trunk-transport.sh",
        socks_script: str = "/opt/scripts/net-control-socks.sh",
        side_script: str = "/opt/scripts/net-control-side.sh",
        wg_script: str = "/opt/scripts/net-control-wg.sh",
        datapath_script: str = "/opt/scripts/net-control-datapath.sh",
        snapshot_script: str = "/usr/local/sbin/notify-net-snapshot.sh",
        timeout_sec: float = 30.0,
        datapath_timeout_sec: float = 120.0,
    ) -> None:
        self._sudo = sudo
        self._steer = steer_script
        self._wan = wan_script
        self._transport = transport_script
        self._socks = socks_script
        self._side = side_script
        self._wg = wg_script
        self._datapath = datapath_script
        self._snapshot = snapshot_script
        self._timeout = timeout_sec
        self._datapath_timeout = datapath_timeout_sec

    async def _run(
        self, *argv: str, timeout: float | None = None
    ) -> NetworkControlResult:
        cmd = [self._sudo, "-n", *argv]
        limit = self._timeout if timeout is None else timeout
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_b, stderr_b = await asyncio.wait_for(
                    proc.communicate(), timeout=limit
                )
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return NetworkControlResult(
                    ok=False, output="", error=f"timeout after {limit}s"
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

    async def snapshot_fields(self) -> SnapshotFields:
        result = await self.snapshot()
        raw = result.output if result.ok else ""
        fields = SnapshotFields(raw=raw or (result.error or ""))
        if not result.ok or not raw:
            return fields

        plain = re.sub(r"</?(?:code|b)>", "", raw)
        main_t = backup_t = "?"
        m = re.search(
            r"Transport:\s*main=(\S+)\s+backup=(\S+)", plain, re.IGNORECASE
        )
        if m:
            main_t, backup_t = m.group(1), m.group(2)

        wg = "?"
        m = re.search(r"WG:\s*(.+)", plain, re.IGNORECASE)
        if m:
            wg = m.group(1).strip().lower()

        side = "?"
        m = re.search(r"(?:Path|Side):\s*(.+)", plain, re.IGNORECASE)
        if m:
            side = m.group(1).strip().lower()

        socks_active, socks_pin = "?", "none"
        m = re.search(r"socks\s+(\S+)", side, re.IGNORECASE)
        if m:
            socks_active = m.group(1)
            socks_pin = m.group(1)
        else:
            m = re.search(
                r"SOCKS(?:\s+pin|\s+exit)?:\s*([^/\s]+)/(\S+)", plain, re.IGNORECASE
            )
            if m:
                socks_active, socks_pin = m.group(1), m.group(2)

        datapath = "?"
        # WG line may be "auto→wg · censor0"
        m = re.search(r"·\s*(\S+)\s*$", wg)
        if m and m.group(1) in {"censor0", "tun0", "hy2-tun", "light"}:
            datapath = m.group(1)
        else:
            m = re.search(r"Datapath:\s*(\S+)", plain, re.IGNORECASE)
            if m:
                datapath = m.group(1)

        # Transport may be "auto→hy2" or "main=hy2 backup=hy2"
        m = re.search(r"Transport:\s*(.+)", plain, re.IGNORECASE)
        if m:
            tline = m.group(1).strip()
            m2 = re.search(r"main=(\S+)\s+backup=(\S+)", tline, re.IGNORECASE)
            if m2:
                main_t, backup_t = m2.group(1), m2.group(2)
            else:
                # auto→hy2, auto — hy2, hy2/hy2, or hy2
                act = re.split(r"[→—]", tline)[-1].strip()
                if "/" in act:
                    main_t, backup_t = act.split("/", 1)
                elif act in {"hy2", "xhttp"}:
                    main_t = backup_t = act

        return SnapshotFields(
            raw=raw,
            main_transport=main_t,
            backup_transport=backup_t,
            wg=wg,
            side=side,
            socks_active=socks_active,
            socks_pin=socks_pin,
            datapath=datapath,
        )

    async def side(self, mode: str) -> NetworkControlResult:
        if mode not in {"status", "auto", "auto-hash", "auto-best", "main", "backup"}:
            return NetworkControlResult(ok=False, output="", error=f"bad side {mode}")
        result = await self._run(self._side, mode)
        if result.ok:
            return result
        err = (result.error or "").lower()
        missing = "no such file" in err or "not found" in err
        if not missing:
            return result
        # Fallback: apply steer then socks separately
        a = await self.steer(mode)
        socks_mode = "auto" if mode in {"auto-hash", "auto-best"} else mode
        b = await self.socks(socks_mode)
        ok = a.ok and b.ok
        out = "\n".join(x for x in (a.output, b.output) if x)
        err_o = None if ok else (a.error or b.error)
        return NetworkControlResult(ok=ok, output=out or "OK", error=err_o)

    async def steer(self, mode: str) -> NetworkControlResult:
        if mode not in {"status", "auto", "auto-hash", "auto-best", "main", "backup"}:
            return NetworkControlResult(ok=False, output="", error=f"bad steer {mode}")
        return await self._run(self._steer, mode)

    async def wan(self, mode: str) -> NetworkControlResult:
        if mode not in {"status", "auto", "ppp0", "wan1"}:
            return NetworkControlResult(ok=False, output="", error=f"bad wan {mode}")
        return await self._run(self._wan, mode)

    def _canonical_transport_spec(self, spec: str) -> str | None:
        if spec in {"status", "auto"}:
            return spec
        if not any(spec.startswith(p) for p in ("main:", "backup:", "both:")):
            return None
        side, mode = spec.split(":", 1)
        mode = normalize_transport_mode(mode)
        if mode not in _TRANSPORT_MODES:
            return None
        return f"{side}:{mode}"

    async def transport(self, spec: str) -> NetworkControlResult:
        canonical = self._canonical_transport_spec(spec)
        if canonical is None:
            return NetworkControlResult(
                ok=False, output="", error=f"bad transport {spec}"
            )
        return await self._run(self._transport, canonical)

    async def wg(self, mode: str) -> NetworkControlResult:
        # Canonical: auto|wg|socks; legacy on/off kept.
        aliases = {"on": "wg", "off": "socks"}
        mode = aliases.get(mode, mode)
        if mode not in {"status", "auto", "wg", "socks"}:
            return NetworkControlResult(ok=False, output="", error=f"bad wg {mode}")
        result = await self._run(self._wg, mode, timeout=self._datapath_timeout)
        if result.ok:
            return result
        err = (result.error or "").lower()
        missing = "no such file" in err or "not found" in err
        if not missing:
            return result
        dp_map = {"wg": "wg", "socks": "socks", "status": "status", "auto": "status"}
        return await self.datapath(dp_map[mode])

    async def socks(self, mode: str) -> NetworkControlResult:
        if mode not in {"status", "auto", "main", "backup"}:
            return NetworkControlResult(ok=False, output="", error=f"bad socks {mode}")
        return await self._run(self._socks, mode)

    async def datapath(self, mode: str) -> NetworkControlResult:
        if mode not in {"status", "wg", "socks", "censor0", "tun0"}:
            return NetworkControlResult(
                ok=False, output="", error=f"bad datapath {mode}"
            )
        return await self._run(self._datapath, mode, timeout=self._datapath_timeout)
