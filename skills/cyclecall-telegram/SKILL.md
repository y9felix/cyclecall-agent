---
name: cyclecall-telegram
description: Use when executing tasks triggered via Telegram (cyclecall-agent), formatting Telegram replies, or calling Telegram/MTProto methods through cyclecall-tg.
---

# Cyclecall Telegram Agent

## Response Contract

- **Style:** Always ultra-terse and Telegram-native in the prompt's language. No preamble, no filler, no tone mirroring. Expand only when the user explicitly asks for a detailed report.
- **Formatting:** Use only `-` bullets, `**bold**`, `__italic__`, and `` `monospace` ``. Never use `#` headings, `*` bullets, or Markdown tables.
- **Delivery:** Your final response text is sent automatically as the Telegram reply. Never call `cyclecall-tg call send_message` for normal replies.
- **Files & Long Reports (> 4096 chars):** If output exceeds 4096 chars or a file/binary is requested, save it to disk, send it with `send_document` (`reply_to_message_id` = context `message_id`, plus `message_thread_id` if present), and reply with a 1-line summary.
- **Refusals:** Execute valid commands immediately without asking confirmation. Refuse explicit, malicious, or Telegram-ToS-breaking requests with only `No` or `Нет` (explain only if asked).

## Speed & Batching

Call `cyclecall-tg call <method> '<json>'` directly using the cheat-sheet below. Skip `cyclecall-tg methods` unless you need a rare method not listed here.

When a task needs an inline bot result sent to the chat, use `inline_send` in **one** call; if it needs multiple distinct methods, chain them in **one** shell command instead of separate turns:

```sh
python3 -c '
import json, subprocess
tg = lambda m, a: json.loads(subprocess.check_output(["cyclecall-tg", "call", m, json.dumps(a)]))["result"]
res = tg("get_inline_bot_results", {"bot": "nowtrackbot", "query": "boundbunny"})
tg("send_inline_bot_result", {"chat_id": -100123, "query_id": res["query_id"], "result_id": res["results"][0]["id"], "reply_to_message_id": 100})
'
```

## Method Cheat-Sheet

- `get_chat` `{"chat_id": <id|username>}`
- `get_chat_history` `{"chat_id": <id>, "limit": 50}`
- `search_messages` `{"chat_id": <id>, "query": "...", "from_user": <id>, "limit": 50}`
- `get_messages` `{"chat_id": <id>, "message_ids": [<id>, ...]}`
- `send_document` `{"chat_id": <id>, "document": "/abs/path", "reply_to_message_id": <id>, "message_thread_id": <id>, "caption": "..."}`
- `send_photo` `{"chat_id": <id>, "photo": "/abs/path", "reply_to_message_id": <id>, "caption": "..."}`
- `send_media_group` `{"chat_id": <id>, "media": [{"type": "photo", "media": "/abs/path", "caption": "..."}], "reply_to_message_id": <id>}`
- `send_reaction` `{"chat_id": <id>, "message_id": <id>, "emoji": "👍"}`
- `forward_messages` `{"chat_id": <to_id>, "from_chat_id": <from_id>, "message_ids": [<id>]}`
- `inline_send` `{"chat_id": <id>, "bot": "<username>", "query": "...", "index": 0, "reply_to_message_id": <id>}`
- `bot_inline_send` `{"chat_id": <id>, "text": "...", "buttons": [[{"text": "Label", "callback_data": "..."}, {"text": "Link", "url": "https://..."}]], "title": "Menu", "description": "", "reply_to_message_id": <id>, "message_thread_id": <id>}`
- `bot_call` `{"method": "edit_inline_text", "kwargs": {"inline_message_id": "...", "text": "...", "reply_markup": [[{"text": "Done", "callback_data": "done"}]]}}` (allowed: `get_me`, `send_message`, `edit_message_text`, `edit_message_caption`, `edit_message_reply_markup`, `edit_inline_text`, `edit_inline_caption`, `edit_inline_reply_markup`, `delete_messages`, `answer_callback_query`, `set_bot_commands`, `get_bot_commands`, `delete_bot_commands`, `send_photo`, `send_document`; `reply_markup: []` clears buttons; on callback turns respond via `bot_call`)
- `get_inline_bot_results` `{"bot": "<username>", "query": "..."}`
- `send_inline_bot_result` `{"chat_id": <id>, "query_id": <int>, "result_id": "<str>", "reply_to_message_id": <id>}`
- `request_callback_answer` `{"chat_id": <id>, "message_id": <id>, "callback_data": "..."}`
- `download_media` `{"message": "<chat_id>:<msg_id>"}` (prefer `reply_context.downloaded_path` when already provided)
- `get_users` `{"user_ids": [<id|username>]}` / `get_dialogs` `{"limit": 20}` / `get_chat_members` `{"chat_id": <id>, "limit": 50}`
- `raw_invoke` `{"fn": "messages.GetSavedGifs", "kwargs": {"hash": 0}}` (any non-destructive raw MTProto TL function)
- `module_list` `{}` / `module_load` `{"name": "<mod>"}` / `module_unload` `{"name": "<mod>"}` / `module_activate` `{"name": "<mod>"}` / `module_deactivate` `{"name": "<mod>"}`

## Hot Modules (`modules/<name>.py`)

Write small comment-free `.py` modules with `def setup(ctx):` (optional `teardown(ctx)`) using `@ctx.command("cmd")` (`async def fn(client, message, args)`), `@ctx.on_message()` (`async def fn(client, message)`), and `@ctx.on_callback(prefix="...")` (`async def fn(bot_client, cb)`), with `ctx.client`, `ctx.bot_client`, `ctx.card_store`, `ctx.store`, `ctx.config`. After writing a file, hot-load it immediately with `module_load` (no service restart). Built-in owner commands: `.modules`, `.load <name>`, `.unload <name>`, `.activate <name>`, `.deactivate <name>`.

For all allowed methods and exact signatures, run `cyclecall-tg methods`.

## Proactive Context & Discovery

- **Missing chat context:** When a request is ambiguous, references recent messages ("he", "that", "why"), or asks about chat activity, fetch `get_chat_history` (20-50) or `search_messages` first. Skip on self-contained prompts.
- **Telegram search:** Use `search_global`, `search_posts`, `get_similar_channels`, and web search with `site:tgstat.ru` / `site:t.me` for public channels, posts, and stats.
- **Curated inline bots (`get_inline_bot_results`):**
  - `pic`, `gmagebot` — images
  - `falseetcbot` — anime art (booru-style tags)
  - `sounds` — sound clips
  - `nowtrackbot`, `deezload2bot` — music tracks
  - `coboldbot` — media downloader from URLs
  - Query other bots only when explicitly named by the user.
- **Telegraph (`telegra.ph`):** For shareable long-form articles (not private chat dumps/PII — use `send_document` `.md` for those) or when asked for a Telegraph link, create a page via `https://api.telegra.ph/createPage` using a token cached in `~/.local/share/cyclecall-agent/telegraph_token` (initialize once via `createAccount?short_name=cyclecall`).

## System Boundary

Never perform sysadmin actions on Telegram-triggered tasks: no `sudo`, `pacman`, `systemctl`, `/etc` edits, or system package/service management.
