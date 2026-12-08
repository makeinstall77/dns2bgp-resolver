from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from dns2bgp_resolver.container import AppContainer
from dns2bgp_resolver.infrastructure.network_control import NetworkControlAdapter
from dns2bgp_resolver.interfaces.telegram.auth import allowed
from dns2bgp_resolver.interfaces.telegram.keyboards import (
    control_menu,
    control_steer_menu,
    control_transport_menu,
    control_wan_menu,
)
from dns2bgp_resolver.interfaces.telegram.ui import BotUi

router = Router()

_CTRL_TEXT = (
    "🎛 Сеть\n"
    "Steer: auto(hash) / main / backup\n"
    "Transport: hy2+wg → hy2+socks → xhttp+socks\n"
    "WAN: auto(jhash) / ppp0 / wan1 (синхрон trunk pin)"
)


def _adapter() -> NetworkControlAdapter:
    return NetworkControlAdapter()


def _deny(callback: CallbackQuery, container: AppContainer) -> bool:
    return not allowed(container, callback.from_user.id if callback.from_user else None)


async def show_control(message, ui: BotUi, *, edit: bool = True) -> None:
    if edit:
        await ui.edit(message, _CTRL_TEXT, reply_markup=control_menu())
    else:
        await ui.reply(message, _CTRL_TEXT, reply_markup=control_menu())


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
    result = await _adapter().snapshot()
    body = result.output if result.ok else f"Error: {result.error}"
    text = f"📡 Снимок сети\n{body}"
    if callback.message:
        await ui.edit(callback.message, text, reply_markup=control_menu())
    toast = "Обновлено" if (callback.data or "").endswith(":r") else None
    await callback.answer(toast or ("OK" if result.ok else "Error"), show_alert=not result.ok)


@router.callback_query(F.data == "c:steer")
async def cb_steer_menu(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    if callback.message:
        await ui.edit(
            callback.message,
            "Steer / trunk prefer",
            reply_markup=control_steer_menu(),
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
    body = result.output if result.ok else f"Error: {result.error}"
    if callback.message:
        await ui.edit(
            callback.message,
            f"Steer → {mode}\n{body}",
            reply_markup=control_steer_menu(),
        )
    await callback.answer("OK" if result.ok else "Error", show_alert=not result.ok)


@router.callback_query(F.data == "c:wan")
async def cb_wan_menu(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    if callback.message:
        await ui.edit(
            callback.message,
            "WAN outbound (ppp0 / wan1) + trunk pin sync",
            reply_markup=control_wan_menu(),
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
    body = result.output if result.ok else f"Error: {result.error}"
    if callback.message:
        await ui.edit(
            callback.message,
            f"WAN → {mode}\n{body}",
            reply_markup=control_wan_menu(),
        )
    await callback.answer("OK" if result.ok else "Error", show_alert=not result.ok)


@router.callback_query(F.data == "c:tr")
async def cb_tr_menu(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    if callback.message:
        await ui.edit(
            callback.message,
            "Transport ladder (manual pin; auto = controller)",
            reply_markup=control_transport_menu(),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("c:tr:"))
async def cb_tr_action(
    callback: CallbackQuery, container: AppContainer, ui: BotUi
) -> None:
    if _deny(callback, container):
        await callback.answer("Access denied.", show_alert=True)
        return
    # c:tr:status | c:tr:auto | c:tr:both:hy2-wg | c:tr:main:hy2-socks ...
    parts = (callback.data or "").split(":")
    if len(parts) == 3 and parts[2] in {"status", "auto"}:
        spec = parts[2]
    elif len(parts) == 4:
        spec = f"{parts[2]}:{parts[3]}"
    else:
        await callback.answer("Bad transport callback", show_alert=True)
        return
    result = await _adapter().transport(spec)
    body = result.output if result.ok else f"Error: {result.error}"
    if callback.message:
        await ui.edit(
            callback.message,
            f"Transport → {spec}\n{body}",
            reply_markup=control_transport_menu(),
        )
    await callback.answer("OK" if result.ok else "Error", show_alert=not result.ok)
