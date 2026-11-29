import base64
import json
from pathlib import Path
from playwright.sync_api import sync_playwright

LOGIN_URL = "https://monev.maganghub.kemnaker.go.id/login"
OUTPUT_FILE = Path("session_b64.txt")

def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=False,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            locale="id-ID",
            timezone_id="Asia/Jakarta",
            viewport={"width": 1366, "height": 768},
        )
        page = context.new_page()

        print("Membuka halaman login Monev...")
        page.goto(LOGIN_URL, wait_until="domcontentloaded")
        print("Silakan centang verifikasi Cloudflare dan login di jendela browser (batas waktu 3 menit)...")

        page.wait_for_url("**/monev.maganghub.kemnaker.go.id/dashboard**", timeout=180000)
        page.wait_for_timeout(2000)

        state = context.storage_state()
        b64_str = base64.b64encode(json.dumps(state).encode("utf-8")).decode("utf-8")
        OUTPUT_FILE.write_text(b64_str, encoding="utf-8")

        print(f"✅ Sesi berhasil disimpan ke {OUTPUT_FILE.resolve()}")
        browser.close()

if __name__ == "__main__":
    main()
