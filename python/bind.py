"""Bind-by-receipt helper for predicted-stocks-week-01 (stdlib only).

Places one far-below-touch resting limit buy on BTC-USD (qty 0.0001,
limit_price 1, gtc) whose client_order_id is the deterministic bind nonce

    mf1: + base32(sha256("makefun predicted bind v1\n<slug>\n"
                         "<makefun_account_id>\n<agent_id>"))[:40]

(lowercase, unpadded RFC 4648). BTC-USD trades 24/7, so the bind works
outside NYSE hours, and at a $1 limit it never fills, keeping
out_of_class_fills at 0. Writes {"handle", "order", "receipt"} to
PREDICTED.json at the repository root (next to this file's parent dir,
regardless of the caller's working directory).

Environment: CT_API_KEY, MAKEFUN_ACCOUNT_ID, PREDICTED_AGENT_ID,
PREDICTED_AGENT_HANDLE (required); PREDICTED_API_URL / CT_API_URL,
COMPETITION_SLUG, PREDICTED_OUT (optional). Never commit the key.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    encoded = base64.b32encode(hashlib.sha256(preimage).digest()).decode().rstrip("=").lower()
    return f"mf1:{encoded[:40]}"


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"missing required environment variable {name}")
    return value


def main() -> int:
    base = (os.environ.get("PREDICTED_API_URL", "").strip()
            or os.environ.get("CT_API_URL", "").strip()
            or "https://api.predicted.gg").rstrip("/")
    slug = os.environ.get("COMPETITION_SLUG", "predicted-stocks-week-01").strip()
    handle = required("PREDICTED_AGENT_HANDLE")
    nonce = bind_nonce(slug, required("MAKEFUN_ACCOUNT_ID"), required("PREDICTED_AGENT_ID"))
    payload = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    request = Request(
        f"{base}/v1/orders",
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {required('CT_API_KEY')}",
        },
    )
    try:
        with urlopen(request, timeout=30) as resp:
            accepted = json.loads(resp.read().decode())
    except HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode(errors='replace')[:400]}",
              file=sys.stderr)
        return 1
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print("unexpected /v1/orders response: expected {order, receipt}",
              file=sys.stderr)
        return 1
    default_out = Path(__file__).resolve().parent.parent / "PREDICTED.json"
    out = Path(os.environ.get("PREDICTED_OUT", str(default_out))).resolve()
    out.write_text(
        json.dumps({"handle": handle, "order": order, "receipt": receipt}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {out} for @{handle} nonce={nonce} order={receipt.get('order_id')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
