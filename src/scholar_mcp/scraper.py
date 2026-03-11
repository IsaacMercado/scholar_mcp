import argparse
import json
import os
import random
import string
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtWebEngineCore import (
    QWebEngineLoadingInfo,
    QWebEnginePage,
    QWebEngineProfile,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parent
DEFAULT_TIMEOUT_MS = 20000
DEFAULT_PROFILE_DIR = (
    Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    / "scholar-mcp"
    / "qt-profile"
)
HOME_URL = "https://scholar.google.com/"
CHROME_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)


def _random_delay_ms(minimum: int, maximum: int) -> int:
    return random.randint(minimum, maximum)


class ScholarScraper(QObject):
    def __init__(
        self, app: QApplication, target_url: str, timeout_ms: int, profile_dir: Path
    ) -> None:
        super().__init__()
        self.app = app
        self.target_url = target_url
        self.timeout_ms = timeout_ms
        self.profile_dir = profile_dir
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.should_prime_session = self._profile_needs_priming()
        self.profile = QWebEngineProfile("scholar-mcp", self)
        self.profile.setPersistentStoragePath(str(self.profile_dir / "storage"))
        self.profile.setCachePath(str(self.profile_dir / "cache"))
        self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.DiskHttpCache)
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.AllowPersistentCookies
        )
        self.profile.setHttpUserAgent(CHROME_USER_AGENT)
        self.profile.setHttpAcceptLanguage("en-US,en;q=0.9,es;q=0.8")
        self.page = QWebEnginePage(self.profile, self)
        self.page.loadFinished.connect(self._on_load_finished)
        self.page.loadingChanged.connect(self._on_loading_changed)

        self.timeout_timer = QTimer()
        self.timeout_timer.setSingleShot(True)
        self.timeout_timer.timeout.connect(self._on_timeout)
        self.load_error = ""
        self.payload: dict | None = None
        self.priming_in_progress = False

    def start(self) -> None:
        self.timeout_timer.start(self.timeout_ms)
        if self.should_prime_session and self.target_url != HOME_URL:
            self.priming_in_progress = True
            QTimer.singleShot(
                _random_delay_ms(700, 1400), lambda: self.page.load(QUrl(HOME_URL))
            )
            return

        QTimer.singleShot(
            _random_delay_ms(700, 1400), lambda: self.page.load(QUrl(self.target_url))
        )

    def _profile_needs_priming(self) -> bool:
        storage_dir = self.profile_dir / "storage"
        cache_dir = self.profile_dir / "cache"
        return not storage_dir.exists() and not cache_dir.exists()

    def _navigate_to_target(self) -> None:
        self.priming_in_progress = False
        self.page.load(QUrl(self.target_url))

    def _on_load_finished(self, ok: bool) -> None:
        if self.priming_in_progress:
            QTimer.singleShot(_random_delay_ms(1200, 2600), self._navigate_to_target)
            return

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

        QTimer.singleShot(_random_delay_ms(1300, 2600), self._extract_results)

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
            QTimer.singleShot(
                _random_delay_ms(350, 900),
                lambda: self._extract_citation_links(index + 1),
            )
            return

        QTimer.singleShot(
            _random_delay_ms(900, 1800), lambda: self._read_citation_links(index)
        )

    def _read_citation_links(self, index: int) -> None:
        script = ROOT.joinpath("js", "read_citation_links.js").read_text(
            encoding="utf-8"
        )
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

        QTimer.singleShot(
            _random_delay_ms(700, 1600),
            lambda: self._extract_citation_links(index + 1),
        )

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


class ScholarWarmupWindow(QWebEngineView):
    def __init__(
        self, profile: QWebEngineProfile, target_url: str, timeout_ms: int
    ) -> None:
        super().__init__()
        self.target_url = target_url
        self.timeout_ms = timeout_ms
        self.page_handle = QWebEnginePage(profile, self)
        self.setPage(self.page_handle)
        self.setWindowTitle("Scholar MCP Warmup")
        self.resize(1280, 900)
        self.result: dict[str, object] = {
            "ok": True,
            "mode": "warmup",
            "page_url": target_url,
            "profile_dir": profile.persistentStoragePath(),
            "message": "Warmup window closed.",
        }

        self.timeout_timer = QTimer(self)
        self.timeout_timer.setSingleShot(True)
        self.timeout_timer.timeout.connect(self._on_timeout)
        if timeout_ms > 0:
            self.timeout_timer.start(timeout_ms)

        self.loadFinished.connect(self._on_load_finished)

    def start(self) -> None:
        self.show()
        self.load(QUrl(self.target_url))

    def _on_load_finished(self, ok: bool) -> None:
        current_url = self.url().toString()
        if not ok:
            self.result = {
                "ok": False,
                "mode": "warmup",
                "page_url": current_url or self.target_url,
                "message": "Warmup window failed to load the target page.",
            }
            return

        self.result["page_url"] = current_url

    def _on_timeout(self) -> None:
        self.result = {
            "ok": False,
            "mode": "warmup",
            "page_url": self.url().toString() or self.target_url,
            "message": "Warmup window timed out before it was closed.",
        }
        self.close()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self.timeout_timer.isActive():
            self.timeout_timer.stop()
        super().closeEvent(event)
        QApplication.instance().quit()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Google Scholar scraper via PySide6")
    parser.add_argument("--url", required=True, help="Target Google Scholar URL")
    parser.add_argument(
        "--timeout-ms",
        type=int,
        default=DEFAULT_TIMEOUT_MS,
        help="Timeout in milliseconds",
    )
    parser.add_argument(
        "--profile-dir",
        default=str(DEFAULT_PROFILE_DIR),
        help="Persistent Qt WebEngine profile directory",
    )
    parser.add_argument(
        "--interactive-warmup",
        action="store_true",
        help="Open a visible browser window for manual warmup using the persistent profile",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    app = QApplication(sys.argv)
    profile_dir = Path(args.profile_dir).expanduser()

    if args.interactive_warmup:
        profile_dir.mkdir(parents=True, exist_ok=True)
        profile = QWebEngineProfile("scholar-mcp", app)
        profile.setPersistentStoragePath(str(profile_dir / "storage"))
        profile.setCachePath(str(profile_dir / "cache"))
        profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.DiskHttpCache)
        profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.AllowPersistentCookies
        )
        profile.setHttpUserAgent(CHROME_USER_AGENT)
        profile.setHttpAcceptLanguage("en-US,en;q=0.9,es;q=0.8")

        warmup_window = ScholarWarmupWindow(
            profile=profile,
            target_url=args.url,
            timeout_ms=max(0, args.timeout_ms),
        )
        warmup_window.start()
        exit_code = app.exec()
        print(json.dumps(warmup_window.result, ensure_ascii=False))
        return exit_code

    scraper = ScholarScraper(
        app=app,
        target_url=args.url,
        timeout_ms=max(1000, args.timeout_ms),
        profile_dir=profile_dir,
    )
    scraper.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
