---
name: cyclecall-modules
description: Use when writing, editing, or reviewing a cyclecall-agent hot module (modules/*.py) — command handlers, message watchers, per-chat state, or Telegram output. Covers the module contract, file layout, and the conventions that keep modules consistent.
---

# Cyclecall Hot Modules

A module is one file in `/home/felix/.local/src/cyclecall-agent/modules/<name>.py`. It is
imported by `ModuleManager` and registered through `setup(ctx)`. Modules are the
deterministic layer: no LLM, no agent turn.

## Canonical Skeleton

Start from this shape. Keep the order: imports, metadata, constants, helpers,
`setup`, `teardown`.

```python
import asyncio
import json
import logging
from pathlib import Path

from pyrogram.enums import ParseMode

__description__ = "one line, lowercase, no trailing period"

logger = logging.getLogger(__name__)


async def _reply(client, message, text: str, parse_mode=ParseMode.DISABLED) -> None:
    await client.send_message(
        message.chat.id,
        text,
        reply_to_message_id=message.id,
        parse_mode=parse_mode,
    )


def _state_path(ctx) -> Path:
    return Path(ctx.config.db_path).parent / f"{ctx.name}.json"


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def setup(ctx):
    path = _state_path(ctx)
    state = _load(path)
    lock = asyncio.Lock()

    @ctx.command("example", doc="increment and show the counter")
    async def _example(client, message, args):
        async with lock:
            count = state.get("n")
            count = count + 1 if isinstance(count, int) else 1
            state["n"] = count
            _save(path, state)
        await _reply(client, message, f"count: {count}")
```

Define `teardown(ctx)` only when you registered something `setup` must undo.

## Contract

`ctx` exposes `name`, `client` (user MTProto), `store`, `config`. `config` gives
`allowed_user_id`, `self_user_id`, `db_path`, `scratch_dir`, `workspace_dir`, `modules_dir`.

| Decorator | Handler signature | Gating |
|---|---|---|
| `ctx.command(name, allow_others=False, doc=None)` | `async def f(client, message, args)` | `.name [args]`, `args` is one stripped string |
| `ctx.on_message(allow_others=False, include_outgoing=False, doc=None)` | `async def f(client, message)` | background task per message |

- `setup` and `teardown` may be sync or async.
- Command names must match `^[A-Za-z0-9_]+$`; the loader lowercases them.
- Built-ins win: `.modules`, `.load`, `.unload`, `.activate`, `.deactivate` cannot be shadowed.
- Watchers run as fire-and-forget tasks. An exception is logged and dropped, never sent to the chat.
- Module globals are discarded on `.load`. Read all state inside `setup`.

## Rules

**File**
- Name the file after the module, lowercase, `^[A-Za-z][A-Za-z0-9_]*$`. Files starting with `_` are ignored.
- No comments and no docstrings. `doc=` on the decorator is the user-facing help.

**Metadata**
- Always set `__description__` after imports, before constants.

**Handlers**
- Every handler gets `doc=`, because `.modules` renders it.
- Default to owner-only. Set `allow_others=True` only when the feature is meant for other people.
- Set `include_outgoing=True` only when the handler acts on your own messages.
- Route every command reply through the single `_reply` helper. Never repeat a `send_message` block per branch.
- Replies default to `ParseMode.DISABLED` through `_reply`. Pass `parse_mode=ParseMode.MARKDOWN` only for text you built yourself.
- Follow PEP 8 spacing: two blank lines between top-level definitions, one inside a function.

**Arguments**
- `args` arrives as one string. Split with `args.strip().split(maxsplit=1)` and validate before use.
- On bad input send one short `usage: .cmd <arg>` line and return. Do not raise.

**State**
- Persist under `Path(ctx.config.db_path).parent`, named `<module>.json` (small) or `<module>.db` (per-message volume).
- Write JSON through a temp file plus `replace`, so a crash cannot truncate state.
- Guard every state mutation and save with one module-level `asyncio.Lock`. Commands and watchers run concurrently.
- Never hardcode `~/.local/share/cyclecall-agent`, chat IDs, or user IDs. Use `ctx.config` or the state file.
- Use `ctx.store` only for its existing keys; it has no generic KV.

**Output**
- The client parses non-strict Markdown by default, and it silently rewrites text:
  `__init__` becomes `init`, `<b>x</b>` becomes `x`, fenced blocks lose tags, stray backticks vanish.
  Backslash escaping does not work in that mode, so there is no way to quote untrusted text safely.
- Plain echo goes through `_reply`, which sends `ParseMode.DISABLED`.
- Formatted output that embeds untrusted text (display names, message bodies, command output): build
  HTML, wrap every untrusted value in `html.escape()`, and send with `ParseMode.HTML`. `<pre>` keeps
  raw command output intact and `<b>`/`<code>` still render.
- Keep replies under 4096 characters. For long output, write a `.txt`/`.md` file to `ctx.config.scratch_dir` and `send_document` it, then delete it.

**Errors**
- Never `except: pass` around a user-triggered command. Log with `logger.exception` and reply with one short line.
- A bare `pass` is acceptable only for best-effort side effects such as marking messages read.
- Catch inside handlers: the dispatcher logs the traceback but the user sees silence.

**Blocking work**
- Small state files may be read and written inline. Move anything over roughly 64 KB, and every network or subprocess call, off the loop with `asyncio.to_thread` or `asyncio.create_subprocess_exec`.
- Bound every external call with `asyncio.wait_for`.

**Lifecycle**
- Add a raw Pyrogram handler only through `ctx.client.add_handler`, and remove it in `teardown`. Track it in a module-level list so reload can clean up.
- Cancel any task you create in `teardown`.
- Omit `teardown` entirely when there is nothing to undo. Never define one that only `pass`es.

**Size**
- Target under 200 lines. Past that, split the helper layer out or reconsider the feature.

## Verify

```sh
~/.local/share/cyclecall-agent/venv/bin/python -m py_compile /home/felix/.local/src/cyclecall-agent/modules/<name>.py
```

Then hot-load it: `.load <name>`, check `.modules` for the description and
command docs, and run each command once, including a bad-argument case. In your
Telegram reply, reference modules as plain `` `modules/<name>.py` `` — never as
`file:///` Markdown links.

## Checklist

- [ ] File name matches module name and loads with `.load <name>`
- [ ] `__description__` present, `doc=` on every handler
- [ ] Handler signatures match the table
- [ ] Owner gating correct; `allow_others` only where intended
- [ ] User text sent with `ParseMode.DISABLED`
- [ ] State path from `ctx.config`, atomic write
- [ ] No hardcoded IDs or home paths
- [ ] Failures logged and reported, not swallowed
- [ ] `teardown` defined only when something needs undoing, and it cleans up
