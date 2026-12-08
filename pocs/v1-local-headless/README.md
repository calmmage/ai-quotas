# Headless Chrome on the main Mac

```sh
cd ~/calm
uv run --script projects/p-ai-quotas/pocs/v1-local-headless/probe.py
```

The probe opens installed Chrome headless, verifies a local page’s rendered text, and closes its temporary profile. On 20 November 2026 it passed with Chrome 157.0.8103.80. Access to a signed-in Google account requires a persistent profile, as in the [mini attempt](../v2-mini-persistent/README.md).
