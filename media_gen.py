"""
media_gen.py - image & video generation behind small async functions.

Everything is plain async HTTP via httpx (already installed with
python-telegram-bot), so Termux stays light: no Pillow, no heavy SDKs.
The rest of the bot only calls `generate_image()` / `generate_video()` and
catches `MediaError`, so you can swap providers here without touching bot.py.
"""
import asyncio
import base64
import logging
import random
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)


class MediaError(Exception):
    """Generation failed (the quota slot will be refunded)."""


class MediaNotConfigured(MediaError):
    """No provider is set up for this media type."""


def _client(cfg) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(cfg.MEDIA_TIMEOUT, connect=10.0), follow_redirects=True
    )


async def _with_retry(fn, attempts: int = 3):
    """Retry transient network failures with backoff + jitter."""
    for i in range(1, attempts + 1):
        try:
            return await fn()
        except (httpx.TransportError, _Transient) as e:
            if i == attempts:
                raise MediaError(f"network/provider error after {attempts} tries: {e!r}") from e
            await asyncio.sleep(min(2 ** (i - 1), 10) + random.random())


class _Transient(Exception):
    pass


# =============================================================== IMAGES
async def generate_image(cfg, prompt: str) -> bytes:
    """Return image bytes (PNG/JPEG) for the prompt."""
    provider = cfg.IMAGE_PROVIDER
    if provider == "pollinations":
        return await _image_pollinations(cfg, prompt)
    if provider == "openai":
        return await _image_openai_compatible(cfg, prompt)
    raise MediaNotConfigured("IMAGE_PROVIDER is 'none' or unknown")


async def _image_pollinations(cfg, prompt: str) -> bytes:
    """Keyless demo provider so the bot works out of the box. Swap for production."""
    url = f"https://image.pollinations.ai/prompt/{quote(prompt)}"
    params = {"width": 1024, "height": 1024, "nologo": "true"}

    async def attempt() -> bytes:
        async with _client(cfg) as c:
            r = await c.get(url, params=params)
        if r.status_code in (429, 500, 502, 503, 504):
            raise _Transient(f"HTTP {r.status_code}")
        if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/"):
            raise MediaError(f"image provider returned HTTP {r.status_code}")
        return r.content

    return await _with_retry(attempt)


async def _image_openai_compatible(cfg, prompt: str) -> bytes:
    """POST {IMAGE_BASE_URL}/images/generations (OpenAI and compatible APIs)."""
    if not cfg.IMAGE_API_KEY:
        raise MediaNotConfigured("IMAGE_API_KEY is empty")

    async def attempt() -> bytes:
        async with _client(cfg) as c:
            r = await c.post(
                f"{cfg.IMAGE_BASE_URL}/images/generations",
                headers={"Authorization": f"Bearer {cfg.IMAGE_API_KEY}"},
                json={"model": cfg.IMAGE_MODEL, "prompt": prompt, "n": 1, "size": "1024x1024"},
            )
            if r.status_code in (429, 500, 502, 503, 504):
                raise _Transient(f"HTTP {r.status_code}")
            if r.status_code >= 400:
                raise MediaError(f"image API HTTP {r.status_code}: {r.text[:200]}")
            try:
                item = r.json()["data"][0]
            except (KeyError, IndexError, ValueError) as e:
                raise MediaError(f"unexpected image API response: {e}") from e
            if item.get("b64_json"):
                return base64.b64decode(item["b64_json"])
            if item.get("url"):
                img = await c.get(item["url"])
                img.raise_for_status()
                return img.content
            raise MediaError("image API returned neither b64_json nor url")

    return await _with_retry(attempt)


# =============================================================== VIDEO
async def generate_video(cfg, prompt: str) -> bytes:
    """Return MP4 bytes. Disabled until you configure a provider (Premium-only feature)."""
    if cfg.VIDEO_PROVIDER == "custom":
        return await _video_custom_job_api(cfg, prompt)
    raise MediaNotConfigured("VIDEO_PROVIDER is 'none'")


async def _video_custom_job_api(cfg, prompt: str) -> bytes:
    """
    TEMPLATE for a typical async video API (submit job -> poll -> download).
    Adapt the URLs / JSON field names to your provider's docs:

      POST {VIDEO_BASE_URL}/generations   {"model","prompt"}  -> {"id": "..."}
      GET  {VIDEO_BASE_URL}/generations/{id}
           -> {"status": "queued|running|succeeded|failed", "video_url": "..."}
    """
    if not (cfg.VIDEO_BASE_URL and cfg.VIDEO_API_KEY):
        raise MediaNotConfigured("VIDEO_BASE_URL / VIDEO_API_KEY missing")
    headers = {"Authorization": f"Bearer {cfg.VIDEO_API_KEY}"}

    async with _client(cfg) as c:
        async def submit():
            r = await c.post(
                f"{cfg.VIDEO_BASE_URL}/generations",
                headers=headers,
                json={"model": cfg.VIDEO_MODEL, "prompt": prompt},
            )
            if r.status_code in (429, 500, 502, 503, 504):
                raise _Transient(f"HTTP {r.status_code}")
            if r.status_code >= 400:
                raise MediaError(f"video API HTTP {r.status_code}: {r.text[:200]}")
            return r.json()["id"]

        job_id = await _with_retry(submit)

        for _ in range(60):  # poll up to ~5 minutes
            await asyncio.sleep(5)
            try:
                r = await c.get(f"{cfg.VIDEO_BASE_URL}/generations/{job_id}", headers=headers)
                data = r.json()
            except (httpx.TransportError, ValueError):
                continue  # transient network drop: keep polling
            status = data.get("status")
            if status == "succeeded":
                video = await c.get(data["video_url"])
                video.raise_for_status()
                return video.content
            if status == "failed":
                raise MediaError("video provider reported failure")
    raise MediaError("video generation timed out")
