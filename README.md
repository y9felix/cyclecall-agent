# cyclecall-agent

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![MTProto: Kurigram](https://img.shields.io/badge/MTProto-Kurigram-2CA5E0.svg)](https://docs.kurigram.live/)

An AI-native Telegram MTProto userbot daemon that pairs a real Telegram user account with a persistent local coding/automation agent, an optional companion Bot API client for interactive inline keyboards, and hot-reloadable Python modules.

## Features

- **Real User-Account Presence (MTProto):** Operates across private chats, groups, and channels via Kurigram with owner-only trigger authentication (`ALLOWED_USER_ID` + `SELF_USER_ID`).
- **Persistent Per-Chat Agent Sessions:** Streams turns to a pre-warmed `agy acp` process, maintains per-chat conversation history in SQLite (`state.db`), and resets cleanly on `/clear`.
- **Live MTProto Tool Bridge (`cyclecall-tg`):** Exposes allowlisted Kurigram methods, `inline_send`, `bot_inline_send`, `bot_call`, `module_*`, and `raw_invoke` over a `0600` Unix domain socket without SQLite session-lock conflicts.
- **Companion Bot API (Optional):** Set `BOT_TOKEN` to run an `in_memory=True` companion bot in the same daemon, enabling inline keyboards sent seamlessly as your user account plus `CallbackQuery` routing.
- **Hot-Reloadable Modules (`modules/`):** Drop small `.py` files into `modules/` for zero-LLM deterministic `.cmd` commands, background message watchers, and callback handlers—loaded, unloaded, activated, and deactivated without restarting the service.
- **Telegram-Native Output:** Automatically downloads reply media, attaches recent chat history context, collapses replies over 15 lines into expandable blockquotes, and uploads `>4096`-char outputs as `.md` documents.

## Architecture

```text
Telegram (MTProto User + Optional Bot)
   │
   ▼
CyclecallDaemon (daemon.py)
   ├──► ModuleManager (modules/*.py: .cmd / watchers / callbacks)
   ├──► AgyRunner (persistent agy acp --stdio + pre-warmed session)
   │         │
   │         ▼  cyclecall-tg (Unix socket 0600)
   └──► MtprotoBridge (mtproto_bridge.py) ──► Kurigram Client / Bot Client
```

## Quick Start

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

Configure environment variables:

| Variable | Required | Description |
|---|---|---|
| `API_ID` | Yes | Telegram API ID from `my.telegram.org` |
| `API_HASH` | Yes | Telegram API hash from `my.telegram.org` |
| `ALLOWED_USER_ID` | No | Owner Telegram user ID authorized to trigger the agent |
| `SELF_USER_ID` | No | Userbot account Telegram user ID |
| `BOT_TOKEN` | No | Optional `@BotFather` token (`/setinline` enabled) for inline buttons |
| `MODULES_DIR` | No | Path to hot modules directory (defaults to `./modules`) |
| `WORKSPACE_DIR` | No | Agent working directory (defaults to `$HOME`) |

Run the daemon:

```bash
API_ID=... API_HASH=... .venv/bin/python -m cyclecall_agent.daemon
```

## Hot Modules (`modules/*.py`)

Create a module in `modules/<name>.py`:

```python
def setup(ctx):
    @ctx.command("ping")
    async def _ping(client, message, args):
        await client.send_message(message.chat.id, "pong", reply_to_message_id=message.id)
```

- `@ctx.command("name", allow_others=False)` — handles `.name [args]`
- `@ctx.on_message(allow_others=False, include_outgoing=False)` — non-blocking background watcher
- `@ctx.on_callback(prefix="", allow_others=False)` — handles inline button callbacks before the LLM
- Manage live from Telegram with `.modules`, `.load <name>`, `.unload <name>`, `.activate <name>`, `.deactivate <name>`, or from the agent via `cyclecall-tg`.

## Agent Skill

The bundled agent skill lives at [`skills/cyclecall-telegram/SKILL.md`](skills/cyclecall-telegram/SKILL.md). Link or copy `skills/cyclecall-telegram` into your agent's skills directory (for example `~/.gemini/config/skills/cyclecall-telegram`).

## Testing

```bash
.venv/bin/pytest tests/ -v
```

## License

[MIT](LICENSE)
