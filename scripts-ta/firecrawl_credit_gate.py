#!/usr/bin/env python3
"""Firecrawl credit-state gate shared by producers.

Reads /v2/team/credit-usage (camelCase in v2) and records a small JSON state so
callers can skip paid calls cleanly instead of logging a misleading generic
"render failed". After billingPeriodEnd passes, the next check refreshes
automatically -- no manual intervention required.

Usage:
    from firecrawl_credit_gate import credits_available, reason
    if credits_available(): ...
"""
import json
import os
import time
import urllib.request
from pathlib import Path

STATE = Path.home() / ".hermes/logs/firecrawl-credit-state.json"
ENDPOINT = "https://api.firecrawl.dev/v2/team/credit-usage"


def _key() -> str:
    key = os.environ.get("FIRECRAWL_API_KEY", "").strip()
    if key:
        return key
    env = Path.home() / ".hermes/.env"
    if env.exists():
        for line in env.read_text(errors="ignore").splitlines():
            if line.startswith("FIRECRAWL_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def check(force: bool = False) -> dict:
    """Return {ok, remaining, reset, reason}; cache failures for 30 minutes."""
    now = time.time()
    if STATE.exists() and not force:
        try:
            old = json.loads(STATE.read_text())
            if now - old.get("checked_at", 0) < 1800:
                reset = old.get("reset") or ""
                ok = bool(old.get("remaining", 0) > 0)
                if not ok and reset:
                    try:
                        import datetime as _dt
                        reset_ts = _dt.datetime.fromisoformat(
                            reset.replace("Z", "+00:00")
                        ).timestamp()
                        ok = now >= reset_ts
                    except ValueError:
                        pass
                return {
                    "ok": ok,
                    "remaining": old.get("remaining", 0),
                    "reset": reset,
                    "reason": "" if ok else old.get("reason", "insufficient_credits"),
                }
        except (OSError, ValueError):
            pass

    key = _key()
    if not key:
        return {"ok": False, "remaining": 0, "reset": "", "reason": "no_api_key"}
    try:
        req = urllib.request.Request(
            ENDPOINT, headers={"Authorization": "Bearer " + key}
        )
        data = json.loads(urllib.request.urlopen(req, timeout=20).read())
        d = data.get("data", data) or {}
        remaining = int(d.get("remainingCredits", 0))
        reset = str(d.get("billingPeriodEnd", ""))
        ok = remaining > 0
        reason = "" if ok else "insufficient_credits"
    except Exception as exc:
        return {"ok": False, "remaining": 0, "reset": "", "reason": f"probe_failed: {type(exc).__name__}"}

    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(
        json.dumps(
            {"checked_at": now, "remaining": remaining, "reset": reset, "reason": reason},
            indent=2,
        )
        + "\n"
    )
    return {"ok": ok, "remaining": remaining, "reset": reset, "reason": reason}


def credits_available() -> bool:
    return check()["ok"]


def reason() -> str:
    return check()["reason"]


if __name__ == "__main__":
    result = check(force=True)
    print(json.dumps(result))
