# API balance refresh in Chrome

The extension reads the current balance and next expiration from the signed-in provider’s Billing page. It verifies the organization ID before and after the read. A temporary background tab closes after the check. The extension sends only the organization ID, balance and expiration to the local AI quotas dashboard through Chrome’s native messaging host.

## Setup on the main Mac

1. Run `.venv/bin/python -m ai_quotas.billing_capture --install` from `~/calm/projects/p-ai-quotas`. It prints the extension directory and registers the local Chrome host.
2. In each Chrome profile used for billing, open `chrome://extensions`, turn on **Developer mode**, and choose **Load unpacked**. Select the printed directory.
3. Chrome reads balances on extension install, browser startup and once an hour. Open **AI quotas · Billing balances** in the Extensions menu for an immediate refresh. Hover over its toolbar icon to see which accounts refreshed or why a read failed.

Existing OpenAI organization IDs in AI quotas match their accounts automatically. For Claude and newly linked OpenAI organizations, use the ID shown in the provider’s **Organization settings** to map the billing organization to the login in `~/.config/ai-quotas/config.toml`.

```toml
[api_balance_orgs.claude]
"00000000-0000-0000-0000-000000000000" = "account@example.com"
```

The dashboard shows the last verified amount and its observation time. A blocked or signed-out provider page leaves the previous reading in place. The card flags readings older than 24 hours. Keep the signed-in profile on its intended billing organization when using hourly checks.
