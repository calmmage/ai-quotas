# Mac mini Chrome sign-in

Open [Screen Sharing on the mini](vnc://100.111.73.11) from a tailnet Mac. The mini’s private Chrome window opens Google’s account chooser. Sign in or add the intended Google accounts there. The sign-in stays on the mini.

Run these commands from the main Mac. The first opens or reuses the sign-in window. Run the second after completing sign-in, then inspect the account by its exact email.

```sh
ssh mini 'cd ~/calm && uv run --script projects/p-ai-quotas/pocs/v2-mini-persistent/quota_chrome.py login'
ssh mini 'cd ~/calm && uv run --script projects/p-ai-quotas/pocs/v2-mini-persistent/quota_chrome.py finish-login'
ssh mini 'cd ~/calm && uv run --script projects/p-ai-quotas/pocs/v2-mini-persistent/quota_chrome.py inspect ACCOUNT_EMAIL'
```

The Chrome profile is stored privately on the mini under `~/Library/Application Support/Calm/google-quota-browser/profile`. Headless reads launch installed Chrome with Playwright’s private pipe. The visible login uses regular Chrome. The probe returns the Google One membership label when the signed-in Google Account matches the requested address. Billing details may require additional account-specific views.

On 20 November 2026, Chrome 157.0.8103.79 preserved a benign storage marker across a headed-to-headless restart. The private browser opened Google Accounts sign-in. Re-run the continuity check once the visible window has closed.

```sh
ssh mini 'cd ~/calm && uv run --script projects/p-ai-quotas/pocs/v2-mini-persistent/quota_chrome.py verify'
```
