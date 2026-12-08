"""Reports go to the quiet «AI quotas» feed: a silent comment under this week's channel post."""
from __future__ import annotations

import json
import urllib.parse
from datetime import datetime

import pytest

from ai_quotas import availability, feed_route, notify

tg_kit = pytest.importorskip("tg_kit")
from tg_kit.feeds import Target  # noqa: E402


class Sent:
    def __init__(self, store):
        self.store = store

    def __call__(self, req, timeout=0):
        self.store.append(req)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return b'{"ok": true, "result": {"message_id": 1}}'


def test_reports_become_silent_comments(monkeypatch):
    sent: list = []
    monkeypatch.setattr(feed_route, "route", lambda: Target("FEED", -1002, 41))
    monkeypatch.setattr(notify.urllib.request, "urlopen", Sent(sent))
    assert notify.send_telegram("hello") == "sent"
    body = urllib.parse.parse_qs(sent[0].data.decode())
    assert "botFEED/" in sent[0].full_url and body["chat_id"] == ["-1002"]
    assert json.loads(body["reply_parameters"][0])["message_id"] == 41 and body["disable_notification"] == ["true"]


def test_explicit_route_and_no_feed_keep_calmmage_bot(monkeypatch):
    monkeypatch.setattr(feed_route, "route", lambda: None)
    monkeypatch.setattr(notify, "resolve_telegram", lambda: ("OLD", "291560340"))
    assert notify._target(None, None) == ("OLD", "291560340", {})
    monkeypatch.setattr(feed_route, "route", lambda: Target("FEED", -1002, 41))
    assert notify._target("X", "1") == ("X", "1", {})  # an explicit route is never redirected


def test_weekly_post_lists_every_account(monkeypatch):
    bars = (availability.Bar("Opus", 16, 459e6, "#c38d58"), availability.Bar("Fable", 28, 804e6, "#c6a05d"))
    accounts = [availability.Account("Claude main", "claude", True, bars),
                availability.Account("Codex work", "codex", False, (availability.Bar("", 99, 284e6, "#568fc6"),))]
    monkeypatch.setattr(availability, "load", lambda: (accounts, None))
    caption, _png, notify_me = feed_route.weekly_post(datetime(2026, 12, 7, 8))
    assert notify_me and "week of 7 Dec" in caption
    assert "Claude main: Opus 459M 16% · Fable 804M 28%" in caption and "Small: Codex work 99%" in caption
