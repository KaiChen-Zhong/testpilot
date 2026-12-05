"""Deterministic browser fixtures with an in-process order API."""

import json
from html import escape

from testpilot.order_rules import cancel_order

URL = "http://testpilot.local/orders/42"
API = "http://testpilot.local/api/orders/42/cancel"


def button(key: str, name: str, action: str, *, alternate=False) -> str:
    attributes = f'data-testid="{key}" data-action="{action}"'
    text = escape(name)
    if alternate:
        return f'<a href="#" role="button" {attributes}>{text}</a>'
    return f"<button {attributes}>{text}</button>"


def document(variant: str) -> str:
    original = button("cancel-order", "Cancel order", "cancel")
    renamed = button("order-cancel-v2", "Cancel order", "cancel")
    relocated = button("void-order", "Cancel this order", "cancel", alternate=True)
    restyled = button("cancel-action-v4", "Cancel", "cancel")
    ambiguous = button("cancel-a", "Cancel order", "cancel")
    ambiguous += button("cancel-b", "Cancel order", "cancel")
    duplicate = original + button("cancel-order", "Cancel order", "cancel")
    decoy = button("cancel-edit", "Cancel editing", "back")
    control = {
        "renamed": renamed,
        "relocated": f"<aside>{relocated}</aside>",
        "restyled": f'<footer class="restyled">{restyled}</footer>',
        "ambiguous": ambiguous,
        "missing": "",
        "duplicate_legacy": duplicate,
        "drift_product_bug": renamed,
    }.get(variant, original)

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Order 42</title>
<style>
  body {{ font: 16px system-ui; margin: 52px; background: #f2f4f8; color: #18243b; }}
  main {{ max-width: 640px; margin: auto; background: white; padding: 32px; }}
  section {{ background: #f8fafc; padding: 20px; }}
  button, a[role=button] {{ background: #8b2542; color: white; border: 0;
    padding: 10px 16px; font: inherit; text-decoration: none; display: inline-block;
    border-radius: 4px; margin: 4px; cursor: pointer; }}
  [data-action=back] {{ background: #354a70; }}
  .restyled {{ text-align: right; }}
  .restyled button {{ background: #a62a36; border-radius: 20px; }}
  #status {{ font-weight: 600; }}
</style></head><body>
<main><h1>Order 42</h1><p>Quantity 2</p><p id="status" role="status">confirmed</p>
<section aria-label="Order actions">{control}</section>
<section aria-label="Order editor">{decoy}</section>
<p id="error" role="alert"></p></main>
<script>
  document.addEventListener('click', async event => {{
    const control = event.target.closest('[data-action]');
    if (!control) return;
    event.preventDefault();
    if (control.dataset.action !== 'cancel') {{
      console.info('Order edit closed');
      return;
    }}
    const response = await fetch('/api/orders/42/cancel', {{
      method: 'POST', headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{order_id: 42}})
    }});
    if (!response.ok) {{
      console.error('Cancellation failed: ' + response.status);
      document.querySelector('#error').textContent = 'Request failed';
      return;
    }}
    const result = await response.json();
    document.querySelector('#status').textContent = result.status;
    console.info('Cancellation result: ' + result.code);
  }});
</script></body></html>"""


class OrderFixture:
    def __init__(self, variant: str):
        self.variant = variant
        self.orders = {}

    def reset(self):
        self.orders[42] = "confirmed"

    def route(self, route, *, transient=False):
        request = route.request
        if request.url == URL and request.method == "GET":
            route.fulfill(status=200, content_type="text/html", body=document(self.variant))
            return
        if request.url != API or request.method != "POST":
            route.abort()
            return
        if transient:
            route.fulfill(status=503, json={"code": "service_unavailable"})
            return
        if json.loads(request.post_data or "{}") != {"order_id": 42}:
            route.fulfill(status=400, json={"code": "bad_order"})
            return
        if self.variant in ("product_bug", "drift_product_bug"):
            result = {"status": "confirmed", "code": "cancelled"}
        else:
            result = cancel_order(self.orders[42])
        self.orders[42] = result["status"]
        route.fulfill(status=200, json=result)
