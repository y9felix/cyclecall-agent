import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import html
import importlib.util
import inspect
import logging
from pathlib import Path
import re
import sys
from types import ModuleType
from typing import Any

from pyrogram.enums import ParseMode

from cyclecall_agent.config import Config
from cyclecall_agent.mtproto_bridge import InlineCardStore
from cyclecall_agent.store import ConversationStore


logger = logging.getLogger(__name__)
_MODULE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_CMD_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
_DOT_CMD_RE = re.compile(r"^\.([A-Za-z0-9_]+)(?:\s+(.*))?$", re.DOTALL)
_BUILTIN_DOCS: dict[str, str] = {
    "modules": "list modules or show details (.modules [name])",
    "load": "load or reload a module (.load <name>)",
    "unload": "unload a module (.unload <name>)",
    "activate": "enable a module (.activate <name>)",
    "deactivate": "disable a module (.deactivate <name>)",
}


def _first_doc_line(obj: Any) -> str:
    doc = getattr(obj, "__doc__", None)
    if not isinstance(doc, str):
        return ""
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _resolve_doc(doc: str | None, fn: Callable[..., Any]) -> str:
    if isinstance(doc, str) and doc.strip():
        return doc.strip()
    return _first_doc_line(fn)


def _module_meta_str(mod: ModuleType | None, attr: str) -> str:
    if mod is None:
        return ""
    val = getattr(mod, attr, None)
    return val.strip() if isinstance(val, str) else ""


def _validate_module_name(name: str) -> str:
    if not isinstance(name, str) or not _MODULE_NAME_RE.match(name):
        raise ValueError(f"Invalid module name: {name!r}")
    return name


def _validate_command_name(name: str) -> str:
    if not isinstance(name, str) or not _CMD_NAME_RE.match(name):
        raise ValueError(f"Invalid command name: {name!r}")
    return name.lower()


async def _maybe_await(fn: Callable[..., Any], *args: Any) -> Any:
    res = fn(*args)
    if inspect.isawaitable(res):
        return await res
    return res


@dataclass(frozen=True)
class _CommandEntry:
    module_name: str
    command: str
    handler: Callable[[Any, Any, str], Any]
    allow_others: bool
    doc: str = ""


@dataclass(frozen=True)
class _WatcherEntry:
    module_name: str
    handler: Callable[[Any, Any], Any]
    allow_others: bool
    include_outgoing: bool
    doc: str = ""


@dataclass(frozen=True)
class _CallbackEntry:
    module_name: str
    prefix: str
    handler: Callable[[Any, Any], Any]
    allow_others: bool


@dataclass
class _LoadedModule:
    name: str
    path: Path
    module: ModuleType
    active: bool = False
    context: "ModuleContext | None" = None
    tasks: set[asyncio.Task[Any]] = field(default_factory=set)


class ModuleContext:
    def __init__(
        self,
        name: str,
        client: Any,
        store: ConversationStore,
        config: Config,
        card_store: InlineCardStore,
        bot_client: Any = None,
        bot_username: str | None = None,
    ) -> None:
        self.name = name
        self.client = client
        self.store = store
        self.config = config
        self.card_store = card_store
        self.bot_client = bot_client
        self.bot_username = bot_username
        self._commands: list[_CommandEntry] = []
        self._watchers: list[_WatcherEntry] = []
        self._callbacks: list[_CallbackEntry] = []

    def command(
        self,
        name: str,
        allow_others: bool = False,
        doc: str | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        cmd_name = _validate_command_name(name)

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self._commands.append(
                _CommandEntry(
                    module_name=self.name,
                    command=cmd_name,
                    handler=fn,
                    allow_others=allow_others,
                    doc=_resolve_doc(doc, fn),
                )
            )
            return fn

        return decorator

    def on_message(
        self,
        allow_others: bool = False,
        include_outgoing: bool = False,
        doc: str | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self._watchers.append(
                _WatcherEntry(
                    module_name=self.name,
                    handler=fn,
                    allow_others=allow_others,
                    include_outgoing=include_outgoing,
                    doc=_resolve_doc(doc, fn),
                )
            )
            return fn

        return decorator

    def on_callback(
        self,
        prefix: str = "",
        allow_others: bool = False,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self._callbacks.append(
                _CallbackEntry(
                    module_name=self.name,
                    prefix=prefix,
                    handler=fn,
                    allow_others=allow_others,
                )
            )
            return fn

        return decorator


class ModuleManager:
    def __init__(
        self,
        config: Config,
        client: Any,
        store: ConversationStore,
        card_store: InlineCardStore | None = None,
        bot_client: Any = None,
        bot_username: str | None = None,
    ) -> None:
        self.config = config
        self.client = client
        self.store = store
        self.card_store = card_store if card_store is not None else InlineCardStore()
        self.bot_client = bot_client
        self.bot_username = bot_username
        self._modules: dict[str, _LoadedModule] = {}
        self._lifecycle_lock = asyncio.Lock()

    def set_bot(self, bot_client: Any, bot_username: str | None) -> None:
        self.bot_client = bot_client
        self.bot_username = bot_username
        for entry in self._modules.values():
            if entry.context is not None:
                entry.context.bot_client = bot_client
                entry.context.bot_username = bot_username

    def _module_path(self, name: str) -> Path:
        valid = _validate_module_name(name)
        path = self.config.modules_dir / f"{valid}.py"
        if not path.is_file():
            raise FileNotFoundError(f"Module '{valid}' not found at {path}")
        return path

    def _sys_name(self, name: str) -> str:
        return f"cyclecall_modules.{name}"

    async def _cancel_module_tasks(self, entry: _LoadedModule) -> None:
        tasks = list(entry.tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        entry.tasks.clear()

    async def _deactivate_entry(self, entry: _LoadedModule) -> None:
        await self._cancel_module_tasks(entry)
        if not entry.active:
            return
        try:
            teardown = getattr(entry.module, "teardown", None)
            if callable(teardown) and entry.context is not None:
                await _maybe_await(teardown, entry.context)
        except Exception:
            logger.exception("teardown failed in module '%s'", entry.name)
        finally:
            entry.active = False
            entry.context = None

    async def _activate_entry(self, entry: _LoadedModule) -> None:
        if entry.active:
            return
        ctx = ModuleContext(
            name=entry.name,
            client=self.client,
            store=self.store,
            config=self.config,
            card_store=self.card_store,
            bot_client=self.bot_client,
            bot_username=self.bot_username,
        )
        setup = getattr(entry.module, "setup", None)
        if not callable(setup):
            raise ValueError(f"Module '{entry.name}' must define setup(ctx)")
        await _maybe_await(setup, ctx)
        entry.context = ctx
        entry.active = True

    def _info(self, name: str) -> dict[str, Any]:
        entry = self._modules.get(name)
        persisted = self.store.get_module_active(name)
        mod = entry.module if entry is not None else None
        description = _module_meta_str(mod, "__description__") or _first_doc_line(mod)
        version = _module_meta_str(mod, "__version__")
        author = _module_meta_str(mod, "__author__")
        commands = [c.command for c in entry.context._commands] if entry and entry.context else []
        command_docs = (
            [{"command": c.command, "doc": c.doc} for c in entry.context._commands]
            if entry and entry.context
            else []
        )
        watchers = (
            [w.doc for w in entry.context._watchers if w.doc]
            if entry and entry.context
            else []
        )
        return {
            "name": name,
            "loaded": entry is not None,
            "active": entry.active if entry is not None else False,
            "persisted_active": persisted,
            "description": description,
            "version": version,
            "author": author,
            "commands": commands,
            "command_docs": command_docs,
            "watchers": watchers,
        }

    def list_modules(self) -> list[dict[str, Any]]:
        names: set[str] = set(self._modules.keys())
        if self.config.modules_dir.is_dir():
            for path in self.config.modules_dir.glob("*.py"):
                if not path.name.startswith("_") and _MODULE_NAME_RE.match(path.stem):
                    names.add(path.stem)
        return [self._info(name) for name in sorted(names)]

    async def _load_locked(self, name: str, force_activate: bool = False) -> dict[str, Any]:
        valid = _validate_module_name(name)
        path = self._module_path(valid)
        if valid in self._modules:
            await self._unload_locked(valid)

        sys_name = self._sys_name(valid)
        spec = importlib.util.spec_from_file_location(sys_name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load spec for '{valid}'")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[sys_name] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop(sys_name, None)
            raise

        entry = _LoadedModule(name=valid, path=path, module=mod, active=False)
        persisted = self.store.get_module_active(valid)
        should_activate = True if (force_activate or persisted is None) else persisted
        if should_activate:
            try:
                await self._activate_entry(entry)
            except BaseException:
                sys.modules.pop(sys_name, None)
                raise
            if force_activate or persisted is None:
                self.store.set_module_active(valid, True)
        self._modules[valid] = entry
        return self._info(valid)

    async def _unload_locked(self, name: str) -> dict[str, Any]:
        valid = _validate_module_name(name)
        entry = self._modules.pop(valid, None)
        if entry is None:
            raise KeyError(f"Module '{valid}' is not loaded")
        try:
            await self._deactivate_entry(entry)
        finally:
            sys.modules.pop(self._sys_name(valid), None)
        return self._info(valid)

    async def load(self, name: str) -> dict[str, Any]:
        async with self._lifecycle_lock:
            return await self._load_locked(name)

    async def unload(self, name: str) -> dict[str, Any]:
        async with self._lifecycle_lock:
            return await self._unload_locked(name)

    async def activate(self, name: str) -> dict[str, Any]:
        async with self._lifecycle_lock:
            valid = _validate_module_name(name)
            entry = self._modules.get(valid)
            if entry is None:
                return await self._load_locked(valid, force_activate=True)
            await self._activate_entry(entry)
            self.store.set_module_active(valid, True)
            return self._info(valid)

    async def deactivate(self, name: str) -> dict[str, Any]:
        async with self._lifecycle_lock:
            valid = _validate_module_name(name)
            entry = self._modules.get(valid)
            if entry is None:
                self._module_path(valid)
            else:
                await self._deactivate_entry(entry)
            self.store.set_module_active(valid, False)
            return self._info(valid)

    async def load_all(self) -> list[dict[str, Any]]:
        if not self.config.modules_dir.is_dir():
            return []
        loaded: list[dict[str, Any]] = []
        for path in sorted(self.config.modules_dir.glob("*.py")):
            if path.name.startswith("_") or not _MODULE_NAME_RE.match(path.stem):
                continue
            try:
                loaded.append(await self.load(path.stem))
            except Exception:
                logger.exception("Failed to load module '%s'", path.stem)
        return loaded

    async def shutdown(self) -> None:
        for name in list(self._modules.keys()):
            try:
                await self.unload(name)
            except Exception:
                logger.exception("Failed to unload module '%s' on shutdown", name)

    def _is_owner_or_self(self, message: Any) -> bool:
        from_user = getattr(message, "from_user", None)
        uid = getattr(from_user, "id", None)
        outgoing = bool(getattr(message, "outgoing", False))
        if uid == self.config.allowed_user_id and not outgoing:
            return True
        if outgoing and (uid is None or uid == self.config.self_user_id):
            return True
        return False

    def _format_module_entries(self, info: dict[str, Any]) -> list[str]:
        lines: list[str] = []
        for cmd_info in info["command_docs"]:
            suffix = f" — {html.escape(cmd_info['doc'])}" if cmd_info["doc"] else ""
            lines.append(f"  <code>.{html.escape(cmd_info['command'])}</code>{suffix}")
        for wdoc in info["watchers"]:
            lines.append(f"  <i>watcher</i> — {html.escape(wdoc)}")
        return lines

    def _format_modules_index(self) -> str:
        lines = ["<b>System</b>"]
        for name, doc in _BUILTIN_DOCS.items():
            lines.append(f"<code>.{html.escape(name)}</code> — {html.escape(doc)}")

        mods = self.list_modules()
        lines.append("")
        lines.append("<b>Modules</b>")
        if not mods:
            lines.append("<i>None</i>")
            return f"<blockquote expandable>{'\n'.join(lines)}</blockquote>"

        blocks: list[str] = []
        for m in mods:
            state = "active" if m["active"] else ("loaded" if m["loaded"] else "unloaded")
            desc = f" — {html.escape(m['description'])}" if m["description"] else ""
            block = [f"<b>{html.escape(m['name'])}</b> <i>({state})</i>{desc}"]
            block.extend(self._format_module_entries(m))
            blocks.append("\n".join(block))
        lines.append("\n\n".join(blocks))
        return f"<blockquote expandable>{'\n'.join(lines)}</blockquote>"

    def _format_module_detail(self, name: str) -> str:
        valid = _validate_module_name(name)
        mods = {m["name"]: m for m in self.list_modules()}
        info = mods.get(valid)
        if info is None:
            raise FileNotFoundError(f"Module '{valid}' not found")
        state = "active" if info["active"] else ("loaded" if info["loaded"] else "unloaded")
        lines = [f"<b>{html.escape(info['name'])}</b> <i>({state})</i>"]
        if info["description"]:
            lines.append(html.escape(info["description"]))
        meta = []
        if info["version"]:
            meta.append(f"version: {html.escape(info['version'])}")
        if info["author"]:
            meta.append(f"author: {html.escape(info['author'])}")
        if meta:
            lines.append(f"<i>{' | '.join(meta)}</i>")
        entries = self._format_module_entries(info)
        if entries:
            lines.append("")
            lines.extend(entries)
        return "\n".join(lines)

    async def _handle_builtin(self, client: Any, message: Any, cmd: str, args: str) -> None:
        chat_id = getattr(getattr(message, "chat", None), "id", None)
        if chat_id is None:
            return
        reply_kwargs: dict[str, Any] = {}
        msg_id = getattr(message, "id", None)
        if msg_id is not None:
            reply_kwargs["reply_to_message_id"] = msg_id
        target = args.strip().split()[0] if args.strip() else ""
        try:
            if cmd == "modules":
                text = self._format_module_detail(target) if target else self._format_modules_index()
                reply_kwargs["parse_mode"] = ParseMode.HTML
            elif not target:
                text = f"Usage: .{cmd} <module>"
            elif cmd == "load":
                info = await self.load(target)
                text = f"Loaded {info['name']} ({'active' if info['active'] else 'inactive'})"
            elif cmd == "unload":
                info = await self.unload(target)
                text = f"Unloaded {info['name']}"
            elif cmd == "activate":
                info = await self.activate(target)
                text = f"Activated {info['name']}"
            else:
                info = await self.deactivate(target)
                text = f"Deactivated {info['name']}"
        except Exception as exc:
            text = f"Error: {exc}"
            reply_kwargs.pop("parse_mode", None)
        await client.send_message(chat_id=chat_id, text=text, **reply_kwargs)

    def _schedule_watcher(self, entry: _LoadedModule, watcher: _WatcherEntry, client: Any, message: Any) -> None:
        async def _runner() -> None:
            try:
                await _maybe_await(watcher.handler, client, message)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Watcher error in module '%s'", entry.name)

        task = asyncio.create_task(_runner())
        entry.tasks.add(task)
        task.add_done_callback(entry.tasks.discard)

    async def dispatch_message(self, client: Any, message: Any) -> bool:
        raw_text = getattr(message, "text", None) or getattr(message, "caption", None) or ""
        is_owner = self._is_owner_or_self(message)
        outgoing = bool(getattr(message, "outgoing", False))
        from_user = getattr(message, "from_user", None)
        uid = getattr(from_user, "id", None)

        match = _DOT_CMD_RE.match(raw_text.strip()) if isinstance(raw_text, str) else None
        if match:
            cmd = match.group(1).lower()
            args = (match.group(2) or "").strip()
            if cmd in _BUILTIN_DOCS:
                if is_owner:
                    await self._handle_builtin(client, message, cmd, args)
                    return True
            else:
                for entry in list(self._modules.values()):
                    if not entry.active or entry.context is None:
                        continue
                    for c_entry in entry.context._commands:
                        if c_entry.command != cmd:
                            continue
                        if not c_entry.allow_others and not is_owner:
                            continue
                        try:
                            await _maybe_await(c_entry.handler, client, message, args)
                        except Exception:
                            logger.exception("Command '.%s' failed in module '%s'", cmd, entry.name)
                        return True

        for entry in list(self._modules.values()):
            if not entry.active or entry.context is None:
                continue
            for watcher in entry.context._watchers:
                if outgoing and not watcher.include_outgoing:
                    continue
                if not watcher.allow_others and uid != self.config.allowed_user_id and not (outgoing and watcher.include_outgoing):
                    continue
                self._schedule_watcher(entry, watcher, client, message)

        return False

    async def dispatch_callback(self, bot_client: Any, callback_query: Any) -> bool:
        from_user = getattr(callback_query, "from_user", None)
        uid = getattr(from_user, "id", None)
        data = str(getattr(callback_query, "data", "") or "")
        for entry in list(self._modules.values()):
            if not entry.active or entry.context is None:
                continue
            for cb in entry.context._callbacks:
                if cb.prefix and not data.startswith(cb.prefix):
                    continue
                if not cb.allow_others and uid != self.config.allowed_user_id:
                    continue
                try:
                    await _maybe_await(cb.handler, bot_client, callback_query)
                except Exception:
                    logger.exception("Callback handler failed in module '%s'", entry.name)
                return True
        return False
