"""Push an order (its campaigns and line items) to the DSP and save the DSP's IDs back.

Safety rules:
  * an order that is already pushed is never pushed again
  * the order is "claimed" (status PUSHING) before sending, so a double
    click cannot send it twice
  * if the DSP says it already has the order, the OMS just recovers the IDs
  * network trouble is retried a few times, then reported in plain words

Settings (environment variables, not code):
  DSP_URL (default http://localhost:5003), PUSH_RETRIES (3), PUSH_RETRY_WAIT (1.0 seconds)
"""
import json
import os
import time
import urllib.error
import urllib.request

import oms_db

DSP_URL = os.environ.get("DSP_URL", "http://localhost:5003").rstrip("/")
RETRIES = int(os.environ.get("PUSH_RETRIES", "3"))
RETRY_WAIT = float(os.environ.get("PUSH_RETRY_WAIT", "1.0"))
TIMEOUT_SECONDS = 10
PUSHABLE = ("LINE_ITEMS_CREATED", "PUSH_FAILED")


class DspUnreachable(Exception):
    """The DSP could not be reached, or it had an internal error."""


def _send_once(payload):
    request = urllib.request.Request(
        f"{DSP_URL}/api/orders",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as err:          # the DSP answered with an error code
        try:
            body = json.loads(err.read())
        except ValueError:
            body = {}
        if err.code >= 500:
            raise DspUnreachable(f"the DSP reported an internal error ({err.code})")
        return err.code, body
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise DspUnreachable(str(getattr(err, "reason", err)))


def _send_with_retries(payload):
    last_error = None
    for attempt in range(1, RETRIES + 1):
        try:
            return _send_once(payload)
        except DspUnreachable as err:
            last_error = err
            if attempt < RETRIES:
                time.sleep(RETRY_WAIT)
    raise last_error


def _fail(conn, order_id, message):
    with conn:
        conn.execute("UPDATE orders SET status = 'PUSH_FAILED' WHERE order_id = ?", (order_id,))
    oms_db.log_event(conn, order_id, "PUSH_FAILED", message)
    return False, message


def _build_payload(conn, order):
    campaigns = conn.execute(
        "SELECT * FROM campaigns WHERE order_id = ? ORDER BY campaign_pk", (order["order_id"],)
    ).fetchall()
    items = conn.execute(
        "SELECT * FROM line_items WHERE order_id = ? ORDER BY line_item_id", (order["order_id"],)
    ).fetchall()
    by_campaign = {}
    for r in items:
        by_campaign.setdefault(r["campaign_pk"], []).append(r)

    return {
        "order_id": order["order_id"],
        "advertiser": order["advertiser"],
        "name": f"{order['advertiser']}_{order['order_id']}",
        "dsp": order["dsp"],
        "flight_start": order["flight_start"],
        "flight_end": order["flight_end"],
        "total_budget": float(order["total_budget"]),
        "total_impressions": order["total_impressions"],
        "campaigns": [{
            "name": c["name"], "media_type": c["media_type"], "product": c["product"],
            "share_pct": c["share_pct"], "impressions": c["impressions"], "budget": float(c["budget"]),
            "flight_start": order["flight_start"], "flight_end": order["flight_end"],
            "line_items": [{
                "name": r["name"], "media_type": r["media_type"], "product": r["product"],
                "variant": r["variant"], "publisher": r["publisher"], "deal_id": r["deal_id"],
                "audience_targeting": r["audience_targeting"],
                "frequency_cap_per_day": r["frequency_cap_per_day"],
                "impressions": r["impressions"], "budget": float(r["budget"]),
                "flight_start": r["flight_start"], "flight_end": r["flight_end"],
            } for r in by_campaign.get(c["campaign_pk"], [])],
        } for c in campaigns],
    }


def push_order(conn, order_id):
    """Push one order. Returns (True/False, message)."""
    order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    if order is None:
        return False, f"Order {order_id} not found"

    # Claim the order. Only one request can win this.
    with conn:
        claim = conn.execute(
            "UPDATE orders SET status = 'PUSHING' WHERE order_id = ? AND status IN (?, ?)",
            (order_id, *PUSHABLE),
        )
    if claim.rowcount != 1:
        current = conn.execute("SELECT status FROM orders WHERE order_id = ?", (order_id,)).fetchone()["status"]
        pushed = conn.execute("SELECT * FROM dsp_pushes WHERE order_id = ?", (order_id,)).fetchone()
        if pushed:
            message = f"Order {order_id} was already pushed to the DSP, so nothing was sent"
        else:
            message = f"Order {order_id} has status {current}, so it was not pushed"
        oms_db.log_event(conn, order_id, "PUSH_REFUSED", message)
        return False, message

    try:
        payload = _build_payload(conn, order)
        item_count = sum(len(c["line_items"]) for c in payload["campaigns"])
        if not payload["campaigns"] or item_count == 0:
            return _fail(conn, order_id, f"Order {order_id} has no campaigns or line items to push")

        oms_db.log_event(conn, order_id, "PUSH_STARTED",
                         f"sending {len(payload['campaigns'])} campaign(s), {item_count} line item(s) to {DSP_URL}")
        try:
            status, body = _send_with_retries(payload)
        except DspUnreachable as err:
            return _fail(conn, order_id,
                         f"DSP not reachable at {DSP_URL} after {RETRIES} attempt(s) ({err}). "
                         f"Start the DSP and press Push again.")

        if status not in (201, 409):
            problems = body.get("problems") or [body.get("error", f"unexpected answer {status}")]
            return _fail(conn, order_id, "The DSP rejected the order: " + "; ".join(problems))

        returned = body.get("campaigns", [])
        campaign_ids = {c["name"]: c["campaign_id"] for c in returned}
        item_ids = {li["name"]: li["line_item_id"] for c in returned for li in c.get("line_items", [])}
        wanted_campaigns = {c["name"] for c in payload["campaigns"]}
        wanted_items = {li["name"] for c in payload["campaigns"] for li in c["line_items"]}
        if (set(campaign_ids) != wanted_campaigns or set(item_ids) != wanted_items
                or not body.get("advertiser_id")):
            return _fail(conn, order_id, "The DSP did not return IDs for every campaign and line item")

        recovered = status == 409
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO dsp_pushes (order_id, dsp_advertiser_id, pushed_at) VALUES (?, ?, ?)",
                (order_id, body["advertiser_id"], oms_db._now()),
            )
            for name, dsp_id in campaign_ids.items():
                conn.execute(
                    "UPDATE campaigns SET dsp_campaign_id = ?, status = 'PUSHED' WHERE order_id = ? AND name = ?",
                    (dsp_id, order_id, name),
                )
            for name, dsp_id in item_ids.items():
                conn.execute(
                    "UPDATE line_items SET dsp_line_item_id = ?, status = 'PUSHED' WHERE order_id = ? AND name = ?",
                    (dsp_id, order_id, name),
                )
            conn.execute("UPDATE orders SET status = 'PUSHED_TO_DSP' WHERE order_id = ?", (order_id,))
            conn.execute(
                "INSERT INTO audit_log (logged_at, order_id, event, detail) VALUES (?, ?, ?, ?)",
                (oms_db._now(), order_id, "PUSH_RECOVERED" if recovered else "PUSHED_TO_DSP",
                 f"advertiser {body['advertiser_id']}, {len(campaign_ids)} campaign ID(s) and "
                 f"{len(item_ids)} line item ID(s) saved"
                 + (" (the DSP already had this order)" if recovered else "")),
            )
        verb = "was already in the DSP; IDs recovered" if recovered else "pushed to the DSP"
        return True, (f"Order {order_id} {verb}: {len(campaign_ids)} campaign(s) and "
                      f"{len(item_ids)} line items")

    except Exception as err:   # anything unexpected must never leave the order stuck on PUSHING
        return _fail(conn, order_id, f"Unexpected error while pushing: {err}")


def push_all_ready(conn):
    """Push every order that is ready. Returns (pushed_count, failed_count, messages)."""
    ids = [r["order_id"] for r in conn.execute(
        "SELECT order_id FROM orders WHERE status IN (?, ?) ORDER BY loaded_at, order_id", PUSHABLE)]
    pushed, failed, messages = 0, 0, []
    for order_id in ids:
        ok, message = push_order(conn, order_id)
        messages.append(message)
        pushed += ok
        failed += (not ok)
    return pushed, failed, messages
