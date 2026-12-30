"""MailFlow 4.8.x. Commands return JSON, with one cursor per account."""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from html.parser import HTMLParser
from uuid import UUID

sys.dont_write_bytecode = True
# Windows CRT misreads IANA TZ values (e.g. Asia/Tokyo) as UTC. Use Windows local time.
if sys.platform == "win32" and "/" in os.environ.get("TZ", ""):
    os.environ.pop("TZ")
from client import Problem, connect

MESSAGES = "mail/messages"
ACTIONS = ("read", "unread", "star", "unstar", "archive", "move", "category")
CATEGORIES = ("primary", "automated", "newsletter", "promotion", "social")


def uid(value):
    return str(UUID(value))


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("status")
    commands.add_parser("accounts")
    commands.add_parser("folders").add_argument("account", type=uid)
    for name in ("daily", "unread", "search", "inbox"):
        p = commands.add_parser(name)
        p.add_argument("--account", type=uid)
        p.add_argument("--limit", type=int, default=30, help="1..100 per account")
        p.add_argument("--offset", type=int, default=0)
        if name == "daily":
            dates = p.add_mutually_exclusive_group()
            dates.add_argument("--date", type=date.fromisoformat, help="local YYYY-MM-DD")
            dates.add_argument("--end", type=datetime.fromisoformat, help="freeze 24h window")
        if name == "search":
            p.add_argument("query", help="MailFlow search without in: operators")
            p.add_argument("--all-folders", action="store_true")
        if name == "inbox":
            p.add_argument("--category", choices=CATEGORIES)
    p = commands.add_parser("body")
    p.add_argument("id", type=uid)
    p.add_argument("--offset", type=int, default=0)
    p = commands.add_parser("organize", allow_abbrev=False)
    p.add_argument("action", choices=ACTIONS)
    p.add_argument("ids", type=uid, nargs="+")
    p.add_argument("--folder")
    p.add_argument("--category", choices=CATEGORIES)
    p.add_argument("--confirm", help="preview fingerprint for exactly these messages and action")
    a = parser.parse_args(argv)
    if getattr(a, "offset", 0) < 0 or not 1 <= getattr(a, "limit", 1) <= 100:
        parser.error("invalid offset/limit")
    if a.cmd == "search":
        if not 2 <= len(a.query.strip()) <= 500 or re.search(r"\bin:", a.query, re.I):
            parser.error("enter 2..500 characters, no in: or -in:")
    if a.cmd == "organize":
        if (a.action == "move") != bool(a.folder) or (a.action == "category") != bool(a.category):
            parser.error("move needs --folder, category needs --category, no other targets")
        if len(set(a.ids)) != len(a.ids) or len(a.ids) > 30:
            parser.error("use up to 30 distinct IDs per preview")
    return a


def window(args):
    if args.date:
        start = datetime.combine(args.date, time.min)
        return start.astimezone(), (start + timedelta(days=1)).astimezone()
    end = (args.end or datetime.now()).astimezone(timezone.utc)
    return (end - timedelta(hours=24)).astimezone(), end.astimezone()


def compact(client, row):
    result = {k: row[k] for k in ("id", "account_id", "folder", "from_name", "from_email",
              "subject", "date", "snippet", "is_read", "is_starred", "category",
              "has_attachments", "message_id", "in_reply_to", "thread_id") if row.get(k) is not None}
    result["link"] = client.origin + "/?m=" + uid(row["id"])
    return result


def listing(client, a, accounts):
    active = [ac for ac in accounts if ac["enabled"] and (not a.account or a.account == ac["id"])]
    if not active:
        raise Problem("No matching enabled account.")
    result = {"disabled": [x["email_address"] for x in accounts if not x["enabled"]],
              "accounts": [], "errors": [], "messages": []}
    params = dict(limit=a.limit + 1, offset=a.offset)
    if not getattr(a, "all_folders", False):
        params["folder"] = "INBOX"
    if a.cmd == "daily":
        start, end = window(a)
        result.update(start=start.isoformat(), end=end.isoformat())
        params["q"] = f"after:{start.isoformat()} before:{end.isoformat()}"
    elif a.cmd == "search":
        params["q"] = a.query.strip()
    else:
        params.update(unreadOnly="true" if a.cmd == "unread" else "false",
                      threaded="false", sort="date", dir="desc")
        if getattr(a, "category", None):
            params["category"] = a.category
    counts = {}
    if a.cmd in ("daily", "unread"):
        try:
            counts = client.call("mail/unread-counts")
        except Problem as exc:
            if str(exc).startswith(("HTTP 429", "HTTP 401", "HTTP 403")):
                raise
            result["errors"].append({"counts": str(exc)})
    for index, ac in enumerate(active):
        key = ac["id"]
        info = {"account": key, "email": ac["email_address"], "last_sync": ac.get("last_sync"),
                "sync_error": bool(ac.get("sync_error"))}
        result["accounts"].append(info)
        if counts:
            snap = counts["snapshots"].get(key, {})
            info.update(current_unread=counts["byAccount"].get(key), stale=snap.get("stale", True))
        try:
            path = "search" if "q" in params else MESSAGES
            rows = client.call(path, accountId=key, **params)["messages"]
            if any(m["account_id"] != key or ("folder" in params and m["folder"] != "INBOX")
                   or (a.cmd == "unread" and m["is_read"]) for m in rows):
                raise Problem("Unexpected result scope. Discarded this page.")
            page = [compact(client, m) for m in rows[:a.limit]]
            info.update(returned=len(page), unread=sum(not m["is_read"] for m in page),
                        next_offset=a.offset + a.limit if len(rows) > a.limit else None)
            result["messages"].extend(page)
        except Problem as exc:
            result["errors"].append({"account": key, "error": str(exc)})
            if str(exc).startswith(("HTTP 429", "HTTP 401", "HTTP 403")):
                result["skipped"] = [x["email_address"] for x in active[index + 1:]]
                break
    return result


class Plain(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self.hidden = max(self.hidden - 1, 0)

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())


def body(client, a):
    meta = compact(client, client.call(f"{MESSAGES}/{a.id}"))
    content = client.call(f"{MESSAGES}/{a.id}/body")
    text = (content.get("text") or "").strip()
    if not text:
        parser = Plain()
        parser.feed(content.get("html") or "")
        text = " ".join(parser.parts)
    end = a.offset + 5000
    return dict(message=meta, text=text[a.offset:end], length=len(text),
                next_offset=end if end < len(text) else None)


def folders(client, account):
    return [{k: f.get(k) for k in ("path", "special_use", "no_select")}
            for f in client.call(f"accounts/{account}/folders")]


def organize(client, a, accounts):
    if "organize" not in client.call("api-tokens/self")["scopes"]:
        raise Problem("Missing organize scope.")
    enabled = {x["id"]: x["email_address"] for x in accounts if x["enabled"]}
    messages = []
    for mid in a.ids:
        row = client.call(f"{MESSAGES}/{mid}")
        if row["id"] != mid or row["account_id"] not in enabled or row["folder"] != "INBOX":
            raise Problem("Only messages in enabled inboxes can be organized.")
        message = compact(client, row)
        message["account_email"] = enabled[row["account_id"]]
        messages.append(message)
    if a.action == "move":
        for key in {m["account_id"] for m in messages}:
            target = next((f for f in folders(client, key) if f["path"] == a.folder), None)
            if (not target or target["no_select"] or a.folder.upper() == "INBOX"
                    or (target["special_use"] or "").lower() in
                    (r"\trash", r"\junk", r"\drafts", r"\all", r"\flagged")
                    or re.search(r"(?i)(^|[/\\.])(trash|deleted( items| messages)?|spam|junk( email)?|drafts?|snoozed|垃圾邮件|垃圾箱|已删除|草稿箱)$", a.folder)):
                raise Problem("Missing, non-selectable or protected destination.")
    plan = dict(action=a.action, folder=a.folder, category=a.category, messages=messages)
    fingerprint = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()[:20]
    if a.confirm is None:
        return dict(preview=plan, fingerprint=fingerprint)
    if a.confirm != fingerprint:
        raise Problem("Preview changed. Review again before confirming.")
    changed = []
    unchanged = []
    try:
        if a.action == "category":
            for m in messages:
                if m.get("category") == a.category:
                    unchanged.append(m["id"])
                    continue
                r = client.call(f"{MESSAGES}/{m['id']}/category", "PATCH", {"category": a.category})
                if not r["ok"] or r["category"] != a.category:
                    raise Problem("Unexpected category response.")
                changed.append(m["id"])
        else:
            opts = {"ids": a.ids}
            op = a.action
            if op in ("read", "unread", "star", "unstar"):
                field = "read" if op.endswith("read") else "starred"
                desired = not op.startswith("un")
                unchanged = [m["id"] for m in messages if m["is_" + field] == desired]
                opts = {"ids": [key for key in a.ids if key not in unchanged], field: desired}
                op = "read" if field == "read" else "star"
            if op == "move":
                opts["folder"] = a.folder
            if opts["ids"]:
                r = client.call(f"{MESSAGES}/bulk-{op}", "POST", opts)
                if not r["ok"]:
                    raise Problem("Write not confirmed.")
                changed = r[{"archive": "archived", "move": "moved"}.get(op, "updated")]
        errors = []
    except (Problem, KeyError, TypeError, ValueError) as exc:
        errors = [str(exc) if isinstance(exc, Problem) else "Unexpected response"]
    missing = [mid for mid in a.ids if mid not in changed and mid not in unchanged]
    if missing:
        errors.append("Unconfirmed or not attempted. Inspect current state. Do not retry automatically.")
    return dict(confirmed_by_server=changed, already_set=unchanged, unconfirmed=missing, errors=errors)


def run(client, a):
    if a.cmd == "status":
        return client.status()
    if a.cmd == "body":
        return body(client, a)
    accounts = client.call("accounts")
    if a.cmd == "accounts":
        return [{"id": ac["id"], "email": ac["email_address"], "enabled": ac["enabled"],
                 "last_sync": ac.get("last_sync"), "sync_error": bool(ac.get("sync_error"))}
                for ac in accounts]
    if a.cmd == "folders":
        if a.account not in {ac["id"] for ac in accounts if ac["enabled"]}:
            raise Problem("Unknown or disabled account.")
        return folders(client, a.account)
    if a.cmd == "organize":
        return organize(client, a, accounts)
    return listing(client, a, accounts)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    args = arguments()
    try:
        output = run(connect(), args)
        print(json.dumps(output, ensure_ascii=False, separators=(",", ":")))
        if isinstance(output, dict) and output.get("errors"):
            sys.exit(2)
    except Problem as exc:
        sys.exit(str(exc))
    except (KeyError, ValueError, TypeError):
        sys.exit("Unexpected MailFlow response. Stop and check server compatibility.")
