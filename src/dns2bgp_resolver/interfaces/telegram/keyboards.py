from __future__ import annotations

from dns2bgp_resolver.infrastructure.network_control.adapter import normalize_transport_mode

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

BTN_HOME = "🏠 Меню"


def home_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_HOME)]],
        resize_keyboard=True,
        is_persistent=True,
    )


def main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📋 Домены", callback_data="m:domains"),
                InlineKeyboardButton(text="🤖 Auto", callback_data="m:auto"),
            ],
            [
                InlineKeyboardButton(text="🛣 Prefixes", callback_data="m:prefixes"),
                InlineKeyboardButton(text="📂 Списки", callback_data="m:lists"),
            ],
            [
                InlineKeyboardButton(text="⚙️ Настройки", callback_data="m:settings"),
                InlineKeyboardButton(text="📊 Статус", callback_data="m:status"),
            ],
            [
                InlineKeyboardButton(text="🎛 Сеть", callback_data="m:control"),
                InlineKeyboardButton(text="🔄 Resolve manual", callback_data="m:resolve"),
            ],
        ]
    )


def control_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Обновить", callback_data="c:snap:r")],
            [
                InlineKeyboardButton(text="Transport", callback_data="c:tr"),
                InlineKeyboardButton(text="WG", callback_data="c:wg"),
            ],
            [
                InlineKeyboardButton(text="Side", callback_data="c:side"),
                InlineKeyboardButton(text="WAN", callback_data="c:wan"),
            ],
            [InlineKeyboardButton(text="◀ Назад", callback_data="m:main")],
        ]
    )


def control_side_menu(*, side: str = "?") -> InlineKeyboardMarkup:
    """Unified trunk path: auto-hash / auto-best / main / backup."""
    s = (side or "?").lower()
    if s.startswith("auto-best") or s.startswith("auto best"):
        cur = "auto-best"
    elif s.startswith("auto"):
        cur = "auto-hash"
    elif s.startswith("main"):
        cur = "main"
    elif s.startswith("backup"):
        cur = "backup"
    else:
        cur = s

    def mark(label: str, key: str) -> str:
        return f"✓ {label}" if cur == key else label

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=mark("auto hash", "auto-hash"),
                    callback_data="c:side:auto-hash",
                ),
                InlineKeyboardButton(
                    text=mark("auto best", "auto-best"),
                    callback_data="c:side:auto-best",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=mark("main", "main"), callback_data="c:side:main"
                ),
                InlineKeyboardButton(
                    text=mark("backup", "backup"), callback_data="c:side:backup"
                ),
            ],
            [
                InlineKeyboardButton(text="📋 status", callback_data="c:side:status"),
                InlineKeyboardButton(text="◀ Сеть", callback_data="m:control"),
            ],
        ]
    )


def control_steer_menu() -> InlineKeyboardMarkup:
    """Legacy alias → Side menu."""
    return control_side_menu()


def control_wan_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="auto (jhash)", callback_data="c:wan:auto"),
                InlineKeyboardButton(text="ppp0", callback_data="c:wan:ppp0"),
                InlineKeyboardButton(text="wan1", callback_data="c:wan:wan1"),
            ],
            [
                InlineKeyboardButton(text="📋 status", callback_data="c:wan:status"),
                InlineKeyboardButton(text="◀ Сеть", callback_data="m:control"),
            ],
        ]
    )


def _tr_btn(side: str, mode: str, current: str) -> InlineKeyboardButton:
    cur = normalize_transport_mode(current)
    mark = "✓ " if cur == mode else ""
    return InlineKeyboardButton(
        text=f"{mark}{mode}", callback_data=f"c:tr:{side}:{mode}"
    )


def _transport_current(main_mode: str, backup_mode: str) -> str:
    m = normalize_transport_mode(main_mode)
    b = normalize_transport_mode(backup_mode)
    if m == b and m in {"hy2", "xhttp"}:
        return m
    if m in {"hy2", "xhttp"} or b in {"hy2", "xhttp"}:
        return f"{m}/{b}"
    return "?"


def control_transport_menu(
    *, main_mode: str = "?", backup_mode: str = "?"
) -> InlineKeyboardMarkup:
    """Global transport: auto (hy2 pref) | hy2 | xhttp."""
    cur = _transport_current(main_mode, backup_mode)

    def mark(label: str, key: str) -> str:
        return f"✓ {label}" if cur == key else label

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=mark("auto (hy2 pref)", "auto"),
                    callback_data="c:tr:auto",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=mark("hy2", "hy2"), callback_data="c:tr:both:hy2"
                ),
                InlineKeyboardButton(
                    text=mark("xhttp", "xhttp"), callback_data="c:tr:both:xhttp"
                ),
            ],
            [
                InlineKeyboardButton(text="📋 status", callback_data="c:tr:status"),
                InlineKeyboardButton(text="◀ Сеть", callback_data="m:control"),
            ],
        ]
    )


def _wg_menu_key(wg: str) -> str:
    """Map snapshot WG label → menu key auto|wg|socks."""
    w = (wg or "?").lower()
    if "auto" in w:
        return "auto"
    if w.startswith("wg") or w in {"on"}:
        return "wg"
    if "socks" in w or w in {"off"}:
        return "socks"
    if "≠" in w:
        # pin≠effective — highlight effective side after ≠
        return "wg" if w.endswith("wg") else "socks"
    return w


def control_wg_menu(*, wg: str = "?") -> InlineKeyboardMarkup:
    cur = _wg_menu_key(wg)

    def mark(label: str, key: str) -> str:
        return f"✓ {label}" if cur == key else label

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=mark("auto (wg pref)", "auto"),
                    callback_data="c:wg:auto",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=mark("wg", "wg"), callback_data="c:wg:wg"
                ),
                InlineKeyboardButton(
                    text=mark("socks", "socks"), callback_data="c:wg:socks"
                ),
            ],
            [
                InlineKeyboardButton(text="📋 status", callback_data="c:wg:status"),
                InlineKeyboardButton(text="◀ Сеть", callback_data="m:control"),
            ],
        ]
    )


def control_socks_menu(*, pin: str = "auto") -> InlineKeyboardMarkup:
    pin_l = pin if pin not in {"", "none", "n/a", "?"} else "auto"

    def mark(name: str) -> str:
        return f"✓ {name}" if pin_l == name else name

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=mark("auto"), callback_data="c:socks:auto"),
                InlineKeyboardButton(text=mark("main"), callback_data="c:socks:main"),
                InlineKeyboardButton(
                    text=mark("backup"), callback_data="c:socks:backup"
                ),
            ],
            [InlineKeyboardButton(text="◀ Сеть", callback_data="m:control")],
        ]
    )


def control_datapath_menu(*, datapath: str = "?") -> InlineKeyboardMarkup:
    def mark(name: str, key: str) -> str:
        return f"✓ {name}" if datapath == key else name

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=mark("WG censor0", "censor0"), callback_data="c:dp:wg"
                ),
                InlineKeyboardButton(
                    text=mark("SOCKS tun0", "tun0"), callback_data="c:dp:socks"
                ),
            ],
            [InlineKeyboardButton(text="◀ Сеть", callback_data="m:control")],
        ]
    )


def cancel_inline(back_callback: str = "m:main") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="◀ Отмена", callback_data=back_callback)]]
    )


def back_inline() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="◀ Назад", callback_data="m:main")]]
    )


def status_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 Обновить", callback_data="m:status:r"),
                InlineKeyboardButton(text="◀ Назад", callback_data="m:main"),
            ]
        ]
    )


def domains_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📋 List", callback_data="d:list:1"),
                InlineKeyboardButton(text="➕ Add", callback_data="d:add"),
                InlineKeyboardButton(text="🗑 Remove", callback_data="d:rm"),
            ],
            [InlineKeyboardButton(text="📥 Export", callback_data="d:export")],
            [InlineKeyboardButton(text="◀ Назад", callback_data="m:main")],
        ]
    )


def auto_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📋 List", callback_data="a:list:1"),
                InlineKeyboardButton(text="🔍 Search", callback_data="a:search"),
                InlineKeyboardButton(text="🏷 Filters", callback_data="a:filters"),
            ],
            [InlineKeyboardButton(text="◀ Назад", callback_data="m:main")],
        ]
    )


def prefixes_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📋 List", callback_data="p:list:1"),
                InlineKeyboardButton(text="➕ Add", callback_data="p:add"),
                InlineKeyboardButton(text="🗑 Remove", callback_data="p:rm"),
            ],
            [InlineKeyboardButton(text="📥 Export", callback_data="p:export")],
            [InlineKeyboardButton(text="◀ Назад", callback_data="m:main")],
        ]
    )


def _page_nav_row(*, prev_data: str, next_data: str, page: int, pages: int) -> list[InlineKeyboardButton]:
    """Always one horizontal row: ◀  N/M  ▶ (noop stubs at edges)."""
    prev = (
        InlineKeyboardButton(text="◀", callback_data=prev_data)
        if page > 1
        else InlineKeyboardButton(text="·", callback_data="noop")
    )
    nxt = (
        InlineKeyboardButton(text="▶", callback_data=next_data)
        if page < pages
        else InlineKeyboardButton(text="·", callback_data="noop")
    )
    mid = InlineKeyboardButton(text=f"{page}/{pages}", callback_data="noop")
    return [prev, mid, nxt]


def prefixes_list_keyboard(
    items: list[tuple[int, str, str | None, str]],
    *,
    page: int,
    pages: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for prefix_id, cidr, name, route_policy in items:
        label = f"{cidr}" if not name else f"{cidr} ({name})"
        if len(label) > 48:
            label = label[:45] + "…"
        route_mark = "🔀" if route_policy == "direct" else "🛡"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{route_mark} {label}",
                    callback_data=f"p:rt:{page}:{prefix_id}",
                ),
                InlineKeyboardButton(
                    text="🗑", callback_data=f"p:rmok:{page}:{cidr}"
                ),
            ]
        )
    if pages > 1:
        rows.append(
            _page_nav_row(
                prev_data=f"p:list:{page - 1}",
                next_data=f"p:list:{page + 1}",
                page=page,
                pages=pages,
            )
        )
    rows.append(
        [
            InlineKeyboardButton(text="➕ Add", callback_data="p:add"),
            InlineKeyboardButton(text="◀ Назад", callback_data="m:prefixes"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def host_list_keyboard(
    *,
    prefix: str,
    items: list[tuple[int, str, int | None]],
    page: int,
    pages: int,
    back_callback: str,
    query_key: str | None = None,
    show_addr_count: bool = True,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for domain_id, name, addr_count in items:
        if show_addr_count and addr_count is not None:
            label = f"🌐 {name} ({addr_count})"
        else:
            label = f"🌐 {name}"
        if len(label) > 64:
            if show_addr_count and addr_count is not None:
                label = f"🌐 {name[:50]}… ({addr_count})"
            else:
                label = f"🌐 {name[:58]}…"
        if query_key is not None:
            cb = f"{prefix}:h:{domain_id}:{page}:{query_key}"
        else:
            cb = f"{prefix}:h:{domain_id}:{page}"
        rows.append([InlineKeyboardButton(text=label, callback_data=cb)])

    if pages > 1:
        if query_key is not None:
            prev_data = f"s:{page - 1}:{query_key}"
            next_data = f"s:{page + 1}:{query_key}"
        else:
            prev_data = f"{prefix}:list:{page - 1}"
            next_data = f"{prefix}:list:{page + 1}"
        rows.append(
            _page_nav_row(
                prev_data=prev_data,
                next_data=next_data,
                page=page,
                pages=pages,
            )
        )
    rows.append([InlineKeyboardButton(text="◀ Назад", callback_data=back_callback)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def manual_host_menu(
    domain_id: int,
    page: int,
    *,
    is_mask: bool = False,
    suppress_ipv6: str = "default",
    route_policy: str = "announce",
) -> InlineKeyboardMarkup:
    actions: list[InlineKeyboardButton] = []
    if not is_mask:
        actions.append(
            InlineKeyboardButton(
                text="🔄 Обновить IP", callback_data=f"d:rs:{domain_id}:{page}"
            )
        )
    actions.append(
        InlineKeyboardButton(
            text="🗑 Удалить", callback_data=f"d:rmid:{domain_id}:{page}"
        )
    )
    if suppress_ipv6 == "on":
        v6_label = "🚫 AAAA выкл"
    elif suppress_ipv6 == "off":
        v6_label = "✅ AAAA вкл"
    else:
        v6_label = "⚙️ AAAA дефолт"
    route_label = "🔀 direct" if route_policy == "direct" else "🛡 announce"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            actions,
            [
                InlineKeyboardButton(
                    text=v6_label, callback_data=f"d:v6:{domain_id}:{page}"
                ),
                InlineKeyboardButton(
                    text=route_label, callback_data=f"d:rt:{domain_id}:{page}"
                ),
            ],
            [InlineKeyboardButton(text="◀ К списку", callback_data=f"d:list:{page}")],
        ]
    )


def auto_host_menu(
    domain_id: int, page: int, *, query_key: str | None = None
) -> InlineKeyboardMarkup:
    if query_key is not None:
        back = f"s:{page}:{query_key}"
    else:
        back = f"a:list:{page}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="◀ К списку", callback_data=back)],
        ]
    )


def confirm_remove_host_menu(domain_id: int, page: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Да", callback_data=f"d:rmok:{domain_id}:{page}"
                ),
                InlineKeyboardButton(
                    text="❌ Отмена", callback_data=f"d:h:{domain_id}:{page}"
                ),
            ]
        ]
    )


def add_route_options_menu(callback_prefix: str) -> InlineKeyboardMarkup:
    """callback_prefix examples: dadd:rt, padd:rt, mi:rt:<token>."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🛡 announce", callback_data=f"{callback_prefix}:announce"
                ),
                InlineKeyboardButton(
                    text="🔀 direct", callback_data=f"{callback_prefix}:direct"
                ),
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data=f"{callback_prefix}:cancel")],
        ]
    )


def add_ipv6_options_menu(callback_prefix: str) -> InlineKeyboardMarkup:
    """callback_prefix examples: dadd:v6, mi:v6:<token>."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⚙️ AAAA дефолт", callback_data=f"{callback_prefix}:default"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="✅ AAAA вкл", callback_data=f"{callback_prefix}:off"
                ),
                InlineKeyboardButton(
                    text="🚫 AAAA выкл", callback_data=f"{callback_prefix}:on"
                ),
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data=f"{callback_prefix}:cancel")],
        ]
    )


def lists_menu(list_buttons: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(list_buttons), 2):
        rows.append(list_buttons[i : i + 2])
    rows.append(
        [
            InlineKeyboardButton(text="➕ Add URL", callback_data="l:addurl"),
            InlineKeyboardButton(text="📤 Upload file", callback_data="l:upload"),
        ]
    )
    rows.append([InlineKeyboardButton(text="🔄 Sync all", callback_data="l:syncall")])
    rows.append([InlineKeyboardButton(text="◀ Назад", callback_data="m:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def list_detail_menu(list_id: int, enabled: bool) -> InlineKeyboardMarkup:
    toggle = "⏸ Disable" if enabled else "▶️ Enable"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=toggle, callback_data=f"l:en:{list_id}"),
                InlineKeyboardButton(text="🔄 Sync", callback_data=f"l:sync:{list_id}"),
            ],
            [
                InlineKeyboardButton(text="🧹 Clear", callback_data=f"l:clr:{list_id}"),
                InlineKeyboardButton(text="🗑 Delete", callback_data=f"l:del:{list_id}"),
            ],
            [
                InlineKeyboardButton(text="⏱ Interval", callback_data=f"l:int:{list_id}"),
                InlineKeyboardButton(text="◀ Lists", callback_data="m:lists"),
            ],
        ]
    )


def confirm_menu(action: str, list_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Да", callback_data=f"l:cf:{action}:{list_id}:yes"),
                InlineKeyboardButton(text="❌ Отмена", callback_data=f"l:view:{list_id}"),
            ]
        ]
    )


def settings_menu(
    *,
    suppress_manual: bool = True,
    suppress_auto: bool = True,
) -> InlineKeyboardMarkup:
    # вкл = отдаём AAAA; выкл = блокируем (suppress)
    manual_label = (
        "🚫 Manual AAAA: выкл" if suppress_manual else "✅ Manual AAAA: вкл"
    )
    auto_label = "🚫 Auto AAAA: выкл" if suppress_auto else "✅ Auto AAAA: вкл"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⏱ Default interval", callback_data="st:interval")],
            [
                InlineKeyboardButton(text=manual_label, callback_data="st:v6:manual"),
                InlineKeyboardButton(text=auto_label, callback_data="st:v6:auto"),
            ],
            [InlineKeyboardButton(text="🏷 Exclude keywords", callback_data="st:filters")],
            [InlineKeyboardButton(text="◀ Назад", callback_data="m:main")],
        ]
    )


def filters_menu(keywords: list[str], *, back_callback: str = "m:auto") -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for kw in keywords[:20]:
        rows.append([InlineKeyboardButton(text=f"🗑 {kw}", callback_data=f"f:rm:{kw}")])
    rows.append(
        [
            InlineKeyboardButton(text="➕ Add", callback_data="f:add"),
            InlineKeyboardButton(text="◀ Назад", callback_data=back_callback),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def search_keyboard(query_key: str, page: int, pages: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if pages > 1:
        rows.append(
            _page_nav_row(
                prev_data=f"s:{page - 1}:{query_key}",
                next_data=f"s:{page + 1}:{query_key}",
                page=page,
                pages=pages,
            )
        )
    rows.append([InlineKeyboardButton(text="◀ Auto", callback_data="m:auto")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
