"""An in-memory Discord for the tests. The real bot runs on the real discord.py library; only the network is replaced,
so commands, forms, buttons and restarts go through the same code as in production."""
import asyncio
import json

import discord
import discord.webhook.async_ as webhooks

import conftest

GUILD, BACKUPS = 999000111222333444, conftest.BACKUP_CHANNEL               # what conftest.py configures
HUB, OTHER_CHANNEL, BOT_ID, HOST_ROLE = 700000000000000001, 700000000000000002, 800000000000000001, 810000000000000001
FORUM, TEST_FORUM = 700000000000000003, 700000000000000004
WELCOME = 700000000000000005
HANDLERS = ("CommandTree-invoker", "discord-ui-view-dispatch", "discord-ui-modal-dispatch", "discord-ui-dynamic-item")
_counter = [0]


def snowflake() -> int:
    _counter[0] += 1
    return discord.utils.time_snowflake(discord.utils.utcnow()) + _counter[0]


def user_payload(user_id, name, bot=False):
    return {"id": str(user_id), "username": name.lower(), "global_name": name, "discriminator": "0", "avatar": None, "bot": bot}


BOT_USER = user_payload(BOT_ID, "SantaBot", True)


class Person:
    def __init__(self, user_id, name, staff=False):
        self.id, self.name, self.staff = user_id, name, staff

    def member(self):
        return {"user": user_payload(self.id, self.name), "roles": [str(HOST_ROLE)] if self.staff else [],
                "joined_at": "2026-01-01T00:00:00+00:00", "deaf": False, "mute": False, "flags": 0, "permissions": "117760"}


class Channel:
    """A channel as a command option."""

    def __init__(self, channel_id, name, kind):
        self.id, self.name, self.type = channel_id, name, kind


class File:
    """A file attached to a command."""

    def __init__(self, filename, data: bytes):
        self.filename, self.data = filename, data


def buttons(message) -> list:
    """The custom ids of a message's buttons that can be pressed."""
    return [c["custom_id"] for row in (message or {}).get("components", []) for c in row["components"] if not c.get("disabled")]


def _not_found():
    return discord.NotFound(type("R", (), {"status": 404, "reason": "Not Found"})(), {"code": 10003, "message": "Unknown Channel"})


class Reply:
    """What one interaction got back."""

    def __init__(self):
        self.kind, self.message, self.modal, self.ephemeral = None, None, None, False
        self.first, self.choices = None, None      # the first edit of the message, and name suggestions
        self.interaction_id = None

    @property
    def text(self):
        return text_of(self.message) if self.message else ""

    @property
    def asks_to_confirm(self):
        return any(c.get("label") == "Cancel" for row in (self.message or {}).get("components", []) for c in row["components"])

def text_of(message) -> str:
    parts = [message.get("content") or ""]
    for e in message.get("embeds") or []:
        parts += [e.get("title") or "", e.get("description") or ""]
        parts += [f"{f['name']}\n{f['value']}" for f in e.get("fields", [])]
    return "\n".join(p for p in parts if p)


class PretendDiscord:
    def __init__(self, monkeypatch):
        self.messages = {}          # channel id -> {message id: payload}
        self.posts = []             # everything ever sent to a server channel, in order: (channel id, payload, request body)
        self.dms = {}               # user id -> [(content, filename, bytes)]
        self.dm_channels = {}
        self.dm_messages = {}       # user id -> [payload], oldest first, whoever wrote them
        self.files = {}             # attachment url -> bytes
        self.pins = []
        self.replies = {}           # interaction token -> Reply
        self.forbid_channels = set()
        self.closed_dms = False
        self.threads = {}           # thread id -> payload
        self.thread_names = {}      # every thread ever made, in order: id -> name
        self.fail_after = None      # make no more threads once this many exist
        self.slow = False           # let other tasks run while a thread or DM is being sent
        self.hub_channel, self.test_channel = Channel(HUB, "santa", 0), Channel(OTHER_CHANNEL, "other", 0)
        self.welcome_channel = Channel(WELCOME, "welcome", 0)
        self.forum, self.test_forum = Channel(FORUM, "watch-party", 15), Channel(TEST_FORUM, "test-forum", 15)
        self.closed_for = set()     # people who don't accept DMs
        self.fail_updates = False   # refuse to redraw a message in answer to a button or form
        self.forbid_rename = False  # refuse to change a thread
        self.room = {}              # channel id -> how many more messages get through
        self.people = {}
        self.owner = self.person("Owner", staff=True)
        monkeypatch.setattr(webhooks.AsyncWebhookAdapter, "request", self._webhook())

    def person(self, name, staff=False) -> Person:
        p = Person(900000000000000000 + len(self.people) + 1, name, staff)
        self.people[p.id] = p
        return p

    def deny(self, channel_id, **permissions):
        """Takes permissions away from everyone (the bot included) in one channel."""
        deny = str(discord.Permissions(**permissions).value)
        self.bot.get_channel(channel_id)._fill_overwrites(
            {"permission_overwrites": [{"id": str(GUILD), "type": 0, "allow": "0", "deny": deny}]})

    def delete_thread(self, thread_id):
        del self.threads[thread_id], self.messages[thread_id]

    async def connect(self, bot):
        """Does what logging in would do, then runs the bot's own startup."""
        self.bot = bot
        await bot._async_setup_hook()
        bot.http.request = self._http
        bot.http.get_from_cdn = self._download
        bot._connection.user = discord.ClientUser(state=bot._connection, data=BOT_USER)
        bot._connection.application_id = BOT_ID
        perms = str(discord.Permissions(view_channel=True, send_messages=True, embed_links=True, read_message_history=True,
                                        send_messages_in_threads=True).value)
        role = lambda i, n: {"id": str(i), "name": n, "permissions": perms, "position": 0 if i == GUILD else 1, "color": 0,  # noqa: E731
                             "hoist": False, "managed": False, "mentionable": False}
        bot._connection._add_guild_from_data({
            "id": str(GUILD), "name": "server", "owner_id": "1", "roles": [role(GUILD, "@everyone"), role(HOST_ROLE, "Event Host")],
            "channels": [{"id": str(i), "type": 0, "name": n, "position": 0, "permission_overwrites": []} for i, n in ((HUB, "santa"), (OTHER_CHANNEL, "other"), (BACKUPS, "bot-backups"), (WELCOME, "welcome"))] + [
                {"id": str(i), "type": 15, "name": n, "position": 3, "permission_overwrites": [], "available_tags": [], "flags": 0}
                for i, n in ((FORUM, "watch-party"), (TEST_FORUM, "test-forum"))],
            "members": [{"user": BOT_USER, "roles": [], "joined_at": "2026-01-01T00:00:00+00:00", "deaf": False, "mute": False, "flags": 0}],
            "member_count": 1, "emojis": [], "stickers": [], "features": [], "verification_level": 0})
        await bot.setup_hook()
        return bot

    # ---- the network --------------------------------------------------------------------------------------------------

    def _message(self, channel, body, mid=None):
        mid = mid or snowflake()
        return {"id": str(mid), "channel_id": str(channel), "author": BOT_USER, "content": body.get("content") or "",
                "embeds": body.get("embeds") or [], "components": body.get("components") or [], "attachments": [],
                "timestamp": discord.utils.snowflake_time(mid).isoformat(), "edited_timestamp": None, "tts": False,
                "mention_everyone": False, "mentions": [], "mention_roles": [], "pinned": False, "type": 0, "flags": body.get("flags", 0)}

    def attachment(self, filename, data: bytes) -> dict:
        aid = snowflake()
        url = f"https://cdn.test/{aid}/{filename}"
        self.files[url] = data
        return {"id": str(aid), "filename": filename, "size": len(data), "url": url, "proxy_url": url}

    async def _download(self, url):
        return self.files[url]

    def sent_to_bot(self, who, filename, data: bytes):
        """Someone DMs the bot a file of their own."""
        channel = self.dm_channels.setdefault(who.id, snowflake())
        made = self._message(channel, {"content": "here"})
        made["author"] = user_payload(who.id, who.name)
        made["attachments"] = [self.attachment(filename, data)]
        self.dm_messages.setdefault(who.id, []).append(made)

    def _forbidden(self):
        return discord.Forbidden(type("R", (), {"status": 403, "reason": "Forbidden"})(), {"code": 50013, "message": "Missing Permissions"})

    async def _http(self, route, *, files=None, form=None, **kw):
        method, path = route.method, route.path
        body = json.loads(next(p["value"] for p in form if p["name"] == "payload_json")) if form else kw.get("json") or {}
        if method == "PUT" and path.endswith("/commands"):
            return [{"id": str(snowflake()), "application_id": str(BOT_ID), "version": "1", "default_member_permissions": None,
                     "name": c["name"], "description": c["description"], "type": 1} for c in body]
        if path == "/oauth2/applications/@me":
            return {"id": str(BOT_ID), "name": "SantaBot", "icon": None, "description": "", "bot_public": False,
                    "bot_require_code_grant": False, "owner": user_payload(self.owner.id, self.owner.name), "verify_key": "k", "flags": 0}
        if path == "/users/{user_id}":
            uid = int(route.url.rsplit("/", 1)[1])
            return user_payload(uid, self.people[uid].name)
        if path == "/users/@me/channels":
            uid = int(body["recipient_id"])
            if uid not in self.people:
                raise _not_found()
            channel = self.dm_channels.setdefault(uid, snowflake())
            return {"id": str(channel), "type": 1, "recipients": [user_payload(uid, self.people[uid].name)]}
        channel = int(route.channel_id)
        if method == "PATCH" and path == "/channels/{channel_id}":
            if channel not in self.threads:
                raise _not_found()
            if self.forbid_rename:
                raise self._forbidden()
            metadata = self.threads[channel]["thread_metadata"]
            if metadata["archived"] and body.get("archived") is not False:      # Discord's rule for archived threads
                raise discord.HTTPException(type("R", (), {"status": 400, "reason": "Bad Request"})(),
                                            {"code": 50083, "message": "Thread is archived"})
            metadata["archived"] = body.pop("archived", metadata["archived"])
            self.threads[channel].update(body)
            self.thread_names[channel] = self.threads[channel]["name"]
            return self.threads[channel]
        if method == "GET" and path == "/channels/{channel_id}":
            if channel not in self.threads:
                raise _not_found()
            return self.threads[channel]
        if method == "POST" and path == "/channels/{channel_id}/threads":
            assert channel in (FORUM, TEST_FORUM), "threads are only made in a forum"
            if self.slow:
                await asyncio.sleep(0.01)
            if channel in self.forbid_channels or (self.fail_after is not None and len(self.thread_names) >= self.fail_after):
                raise self._forbidden()
            tid = snowflake()
            made = self._message(tid, body["message"], mid=tid)
            self.threads[tid] = {
                "id": str(tid), "guild_id": str(GUILD), "parent_id": str(channel), "owner_id": str(BOT_ID), "type": 11,
                "name": body["name"], "message_count": 1, "member_count": 1, "rate_limit_per_user": 0, "flags": 0,
                "thread_metadata": {"archived": False, "locked": False, "auto_archive_duration": body["auto_archive_duration"],
                                    "archive_timestamp": "2026-01-01T00:00:00+00:00"}}
            self.thread_names[tid] = body["name"]
            self.messages[tid] = {tid: made}
            self.posts.append((tid, made, body["message"]))
            return {**self.threads[tid], "message": made}
        dm_owner = next((u for u, c in self.dm_channels.items() if c == channel), None)
        store = self.messages.setdefault(channel, {})
        if method == "GET" and path == "/channels/{channel_id}/messages":
            if dm_owner is None:                                             # looking for a prediction backup
                return []
            params = kw.get("params") or {}
            history = [m for m in self.dm_messages.get(dm_owner, [])
                       if int(m["id"]) < int(params.get("before") or 2**63)]
            return history[::-1][:int(params.get("limit") or 50)]
        if method == "POST" and path == "/channels/{channel_id}/messages":
            if dm_owner is not None:
                if self.closed_dms or dm_owner in self.closed_for:
                    raise self._forbidden()
                if self.slow:
                    await asyncio.sleep(0.01)
                sent = [(text_of(body), f.filename, f.fp.read()) for f in files or []]
                self.dms.setdefault(dm_owner, []).extend(sent or [(text_of(body), None, None)])
                made = self._message(channel, body)
                made["attachments"] = [self.attachment(name, data) for _, name, data in sent]
                self.dm_messages.setdefault(dm_owner, []).append(made)
                return made
            if channel in self.forbid_channels or self.room.get(channel) == 0:
                raise self._forbidden()
            if channel in self.room:
                self.room[channel] -= 1
            if channel in self.thread_names and channel not in self.threads:
                raise _not_found()
            if channel in self.threads:
                self.threads[channel]["thread_metadata"]["archived"] = False    # a new message reopens a thread
            made = self._message(channel, body)
            made["files_sent"] = [f.filename for f in files or []]
            store[int(made["id"])] = made
            self.posts.append((channel, made, body))
            return made
        mid = int(route.url.split("?")[0].rsplit("/", 1)[1])
        if mid not in store:
            raise discord.NotFound(type("R", (), {"status": 404, "reason": "Not Found"})(), {"code": 10008, "message": "Unknown Message"})
        if method == "PUT" and "/pins/" in path:
            self.pins.append(mid)
            return None
        if method == "PATCH":
            store[mid].update({k: v for k, v in body.items() if k in ("content", "embeds", "components")})
            return store[mid]
        raise AssertionError(f"unexpected request {method} {path}")

    def _webhook(self):
        pretend = self

        async def request(adapter, route, session=None, *, payload=None, multipart=None, files=None, **kw):
            body = json.loads(next(p["value"] for p in multipart if p["name"] == "payload_json")) if multipart else payload or {}
            reply = pretend.replies[route.webhook_token]
            if route.path.endswith("/callback"):
                assert reply.kind is None, "two first responses to one interaction"
                kind, data = body["type"], body.get("data") or {}
                if kind == 7 and pretend.fail_updates:
                    raise pretend._forbidden()
                reply.kind = {4: "reply", 5: "thinking", 6: "deferred", 7: "update", 8: "choices", 9: "form"}[kind]
                if kind == 7 and reply.first is None:
                    reply.first = data
                if kind == 8:
                    reply.choices = data["choices"]
                result = {"interaction": {"id": str(route.webhook_id), "type": 2}, "resource": {"type": kind}}
                if kind in (4, 5):
                    reply.message = pretend._message(HUB, data)
                    reply.ephemeral = bool(data.get("flags", 0) & 64)
                    result["interaction"]["response_message_id"] = reply.message["id"]
                    result["resource"]["message"] = reply.message
                if kind == 7:
                    changes = {k: v for k, v in data.items() if k in ("content", "embeds", "components")}
                    stored = pretend.messages.get(int(reply.message["channel_id"]), {}).get(int(reply.message["id"]))
                    if stored is not None and not reply.message.get("interaction_metadata"):    # a public message changes
                        stored.update(changes)
                    reply.message.update(changes)
                    result["resource"]["message"] = reply.message
                if kind == 9:
                    reply.modal = data
                return result
            if route.method == "POST":                                  # a follow-up message
                reply.message = pretend._message(HUB, body)
                reply.ephemeral = bool(body.get("flags", 0) & 64)
                return reply.message
            reply.message.update({k: v for k, v in body.items() if k in ("content", "embeds", "components")})
            return reply.message

        return request

    # ---- acting as a member -------------------------------------------------------------------------------------------

    async def _dispatch(self, who, kind, data, message=None, channel_id=HUB) -> Reply:
        iid = snowflake()
        reply = Reply()
        reply.interaction_id, reply.channel_id = iid, channel_id
        in_dm = channel_id in self.dm_channels.values()
        channel = self.threads.get(channel_id) or {"id": str(channel_id), "type": 0, "guild_id": str(GUILD), "name": "santa",
                                                   "position": 0}
        if in_dm:
            channel = {"id": str(channel_id), "type": 1, "recipients": [user_payload(who.id, who.name)]}
        payload = {"id": str(iid), "application_id": str(BOT_ID), "type": kind, "token": f"token-{iid}", "version": 1,
                   "guild_id": str(GUILD), "channel_id": str(channel_id), "channel": channel,
                   "member": who.member(), "data": data, "locale": "en-US", "app_permissions": "117760", "entitlements": [],
                   "authorizing_integration_owners": {}, "context": 0, "attachment_size_limit": 10485760}
        if in_dm:
            del payload["guild_id"], payload["member"]
            payload["user"], payload["context"] = who.member()["user"], 1
        if message is not None:
            payload["message"] = message
            reply.message = message
        self.replies[payload["token"]] = reply
        self.bot._connection.parse_interaction_create(payload)
        waited = 0
        while True:      # until the command, button or form handler has finished (not the library's timers)
            running = [t for t in asyncio.all_tasks() if t.get_name().startswith(HANDLERS) and not t.done()]
            if not running or (kind in (2, 3) and reply.kind in ("reply", "thinking", "update") and reply.asks_to_confirm):  # waiting for Confirm
                break
            done, _ = await asyncio.wait(running, timeout=0.01)
            waited = 0 if done else waited + 1
            assert waited < 500, f"a handler is stuck: {[t.get_name() for t in running]}"
        assert reply.kind is not None, "the interaction got no response"
        return reply

    async def command(self, who, name, **options) -> Reply:
        resolved, opts = {}, []
        for key, value in options.items():
            if isinstance(value, File):
                attached = self.attachment(value.filename, value.data)
                resolved.setdefault("attachments", {})[attached["id"]] = attached
                opts.append({"name": key, "type": 11, "value": attached["id"]})
            elif isinstance(value, Person):
                resolved.setdefault("users", {})[str(value.id)] = user_payload(value.id, value.name)
                member = value.member()
                del member["user"]
                resolved.setdefault("members", {})[str(value.id)] = member
                opts.append({"name": key, "type": 6, "value": str(value.id)})
            elif isinstance(value, Channel):
                resolved.setdefault("channels", {})[str(value.id)] = {"id": str(value.id), "type": value.type,
                                                                      "name": value.name, "permissions": "0"}
                opts.append({"name": key, "type": 7, "value": str(value.id)})
            else:
                opts.append({"name": key, "type": 3, "value": value})
        return await self._dispatch(who, 2, {"id": "1", "name": name, "type": 1, "guild_id": str(GUILD), "options": opts, "resolved": resolved})

    async def suggest(self, who, command, field, typed) -> list:
        """What Discord would offer under a command's box while someone types in it."""
        data = {"id": "1", "name": command, "type": 1, "guild_id": str(GUILD),
                "options": [{"name": field, "type": 3, "value": typed, "focused": True}]}
        return (await self._dispatch(who, 4, data)).choices

    async def press(self, who, source, custom_id) -> Reply:
        """Presses a button on a channel message or on an earlier reply."""
        message = source.message if isinstance(source, Reply) else source
        shown = [c["custom_id"] for row in message["components"] for c in row["components"] if not c.get("disabled")]
        found = custom_id if custom_id in shown else next(
            (c["custom_id"] for row in message["components"] for c in row["components"] if c.get("label") == custom_id and not c.get("disabled")), None)
        assert found, f"no enabled button {custom_id!r} on that message (has {shown})"
        # a private reply is one message that its buttons keep editing; a public one is passed as a copy
        copy = message if isinstance(source, Reply) else json.loads(json.dumps(message))
        if isinstance(source, Reply):
            meta = {"id": str(source.interaction_id), "type": 2, "user": who.member()["user"], "authorizing_integration_owners": {}}
            copy["interaction_metadata"], copy["interaction"] = meta, {**meta, "name": "x"}
        return await self._dispatch(who, 3, {"custom_id": found, "component_type": 2}, message=copy,
                                    channel_id=int(copy["channel_id"]))

    async def choose(self, who, source, custom_id, person) -> Reply:
        """Picks a member in a member menu that sits on a message."""
        message = source.message if isinstance(source, Reply) else json.loads(json.dumps(source))
        menu = next(c for row in message["components"] for c in row["components"] if c.get("custom_id") == custom_id)
        assert not menu.get("disabled"), f"the menu {custom_id!r} is disabled"
        member = person.member()
        del member["user"]
        data = {"custom_id": custom_id, "component_type": 5, "values": [str(person.id)],
                "resolved": {"users": {str(person.id): user_payload(person.id, person.name)}, "members": {str(person.id): member}}}
        return await self._dispatch(who, 3, data, message=message, channel_id=int(message["channel_id"]))

    async def submit(self, who, form: Reply, *values) -> Reply:
        """Fills the boxes of a form in order and sends it: text for a text box, a Person for a member picker, a value for
        a menu. A box not given keeps what it was pre-filled with."""
        assert form.kind == "form", f"no form was opened: {form.text!r}"
        supplied, resolved = iter(values), {}

        def pick(person):
            resolved.setdefault("users", {})[str(person.id)] = user_payload(person.id, person.name)
            member = person.member()
            del member["user"]
            resolved.setdefault("members", {})[str(person.id)] = member
            return str(person.id)

        def fill(c):
            if c.get("type") == 4:
                return {**c, "value": next(supplied, c.get("value", ""))}
            if c.get("type") == 3:                      # a menu of choices inside a form
                given = next(supplied, None)
                offered = [o["value"] for o in c["options"]]
                assert given is None or str(given) in offered, f"{given!r} isn't offered: {offered}"
                chosen = [str(given)] if given is not None else [o["value"] for o in c["options"] if o.get("default")]
                return {**c, "values": chosen}
            if c.get("type") == 5:
                given = next(supplied, None)
                chosen = [pick(given)] if given else [pick(self.people[int(d["id"])]) for d in c.get("default_values", [])]
                return {**c, "values": chosen}
            if "components" in c:
                return {**c, "components": [fill(x) for x in c["components"]]}
            if "component" in c:
                return {**c, "component": fill(c["component"])}
            return c

        data = {"custom_id": form.modal["custom_id"], "components": [fill(c) for c in form.modal["components"]]}
        data["resolved"] = resolved
        return await self._dispatch(who, 5, data, message=form.message, channel_id=form.channel_id)


def boxes(form: Reply) -> list:
    """The text boxes of a form."""
    found = []

    def walk(c):
        if c.get("type") in (3, 4, 5):
            found.append(c)
        for child in c.get("components", []):
            walk(child)
        if "component" in c:
            walk(c["component"])

    for c in form.modal["components"]:
        walk(c)
    return found
