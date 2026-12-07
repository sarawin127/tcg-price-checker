"""ทดสอบ logic ออฟไลน์ด้วยข้อมูลจำลอง (ไม่ต้องใช้อินเทอร์เน็ต)
รัน: python test_offline.py
"""
import io
import json
import unittest
from unittest import mock

import providers
from app import app


SCRYFALL = {"data": [{
    "id": "abc", "name": "Lightning Bolt", "set": "m11", "set_name": "Magic 2011", "collector_number": "149",
    "rarity": "common", "image_uris": {"small": "https://img/x.jpg"},
    "prices": {"usd": "1.50", "usd_foil": None, "eur": "1.10", "eur_foil": "3.00"},
    "purchase_uris": {"tcgplayer": "https://tcg/x", "cardmarket": "https://cm/x"},
}]}

POKEMON = {"data": [{
    "id": "base1-4", "name": "Charizard", "number": "4", "rarity": "Rare Holo",
    "set": {"name": "Base", "printedTotal": 102}, "images": {"small": "https://img/c.png"},
    "tcgplayer": {"url": "https://tcg/c", "prices": {"holofoil": {"market": 350.5, "mid": 400}}},
    "cardmarket": {"url": "https://cm/c", "prices": {"trendPrice": 300.0, "lowPrice": 250.0}},
}]}

SHOPIFY = {"resources": {"results": {"products": [
    {"title": "Lightning Bolt (M11)", "price": "45.00", "url": "/products/bolt", "available": True},
    {"title": "Lightning Helix", "price": "30.00", "url": "/products/helix", "available": True},
    {"title": "Broken", "price": "0.00", "url": "/products/x"},
]}}}

CSV_CATS = {"results": [{"categoryId": 68, "name": "One Piece Card Game"}, {"categoryId": 9, "name": "Manga"}]}
CSV_GROUPS = {"results": [{"groupId": 1, "name": "Romance Dawn"}]}
CSV_PRODUCTS = {"results": [
    {"productId": 10, "name": "Monkey.D.Luffy (001)", "url": "https://tcg/10", "imageUrl": "https://img/10.jpg",
     "extendedData": [{"name": "Number", "value": "OP01-001"}, {"name": "Rarity", "value": "L"}]},
    {"productId": 11, "name": "Booster Box", "extendedData": []},
]}
CSV_PRICES = {"results": [{"productId": 10, "subTypeName": "Normal", "marketPrice": 4.2},
                          {"productId": 11, "subTypeName": "Normal", "marketPrice": 90}]}


def fake_fetch(url, params=None, headers=None, timeout=15):
    if "scryfall" in url:
        return SCRYFALL
    if "pokemontcg" in url:
        return POKEMON
    if url.endswith("/categories"):
        return CSV_CATS
    if url.endswith("/groups"):
        return CSV_GROUPS
    if url.endswith("/products"):
        return CSV_PRODUCTS
    if url.endswith("/prices"):
        return CSV_PRICES
    if "suggest.json" in url:
        return SHOPIFY
    if "er-api" in url:
        return {"result": "success", "rates": {"USD": 0.0286, "EUR": 0.0263, "THB": 1}}
    raise AssertionError("unexpected url " + url)


class Tests(unittest.TestCase):
    def setUp(self):
        providers.CACHE_DIR = __import__("pathlib").Path(__import__("tempfile").mkdtemp())
        self.patch = mock.patch.object(providers, "fetch_json", fake_fetch)
        self.patch.start()
        self.client = app.test_client()

    def tearDown(self):
        self.patch.stop()

    def test_mtg_drops_empty_prices(self):
        cards = providers.search_mtg("bolt")
        self.assertEqual(len(cards), 1)
        kinds = [(p["source"], p["kind"]) for p in cards[0]["prices"]]
        self.assertIn(("TCGplayer", "market"), kinds)
        self.assertNotIn(("TCGplayer", "market (foil)"), kinds)  # usd_foil เป็น None
        self.assertEqual(len(cards[0]["prices"]), 3)

    def test_pokemon(self):
        c = providers.search_pokemon("charizard")[0]
        self.assertEqual(c["number"], "4/102")
        self.assertEqual({p["source"] for p in c["prices"]}, {"TCGplayer", "Cardmarket"})

    def test_tcgcsv_skips_sealed_and_matches_number(self):
        res = providers.search_tcgcsv("onepiece", "op01-001")
        self.assertEqual([c["name"] for c in res], ["Monkey.D.Luffy (001)"])
        self.assertEqual(providers.search_tcgcsv("onepiece", "booster"), [])

    def test_shopify_filters_and_marks_match(self):
        shop = {"name": "T", "url": "https://shop.example", "type": "shopify", "currency": "THB"}
        out = providers.search_thai_shop(shop, "lightning bolt", {"THB": 1.0})
        self.assertIsNone(out["error"])
        self.assertEqual(len(out["items"]), 2)  # ราคา 0 ถูกตัดทิ้ง
        self.assertTrue(out["items"][0]["match"])
        self.assertEqual(out["items"][0]["url"], "https://shop.example/products/bolt")

    def test_api_search_converts_to_thb(self):
        d = self.client.get("/api/search?q=bolt&game=mtg").get_json()
        p = d["cards"][0]["prices"][0]
        self.assertAlmostEqual(p["thb"], 1.5 * (1 / 0.0286), places=1)
        self.assertTrue(d["rates"]["live"])
        self.assertIn("ebay_sold", d["links"])

    def test_api_validation(self):
        self.assertEqual(self.client.get("/api/search?q=a&game=mtg").status_code, 400)
        self.assertEqual(self.client.get("/api/search?q=bolt&game=zzz").status_code, 400)

    def test_image_without_key(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            r = self.client.post("/api/image", data={"image": (io.BytesIO(b"x"), "a.png", "image/png")},
                                 content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)

    def test_image_parses_claude_reply(self):
        fake = mock.Mock(status_code=200)
        fake.raise_for_status = lambda: None
        fake.json.return_value = {"content": [{"type": "text", "text": 'ok {"name":"Pikachu","game":"pokemon","number":"25"}'}]}
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "k"}), mock.patch.object(providers.requests, "post", return_value=fake):
            r = self.client.post("/api/image", data={"image": (io.BytesIO(b"x"), "a.png", "image/png")},
                                 content_type="multipart/form-data")
        self.assertEqual(r.get_json()["name"], "Pikachu")

    def test_index_renders(self):
        self.assertEqual(self.client.get("/").status_code, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
