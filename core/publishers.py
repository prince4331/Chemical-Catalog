"""Website and Facebook Page publishers (REST / Graph API first, Playwright browser automation fallback)."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .config import resolve_path
from .chem_data import PUBCHEM_PAGE, pretty_formula
from .models import JobResult
from .spec_card import description_html
from .utils import get_logger, retry, safe_format, slugify

log = get_logger("publish")


class PublishError(Exception):
    """A publishing failure that retrying will not fix (bad token, 4xx, missing config)."""


class TransientPublishError(Exception):
    """A failure worth retrying (network error, 5xx, rate limit)."""


def _values_for(job: JobResult, extra: dict | None = None) -> dict[str, Any]:
    assert job.product is not None
    values = dict(job.product.template_values())
    values.update({
        "price": job.input.price if job.input else "",
        "moq": job.input.moq if job.input else "",
        "notes": job.input.notes if job.input else "",
        "ad_image_path": job.ad_image,
        "video_path": job.video,
        "spec_card_path": job.spec_card,
        "chemical_formula_pretty": pretty_formula(job.product.chemical_formula),
        "pubchem_url": PUBCHEM_PAGE.format(cid=job.product.pubchem_cid) if job.product.pubchem_cid else "",
        "description_html": description_html(job.product),
        "slug": slugify(job.product.product_name),
    })
    values.update(extra or {})
    return values


def render_mapping(mapping: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, tpl in mapping.items():
        if isinstance(tpl, str):
            out[key] = safe_format(tpl, values)
        elif isinstance(tpl, dict):
            out[key] = render_mapping(tpl, values)
        else:
            out[key] = tpl
    return out


def _dig(data: Any, dotted: str) -> Any:
    for part in (dotted or "").split("."):
        if not part:
            continue
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


def _check_response(resp, what: str) -> Any:
    code = getattr(resp, "status_code", 0)
    try:
        body = resp.json()
    except Exception:
        body = None
    if 200 <= code < 300:
        return body if body is not None else getattr(resp, "text", "")
    detail = ""
    if isinstance(body, dict):
        err = body.get("error")
        detail = err.get("message") if isinstance(err, dict) else (err or body.get("message") or "")
    detail = detail or (getattr(resp, "text", "") or "")[:300]
    if code in (408, 429) or code >= 500:
        raise TransientPublishError(f"{what}: HTTP {code} {detail}")
    raise PublishError(f"{what}: HTTP {code} {detail}")


# =================================================================== ledger
class PublishLedger:
    """Remembers what was already published so a re-run doesn't post the same product twice."""

    _lock = threading.Lock()

    def __init__(self, path: Path):
        self.path = path

    def _load(self) -> dict:
        if self.path.exists():
            try:
                return json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                return {}
        return {}

    def get(self, product_name: str, target: str) -> dict | None:
        with self._lock:
            return self._load().get(slugify(product_name), {}).get(target)

    def record(self, product_name: str, target: str, info: dict) -> None:
        with self._lock:
            data = self._load()
            data.setdefault(slugify(product_name), {})[target] = {**info, "at": time.strftime("%Y-%m-%d %H:%M")}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)

    def clear(self) -> None:
        with self._lock:
            self.path.unlink(missing_ok=True)


# ================================================================== website
class WebsitePublisher:
    def __init__(self, cfg: dict, http: Any = None, playwright_factory: Callable | None = None):
        self.cfg = cfg
        self.http = http  # a requests-like module/session (injectable for tests)
        self.playwright_factory = playwright_factory

    def _requests(self):
        if self.http is None:
            import requests
            self.http = requests.Session()
        return self.http

    def publish(self, job: JobResult, *, attempts: int = 3, backoff: float = 2.0,
                stop_event: threading.Event | None = None, artifacts_dir: Path | None = None) -> str:
        mode = self.cfg.get("mode", "rest")
        errors: list[str] = []
        if mode in ("rest", "rest_then_playwright"):
            try:
                return retry(lambda: self._publish_rest(job), attempts=attempts, backoff=backoff,
                             exceptions=(TransientPublishError, OSError), no_retry=(PublishError,),
                             label="website REST upload", stop_event=stop_event)
            except Exception as exc:
                errors.append(f"REST: {exc}")
                if mode == "rest":
                    raise
                log.warning("Website REST upload failed (%s); trying browser automation.", exc)
        if mode in ("playwright", "rest_then_playwright"):
            try:
                return retry(lambda: self._publish_playwright(job, artifacts_dir), attempts=max(1, attempts - 1),
                             backoff=backoff, no_retry=(PublishError,), label="website browser upload",
                             stop_event=stop_event)
            except Exception as exc:
                errors.append(f"Browser: {exc}")
        raise PublishError("; ".join(errors) or f"unknown website mode '{mode}'")

    # ------------------------------------------------------------- REST
    def _headers(self, rest: dict) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        token = rest.get("token", "")
        auth = rest.get("auth_type", "bearer")
        if token:
            if auth == "bearer":
                headers["Authorization"] = f"Bearer {token}"
            elif auth == "api_key":
                headers[rest.get("api_key_header", "X-API-Key")] = token
            elif auth == "token":
                headers["Authorization"] = f"Token {token}"
        headers.update(rest.get("extra_headers") or {})
        return headers

    def main_image(self, job: JobResult) -> str:
        """The product page's main picture: the clean product photo, or the ad if there is none."""
        prefer = self.cfg.get("rest", {}).get("main_image", "photo")
        if prefer == "photo" and job.source_image and Path(job.source_image).exists():
            return job.source_image
        return job.ad_image or job.source_image

    def _publish_rest(self, job: JobResult) -> str:
        rest = self.cfg.get("rest", {})
        endpoint = rest.get("endpoint_url", "")
        if not endpoint:
            raise PublishError("Website endpoint URL is not set (AI & Integrations > Website).")
        if not endpoint.startswith("https://") and not endpoint.startswith("http://localhost") \
                and not endpoint.startswith("http://127.0.0.1"):
            log.warning("Website endpoint is not HTTPS; credentials may be sent unencrypted.")
        http = self._requests()
        headers = self._headers(rest)
        timeout = float(rest.get("timeout_seconds", 30))
        verify = bool(rest.get("verify_ssl", True))
        image = self.main_image(job)
        extra: dict[str, Any] = {"image_url": "", "spec_card_url": "", "structure_image_url": ""}

        def upload(path: str) -> str:
            with open(path, "rb") as fh:
                resp = http.post(rest["image_upload_url"], headers=headers, timeout=timeout, verify=verify,
                                 files={rest.get("image_field", "image"): (Path(path).name, fh, _mime(path))})
            body = _check_response(resp, "image upload")
            return str(_dig(body, rest.get("image_url_response_key", "url")) or "")

        if rest.get("image_upload_url"):
            if image and Path(image).exists():
                extra["image_url"] = upload(image)
            if rest.get("upload_spec_images", True):
                if job.spec_card and Path(job.spec_card).exists():
                    extra["spec_card_url"] = upload(job.spec_card)
                if job.structure_image and Path(job.structure_image).exists():
                    extra["structure_image_url"] = upload(job.structure_image)
        assert job.product is not None
        extra["description_html"] = description_html(job.product, extra["structure_image_url"])

        payload = render_mapping(rest.get("field_mapping") or {}, _values_for(job, extra))
        method = rest.get("method", "POST").upper()
        if rest.get("send_as", "json") == "multipart":
            files = None
            fh = None
            if image and Path(image).exists() and not rest.get("image_upload_url"):
                fh = open(image, "rb")
                files = {rest.get("image_field", "image"): (Path(image).name, fh, "image/png")}
            try:
                resp = http.request(method, endpoint, headers=headers, data=payload, files=files,
                                    timeout=timeout, verify=verify)
            finally:
                if fh:
                    fh.close()
        else:
            resp = http.request(method, endpoint, headers={**headers, "Content-Type": "application/json"},
                                json=payload, timeout=timeout, verify=verify)
        body = _check_response(resp, "website upload")
        ref = ""
        if isinstance(body, dict):
            ref = str(_dig(body, "url") or _dig(body, "id") or _dig(body, "data.id") or _dig(body, "data.slug") or "")
        log.info("Website upload OK for %s %s", job.name, ref)
        return f"uploaded {ref}".strip()

    # ------------------------------------------------------- Playwright
    def _publish_playwright(self, job: JobResult, artifacts_dir: Path | None) -> str:
        pw_cfg = self.cfg.get("playwright", {})
        url = pw_cfg.get("new_product_url", "")
        if not url:
            raise PublishError("Website 'new product page' URL is not set for browser automation.")
        factory = self.playwright_factory or _default_playwright
        timeout_ms = int(float(pw_cfg.get("timeout_seconds", 45)) * 1000)
        values = _values_for(job)
        with factory() as pw:
            browser = pw.chromium.launch(headless=bool(pw_cfg.get("headless", True)))
            try:
                page = browser.new_page()
                page.set_default_timeout(timeout_ms)
                if pw_cfg.get("login_url"):
                    if not pw_cfg.get("username") or not pw_cfg.get("password"):
                        raise PublishError("Website login username/password are not set.")
                    page.goto(pw_cfg["login_url"])
                    page.fill(pw_cfg.get("username_selector", "input[name='email']"), pw_cfg["username"])
                    page.fill(pw_cfg.get("password_selector", "input[name='password']"), pw_cfg["password"])
                    page.click(pw_cfg.get("login_submit_selector", "button[type='submit']"))
                    page.wait_for_load_state("networkidle")
                page.goto(url)
                for selector, tpl in (pw_cfg.get("field_selectors") or {}).items():
                    page.fill(selector, safe_format(str(tpl), values))
                image = self.main_image(job)
                if image and pw_cfg.get("image_input_selector"):
                    page.set_input_files(pw_cfg["image_input_selector"], image)
                page.click(pw_cfg.get("submit_selector", "button[type='submit']"))
                if pw_cfg.get("success_selector"):
                    page.wait_for_selector(pw_cfg["success_selector"])
                else:
                    page.wait_for_load_state("networkidle")
                if artifacts_dir:
                    page.screenshot(path=str(Path(artifacts_dir) / "website_upload.png"), full_page=True)
            finally:
                browser.close()
        log.info("Website browser upload finished for %s", job.name)
        return "uploaded via browser"


def _default_playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise PublishError("Playwright is not installed. Run: pip install playwright && "
                           "python -m playwright install chromium") from exc
    return sync_playwright()


# ================================================================= Facebook
class FacebookPublisher:
    GRAPH = "https://graph.facebook.com"
    GRAPH_VIDEO = "https://graph-video.facebook.com"

    def __init__(self, cfg: dict, http: Any = None, playwright_factory: Callable | None = None):
        self.cfg = cfg
        self.http = http
        self.playwright_factory = playwright_factory

    def _requests(self):
        if self.http is None:
            import requests
            self.http = requests.Session()
        return self.http

    def publish(self, job: JobResult, *, attempts: int = 3, backoff: float = 2.0,
                stop_event: threading.Event | None = None) -> str:
        mode = self.cfg.get("mode", "graph_api")
        errors: list[str] = []
        if mode in ("graph_api", "graph_then_playwright"):
            try:
                return retry(lambda: self._publish_graph(job), attempts=attempts, backoff=backoff,
                             exceptions=(TransientPublishError, OSError), no_retry=(PublishError,),
                             label="Facebook Graph API post", stop_event=stop_event)
            except Exception as exc:
                errors.append(f"Graph API: {exc}")
                if mode == "graph_api":
                    raise
                log.warning("Graph API post failed (%s); trying browser automation.", exc)
        if mode in ("playwright", "graph_then_playwright"):
            try:
                return self._publish_playwright(job)
            except Exception as exc:
                errors.append(f"Browser: {exc}")
        raise PublishError("; ".join(errors) or f"unknown Facebook mode '{mode}'")

    def photos_for(self, job: JobResult) -> list[str]:
        photos = [p for p in [job.ad_image] if p and Path(p).exists()]
        if self.cfg.get("include_spec_card", False) and job.spec_card and Path(job.spec_card).exists():
            photos.append(job.spec_card)
        return photos

    def caption_for(self, job: JobResult) -> str:
        assert job.product is not None
        return job.product.facebook_short_caption

    # ------------------------------------------------------- Graph API
    def _publish_graph(self, job: JobResult) -> str:
        page_id = self.cfg.get("page_id", "")
        token = self.cfg.get("page_access_token", "")
        if not page_id or not token:
            raise PublishError("Facebook Page ID and Page Access Token are not set.")
        version = self.cfg.get("api_version", "v21.0")
        published = "false" if self.cfg.get("publish_as_draft") else "true"
        http = self._requests()
        caption = self.caption_for(job)
        use_video = bool(self.cfg.get("prefer_video", True)) and job.video and Path(job.video).exists()
        if use_video:
            with open(job.video, "rb") as fh:
                resp = http.post(f"{self.GRAPH_VIDEO}/{version}/{page_id}/videos", timeout=300,
                                 data={"description": caption, "published": published, "access_token": token},
                                 files={"source": (Path(job.video).name, fh, "video/mp4")})
            kind = "video"
        elif self.photos_for(job):
            photos = self.photos_for(job)
            if len(photos) == 1:
                with open(photos[0], "rb") as fh:
                    resp = http.post(f"{self.GRAPH}/{version}/{page_id}/photos", timeout=120,
                                     data={"caption": caption, "published": published, "access_token": token},
                                     files={"source": (Path(photos[0]).name, fh, _mime(photos[0]))})
                kind = "photo"
            else:
                # multi-photo post: upload each photo unpublished, then one feed post that attaches them
                media_ids = []
                for path in photos:
                    with open(path, "rb") as fh:
                        r = http.post(f"{self.GRAPH}/{version}/{page_id}/photos", timeout=120,
                                      data={"published": "false", "access_token": token},
                                      files={"source": (Path(path).name, fh, _mime(path))})
                    media_ids.append(str(_check_graph(r).get("id", "")))
                data = {"message": caption, "published": published, "access_token": token}
                for i, mid in enumerate(media_ids):
                    data[f"attached_media[{i}]"] = json.dumps({"media_fbid": mid})
                resp = http.post(f"{self.GRAPH}/{version}/{page_id}/feed", timeout=60, data=data)
                kind = f"{len(media_ids)}-photo post"
        else:
            resp = http.post(f"{self.GRAPH}/{version}/{page_id}/feed", timeout=60,
                             data={"message": caption, "published": published, "access_token": token})
            kind = "text post"
        body = _check_graph(resp)
        post_id = str(body.get("post_id") or body.get("id") or "") if isinstance(body, dict) else ""
        log.info("Facebook %s posted for %s (id %s)", kind, job.name, post_id)
        return f"posted {kind} {post_id}".strip()

    # ------------------------------------------------------ Playwright
    def profile_dir(self) -> Path:
        pw_cfg = self.cfg.get("playwright", {})
        return resolve_path(pw_cfg.get("profile_dir", "config/fb_browser_profile")) or Path("fb_profile")

    def open_login_window(self) -> None:
        """Open a visible browser with the saved profile so the user can log in to Facebook themselves.

        The password is typed by the user in the browser and is never stored by this app;
        only the browser profile (cookies) is kept in ``profile_dir``.
        """
        factory = self.playwright_factory or _default_playwright
        with factory() as pw:
            ctx = pw.chromium.launch_persistent_context(str(self.profile_dir()), headless=False)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto("https://www.facebook.com/")
            try:
                page.wait_for_event("close", timeout=0)
            except Exception:
                pass
            ctx.close()

    def _publish_playwright(self, job: JobResult) -> str:
        pw_cfg = self.cfg.get("playwright", {})
        page_url = pw_cfg.get("page_url", "")
        if not page_url:
            raise PublishError("Facebook Page URL is not set for browser automation.")
        if not self.profile_dir().exists():
            raise PublishError("Log in to Facebook once with 'Open Facebook login window' first.")
        factory = self.playwright_factory or _default_playwright
        timeout_ms = int(float(pw_cfg.get("timeout_seconds", 90)) * 1000)
        media: Any = job.video if (self.cfg.get("prefer_video", True) and job.video and Path(job.video).exists()) \
            else self.photos_for(job)
        with factory() as pw:
            ctx = pw.chromium.launch_persistent_context(str(self.profile_dir()),
                                                        headless=bool(pw_cfg.get("headless", False)))
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.set_default_timeout(timeout_ms)
                page.goto(page_url)
                page.wait_for_load_state("domcontentloaded")
                if page.locator("input[name='email']").count() > 0:
                    raise PublishError("Facebook session expired. Use 'Open Facebook login window' to log in again.")
                page.locator(pw_cfg["create_post_selector"]).first.click()
                box = page.locator(pw_cfg["text_box_selector"]).first
                box.click()
                page.keyboard.insert_text(self.caption_for(job))
                if media and pw_cfg.get("file_input_selector"):
                    page.locator(pw_cfg["file_input_selector"]).first.set_input_files(media)
                    page.wait_for_timeout(4000)
                page.locator(pw_cfg["post_button_selector"]).first.click()
                page.wait_for_timeout(6000)
            finally:
                ctx.close()
        log.info("Facebook browser post finished for %s", job.name)
        return "posted via browser"


def _mime(path: str) -> str:
    ext = Path(path).suffix.lower()
    return {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".mp4": "video/mp4"}.get(ext, "image/png")


def _check_graph(resp) -> Any:
    try:
        body = resp.json()
    except Exception:
        body = {}
    if getattr(resp, "status_code", 0) == 200 and not (isinstance(body, dict) and "error" in body):
        return body
    err = body.get("error", {}) if isinstance(body, dict) else {}
    code = err.get("code")
    msg = err.get("message") or getattr(resp, "text", "")[:300]
    if code in (1, 2, 4, 17, 32, 341, 368) or getattr(resp, "status_code", 0) >= 500 or err.get("is_transient"):
        raise TransientPublishError(f"Facebook: {msg}")
    if code == 190:
        raise PublishError(f"Facebook token is invalid or expired: {msg}")
    raise PublishError(f"Facebook: {msg}")
