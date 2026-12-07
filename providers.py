"""แหล่งข้อมูลราคาการ์ด TCG

ราคาสากล (อ้างอิง 3 เว็บ):
  1. TCGplayer  - ผ่าน Scryfall (MTG), pokemontcg.io (Pokemon), tcgcsv.com (One Piece / FaB)
  2. Cardmarket - ผ่าน Scryfall (MTG), pokemontcg.io (Pokemon); เกมอื่นเป็นลิงก์ค้นหา
  3. eBay       - ผ่าน eBay Browse API (ต้องมี key) หรือลิงก์ไปหน้า "ขายแล้ว"

ราคาในไทย: ร้านที่ตั้งค่าไว้ใน config.json (ค่าเริ่มต้นรองรับร้านที่ใช้ Shopify)
"""
from __future__ import annotations

import base64
import json
import os
import re
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote_plus

import requests

BASE_DIR = Path(__file__).parent
CACHE_DIR = BASE_DIR / ".cache"
CACHE_DIR.mkdir(exist_ok=True)

HEADERS = {"User-Agent": "tcg-price-checker/1.0 (personal use)", "Accept": "application/json"}

GAMES = {
    "mtg": {"label": "Magic: The Gathering", "cardmarket": "Magic"},
    "pokemon": {"label": "Pokémon", "cardmarket": "Pokemon"},
    "onepiece": {"label": "One Piece", "cardmarket": "OnePiece"},
    "fab": {"label": "Flesh and Blood", "cardmarket": "FleshAndBlood"},
}

MAX_RESULTS = 12


# --------------------------------------------------------------------------
# ตัวช่วยทั่วไป
# --------------------------------------------------------------------------
def fetch_json(url, params=None, headers=None, timeout=15):
    r = requests.get(url, params=params, headers={**HEADERS, **(headers or {})}, timeout=timeout)
    r.raise_for_status()
    return r.json()


def cached(name, ttl, builder):
    """cache ผลลัพธ์ลงดิสก์ ถ้ายังไม่หมดอายุ (ttl เป็นวินาที) ก็ใช้ของเดิม"""
    path = CACHE_DIR / f"{name}.json"
    if path.exists() and time.time() - path.stat().st_mtime < ttl:
        try:
            return json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            pass
    data = builder()
    path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    return data


def money(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 2) if f > 0 else None


def price_row(source, region, currency, amount, kind, url=None):
    return {
        "source": source,
        "region": region,
        "currency": currency,
        "amount": money(amount),
        "kind": kind,
        "url": url,
    }


# --------------------------------------------------------------------------
# อัตราแลกเปลี่ยน
# --------------------------------------------------------------------------
FALLBACK_RATES = {"USD": 35.0, "EUR": 38.0, "THB": 1.0, "live": False}


def get_rates():
    """คืน {สกุลเงิน: บาทต่อ 1 หน่วย}"""

    def build():
        d = fetch_json("https://open.er-api.com/v6/latest/THB")
        if d.get("result") != "success":
            raise RuntimeError("fx api error")
        r = d["rates"]
        return {"USD": 1 / r["USD"], "EUR": 1 / r["EUR"], "THB": 1.0, "live": True}

    try:
        return cached("fx", 6 * 3600, build)
    except Exception:
        return dict(FALLBACK_RATES)


def to_thb(amount, currency, rates):
    if amount is None:
        return None
    rate = rates.get(currency)
    return round(amount * rate, 2) if rate else None


# --------------------------------------------------------------------------
# MTG : Scryfall (ให้ราคา TCGplayer = usd และ Cardmarket = eur)
# --------------------------------------------------------------------------
def search_mtg(q):
    try:
        d = fetch_json(
            "https://api.scryfall.com/cards/search",
            {"q": q, "unique": "prints", "order": "released", "dir": "desc"},
        )
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 404:
            return []
        raise
    cards = []
    for c in d.get("data", [])[:MAX_RESULTS]:
        prices = c.get("prices") or {}
        uris = c.get("purchase_uris") or {}
        image = (c.get("image_uris") or {}).get("small")
        if not image and c.get("card_faces"):
            image = (c["card_faces"][0].get("image_uris") or {}).get("small")
        rows = [
            price_row("TCGplayer", "global", "USD", prices.get("usd"), "market", uris.get("tcgplayer")),
            price_row("TCGplayer", "global", "USD", prices.get("usd_foil"), "market (foil)", uris.get("tcgplayer")),
            price_row("Cardmarket", "global", "EUR", prices.get("eur"), "trend", uris.get("cardmarket")),
            price_row("Cardmarket", "global", "EUR", prices.get("eur_foil"), "trend (foil)", uris.get("cardmarket")),
        ]
        cards.append(
            {
                "id": c.get("id"),
                "name": c.get("name"),
                "set": f'{c.get("set_name", "")} ({(c.get("set") or "").upper()})',
                "number": c.get("collector_number"),
                "rarity": c.get("rarity"),
                "image": image,
                "prices": [r for r in rows if r["amount"]],
            }
        )
    return cards


# --------------------------------------------------------------------------
# Pokémon : pokemontcg.io (ให้ราคา TCGplayer = USD และ Cardmarket = EUR)
# --------------------------------------------------------------------------
def search_pokemon(q):
    words = re.findall(r"[\w'’-]+", q)
    if not words:
        return []
    query = " ".join(f"name:{w}*" for w in words)
    headers = {}
    if os.environ.get("POKEMONTCG_API_KEY"):
        headers["X-Api-Key"] = os.environ["POKEMONTCG_API_KEY"]
    d = fetch_json(
        "https://api.pokemontcg.io/v2/cards",
        {"q": query, "pageSize": MAX_RESULTS, "orderBy": "-set.releaseDate"},
        headers=headers,
        timeout=30,
    )
    cards = []
    for c in d.get("data", []):
        rows = []
        tp = c.get("tcgplayer") or {}
        for variant, p in (tp.get("prices") or {}).items():
            rows.append(
                price_row("TCGplayer", "global", "USD", p.get("market") or p.get("mid"), f"market ({variant})", tp.get("url"))
            )
        cm = c.get("cardmarket") or {}
        cmp_ = cm.get("prices") or {}
        rows.append(price_row("Cardmarket", "global", "EUR", cmp_.get("trendPrice"), "trend", cm.get("url")))
        rows.append(price_row("Cardmarket", "global", "EUR", cmp_.get("lowPrice"), "lowest", cm.get("url")))
        s = c.get("set") or {}
        cards.append(
            {
                "id": c.get("id"),
                "name": c.get("name"),
                "set": s.get("name", ""),
                "number": f'{c.get("number", "")}/{s.get("printedTotal", "")}',
                "rarity": c.get("rarity"),
                "image": (c.get("images") or {}).get("small"),
                "prices": [r for r in rows if r["amount"]],
            }
        )
    return cards


# --------------------------------------------------------------------------
# One Piece / Flesh and Blood : tcgcsv.com (mirror ราคา TCGplayer อัปเดตวันละครั้ง)
# --------------------------------------------------------------------------
TCGCSV = "https://tcgcsv.com/tcgplayer"
TCGCSV_KEYWORD = {"onepiece": "one piece", "fab": "flesh"}


def _tcgcsv_category(game):
    cats = cached("tcgcsv_categories", 7 * 86400, lambda: fetch_json(f"{TCGCSV}/categories")["results"])
    kw = TCGCSV_KEYWORD[game]
    matches = [c for c in cats if kw in c["name"].lower()]
    if not matches:
        raise RuntimeError(f"ไม่พบหมวด {game} บน tcgcsv")
    # เลือกหมวดที่เป็นเกมการ์ดก่อน (กันหมวด manga/สินค้าอื่น)
    matches.sort(key=lambda c: not any(w in c["name"].lower() for w in ("card", "tcg")))
    return matches[0]["categoryId"]


def _build_tcgcsv_index(cat):
    groups = fetch_json(f"{TCGCSV}/{cat}/groups", timeout=30)["results"]
    failed = []

    def one(g):
        gid = g["groupId"]
        try:
            prods = fetch_json(f"{TCGCSV}/{cat}/{gid}/products", timeout=40)["results"]
            prices = fetch_json(f"{TCGCSV}/{cat}/{gid}/prices", timeout=40)["results"]
        except Exception:
            failed.append(gid)
            return []
        by_pid = {}
        for p in prices:
            by_pid.setdefault(p["productId"], []).append(p)
        out = []
        for p in prods:
            ext = {e["name"]: e["value"] for e in p.get("extendedData", [])}
            # การ์ดเดี่ยวมีเลขการ์ด / ของ sealed ไม่มี
            if "Number" not in ext or p["productId"] not in by_pid:
                continue
            out.append(
                {
                    "id": p["productId"],
                    "name": p.get("name") or p.get("cleanName"),
                    "set": g.get("name", ""),
                    "number": ext.get("Number"),
                    "rarity": ext.get("Rarity"),
                    "image": p.get("imageUrl"),
                    "url": p.get("url"),
                    "prices": [
                        {"sub": x.get("subTypeName"), "market": x.get("marketPrice") or x.get("midPrice")}
                        for x in by_pid[p["productId"]]
                    ],
                }
            )
        return out

    with ThreadPoolExecutor(8) as ex:
        parts = list(ex.map(one, groups))
    if groups and len(failed) > len(groups) * 0.2:
        raise RuntimeError("โหลดข้อมูลจาก tcgcsv ไม่ครบ ลองใหม่อีกครั้ง")
    return [x for part in parts for x in part]


def search_tcgcsv(game, q):
    cat = _tcgcsv_category(game)
    index = cached(f"tcgcsv_{game}", 12 * 3600, lambda: _build_tcgcsv_index(cat))
    toks = re.findall(r"\w+", q.lower())
    if not toks:
        return []
    hits = []
    for c in index:
        hay = f'{c["name"]} {c["number"]} {c["set"]}'.lower()
        if all(t in hay for t in toks):
            hits.append(c)
    hits.sort(key=lambda c: (not c["name"].lower().startswith(toks[0]), len(c["name"])))
    cards = []
    for c in hits[:MAX_RESULTS]:
        rows = [
            price_row("TCGplayer", "global", "USD", p["market"], f'market ({p["sub"]})' if p["sub"] else "market", c["url"])
            for p in c["prices"]
        ]
        cards.append({**{k: c[k] for k in ("id", "name", "set", "number", "rarity", "image")},
                      "prices": [r for r in rows if r["amount"]]})
    return cards


# --------------------------------------------------------------------------
# eBay (ถ้ามี key) + ลิงก์ค้นหา
# --------------------------------------------------------------------------
_ebay_token = {"value": None, "exp": 0}


def ebay_configured():
    return bool(os.environ.get("EBAY_CLIENT_ID") and os.environ.get("EBAY_CLIENT_SECRET"))


def _get_ebay_token():
    if _ebay_token["value"] and time.time() < _ebay_token["exp"] - 60:
        return _ebay_token["value"]
    r = requests.post(
        "https://api.ebay.com/identity/v1/oauth2/token",
        auth=(os.environ["EBAY_CLIENT_ID"], os.environ["EBAY_CLIENT_SECRET"]),
        data={"grant_type": "client_credentials", "scope": "https://api.ebay.com/oauth/api_scope"},
        timeout=20,
    )
    r.raise_for_status()
    d = r.json()
    _ebay_token.update(value=d["access_token"], exp=time.time() + int(d.get("expires_in", 7200)))
    return _ebay_token["value"]


def ebay_listing_summary(q):
    """ราคา median ของรายการที่กำลังลงขายบน eBay (ไม่ใช่ราคาขายจริง)"""
    if not ebay_configured():
        return None
    d = fetch_json(
        "https://api.ebay.com/buy/browse/v1/item_summary/search",
        {"q": q, "limit": 50, "category_ids": "183454", "filter": "buyingOptions:{FIXED_PRICE},priceCurrency:USD"},
        headers={
            "Authorization": f"Bearer {_get_ebay_token()}",
            "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
        },
        timeout=25,
    )
    prices = []
    for it in d.get("itemSummaries", []):
        p = it.get("price") or {}
        if p.get("currency") == "USD" and money(p.get("value")):
            prices.append(float(p["value"]))
    if not prices:
        return None
    url = f"https://www.ebay.com/sch/i.html?_nkw={quote_plus(q)}&_sacat=183454"
    return {
        "source": "eBay",
        "region": "global",
        "currency": "USD",
        "median": round(statistics.median(prices), 2),
        "low": round(min(prices), 2),
        "count": len(prices),
        "url": url,
    }


def outlinks(game, q):
    qq = quote_plus(q)
    return {
        "ebay_sold": f"https://www.ebay.com/sch/i.html?_nkw={qq}&LH_Sold=1&LH_Complete=1&_sacat=183454",
        "cardmarket": f'https://www.cardmarket.com/en/{GAMES[game]["cardmarket"]}/Products/Search?searchString={qq}',
        "tcgplayer": f"https://www.tcgplayer.com/search/all/product?q={qq}",
    }


# --------------------------------------------------------------------------
# รวมการค้นหาการ์ด
# --------------------------------------------------------------------------
def search_cards(game, q):
    if game == "mtg":
        return search_mtg(q)
    if game == "pokemon":
        return search_pokemon(q)
    if game in TCGCSV_KEYWORD:
        return search_tcgcsv(game, q)
    raise ValueError("เกมที่ไม่รองรับ")


# --------------------------------------------------------------------------
# ร้านในไทย
# --------------------------------------------------------------------------
def load_shops():
    path = BASE_DIR / "config.json"
    try:
        return json.loads(path.read_text("utf-8")).get("thai_shops", [])
    except (OSError, ValueError):
        return []


def _search_shopify(shop, q, rates):
    base = shop["url"].rstrip("/")
    d = fetch_json(
        f"{base}/search/suggest.json",
        {"q": q, "resources[type]": "product", "resources[limit]": 10},
        timeout=15,
    )
    products = ((d.get("resources") or {}).get("results") or {}).get("products", [])
    cur = shop.get("currency", "THB")
    toks = re.findall(r"\w+", q.lower())
    items = []
    for p in products:
        amount = money(p.get("price"))
        if not amount:
            continue
        title = p.get("title", "")
        items.append(
            {
                "title": title,
                "price": amount,
                "currency": cur,
                "thb": to_thb(amount, cur, rates),
                "url": base + p["url"] if str(p.get("url", "")).startswith("/") else p.get("url"),
                "available": p.get("available", True),
                "match": all(t in title.lower() for t in toks),
            }
        )
    items.sort(key=lambda i: (not i["match"], not i["available"], i["thb"] or 1e12))
    return items[:5]


def search_thai_shop(shop, q, rates):
    base = shop["url"].rstrip("/")
    out = {"shop": shop["name"], "site": base, "search_url": f"{base}/search?q={quote_plus(q)}", "items": [], "error": None}
    try:
        if shop.get("type", "shopify") == "shopify":
            out["items"] = _search_shopify(shop, q, rates)
        else:
            out["error"] = "ยังไม่รองรับประเภทร้านนี้ (ใช้ลิงก์ค้นหาแทน)"
    except Exception:
        out["error"] = "ดึงราคาอัตโนมัติไม่ได้ (เว็บอาจไม่ใช่ Shopify หรือบล็อกการเรียก) กดลิงก์ค้นหาเองได้"
    return out


def search_thai(q, rates):
    shops = load_shops()
    if not shops:
        return []
    with ThreadPoolExecutor(min(8, len(shops))) as ex:
        return list(ex.map(lambda s: search_thai_shop(s, q, rates), shops))


# --------------------------------------------------------------------------
# ค้นหาด้วยรูป: ให้ Claude อ่านชื่อการ์ดจากรูป
# --------------------------------------------------------------------------
class MissingKey(Exception):
    pass


IMAGE_PROMPT = (
    "This is a photo or screenshot of a trading card. Identify it and reply with ONLY a JSON object, no other text: "
    '{"name": "<card name in English if you can tell, else as printed>", '
    '"game": "<one of: mtg, pokemon, onepiece, fab, other>", '
    '"set": "<set name or code if visible, else null>", '
    '"number": "<collector number if visible, else null>"}. '
    'If this is not a trading card, reply {"name": null}.'
)


def identify_card_image(data: bytes, media_type: str):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise MissingKey()
    body = {
        "model": os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"),
        "max_tokens": 300,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                                 "data": base64.b64encode(data).decode()}},
                    {"type": "text", "text": IMAGE_PROMPT},
                ],
            }
        ],
    }
    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json=body,
        timeout=60,
    )
    r.raise_for_status()
    text = "".join(b.get("text", "") for b in r.json().get("content", []))
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {"name": None}
    try:
        return json.loads(m.group(0))
    except ValueError:
        return {"name": None}
