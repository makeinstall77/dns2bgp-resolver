from __future__ import annotations

import pytest

from dns2bgp_resolver.infrastructure.network_control.adapter import (
    NetworkControlAdapter,
    NetworkControlResult,
    normalize_transport_mode,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("hy2-wg", "hy2"),
        ("hy2-socks", "hy2"),
        ("xhttp-socks", "xhttp"),
        ("hy2", "hy2"),
        ("xhttp", "xhttp"),
    ],
)
def test_normalize_transport_mode(raw: str, expected: str) -> None:
    assert normalize_transport_mode(raw) == expected


def test_canonical_transport_spec_legacy_and_auto() -> None:
    ad = NetworkControlAdapter()
    assert ad._canonical_transport_spec("auto") == "auto"
    assert ad._canonical_transport_spec("status") == "status"
    assert ad._canonical_transport_spec("main:hy2-wg") == "main:hy2"
    assert ad._canonical_transport_spec("backup:xhttp-socks") == "backup:xhttp"
    assert ad._canonical_transport_spec("both:hy2") == "both:hy2"
    assert ad._canonical_transport_spec("main:evasive") is None


@pytest.mark.asyncio
async def test_snapshot_fields_parses_transport_wg_datapath(monkeypatch) -> None:
    ad = NetworkControlAdapter()
    raw = (
        "Transport: main=hy2 backup=hy2\n"
        "WG: wg (auto) · Datapath: censor0\n"
        "Side: main · SOCKS exit: main/none\n"
    )

    async def fake_snapshot() -> NetworkControlResult:
        return NetworkControlResult(ok=True, output=raw)

    monkeypatch.setattr(ad, "snapshot", fake_snapshot)
    fields = await ad.snapshot_fields()
    assert fields.main_transport == "hy2"
    assert fields.backup_transport == "hy2"
    assert fields.wg == "wg (auto)"
    assert fields.side == "main"
    assert fields.datapath == "censor0"
    assert fields.socks_active == "main"
    assert fields.socks_pin == "none"