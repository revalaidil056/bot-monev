"""Small in-memory Monev portal used for local Playwright integration tests.

Run with:
    python scripts/mock_monev_server.py

This server only binds to loopback and never calls the production portal.
Submitted entries are kept in memory and disappear when the process stops.
"""

from __future__ import annotations

import html
import json
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


HOST = "127.0.0.1"
PORT = 8787


def _today() -> str:
    return date.today().isoformat()


def _indonesian_date(value: str) -> str:
    months = (
        "Januari", "Februari", "Maret", "April", "Mei", "Juni",
        "Juli", "Agustus", "September", "Oktober", "November", "Desember",
    )
    parsed = date.fromisoformat(value)
    return f"{parsed.day} {months[parsed.month - 1]} {parsed.year}"


def _seed_entries() -> dict[str, dict[str, str]]:
    entries: dict[str, dict[str, str]] = {}
    cursor = date.today() - timedelta(days=1)
    while len(entries) < 4:
        if cursor.weekday() < 5:
            key = cursor.isoformat()
            entries[key] = {
                "uraian_aktivitas": (
                    "Melakukan peninjauan modul aplikasi, memperbaiki beberapa bagian implementasi, "
                    "dan memvalidasi alur kerja bersama mentor sesuai target pengembangan mingguan."
                ),
                "pembelajaran": (
                    "Mempelajari cara menelusuri dependensi antar komponen, memvalidasi perubahan secara "
                    "bertahap, serta menjaga kualitas implementasi melalui pengujian yang terukur."
                ),
                "kendala": (
                    "Terdapat penyesuaian kecil pada konfigurasi pengujian, tetapi dapat diselesaikan dengan "
                    "memeriksa dokumentasi dan melakukan verifikasi ulang terhadap hasil perubahan."
                ),
                "status": "Hadir disetujui",
            }
        cursor -= timedelta(days=1)
    return entries


ENTRIES = _seed_entries()


def _page(title: str, body: str) -> bytes:
    return f"""<!doctype html>
<html lang="id"><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>body{{font-family:Arial,sans-serif;max-width:1000px;margin:2rem auto;line-height:1.5}}
nav a{{margin-right:1rem}} textarea{{display:block;width:100%;min-height:130px;margin:.5rem 0 1rem}}
label{{font-weight:600}} .badge{{display:inline-block;padding:.3rem .6rem;background:#e6f4ea}}
tr{{vertical-align:top}} td,th{{padding:.7rem;border:1px solid #ccc}} table{{border-collapse:collapse;width:100%}}
button{{padding:.6rem 1rem}}</style></head><body>
<header><strong>Halo, Reval</strong><nav>
<a href="/dashboard">Beranda</a><a href="/dashboard/riwayat">Riwayat</a>
<a href="/dashboard/perkembangan">Perkembangan</a><a href="/dashboard/akun">Akun</a>
</nav></header>{body}</body></html>""".encode()


def _detail(date_str: str, entry: dict[str, str]) -> str:
    return f"""<h1>Detail laporan · {_indonesian_date(date_str)}</h1>
<p class="badge">{html.escape(entry["status"])}</p>
<h2>Uraian Aktivitas</h2><p>{html.escape(entry["uraian_aktivitas"])}</p>
<h2>Pembelajaran yang Diperoleh</h2><p>{html.escape(entry["pembelajaran"])}</p>
<h2>Kendala yang Dialami</h2><p>{html.escape(entry["kendala"])}</p>"""


class MockHandler(BaseHTTPRequestHandler):
    server_version = "MockMonev/1.0"

    def _send(self, content: bytes, status: int = 200, content_type: str = "text/html") -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if parsed.path == "/dashboard":
            today_entry = ENTRIES.get(_today())
            status = today_entry["status"] if today_entry else "Belum diisi"
            body = f"<h1>Beranda</h1><p>Laporan hari ini ({_today()}): " \
                f"<span class=\"badge\">{html.escape(status)}</span></p>"
            self._send(_page("Dashboard Monev", body))
            return

        if parsed.path == "/dashboard/riwayat" and query.get("view") == ["edit"]:
            target = query.get("date", [_today()])[0]
            entry = ENTRIES.get(target)
            if entry:
                self._send(_page("Detail Laporan", _detail(target, entry)))
                return
            body = f"""<h1>Tambah laporan · {_indonesian_date(target)}</h1>
<form method="post" action="/api/submit" onsubmit="return submitReport(event)">
<input type="hidden" name="date" value="{html.escape(target)}">
<label for="activity">Uraian aktivitas</label>
<textarea id="activity" name="uraian_aktivitas" required minlength="100"></textarea>
<label for="learning">Pembelajaran yang diperoleh</label>
<textarea id="learning" name="pembelajaran" required minlength="100"></textarea>
<label for="obstacle">Kendala yang dialami</label>
<textarea id="obstacle" name="kendala" required minlength="100"></textarea>
<label><input type="checkbox" name="agreement" required> Saya menyetujui laporan ini</label>
<button type="submit">Simpan dan Kirim</button></form>
<script>
async function submitReport(event) {{ event.preventDefault();
  const form = event.target; const response = await fetch('/api/submit', {{method:'POST', body:new URLSearchParams(new FormData(form))}});
  if (!response.ok) {{ alert(await response.text()); return false; }}
  window.location.href = '/dashboard/riwayat?date=' + encodeURIComponent(form.date.value) + '&view=edit';
  return false; }}
</script>"""
            self._send(_page("Tambah Laporan", body))
            return

        if parsed.path == "/dashboard/riwayat":
            rows = "".join(
                f"<tr><td>{_indonesian_date(key)}</td><td>{html.escape(value['status'])}</td>"
                f"<td>{html.escape(value['uraian_aktivitas'])}</td>"
                f"<td><a href=\"/dashboard/riwayat?date={key}&view=edit\">Lihat</a></td></tr>"
                for key, value in sorted(ENTRIES.items(), reverse=True)
            )
            body = f"""<h1>Riwayat Logbook</h1><table>
<thead><tr><th>Tanggal</th><th>Status</th><th>Uraian Aktivitas</th><th>Aksi</th></tr></thead>
<tbody>{rows}</tbody></table>"""
            self._send(_page("Riwayat Logbook", body))
            return

        self._send(b"Not Found", status=404, content_type="text/plain")

    def do_POST(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
        if urlparse(self.path).path != "/api/submit":
            self._send(b"Not Found", status=404, content_type="text/plain")
            return
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8")
        values = {key: parts[-1] for key, parts in parse_qs(raw).items()}
        required = ("date", "uraian_aktivitas", "pembelajaran", "kendala")
        if not all(len(values.get(key, "").strip()) >= 100 for key in required[1:]):
            self._send(b"All logbook fields must contain at least 100 characters", status=400, content_type="text/plain")
            return
        if "agreement" not in values:
            self._send(b"Agreement is required", status=400, content_type="text/plain")
            return
        ENTRIES[values["date"]] = {
            **{key: values[key].strip() for key in required[1:]},
            "status": "Menunggu Tindakan Mentor",
        }
        self._send(json.dumps({"ok": True}).encode(), content_type="application/json")

    def log_message(self, format: str, *args: object) -> None:
        print(f"[mock-monev] {self.address_string()} - {format % args}")


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), MockHandler)
    print(f"Mock Monev listening on http://{HOST}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nMock Monev stopped.")
    finally:
        server.server_close()
