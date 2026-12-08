# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright==1.63.0"]
# ///
"""A foreground-free smoke test with installed Chrome and a disposable profile."""
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright


def main():
    with TemporaryDirectory(prefix="quota-chrome-") as profile, sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(profile, channel="chrome", headless=True)
        try:
            page = browser.pages[0]
            page.goto("data:text/html,<title>Quota smoke test</title><output>headless ready</output>")
            assert page.title() == "Quota smoke test"
            assert page.locator("output").inner_text() == "headless ready"
            print(f"Headless Chrome {browser.browser.version} rendered the test page.")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
