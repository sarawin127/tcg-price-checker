"""TCG Price Checker - เว็บแอปเช็กราคาการ์ดเทียบตลาดโลกกับในไทย

รัน:  python app.py   แล้วเปิด http://127.0.0.1:5000
"""
import requests
from flask import Flask, jsonify, render_template, request

import providers

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024  # รูปไม่เกิน 8MB

ALLOWED_IMAGES = {"image/jpeg", "image/png", "image/webp", "image/gif"}


@app.get("/")
def index():
    return render_template(
        "index.html",
        games=providers.GAMES,
        image_enabled=bool(__import__("os").environ.get("ANTHROPIC_API_KEY")),
        ebay_enabled=providers.ebay_configured(),
    )


@app.get("/api/search")
def api_search():
    q = request.args.get("q", "").strip()
    game = request.args.get("game", "pokemon")
    if game not in providers.GAMES:
        return jsonify(error="เกมที่ไม่รองรับ"), 400
    if len(q) < 2:
        return jsonify(error="พิมพ์ชื่อการ์ดอย่างน้อย 2 ตัวอักษร"), 400

    rates = providers.get_rates()
    try:
        cards = providers.search_cards(game, q)
    except requests.RequestException:
        return jsonify(error="ติดต่อแหล่งข้อมูลราคาไม่ได้ ลองใหม่อีกครั้งในอีกสักครู่"), 502
    except RuntimeError as e:
        return jsonify(error=str(e)), 502

    for c in cards:
        for p in c["prices"]:
            p["thb"] = providers.to_thb(p["amount"], p["currency"], rates)
        thbs = [p["thb"] for p in c["prices"] if p["thb"]]
        c["lowest_thb"] = min(thbs) if thbs else None

    ebay = None
    try:
        ebay = providers.ebay_listing_summary(q)
        if ebay:
            ebay["median_thb"] = providers.to_thb(ebay["median"], "USD", rates)
            ebay["low_thb"] = providers.to_thb(ebay["low"], "USD", rates)
    except Exception:
        ebay = None  # eBay เป็นข้อมูลเสริม ถ้าล้มเหลวก็ข้าม

    return jsonify(
        cards=cards,
        ebay=ebay,
        links=providers.outlinks(game, q),
        rates={"USD": rates.get("USD"), "EUR": rates.get("EUR"), "live": rates.get("live", False)},
    )


@app.get("/api/thai")
def api_thai():
    q = request.args.get("q", "").strip()
    if len(q) < 2:
        return jsonify(error="ชื่อการ์ดสั้นเกินไป"), 400
    rates = providers.get_rates()
    return jsonify(shops=providers.search_thai(q, rates))


@app.post("/api/image")
def api_image():
    f = request.files.get("image")
    if not f:
        return jsonify(error="ไม่พบไฟล์รูป"), 400
    if f.mimetype not in ALLOWED_IMAGES:
        return jsonify(error="รองรับเฉพาะ JPG, PNG, WEBP, GIF"), 400
    try:
        result = providers.identify_card_image(f.read(), f.mimetype)
    except providers.MissingKey:
        return jsonify(error="ยังไม่ได้ตั้งค่า ANTHROPIC_API_KEY จึงค้นหาด้วยรูปไม่ได้"), 400
    except requests.RequestException:
        return jsonify(error="อ่านรูปไม่สำเร็จ (ตรวจสอบ API key หรือขนาดรูป)"), 502
    if not result.get("name"):
        return jsonify(error="อ่านชื่อการ์ดจากรูปนี้ไม่ได้ ลองรูปที่ชัดขึ้น"), 422
    return jsonify(result)


if __name__ == "__main__":
    import os

    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=False)
