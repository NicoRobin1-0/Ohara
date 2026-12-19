import re
from typing import Literal

Lang = Literal["my", "en"]

_MYANMAR_RE = re.compile(r"[\u1000-\u109F]")


def detect_language(text: str | None, fallback: Lang = "en") -> Lang:
    """Detect whether text primarily uses Myanmar script or English."""
    if not text or not text.strip():
        return fallback
    myanmar_chars = len(_MYANMAR_RE.findall(text))
    # Count ASCII letters to avoid treating numbers/emojis alone as English
    latin_chars = len(re.findall(r"[A-Za-z]", text))
    if myanmar_chars > 0 and myanmar_chars >= latin_chars:
        return "my"
    if latin_chars > 0:
        return "en"
    return fallback


MESSAGES = {
    "start": {
        "my": (
            "မင်္ဂလာပါ {name}!\n"
            "သင့် User ID: `{user_id}`\n\n"
            "မြန်မာလိုမေးရင် မြန်မာလို၊ English လိုမေးရင် English လို ပြန်ဖြေပေးပါမယ်။\n"
            "အသုံးပြုနိုင်တဲ့ Command များကို ကြည့်ရန် `/help` ကို နှိပ်ပါ။"
        ),
        "en": (
            "Hello {name}!\n"
            "Your User ID: `{user_id}`\n\n"
            "Ask in English and I'll reply in English; ask in Myanmar and I'll reply in Myanmar.\n"
            "Use `/help` to see all available commands."
        ),
    },
    "help": {
        "my": (
            "📌 **ရရှိနိုင်သော Command များ**\n"
            "• `/start` or `/menu` — ပင်မမီနူး\n"
            "• `/image <prompt>` — ပုံထုတ်ရန်\n"
            "• `/video <prompt>` — ဗီဒီယိုထုတ်ရန် (Premium)\n"
            "• `/plans` — Free vs Premium အစီအစဉ်များ\n"
            "• `/quota` — လက်ကျန် အသုံးပြုမှု\n"
            "• `/newchat` — ဆွေးနွေးမှုမှတ်တမ်း ရှင်းလင်းရန်"
        ),
        "en": (
            "📌 **Available Commands**\n"
            "• `/start` or `/menu` — Main menu\n"
            "• `/image <prompt>` — Generate an image\n"
            "• `/video <prompt>` — Generate a video (Premium)\n"
            "• `/plans` — Free vs Premium plans\n"
            "• `/quota` — Check your usage\n"
            "• `/newchat` — Clear conversation memory"
        ),
    },
    "newchat": {
        "my": "✅ ဆွေးနွေးမှု မှတ်တမ်းအသစ် စတင်လိုက်ပါပြီ။",
        "en": "✅ Conversation memory cleared. Starting a fresh chat!",
    },
    "missing_prompt_image": {
        "my": "ပုံထုတ်လိုသော စာသား (prompt) ထည့်ပေးပါ။\nဥပမာ — `/image sunset over Yangon river, cinematic`",
        "en": "Please provide a prompt.\nExample: `/image sunset over Yangon river, cinematic`",
    },
    "missing_prompt_video": {
        "my": "ဗီဒီယိုထုတ်လိုသော စာသား (prompt) ထည့်ပေးပါ။\nဥပမာ — `/video a futuristic city at night, slow drone shot`",
        "en": "Please provide a prompt.\nExample: `/video a futuristic city at night, slow drone shot`",
    },
    "generic_error": {
        "my": "⚠️ လုပ်ဆောင်နေစဉ် ခေတ္တအမှားအယွင်း ဖြစ်သွားပါသည်။ ခဏနေမှ ထပ်စမ်းကြည့်ပါ။",
        "en": "⚠️ Something went wrong while processing your request. Please try again shortly.",
    },
}


def msg(key: str, lang: Lang, **kwargs) -> str:
    template = MESSAGES[key][lang]
    return template.format(**kwargs) if kwargs else template
from typing import Any
from i18n import Lang, detect_language


def build_language_instruction(lang: Lang) -> str:
    if lang == "my":
        return (
            "Respond strictly in clear, natural Myanmar (Burmese) script. "
            "Keep code blocks, commands, and technical identifiers accurate."
        )
    return (
        "Respond strictly in clear, natural English. "
        "Keep code blocks, commands, and technical identifiers accurate."
    )


class AIEngine:
    def __init__(self, cfg: Any, db: Any) -> None:
        self.cfg = cfg
        self.db = db
        # Initialize your HTTP/SDK client here (e.g. httpx.AsyncClient)

    async def aclose(self) -> None:
        # Cleanly close async clients on shutdown
        pass

    async def generate_text(self, user_id: int, user_text: str) -> tuple[str, Lang]:
        lang = detect_language(user_text, fallback="en")
        lang_rule = build_language_instruction(lang)

        # Load recent conversation history for `user_id` from `self.db` if needed
        # Pass `lang_rule` as part of system instructions to your LLM API
        _ = (user_id, lang_rule)

        # Replace below with your actual LLM call:
        reply_text = await self._call_llm(user_id=user_id, prompt=user_text, system_rule=lang_rule)
        return reply_text, lang

    async def _call_llm(self, user_id: int, prompt: str, system_rule: str) -> str:
        raise NotImplementedError("Connect your LLM provider call here.")

    # Keep image & video generation methods intact as originally configured
    async def generate_image(self, user_id: int, prompt: str, lang: Lang) -> Any:
        raise NotImplementedError("Keep your existing image generation logic here.")

    async def generate_video(self, user_id: int, prompt: str, lang: Lang) -> Any:
        raise NotImplementedError("Keep your existing video generation logic here.")
from dataclasses import dataclass
import logging
from typing import Callable, Awaitable

from telegram import BotCommand, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from i18n import detect_language, msg

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("Boss1kBot")


@dataclass
class Services:
    cfg: object
    db: object
    ai: object


def _get_services(context: ContextTypes.DEFAULT_TYPE) -> Services:
    return context.application.bot_data["svc"]


async def _reply(update: Update, text: str, parse_mode: str | None = ParseMode.MARKDOWN) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(text, parse_mode=parse_mode)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    raw_text = update.effective_message.text if update.effective_message else ""
    # Default to Myanmar if user used Myanmar in message, otherwise English
    lang = detect_language(raw_text, fallback="en")
    await _reply(
        update,
        msg("start", lang, name=user.first_name or "User", user_id=user.id),
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    raw_text = update.effective_message.text if update.effective_message else ""
    lang = detect_language(raw_text, fallback="en")
    await _reply(update, msg("help", lang))


async def cmd_newchat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    svc = _get_services(context)
    raw_text = update.effective_message.text if update.effective_message else ""
    lang = detect_language(raw_text, fallback="en")

    if hasattr(svc.db, "clear_history"):
        svc.db.clear_history(user.id)
    await _reply(update, msg("newchat", lang))


async def cmd_image(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.effective_message:
        return
    prompt = " ".join(context.args).strip() if context.args else ""
    lang = detect_language(prompt or update.effective_message.text, fallback="en")
    if not prompt:
        await _reply(update, msg("missing_prompt_image", lang))
        return

    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.UPLOAD_PHOTO)
    svc = _get_services(context)
    # Keep your existing image generation flow here
    await svc.ai.generate_image(user_id=user.id, prompt=prompt, lang=lang)


async def cmd_video(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.effective_message:
        return
    prompt = " ".join(context.args).strip() if context.args else ""
    lang = detect_language(prompt or update.effective_message.text, fallback="en")
    if not prompt:
        await _reply(update, msg("missing_prompt_video", lang))
        return

    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.UPLOAD_VIDEO)
    svc = _get_services(context)
    # Keep your existing video generation flow here
    await svc.ai.generate_video(user_id=user.id, prompt=prompt, lang=lang)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    message = update.effective_message
    if not user or not message or not message.text:
        return

    user_text = message.text.strip()
    lang = detect_language(user_text, fallback="en")
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    svc = _get_services(context)
    reply_text, _ = await svc.ai.generate_text(user_id=user.id, user_text=user_text)
    await _reply(update, reply_text, parse_mode=None)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.exception("Unhandled error while processing update: %s", context.error)
    if isinstance(update, Update) and update.effective_message:
        text = update.effective_message.text or ""
        lang = detect_language(text, fallback="en")
        try:
            await update.effective_message.reply_text(msg("generic_error", lang))
        except Exception:
            pass


def _view_command(handler_fn: Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]]):
    return handler_fn


# Placeholder handlers for your existing views & admin commands
async def view_plans(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _reply(update, "Plans view")


async def view_quota(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _reply(update, "Quota view")


async def cmd_pending(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _reply(update, "Pending list")


async def cmd_approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _reply(update, "Approved")


async def cmd_reject(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _reply(update, "Rejected")


async def cmd_revoke(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _reply(update, "Revoked")


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()


async def post_init(app: Application) -> None:
    await app.bot.set_my_commands([
        BotCommand("start", "Start bot / စတင်ရန်"),
        BotCommand("menu", "Main menu"),
        BotCommand("image", "Generate an image"),
        BotCommand("video", "Generate a video (Premium)"),
        BotCommand("plans", "Free vs Premium"),
        BotCommand("quota", "My usage"),
        BotCommand("newchat", "Clear conversation memory"),
        BotCommand("help", "Help"),
    ])
    svc: Services = app.bot_data["svc"]
    log.info(
        "Boss1kBot started (admin=%s, llm=%s)",
        getattr(svc.cfg, "ADMIN_ID", None),
        getattr(svc.cfg, "LLM_MODEL", None),
    )


async def post_shutdown(app: Application) -> None:
    await app.bot_data["svc"].ai.aclose()


def main() -> None:
    from config import load_config
    from db import Database

    cfg = load_config()
    if not getattr(cfg, "BOT_TOKEN", None) or not getattr(cfg, "ADMIN_ID", None):
        raise RuntimeError("Missing BOT_TOKEN or ADMIN_ID in environment/config.")

    db = Database(cfg)
    db.init()

    app = (
        Application.builder()
        .token(cfg.BOT_TOKEN)
        .concurrent_updates(True)
        .connect_timeout(15).read_timeout(30).write_timeout(30).pool_timeout(15)
        .get_updates_connect_timeout(15).get_updates_read_timeout(30)
        .get_updates_write_timeout(30).get_updates_pool_timeout(15)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.bot_data["svc"] = Services(cfg=cfg, db=db, ai=AIEngine(cfg, db))

    private = filters.ChatType.PRIVATE
    admin = filters.User(user_id=cfg.ADMIN_ID) & private

    app.add_handler(CommandHandler(["start", "menu"], cmd_start, filters=private))
    app.add_handler(CommandHandler("help", cmd_help, filters=private))
    app.add_handler(CommandHandler("plans", _view_command(view_plans), filters=private))
    app.add_handler(CommandHandler("quota", _view_command(view_quota), filters=private))
    app.add_handler(CommandHandler("image", cmd_image, filters=private))
    app.add_handler(CommandHandler("video", cmd_video, filters=private))
    app.add_handler(CommandHandler("newchat", cmd_newchat, filters=private))
    app.add_handler(CommandHandler("pending", cmd_pending, filters=admin))
    app.add_handler(CommandHandler("approve", cmd_approve, filters=admin))
    app.add_handler(CommandHandler("reject", cmd_reject, filters=admin))
    app.add_handler(CommandHandler("revoke", cmd_revoke, filters=admin))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & private, on_text))
    app.add_error_handler(on_error)

    # bootstrap_retries=-1: keep retrying at startup if the phone has no signal yet.
    app.run_polling(
        allowed_updates=Update.ALL_TYPES, drop_pending_updates=True, bootstrap_retries=-1
    )


if __name__ == "__main__":
    main()

