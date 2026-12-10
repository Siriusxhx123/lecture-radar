"""Validate mail images and decode real QR codes locally."""

import base64
import binascii
import hashlib
import io
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests
from PIL import Image, ImageOps, UnidentifiedImageError

local_packages = Path(__file__).resolve().parent / "runtime" / "python_deps"
if local_packages.is_dir():
    sys.path.append(str(local_packages))


MAX_MAIL_IMAGES = 6
IMAGE_SIZE_LIMIT = 4 * 1024 * 1024
IMAGE_FORMATS = {"JPEG", "PNG", "GIF", "WEBP"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
PUBLIC_IMAGE_HOSTS = {"mmbiz.qpic.cn", "mmbiz.qlogo.cn"}


def read_mail_media(message, documents):
    candidates, urls = [], []
    for part in message.walk():
        name = part.get_filename() or ""
        if part.get_content_maintype() == "image" or Path(name).suffix.casefold() in IMAGE_EXTENSIONS or (
                part.get_content_type() == "application/octet-stream" and part.get("Content-ID")):
            candidates.append((part.get_payload(decode=True), name))
    for html in documents:
        for node in html.find_all(["img", "source"]):
            raw_urls = [node.get(attr, "") for attr in ("data-src", "data-original", "data-lazy-src", "src")]
            for attribute in ("srcset", "data-srcset"):
                raw_urls.extend(value.split()[0] for value in node.get(attribute, "").split(",") if value.strip())
            for src in raw_urls:
                if not isinstance(src, str):
                    continue
                src = src.strip()
                if re.match(r"data:image/[^;]+;base64,", src, flags=re.I):
                    encoded = re.sub(r"\s+", "", unquote(src.split(",", 1)[1]))
                    if len(encoded) <= (IMAGE_SIZE_LIMIT * 4 // 3 + 4):
                        try:
                            candidates.append((base64.b64decode(encoded, validate=True), ""))
                        except (ValueError, binascii.Error):
                            continue
                elif src.startswith(("https://", "//")) and len(src) <= 3000:
                    try:
                        parts = urlsplit("https:" + src if src.startswith("//") else src)
                        if parts.hostname and not parts.username and not parts.password:
                            urls.append(parts._replace(fragment="").geturl())
                    except ValueError:
                        continue
    return {"images": validated_images(candidates), "image_urls": list(dict.fromkeys(urls))[:10]}


def validated_images(candidates):
    images = {}
    for raw, name in candidates:
        if not raw or len(raw) > IMAGE_SIZE_LIMIT:
            continue
        digest = hashlib.sha256(raw).hexdigest()[:24]
        if digest in images:
            continue
        try:
            with Image.open(io.BytesIO(raw)) as source:
                if source.format not in IMAGE_FORMATS or min(source.size) < 32 or source.width * source.height > 25_000_000:
                    continue
                image = ImageOps.exif_transpose(source).convert("RGB")
                image.thumbnail((2200, 3000))
                if min(image.size) < 64:
                    continue
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=92)
                images[digest] = {
                    "id": digest, "name": name[:120], "kind": "jpg",
                    "width": image.width, "height": image.height, "data": output.getvalue(),
                }
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
            continue
    return sorted(images.values(), key=lambda image: image["width"] * image["height"],
                  reverse=True)[:MAX_MAIL_IMAGES]


def download_public_images(urls):
    allowed = (url for url in urls if urlsplit(url).netloc in PUBLIC_IMAGE_HOSTS and urlsplit(url).scheme == "https")
    candidates = []
    for _, url in zip(range(3), allowed):
        try:
            with requests.get(url, timeout=(3, 5), allow_redirects=False, stream=True) as response:
                if response.status_code != 200 or not response.headers.get("Content-Type", "").lower().startswith("image/"):
                    continue
                data = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    data.extend(chunk)
                    if len(data) > IMAGE_SIZE_LIMIT:
                        break
                if len(data) <= IMAGE_SIZE_LIMIT:
                    candidates.append((bytes(data), "公开链接图片"))
        except requests.RequestException:
            continue
    return validated_images(candidates)


def model_image_block(path, *, size=(1100, 1150), quality=82):
    try:
        with Image.open(path) as source:
            if source.width * source.height > 25_000_000:
                raise ValueError("Image dimensions are too large")
            image = ImageOps.exif_transpose(source)
            image.thumbnail(size)
            output = io.BytesIO()
            image.convert("RGB").save(output, format="JPEG", quality=quality)
    except Image.DecompressionBombError as error:
        raise ValueError("Image dimensions are too large") from error
    data = base64.b64encode(output.getvalue()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}}


def poster_image_block(url):
    """Read a poster already validated against the source website."""
    with requests.get(url, timeout=(4, 8), allow_redirects=False, stream=True) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("Unexpected poster response")
        data = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            data.extend(chunk)
            if len(data) > 8 * 1024 * 1024:
                raise ValueError("Poster size exceeds 8 MB")
    return model_image_block(io.BytesIO(data), size=(1600, 2000), quality=90)
