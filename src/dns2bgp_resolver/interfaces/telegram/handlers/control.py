from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from dns2bgp_resolver.container import AppContainer
from dns2bgp_resolver.infrastructure.network_control import NetworkControlAdapter
from dns2bgp_resolver.infrastructure.network_control.adapter import SnapshotFields
from dns2bgp_resolver.interfaces.telegram.auth import allowed
from dns2bgp_resolver.interfaces.telegram.keyboards import (
    control_datapath_menu,
    control_menu,
    control_socks_menu,
    control_steer_menu,
    control_transport_menu,
    control_wan_menu,
    control_wg_menu,
)
from dns2bgp_resolver.interfaces.telegram.ui import BotUi

router = Router()

_HTML = ParseMode.HTML


def _adapter() -> NetworkControlAdapter:
    return NetworkControlAdapter()


def _deny(callback: CallbackQuery, container: AppContainer) -> bool:
    return not allowed(container, callback.from_user.id if callback.from_user else None)


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


async def _fields() -> SnapshotFields:
    return await _adapter().snapshot_fields()


async def _control_text(fields: SnapshotFields | None = None) -> str:
    fields = fields or await _fields()
    body = fields.raw.strip() if fields.raw.strip() else "⚠️ snapshot unavailable"
    return f"🎛 <b>Сеть</b>\n{body}"


async def show_control(message: Message, ui: BotUi, *, edit: bool = True) -> None:
    text = await _control_text()
    if edit:
        await ui.edit(message, text, reply_markup=control_menu(), parse_mode=_HTML)
    else:
        await ui.reply(message, text, reply_markup=control_menu(), parse_mode=_HTML)


@router.callback_query(F.data == "m:control")
async def cb_control(
    callback: CallbackQuery, container: AppContainer, state: FSMContext, ui: BotUi
) -> None:
    await state.clear()
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    if callback.message:
        await show_control(callback.message, ui, edit=True)
    await callback.answer()


@router.callback_query(F.data.in_({"c:snap", "c:snap:r"}))
async def cb_snap(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    if callback.message:
        await show_control(callback.message, ui, edit=True)
    toast = "Обновлено" if (callback.data or "").endswith(":r") else None
    await callback.answer(toast)


@router.callback_query(F.data == "c:steer")
async def cb_steer_menu(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    fields = await _fields()
    if callback.message:
        await ui.edit(
            callback.message,
            f"Steer / trunk prefer\n{fields.raw}",
            reply_markup=control_steer_menu(),
            parse_mode=_HTML,
        )
    await callback.answer()


@router.callback_query(F.data.startswith("c:steer:"))
async def cb_steer_action(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    mode = (callback.data or "").split(":")[-1]
    result = await _adapter().steer(mode)
    fields = await _fields()
    detail = _esc(result.output if result.ok else f"Error: {result.error}")
    if callback.message:
        await ui.edit(
            callback.message,
            f"Steer → <code>{_esc(mode)}</code>\n{detail}\n\n{fields.raw}",
            reply_markup=control_steer_menu(),
            parse_mode=_HTML,
        )
    await callback.answer("OK" if result.ok else "Error", show_alert=not result.ok)


@router.callback_query(F.data == "c:wan")
async def cb_wan_menu(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    fields = await _fields()
    if callback.message:
        await ui.edit(
            callback.message,
            f"WAN outbound (ppp0 / wan1)\n{fields.raw}",
            reply_markup=control_wan_menu(),
            parse_mode=_HTML,
        )
    await callback.answer()


@router.callback_query(F.data.startswith("c:wan:"))
async def cb_wan_action(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    mode = (callback.data or "").split(":")[-1]
    result = await _adapter().wan(mode)
    fields = await _fields()
    detail = _esc(result.output if result.ok else f"Error: {result.error}")
    if callback.message:
        await ui.edit(
            callback.message,
            f"WAN → <code>{_esc(mode)}</code>\n{detail}\n\n{fields.raw}",
            reply_markup=control_wan_menu(),
            parse_mode=_HTML,
        )
    await callback.answer("OK" if result.ok else "Error", show_alert=not result.ok)


@router.callback_query(F.data == "c:tr")
async def cb_tr_menu(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    fields = await _fields()
    if callback.message:
        await ui.edit(
            callback.message,
            f"Transport hy2 | xhttp (✓ = текущий)\n{fields.raw}",
            reply_markup=control_transport_menu(
                main_mode=fields.main_transport,
                backup_mode=fields.backup_transport,
            ),
            parse_mode=_HTML,
        )
    await callback.answer()


@router.callback_query(F.data.startswith("c:tr:"))
async def cb_tr_action(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) == 3 and parts[2] in {"auto", "status"}:
        spec = parts[2]
    elif len(parts) == 4:
        spec = f"{parts[2]}:{parts[3]}"
    else:
        await callback.answer("Bad transport callback", show_alert=True)
        return
    result = await _adapter().transport(spec)
    fields = await _fields()
    detail = _esc(result.output if result.ok else f"Error: {result.error}")
    if callback.message:
        await ui.edit(
            callback.message,
            f"Transport → <code>{_esc(spec)}</code>\n{detail}\n\n{fields.raw}",
            reply_markup=control_transport_menu(
                main_mode=fields.main_transport,
                backup_mode=fields.backup_transport,
            ),
            parse_mode=_HTML,
        )
    await callback.answer("OK" if result.ok else "Error", show_alert=not result.ok)


@router.callback_query(F.data == "c:wg")
async def cb_wg_menu(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    fields = await _fields()
    if callback.message:
        await ui.edit(
            callback.message,
            f"WireGuard datapath (on ↔ off)\n{fields.raw}",
            reply_markup=control_wg_menu(wg=fields.wg),
            parse_mode=_HTML,
        )
    await callback.answer()


@router.callback_query(F.data.startswith("c:wg:"))
async def cb_wg_action(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    mode = (callback.data or "").split(":")[-1]
    if mode not in {"on", "off", "status"}:
        await callback.answer("Bad WG callback", show_alert=True)
        return
    if mode in {"on", "off"}:
        await callback.answer("Переключаю WG…")
    result = await _adapter().wg(mode)
    try:
        fields = await _fields()
        detail = _esc(result.output if result.ok else f"Error: {result.error}")
        if callback.message:
            await ui.edit(
                callback.message,
                f"WG → <code>{_esc(mode)}</code>\n{detail}\n\n{fields.raw}",
                reply_markup=control_wg_menu(wg=fields.wg),
                parse_mode=_HTML,
            )
    except Exception:  # noqa: BLE001
        pass
    if mode == "status":
        await callback.answer("OK" if result.ok else "Error", show_alert=not result.ok)


@router.callback_query(F.data == "c:socks")
async def cb_socks_menu(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    fields = await _fields()
    if callback.message:
        await ui.edit(
            callback.message,
            f"SOCKS pin (exit сейчас: <code>{_esc(fields.socks_active)}</code>)\n{fields.raw}",
            reply_markup=control_socks_menu(pin=fields.socks_pin),
            parse_mode=_HTML,
        )
    await callback.answer()


@router.callback_query(F.data.startswith("c:socks:"))
async def cb_socks_action(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    mode = (callback.data or "").split(":")[-1]
    result = await _adapter().socks(mode)
    fields = await _fields()
    detail = _esc(result.output if result.ok else f"Error: {result.error}")
    if callback.message:
        await ui.edit(
            callback.message,
            f"SOCKS → <code>{_esc(mode)}</code>\n{detail}\n\n{fields.raw}",
            reply_markup=control_socks_menu(pin=fields.socks_pin),
            parse_mode=_HTML,
        )
    await callback.answer("OK" if result.ok else "Error", show_alert=not result.ok)


@router.callback_query(F.data == "c:dp")
async def cb_dp_menu(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    fields = await _fields()
    if callback.message:
        await ui.edit(
            callback.message,
            "Datapath censored: WG <code>censor0</code> ↔ SOCKS <code>tun0</code>\n"
            f"{fields.raw}",
            reply_markup=control_datapath_menu(datapath=fields.datapath),
            parse_mode=_HTML,
        )
    await callback.answer()


@router.callback_query(F.data.startswith("c:dp:"))
async def cb_dp_action(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    mode = (callback.data or "").split(":")[-1]
    await callback.answer("Переключаю datapath…")
    result = await _adapter().datapath(mode)
    # cutover/rollback may restart dns2bgp; best-effort refresh
    try:
        fields = await _fields()
        detail = _esc(result.output if result.ok else f"Error: {result.error}")
        if callback.message:
            await ui.edit(
                callback.message,
                f"Datapath → <code>{_esc(mode)}</code>\n{detail}\n\n{fields.raw}",
                reply_markup=control_datapath_menu(datapath=fields.datapath),
                parse_mode=_HTML,
            )
    except Exception:  # noqa: BLE001
        pass
