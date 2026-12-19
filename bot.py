"""
bot.py - Telegram layer for Boss1kBot (python-telegram-bot v21+).

Run:  python bot.py

Flow summary
  /start, /menu       -> main inline menu
  Plans button        -> Free / Premium views
  Premium             -> payment instructions with [Transfer] [Done]
  Transfer            -> transfer details + confirmation prompt
  Done                -> payment recorded, user -> pending_verification,
                         admin gets [Approve] [Reject] buttons
  Admin               -> /pending /approve <id> /reject <id> /revoke <id>
"""
import asyncio
import html
import logging
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from telegram import (
    BotCommand,
    InlineKeyboardButton as Btn,
    InlineKeyboardMarkup as Markup,
    Update,
)
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, NetworkError, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import media_gen
from ai_engine import AIEngine, format_for_telegram
from config import Config, load_config
from database import Database

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)  # keeps the bot token out of logs
log = logging.getLogger("boss1k")

HTML = ParseMode.HTML


@dataclass
class Services:
    cfg: Config
    db: Database
    ai: AIEngine
    locks: defaultdict = field(default_factory=lambda: defaultdict(asyncio.Lock))


def svc(context: ContextTypes.DEFAULT_TYPE) -> Services:
    return context.application.bot_data["svc"]


def db_call(fn, *args):
    """Run a blocking SQLite call off the event loop."""
    return asyncio.to_thread(fn, *args)


# ====================================================================== utils
def esc(s) -> str:
    return html.escape(str(s or ""))


def fmt_duration(seconds: int) -> str:
    h, rem = divmod(max(0, int(seconds)), 3600)
    m = rem // 60
    return f"{h}h {m}m" if h else f"{m}m"


def split_text(text: str, limit: int = 3500) -> list[str]:
    chunks = []
    while len(text) > limit:
        cut = max(text.rfind("\n\n", 0, limit), text.rfind("\n", 0, limit), text.rfind(" ", 0, limit))
        if cut < limit // 2:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        chunks.append(text)
    return chunks


async def send_long(msg, text: str) -> None:
    """Send an AI reply: converted to HTML, split for Telegram's limit, plain-text fallback."""
    for chunk in split_text(text):
        try:
            await msg.reply_text(format_for_telegram(chunk), parse_mode=HTML)
        except BadRequest:
            await msg.reply_text(chunk)


async def safe_edit(query, text: str, markup: Markup | None = None) -> None:
    try:
        await query.edit_message_text(text, parse_mode=HTML, reply_markup=markup)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise


@asynccontextmanager
async def chat_action(chat, action=ChatAction.TYPING):
    """Keep the 'typing...' / 'uploading...' indicator alive during slow calls."""
    async def loop():
        while True:
            try:
                await chat.send_action(action)
            except TelegramError:
                pass
            await asyncio.sleep(4)

    task = asyncio.create_task(loop())
    try:
        yield
    finally:
        task.cancel()


async def ensure_user(update: Update, context) -> dict:
    u = update.effective_user
    return await db_call(svc(context).db.upsert_user, u.id, u.username, u.first_name)


# ================================================================= keyboards
def kb_home() -> Markup:
    return Markup([
        [Btn("🖼 Generate image", callback_data="menu:image"),
         Btn("🎬 Generate video", callback_data="menu:video")],
        [Btn("💎 Plans", callback_data="menu:plans"),
         Btn("📊 My quota", callback_data="menu:quota")],
        [Btn("🧹 New chat", callback_data="menu:reset")],
    ])


def kb_plans() -> Markup:
    return Markup([
        [Btn("🆓 Free plan", callback_data="plan:free"),
         Btn("💎 Premium plan", callback_data="plan:premium")],
        [Btn("⬅ Back", callback_data="menu:home")],
    ])


def kb_pay() -> Markup:
    return Markup([
        [Btn("💸 Transfer", callback_data="pay:transfer"),
         Btn("✅ Done", callback_data="pay:done")],
        [Btn("⬅ Back", callback_data="menu:plans")],
    ])


def kb_after_transfer() -> Markup:
    return Markup([
        [Btn("✅ Done, I've paid", callback_data="pay:done")],
        [Btn("⬅ Back", callback_data="plan:premium")],
    ])


def kb_upgrade() -> Markup:
    return Markup([[Btn("💎 Upgrade to Premium", callback_data="plan:premium")]])


def kb_admin(payment_id: int) -> Markup:
    return Markup([[
        Btn("✅ Approve", callback_data=f"adm:approve:{payment_id}"),
        Btn("❌ Reject", callback_data=f"adm:reject:{payment_id}"),
    ]])


# ======================================================================= views
# Each view returns (html_text, keyboard) so commands and buttons share them.
def plan_badge(user: dict) -> str:
    badge = "💎 Premium" if user["plan"] == "premium" else "🆓 Free"
    if user["status"] == "pending_verification":
        badge += " · ⏳ payment under review"
    return badge


def quota_line(q: dict) -> str:
    if q["limit"] is None:
        return f"Images today: {q['used']} used · unlimited"
    return (
        f"Images today: {q['used']}/{q['limit']} used · {q['remaining']} left "
        f"(resets in {fmt_duration(q['resets_in'])})"
    )


async def view_home(s: Services, user: dict):
    name = esc(user.get("first_name") or "there")
    text = (
        f"Hey {name} 👋 I'm <b>Boss1kBot</b>.\n"
        "Just message me to chat, or use the buttons for images and video.\n\n"
        f"Your plan: <b>{plan_badge(user)}</b>"
    )
    return text, kb_home()


async def view_plans(s: Services, user: dict):
    cfg = s.cfg
    prem_imgs = "unlimited" if cfg.PREMIUM_DAILY_IMAGES == 0 else f"{cfg.PREMIUM_DAILY_IMAGES}/day"
    text = (
        f"<b>Plans</b>\nCurrent: <b>{plan_badge(user)}</b>\n\n"
        f"🆓 <b>Free</b>\n• Unlimited chat\n• {cfg.FREE_DAILY_IMAGES} images per day\n• No video\n\n"
        f"💎 <b>Premium</b> · {esc(cfg.PREMIUM_PRICE_TEXT)}\n• Unlimited chat\n"
        f"• Images: {prem_imgs}\n• Video generation"
    )
    return text, kb_plans()


async def view_free(s: Services, user: dict):
    q = await db_call(s.db.get_quota, user["user_id"])
    extra = ""
    if user["plan"] == "premium":
        extra = "\n\nYou're on Premium right now. When it expires you'll move to Free automatically."
    text = (
        f"🆓 <b>Free plan</b>\n• Unlimited chat\n• {s.cfg.FREE_DAILY_IMAGES} images per day "
        f"(rolling 24h window)\n• Video is Premium-only\n\n{quota_line(q)}{extra}"
    )
    return text, Markup([[Btn("💎 See Premium", callback_data="plan:premium")],
                         [Btn("⬅ Back", callback_data="menu:plans")]])


async def view_premium(s: Services, user: dict):
    cfg = s.cfg
    if user["status"] == "pending_verification":
        return (
            "⏳ <b>Your payment is under review.</b>\n"
            "The admin has been notified and will approve you shortly.",
            Markup([[Btn("⬅ Back", callback_data="menu:plans")]]),
        )
    status = ""
    if user["plan"] == "premium" and user.get("premium_until"):
        left = user["premium_until"] - int(time.time())
        status = f"\n✅ You're Premium · {max(1, left // 86400)} day(s) left. Paying again extends it.\n"
    text = (
        f"💎 <b>Premium</b> · {esc(cfg.PREMIUM_PRICE_TEXT)}\n{status}\n"
        "<b>How to upgrade</b>\n"
        "1. Tap <b>Transfer</b> to see where to send the payment.\n"
        "2. Make the transfer.\n"
        "3. Tap <b>Done</b> and the admin will verify and activate Premium."
    )
    return text, kb_pay()


async def view_transfer(s: Services, user: dict):
    text = (
        f"💸 <b>Transfer details</b>\nAmount: <b>{esc(s.cfg.PREMIUM_PRICE_TEXT)}</b>\n\n"
        f"<pre>{esc(s.cfg.PAYMENT_DETAILS)}</pre>\n"
        f"Reference: <code>{user['user_id']}</code> (include this if you can)\n\n"
        "Once the transfer is sent, tap <b>Done</b>."
    )
    return text, kb_after_transfer()


async def view_quota(s: Services, user: dict):
    q = await db_call(s.db.get_quota, user["user_id"])
    video = "available ✅" if user["plan"] == "premium" else "Premium only 🔒"
    text = f"📊 <b>Your usage</b>\nPlan: {plan_badge(user)}\n{quota_line(q)}\nVideo: {video}"
    markup = kb_home() if user["plan"] == "premium" else Markup(
        [[Btn("💎 Upgrade", callback_data="plan:premium")], [Btn("⬅ Back", callback_data="menu:home")]]
    )
    return text, markup


# ================================================================= generation
def upgrade_text(q: dict) -> str:
    return (
        f"You've used all {q['limit']} of today's free images 🎨\n"
        f"Your quota refreshes in <b>{fmt_duration(q['resets_in'])}</b>.\n\n"
        "Want more? Premium unlocks extra images and video generation."
    )


async def do_image(update: Update, context, user: dict, prompt: str) -> None:
    s, msg = svc(context), update.effective_message
    uid = user["user_id"]
    prompt = prompt.strip()[:500]
    if not prompt:
        await msg.reply_text("Tell me what to draw, e.g. /image a lighthouse at sunset, watercolor")
        return
    lock = s.locks[uid]
    if lock.locked():
        await msg.reply_text("Still working on your previous request, one moment! ⏳")
        return
    async with lock:
        slot = await db_call(s.db.try_consume_image, uid)
        if not slot["allowed"]:
            await msg.reply_text(upgrade_text(slot), parse_mode=HTML, reply_markup=kb_upgrade())
            return
        try:
            async with chat_action(msg.chat, ChatAction.UPLOAD_PHOTO):
                img = await media_gen.generate_image(s.cfg, prompt)
            left = "unlimited" if slot["remaining"] is None else f"{slot['remaining']} left today"
            await msg.reply_photo(photo=img, caption=f"🎨 {prompt[:200]}\n({left})",
                                  read_timeout=60, write_timeout=60)
        except media_gen.MediaNotConfigured:
            await db_call(s.db.refund_image, uid)
            await msg.reply_text("Image generation isn't set up yet. The admin needs to configure it.")
        except (media_gen.MediaError, TelegramError) as e:
            log.warning("image failed for %s: %s", uid, e)
            await db_call(s.db.refund_image, uid)
            await msg.reply_text("That image didn't come through, and I've given your slot back. Try again in a moment?")


async def do_video(update: Update, context, user: dict, prompt: str) -> None:
    s, msg = svc(context), update.effective_message
    uid = user["user_id"]
    if user["plan"] != "premium":
        await msg.reply_text(
            "🎬 Video generation is a <b>Premium</b> feature.\nUpgrade to unlock it.",
            parse_mode=HTML, reply_markup=kb_upgrade(),
        )
        return
    prompt = prompt.strip()[:500]
    if not prompt:
        await msg.reply_text("Describe the video, e.g. /video a drone shot over a misty forest")
        return
    lock = s.locks[uid]
    if lock.locked():
        await msg.reply_text("Still working on your previous request, one moment! ⏳")
        return
    async with lock:
        note = await msg.reply_text("🎬 Rendering your video. This can take a few minutes...")
        try:
            async with chat_action(msg.chat, ChatAction.UPLOAD_VIDEO):
                video = await media_gen.generate_video(s.cfg, prompt)
                await msg.reply_video(video=video, caption=f"🎬 {prompt[:200]}",
                                      supports_streaming=True, read_timeout=180, write_timeout=180)
        except media_gen.MediaNotConfigured:
            await msg.reply_text("Video generation is enabled for your plan but the engine isn't connected yet. The admin has been told.")
            log.warning("Premium user %s requested video but VIDEO_PROVIDER is not configured", uid)
        except (media_gen.MediaError, TelegramError) as e:
            log.warning("video failed for %s: %s", uid, e)
            await msg.reply_text("The video didn't finish rendering. Please try again shortly.")
        finally:
            try:
                await note.delete()
            except TelegramError:
                pass


# ================================================================== handlers
async def cmd_start(update: Update, context) -> None:
    s = svc(context)
    user = await ensure_user(update, context)
    text, kb = await view_home(s, user)
    await update.effective_message.reply_text(text, parse_mode=HTML, reply_markup=kb)


async def cmd_help(update: Update, context) -> None:
    await ensure_user(update, context)
    await update.effective_message.reply_text(
        "<b>Commands</b>\n/menu · main menu\n/image &lt;prompt&gt; · generate an image\n"
        "/video &lt;prompt&gt; · generate a video (Premium)\n/plans · Free vs Premium\n"
        "/quota · your usage\n/newchat · clear my memory of our chat\n\n"
        "Or just talk to me like a normal chat.",
        parse_mode=HTML,
    )


def _view_command(view):
    async def handler(update: Update, context) -> None:
        s = svc(context)
        user = await ensure_user(update, context)
        text, kb = await view(s, user)
        await update.effective_message.reply_text(text, parse_mode=HTML, reply_markup=kb)
    return handler


async def cmd_image(update: Update, context) -> None:
    user = await ensure_user(update, context)
    prompt = " ".join(context.args)
    if prompt:
        await do_image(update, context, user, prompt)
    else:
        context.user_data["mode"] = "image"
        await update.effective_message.reply_text("🖼 Describe the image you want and I'll create it.")


async def cmd_video(update: Update, context) -> None:
    user = await ensure_user(update, context)
    prompt = " ".join(context.args)
    if user["plan"] != "premium" or prompt:
        await do_video(update, context, user, prompt)
    else:
        context.user_data["mode"] = "video"
        await update.effective_message.reply_text("🎬 Describe the video you want.")


async def cmd_newchat(update: Update, context) -> None:
    user = await ensure_user(update, context)
    await db_call(svc(context).db.clear_history, user["user_id"])
    await update.effective_message.reply_text("Fresh start 🧹 I've cleared our conversation memory.")


async def on_text(update: Update, context) -> None:
    s, msg = svc(context), update.effective_message
    user = await ensure_user(update, context)
    text = (msg.text or "").strip()
    if not text:
        return
    mode = context.user_data.pop("mode", None)
    if mode == "image":
        return await do_image(update, context, user, text)
    if mode == "video":
        return await do_video(update, context, user, text)

    async with s.locks[user["user_id"]]:  # keeps history in order if user sends several quickly
        async with chat_action(msg.chat):
            answer = await s.ai.reply(user, text)
    await send_long(msg, answer)


async def on_callback(update: Update, context) -> None:
    q = update.callback_query
    s = svc(context)
    data = q.data or ""

    if data.startswith("adm:"):
        _, action, pid = data.split(":")
        return await handle_admin_decision(update, context, action, int(pid))

    await q.answer()
    user = await ensure_user(update, context)

    if data == "menu:home":
        text, kb = await view_home(s, user)
    elif data == "menu:plans":
        text, kb = await view_plans(s, user)
    elif data == "plan:free":
        text, kb = await view_free(s, user)
    elif data == "plan:premium":
        text, kb = await view_premium(s, user)
    elif data == "pay:transfer":
        text, kb = await view_transfer(s, user)
    elif data == "menu:quota":
        text, kb = await view_quota(s, user)
    elif data == "menu:reset":
        await db_call(s.db.clear_history, user["user_id"])
        text, kb = "Fresh start 🧹 Conversation memory cleared.", kb_home()
    elif data == "menu:image":
        quota = await db_call(s.db.get_quota, user["user_id"])
        if quota["remaining"] == 0:
            return await safe_edit(q, upgrade_text(quota), kb_upgrade())
        context.user_data["mode"] = "image"
        return await safe_edit(q, "🖼 Send me a description of the image you want.", kb_home())
    elif data == "menu:video":
        if user["plan"] != "premium":
            return await safe_edit(
                q, "🎬 Video generation is a <b>Premium</b> feature.\nUpgrade to unlock it.", kb_upgrade()
            )
        context.user_data["mode"] = "video"
        return await safe_edit(q, "🎬 Send me a description of the video you want.", kb_home())
    elif data == "pay:done":
        return await handle_done(update, context, user)
    else:
        return
    await safe_edit(q, text, kb)


# ================================================================== payments
async def handle_done(update: Update, context, user: dict) -> None:
    q, s = update.callback_query, svc(context)
    uid = user["user_id"]
    pid, created = await db_call(s.db.create_payment, uid)
    back = Markup([[Btn("⬅ Menu", callback_data="menu:home")]])
    if not created:
        return await safe_edit(
            q, f"⏳ You already have a request in review (#{pid}). I'll message you as soon as it's handled.", back
        )

    admin_text = (
        f"💰 <b>New payment request #{pid}</b>\n"
        f"User: <a href=\"tg://user?id={uid}\">{esc(user.get('first_name') or 'user')}</a>"
        f"{' @' + esc(user['username']) if user.get('username') else ''}\n"
        f"ID: <code>{uid}</code>\nAmount: {esc(s.cfg.PREMIUM_PRICE_TEXT)}\n\n"
        "Verify the transfer, then choose:"
    )
    notified = True
    try:
        await context.bot.send_message(s.cfg.ADMIN_ID, admin_text, parse_mode=HTML, reply_markup=kb_admin(pid))
    except TelegramError as e:
        notified = False
        log.error("Could not notify admin about payment %s: %s", pid, e)

    note = "" if notified else "\n(The admin will see it in /pending.)"
    await safe_edit(
        q,
        f"✅ Thanks! Request <b>#{pid}</b> is recorded and your status is now "
        f"<b>pending verification</b>.\nYou'll get a message the moment it's approved.{note}",
        back,
    )


async def _notify_user(context, user_id: int, text: str, markup=None) -> None:
    try:
        await context.bot.send_message(user_id, text, parse_mode=HTML, reply_markup=markup)
    except TelegramError as e:
        log.warning("Could not message user %s: %s", user_id, e)


APPROVED_TEXT = "🎉 <b>Payment confirmed. Welcome to Premium!</b>\nUnlimited chat, extra images and video are unlocked."
REJECTED_TEXT = (
    "Your payment couldn't be verified, so Premium wasn't activated.\n"
    "If you think this is a mistake, make sure the transfer went through and tap Done again."
)


async def handle_admin_decision(update: Update, context, action: str, pid: int) -> None:
    q, s = update.callback_query, svc(context)
    if update.effective_user.id != s.cfg.ADMIN_ID:
        return await q.answer("Admins only.", show_alert=True)
    approve = action == "approve"
    payment = await db_call(s.db.resolve_payment, pid, approve, update.effective_user.id)
    if payment is None:
        await q.answer("Already handled.", show_alert=True)
        try:
            await q.edit_message_reply_markup(None)
        except TelegramError:
            pass
        return
    await q.answer("Approved" if approve else "Rejected")
    verdict = "✅ <b>APPROVED</b>" if approve else "❌ <b>REJECTED</b>"
    await safe_edit(q, f"{q.message.text_html}\n\n{verdict}", None)
    await _notify_user(
        context, payment["user_id"], APPROVED_TEXT if approve else REJECTED_TEXT, kb_home()
    )


# ---------------------------------------------------------- admin commands
def _arg_id(context) -> int | None:
    try:
        return int(context.args[0])
    except (IndexError, ValueError):
        return None


async def cmd_pending(update: Update, context) -> None:
    rows = await db_call(svc(context).db.list_pending)
    if not rows:
        return await update.effective_message.reply_text("No pending payments 🎉")
    await update.effective_message.reply_text(f"{len(rows)} pending request(s):")
    for r in rows:
        await update.effective_message.reply_text(
            f"#{r['id']} · {esc(r['first_name'])} (<code>{r['user_id']}</code>)",
            parse_mode=HTML, reply_markup=kb_admin(r["id"]),
        )


async def cmd_approve(update: Update, context) -> None:
    uid = _arg_id(context)
    if uid is None:
        return await update.effective_message.reply_text("Usage: /approve <user_id>")
    ok = await db_call(svc(context).db.approve_user, uid, update.effective_user.id)
    if not ok:
        return await update.effective_message.reply_text("That user hasn't started the bot yet.")
    await update.effective_message.reply_text(f"✅ {uid} is now Premium.")
    await _notify_user(context, uid, APPROVED_TEXT, kb_home())


async def cmd_reject(update: Update, context) -> None:
    uid = _arg_id(context)
    if uid is None:
        return await update.effective_message.reply_text("Usage: /reject <user_id>")
    s = svc(context)
    pending = [r for r in await db_call(s.db.list_pending) if r["user_id"] == uid]
    if not pending:
        return await update.effective_message.reply_text("No pending request for that user.")
    await db_call(s.db.resolve_payment, pending[0]["id"], False, update.effective_user.id)
    await update.effective_message.reply_text(f"❌ Request #{pending[0]['id']} rejected.")
    await _notify_user(context, uid, REJECTED_TEXT, kb_home())


async def cmd_revoke(update: Update, context) -> None:
    uid = _arg_id(context)
    if uid is None:
        return await update.effective_message.reply_text("Usage: /revoke <user_id>")
    ok = await db_call(svc(context).db.revoke_user, uid)
    await update.effective_message.reply_text("Done, back to Free." if ok else "User not found.")


# ===================================================================== errors
async def on_error(update, context) -> None:
    err = context.error
    if isinstance(err, NetworkError):  # mobile network blips: PTB retries on its own
        log.warning("Network issue: %s", err)
        return
    log.error("Unhandled error", exc_info=err)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text("Something went wrong on my side. Please try again.")
        except TelegramError:
            pass


# ======================================================================= main
async def post_init(app: Application) -> None:
    s: Services = app.bot_data["svc"]
    await app.bot.set_my_commands([
        BotCommand("menu", "Main menu"),
        BotCommand("image", "Generate an image"),
        BotCommand("video", "Generate a video (Premium)"),
        BotCommand("plans", "Free vs Premium"),
        BotCommand("quota", "My usage"),
        BotCommand("newchat", "Clear conversation memory"),
        BotCommand("help", "Help"),
    ])
    log.info("Boss1kBot started (admin=%s, llm=%s)", s.cfg.ADMIN_ID, s.cfg.LLM_MODEL)


async def post_shutdown(app: Application) -> None:
    await app.bot_data["svc"].ai.aclose()


def main() -> None:
    cfg = load_config()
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
