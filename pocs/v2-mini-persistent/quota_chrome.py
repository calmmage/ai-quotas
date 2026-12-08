# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright==1.63.0"]
# ///
"""Run on the remote Mac mini. Keep the browser profile outside the checkout."""
import argparse
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path
from urllib.parse import quote, urlencode

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
ROOT = Path.home() / "Library/Application Support/Calm/google-quota-browser"
PROFILE = ROOT / "profile"
PID_FILE = ROOT / "login.pid"
LOGIN = "https://accounts.google.com/AccountChooser?" + urlencode(
    {"hl": "en", "continue": "https://one.google.com/home?hl=en"}
)


def login_pid():
    if not PID_FILE.exists():
        return None
    pid = int(PID_FILE.read_text())
    process = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                             capture_output=True, text=True)
    if CHROME in process.stdout and f"--user-data-dir={PROFILE}" in process.stdout:
        return pid
    PID_FILE.unlink(missing_ok=True)
    return None


def launch_login():
    if login_pid():
        print("The Google sign-in window is already open.")
        return
    process = subprocess.Popen(
        [CHROME, f"--user-data-dir={PROFILE}", "--no-first-run",
         "--no-default-browser-check", "--new-window", LOGIN],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True,
    )
    PID_FILE.write_text(str(process.pid))
    time.sleep(1)
    if process.poll() is not None:
        raise SystemExit("Chrome exited early. Check whether the private profile is in use.")
    print("Google sign-in opened in the mini’s private Chrome window.")


def finish_login():
    pid = login_pid()
    if not pid:
        return
    os.kill(pid, signal.SIGTERM)
    for _ in range(100):
        if not login_pid():
            return
        time.sleep(0.1)
    raise SystemExit("Chrome is still saving this profile. Close its window on the mini.")


def verify(p):
    """Store an innocuous marker headed, then read it back after a headless restart."""
    probe = ROOT / "continuity.html"
    probe.write_text("<title>Quota profile test</title><output>browser ready</output>")
    for headed in (True, False):
        context = p.chromium.launch_persistent_context(str(PROFILE), channel="chrome",
                                                       headless=not headed)
        try:
            page = context.pages[0]
            page.goto(probe.as_uri())
            if headed:
                page.evaluate("localStorage.setItem('quota-continuity', 'ok')")
            else:
                assert page.evaluate("localStorage.getItem('quota-continuity')") == "ok"
                print(f"Headed → headless continuity verified in Chrome {context.browser.version}.")
        finally:
            context.close()


def inspect(p, email):
    context = p.chromium.launch_persistent_context(str(PROFILE), channel="chrome", headless=True)
    try:
        page = context.pages[0]
        page.goto("https://one.google.com/home?hl=en&authuser=" + quote(email), wait_until="domcontentloaded")
        identity = page.get_by_role("button", name=re.compile(r"Google (?:Account|account):"))
        try:
            identity.first.wait_for(timeout=15000)
        except PlaywrightTimeout:
            print(json.dumps({"account": email, "status": "sign-in or membership page unavailable"}))
            return
        label = identity.first.get_attribute("aria-label") or identity.first.inner_text()
        if email.casefold() not in label.casefold():
            print(json.dumps({"account": email, "status": "Google opened a different account"}))
            return
        content = page.locator("body").inner_text()
        plan = re.search(r"(?:Current plan|Current membership)\s*\n([^\n]+)(?:\n(\([\d.]+ [GMT]B\)))?", content, re.I)
        print(json.dumps({"account": email, "status": "signed in", "membership":
                          " ".join(part.strip() for part in plan.groups() if part) if plan else None}))
    finally:
        context.close()


def main():
    os.umask(0o077)
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    PROFILE.mkdir(exist_ok=True, mode=0o700)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("verify", "login", "finish-login", "inspect"))
    parser.add_argument("email", nargs="?")
    args = parser.parse_args()
    if args.action == "login":
        launch_login()
        return
    if args.action == "finish-login":
        finish_login()
        return
    if login_pid():
        raise SystemExit("Sign-in window is open. After signing in, run finish-login for headless access.")
    with sync_playwright() as p:
        if args.action == "verify":
            verify(p)
        elif args.email:
            inspect(p, args.email)
        else:
            parser.error("inspect requires the Google account email")


if __name__ == "__main__":
    main()
