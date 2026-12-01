import asyncio
import json
import logging
import os
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from aiogram import F
from aiogram.enums import ChatType
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    ChatPermissions,
)
from aiogram.utils.text_decorations import html_decoration
from sqlalchemy import select, func

from database import Chat, User, ChatAdminGrant


KRASNOYARSK = ZoneInfo("Asia/Krasnoyarsk")
COUNTRIES = {"RU": "🇷🇺 Россия", "BY": "🇧🇾 Беларусь"}
DATA_DIR = Path(os.getenv("APP_DATA_DIR", "/app/data"))
CACHE_FILE = DATA_DIR / "holidays.json"

# Nager.Date Community API returns English names. These labels keep the
# messages and group title readable in Russian; unknown names remain visible.
HOLIDAY_NAMES = {
    "new year's day": ("Новый год", "🎄"),
    "orthodox christmas day": ("Рождество Христово", "✨"),
    "christmas day": ("Рождество Христово", "✨"),
    "defender of the fatherland day": ("День защитника Отечества", "🛡"),
    "international women's day": ("Международный женский день", "🌷"),
    "labour day": ("Праздник Весны и Труда", "🌸"),
    "labor day": ("Праздник Весны и Труда", "🌸"),
    "spring and labour day": ("Праздник Весны и Труда", "🌸"),
    "spring and labor day": ("Праздник Весны и Труда", "🌸"),
    "new year holiday": ("Новогодние каникулы", "🎄"),
    "new year holidays": ("Новогодние каникулы", "🎄"),
    "victory day": ("День Победы", "🎗"),
    "russia day": ("День России", "🇷🇺"),
    "unity day": ("День народного единства", "🤝"),
    "day of national unity": ("День народного единства", "🤝"),
    "day of the republic": ("День Республики", "🇧🇾"),
    "independence day": ("День Независимости", "🇧🇾"),
    "independence day of the republic of belarus": ("День Независимости Беларуси", "🇧🇾"),
    "independence day of belarus": ("День Независимости Беларуси", "🇧🇾"),
    "catholic christmas day": ("Католическое Рождество", "🎄"),
    "constitution day": ("День Конституции", "📜"),
    "october revolution day": ("День Октябрьской революции", "🚩"),
    "radunitsa": ("Радуница", "🕯"),
    "mothers' day": ("День матери", "💐"),
    "women's day": ("Женский день", "🌷"),
    "christmas eve": ("Рождественский сочельник", "🕯"),
    "good friday": ("Страстная пятница", "✝️"),
    "easter sunday": ("Пасха", "🐣"),
}
DEFAULT_EMOJI = "🎉"

MEMBER_RIGHTS = [
    ("can_send_messages", "Сообщения"),
    ("can_send_audios", "Аудио"),
    ("can_send_documents", "Документы"),
    ("can_send_photos", "Фото"),
    ("can_send_videos", "Видео"),
    ("can_send_video_notes", "Видеосообщения"),
    ("can_send_voice_notes", "Голосовые"),
    ("can_send_polls", "Опросы"),
    ("can_send_other_messages", "Стикеры и GIF"),
    ("can_add_web_page_previews", "Предпросмотр ссылок"),
    ("can_invite_users", "Приглашение участников"),
    ("can_pin_messages", "Закрепление сообщений"),
    ("can_change_info", "Изменение информации"),
    ("can_manage_topics", "Управление темами"),
]

ADMIN_RIGHTS = [
    ("can_manage_chat", "Управление чатом"),
    ("can_delete_messages", "Удаление сообщений"),
    ("can_manage_video_chats", "Видеочаты"),
    ("can_restrict_members", "Блокировка участников"),
    ("can_promote_members", "Назначение администраторов"),
    ("can_change_info", "Изменение информации"),
    ("can_invite_users", "Приглашение участников"),
    ("can_pin_messages", "Закрепление сообщений"),
    ("can_manage_topics", "Управление темами"),
]


def _data_dir():
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return DATA_DIR
    except OSError:
        fallback = Path(__file__).resolve().parent / "app" / "data"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _read_cache():
    path = _data_dir() / "holidays.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cache(cache):
    path = _data_dir() / "holidays.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _fetch_country_year(country_code, year):
    url = f"https://nagerholidays.com/api/v4/Holidays/{country_code}/{year}"
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "AizensAgent/1.0"})
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, list):
        raise ValueError(f"Unexpected Nager.Date response for {country_code}/{year}")
    return payload


async def load_calendar(cache, year):
    key = str(year)
    if key in cache and isinstance(cache[key], list):
        return cache[key]
    holidays = []
    errors = []
    for country_code in COUNTRIES:
        try:
            rows = await asyncio.to_thread(_fetch_country_year, country_code, year)
            for row in rows:
                types = row.get("holidayTypes") or []
                if row.get("nationalHoliday") is False:
                    continue
                if types and "Public" not in types:
                    continue
                holidays.append({
                    "date": row.get("date"),
                    "name": row.get("name") or "Праздник",
                    "countryCode": country_code,
                    "emoji": HOLIDAY_NAMES.get((row.get("name") or "").strip().lower(), (None, DEFAULT_EMOJI))[1],
                })
        except Exception as exc:
            errors.append(f"{country_code}: {exc}")
            logging.exception("Не удалось загрузить календарь Nager.Date для %s/%s", country_code, year)
    if errors and not holidays and key not in cache:
        # Keep a short-lived empty result in memory; the next process start retries.
        cache[key] = []
    elif holidays:
        cache[key] = holidays
        try:
            _write_cache(cache)
        except OSError:
            logging.exception("Не удалось сохранить календарь праздников")
    return cache.get(key, holidays)


def holiday_label(item):
    raw_name = item.get("name") or "Праздник"
    translated, emoji = HOLIDAY_NAMES.get(raw_name.strip().lower(), (raw_name, DEFAULT_EMOJI))
    flag = "🇷🇺" if item.get("countryCode") == "RU" else "🇧🇾"
    return f"{flag} {translated}", emoji


def holidays_for_date(cache, day):
    return [item for item in cache.get(str(day.year), []) if item.get("date") == day.isoformat()]


def holiday_message(day, holidays):
    date_label = day.strftime("%d.%m.%Y")
    if not holidays:
        return f"📅 Сегодня, {date_label}, в календаре государственных праздников России и Беларуси праздничных дат нет."
    lines = [f"🎉 <b>Праздники на {date_label}</b>"]
    seen = set()
    for item in holidays:
        label, emoji = holiday_label(item)
        key = (item.get("countryCode"), label)
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"{emoji} {html_decoration.quote(label)}")
    return "\n".join(lines)


def holiday_suffix(holidays):
    symbols = []
    for item in holidays:
        _, emoji = holiday_label(item)
        if emoji not in symbols:
            symbols.append(emoji)
    return " ".join(symbols)


async def update_group_titles(bot, Session, day, holidays):
    suffix = holiday_suffix(holidays)
    async with Session() as session:
        chats = (await session.scalars(select(Chat).where(Chat.active.is_(True)))).all()
        for chat in chats:
            base = chat.base_title or chat.title or ""
            if suffix:
                new_title = f"{base[:max(1, 128 - len(suffix) - 3)]} | {suffix}"
            else:
                new_title = base[:128]
            if not new_title or new_title == chat.title:
                chat.base_title = base
                chat.holiday_suffix = suffix or None
                continue
            try:
                await bot.set_chat_title(chat.telegram_chat_id, new_title)
                chat.title = new_title
                chat.base_title = base
                chat.holiday_suffix = suffix or None
            except Exception:
                logging.exception("Не удалось обновить название группы %s", chat.telegram_chat_id)
        await session.commit()


async def send_daily_holiday_message(bot, Session, day, holidays):
    body = holiday_message(day, holidays)
    async with Session() as session:
        chat_ids = list((await session.scalars(
            select(Chat.telegram_chat_id).where(Chat.active.is_(True))
        )).all())
    for chat_id in chat_ids:
        try:
            await bot.send_message(chat_id, body, parse_mode="HTML")
        except Exception:
            logging.exception("Не удалось отправить праздничное сообщение в чат %s", chat_id)


async def holiday_scheduler(bot, Session):
    cache = _read_cache()
    state = cache.setdefault("_scheduler", {})
    while True:
        now = datetime.now(KRASNOYARSK)
        today_key = now.date().isoformat()
        try:
            await load_calendar(cache, now.year)
            holidays = holidays_for_date(cache, now.date())
            if state.get("title_date") != today_key:
                await update_group_titles(bot, Session, now.date(), holidays)
                state["title_date"] = today_key
                _write_cache(cache)
            if now.hour >= 13 and state.get("broadcast_date") != today_key:
                await send_daily_holiday_message(bot, Session, now.date(), holidays)
                state["broadcast_date"] = today_key
                _write_cache(cache)
        except Exception:
            logging.exception("Ошибка фоновой системы праздников")
        await asyncio.sleep(20)


async def resolve_group_target(message, session, raw, get_user):
    replied = message.reply_to_message.from_user if message.reply_to_message else None
    if replied and not replied.is_bot:
        user = await get_user(session, replied.id)
        if user is None:
            user = User(
                telegram_id=replied.id,
                username=replied.username,
                first_name=replied.first_name or "",
                last_name=replied.last_name,
                rank=0,
            )
            session.add(user)
            await session.flush()
        return user
    token = raw.strip().split()[0] if raw.strip() else ""
    if token.startswith("@"):
        return await session.scalar(
            select(User).where(func.lower(User.username) == token[1:].lower())
        )
    if token.isdigit():
        return await session.get(User, int(token))
    return None


async def actor_rank(Session, get_user, telegram_id):
    async with Session() as session:
        actor = await get_user(session, telegram_id)
        return actor.rank if actor else 0


def member_permissions_markup(chat_id, target_id, rights):
    rows = []
    for index, (field, label) in enumerate(MEMBER_RIGHTS):
        allowed = bool(rights.get(field, True))
        rows.append([InlineKeyboardButton(
            text=f"{'✅' if allowed else '❌'} {label}",
            callback_data=f"gkp:{chat_id}:{target_id}:{index}",
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def read_member_permissions(bot, chat_id, target_id):
    member = await bot.get_chat_member(chat_id, target_id)
    if member.status == "restricted":
        return {field: bool(getattr(member, field, False)) for field, _ in MEMBER_RIGHTS}, member
    chat = await bot.get_chat(chat_id)
    defaults = getattr(chat, "permissions", None)
    rights = {
        field: (getattr(defaults, field, None) is not False) if defaults is not None else True
        for field, _ in MEMBER_RIGHTS
    }
    return rights, member


def admin_permissions_markup(chat_id, target_id, rights):
    rows = []
    for index, (field, label) in enumerate(ADMIN_RIGHTS):
        allowed = bool(rights.get(field, False))
        rows.append([InlineKeyboardButton(
            text=f"{'✅' if allowed else '❌'} {label}",
            callback_data=f"tga:{chat_id}:{target_id}:{index}",
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def read_admin_permissions(member):
    return {field: bool(getattr(member, field, False)) for field, _ in ADMIN_RIGHTS}


def admin_permission_kwargs(rights):
    return {field: bool(rights.get(field, False)) for field, _ in ADMIN_RIGHTS}


def user_caption(user):
    name = " ".join(part for part in (user.first_name, user.last_name) if part).strip() or "Без имени"
    return f"{html_decoration.quote(name)} · ID <code>{user.id}</code>"


async def register_group_features(dp, bot, Session, get_user):
    @dp.message(F.text.regexp(r"(?i)^праздник\s*$"))
    async def holiday_command(message: Message):
        cache = _read_cache()
        today = datetime.now(KRASNOYARSK).date()
        holidays = await load_calendar(cache, today.year)
        await message.reply(holiday_message(today, holidays_for_date(cache, today)), parse_mode="HTML")

    @dp.message(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}) & F.text.regexp(r"(?i)^гк(?:\s|$)"))
    async def group_control_command(message: Message):
        if not message.from_user or message.from_user.is_bot:
            return
        rank = await actor_rank(Session, get_user, message.from_user.id)
        if rank < 4:
            await message.reply("⛔ Управление ограничениями участников доступно с 4 ранга.")
            return
        raw = (message.text or "").split(maxsplit=1)[1] if len((message.text or "").split(maxsplit=1)) > 1 else ""
        async with Session() as session:
            target = await resolve_group_target(message, session, raw, get_user)
            if not target:
                await message.reply("Не удалось найти участника. Используй кастомный ID, @username или ответ на его сообщение.")
                return
            if rank <= target.rank:
                await message.reply("Нельзя менять ограничения участника с равным или более высоким рангом.")
                return
            try:
                rights, member = await read_member_permissions(bot, message.chat.id, target.telegram_id)
            except Exception:
                await message.reply("Не удалось получить участника группы. Проверь, что он состоит в этой группе и бот имеет права администратора.")
                return
            if member.status in ("left", "kicked"):
                await message.reply("Этот пользователь сейчас не состоит в группе.")
                return
            if member.status in ("creator", "administrator"):
                await message.reply("Нельзя менять ограничения владельца или администратора. Сначала сними с него админку.")
                return
            caption = f"⚙️ <b>Управление участником</b>\n{user_caption(target)}\n\nНажимай на разрешения, чтобы переключать их."
            await session.commit()
        await message.reply(caption, parse_mode="HTML", reply_markup=member_permissions_markup(message.chat.id, target.telegram_id, rights))

    @dp.callback_query(F.data.startswith("gkp:"))
    async def group_permission_toggle(query: CallbackQuery):
        try:
            _, raw_chat, raw_user, raw_index = query.data.split(":")
            chat_id, target_id, index = int(raw_chat), int(raw_user), int(raw_index)
            field, _ = MEMBER_RIGHTS[index]
        except (ValueError, IndexError, AttributeError):
            await query.answer("Некорректная кнопка.", show_alert=True)
            return
        if not query.message or query.message.chat.id != chat_id:
            await query.answer("Эта панель относится к другой группе.", show_alert=True)
            return
        rank = await actor_rank(Session, get_user, query.from_user.id)
        if rank < 4:
            await query.answer("Недостаточно прав.", show_alert=True)
            return
        async with Session() as session:
            target = await session.scalar(select(User).where(User.telegram_id == target_id))
            if not target:
                await query.answer("Пользователь не найден.", show_alert=True)
                return
            if rank <= target.rank:
                await query.answer("Нельзя управлять участником с равным или более высоким рангом.", show_alert=True)
                return
            try:
                rights, member = await read_member_permissions(bot, chat_id, target_id)
                if member.status in ("left", "kicked"):
                    await query.answer("Пользователь больше не состоит в группе.", show_alert=True)
                    return
                if member.status in ("creator", "administrator"):
                    await query.answer("Нельзя ограничивать администратора.", show_alert=True)
                    return
                rights[field] = not rights[field]
                await bot.restrict_chat_member(chat_id, target_id, permissions=ChatPermissions(**rights))
                refreshed, _ = await read_member_permissions(bot, chat_id, target_id)
            except Exception:
                logging.exception("Не удалось изменить права участника %s в %s", target_id, chat_id)
                await query.answer("Telegram не применил изменение. Проверь права бота.", show_alert=True)
                return
            caption = f"⚙️ <b>Управление участником</b>\n{user_caption(target)}\n\nНажимай на разрешения, чтобы переключать их."
        await query.message.edit_text(caption, parse_mode="HTML", reply_markup=member_permissions_markup(chat_id, target_id, refreshed))
        await query.answer("Разрешение обновлено.")

    async def parse_admin_command(message, command):
        header = (message.text or "").splitlines()[0].strip()
        rest = header[len(command):].strip()
        target_token = ""
        tag = "админ"
        if message.reply_to_message and message.reply_to_message.from_user:
            tokens = rest.split()
            if tokens and (tokens[0].startswith("@") or tokens[0].isdigit()):
                target_token = tokens[0]
                tag = " ".join(tokens[1:]).strip() or "админ"
            else:
                tag = rest or "админ"
        else:
            tokens = rest.split()
            if tokens:
                target_token = tokens[0]
                tag = " ".join(tokens[1:]).strip() or "админ"
        async with Session() as session:
            target = await resolve_group_target(message, session, target_token, get_user)
            if target:
                await session.commit()
            return target, tag

    @dp.message(F.chat.type == ChatType.SUPERGROUP, F.text.regexp(r"(?i)^\+тг\s+админ(?:\s|$)"))
    async def grant_telegram_admin(message: Message):
        if not message.from_user or message.from_user.is_bot:
            return
        rank = await actor_rank(Session, get_user, message.from_user.id)
        if rank < 5:
            await message.reply("⛔ Выдавать административные права Telegram может только владелец (5 ранг).")
            return
        target, tag = await parse_admin_command(message, "+тг админ")
        if not target:
            await message.reply("Укажи кастомный ID, @username или ответь на сообщение участника. Пример: +тг админ 104 модератор")
            return
        if len(tag) > 16:
            await message.reply("Тэг администратора должен быть не длиннее 16 символов.")
            return
        try:
            member = await bot.get_chat_member(message.chat.id, target.telegram_id)
        except Exception:
            await message.reply("Не удалось найти участника в этой группе.")
            return
        if member.status in ("left", "kicked"):
            await message.reply("Этот пользователь сейчас не состоит в группе.")
            return
        if member.status == "creator" or target.rank >= 5:
            await message.reply("Нельзя назначить администратором владельца группы или владельца Айзена.")
            return
        async with Session() as session:
            grant = await session.scalar(select(ChatAdminGrant).where(
                ChatAdminGrant.chat_id == message.chat.id,
                ChatAdminGrant.telegram_user_id == target.telegram_id,
            ))
            if grant is None:
                session.add(ChatAdminGrant(chat_id=message.chat.id, telegram_user_id=target.telegram_id, custom_title=tag))
            else:
                grant.custom_title = tag
            await session.commit()
        if member.status == "administrator":
            try:
                await bot.set_chat_administrator_custom_title(message.chat.id, target.telegram_id, tag)
            except Exception:
                logging.exception("Не удалось обновить тэг администратора %s", target.telegram_id)
                await message.reply("Права уже есть, но Telegram не разрешил изменить тэг. Проверь права бота.")
                return
        rights = read_admin_permissions(member) if member.status == "administrator" else {field: False for field, _ in ADMIN_RIGHTS}
        caption = (
            f"🛡 <b>Административные права Telegram</b>\n{user_caption(target)}\n"
            f"Тэг: <b>{html_decoration.quote(tag)}</b>\n\n"
            "Выбери разрешения. При включении первого права Telegram назначит пользователя администратором."
        )
        await message.reply(caption, parse_mode="HTML", reply_markup=admin_permissions_markup(message.chat.id, target.telegram_id, rights))

    @dp.message(F.chat.type == ChatType.SUPERGROUP, F.text.regexp(r"(?i)^-тг\s+админ(?:\s|$)"))
    async def revoke_telegram_admin(message: Message):
        if not message.from_user or message.from_user.is_bot:
            return
        rank = await actor_rank(Session, get_user, message.from_user.id)
        if rank < 5:
            await message.reply("⛔ Снимать административные права Telegram может только владелец (5 ранг).")
            return
        target, _ = await parse_admin_command(message, "-тг админ")
        if not target:
            await message.reply("Укажи кастомный ID, @username или ответь на сообщение участника.")
            return
        if target.rank >= 5:
            await message.reply("Нельзя снимать административные права владельца Айзена.")
            return
        try:
            await bot.promote_chat_member(
                chat_id=message.chat.id,
                user_id=target.telegram_id,
                **{field: False for field, _ in ADMIN_RIGHTS},
            )
        except Exception:
            logging.exception("Не удалось снять админку Telegram с %s", target.telegram_id)
            await message.reply("Не удалось снять права. Проверь, что бот имеет право назначать администраторов.")
            return
        async with Session() as session:
            grant = await session.scalar(select(ChatAdminGrant).where(
                ChatAdminGrant.chat_id == message.chat.id,
                ChatAdminGrant.telegram_user_id == target.telegram_id,
            ))
            if grant:
                await session.delete(grant)
            await session.commit()
        await message.reply(f"✅ Административные права Telegram сняты с {user_caption(target)}.", parse_mode="HTML")

    @dp.callback_query(F.data.startswith("tga:"))
    async def telegram_admin_toggle(query: CallbackQuery):
        try:
            _, raw_chat, raw_user, raw_index = query.data.split(":")
            chat_id, target_id, index = int(raw_chat), int(raw_user), int(raw_index)
            field, _ = ADMIN_RIGHTS[index]
        except (ValueError, IndexError, AttributeError):
            await query.answer("Некорректная кнопка.", show_alert=True)
            return
        if not query.message or query.message.chat.id != chat_id:
            await query.answer("Эта панель относится к другой группе.", show_alert=True)
            return
        rank = await actor_rank(Session, get_user, query.from_user.id)
        if rank < 5:
            await query.answer("Недостаточно прав.", show_alert=True)
            return
        async with Session() as session:
            target = await session.scalar(select(User).where(User.telegram_id == target_id))
            grant = await session.scalar(select(ChatAdminGrant).where(
                ChatAdminGrant.chat_id == chat_id,
                ChatAdminGrant.telegram_user_id == target_id,
            ))
            if not target or not grant:
                await query.answer("Настройка администратора не найдена. Повтори команду +тг админ.", show_alert=True)
                return
            if target.rank >= 5:
                await query.answer("Нельзя изменять права владельца Айзена.", show_alert=True)
                return
            try:
                member = await bot.get_chat_member(chat_id, target_id)
                if member.status in ("left", "kicked", "creator"):
                    await query.answer("Нельзя назначить администратором этого пользователя.", show_alert=True)
                    return
                rights = read_admin_permissions(member) if member.status == "administrator" else {key: False for key, _ in ADMIN_RIGHTS}
                rights[field] = not rights[field]
                await bot.promote_chat_member(chat_id, target_id, **admin_permission_kwargs(rights))
                if any(rights.values()):
                    await bot.set_chat_administrator_custom_title(chat_id, target_id, grant.custom_title or "админ")
                refreshed_member = await bot.get_chat_member(chat_id, target_id)
                refreshed = read_admin_permissions(refreshed_member) if refreshed_member.status == "administrator" else {key: False for key, _ in ADMIN_RIGHTS}
            except Exception:
                logging.exception("Не удалось изменить административные права %s в %s", target_id, chat_id)
                await query.answer("Telegram не применил изменение. Проверь права бота.", show_alert=True)
                return
            caption = (
                f"🛡 <b>Административные права Telegram</b>\n{user_caption(target)}\n"
                f"Тэг: <b>{html_decoration.quote(grant.custom_title or 'админ')}</b>\n\n"
                "Выбери разрешения. При включении первого права Telegram назначит пользователя администратором."
            )
        await query.message.edit_text(caption, parse_mode="HTML", reply_markup=admin_permissions_markup(chat_id, target_id, refreshed))
        await query.answer("Административное право обновлено.")
