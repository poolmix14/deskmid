"""Motor de navegador (fdownloader.net): usado como fallback para Facebook sem login."""
from __future__ import annotations

import re
from pathlib import Path

import httpx

from .base import DownloadResult, Engine, EngineError, LogCb, MediaInfo, ProgressCb, to_mp3


MODE_HEIGHTS = {"2160": 2160, "1440": 1440, "1080": 1080, "720": 720, "480": 480}


class BrowserEngine(Engine):
    name = "browser-fdownloader"
    label = "Navegador + fdownloader.net (Facebook sem login)"

    FACEBOOK_HOSTS = ("facebook.com", "fb.watch", "fb.com", "m.facebook.com", "fbcdn.net")

    def __init__(self, settings) -> None:
        super().__init__(settings)
        self._playwright = None

    def available(self) -> bool:
        if not self.settings.enable_browser_engine:
            return False
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except Exception:
            return False
        return True

    def supports(self, url: str) -> bool:
        low = url.lower()
        return any(host in low for host in self.FACEBOOK_HOSTS)

    def probe(self, url: str) -> MediaInfo:
        """Le as qualidades oferecidas pelo fdownloader (sem baixar o video)."""
        if not self.available():
            raise EngineError("Playwright nao instalado.")
        from playwright.sync_api import sync_playwright

        ua = self.settings.user_agent
        with sync_playwright() as pw:
            launch_kwargs = {
                "headless": True,
                "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            }
            exe = self._executable()
            if exe:
                launch_kwargs["executable_path"] = exe
            browser = pw.chromium.launch(**launch_kwargs)
            try:
                ctx = browser.new_context(
                    user_agent=ua, locale="pt-BR", viewport={"width": 1366, "height": 900}
                )
                page = ctx.new_page()
                page.goto(self.settings.fdownloader_url, wait_until="domcontentloaded", timeout=60_000)
                page.wait_for_timeout(1500)
                field = page.locator(
                    'input[placeholder*="Insira"], input[placeholder*="Insert"], input[type="text"]'
                ).first
                field.wait_for(state="visible", timeout=20_000)
                field.fill(url)
                page.locator('button:has-text("Baixar"), button:has-text("Download")').first.click()
                selector = 'a[href*="download?token="], a[href*="snapcdn.app/download"]'
                page.wait_for_selector(selector, timeout=self.settings.fdownloader_wait_ms)
                rows = page.eval_on_selector_all(
                    selector,
                    "els => els.map(e => (e.closest('tr') || e.parentElement || {}).innerText || '')",
                )
                title = ""
                noise = ("downloader", "aplicativo", "android", "play store", "baixe agora")
                for sel in ('[class*="video-title"]', '[class*="video_title"]', "h1", "h2", "h3"):
                    try:
                        texts = page.locator(sel).all_inner_texts()
                    except Exception:
                        texts = []
                    for item in texts:
                        item = (item or "").strip()
                        low = item.lower()
                        if 3 < len(item) < 200 and not any(word in low for word in noise):
                            title = item
                            break
                    if title:
                        break
                if not title:
                    try:
                        title = page.title()
                    except Exception:
                        title = ""
            finally:
                browser.close()

        heights: list[int] = []
        for row in rows:
            match = re.search(r"(\d{3,4})\s*[pP]", row or "")
            if match:
                height = int(match.group(1))
                if height not in heights:
                    heights.append(height)
        heights.sort(reverse=True)
        return MediaInfo(
            title=title or "facebook_video",
            uploader="facebook",
            source_url=url,
            extra={"heights": heights},
        )

    def _executable(self):
        path = self.settings.chromium_path
        if path and Path(path).is_file():
            return path
        return None

    def download(
        self,
        url: str,
        dest_dir: Path,
        mode: str = "max",
        progress: ProgressCb | None = None,
        log: LogCb | None = None,
    ) -> DownloadResult:
        if not self.available():
            raise EngineError("Playwright nao instalado.")
        from playwright.sync_api import sync_playwright

        dest_dir.mkdir(parents=True, exist_ok=True)
        ua = self.settings.user_agent

        with sync_playwright() as pw:
            launch_kwargs = {"headless": True, "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"]}
            exe = self._executable()
            if exe:
                launch_kwargs["executable_path"] = exe
            browser = pw.chromium.launch(**launch_kwargs)
            try:
                ctx = browser.new_context(user_agent=ua, locale="pt-BR", viewport={"width": 1366, "height": 900})
                page = ctx.new_page()
                if log:
                    log(f"abrindo {self.settings.fdownloader_url}")
                page.goto(self.settings.fdownloader_url, wait_until="domcontentloaded", timeout=60_000)
                page.wait_for_timeout(1500)

                field = page.locator(
                    'input[placeholder*="Insira"], input[placeholder*="Insert"], input[type="text"]'
                ).first
                field.wait_for(state="visible", timeout=20_000)
                field.fill(url)

                button = page.locator('button:has-text("Baixar"), button:has-text("Download")').first
                button.click()
                if progress:
                    progress(15.0, "", "", "consultando servidor")

                selector = 'a[href*="download?token="], a[href*="snapcdn.app/download"]'
                page.wait_for_selector(selector, timeout=self.settings.fdownloader_wait_ms)
                links = page.eval_on_selector_all(
                    selector,
                    "els => els.map(e => ({href: e.href, row: (e.closest('tr') || e.parentElement || {}).innerText || ''}))",
                )
            finally:
                browser.close()

        if not links:
            raise EngineError("fdownloader nao retornou link de download.")

        def height_of(item: dict) -> int:
            match = re.search(r"(\d{3,4})\s*[pP]", item.get("row", "") or "")
            return int(match.group(1)) if match else 0

        def score(item: dict) -> int:
            return height_of(item) * 10 + (1 if "HD" in (item.get("row") or "") else 0)

        # respeita a qualidade escolhida na interface
        want_h = MODE_HEIGHTS.get(mode)
        pool = links
        if want_h:
            exact = [i for i in links if height_of(i) == want_h]
            lower = [i for i in links if 0 < height_of(i) <= want_h]
            pool = exact or lower or links
        best = sorted(pool, key=score, reverse=True)[0]
        row_text = (best.get("row") or "").strip()
        match = re.search(r"(\d{3,4}\s*[pP](?:\s*\([A-Za-z]+\))?)", row_text)
        quality = match.group(1) if match else (row_text.split("\n")[0] if row_text else "")
        if log:
            log(f"fdownloader: {quality}")

        if progress:
            progress(40.0, "", "", "baixando do CDN")
        try:
            with httpx.stream(
                "GET",
                best["href"],
                follow_redirects=True,
                timeout=180.0,
                headers={"User-Agent": ua, "Referer": "https://fdownloader.net/"},
            ) as resp:
                if resp.status_code >= 400:
                    raise EngineError(f"HTTP {resp.status_code} ao baixar do CDN")
                total = int(resp.headers.get("content-length") or 0)
                done = 0
                target = dest_dir / "facebook_video.mp4"
                with open(target, "wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                        fh.write(chunk)
                        done += len(chunk)
                        if progress and total:
                            progress(40.0 + done / total * 58.0, "", "", "baixando do CDN")
        except httpx.HTTPError as exc:
            raise EngineError(str(exc)) from exc

        if mode == "audio":
            if log:
                log("convertendo para MP3 192k")
            target = to_mp3(target)
            quality = "MP3 192k"

        if progress:
            progress(100.0, "", "", "pronto")
        media = MediaInfo(
            title="facebook_video",
            duration=0.0,
            filesize=target.stat().st_size,
            quality=quality,
            source_url=url,
        )
        return DownloadResult(path=target, info=media, engine=self.name, quality=quality)