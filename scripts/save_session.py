import base64
import json
from pathlib import Path
from playwright.sync_api import sync_playwright

LOGIN_URL = "https://monev.maganghub.kemnaker.go.id/login"
OUTPUT_FILE = Path("session_b64.txt")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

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
            user_agent=USER_AGENT,
        )
        page = context.new_page()

        print("Membuka halaman login Monev...")
        page.goto(LOGIN_URL, wait_until="domcontentloaded")
        print("Silakan selesaikan verifikasi dan login di browser...")

        page.wait_for_url("**/monev.maganghub.kemnaker.go.id/dashboard**", timeout=180000)
        page.wait_for_timeout(3000)

        state = context.storage_state()
        b64_str = base64.b64encode(json.dumps(state).encode("utf-8")).decode("ascii")
        OUTPUT_FILE.write_text(b64_str, encoding="ascii")

        print(f"? Sesi berhasil disimpan ke {OUTPUT_FILE.resolve()}")
        browser.close()

if __name__ == "__main__":
    main()
