import argparse
import json
import string
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtWebEngineCore import QWebEngineLoadingInfo, QWebEnginePage
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parent
EXTRACT_DELAY_MS = 1200
DEFAULT_TIMEOUT_MS = 20000
CHROME_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)


class ScholarScraper(QObject):
    def __init__(self, app: QApplication, target_url: str, timeout_ms: int) -> None:
        super().__init__()
        self.app = app
        self.target_url = target_url
        self.timeout_ms = timeout_ms
        self.page = QWebEnginePage()
        self.page.profile().setHttpUserAgent(CHROME_USER_AGENT)
        self.page.profile().setHttpAcceptLanguage("en-US,en;q=0.9,es;q=0.8")
        self.page.loadFinished.connect(self._on_load_finished)
        self.page.loadingChanged.connect(self._on_loading_changed)

        self.timeout_timer = QTimer()
        self.timeout_timer.setSingleShot(True)
        self.timeout_timer.timeout.connect(self._on_timeout)
        self.load_error = ""
        self.payload: dict | None = None

    def start(self) -> None:
        self.timeout_timer.start(self.timeout_ms)
        self.page.load(QUrl(self.target_url))

    def _on_load_finished(self, ok: bool) -> None:
        if not ok:
            self._emit_and_quit(
                {
                    "ok": False,
                    "error": self.load_error or "Failed to load Google Scholar.",
                    "page_url": self.page.url().toString(),
                    "results": [],
                }
            )
            return

        QTimer.singleShot(EXTRACT_DELAY_MS, self._extract_results)

    def _extract_results(self) -> None:
        script = ROOT.joinpath("js", "extract_results.js").read_text(encoding="utf-8")
        self.page.runJavaScript(script, self._handle_results)

    def _extract_citation_links(self, index: int) -> None:
        if not self.payload:
            self._emit_and_quit(
                {
                    "ok": False,
                    "error": "Missing payload while extracting citation links.",
                    "results": [],
                }
            )
            return

        results = self.payload.get("results", [])
        if index >= len(results):
            self._emit_and_quit(self.payload)
            return

        script = string.Template(
            ROOT.joinpath("js", "extract_citation_links.js").read_text(encoding="utf-8")
        ).substitute(index=index)

        self.page.runJavaScript(
            script,
            lambda clicked: self._handle_citation_click(index, bool(clicked)),
        )

    def _handle_citation_click(self, index: int, clicked: bool) -> None:
        if not clicked:
            QTimer.singleShot(0, lambda: self._extract_citation_links(index + 1))
            return

        QTimer.singleShot(EXTRACT_DELAY_MS, lambda: self._read_citation_links(index))

    def _read_citation_links(self, index: int) -> None:
        script = ROOT.joinpath("js", "read_citation_links.js").read_text(encoding="utf-8")
        self.page.runJavaScript(
            script,
            lambda payload: self._handle_citation_links(index, payload),
        )

    def _handle_citation_links(self, index: int, payload: str | None) -> None:
        links: list[dict] = []
        if isinstance(payload, str):
            try:
                decoded = json.loads(payload)
                if isinstance(decoded, list):
                    links = decoded
            except json.JSONDecodeError:
                links = []

        if self.payload and index < len(self.payload.get("results", [])):
            result = self.payload["results"][index]
            result["citation_links"] = links
            for item in links:
                label = str(item.get("label", "")).strip().lower()
                url = str(item.get("url", "")).strip()
                if label == "bibtex":
                    result["bibtex_url"] = url
                elif label == "endnote":
                    result["endnote_url"] = url
                elif label == "refman":
                    result["refman_url"] = url
                elif label == "refworks":
                    result["refworks_url"] = url

        QTimer.singleShot(250, lambda: self._extract_citation_links(index + 1))

    def _on_loading_changed(self, info: QWebEngineLoadingInfo) -> None:
        if info.status() == QWebEngineLoadingInfo.LoadStatus.LoadFailedStatus:
            self.load_error = (
                f"Google Scholar load failed: {info.errorString()} "
                f"(code={info.errorCode()}, url={info.url().toString()})"
            )

    def _handle_results(self, payload: str | None) -> None:
        if not isinstance(payload, str):
            self._emit_and_quit(
                {
                    "ok": False,
                    "error": "Unexpected response while extracting results.",
                    "results": [],
                }
            )
            return

        try:
            decoded_payload = json.loads(payload)
        except json.JSONDecodeError:
            self._emit_and_quit(
                {
                    "ok": False,
                    "error": "Unexpected non-JSON response while extracting results.",
                    "results": [],
                }
            )
            return

        self.payload = decoded_payload

        if decoded_payload.get("captcha") or not decoded_payload.get("results"):
            self._emit_and_quit(decoded_payload)
            return

        self._extract_citation_links(0)

    def _on_timeout(self) -> None:
        self._emit_and_quit(
            {
                "ok": False,
                "error": "Timed out waiting for Google Scholar.",
                "page_url": self.target_url,
                "results": [],
            }
        )

    def _emit_and_quit(self, payload: dict) -> None:
        if self.timeout_timer.isActive():
            self.timeout_timer.stop()

        print(json.dumps(payload, ensure_ascii=False))
        self.app.quit()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Google Scholar scraper via PySide6")
    parser.add_argument("--url", required=True, help="Target Google Scholar URL")
    parser.add_argument(
        "--timeout-ms",
        type=int,
        default=DEFAULT_TIMEOUT_MS,
        help="Timeout in milliseconds",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    app = QApplication(sys.argv)
    scraper = ScholarScraper(
        app=app,
        target_url=args.url,
        timeout_ms=max(1000, args.timeout_ms),
    )
    scraper.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())