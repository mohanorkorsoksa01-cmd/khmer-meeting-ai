import asyncio
import concurrent.futures
import html
import logging
import threading
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote

import httpx
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    MenuButtonWebApp,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
    WebAppInfo,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from app import ai_engine, audio_processor, config, database, exporter, security, tunnel

logger = logging.getLogger("telegram_bot")

_CHAT_MODES: Dict[int, str] = {}
_CHAT_STATES: Dict[int, str] = {}
_CHAT_MEDIA_LOCKS: Dict[int, asyncio.Lock] = {}
_AUTO_PROCESS_TASKS: Dict[str, asyncio.Task] = {}
_AUTO_PROCESS_PAUSED: set = set()
_SESSION_RUNNING: set = set()
TELEGRAM_MAX_DOWNLOAD_BYTES = 19_900_000  # Telegram Cloud Bot API strict limit (~20 MB decimal)
_MTPROTO_CLIENT = None
_MTPROTO_CREDS = ("", "", "")
_MTPROTO_LOCK: Optional[asyncio.Lock] = None


def _get_mtproto_lock() -> asyncio.Lock:
    global _MTPROTO_LOCK
    if _MTPROTO_LOCK is None:
        _MTPROTO_LOCK = asyncio.Lock()
    return _MTPROTO_LOCK


async def _disconnect_mtproto() -> None:
    global _MTPROTO_CLIENT, _MTPROTO_CREDS
    if _MTPROTO_CLIENT is not None:
        try:
            await _MTPROTO_CLIENT.disconnect()
        except Exception:
            pass
        _MTPROTO_CLIENT = None
        _MTPROTO_CREDS = ("", "", "")


async def _download_large_media_mtproto(
    chat_id: int,
    message_id: int,
    dest_path: Path,
    bot_file_id: str = "",
    status_msg=None,
    display_name: str = "",
) -> bool:
    """
    Official Telegram MTProto Bot Downloader (Telethon) — ZERO 20MB limit!
    - Downloads ANY Telegram Voice / MP3 / Audio / Video up to 2 GB (Free) / 4 GB (Premium) per file,
      and UNLIMITED total size (∞ GB) across multi-forwarded clips!
    - Uses `resolve_bot_file_id` (works across ALL private chats, groups, channels & forwards)
      with fallback to `get_messages(chat_id, ids=message_id)`, plus live % progress updates!
    """
    global _MTPROTO_CLIENT, _MTPROTO_CREDS
    settings = config.get_effective_settings()
    api_id_str = (settings.get("telegram_api_id") or "").strip()
    api_hash = (settings.get("telegram_api_hash") or "").strip()
    bot_token = (settings.get("telegram_bot_token") or "").strip()
    if not (api_id_str.isdigit() and api_hash and bot_token):
        return False

    try:
        from telethon import TelegramClient, utils as tl_utils
    except ImportError:
        return False

    last_edit_t = [0.0]

    def _progress_cb(received: int, total: int) -> None:
        if not status_msg or not total:
            return
        import time as _t
        now = _t.monotonic()
        if now - last_edit_t[0] < 3.5 and received < total:
            return
        last_edit_t[0] = now
        pct = min(100, int((received / total) * 100))
        r_mb = received / (1024 * 1024)
        t_mb = total / (1024 * 1024)
        async def _safe_edit(txt: str) -> None:
            try:
                await status_msg.edit_text(txt, parse_mode="HTML")
            except Exception:
                pass

        try:
            loop = asyncio.get_running_loop()
            loop.create_task(
                _safe_edit(
                    f"⬇️ <b>កំពុងទាញយកសម្លេងធំពី Telegram (MTProto ∞ GB)...</b>\n"
                    f"🎵 {html.escape(display_name)}\n"
                    f"📊 វឌ្ឍនភាព៖ <b>{pct}%</b> ({r_mb:.1f} / {t_mb:.1f} MB)"
                )
            )
        except Exception:
            pass

    creds = (api_id_str, api_hash, bot_token)
    async with _get_mtproto_lock():
        try:
            session_file = str(database.DATA_DIR / "tg_mtproto_bot")
            if _MTPROTO_CLIENT is not None and (_MTPROTO_CREDS != creds or not _MTPROTO_CLIENT.is_connected()):
                await _disconnect_mtproto()
            if _MTPROTO_CLIENT is None:
                _MTPROTO_CLIENT = TelegramClient(session_file, int(api_id_str), api_hash)
                await _MTPROTO_CLIENT.start(bot_token=bot_token)
                _MTPROTO_CREDS = creds

            target_media = None
            if bot_file_id:
                try:
                    target_media = tl_utils.resolve_bot_file_id(bot_file_id)
                except Exception:
                    target_media = None

            if target_media is None:
                msg_obj = await _MTPROTO_CLIENT.get_messages(chat_id, ids=message_id)
                if msg_obj and msg_obj.media:
                    target_media = msg_obj

            if target_media is None:
                return False

            out_file = await _MTPROTO_CLIENT.download_media(
                target_media,
                file=str(dest_path),
                progress_callback=_progress_cb,
            )
            return bool(out_file and Path(out_file).exists() and Path(out_file).stat().st_size > 100)
        except Exception as exc:
            logger.warning("MTProto large download failed: %s", exc)
            return False

BTN_LIVE_RECORD = "🔴 ថតសម្លេងផ្ទាល់ពេលប្រជុំ"
BTN_FORWARD_VOICE = "📨 Forward សម្លេងបង្កើតរបាយការណ៍"
BTN_LIBRARY = "📚 បណ្ណាល័យរបាយការណ៍"
BTN_ASK_AI = "💬 សួរឆ្លើយ AI"
BTN_GLOSSARY = "📖 វចនានុក្រមឈ្មោះ"
BTN_WEBAPP = "🌐 បើក Web App គ្មានដែនកំណត់"
BTN_LOCK = "🔒 ចាក់សោ Bot"

AUDIO_VIDEO_EXTS = {
    ".mp3", ".wav", ".m4a", ".ogg", ".oga", ".opus", ".webm", ".aac", ".flac",
    ".amr", ".3gp", ".3gpp", ".caf", ".wma", ".aiff", ".aif", ".m4b", ".m4r",
    ".mp4", ".mov", ".mkv", ".avi", ".m4v", ".mpeg", ".mpg", ".mpga", ".ts",
}


def _get_chat_lock(chat_id: int) -> asyncio.Lock:
    if chat_id not in _CHAT_MEDIA_LOCKS:
        _CHAT_MEDIA_LOCKS[chat_id] = asyncio.Lock()
    return _CHAT_MEDIA_LOCKS[chat_id]


async def _require_tg_auth(update: Update) -> bool:
    """Enforces app password protection on every Telegram Bot command, button, and forwarded audio."""
    chat = update.effective_chat
    if not chat:
        return False
    if database.is_telegram_chat_authorized(chat.id):
        return True

    prompt_txt = (
        "🔒 <b>ប្រព័ន្ធត្រូវបានការពារដោយពាក្យសម្ងាត់!</b>\n\n"
        "សូមវាយបញ្ចូល <b>ពាក្យសម្ងាត់</b> ផ្ញើមកទីនេះ ដើម្បីដោះសោ និងចូលប្រើប្រាស់កម្មវិធី៖\n"
        "<i>(សារពាក្យសម្ងាត់របស់បងនឹងត្រូវលុបដោយស្វ័យប្រវត្តិដើម្បីសុវត្ថិភាព)</i>"
    )
    if update.callback_query:
        await update.callback_query.answer("🔒 សូមវាយបញ្ចូលពាក្យសម្ងាត់ជាមុនសិន!", show_alert=True)
        await update.callback_query.message.reply_text(
            prompt_txt, parse_mode="HTML", reply_markup=ReplyKeyboardRemove()
        )
    elif update.effective_message:
        await update.effective_message.reply_text(
            prompt_txt, parse_mode="HTML", reply_markup=ReplyKeyboardRemove()
        )
    return False


def build_main_keyboard() -> ReplyKeyboardMarkup:
    pub_url = tunnel.tunnel_manager.public_url or database.get_setting("public_url", "")
    if pub_url.startswith("https://"):
        web_btn = KeyboardButton(BTN_WEBAPP, web_app=WebAppInfo(url=pub_url))
    else:
        web_btn = KeyboardButton(BTN_WEBAPP)

    keyboard = [
        [KeyboardButton(BTN_LIVE_RECORD), KeyboardButton(BTN_FORWARD_VOICE)],
        [KeyboardButton(BTN_LIBRARY), KeyboardButton(BTN_ASK_AI)],
        [KeyboardButton(BTN_GLOSSARY), web_btn],
        [KeyboardButton(BTN_LOCK)],
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True, is_persistent=True)


def build_session_keyboard(session_id: str, cur_type: str = "meeting", has_clips: bool = True) -> InlineKeyboardMarkup:
    """Interactive buttons for multi-forward audio basket AND live Telegram recording sessions."""
    def _lbl(key: str, text: str) -> str:
        return f"{text} ✅" if key == cur_type else text

    rows = [
        [
            InlineKeyboardButton(_lbl("meeting", "📋 កិច្ចប្រជុំ"), callback_data=f"stype:{session_id}:meeting"),
            InlineKeyboardButton(_lbl("workshop", "🎤 សិក្ខាសាលា"), callback_data=f"stype:{session_id}:workshop"),
            InlineKeyboardButton(_lbl("training", "🎓 បណ្តុះបណ្តាល"), callback_data=f"stype:{session_id}:training"),
        ]
    ]

    if has_clips:
        rows.extend(
            [
                [InlineKeyboardButton("🚀 បង្កើតទាំង ៣ កម្រិតឥឡូវនេះ (ខ្លី + សង្ខេប + ពេញលេញ)", callback_data=f"sgen:{session_id}:all")],
                [InlineKeyboardButton("⚡ សង្ខេបខ្លី (Word+PDF)", callback_data=f"sgen:{session_id}:brief"), InlineKeyboardButton("✨ សង្ខេប (Word+PDF)", callback_data=f"sgen:{session_id}:summary")],
                [InlineKeyboardButton("📄 ពេញលេញ (Word+PDF)", callback_data=f"sgen:{session_id}:full"), InlineKeyboardButton("⏸️ រង់ចាំ Forward ថែម", callback_data=f"spause:{session_id}")],
                [
                    InlineKeyboardButton("✏️ ដាក់ចំណងជើង", callback_data=f"stitle:{session_id}"),
                    InlineKeyboardButton("🗑️ សម្អាត / ចាប់ផ្តើមថ្មី", callback_data=f"sclear:{session_id}"),
                ],
            ]
        )
    else:
        pub_url = tunnel.tunnel_manager.public_url or database.get_setting("public_url", "")
        if pub_url.startswith("https://"):
            rows.append([InlineKeyboardButton("🎙️ បើក Live Studio គ្មានដែនកំណត់ (អក្សររត់ផ្ទាល់)", web_app=WebAppInfo(url=pub_url))])
        rows.append([InlineKeyboardButton("✏️ ដាក់ចំណងជើងកិច្ចប្រជុំមុន", callback_data=f"stitle:{session_id}")])

    return InlineKeyboardMarkup(rows)


def build_session_card_text(sess: Dict) -> str:
    clips = sess.get("clips") or []
    t_km = config.MEETING_TYPES.get(sess["meeting_type"], config.MEETING_TYPES["meeting"])["km"]
    total_dur = sum(float(c.get("duration_sec") or 0.0) for c in clips)
    title_line = f"📌 ចំណងជើង៖ <b>{html.escape(sess['title'])}</b>\n" if sess.get("title") else ""

    if not clips:
        header = "🔴 <b>កំពុងបើកវគ្គថតសម្លេងផ្ទាល់ពេលប្រជុំ!</b>" if sess.get("is_live") else "📨 <b>ត្រៀមទទួលសម្លេង Forward រួចរាល់!</b>"
        return (
            f"{header}\n"
            f"{title_line}"
            f"📂 ប្រភេទកម្មវិធី៖ <b>{html.escape(t_km)}</b>\n\n"
            "🎙️ <b>វិធីថត ឬ Forward សម្លេង៖</b>\n"
            "• ចុចរូប <b>មីក្រូហ្វូន (Voice)</b> ខាងក្រោមស្តាំក្នុង Telegram ដើម្បីថតផ្ទាល់ពេលប្រជុំ (ថតប៉ុន្មានផ្នែកក៏បាន!)\n"
            "• ឬ <b>Forward សម្លេងដែលថតរួច</b> (១ ឬច្រើនឯកសារប៉ុន្មានក៏បាន) ចូលមកទីនេះ!\n"
            "• ឬចុចប៊ូតុង <b>Live Studio គ្មានដែនកំណត់ (∞ ម៉ោង)</b> ខាងក្រោមដើម្បីថតជាប់ជាមួយអក្សររត់ផ្ទាល់!\n\n"
            "👉 ពេលបងផ្ញើសម្លេងចូលភ្លាម ប៊ូតុង <b>សង្ខេបខ្លី / សង្ខេប / ពេញលេញ</b> នឹងលោតមកឱ្យចុចភ្លាមៗ!"
        )

    lines = [
        "🔴 <b>វគ្គប្រជុំផ្ទាល់ &amp; កញ្ចប់សម្លេងត្រៀមរៀបចំរបាយការណ៍</b>" if sess.get("is_live") else "📨 <b>កញ្ចប់សម្លេងត្រៀមរៀបចំរបាយការណ៍</b>",
        f"{title_line}📂 ប្រភេទ៖ <b>{html.escape(t_km)}</b> | 📦 ចំនួនសម្លេង៖ <b>{len(clips)} ឯកសារ</b>",
        f"⏱️ រយៈពេលសរុប៖ <b>{html.escape(audio_processor.format_duration_km(total_dur))}</b>\n",
    ]
    for c in clips[-10:]:
        d_txt = audio_processor.format_timestamp(float(c.get("duration_sec") or 0.0))
        lines.append(f"  {c['clip_index']}. 🎵 {html.escape(c['file_name'][:32])} ({d_txt})")
    if len(clips) > 10:
        lines.append(f"  ... និង {len(clips) - 10} ឯកសារផ្សេងទៀត")

    if session_auto_note := (
        "\n⏸️ <i>បានផ្អាកការរៀបចំស្វ័យប្រវត្តិ — បងអាច Forward ថែមរួចចុចប៊ូតុងបង្កើតខាងក្រោមពេលណាក៏បាន!</i>"
        if sess.get("session_id") in _AUTO_PROCESS_PAUSED
        else "\n🤖 <b>ស្វ័យប្រវត្តិ៖</b> <i>បើបងមិន Forward ថែមក្នុង ៨ វិនាទីទេ Bot នឹងផ្ទេរសម្លេងចូលកម្មវិធី និងបង្កើតរបាយការណ៍ ៣ កម្រិត + Word/PDF ដោយស្វ័យប្រវត្តិភ្លាមៗ!</i>"
    ):
        lines.append(session_auto_note)
    return "\n".join(lines)


def build_report_inline_keyboard(meeting_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("⚡ សង្ខេបខ្លី", callback_data=f"view:brief:{meeting_id}"),
                InlineKeyboardButton("✨ សង្ខេប", callback_data=f"view:summary:{meeting_id}"),
                InlineKeyboardButton("📄 ពេញលេញ", callback_data=f"view:full:{meeting_id}"),
            ],
            [
                InlineKeyboardButton("📥 Word ខ្លី", callback_data=f"dl:docx:brief:{meeting_id}"),
                InlineKeyboardButton("📥 Word សង្ខេប", callback_data=f"dl:docx:summary:{meeting_id}"),
                InlineKeyboardButton("📥 Word ពេញ", callback_data=f"dl:docx:full:{meeting_id}"),
            ],
            [
                InlineKeyboardButton("📕 PDF ខ្លី", callback_data=f"dl:pdf:brief:{meeting_id}"),
                InlineKeyboardButton("📕 PDF សង្ខេប", callback_data=f"dl:pdf:summary:{meeting_id}"),
                InlineKeyboardButton("📕 PDF ពេញ", callback_data=f"dl:pdf:full:{meeting_id}"),
            ],
            [
                InlineKeyboardButton("👥 កំណត់អ្នកដឹកនាំ/វាគ្មិន/សិក្ខាកាម", callback_data=f"spks:{meeting_id}"),
                InlineKeyboardButton("✅ ភារកិច្ច", callback_data=f"acts:{meeting_id}"),
            ],
            [
                InlineKeyboardButton("🗑️ លុបរបាយការណ៍នេះ", callback_data=f"del:{meeting_id}"),
            ],
        ]
    )


class TelegramBotManager:
    def __init__(self) -> None:
        self.app: Optional[Application] = None
        self.running: bool = False
        self.bot_username: str = ""
        self.bot_link: str = ""
        self.last_error: str = ""
        self.recent_chats: Dict[str, Dict[str, str]] = {}
        self._lock = asyncio.Lock()

    def record_chat(self, chat) -> None:
        if not chat:
            return
        cid = str(chat.id)
        title = (
            getattr(chat, "title", None)
            or " ".join(filter(None, [getattr(chat, "first_name", ""), getattr(chat, "last_name", "")])).strip()
            or getattr(chat, "username", None)
            or cid
        )
        self.recent_chats[cid] = {
            "chat_id": cid,
            "title": title,
            "type": str(getattr(chat, "type", "private")),
        }
        if not database.get_setting("telegram_default_chat_id"):
            database.update_settings({"telegram_default_chat_id": cid})

    async def start(self) -> Dict[str, object]:
        async with self._lock:
            await self._stop_unlocked()
            settings = config.get_effective_settings()
            token = settings.get("telegram_bot_token", "").strip()
            if not token:
                self.last_error = "មិនទាន់បានបញ្ចូល Telegram Bot Token"
                return self.status()

            try:
                app = Application.builder().token(token).build()
                app.add_handler(CommandHandler("start", cmd_start))
                app.add_handler(CommandHandler("star", cmd_start))
                app.add_handler(CommandHandler("menu", cmd_start))
                app.add_handler(CommandHandler("link", cmd_start))
                app.add_handler(CommandHandler("help", cmd_start))
                app.add_handler(CommandHandler("live", cmd_live))
                app.add_handler(CommandHandler("lock", cmd_lock))
                app.add_handler(CommandHandler("id", cmd_id))
                app.add_handler(CommandHandler("type", cmd_type))
                app.add_handler(CommandHandler("mode", cmd_type))
                app.add_handler(CommandHandler("list", cmd_list))
                app.add_handler(CommandHandler("ask", cmd_ask))
                app.add_handler(CallbackQueryHandler(handle_callback))
                app.add_handler(
                    MessageHandler(
                        filters.VOICE | filters.AUDIO | filters.VIDEO | filters.VIDEO_NOTE | filters.Document.ALL,
                        handle_media,
                    )
                )
                app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_menu))

                await app.initialize()
                me = await app.bot.get_me()
                self.bot_username = f"@{me.username}" if me.username else me.first_name
                self.bot_link = f"https://t.me/{me.username}" if me.username else ""
                try:
                    await app.bot.set_my_commands(
                        [
                            ("start", "បើកផ្ទាំងប៊ូតុងមេ & លីង Web App ថ្មី"),
                            ("live", "ចាប់ផ្តើមថតសម្លេងផ្ទាល់ពេលប្រជុំ"),
                            ("type", "ជ្រើសរើសប្រភេទ (កិច្ចប្រជុំ/សិក្ខាសាលា/បណ្តុះបណ្តាល)"),
                            ("list", "បណ្ណាល័យរបាយការណ៍ & ទាញយក Word/PDF"),
                            ("ask", "សួរឆ្លើយ AI លើគ្រប់កិច្ចប្រជុំ"),
                            ("id", "មើល Chat ID / Group ID"),
                            ("lock", "ចាក់សោ Bot"),
                        ]
                    )
                except Exception:
                    pass
                try:
                    pub_url = tunnel.tunnel_manager.public_url or database.get_setting("public_url", "")
                    if pub_url and str(pub_url).startswith("https://"):
                        await app.bot.set_chat_menu_button(
                            menu_button=MenuButtonWebApp(
                                text="🌐 បើកកម្មវិធី",
                                web_app=WebAppInfo(url=str(pub_url)),
                            )
                        )
                except Exception:
                    pass
                await app.start()
                await app.updater.start_polling(drop_pending_updates=False)

                self.app = app
                self.running = True
                self.last_error = ""
                logger.info("Telegram Bot started as %s", self.bot_username)
            except Exception as exc:
                self.app = None
                self.running = False
                self.bot_username = ""
                self.bot_link = ""
                self.last_error = str(exc)
                logger.error("Failed to start Telegram Bot: %s", exc)
            return self.status()

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_unlocked()

    async def _stop_unlocked(self) -> None:
        await _disconnect_mtproto()
        if self.app is not None:
            try:
                if self.app.updater and self.app.updater.running:
                    await self.app.updater.stop()
                await self.app.stop()
                await self.app.shutdown()
            except Exception as exc:
                logger.warning("Error stopping Telegram bot: %s", exc)
            finally:
                self.app = None
                self.running = False

    async def sync_public_url(self, pub_url: str, notify_chat: bool = False) -> None:
        """Updates Telegram Bot's permanent Menu Button & optionally notifies default chat with the fresh 4G/5G HTTPS link."""
        if not pub_url or not str(pub_url).startswith("https://"):
            return
        if self.app and self.running:
            try:
                await self.app.bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(
                        text="🌐 បើកកម្មវិធី",
                        web_app=WebAppInfo(url=str(pub_url)),
                    )
                )
            except Exception:
                pass
            if notify_chat:
                target = (database.get_setting("telegram_default_chat_id", "") or "").strip()
                if target:
                    try:
                        kb = InlineKeyboardMarkup(
                            [[InlineKeyboardButton("🚀 បើកកម្មវិធី Web App (Wi-Fi / 4G / 5G)", web_app=WebAppInfo(url=str(pub_url)))]]
                        )
                        await self.app.bot.send_message(
                            chat_id=target,
                            parse_mode="HTML",
                            text=(
                                "🟢 <b>កម្មវិធី Khmer Smart Meeting AI កំពុង Online ស្វ័យប្រវត្តិ!</b>\n"
                                f"📱 លីងប្រើលើទូរសព្ទដៃ (Wi-Fi / 4G / 5G)៖\n{html.escape(str(pub_url))}"
                            ),
                            reply_markup=kb,
                        )
                    except Exception:
                        pass

    def status(self) -> Dict[str, object]:
        return {
            "running": self.running,
            "bot_username": self.bot_username,
            "bot_link": self.bot_link,
            "last_error": self.last_error,
            "recent_chats": list(self.recent_chats.values()),
        }


bot_manager = TelegramBotManager()


async def cmd_lock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    database.revoke_telegram_chat(chat_id)
    _CHAT_STATES.pop(chat_id, None)
    await update.effective_message.reply_text(
        "🔒 <b>បានចាក់សោ Bot រួចរាល់!</b>\nលើកក្រោយត្រូវវាយបញ្ចូលពាក្យសម្ងាត់ម្តងទៀតដើម្បីចូលប្រើប្រាស់។",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardRemove(),
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_tg_auth(update):
        return
    bot_manager.record_chat(update.effective_chat)
    chat_id = update.effective_chat.id
    _CHAT_STATES.pop(chat_id, None)
    cur_mode = _CHAT_MODES.get(chat_id, "meeting")
    mode_km = config.MEETING_TYPES[cur_mode]["km"]

    text = (
        "🏛️ <b>ស្វាគមន៍មកកាន់ Khmer Smart Meeting AI</b>\n\n"
        "បងអាចប្រើប្រាស់គ្រប់មុខងារបានដូច Web App ទាំងស្រុង៖\n"
        "• 🔴 <b>ថតសម្លេងផ្ទាល់ពេលប្រជុំ</b> → ថត Voice ក្នុង Telegram (១ ឬច្រើនផ្នែក) ឬបើក Live Studio មិនកំណត់ម៉ោង រួចចុចបញ្ចប់បង្កើតរបាយការណ៍ <b>សង្ខេបខ្លី / សង្ខេប / ពេញលេញ</b> ភ្លាមៗ!\n"
        "• 📨 <b>Forward សម្លេងប៉ុន្មានក៏បាន</b> → Forward សម្លេង ១ ឬច្រើនឯកសារចូលទីនេះ Bot នឹងបញ្ចូលគ្នា ហើយបង្ហាញប៊ូតុងចុចរៀបចំរបាយការណ៍ <b>សង្ខេបខ្លី / សង្ខេប / ពេញលេញ</b> (Word &amp; PDF) តែម្តង!\n"
        "• 📚 <b>បណ្ណាល័យរបាយការណ៍</b> → មើល កំណត់តួនាទីអ្នកដឹកនាំ/វាគ្មិន/សិក្ខាកាម និងទាញយក Word/PDF!\n\n"
        f"📂 ប្រភេទបច្ចុប្បន្ន៖ <b>{html.escape(mode_km)}</b>\n"
        f"🆔 Chat ID៖ <code>{chat_id}</code>"
    )
    await update.effective_message.reply_text(text, parse_mode="HTML", reply_markup=build_main_keyboard())


async def cmd_live(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_tg_auth(update):
        return
    bot_manager.record_chat(update.effective_chat)
    chat_id = update.effective_chat.id
    mtype = _CHAT_MODES.get(chat_id, "meeting")
    sess = database.get_or_create_tg_session(chat_id, meeting_type=mtype, is_live=True)
    sess = database.update_tg_session(sess["session_id"], is_live=1)
    sent = await update.effective_message.reply_text(
        build_session_card_text(sess),
        parse_mode="HTML",
        reply_markup=build_session_keyboard(sess["session_id"], sess["meeting_type"], has_clips=bool(sess["clips"])),
    )
    database.update_tg_session(sess["session_id"], control_message_id=sent.message_id)


async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_tg_auth(update):
        return
    bot_manager.record_chat(update.effective_chat)
    chat_id = update.effective_chat.id
    await update.effective_message.reply_text(
        f"🆔 Telegram Chat ID នៃប្រអប់សារ/ក្រុមនេះគឺ៖\n<code>{chat_id}</code>",
        parse_mode="HTML",
        reply_markup=build_main_keyboard(),
    )


async def cmd_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_tg_auth(update):
        return
    bot_manager.record_chat(update.effective_chat)
    keyboard = [
        [
            InlineKeyboardButton("📋 កិច្ចប្រជុំ", callback_data="settype:meeting"),
            InlineKeyboardButton("🎤 សិក្ខាសាលា", callback_data="settype:workshop"),
        ],
        [InlineKeyboardButton("🎓 វគ្គបណ្តុះបណ្តាល", callback_data="settype:training")],
    ]
    await update.effective_message.reply_text(
        "📂 <b>សូមចុចជ្រើសរើសប្រភេទកម្មវិធី៖</b>",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_tg_auth(update):
        return
    bot_manager.record_chat(update.effective_chat)
    meetings = database.list_meetings(limit=10)
    if not meetings:
        await update.effective_message.reply_text(
            "📂 មិនទាន់មានរបាយការណ៍ក្នុងបណ្ណាល័យនៅឡើយទេ។ សូមថត ឬ Forward សម្លេងមកខ្ញុំឥឡូវនេះ!",
            reply_markup=build_main_keyboard(),
        )
        return

    buttons = []
    for idx, m in enumerate(meetings, 1):
        t_km = config.MEETING_TYPES.get(m["meeting_type"], config.MEETING_TYPES["meeting"])["km"]
        icon = "✅" if m["status"] == "completed" else "⏳"
        buttons.append([InlineKeyboardButton(f"{idx}. {icon} {m['title'][:34]} ({t_km})", callback_data=f"open:{m['id']}")])

    await update.effective_message.reply_text(
        "📚 <b>បណ្ណាល័យរបាយការណ៍របស់បង</b>\nសូមចុចលើរបាយការណ៍ណាមួយ ដើម្បីមើល សង្ខេបខ្លី / សង្ខេប / ពេញលេញ កំណត់តួនាទីអ្នកនិយាយ និងទាញយក Word/PDF៖",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def cmd_ask(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_tg_auth(update):
        return
    bot_manager.record_chat(update.effective_chat)
    question = " ".join(context.args).strip()
    if not question:
        _CHAT_STATES[update.effective_chat.id] = "await_ask"
        await update.effective_message.reply_text(
            "💬 <b>សួរឆ្លើយ AI៖</b> សូមវាយសំណួររបស់បងឥឡូវនេះ៖",
            parse_mode="HTML",
            reply_markup=build_main_keyboard(),
        )
        return
    await _answer_ai_question(update, question)


async def _answer_ai_question(update: Update, question: str) -> None:
    wait_msg = await update.effective_message.reply_text("🤖 កំពុងវិភាគ និងស្វែងរកចម្លើយ...")
    reply = await asyncio.to_thread(ai_engine.chat_with_meetings, question, None)
    await wait_msg.edit_text(reply[:4000])


async def handle_text_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    text = (update.effective_message.text or "").strip()

    # Password unlock gate
    if not database.is_telegram_chat_authorized(chat_id):
        if security.check_app_password(text):
            try:
                await update.effective_message.delete()
            except Exception:
                pass
            u = update.effective_user
            ulabel = f"{getattr(u, 'first_name', '')} (@{getattr(u, 'username', '')})".strip() if u else str(chat_id)
            database.authorize_telegram_chat(chat_id, ulabel)
            bot_manager.record_chat(update.effective_chat)
            await update.effective_message.reply_text(
                "🔓 <b>ពាក្យសម្ងាត់ត្រឹមត្រូវ! បានដោះសោរួចរាល់!</b>\n\n"
                "សូមស្វាគមន៍មកកាន់ <b>Khmer Smart Meeting AI</b>!\n"
                "• បងអាច <b>Forward សម្លេងប៉ុន្មានក៏បាន</b> ចូលទីនេះ → នឹងលោតប៊ូតុង <b>សង្ខេបខ្លី / សង្ខេប / ពេញលេញ</b> ភ្លាមៗ!\n"
                "• ឬចុច <b>🔴 ថតសម្លេងផ្ទាល់ពេលប្រជុំ</b> ខាងក្រោម!",
                parse_mode="HTML",
                reply_markup=build_main_keyboard(),
            )
        else:
            await update.effective_message.reply_text(
                "❌ <b>ពាក្យសម្ងាត់មិនត្រឹមត្រូវទេ!</b>\n🔒 សូមវាយបញ្ចូលពាក្យសម្ងាត់ឱ្យត្រឹមត្រូវដើម្បីដោះសោ៖",
                parse_mode="HTML",
                reply_markup=ReplyKeyboardRemove(),
            )
        return

    bot_manager.record_chat(update.effective_chat)

    if text == BTN_LOCK:
        await cmd_lock(update, context)
        return

    if text == BTN_LIVE_RECORD:
        _CHAT_STATES.pop(chat_id, None)
        await cmd_live(update, context)
        return

    if text == BTN_FORWARD_VOICE:
        _CHAT_STATES.pop(chat_id, None)
        mtype = _CHAT_MODES.get(chat_id, "meeting")
        sess = database.get_or_create_tg_session(chat_id, meeting_type=mtype, is_live=False)
        sent = await update.effective_message.reply_text(
            build_session_card_text(sess),
            parse_mode="HTML",
            reply_markup=build_session_keyboard(sess["session_id"], sess["meeting_type"], has_clips=bool(sess["clips"])),
        )
        database.update_tg_session(sess["session_id"], control_message_id=sent.message_id)
        return

    if text == BTN_LIBRARY:
        _CHAT_STATES.pop(chat_id, None)
        await cmd_list(update, context)
        return

    if text == BTN_ASK_AI:
        _CHAT_STATES[chat_id] = "await_ask"
        await update.effective_message.reply_text(
            "💬 <b>សួរឆ្លើយ AI៖</b> សូមវាយសំណួរអំពីកិច្ចប្រជុំ សិក្ខាសាលា ឬវគ្គបណ្តុះបណ្តាលរបស់បងមកទីនេះភ្លាម!",
            parse_mode="HTML",
            reply_markup=build_main_keyboard(),
        )
        return

    if text == BTN_GLOSSARY:
        _CHAT_STATES[chat_id] = "await_glossary"
        items = database.list_glossary()
        lines = ["📖 <b>វចនានុក្រមឈ្មោះថ្នាក់ដឹកនាំ និងពាក្យបច្ចេកទេស៖</b>"]
        if items:
            for i, it in enumerate(items[:15], 1):
                lines.append(f"{i}. <b>{html.escape(it['term'])}</b> ({html.escape(it['category'])})")
        else:
            lines.append("<i>មិនទាន់មានពាក្យក្នុងវចនានុក្រមទេ។</i>")
        lines.append("\n➕ ដើម្បីបន្ថែមឈ្មោះ ឬពាក្យថ្មី សូមវាយផ្ញើមកឥឡូវនេះ៖")
        await update.effective_message.reply_text("\n".join(lines), parse_mode="HTML", reply_markup=build_main_keyboard())
        return

    if text == BTN_WEBAPP:
        _CHAT_STATES.pop(chat_id, None)
        st = tunnel.tunnel_manager.status()
        pub = st.get("public_url") or database.get_setting("public_url", "")
        if pub and str(pub).startswith("https://"):
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("🚀 បើក Web App ពេញលេញ (មិនកំណត់ម៉ោង)", web_app=WebAppInfo(url=str(pub)))]])
            await update.effective_message.reply_text(
                f"🌐 <b>បើកកម្មវិធី Web App (ថត Live &amp; បញ្ចូលសម្លេងមិនកំណត់ម៉ោង ∞)៖</b>\n{html.escape(str(pub))}",
                parse_mode="HTML",
                reply_markup=kb,
            )
        else:
            await update.effective_message.reply_text(
                f"🌐 <b>អាសយដ្ឋាន Web App៖</b>\n• កុំព្យូទ័រ៖ <code>{st['local_url']}</code>\n• ទូរសព្ទលើ Wi-Fi៖ <code>{st['lan_url']}</code>",
                parse_mode="HTML",
                reply_markup=build_main_keyboard(),
            )
        return

    # Conversational states
    state = _CHAT_STATES.get(chat_id, "")
    if state == "await_ask":
        _CHAT_STATES.pop(chat_id, None)
        await _answer_ai_question(update, text)
        return

    if state == "await_glossary":
        _CHAT_STATES.pop(chat_id, None)
        database.add_glossary_term(text, "ឈ្មោះថ្នាក់ដឹកនាំ / បច្ចេកទេស", "បន្ថែមតាម Telegram")
        await update.effective_message.reply_text(
            f"✅ បានបន្ថែម <b>{html.escape(text)}</b> ចូលវចនានុក្រម AI រួចរាល់!",
            parse_mode="HTML",
            reply_markup=build_main_keyboard(),
        )
        return

    if state.startswith("await_session_title:"):
        sid = state.split(":", 1)[1]
        _CHAT_STATES.pop(chat_id, None)
        sess = database.update_tg_session(sid, title=text)
        if sess:
            sent = await update.effective_message.reply_text(
                build_session_card_text(sess),
                parse_mode="HTML",
                reply_markup=build_session_keyboard(sess["session_id"], sess["meeting_type"], has_clips=bool(sess["clips"])),
            )
            database.update_tg_session(sid, control_message_id=sent.message_id)
        return

    if state.startswith("await_rename_speaker:"):
        _, sp_id_str, meeting_id = state.split(":", 2)
        _CHAT_STATES.pop(chat_id, None)
        meeting = database.get_meeting(meeting_id)
        if meeting:
            sp = next((s for s in meeting.get("speakers", []) if str(s["id"]) == sp_id_str), None)
            if sp:
                database.update_speaker_by_id(int(sp_id_str), text, sp["role"])
                ai_engine.sync_report_speakers(meeting_id)
                await update.effective_message.reply_text(
                    f"✅ បានប្តូរឈ្មោះអ្នកនិយាយទៅជា <b>{html.escape(text)}</b> រួចរាល់!",
                    parse_mode="HTML",
                    reply_markup=build_report_inline_keyboard(meeting_id),
                )
                return

    await _answer_ai_question(update, text)


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_tg_auth(update):
        return
    query = update.callback_query
    await query.answer()
    data = query.data or ""
    chat_id = query.message.chat_id

    # Multi-audio session controls
    if data.startswith("stype:"):
        _, sid, new_type = data.split(":", 2)
        sess = database.update_tg_session(sid, meeting_type=new_type)
        if not sess:
            await query.message.reply_text("⚠️ កញ្ចប់សម្លេងនេះត្រូវបានបិទហើយ សូម Forward ឬថតសម្លេងថ្មី។")
            return
        _CHAT_MODES[chat_id] = new_type
        await query.edit_message_text(
            build_session_card_text(sess),
            parse_mode="HTML",
            reply_markup=build_session_keyboard(sid, new_type, has_clips=bool(sess["clips"])),
        )
        return

    if data.startswith("stitle:"):
        sid = data.split(":", 1)[1]
        _CHAT_STATES[chat_id] = f"await_session_title:{sid}"
        await query.message.reply_text("✏️ សូមវាយចំណងជើងកិច្ចប្រជុំ / សិក្ខាសាលា / វគ្គបណ្តុះបណ្តាល ផ្ញើមកឥឡូវនេះ៖")
        return

    if data.startswith("spause:"):
        sid = data.split(":", 1)[1]
        _AUTO_PROCESS_PAUSED.add(sid)
        t = _AUTO_PROCESS_TASKS.pop(sid, None)
        if t and not t.done():
            t.cancel()
        sess = database.get_tg_session(sid)
        if sess:
            await query.edit_message_text(
                build_session_card_text(sess),
                parse_mode="HTML",
                reply_markup=build_session_keyboard(sid, sess["meeting_type"], has_clips=bool(sess["clips"])),
            )
        return

    if data.startswith("sclear:"):
        sess_cur = database.get_or_create_tg_session(chat_id)
        t = _AUTO_PROCESS_TASKS.pop(sess_cur["session_id"], None)
        if t and not t.done():
            t.cancel()
        _AUTO_PROCESS_PAUSED.discard(sess_cur["session_id"])
        database.clear_tg_session(chat_id)
        await query.edit_message_text("🗑️ <b>បានសម្អាតកញ្ចប់សម្លេងចាស់រួចរាល់!</b>\nបងអាច Forward ឬថតសម្លេងថ្មីបានភ្លាមៗ។", parse_mode="HTML")
        return

    if data.startswith("sgen:"):
        _, sid, req_mode = data.split(":", 2)
        if sid in _SESSION_RUNNING:
            await query.message.reply_text(
                "⏳ <b>ប្រព័ន្ធកំពុងរៀបចំរបាយការណ៍សម្លេងនេះដោយស្វ័យប្រវត្តិរួចហើយ!</b>\n"
                "សូមរង់ចាំបន្តិច — ពេលរួចរាល់ Bot នឹងផ្ញើឯកសារ Word &amp; PDF មកជូនភ្លាមៗ។",
                parse_mode="HTML",
            )
            return
        t = _AUTO_PROCESS_TASKS.pop(sid, None)
        if t and not t.done():
            t.cancel()
        await _execute_session_report(context.bot, chat_id, sid, req_mode=req_mode, reply_to_message=query.message)
        return

    if data.startswith("settype:"):
        mtype = data.split(":", 1)[1]
        if mtype in config.MEETING_TYPES:
            _CHAT_MODES[chat_id] = mtype
            km = config.MEETING_TYPES[mtype]["km"]
            await query.edit_message_text(f"✅ បានជ្រើសរើសប្រភេទកម្មវិធី៖ <b>{html.escape(km)}</b>", parse_mode="HTML")
        return

    if data.startswith("open:"):
        mid = data.split(":", 1)[1]
        m = database.get_meeting(mid)
        if not m:
            await query.message.reply_text("រកមិនឃើញរបាយការណ៍នេះទេ។")
            return
        t_km = config.MEETING_TYPES.get(m["meeting_type"], config.MEETING_TYPES["meeting"])["km"]
        info = (
            f"📋 <b>{html.escape(m['title'])}</b>\n"
            f"📂 ប្រភេទ៖ {html.escape(t_km)} | 📅 {html.escape(m['date_str'])}\n"
            f"👤 ដឹកនាំ៖ {html.escape(m.get('chairperson') or '—')}\n\n"
            "សូមចុចប៊ូតុងខាងក្រោមដើម្បីមើល <b>សង្ខេបខ្លី / សង្ខេប / ពេញលេញ</b> កំណត់តួនាទីអ្នកនិយាយ ឬទាញយក Word/PDF៖"
        )
        await query.message.reply_text(info, parse_mode="HTML", reply_markup=build_report_inline_keyboard(mid))
        return

    if data.startswith("view:"):
        _, mode, mid = data.split(":", 2)
        m = database.get_meeting(mid)
        if not m:
            await query.message.reply_text("រកមិនឃើញរបាយការណ៍នេះទេ។")
            return
        if mode == "brief":
            txt = m.get("brief_report") or m.get("summary_report") or "មិនទាន់មានទិន្នន័យ"
        elif mode == "summary":
            txt = m.get("summary_report") or "មិនទាន់មានទិន្នន័យ"
        else:
            txt = m.get("full_report") or "មិនទាន់មានទិន្នន័យ"
        await query.message.reply_text(txt[:4000], reply_markup=build_report_inline_keyboard(mid))
        return

    if data.startswith("dl:"):
        _, fmt, mode, mid = data.split(":", 3)
        m = database.get_meeting(mid)
        if not m:
            await query.message.reply_text("រកមិនឃើញរបាយការណ៍នេះទេ។")
            return
        wait = await query.message.reply_text("⏳ កំពុងបង្កើតឯកសារផ្លូវការ (Khmer OS Muol Light & Siemreap)...")
        try:
            if fmt == "docx":
                path = await asyncio.to_thread(exporter.export_docx, m, mode, False)
            else:
                path = await asyncio.to_thread(exporter.export_pdf, m, mode, False)
            mode_km = {"brief": "សង្ខេបខ្លី", "summary": "សង្ខេប", "full": "ពេញលេញ"}.get(mode, "ពេញលេញ")
            with open(path, "rb") as f:
                await query.message.reply_document(document=f, filename=path.name, caption=f"📄 {m['title']} ({mode_km})")
            await wait.delete()
        except Exception as exc:
            await wait.edit_text(f"❌ មានបញ្ហា៖ {exc}")
        return

    if data.startswith("spks:"):
        mid = data.split(":", 1)[1]
        m = database.get_meeting(mid)
        if not m or not m.get("speakers"):
            await query.message.reply_text("មិនទាន់មានបញ្ជីអ្នកនិយាយសម្រាប់របាយការណ៍នេះទេ។")
            return
        btns = []
        lines = ["👥 <b>កំណត់តួនាទីអ្នកដឹកនាំប្រជុំ / វាគ្មិន / សិក្ខាកាម / អ្នកចូលរួម៖</b>\nសូមចុចលើអ្នកនិយាយណាមួយដើម្បីកែតួនាទី ឬឈ្មោះ៖"]
        for sp in m["speakers"]:
            lines.append(f"• <b>{html.escape(sp['display_name'])}</b> — {html.escape(sp['role'])}")
            btns.append([InlineKeyboardButton(f"✏️ {sp['display_name'][:22]} ({sp['role'][:16]})", callback_data=f"spedit:{sp['id']}:{mid}")])
        btns.append([InlineKeyboardButton("← ត្រឡប់ទៅរបាយការណ៍", callback_data=f"open:{mid}")])
        await query.message.reply_text("\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(btns))
        return

    if data.startswith("spedit:"):
        _, sp_id, mid = data.split(":", 2)
        role_btns = [
            [InlineKeyboardButton("🏛️ អ្នកដឹកនាំប្រជុំ / ប្រធានអង្គប្រជុំ", callback_data=f"sprole:{sp_id}:{mid}:0")],
            [InlineKeyboardButton("🎤 វាគ្មិន", callback_data=f"sprole:{sp_id}:{mid}:1")],
            [InlineKeyboardButton("🎓 គ្រូបង្គោល", callback_data=f"sprole:{sp_id}:{mid}:2")],
            [InlineKeyboardButton("🧑‍🎓 សិក្ខាកាម", callback_data=f"sprole:{sp_id}:{mid}:3")],
            [InlineKeyboardButton("👥 អ្នកចូលរួមប្រជុំ", callback_data=f"sprole:{sp_id}:{mid}:4")],
            [InlineKeyboardButton("✍️ វាយប្តូរឈ្មោះអ្នកនិយាយនេះ", callback_data=f"spname:{sp_id}:{mid}")],
        ]
        await query.message.reply_text("🎭 សូមជ្រើសរើសតួនាទីថ្មី ឬប្តូរឈ្មោះអ្នកនិយាយ៖", reply_markup=InlineKeyboardMarkup(role_btns))
        return

    if data.startswith("sprole:"):
        _, sp_id, mid, ridx = data.split(":", 3)
        role = config.SPEAKER_ROLES[int(ridx)] if int(ridx) < len(config.SPEAKER_ROLES) else "អ្នកចូលរួមប្រជុំ"
        m = database.get_meeting(mid)
        if m:
            sp = next((s for s in m.get("speakers", []) if str(s["id"]) == sp_id), None)
            if sp:
                database.update_speaker_by_id(int(sp_id), sp["display_name"], role)
                ai_engine.sync_report_speakers(mid)
                await query.edit_message_text(
                    f"✅ បានកំណត់ <b>{html.escape(sp['display_name'])}</b> ជា <b>{html.escape(role)}</b> រួចរាល់!",
                    parse_mode="HTML",
                )
        return

    if data.startswith("spname:"):
        _, sp_id, mid = data.split(":", 2)
        _CHAT_STATES[chat_id] = f"await_rename_speaker:{sp_id}:{mid}"
        await query.message.reply_text("✍️ សូមវាយឈ្មោះថ្មីរបស់អ្នកនិយាយនេះផ្ញើមកឥឡូវនេះ៖")
        return

    if data.startswith("acts:"):
        mid = data.split(":", 1)[1]
        m = database.get_meeting(mid)
        items = (m and m.get("action_items")) or []
        if not items:
            await query.message.reply_text("មិនមានតារាងភារកិច្ចសម្រាប់របាយការណ៍នេះទេ។")
            return
        lines = ["✅ <b>តារាងភារកិច្ចត្រូវអនុវត្តបន្ត៖</b>\n"]
        for i, a in enumerate(items, 1):
            st = "☑️" if a.get("status") == "done" else "⬜"
            lines.append(f"{i}. {st} <b>{html.escape(a.get('task', ''))}</b>\n   👤 {html.escape(a.get('owner') or '—')} | 📅 {html.escape(a.get('deadline') or '—')}")
        await query.message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    if data.startswith("del:"):
        mid = data.split(":", 1)[1]
        database.delete_meeting(mid)
        await query.edit_message_text("🗑️ បានលុបរបាយការណ៍នេះរួចរាល់!")
        return


def _build_large_file_bridge_reply(display_name: str, file_size: int, chat_id: int) -> tuple:
    mb_str = f"{file_size / (1024 * 1024):.1f} MB" if file_size else ">20 MB"
    pub_url = tunnel.tunnel_manager.public_url or database.get_setting("public_url", "")
    clean_title = Path(display_name).stem[:80]
    bridge_url = ""
    kb = None
    if pub_url.startswith("https://"):
        bridge_url = f"{pub_url}/?view=upload&chat_id={chat_id}&title={quote(clean_title)}"
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("🚀 បើកផ្ទាំង Upload គ្មានដែនកំណត់ (∞ MB / ∞ ម៉ោង)", web_app=WebAppInfo(url=bridge_url))],
            ]
        )
    text = (
        f"📦 ឯកសារ <b>{html.escape(display_name)}</b> មានទំហំ <b>{mb_str}</b> (លើសដែនកំណត់ <b>20 MB</b> របស់ Telegram Cloud ធម្មតា)។\n\n"
        "🔥 <b>វិធីដោះសោ 2,000 MB (2 GB) ដោយស្វ័យប្រវត្តិក្នុង Bot នេះ (ឥតគិតថ្លៃ ១០០%)៖</b>\n"
        "• ចូល https://my.telegram.org/apps (យក <code>api_id</code> &amp; <code>api_hash</code> ឥតគិតថ្លៃ ៣០ វិនាទី) រួចបញ្ចូលក្នុង <b>Settings → Telegram Bot 2GB</b> → បង Forward Voice 74MB ឬ 500MB មកទីនេះ Bot នឹងទាញយក &amp; បង្កើតរបាយការណ៍ស្វ័យប្រវត្តិភ្លាមៗ!\n\n"
        "💡 <b>ឬប្រើភ្លាមៗឥឡូវនេះ (សម្រាប់ឯកសារនេះ)៖</b>\n"
        "១. លើ Telegram កុំព្យូទ័រ៖ ចុច <b>Right-Click → Save As...</b> លើ Voice នេះទុកក្នុងម៉ាស៊ីន\n"
        "២. ចុចប៊ូតុង <b>«🚀 បើកផ្ទាំង Upload គ្មានដែនកំណត់»</b> ខាងក្រោម ដើម្បី Upload ចូល → កម្មវិធីនឹងផ្ញើ Word &amp; PDF ត្រឡប់ចូល Telegram នេះវិញស្វ័យប្រវត្តិ!\n"
        "<i>(ចំណាំ៖ សម្លេង Voice / MP3 ទំហំក្រោម 20 MB បង Forward មក Bot នឹងរៀបចំរបាយការណ៍ស្វ័យប្រវត្តិភ្លាមៗស្រាប់!)</i>"
        + (f"\n\n🔗 Link Upload ផ្ទាល់៖ {html.escape(bridge_url)}" if bridge_url else "")
    )
    return text, kb


async def _execute_session_report(
    bot,
    chat_id: int,
    sid: str,
    req_mode: str = "all",
    reply_to_message=None,
) -> None:
    if sid in _SESSION_RUNNING:
        return
    _SESSION_RUNNING.add(sid)
    try:
        sess = database.get_tg_session(sid)
        if not sess or not sess.get("clips"):
            if reply_to_message:
                await reply_to_message.reply_text("⚠️ មិនទាន់មានសម្លេងក្នុងកញ្ចប់ទេ! សូមថត ឬ Forward សម្លេងចូលជាមុនសិន។")
            return

        mtype = sess["meeting_type"] or "meeting"
        t_km = config.MEETING_TYPES.get(mtype, config.MEETING_TYPES["meeting"])["km"]
        mode_labels = {
            "brief": "⚡ របាយការណ៍សង្ខេបខ្លី",
            "summary": "✨ របាយការណ៍សង្ខេប",
            "full": "📄 របាយការណ៍ពេញលេញ",
            "all": "🚀 របាយការណ៍ទាំង ៣ កម្រិត",
        }
        clip_count = len(sess["clips"])
        progress_html = (
            f"⏳ កំពុងផ្ទេរសម្លេងទាំង <b>{clip_count} ឯកសារ</b> ចូលកម្មវិធី និងរៀបចំ <b>{mode_labels.get(req_mode, req_mode)}</b> ({html.escape(t_km)})...\n"
            "🔒 <i>ប្រើម៉ាស៊ីន Acoustic Lock ការពារមិនឱ្យប្រឌិតពាក្យ — រួចរាល់នឹងផ្ញើ Word &amp; PDF មកភ្លាមៗ!</i>"
        )
        if reply_to_message:
            status_msg = await reply_to_message.reply_text(progress_html, parse_mode="HTML")
        else:
            status_msg = await bot.send_message(chat_id=chat_id, text=progress_html, parse_mode="HTML")

        try:
            finished = None
            if sess.get("meeting_id"):
                existing = database.get_meeting(sess["meeting_id"])
                if existing and existing.get("status") == "completed":
                    if existing.get("meeting_type") != mtype:
                        database.update_meeting(existing["id"], meeting_type=mtype)
                        finished = await asyncio.to_thread(ai_engine.synthesize_official_report, existing["id"])
                    else:
                        finished = existing

            if not finished:
                first_name = Path(sess["clips"][0].get("file_name") or "").stem
                auto_title = first_name if (first_name and not first_name.startswith("Voice_")) else f"{t_km}តាម Telegram ({database.now_iso()})"
                title = sess.get("title") or auto_title
                meeting = database.create_meeting(
                    title=title,
                    meeting_type=mtype,
                    source="telegram",
                    telegram_chat_id=str(chat_id),
                    status="processing",
                )
                clip_paths = [c["file_path"] for c in sess["clips"]]
                merged_path = str(database.DATA_DIR / "uploads" / f"{meeting['id']}_merged.mp3")
                final_audio, est_dur = await asyncio.to_thread(audio_processor.merge_audio_files, clip_paths, merged_path)
                if not est_dur or est_dur <= 0:
                    est_dur = await asyncio.to_thread(audio_processor.get_audio_duration, final_audio)
                database.update_meeting(
                    meeting["id"],
                    audio_path=final_audio,
                    duration_seconds=est_dur,
                    progress=5,
                    progress_message="កំពុងបំបែកសម្លេងជាផ្នែកៗ...",
                )
                ev_loop = asyncio.get_running_loop()
                last_tg_pct = [-1]

                def _tg_progress(pct: int, msg_text: str) -> None:
                    if pct - last_tg_pct[0] < 8 and pct < 90:
                        return
                    last_tg_pct[0] = pct
                    html_txt = (
                        f"⏳ <b>កំពុងរៀបចំរបាយការណ៍៖ {pct}%</b> ({html.escape(t_km)})\n"
                        f"📌 {html.escape(msg_text)}\n"
                        "🔒 <i>រួចរាល់នឹងផ្ញើ Word &amp; PDF ជូនភ្លាមៗ!</i>"
                    )

                    async def _do_edit() -> None:
                        try:
                            await status_msg.edit_text(html_txt, parse_mode="HTML")
                        except Exception:
                            pass

                    try:
                        ev_loop.call_soon_threadsafe(ev_loop.create_task, _do_edit())
                    except Exception:
                        pass

                finished = await asyncio.to_thread(_process_telegram_audio_sync, meeting["id"], final_audio, _tg_progress)
                database.update_tg_session(sid, status="completed", meeting_id=finished["id"])
                _AUTO_PROCESS_PAUSED.discard(sid)

            if req_mode == "brief":
                body = finished.get("brief_report") or finished.get("summary_report") or ""
                send_modes = ["brief"]
            elif req_mode == "summary":
                body = finished.get("summary_report") or ""
                send_modes = ["summary"]
            elif req_mode == "full":
                body = finished.get("full_report") or ""
                send_modes = ["full"]
            else:
                body = finished.get("brief_report") or finished.get("summary_report") or ""
                send_modes = ["brief", "summary", "full"]

            await status_msg.edit_text(
                f"✅ រួចរាល់ ១០០%! បានរក្សាទុកក្នុងកម្មវិធី Web App រួចរាល់ (សម្លេង {clip_count} ឯកសារ)\n\n{body[:3550]}",
                reply_markup=build_report_inline_keyboard(finished["id"]),
            )

            mode_km_map = {"brief": "សង្ខេបខ្លី", "summary": "សង្ខេប", "full": "ពេញលេញ"}
            for sm in send_modes:
                m_km = mode_km_map[sm]
                docx_path = await asyncio.to_thread(exporter.export_docx, finished, sm, False)
                with open(docx_path, "rb") as f:
                    await bot.send_document(
                        chat_id=chat_id,
                        document=f,
                        filename=docx_path.name,
                        caption=f"📄 Word (.docx) — {m_km} | {finished['title']}",
                    )
                try:
                    pdf_path = await asyncio.to_thread(exporter.export_pdf, finished, sm, False)
                    with open(pdf_path, "rb") as f:
                        await bot.send_document(
                            chat_id=chat_id,
                            document=f,
                            filename=pdf_path.name,
                            caption=f"📕 PDF — {m_km} | {finished['title']}",
                        )
                except Exception as pdf_exc:
                    logger.warning("PDF skipped: %s", pdf_exc)
        except Exception as exc:
            logger.exception("Multi-clip Telegram generation error")
            await status_msg.edit_text(f"❌ មានបញ្ហាក្នុងការបង្កើតរបាយការណ៍៖ {exc}")
    finally:
        _SESSION_RUNNING.discard(sid)


async def _schedule_auto_process(bot, chat_id: int, sid: str, delay_sec: float = 8.0) -> None:
    """Smart debounce: if user forwards 1 or 10 Voice/MP3 files, waits 8s after the LAST file then auto-transfers & generates!"""
    if sid in _AUTO_PROCESS_PAUSED:
        return
    old = _AUTO_PROCESS_TASKS.pop(sid, None)
    if old and not old.done():
        old.cancel()

    async def _runner() -> None:
        try:
            await asyncio.sleep(delay_sec)
            if sid in _AUTO_PROCESS_PAUSED or sid in _SESSION_RUNNING:
                return
            sess = database.get_tg_session(sid)
            if not sess or sess.get("status") != "collecting" or not sess.get("clips"):
                return
            await _execute_session_report(bot, chat_id, sid, req_mode="all", reply_to_message=None)
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception("Auto-process Telegram session failed")
        finally:
            _AUTO_PROCESS_TASKS.pop(sid, None)

    _AUTO_PROCESS_TASKS[sid] = asyncio.create_task(_runner())


async def handle_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles UNLIMITED forwarded OR newly recorded Voice, Audio (MP3/M4A/WAV/OGG), Video, Video Note,
    and Audio/Video Documents:
    - Files <= 20MB: Downloads immediately, groups multi-forwards, and AUTOMATICALLY transfers into the Web App
      to generate ALL 3 official reports + Word & PDF after 8s (zero clicks needed)!
    - Files > 20MB: Immediately launches the 1-Tap Unlimited Smart Upload Bridge (?view=upload&chat_id=...)
      which uploads unlimited GBs into Web App and automatically sends finished Word & PDF back to Telegram!
    """
    if not await _require_tg_auth(update):
        return
    bot_manager.record_chat(update.effective_chat)
    msg = update.effective_message
    chat_id = update.effective_chat.id

    media_obj = None
    ext = ".ogg"
    display_name = "សម្លេងថត"
    caption_title = (msg.caption or "").strip()

    if msg.voice:
        media_obj = msg.voice
        ext = ".ogg"
        display_name = f"Voice_{msg.message_id}.ogg"
    elif msg.audio:
        media_obj = msg.audio
        orig = msg.audio.file_name or msg.audio.title or f"Audio_{msg.message_id}.mp3"
        ext = Path(orig).suffix.lower() or ".mp3"
        display_name = orig
    elif msg.video:
        media_obj = msg.video
        orig = msg.video.file_name or f"Video_{msg.message_id}.mp4"
        ext = Path(orig).suffix.lower() or ".mp4"
        display_name = orig
    elif msg.video_note:
        media_obj = msg.video_note
        ext = ".mp4"
        display_name = f"VideoNote_{msg.message_id}.mp4"
    elif msg.document:
        doc = msg.document
        orig = doc.file_name or f"File_{msg.message_id}"
        suf = Path(orig).suffix.lower()
        mime = (doc.mime_type or "").lower()
        is_media = (
            suf in AUDIO_VIDEO_EXTS
            or mime.startswith("audio/")
            or mime.startswith("video/")
            or mime in ("application/ogg", "application/octet-stream")
        )
        if not is_media:
            await msg.reply_text(
                f"⚠️ ឯកសារ <code>{html.escape(orig)}</code> ({html.escape(mime or 'unknown')}) មិនមែនជាឯកសារសម្លេង/វីដេអូទេ។ "
                "សូម Forward ឬផ្ញើសារសម្លេង (Voice/MP3/M4A/WAV/OGG/MP4)!",
                parse_mode="HTML",
            )
            return
        media_obj = doc
        ext = suf or (".mp3" if "mpeg" in mime else ".m4a" if "mp4" in mime else ".ogg")
        display_name = orig
    else:
        return

    file_size = int(getattr(media_obj, "file_size", 0) or 0)
    logger.info("Telegram received media from chat=%s name=%s size=%s", chat_id, display_name, file_size)

    is_large = bool(file_size and file_size >= TELEGRAM_MAX_DOWNLOAD_BYTES)
    settings_now = config.get_effective_settings()
    has_mtproto = bool(
        (settings_now.get("telegram_api_id") or "").strip().isdigit()
        and (settings_now.get("telegram_api_hash") or "").strip()
    )

    if is_large and not has_mtproto:
        text_msg, kb = _build_large_file_bridge_reply(display_name, file_size, chat_id)
        await msg.reply_text(text_msg, parse_mode="HTML", reply_markup=kb)
        return

    async with _get_chat_lock(chat_id):
        dl_notice = None
        try:
            mtype = _CHAT_MODES.get(chat_id, "meeting")
            sess = database.get_or_create_tg_session(chat_id, meeting_type=mtype, is_live=False)
            if caption_title and not sess.get("title"):
                sess = database.update_tg_session(sess["session_id"], title=caption_title)

            clip_dir = database.DATA_DIR / "uploads" / "tg_sessions" / sess["session_id"]
            clip_dir.mkdir(parents=True, exist_ok=True)
            clip_path = clip_dir / f"clip_{len(sess['clips']) + 1:03d}_{msg.message_id}{ext}"

            if is_large and has_mtproto:
                mb_str = f"{file_size / (1024 * 1024):.1f} MB"
                dl_notice = await msg.reply_text(
                    f"⬇️ <b>កំពុងទាញយកសម្លេងធំ {html.escape(display_name)} ({mb_str}) ពី Telegram ដោយស្វ័យប្រវត្តិ (MTProto ∞ GB)...</b>",
                    parse_mode="HTML",
                )
                ok_mt = await _download_large_media_mtproto(
                    chat_id,
                    msg.message_id,
                    clip_path,
                    bot_file_id=getattr(media_obj, "file_id", "") or "",
                    status_msg=dl_notice,
                    display_name=display_name,
                )
                if not ok_mt:
                    if dl_notice:
                        try:
                            await dl_notice.delete()
                        except Exception:
                            pass
                    text_msg, kb = _build_large_file_bridge_reply(display_name, file_size, chat_id)
                    await msg.reply_text(text_msg, parse_mode="HTML", reply_markup=kb)
                    return
                if dl_notice:
                    try:
                        await dl_notice.delete()
                    except Exception:
                        pass
            else:
                tg_file = await media_obj.get_file()
                await tg_file.download_to_drive(custom_path=str(clip_path))

            dur = float(getattr(media_obj, "duration", 0) or 0)
            if dur <= 0:
                dur = await asyncio.to_thread(audio_processor.get_audio_duration, str(clip_path))

            sess = database.add_tg_session_clip(sess["session_id"], str(clip_path), display_name, dur)
            card_text = build_session_card_text(sess)
            card_kb = build_session_keyboard(sess["session_id"], sess["meeting_type"], has_clips=True)

            # Delete old control card if exists and send fresh card at the bottom so buttons are ALWAYS right in front of the user!
            old_mid = int(sess.get("control_message_id") or 0)
            if old_mid:
                try:
                    await context.bot.delete_message(chat_id=chat_id, message_id=old_mid)
                except Exception:
                    pass

            sent = await msg.reply_text(card_text, parse_mode="HTML", reply_markup=card_kb)
            database.update_tg_session(sess["session_id"], control_message_id=sent.message_id)

            # Automatically transfer to Web App & generate 3-tier reports after 8s if no more clips forwarded!
            await _schedule_auto_process(context.bot, chat_id, sess["session_id"], delay_sec=8.0)
        except Exception as exc:
            if "file is too big" in str(exc).lower():
                text_msg, kb = _build_large_file_bridge_reply(display_name, file_size, chat_id)
                await msg.reply_text(text_msg, parse_mode="HTML", reply_markup=kb)
                return
            logger.exception("Error receiving Telegram media")
            await msg.reply_text(f"❌ មានបញ្ហាក្នុងការទទួលសម្លេង៖ {exc}")


def _process_telegram_audio_sync(meeting_id: str, file_path: str, progress_cb=None) -> dict:
    settings = config.get_effective_settings()
    chunk_min = int(settings.get("upload_chunk_minutes", "10") or "10")
    chunk_dir = database.DATA_DIR / "chunks" / meeting_id
    est_dur = audio_processor.get_audio_duration(file_path)
    if est_dur > 0:
        database.update_meeting(
            meeting_id,
            duration_seconds=est_dur,
            progress=8,
            progress_message="កំពុងបំបែកសម្លេងជាផ្នែកៗ...",
        )
    if progress_cb:
        progress_cb(8, f"កំពុងបំបែកសម្លេង ({audio_processor.format_duration_km(est_dur)}) ជាផ្នែកៗ...")
    chunks, total_dur = audio_processor.split_audio_to_chunks(file_path, str(chunk_dir), chunk_minutes=chunk_min)

    database.update_meeting(
        meeting_id,
        duration_seconds=total_dur,
        total_chunks=len(chunks),
        processed_chunks=0,
        progress=15,
        progress_message=f"កំពុងស្តាប់សម្លេងខ្មែរ-អង់គ្លេស (0/{len(chunks)} ផ្នែក)...",
    )
    if progress_cb:
        progress_cb(15, f"កំពុងស្តាប់សម្លេង (0/{len(chunks)} ផ្នែក)...")
    meeting = database.get_meeting(meeting_id)
    mtype = meeting["meeting_type"]
    total_chunks = len(chunks)
    done_count = 0
    progress_lock = threading.Lock()

    work = []
    for ch in chunks:
        cid = database.add_chunk(
            meeting_id,
            ch["chunk_index"],
            ch["file_path"],
            ch["start_sec"],
            ch["duration_sec"],
            status="pending",
        )
        work.append({**ch, "cid": cid})

    def _run_one(item: Dict) -> None:
        nonlocal done_count
        database.update_chunk(item["cid"], status="processing")
        res = ai_engine.transcribe_audio_chunk(
            item["file_path"],
            meeting_type=mtype,
            start_sec=item["start_sec"],
            duration_sec=float(item.get("duration_sec") or 0.0),
        )
        database.update_chunk(
            item["cid"],
            status="done",
            transcript_segments=res["segments"],
            chunk_summary=res["chunk_summary"],
        )
        if res["speakers"]:
            database.upsert_speakers(meeting_id, res["speakers"])
        with progress_lock:
            done_count += 1
            pct = 15 + int((done_count / max(1, total_chunks)) * 70)
            msg_txt = f"កំពុងស្តាប់សម្លេង ({done_count}/{total_chunks} ផ្នែក)..."
            database.update_meeting(
                meeting_id,
                processed_chunks=done_count,
                progress=pct,
                progress_message=msg_txt,
            )
            if progress_cb:
                progress_cb(pct, msg_txt)

    if work:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(2, len(work))) as pool:
            futs = [pool.submit(_run_one, item) for item in work]
            for fut in concurrent.futures.as_completed(futs):
                fut.result()

    if progress_cb:
        progress_cb(90, "កំពុងសំយោគរបាយការណ៍ផ្លូវការ ៣ កម្រិត + Word & PDF...")
    return ai_engine.synthesize_official_report(meeting_id)


async def detect_recent_chats() -> List[Dict[str, str]]:
    chats = dict(bot_manager.recent_chats)
    settings = config.get_effective_settings()
    token = settings.get("telegram_bot_token", "").strip()
    if token and not bot_manager.running:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.get(f"https://api.telegram.org/bot{token}/getUpdates")
                if r.status_code == 200:
                    for upd in r.json().get("result", []):
                        msg = upd.get("message") or upd.get("channel_post") or {}
                        ch = msg.get("chat")
                        if ch and ch.get("id"):
                            cid = str(ch["id"])
                            title = ch.get("title") or ch.get("first_name") or ch.get("username") or cid
                            chats[cid] = {"chat_id": cid, "title": title, "type": ch.get("type", "private")}
        except Exception:
            pass
    return list(chats.values())


async def send_test_message(chat_id: Optional[str] = None) -> Dict[str, object]:
    settings = config.get_effective_settings()
    token = settings.get("telegram_bot_token", "").strip()
    target = (chat_id or settings.get("telegram_default_chat_id") or "").strip()
    if not token:
        raise ValueError("សូមបញ្ចូល Telegram Bot Token ជាមុនសិន!")
    if not target:
        raise ValueError("សូមចុច /start លើ Bot របស់បងជាមុនសិន រួចចុច «រក Chat ID ស្វ័យប្រវត្តិ»!")

    async with httpx.AsyncClient(timeout=20.0) as client:
        r = await client.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": target,
                "text": "✅ ការភ្ជាប់ Telegram Bot Report Meeting ជោគជ័យ ១០០%!",
            },
        )
        if r.status_code != 200:
            raise RuntimeError(f"Telegram Error: {r.text}")
    return {"ok": True, "chat_id": target}


async def send_report_to_telegram(
    meeting_id: str,
    chat_id: Optional[str] = None,
    mode: str = "full",
    include_transcript: bool = False,
) -> Dict[str, object]:
    settings = config.get_effective_settings()
    token = settings.get("telegram_bot_token", "").strip()
    target_chat = (chat_id or settings.get("telegram_default_chat_id") or "").strip()

    if not token:
        raise ValueError("សូមបញ្ចូល Telegram Bot Token នៅក្នុងផ្ទាំង Settings ជាមុនសិន។")
    if not target_chat:
        raise ValueError("សូមបញ្ចូល Telegram Chat ID ជាមុនសិន។")

    meeting = database.get_meeting(meeting_id)
    if not meeting:
        raise ValueError("រកមិនឃើញកិច្ចប្រជុំនេះទេ។")

    docx_path = await asyncio.to_thread(exporter.export_docx, meeting, mode, include_transcript)
    pdf_path: Optional[Path] = None
    try:
        pdf_path = await asyncio.to_thread(exporter.export_pdf, meeting, mode, include_transcript)
    except Exception as exc:
        logger.warning("PDF generation failed before Telegram send: %s", exc)

    api_base = f"https://api.telegram.org/bot{token}"
    if mode == "brief":
        body_text = meeting.get("brief_report") or meeting.get("summary_report") or meeting["title"]
    else:
        body_text = meeting.get("summary_report") or meeting["title"]

    async with httpx.AsyncClient(timeout=120.0) as client:
        r_msg = await client.post(
            f"{api_base}/sendMessage",
            json={"chat_id": target_chat, "text": body_text[:3800]},
        )
        if r_msg.status_code != 200:
            raise RuntimeError(f"Telegram sendMessage failed: {r_msg.text}")

        with open(docx_path, "rb") as f:
            r_doc = await client.post(
                f"{api_base}/sendDocument",
                data={"chat_id": target_chat, "caption": f"📄 {meeting['title']} (Word .docx)"},
                files={"document": (docx_path.name, f, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            )
            if r_doc.status_code != 200:
                raise RuntimeError(f"Telegram sendDocument (DOCX) failed: {r_doc.text}")

        if pdf_path and pdf_path.exists():
            with open(pdf_path, "rb") as f:
                await client.post(
                    f"{api_base}/sendDocument",
                    data={"chat_id": target_chat, "caption": f"📕 {meeting['title']} (PDF)"},
                    files={"document": (pdf_path.name, f, "application/pdf")},
                )

    return {"ok": True, "chat_id": target_chat, "docx": docx_path.name, "pdf": pdf_path.name if pdf_path else None}


async def backup_audio_to_telegram(
    audio_path: str,
    title: str = "សម្លេងកិច្ចប្រជុំ",
    duration_seconds: float = 0.0,
    chat_id: Optional[str] = None,
) -> Dict[str, object]:
    """
    Permanent Zero-Loss Cloud Audio Archive:
    Automatically sends every recorded/uploaded meeting audio to the owner's Telegram Bot chat
    so it can be played and downloaded ANYTIME, ANYWHERE — even if Render Free restarts!
    """
    src = Path(audio_path)
    if not src.is_file() or src.stat().st_size < 500:
        return {"ok": False, "reason": "file_missing"}

    settings = config.get_effective_settings()
    token = (settings.get("telegram_bot_token") or "").strip()
    target_chat = (chat_id or settings.get("telegram_default_chat_id") or "").strip()
    if not token or not target_chat:
        return {"ok": False, "reason": "telegram_not_configured"}

    size_mb = src.stat().st_size / (1024 * 1024)
    dur_txt = audio_processor.format_duration_km(duration_seconds) if duration_seconds > 0 else "—"
    caption = (
        f"💾 រក្សាទុកសម្លេងដើមអចិន្ត្រៃយ៍ (Permanent Audio Backup)\n"
        f"📋 {title[:180]}\n"
        f"⏱️ រយៈពេល៖ {dur_txt} • ទំហំ៖ {size_mb:.2f} MB\n"
        f"🎧 បងអាចចុចស្តាប់ ឬទាញយកសម្លេងដើមនេះបានគ្រប់ពេលវេលា!"
    )

    # Fast Bot API sendAudio for files <= 48 MB
    if src.stat().st_size <= 48 * 1024 * 1024:
        api_base = f"https://api.telegram.org/bot{token}"
        async with httpx.AsyncClient(timeout=180.0) as client:
            with src.open("rb") as f:
                r = await client.post(
                    f"{api_base}/sendAudio",
                    data={
                        "chat_id": target_chat,
                        "caption": caption,
                        "title": title[:60],
                        "duration": str(int(max(0, duration_seconds))),
                    },
                    files={"audio": (src.name, f, "audio/mpeg")},
                )
            if r.status_code == 200:
                return {"ok": True, "chat_id": target_chat, "method": "bot_api", "size_mb": round(size_mb, 2)}
            logger.warning("Telegram sendAudio backup failed (%s): %s", r.status_code, r.text[:200])
            return {"ok": False, "reason": f"http_{r.status_code}"}

    # Large file > 48 MB: use Telethon MTProto (supports up to 2 GB!) if configured
    api_id_str = (settings.get("telegram_api_id") or "").strip()
    api_hash = (settings.get("telegram_api_hash") or "").strip()
    if api_id_str.isdigit() and api_hash:
        try:
            from telethon import TelegramClient

            sess_dir = database.DATA_DIR / "uploads" / "tg_sessions"
            sess_dir.mkdir(parents=True, exist_ok=True)
            sess_path = str(sess_dir / "bot_backup_mtproto")
            tc = TelegramClient(sess_path, int(api_id_str), api_hash)
            await tc.start(bot_token=token)
            try:
                peer = int(target_chat) if target_chat.lstrip("-").isdigit() else target_chat
                await tc.send_file(peer, str(src), caption=caption)
                return {"ok": True, "chat_id": target_chat, "method": "mtproto", "size_mb": round(size_mb, 2)}
            finally:
                await tc.disconnect()
        except Exception as exc:
            logger.warning("MTProto large audio backup failed: %s", exc)
            return {"ok": False, "reason": str(exc)}

    return {"ok": False, "reason": "file_over_48mb_no_mtproto"}
