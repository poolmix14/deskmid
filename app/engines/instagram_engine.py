"""Motor de navegador para Instagram: fallback via pagina embed (posts publicos)."""
from __future__ import annotations

import re
from pathlib import Path

import httpx

from .base import DownloadResult, Engine, EngineError, LogCb, MediaInfo, ProgressCb, to_mp3

CODE_RE = re.compile(r"/(?:p|reel|tv|reels)/([A-Za-z0-9_-]+)")


class InstagramEngine(Engine):
    name = "browser-instagram"
    label = "Navegador + Instagram (posts publicos)"

    HOSTS = ("instagram.com", "instagr.am")

    def __init__(self, settings) -> None:
        super().__init__(settings)

    def available(self) -> bool:
        if not getattr(self.settings, "enable_browser_engine", True):
            return False
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except Exception:
            return False
        return True

    def supports(self, url: str) -> bool:
        low = url.lower()
        return any(host in low for host in self.HOSTS)

    # ---------- helpers ----------
    def _executable(self):
        path = getattr(self.settings, "chromium_path", "")
        if path and Path(path).is_file():
            return path
        return None

    @staticmethod
    def _shortcode(url: str) -> str:
        match = CODE_RE.search(url or "")
        if not match:
            raise EngineError(
                "Link do Instagram inválido: use o endereço completo do post "
                "(https://www.instagram.com/p/... ou /reel/...)."
            )
        code = match.group(1)
        if len(code) != 11:
            raise EngineError(
                "Link do Instagram incompleto: o código do post tem 11 caracteres "
                f"(veio {len(code)}). Copie o link de novo, direto do app."
            )
        return code

    def _open(self, url: str):
        """Abre a pagina embed e devolve (page, ctx, browser, dados do video)."""
        from playwright.sync_api import sync_playwright

        code = self._shortcode(url)
        embed = f"https://www.instagram.com/p/{code}/embed/captioned/"
        ua = getattr(self.settings, "user_agent", "")

        pw = sync_playwright().start()
        launch_kwargs = {
            "headless": True,
            "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        }
        exe = self._executable()
        if exe:
            launch_kwargs["executable_path"] = exe
        browser = pw.chromium.launch(**launch_kwargs)
        ctx = browser.new_context(user_agent=ua, locale="pt-BR", viewport={"width": 1366, "height": 900})
        page = ctx.new_page()
        page.goto(embed, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(3500)

        data = page.evaluate(
            """() => {
              const v = document.querySelector('video');
              const img = document.querySelector('img[src*="cdninstagram"]');
              let src = '';
              let w = 0, h = 0;
              if (v) {
                src = v.currentSrc || v.src || (v.querySelector('source') || {}).src || '';
                w = v.videoWidth || 0;
                h = v.videoHeight || 0;
              }
              const capEl = document.querySelector('div.Caption');
              const userEl = document.querySelector('a.CaptionUsername');
              let caption = capEl ? (capEl.innerText || '') : '';
              if (caption) {
                // a primeira linha e o nome do usuario; o resto e a legenda
                const parts = caption.split(String.fromCharCode(10)).map(s => s.trim()).filter(Boolean);
                caption = parts.length > 1 ? parts.slice(1).join(' ') : caption;
              }
              const owner = userEl ? (userEl.innerText || '').trim() : '';
              return {src: src, w: w, h: h, hasImg: !!img, caption: caption, owner: owner,
                      body: (document.body.innerText || '').slice(0, 400)};
            }"""
        )
        return pw, browser, page, data

    def _probe_data(self, url: str) -> dict:
        pw = browser = page = None
        try:
            pw, browser, page, data = self._open(url)
            if not data.get("src"):
                body = (data.get("body") or "").lower()
                if "quebrado" in body or "removido" in body or "not available" in body:
                    raise EngineError(
                        "Post do Instagram não encontrado: o link pode estar quebrado, "
                        "removido ou ser de um post privado."
                    )
                if data.get("hasImg"):
                    raise EngineError("Este post do Instagram é uma foto, não tem vídeo.")
                raise EngineError(
                    "Não consegui ler este post do Instagram: ele pode estar privado "
                    "ou exigir login."
                )
            if not data.get("h"):
                # descobre o tamanho real do video (o <video> da embed so tem metadados depois do play)
                try:
                    size = page.evaluate(
                        """async () => {
                            const v = document.querySelector('video');
                            if (!v) return {w: 0, h: 0};
                            const src = v.currentSrc || v.src || (v.querySelector('source') || {}).src || '';
                            if (!src) return {w: 0, h: 0};
                            const nv = document.createElement('video');
                            nv.preload = 'metadata';
                            nv.muted = true;
                            nv.src = src;
                            await new Promise((res) => {
                                nv.onloadedmetadata = res;
                                setTimeout(res, 8000);
                            });
                            return {w: nv.videoWidth || 0, h: nv.videoHeight || 0};
                        }"""
                    )
                    data["w"] = size.get("w") or data.get("w")
                    data["h"] = size.get("h") or data.get("h")
                except Exception:
                    pass
            return data
        finally:
            try:
                if browser:
                    browser.close()
            except Exception:
                pass
            try:
                if pw:
                    pw.stop()
            except Exception:
                pass

    # ---------- API ----------
    def probe(self, url: str) -> MediaInfo:
        if not self.available():
            raise EngineError("Playwright nao instalado.")
        data = self._probe_data(url)
        height = int(data.get("h") or 0)
        title = (data.get("caption") or "").strip() or "instagram"
        owner = (data.get("owner") or "").strip().lstrip("@")
        return MediaInfo(
            title=title,
            uploader=owner or "instagram",
            source_url=url,
            extra={"heights": [height] if height else [], "video_url": data.get("src")},
        )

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
        dest_dir.mkdir(parents=True, exist_ok=True)

        data = self._probe_data(url)
        video_url = data.get("src")
        if not video_url:
            raise EngineError("Instagram nao devolveu o endereco do video.")

        if log:
            log(f"instagram: baixando do CDN ({data.get('h') or '?'}p)")

        ua = getattr(self.settings, "user_agent", "")
        target = dest_dir / "instagram_video.mp4"
        if progress:
            progress(25.0, "", "", "baixando do CDN")
        try:
            with httpx.stream(
                "GET",
                video_url,
                follow_redirects=True,
                timeout=180.0,
                headers={"User-Agent": ua, "Referer": "https://www.instagram.com/"},
            ) as resp:
                if resp.status_code >= 400:
                    raise EngineError(f"HTTP {resp.status_code} ao baixar do CDN do Instagram")
                total = int(resp.headers.get("content-length") or 0)
                done = 0
                with open(target, "wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                        fh.write(chunk)
                        done += len(chunk)
                        if progress and total:
                            progress(25.0 + done / total * 73.0, "", "", "baixando do CDN")
        except httpx.HTTPError as exc:
            raise EngineError(str(exc)) from exc

        quality = f"{data.get('h')}p" if data.get("h") else "video"
        if mode == "audio":
            if log:
                log("convertendo para MP3 192k")
            target = to_mp3(target)
            quality = "MP3 192k"

        if progress:
            progress(100.0, "", "", "pronto")
        media = MediaInfo(
            title=(data.get("caption") or "").strip() or "instagram",
            uploader=(data.get("owner") or "").strip().lstrip("@") or "instagram",
            duration=0.0,
            filesize=target.stat().st_size,
            quality=quality,
            source_url=url,
        )
        return DownloadResult(path=target, info=media, engine=self.name, quality=quality)
