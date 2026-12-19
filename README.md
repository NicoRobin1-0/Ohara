# Boss1kBot

Telegram AI bot with Free/Premium plans, a 5-images/day Free quota, Premium-only video,
and a manual payment flow with admin approval. Built for Termux on Android.

## Files

| File | Purpose |
|------|---------|
| `config.py` | Settings from `.env` |
| `database.py` | SQLite: users, chat history, quotas, payments |
| `ai_engine.py` | Human-like chat, history trimming, retries |
| `media_gen.py` | Image/video provider functions |
| `bot.py` | Telegram handlers, buttons, payment flow, admin tools |

## Termux setup (exact commands)

```bash
# 1. Update Termux and install Python + tmux
pkg update -y && pkg upgrade -y
pkg install -y python tmux

# 2. Create the project folder and copy the 5 .py files, requirements.txt and .env.example into it
mkdir -p ~/boss1k && cd ~/boss1k

# 3. Virtual environment (avoids pip/pkg conflicts)
python -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt      # = python-telegram-bot>=21.6,<22 (pure Python)

# 4. Configure
cp .env.example .env
nano .env                            # set BOT_TOKEN, ADMIN_ID, LLM_API_KEY, LLM_MODEL, PAYMENT_DETAILS

# 5. Run (inside tmux so it survives closing the Termux session)
termux-wake-lock
tmux new -s boss1k
source venv/bin/activate && while true; do python bot.py; echo "restarting in 5s"; sleep 5; done
# detach with Ctrl+b then d, re-attach with: tmux attach -t boss1k
```

Tips: do NOT install `python-telegram-bot[all]` (pulls in packages that need compilers).
In Android settings, set Termux battery usage to "Unrestricted" so it isn't killed.

## First run checklist

1. Create the bot with @BotFather, put the token in `.env`.
2. Get your numeric ID from @userinfobot and set `ADMIN_ID`.
3. **Open your bot from the admin account and press /start once**, otherwise Telegram will not let the bot message you with payment requests.
4. Set `LLM_API_KEY` and `LLM_MODEL` (any OpenAI-compatible provider; change `LLM_BASE_URL` for others).

## Admin commands

`/pending` list requests with Approve/Reject buttons, `/approve <user_id>`, `/reject <user_id>`, `/revoke <user_id>`.

## Notes

- Quota is a rolling 24h window starting at each user's first image after a reset. Failed generations refund the slot.
- `IMAGE_PROVIDER=pollinations` is a keyless demo; use `openai` (or adapt `media_gen.py`) for production.
- Video stays disabled until you configure `VIDEO_PROVIDER=custom` and adapt the template in `media_gen.py`.
