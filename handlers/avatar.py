import asyncio
import logging
import os
import tempfile

from io import BytesIO
from pathlib import Path
from html import escape

from PIL import Image, ImageOps
from aiogram import Router, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)

from config_data import config
from pg_maker import find_player_id, db_connection


router_avatar = Router()

router_avatar.message.filter(F.chat.type == "private")
router_avatar.callback_query.filter(
    F.message.chat.type == "private"
)

AVATAR_DIR = Path(
    os.getenv("AVATAR_DIR", "./avatars")
)

SITE_URL = "https://footbud.ru"
MAX_FILE_SIZE = 10 * 1024 * 1024

logger = logging.getLogger(__name__)


class AvatarState(StatesGroup):
    waiting_photo = State()


def avatar_path(player_id):
    return AVATAR_DIR / f"{int(player_id)}.jpg"


def avatar_keyboard(player_id, exists=False):
    buttons = [
        [
            InlineKeyboardButton(
                text="📷 Изменить аватар" if exists
                else "📷 Загрузить аватар",
                callback_data="avatar:upload",
            )
        ]
    ]

    if exists:
        buttons.append([
            InlineKeyboardButton(
                text="🗑 Удалить аватар",
                callback_data="avatar:delete",
            )
        ])

    buttons.extend([
        [
            InlineKeyboardButton(
                text="🌐 Мой профиль на сайте",
                url=f"{SITE_URL}/#player/{player_id}",
            )
        ],
        [
            InlineKeyboardButton(
                text="❌ Закрыть",
                callback_data="avatar:cancel",
            )
        ],
    ])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def cancel_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(
                text="❌ Отмена",
                callback_data="avatar:cancel",
            )
        ]]
    )


async def authorized_player(user):
    if not user.username:
        return None

    player_id = await find_player_id(user.username)

    if not player_id:
        return None

    async with db_connection() as conn:
        try:
            return await conn.fetchrow(
                """
                UPDATE players
                SET telegram_id = $3
                WHERE id = $1
                  AND username = $2
                  AND is_active = TRUE
                  AND (
                      telegram_id IS NULL
                      OR telegram_id = $3
                  )
                RETURNING id, name, username, telegram_id
                """,
                player_id,
                user.username,
                user.id,
            )
        except Exception:
            logger.exception("Avatar authorization failed")
            return None


async def show_avatar(message, user):
    player = await authorized_player(user)

    if not player:
        await message.answer(
            "Не удалось найти или подтвердить твой профиль. "
            "Обратись к администратору."
        )
        return

    player_id = player["id"]
    path = avatar_path(player_id)
    name = escape(player["name"])

    markup = avatar_keyboard(player_id, path.is_file())

    if path.is_file():
        await message.answer_photo(
            FSInputFile(path),
            caption=f"👤 Аватар игрока {name}",
            reply_markup=markup,
        )
    else:
        await message.answer(
            f"👤 {name}\n\n"
            "У тебя пока нет аватара на сайте.",
            reply_markup=markup,
        )


@router_avatar.message(Command("avatar"))
async def avatar_command(
    message: Message,
    state: FSMContext,
):
    await state.clear()
    await show_avatar(message, message.from_user)


@router_avatar.callback_query(F.data == "avatar:menu")
async def avatar_menu(
    callback: CallbackQuery,
    state: FSMContext,
):
    await callback.answer()
    await state.clear()

    await show_avatar(
        callback.message,
        callback.from_user,
    )


@router_avatar.callback_query(F.data == "avatar:upload")
async def avatar_upload(
    callback: CallbackQuery,
    state: FSMContext,
):
    player = await authorized_player(callback.from_user)

    if not player:
        await callback.answer(
            "Аккаунт не подтвержден.",
            show_alert=True,
        )
        return

    await callback.answer()

    await state.set_state(AvatarState.waiting_photo)

    await callback.message.answer(
        "📷 Отправь фотографию для своего профиля.\n\n"
        "Она будет автоматически обрезана до квадрата "
        "и сохранена на сайте.",
        reply_markup=cancel_keyboard(),
    )


def save_avatar(data, player_id):
    AVATAR_DIR.mkdir(parents=True, exist_ok=True)

    target = avatar_path(player_id)
    temp_path = None

    try:
        with Image.open(BytesIO(data)) as image:
            if image.width * image.height > 25_000_000:
                raise ValueError("Image too large")

            image = ImageOps.exif_transpose(image)
            image = image.convert("RGB")

            image = ImageOps.fit(
                image,
                (512, 512),
                method=Image.Resampling.LANCZOS,
            )

            with tempfile.NamedTemporaryFile(
                dir=AVATAR_DIR,
                suffix=".tmp",
                delete=False,
            ) as temp:
                temp_path = Path(temp.name)

                image.save(
                    temp,
                    format="JPEG",
                    quality=85,
                    optimize=True,
                )

        temp_path.chmod(0o644)

        # Атомарная замена: сайт не увидит
        # частично записанную фотографию.
        os.replace(temp_path, target)

    finally:
        if temp_path and temp_path.exists():
            temp_path.unlink()


@router_avatar.message(
    AvatarState.waiting_photo,
    F.photo,
)
async def avatar_receive(
    message: Message,
    state: FSMContext,
):
    player = await authorized_player(message.from_user)

    if not player:
        await state.clear()
        await message.answer("Аккаунт не подтвержден.")
        return

    photo = message.photo[-1]

    if photo.file_size and photo.file_size > MAX_FILE_SIZE:
        await message.answer(
            "Фотография слишком большая. Максимум 10 МБ."
        )
        return

    try:
        buffer = BytesIO()

        await message.bot.download(
            photo,
            destination=buffer,
        )

        data = buffer.getvalue()

        if len(data) > MAX_FILE_SIZE:
            raise ValueError("File too large")

        await asyncio.to_thread(
            save_avatar,
            data,
            player["id"],
        )

    except Exception:
        logger.exception("Avatar upload failed")

        await message.answer(
            "Не удалось сохранить фотографию. "
            "Попробуй отправить другую."
        )
        return

    await state.clear()

    await message.answer(
        "✅ Аватар успешно обновлен!\n\n"
        "На сайте новая фотография появится "
        "после обновления страницы."
    )

    await show_avatar(message, message.from_user)


@router_avatar.callback_query(F.data == "avatar:delete")
async def avatar_delete_confirm(callback: CallbackQuery):
    if not await authorized_player(callback.from_user):
        await callback.answer(
            "Нет доступа.",
            show_alert=True,
        )
        return

    await callback.answer()

    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🗑 Да, удалить",
                    callback_data="avatar:delete_confirm",
                )
            ],
            [
                InlineKeyboardButton(
                    text="❌ Отмена",
                    callback_data="avatar:cancel",
                )
            ],
        ]
    )

    await callback.message.answer(
        "Удалить фотографию с сайта?",
        reply_markup=markup,
    )


@router_avatar.callback_query(
    F.data == "avatar:delete_confirm"
)
async def avatar_delete(
    callback: CallbackQuery,
    state: FSMContext,
):
    player = await authorized_player(callback.from_user)

    if not player:
        await callback.answer(
            "Нет доступа.",
            show_alert=True,
        )
        return

    try:
        avatar_path(player["id"]).unlink(missing_ok=True)
    except OSError:
        logger.exception("Avatar deletion failed")
        await callback.answer(
            "Не удалось удалить аватар.",
            show_alert=True,
        )
        return

    await state.clear()
    await callback.answer("Аватар удален")

    await callback.message.answer(
        "✅ Фотография удалена. "
        "Теперь на сайте будут отображаться инициалы."
    )


@router_avatar.callback_query(F.data == "avatar:cancel")
async def avatar_cancel(
    callback: CallbackQuery,
    state: FSMContext,
):
    await state.clear()
    await callback.answer("Отменено")

    await callback.message.answer("Действие отменено.")


@router_avatar.message(Command("avatar_bind"))
async def avatar_bind(message: Message):
    if str(message.from_user.id) not in config.ADMINS:
        return

    args = (message.text or "").split()

    if len(args) != 3:
        await message.answer(
            "Использование:\n"
            "<code>/avatar_bind ID_игрока Telegram_ID</code>"
        )
        return

    try:
        player_id = int(args[1])
        telegram_id = int(args[2])

        if not 0 < player_id < 2**31:
            raise ValueError

        if not 0 < telegram_id < 2**63:
            raise ValueError

    except ValueError:
        await message.answer("ID должны быть целыми числами.")
        return

    try:
        async with db_connection() as conn:
            player = await conn.fetchrow(
                """
                UPDATE players
                SET telegram_id = $2
                WHERE id = $1
                  AND is_active = TRUE
                  AND (
                      telegram_id IS NULL
                      OR telegram_id = $2
                  )
                RETURNING id, name
                """,
                player_id,
                telegram_id,
            )

    except Exception:
        logger.exception("Avatar binding failed")

        await message.answer(
            "Не удалось выполнить привязку. "
            "Возможно, Telegram ID уже используется."
        )
        return

    if not player:
        await message.answer(
            "Игрок не найден, неактивен "
            "или уже привязан к другому аккаунту."
        )
        return

    await message.answer(
        f"✅ {escape(player['name'])}\n"
        f"Telegram ID: <code>{telegram_id}</code>\n\n"
        "Игрок может использовать /avatar."
    )


@router_avatar.message(AvatarState.waiting_photo)
async def avatar_wrong_file(message: Message):
    await message.answer(
        "Отправь изображение именно как фотографию.",
        reply_markup=cancel_keyboard(),
    )
