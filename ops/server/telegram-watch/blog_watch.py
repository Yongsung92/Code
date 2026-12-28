#!/usr/bin/env python3
"""Naver 블로그(RSS)에 새 글이 올라오면 텔레그램으로 알린다."""

from __future__ import annotations

import email.utils
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHANNELS_PATH = ROOT / "blog_channels.json"
STATE_PATH = ROOT / "blog_seen.json"
ENV_PATH = ROOT / "telegram.env"
RSS_URL = "https://rss.blog.naver.com/{blog_id}.xml"
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8",
}


def log(message: str) -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def load_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_env() -> dict[str, str]:
    values: dict[str, str] = {}
    if not ENV_PATH.exists():
        return values
    for raw in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as res:
        return res.read().decode("utf-8", "replace")


def parse_date(raw: str) -> tuple:
    if not raw:
        return "", 0.0
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        return dt.strftime("%Y.%m.%d"), dt.timestamp()
    except (TypeError, ValueError):
        return raw.strip(), 0.0


def list_posts(blog: dict) -> list:
    blog_id = blog["id"]
    root = ET.fromstring(fetch(RSS_URL.format(blog_id=blog_id)))
    posts, seen = [], set()
    for item in root.findall(".//item"):
        link = (item.findtext("guid") or item.findtext("link") or "").strip()
        if not link:
            continue
        link = link.split("?", 1)[0]
        if link in seen:
            continue
        seen.add(link)
        date_text, ts = parse_date((item.findtext("pubDate") or "").strip())
        posts.append({
            "id": link,
            "title": " ".join((item.findtext("title") or "").split()),
            "date": date_text,
            "ts": ts,
            "blog": blog.get("name") or blog_id,
            "url": link,
        })
    if not posts:
        raise RuntimeError(f"{blog_id} RSS에서 글 목록을 읽지 못했습니다.")
    return posts


def telegram_request(token: str, method: str, payload: dict | None = None) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data, headers = None, {}
    if payload is not None:
        data = urllib.parse.urlencode(payload).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as res:
        body = json.loads(res.read().decode("utf-8"))
    if not body.get("ok"):
        raise RuntimeError(body.get("description") or "텔레그램 요청이 실패했습니다.")
    return body


def resolve_chat_id(token: str, chat_id: str) -> str:
    if chat_id:
        return chat_id
    body = telegram_request(token, "getUpdates")
    for update in reversed(body.get("result") or []):
        message = update.get("message") or update.get("channel_post") or {}
        chat = message.get("chat") or {}
        if chat.get("id") is not None:
            found = str(chat["id"])
            log(f"텔레그램 채팅을 찾았습니다: {found}")
            return found
    return ""


def send_telegram(token: str, chat_id: str, post: dict) -> None:
    text = f"새 글 · {post['blog']}\n{post['title']}\n{post['date']}\n{post['url']}"
    telegram_request(token, "sendMessage", {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": "true",
    })


def check_once(state: dict, blogs: list, token: str, chat_id: str) -> str:
    seeded = bool(state.get("seeded"))
    known = set(state.get("ids") or [])
    fresh = []
    for blog in blogs:
        try:
            posts = list_posts(blog)
        except (urllib.error.URLError, TimeoutError, RuntimeError, ET.ParseError) as exc:
            log(f"{blog.get('name') or blog.get('id')} 확인 실패: {exc}")
            continue
        for post in posts:
            if post["id"] not in known:
                fresh.append(post)
                known.add(post["id"])
        latest = posts[0]
        log(f"{blog['name']} 최신 글: {latest['title']} ({latest['date']})")

    if not seeded:
        state["ids"] = sorted(known)
        state["seeded"] = True
        save_json(STATE_PATH, state)
        log(f"기존 글 {len(known)}개를 기록했습니다. 이후 새 글만 알립니다.")
        return chat_id

    if not fresh:
        state["ids"] = sorted(known)
        save_json(STATE_PATH, state)
        log("새 글이 없습니다.")
        return chat_id

    fresh.sort(key=lambda item: item["ts"])
    if not token:
        for post in fresh:
            log(f"새 글 발견, 텔레그램 설정 대기: {post['blog']} / {post['title']}")
        return chat_id

    chat_id = resolve_chat_id(token, chat_id)
    if not chat_id:
        for post in fresh:
            log(f"새 글 발견, 봇에게 먼저 메시지를 보내 주세요: {post['title']}")
        return chat_id

    sent_ids = set(state.get("ids") or [])
    for post in fresh:
        send_telegram(token, chat_id, post)
        sent_ids.add(post["id"])
        log(f"텔레그램 전송: {post['blog']} / {post['title']}")
        state["ids"] = sorted(sent_ids)
        save_json(STATE_PATH, state)
    return chat_id


def main() -> int:
    once = "--once" in sys.argv
    config = load_json(CHANNELS_PATH, {})
    blogs = config.get("blogs") or []
    interval = int(config.get("interval_seconds") or 180)
    if not blogs:
        log("감시할 블로그가 없습니다.")
        return 1

    env = load_env()
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = env.get("TELEGRAM_CHAT_ID", "")
    if token:
        log("텔레그램 설정을 읽었습니다.")
    else:
        log("telegram.env 에 봇 토큰이 없어 새 글은 기록만 합니다.")

    state = load_json(STATE_PATH, {"seeded": False, "ids": []})
    while True:
        try:
            chat_id = check_once(state, blogs, token, chat_id)
            state = load_json(STATE_PATH, state)
            env = load_env()
            token = env.get("TELEGRAM_BOT_TOKEN", token)
            chat_id = env.get("TELEGRAM_CHAT_ID", chat_id) or chat_id
        except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError) as exc:
            log(f"확인 실패: {exc}")
        if once:
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
