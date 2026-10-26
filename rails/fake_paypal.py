"""rails/fake_paypal.py — a fake PayPal sandbox transport (a callable: method, url, headers, body -> status, bytes).

Shared by the tests and by scripts/demo-paypal.py, so the demo runs against exactly what the tests run against.
No network. Shapes from vendor/paypal/*.json. Not PayPal: it says what the spec says, not what the live sandbox does.
"""
import json

from rails import paypal


class FakePayPal:
    """Records every call; answers like the sandbox would (shapes from vendor/paypal/*.json)."""

    def __init__(self):
        self.calls = []
        self.invoice = {"id": "INV2-AAAA-BBBB-CCCC-DDDD", "status": "DRAFT", "detail": {"reference": "INV-0101", "currency_code": "USD"}}
        self.verification = "SUCCESS"
        self.oauth_status = 200

    def __call__(self, method, url, headers, body):
        path = url.replace(paypal.SANDBOX, "")
        self.calls.append((method, path, headers, body))
        if path == "/v1/oauth2/token":
            return self.oauth_status, json.dumps({"access_token": "A21-token", "expires_in": 32400}).encode()
        if path == "/v2/invoicing/invoices" and method == "POST":
            return 201, json.dumps(self.invoice).encode()
        if path.endswith("/send"):
            self.invoice["status"] = "SENT"
            return 200, json.dumps({"href": "https://www.sandbox.paypal.com/invoice/p/#X"}).encode()
        if path.endswith("/remind"):
            return 204, b""
        if path == "/v1/notifications/verify-webhook-signature":
            return 200, json.dumps({"verification_status": self.verification}).encode()
        if method == "GET" and path.startswith("/v2/invoicing/invoices/"):
            return 200, json.dumps(self.invoice).encode()
        return 404, b"{}"

    def paths(self):
        return [(m, p) for m, p, _, _ in self.calls]


class FakeSandbox(FakePayPal):
    """The same fake with a book of many invoices: create assigns an id and keeps detail.reference from the body;
    send, remind and GET work by id. Token and webhook verification are FakePayPal's."""

    def __init__(self):
        super().__init__()
        self.book, self._n = {}, 0

    def __call__(self, method, url, headers, body):
        path = url.replace(paypal.SANDBOX, "")
        if path == "/v2/invoicing/invoices" and method == "POST":
            self.calls.append((method, path, headers, body))
            self._n += 1
            inv = json.loads(body)
            inv.update(id=f"INV2-DEMO-{self._n:04d}", status="DRAFT")
            self.book[inv["id"]] = inv
            return 201, json.dumps(inv).encode()
        pid = path.split("/")[4] if path.startswith("/v2/invoicing/invoices/") else None
        if pid is None:
            return super().__call__(method, url, headers, body)
        self.calls.append((method, path, headers, body))
        inv = self.book.get(pid)
        if inv is None:
            return 404, b"{}"
        if path.endswith("/send"):
            inv["status"] = "SENT"
            return 200, json.dumps({"href": f"https://www.sandbox.paypal.com/invoice/p/#{pid}"}).encode()
        if path.endswith("/remind"):
            return 204, b""
        return 200, json.dumps(inv).encode()

    def pay(self, pid):
        """The debtor pays in full: what PayPal would report after the payment."""
        inv = self.book[pid]
        inv["status"] = "PAID"
        inv["payments"] = {"paid_amount": dict(inv["items"][0]["unit_amount"])}
