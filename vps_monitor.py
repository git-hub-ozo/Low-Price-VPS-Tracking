#!/usr/bin/env python3
"""Hourly low-cost VPS stock & price-change monitor with WHMCS cart/ticket automation and Bark alerts.

Zero third-party dependencies (Python 3.9+ stdlib only).
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import html as html_lib
from html.parser import HTMLParser
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import HTTPCookieProcessor, Request, build_opener

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

WAF_STRONG_MARKERS = (
    "cf-browser-verification",
    "cf-chl-bypass",
    "cf-turnstile",
    "__cf_chl_opt",
    "just a moment...",
    "attention required! | cloudflare",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
    "g-recaptcha",
    "hcaptcha",
)

OUT_OF_STOCK_MARKERS = (
    "out of stock",
    "currently out of stock",
    "sold out",
    "0 available",
    "缺货",
    "无货",
    "已售罄",
)

IN_STOCK_MARKERS = (
    "configure product",
    "order summary",
    "choose billing cycle",
    "add to cart",
    "checkout",
    "order now",
)

CURRENCY_SYMBOLS = {
    "$": "USD",
    "USD": "USD",
    "€": "EUR",
    "EUR": "EUR",
    "£": "GBP",
    "GBP": "GBP",
    "¥": "CNY",
    "CNY": "CNY",
    "RMB": "CNY",
}

PRICE_RE = re.compile(
    r"(?P<prefix>USD|EUR|GBP|CNY|RMB|\$|€|£|¥)\s*"
    r"(?P<amount>\d+(?:,\d{3})*(?:\.\d{1,2})?)"
    r"(?:\s*(?P<suffix>USD|EUR|GBP|CNY|RMB))?"
    r"(?:\s*(?:/|per)?\s*(?P<cycle>yr|year|annually|annual|mo|month|monthly|quarter|quarterly))?",
    re.IGNORECASE,
)

STOCK_COUNT_RE = re.compile(r"(\d+)\s+Available", re.IGNORECASE)
TOKEN_INPUT_RE = re.compile(
    r"""<input[^>]*name=["']token["'][^>]*value=["']([^"']+)["']""",
    re.IGNORECASE,
)
FORM_ACTION_RE = re.compile(
    r"""<form[^>]*action=["']([^"']*)["'][^>]*>""",
    re.IGNORECASE,
)
HIDDEN_INPUT_RE = re.compile(
    r"""<input[^>]*type=["']hidden["'][^>]*name=["']([^"']+)["'][^>]*value=["']([^"']*)["']""",
    re.IGNORECASE,
)
TICKET_ID_RE = re.compile(r"(?:Ticket\s*#|#)\s*([A-Z0-9-]{4,16})", re.IGNORECASE)
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")

VOID_HTML_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img",
    "input", "link", "meta", "param", "source", "track", "wbr",
}
CONTAINER_HTML_TAGS = {"div", "li", "article", "tr", "section"}
TITLE_HTML_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6", "header", "strong", "b"}


@dataclass
class PlanMatch:
    name: str
    price: Optional[float]
    currency: str
    billing_cycle: str
    url: str
    in_stock: bool
    stock_text: str = ""
    raw_text: str = ""


@dataclass
class PriceChange:
    target_id: str
    target_name: str
    plan_name: str
    url: str
    old_price: Optional[float]
    new_price: float
    currency: str
    billing_cycle: str
    in_stock: bool


@dataclass
class ActionOutcome:
    target_id: str
    plan_name: str
    plan_url: str
    cart_added: bool = False
    cart_message: str = ""
    ticket_created: bool = False
    ticket_id: str = ""
    ticket_message: str = ""
    blocked_reason: str = ""


@dataclass
class CheckResult:
    target_id: str
    target_name: str
    provider: str
    url: str
    status: str  # in_stock | out_of_stock | blocked | error | unknown
    plans: list[PlanMatch] = field(default_factory=list)
    lowest_in_stock: Optional[PlanMatch] = None
    message: str = ""
    checked_at: str = ""


Fetcher = Callable[[str, int, Optional[dict[str, str]]], tuple[int, str, str]]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def strip_html(raw: str) -> str:
    no_script = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.I | re.S)
    text = TAG_RE.sub(" ", no_script)
    text = html_lib.unescape(text)
    return WS_RE.sub(" ", text).strip()


class HttpClient:
    """Cookie-aware HTTP client built on urllib."""

    def __init__(self, timeout: int = 15) -> None:
        self.timeout = timeout
        self.cookie_jar = CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(self.cookie_jar))

    def request(
        self,
        url: str,
        method: str = "GET",
        data: Optional[dict[str, Any]] = None,
        extra_headers: Optional[dict[str, str]] = None,
        timeout: Optional[int] = None,
    ) -> tuple[int, str, str]:
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
        }
        if extra_headers:
            headers.update(extra_headers)
        encoded: Optional[bytes] = None
        if data is not None:
            encoded = urlencode(data).encode("utf-8")
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")

        req = Request(url, data=encoded, headers=headers, method=method)
        req_timeout = timeout or self.timeout
        try:
            with self.opener.open(req, timeout=req_timeout) as resp:
                raw = resp.read()
                charset = resp.headers.get_content_charset() or "utf-8"
                return resp.status, resp.geturl(), raw.decode(charset, errors="replace")
        except HTTPError as exc:
            raw = exc.read() if exc.fp else b""
            body = raw.decode("utf-8", errors="replace")
            return exc.code, exc.geturl() or url, body
        except URLError as exc:
            raise RuntimeError(f"Network error requesting {url}: {exc.reason}") from exc

    def fetch(
        self,
        url: str,
        timeout: int = 15,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> tuple[int, str, str]:
        return self.request(url, method="GET", extra_headers=extra_headers, timeout=timeout)


def detect_waf_or_captcha(status_code: int, html_text: str) -> Optional[str]:
    """Detect Cloudflare/WAF/CAPTCHA/2FA gates without attempting any bypass."""
    lower = html_text.lower()
    for marker in WAF_STRONG_MARKERS:
        if marker in lower:
            return f"Blocked by anti-bot/CAPTCHA/2FA gate (matched '{marker}', HTTP {status_code})"
    if status_code in (403, 429, 503):
        return f"Access blocked or rate-limited (HTTP {status_code})"
    return None


def parse_all_prices(text: str) -> list[tuple[float, str, str]]:
    """Extract all valid prices (amount, currency, billing_cycle) from text."""
    results: list[tuple[float, str, str]] = []
    for match in PRICE_RE.finditer(text):
        amount = float(match.group("amount").replace(",", ""))
        symbol = (match.group("suffix") or match.group("prefix") or "$").upper()
        currency = CURRENCY_SYMBOLS.get(symbol, symbol)
        cycle = (match.group("cycle") or "").lower()
        if cycle in ("yr", "year", "annually", "annual"):
            cycle = "yearly"
        elif cycle in ("mo", "month", "monthly"):
            cycle = "monthly"
        elif cycle in ("quarter", "quarterly"):
            cycle = "quarterly"
        elif cycle in ("semi-annually", "semiannually"):
            cycle = "semi-annually"
        results.append((amount, currency, cycle))
    return results


def parse_price(text: str, preferred_cycle: Optional[str] = None) -> Optional[tuple[float, str, str]]:
    """Extract a valid price (amount, currency, billing_cycle), preferring preferred_cycle if given."""
    prices = parse_all_prices(text)
    if not prices:
        return None
    if preferred_cycle:
        for p in prices:
            if p[2].lower() == preferred_cycle.lower():
                return p
    return prices[0]


def matches_filters(
    text: str,
    any_keywords: list[str],
    required_keywords: list[str],
) -> bool:
    lower = text.lower()
    if required_keywords and not all(kw.lower() in lower for kw in required_keywords):
        return False
    if any_keywords and not any(kw.lower() in lower for kw in any_keywords):
        return False
    return True


def matches_billing_cycle(cycle: str, expected_cycle: Optional[str]) -> bool:
    if not expected_cycle:
        return True
    if not cycle:
        return False
    return cycle.lower() == expected_cycle.lower()


def within_price_limit(
    price: Optional[float],
    max_price: Optional[float],
    price_op: str = "lt",
) -> bool:
    if max_price is None:
        return True
    if price is None:
        return False
    if price_op == "lte":
        return price <= max_price
    return price < max_price


def pick_lowest_in_stock(plans: list[PlanMatch]) -> Optional[PlanMatch]:
    available = [p for p in plans if p.in_stock]
    if not available:
        return None
    return min(
        available,
        key=lambda p: (p.price is None, p.price if p.price is not None else float("inf")),
    )


class _PlanCardHTMLParser(HTMLParser):
    """Extract balanced product cards containing WHMCS cart links."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.stack: list[dict[str, Any]] = []
        self.by_url: dict[str, dict[str, Any]] = {}
        self.linkless_products: list[dict[str, Any]] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag_l = tag.lower()
        if tag_l in ("script", "style"):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if self.stack:
            candidate_link = ""
            if tag_l == "a":
                candidate_link = attr_map.get("href", "")
            elif tag_l in ("input", "button"):
                onclick = attr_map.get("onclick", "")
                m = re.search(r"""['"]([^'"]*cart\.php\?[^'"]*(?:pid=|a=add)[^'"]*)['"]""", onclick, re.I)
                if m:
                    candidate_link = m.group(1)
            link_l = candidate_link.lower()
            if "cart.php" in link_l and ("pid=" in link_l or "a=add" in link_l):
                self.stack[-1]["links"].append(urljoin(self.base_url, candidate_link))

        if tag_l in VOID_HTML_TAGS:
            return

        self.stack.append(
            {
                "tag": tag_l,
                "id": attr_map.get("id", ""),
                "class": attr_map.get("class", ""),
                "text_parts": [],
                "links": [],
                "titles": [],
                "title_buf": [] if tag_l in TITLE_HTML_TAGS else None,
            }
        )

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not self.stack:
            return
        self.stack[-1]["text_parts"].append(data)
        self.stack[-1]["text_parts"].append(" ")
        for node in reversed(self.stack):
            if node["title_buf"] is not None:
                node["title_buf"].append(data)
                break

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in ("script", "style"):
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0 or not self.stack:
            return

        idx = -1
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == tag_l:
                idx = i
                break
        if idx == -1:
            return

        while len(self.stack) > idx:
            node = self.stack.pop()
            text = WS_RE.sub(" ", "".join(node["text_parts"])).strip()
            unique_links = list(dict.fromkeys(node["links"]))
            if node["title_buf"] is not None:
                t = WS_RE.sub(" ", "".join(node["title_buf"])).strip()
                if t:
                    node["titles"].append(t)

            class_tokens = set(node["class"].lower().split())
            is_whmcs_product = bool(
                re.match(r"^product\d+$", node["id"], re.I)
                or "product" in class_tokens
            )
            if node["tag"] in CONTAINER_HTML_TAGS:
                if len(unique_links) == 1:
                    href = unique_links[0]
                    parsed = parse_price(text)
                    title = node["titles"][0] if node["titles"] else text[:80]
                    self.by_url[href] = {
                        "name": title or "VPS Plan",
                        "url": href,
                        "text": text,
                        "price": parsed[0] if parsed else None,
                        "currency": parsed[1] if parsed else "USD",
                        "billing_cycle": parsed[2] if parsed else "",
                    }
                elif is_whmcs_product and not unique_links and text:
                    parsed = parse_price(text)
                    title = node["titles"][0] if node["titles"] else text[:80]
                    self.linkless_products.append(
                        {
                            "name": title or "VPS Plan",
                            "url": self.base_url,
                            "text": text,
                            "price": parsed[0] if parsed else None,
                            "currency": parsed[1] if parsed else "USD",
                            "billing_cycle": parsed[2] if parsed else "",
                        }
                    )

            if self.stack:
                parent = self.stack[-1]
                if text:
                    parent["text_parts"].append(text)
                    parent["text_parts"].append(" ")
                parent["links"].extend(node["links"])
                parent["titles"].extend(node["titles"])


def extract_plan_cards(html_text: str, base_url: str) -> list[dict[str, Any]]:
    """Extract balanced product/plan cards containing WHMCS cart links."""
    parser = _PlanCardHTMLParser(base_url)
    parser.feed(html_text)
    parser.close()
    cards = list(parser.by_url.values())
    if not cards and parser.linkless_products:
        return parser.linkless_products
    for item in parser.linkless_products:
        if all(item["name"] != c["name"] and item["text"] not in c["text"] for c in cards):
            cards.append(item)
    return cards


def _evaluate_whmcs_single_text(text: str) -> tuple[bool, str]:
    lower = text.lower()
    count_match = STOCK_COUNT_RE.search(text)
    if count_match:
        qty = int(count_match.group(1))
        if qty <= 0:
            return False, f"{qty} Available"
        return True, f"{qty} Available"
    for marker in OUT_OF_STOCK_MARKERS:
        if marker in lower:
            return False, marker
    for marker in IN_STOCK_MARKERS:
        if marker in lower:
            return True, marker
    return False, "No clear stock marker found"


def _filter_card(card: dict[str, Any], target: dict[str, Any]) -> bool:
    any_kw = target.get("plan_keywords", [])
    req_kw = target.get("required_keywords", [])
    if not matches_filters(card["text"], any_kw, req_kw):
        return False
    expected_cycle = target.get("billing_cycle")
    if expected_cycle:
        matched = parse_price(card["text"], preferred_cycle=expected_cycle)
        if matched and matched[2].lower() == expected_cycle.lower():
            card["price"], card["currency"], card["billing_cycle"] = matched
        elif not matches_billing_cycle(card["billing_cycle"], expected_cycle):
            return False
    return within_price_limit(
        card["price"],
        target.get("max_price"),
        target.get("price_op", "lt"),
    )


def check_whmcs_cart(
    target: dict[str, Any],
    status_code: int,
    final_url: str,
    html_text: str,
) -> CheckResult:
    """Parse either a WHMCS group/catalog page or a single product cart page."""
    target_id = target["id"]
    target_name = target["name"]
    provider = target.get("provider", "WHMCS")
    url = target["url"]

    waf_reason = detect_waf_or_captcha(status_code, html_text)
    if waf_reason:
        return CheckResult(
            target_id=target_id,
            target_name=target_name,
            provider=provider,
            url=url,
            status="blocked",
            message=waf_reason,
            checked_at=utc_now_iso(),
        )
    if status_code >= 400:
        return CheckResult(
            target_id=target_id,
            target_name=target_name,
            provider=provider,
            url=url,
            status="error",
            message=f"HTTP {status_code} requesting {final_url}",
            checked_at=utc_now_iso(),
        )

    lower_final = final_url.lower()
    lower_url = url.lower()
    is_group = (
        "gid=" in lower_final
        or "gid=" in lower_url
        or ("pid=" not in lower_final and "a=add" not in lower_final and "pid=" not in lower_url)
    )

    if is_group:
        cards = extract_plan_cards(html_text, final_url)
        matched_plans: list[PlanMatch] = []
        for card in cards:
            if not _filter_card(card, target):
                continue
            in_stock, stock_note = _evaluate_whmcs_single_text(card["text"])
            if not in_stock and stock_note == "No clear stock marker found" and "pid=" in card["url"].lower():
                in_stock = True
                stock_note = "Order link active"
            matched_plans.append(
                PlanMatch(
                    name=card["name"] or target_name,
                    price=card["price"],
                    currency=card["currency"],
                    billing_cycle=card["billing_cycle"],
                    url=card["url"],
                    in_stock=in_stock,
                    stock_text=stock_note,
                    raw_text=card["text"],
                )
            )
        lowest = pick_lowest_in_stock(matched_plans)
        if lowest:
            return CheckResult(
                target_id=target_id,
                target_name=target_name,
                provider=provider,
                url=url,
                status="in_stock",
                plans=matched_plans,
                lowest_in_stock=lowest,
                message=f"Found {sum(1 for p in matched_plans if p.in_stock)} matching plan(s) in stock.",
                checked_at=utc_now_iso(),
            )
        if matched_plans:
            return CheckResult(
                target_id=target_id,
                target_name=target_name,
                provider=provider,
                url=url,
                status="out_of_stock",
                plans=matched_plans,
                message=f"Matched {len(matched_plans)} plan(s), all out of stock.",
                checked_at=utc_now_iso(),
            )
        return CheckResult(
            target_id=target_id,
            target_name=target_name,
            provider=provider,
            url=url,
            status="unknown",
            message="No plans matched the configured keywords/cycle/price filters on this WHMCS page.",
            checked_at=utc_now_iso(),
        )

    clean_text = strip_html(html_text)
    if not matches_filters(clean_text, target.get("plan_keywords", []), target.get("required_keywords", [])):
        return CheckResult(
            target_id=target_id,
            target_name=target_name,
            provider=provider,
            url=url,
            status="unknown",
            message="Single product page did not match required keywords.",
            checked_at=utc_now_iso(),
        )

    in_stock, stock_note = _evaluate_whmcs_single_text(clean_text)
    parsed = parse_price(clean_text)
    price = parsed[0] if parsed else None
    currency = parsed[1] if parsed else "USD"
    cycle = parsed[2] if parsed else ""
    cycle_ok = matches_billing_cycle(cycle, target.get("billing_cycle")) if cycle else True
    price_ok = (
        within_price_limit(price, target.get("max_price"), target.get("price_op", "lt"))
        if price is not None
        else True
    )
    effective_in_stock = in_stock and price_ok and cycle_ok
    note = stock_note
    if not price_ok:
        note = f"Price {price} outside limit {target.get('max_price')}"
    elif not cycle_ok:
        note = f"Billing cycle '{cycle}' != '{target.get('billing_cycle')}'"

    plan = PlanMatch(
        name=target_name,
        price=price,
        currency=currency,
        billing_cycle=cycle,
        url=final_url or url,
        in_stock=effective_in_stock,
        stock_text=note,
        raw_text=clean_text[:500],
    )
    if effective_in_stock:
        status = "in_stock"
        msg = f"In stock ({note})."
    elif stock_note == "No clear stock marker found":
        status = "unknown"
        msg = "Could not determine WHMCS stock status from page content."
    else:
        status = "out_of_stock"
        msg = f"Out of stock ({note})."

    return CheckResult(
        target_id=target_id,
        target_name=target_name,
        provider=provider,
        url=url,
        status=status,
        plans=[plan],
        lowest_in_stock=plan if effective_in_stock else None,
        message=msg,
        checked_at=utc_now_iso(),
    )


def check_racknerd_specials(
    target: dict[str, Any],
    fetcher: Fetcher,
    timeout: int,
) -> CheckResult:
    """Scan a RackNerd specials page, filter matching cheap plans, and verify cart stock."""
    target_id = target["id"]
    target_name = target["name"]
    provider = target.get("provider", "RackNerd")
    url = target["url"]
    verify_cart = target.get("verify_cart_links", True)
    max_verify = int(target.get("max_cart_checks", 6))

    status_code, final_url, html_text = fetcher(url, timeout, target.get("headers"))
    waf_reason = detect_waf_or_captcha(status_code, html_text)
    if waf_reason:
        return CheckResult(
            target_id=target_id,
            target_name=target_name,
            provider=provider,
            url=url,
            status="blocked",
            message=waf_reason,
            checked_at=utc_now_iso(),
        )
    if status_code >= 400:
        return CheckResult(
            target_id=target_id,
            target_name=target_name,
            provider=provider,
            url=url,
            status="error",
            message=f"HTTP {status_code} requesting {final_url}",
            checked_at=utc_now_iso(),
        )

    cards = extract_plan_cards(html_text, final_url)
    filtered = [c for c in cards if _filter_card(c, target)]
    filtered.sort(
        key=lambda c: (c["price"] is None, c["price"] if c["price"] is not None else float("inf"))
    )

    plans: list[PlanMatch] = []
    for idx, item in enumerate(filtered):
        in_stock = True
        stock_text = "Listed on promo page"
        if verify_cart and idx < max_verify:
            cart_code, _, cart_html = fetcher(item["url"], timeout, target.get("headers"))
            cart_waf = detect_waf_or_captcha(cart_code, cart_html)
            if cart_waf:
                in_stock = False
                stock_text = cart_waf
            else:
                in_stock, stock_text = _evaluate_whmcs_single_text(strip_html(cart_html))
        plans.append(
            PlanMatch(
                name=item["name"],
                price=item["price"],
                currency=item["currency"],
                billing_cycle=item["billing_cycle"] or "yearly",
                url=item["url"],
                in_stock=in_stock,
                stock_text=stock_text,
                raw_text=item["text"],
            )
        )

    lowest = pick_lowest_in_stock(plans)
    if lowest:
        return CheckResult(
            target_id=target_id,
            target_name=target_name,
            provider=provider,
            url=url,
            status="in_stock",
            plans=plans,
            lowest_in_stock=lowest,
            message=f"Found {sum(1 for p in plans if p.in_stock)} matching RackNerd plan(s) in stock.",
            checked_at=utc_now_iso(),
        )
    if plans:
        return CheckResult(
            target_id=target_id,
            target_name=target_name,
            provider=provider,
            url=url,
            status="out_of_stock",
            plans=plans,
            message=f"Found {len(plans)} matching RackNerd plan(s), none currently in stock.",
            checked_at=utc_now_iso(),
        )
    return CheckResult(
        target_id=target_id,
        target_name=target_name,
        provider=provider,
        url=url,
        status="unknown",
        message="No RackNerd plans matched the configured filters.",
        checked_at=utc_now_iso(),
    )


def evaluate_target(
    target: dict[str, Any],
    fetcher: Fetcher,
    timeout: int = 15,
) -> CheckResult:
    """Evaluate a single target definition."""
    target_type = target.get("type", "whmcs_cart").lower()
    try:
        if target_type == "racknerd_specials":
            return check_racknerd_specials(target, fetcher, timeout)
        status_code, final_url, html_text = fetcher(target["url"], timeout, target.get("headers"))
        if target_type == "whmcs_cart":
            return check_whmcs_cart(target, status_code, final_url, html_text)
        return CheckResult(
            target_id=target["id"],
            target_name=target["name"],
            provider=target.get("provider", "Unknown"),
            url=target["url"],
            status="error",
            message=f"Unsupported target type: {target_type}",
            checked_at=utc_now_iso(),
        )
    except Exception as exc:
        return CheckResult(
            target_id=target["id"],
            target_name=target["name"],
            provider=target.get("provider", "Unknown"),
            url=target["url"],
            status="error",
            message=str(exc),
            checked_at=utc_now_iso(),
        )


def _extract_whmcs_token(html_text: str) -> str:
    match = TOKEN_INPUT_RE.search(html_text)
    return match.group(1) if match else ""


def _resolve_auth_credentials(
    target: dict[str, Any],
    config: dict[str, Any],
) -> tuple[str, str]:
    provider_key = target.get("provider", "").lower().replace(" ", "_")
    auth_map = config.get("whmcs_accounts", {})
    acct = target.get("auth") or auth_map.get(target["id"]) or auth_map.get(provider_key) or {}
    email = acct.get("email") or (os.environ.get(acct["email_env"]) if acct.get("email_env") else "")
    password = acct.get("password") or (
        os.environ.get(acct["password_env"]) if acct.get("password_env") else ""
    )
    return email or "", password or ""


def _whmcs_base_url(plan_url: str, target: dict[str, Any]) -> str:
    if target.get("whmcs_base_url"):
        return target["whmcs_base_url"].rstrip("/") + "/"
    parsed = urlparse(plan_url)
    path_dir = parsed.path.rsplit("/", 1)[0]
    return f"{parsed.scheme}://{parsed.netloc}{path_dir}/"


def perform_whmcs_cart_and_ticket(
    target: dict[str, Any],
    plan: PlanMatch,
    config: dict[str, Any],
    client: HttpClient,
) -> ActionOutcome:
    """Authenticate (when configured), add matching VPS to WHMCS cart, and open a ticket."""
    actions_cfg = config.get("actions", {})
    add_cart_on = bool(actions_cfg.get("add_to_cart_enabled", False))
    create_ticket_on = bool(actions_cfg.get("create_ticket_enabled", False))
    outcome = ActionOutcome(target_id=target["id"], plan_name=plan.name, plan_url=plan.url)

    if not add_cart_on and not create_ticket_on:
        return outcome

    base_url = _whmcs_base_url(plan.url, target)
    email, password = _resolve_auth_credentials(target, config)
    logged_in = False

    if email and password:
        login_page_url = urljoin(base_url, "clientarea.php")
        code, final_u, login_html = client.request(login_page_url)
        waf = detect_waf_or_captcha(code, login_html)
        if waf:
            outcome.blocked_reason = f"登录阶段触发验证: {waf}"
            return outcome
        token = _extract_whmcs_token(login_html)
        dologin_url = urljoin(base_url, "dologin.php")
        post_data = {"username": email, "password": password}
        if token:
            post_data["token"] = token
        code, final_u, post_html = client.request(dologin_url, method="POST", data=post_data)
        waf = detect_waf_or_captcha(code, post_html)
        if waf:
            outcome.blocked_reason = f"登录提交触发验证: {waf}"
            return outcome
        lower_post = post_html.lower()
        if "incorrect" in lower_post and "login" in lower_post:
            outcome.blocked_reason = "WHMCS 账号或密码错误，未执行加购与工单。"
            return outcome
        logged_in = "logout" in lower_post or "clientarea.php" in final_u.lower()
    elif create_ticket_on:
        outcome.ticket_message = "未配置 WHMCS 登录账号/密码，无法创建工单。"

    if add_cart_on:
        code, final_u, cart_html = client.request(plan.url)
        waf = detect_waf_or_captcha(code, cart_html)
        if waf:
            outcome.blocked_reason = f"加购阶段触发验证: {waf}"
            return outcome
        lower_cart = cart_html.lower()
        if any(m in lower_cart for m in OUT_OF_STOCK_MARKERS):
            outcome.cart_message = "加购时页面已显示缺货。"
        elif "confproduct" in final_u.lower() or "configure product" in lower_cart:
            form_data = dict(HIDDEN_INPUT_RE.findall(cart_html))
            token = _extract_whmcs_token(cart_html)
            if token:
                form_data["token"] = token
            action_match = FORM_ACTION_RE.search(cart_html)
            submit_url = (
                urljoin(final_u, html_lib.unescape(action_match.group(1)))
                if action_match and action_match.group(1)
                else final_u
            )
            c_code, c_final, c_html = client.request(submit_url, method="POST", data=form_data)
            c_waf = detect_waf_or_captcha(c_code, c_html)
            if c_waf:
                outcome.blocked_reason = f"提交配置加购触发验证: {c_waf}"
                return outcome
            if "a=view" in c_final.lower() or "checkout" in c_html.lower() or "order summary" in c_html.lower():
                outcome.cart_added = True
                outcome.cart_message = f"已加入购物车 ({c_final})"
            else:
                outcome.cart_message = f"已请求加购链接，请打开确认: {c_final}"
        elif "a=view" in final_u.lower() or "order summary" in lower_cart or "checkout" in lower_cart:
            outcome.cart_added = True
            outcome.cart_message = f"已加入购物车 ({final_u})"
        else:
            outcome.cart_message = f"未识别到购物车确认页 ({final_u})"

    if create_ticket_on and logged_in:
        dept_id = str(
            target.get("ticket_dept_id")
            or actions_cfg.get("default_ticket_dept_id")
            or "1"
        )
        ticket_page_url = urljoin(base_url, f"submitticket.php?step=2&deptid={dept_id}")
        t_code, t_final, t_html = client.request(ticket_page_url)
        waf = detect_waf_or_captcha(t_code, t_html)
        if waf:
            outcome.blocked_reason = f"工单页触发验证: {waf}"
            return outcome

        token = _extract_whmcs_token(t_html)
        price_str = (
            f"{plan.currency} {plan.price:.2f}/{plan.billing_cycle or 'cycle'}"
            if plan.price is not None
            else "N/A"
        )
        subject_tpl = actions_cfg.get("ticket_subject_template", "Pre-sales inquiry: {plan_name}")
        body_tpl = actions_cfg.get(
            "ticket_message_template",
            "Hello, I added {plan_name} ({price}) to my cart via {plan_url}. "
            "Could you confirm current stock allocation and billing terms? Thanks.",
        )
        subject = subject_tpl.format(plan_name=plan.name, price=price_str, plan_url=plan.url)
        message = body_tpl.format(plan_name=plan.name, price=price_str, plan_url=plan.url)

        submit_url = urljoin(base_url, "submitticket.php?step=3")
        ticket_payload = {
            "token": token,
            "deptid": dept_id,
            "subject": subject,
            "urgency": actions_cfg.get("ticket_urgency", "Medium"),
            "message": message,
        }
        s_code, s_final, s_html = client.request(submit_url, method="POST", data=ticket_payload)
        s_waf = detect_waf_or_captcha(s_code, s_html)
        if s_waf:
            outcome.blocked_reason = f"提交工单触发验证: {s_waf}"
            return outcome
        tid_match = TICKET_ID_RE.search(strip_html(s_html))
        if "ticket created" in s_html.lower() or "viewticket.php" in s_final.lower() or tid_match:
            outcome.ticket_created = True
            outcome.ticket_id = tid_match.group(1) if tid_match else "CREATED"
            outcome.ticket_message = f"工单已创建 (#{outcome.ticket_id})"
        else:
            outcome.ticket_message = f"工单提交未确认成功 ({s_final})"

    return outcome


def detect_price_changes(
    results: list[CheckResult],
    state: dict[str, Any],
) -> tuple[list[PriceChange], dict[str, dict[str, Any]]]:
    """Compare current plan prices against known_plans in state."""
    known = dict(state.get("known_plans", {}))
    changes: list[PriceChange] = []

    for res in results:
        for plan in res.plans:
            if plan.price is None:
                continue
            key = f"{res.target_id}::{plan.url}"
            prev = known.get(key)
            if prev is not None and prev.get("price") is not None:
                old_price = float(prev["price"])
                if abs(old_price - plan.price) >= 1e-6:
                    changes.append(
                        PriceChange(
                            target_id=res.target_id,
                            target_name=res.target_name,
                            plan_name=plan.name,
                            url=plan.url,
                            old_price=old_price,
                            new_price=plan.price,
                            currency=plan.currency,
                            billing_cycle=plan.billing_cycle,
                            in_stock=plan.in_stock,
                        )
                    )
            known[key] = {
                "name": plan.name,
                "price": plan.price,
                "currency": plan.currency,
                "billing_cycle": plan.billing_cycle,
                "in_stock": plan.in_stock,
                "last_seen": res.checked_at,
            }
    return changes, known


def send_bark_notification(
    bark_cfg: dict[str, Any],
    title: str,
    body: str,
    url: str = "",
    poster: Optional[Callable[[str, dict[str, Any]], None]] = None,
) -> Optional[str]:
    """Send push notification via Bark; returns error message if failed."""
    if not bark_cfg.get("enabled"):
        return None
    device_key = bark_cfg.get("device_key") or (
        os.environ.get(bark_cfg["device_key_env"]) if bark_cfg.get("device_key_env") else ""
    )
    if not device_key or "YOUR_BARK" in device_key:
        return "Bark enabled but device_key is not configured."

    base_url = (bark_cfg.get("base_url") or "https://api.day.app").rstrip("/")
    push_endpoint = f"{base_url}/push"
    payload: dict[str, Any] = {
        "device_key": device_key,
        "title": title,
        "body": body,
        "group": bark_cfg.get("group", "VPSMonitor"),
    }
    if bark_cfg.get("sound"):
        payload["sound"] = bark_cfg["sound"]
    if url:
        payload["url"] = url

    try:
        if poster is not None:
            poster(push_endpoint, payload)
        else:
            req = Request(
                push_endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": DEFAULT_USER_AGENT},
                method="POST",
            )
            opener = build_opener()
            with opener.open(req, timeout=10) as resp:
                resp.read()
        return None
    except Exception as exc:
        return f"bark: {exc}"


def _within_cooldown(last_ts: Optional[str], cooldown_hours: float) -> bool:
    if not last_ts or cooldown_hours <= 0:
        return False
    try:
        dt = datetime.fromisoformat(last_ts)
        return datetime.now(timezone.utc) - dt < timedelta(hours=cooldown_hours)
    except ValueError:
        return False


def format_bark_summary(
    restocks: list[CheckResult],
    price_changes: list[PriceChange],
    outcomes: list[ActionOutcome],
) -> tuple[str, str, str]:
    """Build (title, body, primary_url) for Bark push."""
    parts: list[str] = []
    primary_url = ""

    if restocks:
        parts.append("【有货/补货】")
        for r in restocks:
            p = r.lowest_in_stock
            if p:
                primary_url = primary_url or p.url
                price_str = f"{p.currency} {p.price:.2f}/{p.billing_cycle or 'cycle'}" if p.price is not None else "N/A"
                parts.append(f"- {r.provider} | {p.name}: {price_str} ({p.stock_text})\n  {p.url}")

    if price_changes:
        parts.append("【价格变动】")
        for pc in price_changes:
            primary_url = primary_url or pc.url
            direction = "降价" if pc.old_price is not None and pc.new_price < pc.old_price else "调价"
            parts.append(
                f"- {pc.target_name} | {pc.plan_name}: "
                f"{pc.currency} {pc.old_price:.2f} -> {pc.new_price:.2f} ({direction}, "
                f"{'有货' if pc.in_stock else '缺货'})"
            )

    if outcomes:
        parts.append("【加购与工单】")
        for oc in outcomes:
            primary_url = primary_url or oc.plan_url
            status_bits = []
            if oc.cart_added:
                status_bits.append(f"加购成功: {oc.cart_message}")
            elif oc.cart_message:
                status_bits.append(f"加购: {oc.cart_message}")
            if oc.ticket_created:
                status_bits.append(f"工单已创建(#{oc.ticket_id})")
            elif oc.ticket_message:
                status_bits.append(f"工单: {oc.ticket_message}")
            if oc.blocked_reason:
                status_bits.append(f"受阻: {oc.blocked_reason}")
            parts.append(f"- {oc.plan_name}: " + " | ".join(status_bits))

    if outcomes and any(o.ticket_created for o in outcomes):
        title = "VPS补货+工单已创建"
    elif price_changes and not restocks:
        title = "VPS价格变动提醒"
    else:
        title = "低价VPS补货提醒"

    return title, "\n".join(parts), primary_url


def load_json_file(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json_file(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_scan(
    config: dict[str, Any],
    state_path: Path,
    target_filter: Optional[str] = None,
    dry_run: bool = False,
    fetcher: Optional[Fetcher] = None,
    action_runner: Optional[
        Callable[[dict[str, Any], PlanMatch, dict[str, Any], HttpClient], ActionOutcome]
    ] = None,
    bark_poster: Optional[Callable[[str, dict[str, Any]], None]] = None,
) -> dict[str, Any]:
    """Execute one full scan cycle respecting all master and feature switches."""
    if not config.get("enabled", True):
        return {
            "skipped": True,
            "reason": "Global switch 'enabled' is false.",
            "results": [],
            "price_changes": [],
            "actions": [],
            "notify_errors": [],
        }

    timeout = int(config.get("request_timeout_seconds", 15))
    client = HttpClient(timeout=timeout)
    active_fetcher = fetcher or client.fetch
    active_action = action_runner or perform_whmcs_cart_and_ticket

    state = load_json_file(state_path, {})
    target_states = dict(state.get("targets", {}))
    acted_plans = dict(state.get("acted_plans", {}))
    cooldown_hours = float(config.get("actions", {}).get("action_cooldown_hours", 24))

    targets = [
        t
        for t in config.get("targets", [])
        if t.get("enabled", True) and (not target_filter or t["id"] == target_filter)
    ]

    results: list[CheckResult] = []
    restocks: list[CheckResult] = []
    outcomes: list[ActionOutcome] = []

    notif_cfg = config.get("notifications", {})
    notify_restock_on = bool(notif_cfg.get("notify_on_restock", True))
    notify_price_on = bool(notif_cfg.get("notify_on_price_change", True))
    notify_ticket_on = bool(notif_cfg.get("notify_on_ticket_created", True))

    for target in targets:
        res = evaluate_target(target, fetcher=active_fetcher, timeout=timeout)
        results.append(res)
        prev = target_states.get(res.target_id, {})
        is_new_restock = res.status == "in_stock" and (
            prev.get("last_status") != "in_stock"
            or (
                res.lowest_in_stock
                and res.lowest_in_stock.price is not None
                and prev.get("last_lowest_price") is not None
                and res.lowest_in_stock.price < float(prev["last_lowest_price"])
            )
        )
        if is_new_restock and notify_restock_on:
            restocks.append(res)

        if res.status == "in_stock" and res.lowest_in_stock and not dry_run:
            action_key = f"{res.target_id}::{res.lowest_in_stock.url}"
            if not _within_cooldown(acted_plans.get(action_key), cooldown_hours):
                outcome = active_action(target, res.lowest_in_stock, config, client)
                if (
                    outcome.cart_added
                    or outcome.ticket_created
                    or outcome.blocked_reason
                    or outcome.cart_message
                    or outcome.ticket_message
                ):
                    outcomes.append(outcome)
                if outcome.cart_added or outcome.ticket_created:
                    acted_plans[action_key] = res.checked_at

        if not dry_run:
            target_states[res.target_id] = {
                "last_status": res.status,
                "last_lowest_price": res.lowest_in_stock.price if res.lowest_in_stock else None,
                "last_checked_at": res.checked_at,
            }

    price_changes, known_plans = detect_price_changes(results, state)
    reportable_price_changes = price_changes if notify_price_on else []
    reportable_outcomes = [
        oc
        for oc in outcomes
        if oc.blocked_reason or (oc.ticket_created and notify_ticket_on) or oc.cart_added
    ]

    notify_errors: list[str] = []
    bark_sent = False
    if not dry_run and (restocks or reportable_price_changes or reportable_outcomes):
        title, body, primary_url = format_bark_summary(
            restocks, reportable_price_changes, reportable_outcomes
        )
        err = send_bark_notification(
            notif_cfg.get("bark", {}),
            title=title,
            body=body,
            url=primary_url,
            poster=bark_poster,
        )
        if err:
            notify_errors.append(err)
        elif notif_cfg.get("bark", {}).get("enabled"):
            bark_sent = True

    if not dry_run:
        state["targets"] = target_states
        state["known_plans"] = known_plans
        state["acted_plans"] = acted_plans
        state["last_run_at"] = utc_now_iso()
        save_json_file(state_path, state)

    return {
        "skipped": False,
        "results": results,
        "restocks": restocks,
        "price_changes": reportable_price_changes,
        "actions": outcomes,
        "bark_sent": bark_sent,
        "notify_errors": notify_errors,
    }


def print_console_report(summary: dict[str, Any]) -> None:
    if summary.get("skipped"):
        print(f"[SKIPPED] {summary.get('reason')}")
        return

    print(f"=== VPS Hourly Monitor ({utc_now_iso()}) ===")
    for res in summary["results"]:
        print(f"[{res.status.upper()}] {res.provider} - {res.target_name} ({res.target_id})")
        print(f"  URL: {res.url}")
        if res.lowest_in_stock:
            p = res.lowest_in_stock
            price_str = (
                f"{p.currency} {p.price:.2f}" + (f"/{p.billing_cycle}" if p.billing_cycle else "")
                if p.price is not None
                else "N/A"
            )
            print(f"  Lowest In-Stock: {p.name} | {price_str} | {p.url}")
        print(f"  Detail: {res.message}")

    for pc in summary["price_changes"]:
        print(
            f"[PRICE CHANGE] {pc.target_name} | {pc.plan_name}: "
            f"{pc.currency} {pc.old_price} -> {pc.new_price}"
        )

    for oc in summary["actions"]:
        print(
            f"[ACTION] {oc.plan_name}: cart={oc.cart_added} ({oc.cart_message}) | "
            f"ticket={oc.ticket_created} ({oc.ticket_message}) | blocked={oc.blocked_reason}"
        )


def build_cron_instructions(script_path: Path, config_path: Path) -> str:
    py = sys.executable or "python3"
    log_path = script_path.parent / "monitor.log"
    cron_line = (
        f"0 * * * * {py} {script_path.resolve()} --config {config_path.resolve()} "
        f">> {log_path.resolve()} 2>&1"
    )
    return (
        "# 每小时第 0 分钟自动扫描一次（执行 `crontab -e` 后粘贴以下内容）：\n"
        f"{cron_line}\n"
    )


def toggle_global_switch(config_path: Path, enabled: bool) -> None:
    cfg = load_json_file(config_path, {})
    cfg["enabled"] = enabled
    save_json_file(config_path, cfg)


def main(argv: Optional[list[str]] = None) -> int:
    base_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Hourly low-cost VPS stock & price monitor")
    parser.add_argument("--config", type=Path, default=base_dir / "config.json", help="Path to config.json")
    parser.add_argument("--state", type=Path, default=base_dir / "state.json", help="Path to state.json")
    parser.add_argument("--target", type=str, default=None, help="Only check one target ID")
    parser.add_argument("--dry-run", action="store_true", help="Scan without actions, state save, or Bark push")
    parser.add_argument("--json", action="store_true", help="Output JSON summary")
    parser.add_argument("--enable", action="store_true", help="Turn global switch ON in config.json and exit")
    parser.add_argument("--disable", action="store_true", help="Turn global switch OFF in config.json and exit")
    parser.add_argument("--status", action="store_true", help="Show current switches from config.json and exit")
    parser.add_argument("--test-bark", action="store_true", help="Send a test Bark notification and exit")
    parser.add_argument("--print-cron", action="store_true", help="Print hourly crontab entry and exit")
    parser.add_argument("--loop", type=int, default=0, help="Run continuously every N seconds (e.g. 3600)")
    args = parser.parse_args(argv)

    if args.print_cron:
        print(build_cron_instructions(Path(__file__), args.config))
        return 0

    if not args.config.exists():
        print(f"Config file not found: {args.config}", file=sys.stderr)
        print("Copy config.example.json to config.json first.", file=sys.stderr)
        return 2

    if args.enable:
        toggle_global_switch(args.config, True)
        print("Global monitor switch enabled.")
        return 0

    if args.disable:
        toggle_global_switch(args.config, False)
        print("Global monitor switch disabled.")
        return 0

    config = load_json_file(args.config, {})

    if args.status:
        actions = config.get("actions", {})
        notif = config.get("notifications", {})
        print(
            json.dumps(
                {
                    "global_enabled": config.get("enabled", True),
                    "add_to_cart_enabled": actions.get("add_to_cart_enabled", False),
                    "create_ticket_enabled": actions.get("create_ticket_enabled", False),
                    "bark_enabled": notif.get("bark", {}).get("enabled", False),
                    "targets": {t["id"]: t.get("enabled", True) for t in config.get("targets", [])},
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.test_bark:
        err = send_bark_notification(
            config.get("notifications", {}).get("bark", {}),
            title="VPS 监控测试推送",
            body="Bark 推送通道工作正常。",
        )
        if err:
            print(err, file=sys.stderr)
            return 1
        print("Test Bark notification sent.")
        return 0

    def _run_once() -> int:
        summary = run_scan(
            config=load_json_file(args.config, {}),
            state_path=args.state,
            target_filter=args.target,
            dry_run=args.dry_run,
        )
        if args.json:
            serializable = {
                "skipped": summary["skipped"],
                "results": [asdict(r) for r in summary["results"]],
                "price_changes": [asdict(pc) for pc in summary["price_changes"]],
                "actions": [asdict(oc) for oc in summary["actions"]],
                "bark_sent": summary.get("bark_sent", False),
                "notify_errors": summary["notify_errors"],
            }
            print(json.dumps(serializable, ensure_ascii=False, indent=2))
        else:
            print_console_report(summary)
        if summary["notify_errors"]:
            print("Notification errors:", "; ".join(summary["notify_errors"]), file=sys.stderr)
            return 1
        return 0

    if args.loop > 0:
        while True:
            _run_once()
            time.sleep(args.loop)
    return _run_once()


if __name__ == "__main__":
    raise SystemExit(main())
