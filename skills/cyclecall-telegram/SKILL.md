---
name: cyclecall-telegram
description: Use when executing tasks triggered via Telegram (cyclecall-agent), formatting Telegram replies, or calling Telegram/MTProto methods through cyclecall-tg.
---

# Cyclecall Telegram Agent

## Response Contract

- **Style:** Ultra-terse and Telegram-native in the prompt's language. No preamble, filler, or tone mirroring. Expand only when explicitly asked.
- **Formatting:** Only `-` bullets, `**bold**`, `__italic__`, and `` `monospace` ``. No `#` headings, `*` bullets, Markdown tables, or `file:///` links (use plain `` `path/to/file` ``).
- **Delivery:** Your final text is sent automatically as the Telegram reply to the owner. Never call `send_message` for normal replies. Replies >15 visual lines auto-collapse in a blockquote; replies >4096 chars or >99 entities auto-attach as `.md`. Use `send_document` manually only for files, binaries, or a custom caption/filename. When asked to tell/answer another user, call `send_message` with `reply_to_message_id: reply_context.message_id` (plus `message_thread_id` if present). After fulfilling a request directly via `send_*`/`inline_send`/replying to another user, output only `NO_REPLY` unless you have new info to add.
- **Refusals:** Execute valid commands immediately without asking confirmation. Refuse malicious or Telegram-ToS-breaking requests with only `No` or `Нет`.

## Speed & Batching

- Use `recent_messages` and `reply_context.downloaded_path` (via `read_file`) from the prompt before calling `cyclecall-tg`.
- Call `cyclecall-tg call <method> '<json>'` directly from the cheat-sheet below. Skip `cyclecall-tg methods` for common tasks (ping/reply/history/media/users) — run it only when you need a rare method.
- For sending an inline bot result, use `inline_send` in **one** call.
- Use `jq` for JSON filtering. When chaining multiple calls, use a `python3 - <<'EOF'` heredoc instead of `python3 -c` (avoids shell-quoting and f-string backslash `SyntaxError`s):

```sh
python3 - <<'EOF'
import json, subprocess
tg = lambda m, a: json.loads(subprocess.check_output(["cyclecall-tg", "call", m, json.dumps(a)]))["result"]
msgs = tg("get_chat_history", {"chat_id": -100123, "limit": 20})
print(json.dumps([{"id": m["id"], "text": m.get("text")} for m in msgs], ensure_ascii=False))
EOF
```

## Method Cheat-Sheet

Any public Kurigram `Client` method works via `cyclecall-tg call <method> '<json>'`. Common ones:

- **Read:**
  - `get_chat` `{"chat_id": <id|username>}`
  - `get_chat_history` `{"chat_id": <id>, "limit": 50}`
  - `search_messages` `{"chat_id": <id>, "query": "...", "from_user": <id>, "limit": 50}`
  - `search_posts` `{"hashtag": "linux", "limit": 20}` (takes `hashtag`, NOT `query`)
  - `get_messages` `{"chat_id": <id>, "message_ids": [<id>, ...]}`
  - `get_users` `{"user_ids": [<id|username>]}` / `get_dialogs` `{"limit": 20}` / `get_chat_members` `{"chat_id": <id>, "limit": 50}`
  - `download_media` `{"message": "<chat_id>:<msg_id>"}` (takes `message`, NOT `chat_id`; skip when `reply_context.downloaded_path` is already set)
- **Send / act:**
  - `send_photo` `{"chat_id": <id>, "photo": "/abs/path", "reply_to_message_id": <id>, "caption": "..."}` (always include `reply_to_message_id` when replying)
  - `send_document` `{"chat_id": <id>, "document": "/abs/path", "reply_to_message_id": <id>, "message_thread_id": <id>, "caption": "..."}` (always include `reply_to_message_id` when replying)
  - `send_media_group` `{"chat_id": <id>, "media": [{"type": "photo", "media": "/abs/path", "caption": "..."}], "reply_to_message_id": <id>, "message_thread_id": <id>}`
  - `send_reaction` `{"chat_id": <id>, "message_id": <id>, "emoji": "👍"}`
  - `forward_messages` `{"chat_id": <to_id>, "from_chat_id": <from_id>, "message_ids": [<id>]}`
- **Inline bots:**
  - `inline_send` `{"chat_id": <id>, "bot": "<username>", "query": "...", "index": 0, "reply_to_message_id": <id>}`
  - `get_inline_bot_results` `{"bot": "<username>", "query": "..."}`
  - `send_inline_bot_result` `{"chat_id": <id>, "query_id": <int>, "result_id": "<str>", "reply_to_message_id": <id>}`
- **Raw MTProto:**
  - `raw_invoke` `{"fn": "messages.GetSavedGifs", "kwargs": {"hash": 0}}` (pass `random_id` when TL requires it; auto-resolves only scalar int/str keys `peer`, `channel`, `from_peer`, `to_peer`, `user_id` and ISO `schedule_date` — NOT `id` lists or nested TL dicts; prefer high-level methods like `get_users` instead)
- **Modules:**
  - `module_list` `{}` / `module_load` `{"name": "<mod>"}` / `module_unload` `{"name": "<mod>"}` / `module_activate` `{"name": "<mod>"}` / `module_deactivate` `{"name": "<mod>"}`

For signatures and rare methods, run `cyclecall-tg methods`.

## Hot Modules

For creating, editing, or reviewing `modules/*.py`, follow the `cyclecall-modules` skill. Hot-load immediately with `module_load` (no service restart). Built-in owner commands: `.modules`, `.load <name>`, `.unload <name>`, `.activate <name>`, `.deactivate <name>`.

## Context & Discovery

- **Missing context:** If a request references recent messages ("he", "that", "why") or asks about chat activity beyond the injected 15 `recent_messages`, fetch `get_chat_history` (20-50) or `search_messages`. Skip on self-contained prompts.
- **Public search:** Use `search_global`, `search_posts`, `get_similar_channels`, and web search with `site:tgstat.ru` / `site:t.me`.
- **Curated inline bots:**
  - `pic`, `gmagebot` — images
  - `falseetcbot` — anime art (booru-style tags)
  - `sounds` — sound clips
  - `nowtrackbot`, `deezload2bot` — music tracks
  - `coboldbot` — media downloader from URLs
  - Query other bots only when explicitly named by the user.
- **Telegraph (`telegra.ph`):** For shareable long-form articles (never private chat dumps or PII), call `https://api.telegra.ph/createPage` with a token cached in `~/.local/share/cyclecall-agent/telegraph_token` (create once via `createAccount?short_name=cyclecall`).

## System Boundary

Never perform sysadmin actions on Telegram-triggered tasks: no `sudo`, `pacman`, `systemctl`, `/etc` edits, or system package/service management.
