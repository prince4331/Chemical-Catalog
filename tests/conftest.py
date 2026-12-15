"""Shared fixtures. Nothing here talks to a real AI provider, website or Facebook."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.config import Settings  # noqa: E402

SAMPLE_JSON = {
    "product_name": "Citric Acid Monohydrate",
    "category": "Food Grade",
    "chemical_formula": "C6H8O7·H2O",
    "cas_number": "5949-29-1",
    "grades_available": ["Food Grade", "BP"],
    "common_origins": ["China"],
    "standard_packaging": ["25kg Bag"],
    "key_applications": ["Beverages", "Confectionery", "Cleaning products"],
    "website_full_description": "Overview\nCitric acid monohydrate supplied in bulk from Mitford, Dhaka.",
    "facebook_short_caption": "সাইট্রিক এসিড পাইকারি ✅ 25kg Bag #MitfordDhaka",
}


class FakeOpenAI:
    """Minimal stand-in for openai.OpenAI: returns queued replies and records calls."""

    def __init__(self, replies=None, models=("models/gemini-2.0-flash", "llama-3.3-70b")):
        self.replies = list(replies or [json.dumps(SAMPLE_JSON)])
        self.calls = []
        self._models = models
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.models = SimpleNamespace(list=lambda: SimpleNamespace(data=[SimpleNamespace(id=m) for m in self._models]))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))])


class FakeResponse:
    def __init__(self, status=200, body=None, content=b"", headers=None, text=""):
        self.status_code = status
        self._body = body
        self.content = content
        self.headers = headers or {}
        self.text = text or (json.dumps(body) if body is not None else "")

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeHTTP:
    """Records requests; returns queued FakeResponses."""

    def __init__(self, responses=None):
        self.responses = list(responses or [FakeResponse(200, {"id": 42})])
        self.calls = []

    def _next(self):
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return self._next()

    def post(self, url, **kw):
        files = kw.get("files") or {}
        # read file handles now, before they are closed
        kw["files_read"] = {k: (v[0], v[1].read()) for k, v in files.items()} if files else {}
        self.calls.append(("POST", url, kw))
        return self._next()


@pytest.fixture
def settings(tmp_path) -> Settings:
    cfg = tmp_path / "settings.json"
    s = Settings(path=cfg)
    s.set("app", "output_dir", str(tmp_path / "out"))
    s.set("app", "retry_backoff_seconds", 0.01)
    s.set("brand", "phone", "+880 1000-000000")
    s.set("brand", "whatsapp", "+880 1000-000000")
    s.set("ai", "api_key", "test-key")
    s.set("ai", "model", "test-model")
    s.set("chem_data", "enabled", False)  # tests that need PubChem pass a fake lookup
    s.save()
    return s


@pytest.fixture
def product_photo(tmp_path) -> Path:
    im = Image.new("RGB", (800, 800), "white")
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((220, 120, 580, 720), 40, fill=(200, 60, 40))
    d.rectangle((260, 330, 540, 500), fill="white")
    p = tmp_path / "photo.png"
    im.save(p)
    return p


@pytest.fixture
def png_bytes(product_photo) -> bytes:
    return product_photo.read_bytes()


def has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg")) and bool(shutil.which("ffprobe"))


def fake_tts(text, voice, rate, out: Path) -> Path:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=500:d=5",
                    "-c:a", "libmp3lame", str(out)], check=True)
    return out


PUBCHEM_CITRIC = {
    "cids": {"IdentifierList": {"CID": [22230]}},
    "props": {"PropertyTable": {"Properties": [{
        "CID": 22230, "Title": "Citric acid monohydrate",
        "IUPACName": "2-hydroxypropane-1,2,3-tricarboxylic acid;hydrate",
        "MolecularFormula": "C6H10O8", "MolecularWeight": "210.14",
        "SMILES": "C(C(=O)O)C(CC(=O)O)(C(=O)O)O.O"}]}},
    "synonyms": {"InformationList": {"Information": [{"CID": 22230, "Synonym": [
        "Citric acid monohydrate", "5949-29-1", "Citric acid hydrate", "CHEBI:31404", "E330",
        "HMDB0000094", "UNII-2968PHW8QP", "201-069-1"]}]}},
}


def fake_pubchem(data=None, calls=None):
    """http_get(url, timeout) stand-in for PubChem's REST API."""
    data = data or PUBCHEM_CITRIC

    def get(url, timeout=None):
        if calls is not None:
            calls.append(url)
        if "/cids/" in url:
            return FakeResponse(200, data["cids"]) if data.get("cids") else FakeResponse(404, {})
        if "/property/" in url:
            return FakeResponse(200, data["props"])
        if "/synonyms/" in url:
            return FakeResponse(200, data["synonyms"])
        return FakeResponse(404, {})
    return get
