#!/usr/bin/env python3
"""Watch subscribed Naver Premium Content channels and notify Telegram."""

from __future__ import annotations

import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHANNELS_PATH = ROOT / "premium_channels.json"
STATE_PATH = ROOT / "premium_seen.json"
ENV_PATH = ROOT / "telegram.env"
BASE = "https://contents.premium.naver.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://contents.premium.naver.com/",
    "Accept-Language": "ko-KR,ko;q=0.9",
}

ITEM_RE = re.compile(
    r'href="/(?P<path>[^"]+)/contents/(?P<id>[A-Za-z0-9]+)"[^>]*class="content_text_link".*?'
    r'<strong class="content_title">\s*(?P<title>.*?)\s*</strong>.*?'
    r'<span class="content_info_text">(?P<date>\d{4}\.\d{2}\.\d{2}\.)</span>',
    re.S,
)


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


def list_posts(channel: dict) -> list[dict]:
    path = channel["path"].strip("/")
    page = fetch(f"{BASE}/{path}/contents")
    posts = []
    seen = set()
    for match in ITEM_RE.finditer(page):
        post_id = match.group("id")
        if post_id in seen:
            continue
        seen.add(post_id)
        title = html.unescape(re.sub(r"\s+", " ", match.group("title"))).strip()
        posts.append(
            {
                "id": post_id,
                "title": title,
                "date": match.group("date"),
                "channel": channel["name"],
                "url": f"{BASE}/{path}/contents/{post_id}",
            }
        )
    if not posts:
        raise RuntimeError(f"{channel['name']} 글 목록을 읽지 못했습니다.")
    return posts


def telegram_request(token: str, method: str, payload: dict | None = None) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = None
    headers = {}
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
    text = (
        f"새 글 · {post['channel']}\n"
        f"{post['title']}\n"
        f"{post['date']}\n"
        f"{post['url']}"
    )
    telegram_request(
        token,
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": "true",
        },
    )


def check_once(state: dict, channels: list[dict], token: str, chat_id: str) -> str:
    seeded = bool(state.get("seeded"))
    known = set(state.get("ids") or [])
    fresh: list[dict] = []

    for channel in channels:
        posts = list_posts(channel)
        for post in posts:
            if post["id"] not in known:
                fresh.append(post)
                known.add(post["id"])
        latest = posts[0]
        log(f"{channel['name']} 최신 글: {latest['title']} ({latest['date']})")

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

    fresh.sort(key=lambda item: item["id"])
    if not token:
        for post in fresh:
            log(f"새 글 발견, 텔레그램 설정 대기: {post['channel']} / {post['title']}")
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
        log(f"텔레그램 전송: {post['channel']} / {post['title']}")
    state["ids"] = sorted(sent_ids | known)
    save_json(STATE_PATH, state)
    return chat_id


def main() -> int:
    once = "--once" in sys.argv
    config = load_json(CHANNELS_PATH, {})
    channels = config.get("channels") or []
    interval = int(config.get("interval_seconds") or 180)
    if not channels:
        log("감시할 채널이 없습니다.")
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
            chat_id = check_once(state, channels, token, chat_id)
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
