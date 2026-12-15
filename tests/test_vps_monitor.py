import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import vps_monitor as vm


RACKNERD_HTML = """
<html><body>
  <div class="pricing-box">
    <h3>1 GB KVM VPS</h3>
    <div class="price">$11.29/yr</div>
    <a href="https://my.racknerd.com/cart.php?a=add&amp;pid=101">Order Now</a>
  </div>
  <div class="pricing-box">
    <h3>3.5 GB KVM VPS</h3>
    <div class="price">$29.99/yr</div>
    <a href="https://my.racknerd.com/cart.php?a=add&amp;pid=103">Order Now</a>
  </div>
</body></html>
"""

WHMCS_CART_IN_STOCK = """
<html><body>
  <h1>Configure Product</h1>
  <p>1 GB KVM VPS - $11.29 USD Annually</p>
  <form method="post" action="cart.php?a=confproduct">
    <input type="hidden" name="token" value="tok_cart_1">
    <input type="hidden" name="configure" value="true">
    <button type="submit">Continue</button>
  </form>
</body></html>
"""

DMIT_GROUP_HTML = """
<html><body>
  <div id="product1" class="product">
    <header><span>PVM.LAX.EB.TINY</span></header>
    <div>Eyeball Network TINY 1 vCore 2GB 20GB SSD 1500GB 2Gbps</div>
    <div class="product-pricing">$ 11.90/Monthly</div>
    <span class="qty">3 Available</span>
    <a href="/cart.php?a=add&amp;pid=201">Order Now</a>
  </div>
  <div id="product2" class="product">
    <header><span>PVM.LAX.EB.WEE</span></header>
    <div>Eyeball Network WEE 1 vCore 1GB 20GB SSD</div>
    <div class="product-pricing">$39.90 USD Annually</div>
    <span class="qty">1 Available</span>
    <a href="/cart.php?a=add&amp;pid=202">Order Now</a>
  </div>
  <div id="product3" class="product">
    <header><span>PVM.LAX.EB.PRO</span></header>
    <div>Eyeball Network</div>
    <div class="product-pricing">$49.90 USD Annually</div>
    <span class="qty">5 Available</span>
    <a href="/cart.php?a=add&amp;pid=203">Order Now</a>
  </div>
</body></html>
"""

BWH_GROUP_HTML = """
<html><body>
  <div id="product1" class="product">
    <header><span>BASIC VPS - SELF-MANAGED - 10G KVM</span></header>
    <div class="product-pricing">$49.99 USD Annually</div>
    <span class="qty">2 Available</span>
    <a href="/cart.php?a=add&amp;pid=301">Order Now</a>
  </div>
  <div id="product2" class="product">
    <header><span>CN2 GIA-E 20G</span></header>
    <div class="product-pricing">$169.99 USD Annually</div>
    <span class="qty">4 Available</span>
    <a href="/cart.php?a=add&amp;pid=302">Order Now</a>
  </div>
</body></html>
"""


class FakeWhmcsClient(vm.HttpClient):
    """In-memory WHMCS session simulator for login, cart add, and ticket creation."""

    def __init__(self) -> None:
        super().__init__(timeout=5)
        self.calls: list[tuple[str, str, dict]] = []
        self.logged_in = False

    def request(self, url, method="GET", data=None, extra_headers=None, timeout=None):
        self.calls.append((method, url, data or {}))
        if "clientarea.php" in url:
            return (
                200,
                url,
                '<form action="dologin.php"><input type="hidden" name="token" value="login_tok"></form>',
            )
        if "dologin.php" in url and method == "POST":
            self.logged_in = True
            return (200, "https://www.dmit.io/clientarea.php", "<a href='logout.php'>Logout</a>")
        if "cart.php?a=add&pid=201" in url and method == "GET":
            return (200, "https://www.dmit.io/cart.php?a=confproduct&i=0", WHMCS_CART_IN_STOCK)
        if "cart.php?a=confproduct" in url and method == "POST":
            return (200, "https://www.dmit.io/cart.php?a=view", "<h1>Order Summary</h1><a href='cart.php?a=checkout'>Checkout</a>")
        if "submitticket.php?step=2" in url and method == "GET":
            return (200, url, '<form><input type="hidden" name="token" value="tkt_tok"></form>')
        if "submitticket.php?step=3" in url and method == "POST":
            return (200, "https://www.dmit.io/viewticket.php?tid=99881", "<p>Ticket Created #TKT-99881</p>")
        return (404, url, "Not Found")


class VpsMonitorTests(unittest.TestCase):
    def test_racknerd_under_20(self):
        pages = {
            "https://www.racknerd.com/vps-specials/": (200, "https://www.racknerd.com/vps-specials/", RACKNERD_HTML),
            "https://my.racknerd.com/cart.php?a=add&pid=101": (200, "https://my.racknerd.com/cart.php?a=add&pid=101", WHMCS_CART_IN_STOCK),
        }
        target = {
            "id": "rn-20",
            "name": "RackNerd < $20",
            "provider": "RackNerd",
            "type": "racknerd_specials",
            "url": "https://www.racknerd.com/vps-specials/",
            "max_price": 20.0,
            "price_op": "lt",
        }
        res = vm.evaluate_target(target, fetcher=lambda u, t, h=None: pages[u])
        self.assertEqual(res.status, "in_stock")
        self.assertEqual(len(res.plans), 1)
        self.assertEqual(res.lowest_in_stock.price, 11.29)

    def test_dmit_eyeball_tiny_and_annual_under_40(self):
        tiny_target = {
            "id": "dmit-tiny",
            "name": "DMIT TINY",
            "provider": "DMIT",
            "type": "whmcs_cart",
            "url": "https://www.dmit.io/cart.php?gid=1",
            "max_price": 11.90,
            "price_op": "lte",
            "billing_cycle": "monthly",
            "required_keywords": ["TINY"],
            "plan_keywords": ["Eyeball", "EB"],
        }
        res_tiny = vm.evaluate_target(tiny_target, fetcher=lambda u, t, h=None: (200, u, DMIT_GROUP_HTML))
        self.assertEqual(res_tiny.status, "in_stock")
        self.assertEqual(res_tiny.lowest_in_stock.price, 11.90)
        self.assertEqual(res_tiny.lowest_in_stock.billing_cycle, "monthly")

        annual_target = {
            "id": "dmit-annual",
            "name": "DMIT Annual < $40",
            "provider": "DMIT",
            "type": "whmcs_cart",
            "url": "https://www.dmit.io/cart.php?gid=1",
            "max_price": 40.0,
            "price_op": "lt",
            "billing_cycle": "yearly",
            "plan_keywords": ["Eyeball", "EB", "WEE"],
        }
        res_annual = vm.evaluate_target(annual_target, fetcher=lambda u, t, h=None: (200, u, DMIT_GROUP_HTML))
        self.assertEqual(res_annual.status, "in_stock")
        self.assertEqual(len(res_annual.plans), 1)
        self.assertEqual(res_annual.lowest_in_stock.price, 39.90)

    def test_bandwagonhost_annual_under_50(self):
        bwh_target = {
            "id": "bwh-50",
            "name": "BWH < $50",
            "provider": "Bandwagon Host",
            "type": "whmcs_cart",
            "url": "https://bwh81.net/cart.php",
            "max_price": 50.0,
            "price_op": "lt",
            "billing_cycle": "yearly",
        }
        res = vm.evaluate_target(bwh_target, fetcher=lambda u, t, h=None: (200, u, BWH_GROUP_HTML))
        self.assertEqual(res.status, "in_stock")
        self.assertEqual(len(res.plans), 1)
        self.assertEqual(res.lowest_in_stock.price, 49.99)

    def test_global_switch_disables_scan(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "state.json"
            summary = vm.run_scan({"enabled": False, "targets": []}, state_path)
            self.assertTrue(summary["skipped"])

    def test_whmcs_cart_and_ticket_and_bark_push(self):
        fake_client = FakeWhmcsClient()
        config = {
            "enabled": True,
            "actions": {
                "add_to_cart_enabled": True,
                "create_ticket_enabled": True,
            },
            "whmcs_accounts": {
                "dmit": {"email": "user@example.com", "password": "secret"}
            },
        }
        plan = vm.PlanMatch(
            name="PVM.LAX.EB.TINY",
            price=11.90,
            currency="USD",
            billing_cycle="monthly",
            url="https://www.dmit.io/cart.php?a=add&pid=201",
            in_stock=True,
            stock_text="3 Available",
        )
        target = {"id": "dmit-tiny", "provider": "DMIT", "whmcs_base_url": "https://www.dmit.io/", "ticket_dept_id": "2"}
        outcome = vm.perform_whmcs_cart_and_ticket(target, plan, config, fake_client)
        self.assertTrue(outcome.cart_added)
        self.assertTrue(outcome.ticket_created)
        self.assertEqual(outcome.ticket_id, "TKT-99881")
        self.assertEqual(outcome.blocked_reason, "")

    def test_price_change_and_bark_notification_with_cooldown(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "state.json"
            sent_payloads: list[tuple[str, dict]] = []

            def fake_bark(endpoint, payload):
                sent_payloads.append((endpoint, payload))

            def fake_action(target, plan, cfg, client):
                return vm.ActionOutcome(
                    target_id=target["id"],
                    plan_name=plan.name,
                    plan_url=plan.url,
                    cart_added=True,
                    cart_message="Added",
                    ticket_created=True,
                    ticket_id="TKT-100",
                    ticket_message="Created",
                )

            cfg = {
                "enabled": True,
                "actions": {"add_to_cart_enabled": True, "create_ticket_enabled": True, "action_cooldown_hours": 24},
                "notifications": {
                    "notify_on_restock": True,
                    "notify_on_price_change": True,
                    "notify_on_ticket_created": True,
                    "bark": {"enabled": True, "base_url": "https://api.day.app", "device_key": "abc123"},
                },
                "targets": [
                    {
                        "id": "bwh-50",
                        "name": "BWH < $50",
                        "provider": "Bandwagon Host",
                        "type": "whmcs_cart",
                        "url": "https://bwh81.net/cart.php",
                        "max_price": 50.0,
                        "price_op": "lt",
                        "billing_cycle": "yearly",
                    }
                ],
            }

            # First scan: restock + cart + ticket -> Bark push #1
            s1 = vm.run_scan(
                cfg,
                state_path,
                fetcher=lambda u, t, h=None: (200, u, BWH_GROUP_HTML),
                action_runner=fake_action,
                bark_poster=fake_bark,
            )
            self.assertTrue(s1["bark_sent"])
            self.assertEqual(len(sent_payloads), 1)
            self.assertIn("工单已创建", sent_payloads[0][1]["title"])

            # Second scan: price drops from $49.99 -> $39.99, cooldown prevents duplicate action, price change triggers Bark #2
            dropped_html = BWH_GROUP_HTML.replace("$49.99", "$39.99")
            s2 = vm.run_scan(
                cfg,
                state_path,
                fetcher=lambda u, t, h=None: (200, u, dropped_html),
                action_runner=fake_action,
                bark_poster=fake_bark,
            )
            self.assertEqual(len(s2["price_changes"]), 1)
            self.assertEqual(len(s2["actions"]), 0)  # cooldown active
            self.assertEqual(len(sent_payloads), 2)
            self.assertIn("价格变动", sent_payloads[1][1]["body"])

    def test_waf_blocks_cart_without_bypass(self):
        class BlockedClient(vm.HttpClient):
            def request(self, url, method="GET", data=None, extra_headers=None, timeout=None):
                return (403, url, "<html><title>Just a moment...</title><div class='cf-turnstile'></div></html>")

        plan = vm.PlanMatch("TINY", 11.90, "USD", "monthly", "https://www.dmit.io/cart.php?a=add&pid=201", True)
        cfg = {
            "actions": {"add_to_cart_enabled": True, "create_ticket_enabled": True},
            "whmcs_accounts": {"dmit": {"email": "a@b.com", "password": "pw"}},
        }
        oc = vm.perform_whmcs_cart_and_ticket({"id": "dmit-tiny", "provider": "DMIT"}, plan, cfg, BlockedClient())
        self.assertFalse(oc.cart_added)
        self.assertFalse(oc.ticket_created)
        self.assertIn("Blocked by anti-bot", oc.blocked_reason)


if __name__ == "__main__":
    unittest.main()
