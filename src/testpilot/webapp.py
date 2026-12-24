"""Live stateful FastAPI checkout & order-management web application for real HTTP UI testing."""

from __future__ import annotations

import socket
import threading
import time
from contextlib import contextmanager
from html import escape

import httpx
import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

LIVE_RELEASES = (
    "v1_green",
    "v2_renamed_testid",
    "v3_removed_testid_role",
    "v4_removed_testid_input_label",
    "v5_relocated_multi",
    "v6_restyled_multi",
    "v7_ambiguous_buttons",
    "v8_missing_control",
    "v9_product_bug",
    "v9b_drift_product_bug",
    "v10_transient_503",
)


def _render_checkout_html(release: str) -> str:
    # Default v1_green controls
    coupon_input = (
        '<label for="coupon-field">Promo code</label>'
        '<input id="coupon-field" type="text" data-testid="coupon-input" '
        'placeholder="Enter promo code" />'
    )
    apply_btn = (
        '<button type="button" data-testid="apply-coupon" data-action="apply-coupon">'
        "Apply promo</button>"
    )
    shipping_select = (
        '<label for="shipping-field">Shipping method</label>'
        '<select id="shipping-field" data-testid="shipping-select" data-action="shipping">'
        '<option value="standard">Standard ($12)</option>'
        '<option value="express">Express ($25)</option>'
        "</select>"
    )
    cancel_btn = (
        '<button type="button" data-testid="cancel-order" data-action="cancel">'
        "Cancel order</button>"
    )
    extra_css = ""

    if release == "v2_renamed_testid":
        cancel_btn = (
            '<button type="button" data-testid="order-cancel-v2" data-action="cancel">'
            "Cancel order</button>"
        )
    elif release == "v3_removed_testid_role":
        # data-testid completely removed by frontend refactor -> must heal to role+name!
        cancel_btn = (
            '<button type="button" class="danger-cta" data-action="cancel">Cancel order</button>'
        )
    elif release == "v4_removed_testid_input_label":
        # Both input and button lost data-testid -> must heal input via label & button via role!
        coupon_input = (
            '<label for="promo-box">Promo code</label>'
            '<input id="promo-box" type="text" placeholder="Enter promo code" />'
        )
        apply_btn = (
            '<button type="button" class="primary-cta" data-action="apply-coupon">'
            "Apply promo</button>"
        )
    elif release == "v5_relocated_multi":
        shipping_select = (
            '<div class="delivery-wrap">'
            '<label for="ship-v2">Shipping method</label>'
            '<select id="ship-v2" data-testid="delivery-tier-v2" data-action="shipping">'
            '<option value="standard">Standard ($12)</option>'
            '<option value="express">Express ($25)</option>'
            "</select></div>"
        )
        cancel_btn = (
            '<aside><a href="#" role="button" data-testid="void-order" data-action="cancel">'
            "Cancel this order</a></aside>"
        )
    elif release == "v6_restyled_multi":
        coupon_input = (
            '<label for="voucher-in">Promo code</label>'
            '<input id="voucher-in" type="text" data-testid="promo-code-v3" '
            'placeholder="Enter promo code" />'
        )
        shipping_select = (
            '<label for="ship-v3">Shipping method</label>'
            '<select id="ship-v3" data-testid="shipping-mode-v3" data-action="shipping">'
            '<option value="standard">Standard ($12)</option>'
            '<option value="express">Express ($25)</option>'
            "</select>"
        )
        cancel_btn = (
            '<footer class="restyled"><button type="button" '
            'data-testid="cancel-action-v4" data-action="cancel">Cancel order</button></footer>'
        )
        extra_css = ".restyled button { background: #a62a36; border-radius: 20px; }"
    elif release == "v7_ambiguous_buttons":
        cancel_btn = (
            '<button type="button" data-testid="cancel-a" data-action="cancel">'
            "Cancel order</button>"
            '<button type="button" data-testid="cancel-b" data-action="cancel">'
            "Cancel order</button>"
        )
    elif release == "v8_missing_control":
        cancel_btn = ""
    elif release == "v9b_drift_product_bug":
        cancel_btn = (
            '<button type="button" data-testid="order-cancel-v2" data-action="cancel">'
            "Cancel order</button>"
        )

    decoy_cancel = (
        '<button type="button" data-testid="cancel-edit" data-action="back">Cancel editing</button>'
    )
    decoy_search = (
        '<label for="catalog-q">Catalog search</label>'
        '<input id="catalog-q" type="text" data-testid="catalog-search" placeholder="Search SKU" />'
    )

    rel_js = escape(release)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Order 42 Checkout ({rel_js})</title>
<style>
  body {{ font: 15px system-ui, sans-serif; margin: 32px; background: #f3f5f9; color: #16213e; }}
  main {{ max-width: 740px; margin: auto; background: #fff; padding: 28px; border-radius: 10px; }}
  section {{ background: #f8fafc; padding: 16px; margin: 14px 0; border-radius: 8px; }}
  label {{ display: inline-block; margin-right: 8px; font-weight: 600; }}
  input, select {{ padding: 8px 10px; border: 1px solid #cbd5e1;
    border-radius: 4px; margin-right: 8px; }}
  button, a[role=button] {{ background: #8b2542; color: #fff; border: 0; padding: 9px 15px;
    border-radius: 4px; cursor: pointer; text-decoration: none; display: inline-block; }}
  button[data-action="apply-coupon"] {{ background: #1d4ed8; }}
  button[data-action="back"] {{ background: #475569; }}
  .meta span {{ margin-right: 16px; font-weight: 600; }}
  {extra_css}
</style></head><body>
<main data-release="{rel_js}">
  <h1>Order #42 Checkout</h1>
  <div class="meta">
    Status: <span id="status" role="status">confirmed</span>
    Discount: <span id="discount">0</span>
    Shipping: <span id="shipping">standard</span>
    Total: <span id="total">11200</span>
  </div>
  <section aria-label="Promo section">
    {coupon_input}
    {apply_btn}
  </section>
  <section aria-label="Shipping section">
    {shipping_select}
  </section>
  <section aria-label="Order actions">
    {cancel_btn}
  </section>
  <section aria-label="Order editor">
    {decoy_cancel}
    {decoy_search}
  </section>
  <p id="error" role="alert"></p>
</main>
<script>
  const release = "{rel_js}";
  document.addEventListener('click', async event => {{
    const el = event.target.closest('[data-action]');
    if (!el) return;
    event.preventDefault();
    const action = el.dataset.action;
    if (action === 'back') {{
      console.info('Order edit closed');
      return;
    }}
    if (action === 'apply-coupon') {{
      const input = document.querySelector('section[aria-label="Promo section"] input');
      const code = input ? input.value.trim() : '';
      const resp = await fetch('/api/orders/42/coupon?release=' + encodeURIComponent(release), {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{code}})
      }});
      const data = await resp.json();
      if (!resp.ok) {{
        document.querySelector('#error').textContent = data.error || 'Coupon error';
        return;
      }}
      document.querySelector('#discount').textContent = String(data.discount_cents);
      document.querySelector('#total').textContent = String(data.total_cents);
      return;
    }}
    if (action === 'cancel') {{
      const resp = await fetch('/api/orders/42/cancel?release=' + encodeURIComponent(release), {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{order_id: 42}})
      }});
      const data = await resp.json();
      if (!resp.ok) {{
        console.error('Cancel failed: ' + resp.status);
        document.querySelector('#error').textContent = 'Cancel failed: ' + resp.status;
        return;
      }}
      document.querySelector('#status').textContent = data.status;
    }}
  }});
  document.addEventListener('change', async event => {{
    const el = event.target.closest('select[data-action="shipping"]');
    if (!el) return;
    const resp = await fetch('/api/orders/42/shipping?release=' + encodeURIComponent(release), {{
      method: 'POST', headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{method: el.value}})
    }});
    const data = await resp.json();
    if (resp.ok) {{
      document.querySelector('#shipping').textContent = data.shipping_method;
      document.querySelector('#total').textContent = String(data.total_cents);
    }}
  }});
</script></body></html>"""


def create_demo_app() -> FastAPI:
    app = FastAPI(title="TestPilot Live Order Checkout App")

    def _fresh_order() -> dict:
        return {
            "order_id": 42,
            "status": "confirmed",
            "subtotal_cents": 10000,
            "coupon": None,
            "discount_cents": 0,
            "shipping_method": "standard",
            "shipping_cents": 1200,
            "total_cents": 11200,
        }

    state = {"order": _fresh_order(), "transient_fired": False}

    def _recalc() -> None:
        o = state["order"]
        o["shipping_cents"] = 2500 if o["shipping_method"] == "express" else 1200
        o["total_cents"] = o["subtotal_cents"] - o["discount_cents"] + o["shipping_cents"]

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/orders/42", response_class=HTMLResponse)
    def order_page(release: str = Query(default="v1_green")):
        return HTMLResponse(_render_checkout_html(release))

    @app.get("/api/orders/42")
    def get_order():
        return state["order"]

    @app.post("/api/orders/42/reset")
    def reset_order(reset_transient: bool = Query(default=False)):
        state["order"] = _fresh_order()
        if reset_transient:
            state["transient_fired"] = False
        return state["order"]

    @app.post("/api/orders/42/coupon")
    async def apply_coupon(request: Request):
        body = await request.json()
        code = str(body.get("code", "")).strip().upper()
        if code != "SAVE10":
            return JSONResponse({"error": "invalid_coupon"}, status_code=400)
        state["order"]["coupon"] = code
        state["order"]["discount_cents"] = 1000
        _recalc()
        return state["order"]

    @app.post("/api/orders/42/shipping")
    async def set_shipping(request: Request):
        body = await request.json()
        method = str(body.get("method", "standard"))
        if method not in ("standard", "express"):
            return JSONResponse({"error": "invalid_shipping"}, status_code=400)
        state["order"]["shipping_method"] = method
        _recalc()
        return state["order"]

    @app.post("/api/orders/42/cancel")
    async def cancel(release: str = Query(default="v1_green")):
        if release == "v10_transient_503" and not state["transient_fired"]:
            state["transient_fired"] = True
            return JSONResponse({"code": "service_unavailable"}, status_code=503)
        if release in ("v9_product_bug", "v9b_drift_product_bug"):
            # Simulated product defect: returns 200 but fails to mutate order status!
            return {"status": "confirmed", "code": "cancelled"}
        state["order"]["status"] = "cancelled"
        return {"status": "cancelled", "code": "cancelled"}

    return app


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def live_demo_server(host: str = "127.0.0.1", port: int | None = None):
    """Run the real FastAPI checkout web app over TCP localhost for browser replay."""
    chosen_port = port or _pick_free_port()
    app = create_demo_app()
    config = uvicorn.Config(app, host=host, port=chosen_port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://{host}:{chosen_port}"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(f"{base_url}/health", timeout=0.5)
            if resp.status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    else:
        server.should_exit = True
        raise RuntimeError("Live demo FastAPI server failed to start")
    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)
