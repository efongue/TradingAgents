"""Run Node and Puppeteer against the local, isolated web server."""

import subprocess
from http.server import ThreadingHTTPServer
from threading import Thread

from web_ui.tests.server_fixture import WEB_UI, server


class ReadOnlyHandler(server.Handler):
    def do_POST(self):
        self.send_error(405)

    def do_DELETE(self):
        self.send_error(405)


def seed_history():
    job_id = "12345678-abcd-4abc-8abc-123456789abc"
    report = server.REPORTS_DIR / job_id / "complete_report.md"
    server.save_history({
        "id": job_id,
        "ticker": "NVDA",
        "created_at": "05/01/2026 12:00",
        "analysis_date": "2026-01-05",
        "report_path": str(report),
        "result": {
            "raw_decision": "BUY",
            "display_decision": "ACHETER",
            "summary": "Test",
            "snapshot": {"close": 100},
            "execution_levels": {"entry_price": 100, "target_price": 120, "stop_loss": 90},
            "reliability": {"blocked": False},
        },
    })
    report.write_text("# NVDA", encoding="utf-8")


def main():
    server.LLM_ENDPOINT = ""
    server.load_ohlcv = lambda *_: None
    server.live_stock_search = lambda *_: []
    seed_history()
    tests = sorted((WEB_UI / "tests").glob("*.test.js"))
    with ThreadingHTTPServer(("127.0.0.1", 8787), ReadOnlyHandler) as httpd:
        worker = Thread(target=httpd.serve_forever)
        worker.start()
        try:
            return subprocess.call(
                ["node", "--test", "--test-concurrency=2", *tests], cwd=WEB_UI,
            )
        finally:
            httpd.shutdown()
            worker.join()


if __name__ == "__main__":
    raise SystemExit(main())
