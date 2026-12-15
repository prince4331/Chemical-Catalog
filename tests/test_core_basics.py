import json

import pytest

from core.config import Settings, deep_merge
from core.input_loader import parse_csv, parse_txt
from core.llm_client import LLMClient, LLMConfig, LLMConfigError, cas_is_valid, extract_json
from core.models import ProductData, ProductInput, normalize_category
from core.utils import retry, safe_format, slugify
from tests.conftest import SAMPLE_JSON, FakeOpenAI


def test_deep_merge_and_env_override(settings, monkeypatch):
    assert deep_merge({"a": {"b": 1, "c": 2}}, {"a": {"b": 3}}) == {"a": {"b": 3, "c": 2}}
    monkeypatch.setenv("B2B_FB_PAGE_TOKEN", "env-token")
    assert settings.get("facebook", "page_access_token") == "env-token"
    assert settings.data["facebook"]["page_access_token"] == ""  # env value never written to file
    reloaded = Settings(path=settings.path)
    assert reloaded.get("ai", "model") == "test-model"


def test_shipped_settings_have_no_secrets():
    from core.config import DEFAULT_SETTINGS_PATH, SETTINGS_PATH
    for path in (SETTINGS_PATH, DEFAULT_SETTINGS_PATH):
        if not path.exists():  # settings.json is created by the app on first save
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["ai"]["api_key"] == ""
        assert data["facebook"]["page_access_token"] == ""
        assert data["website"]["rest"]["token"] == ""
        assert data["website"]["playwright"]["password"] == ""
        assert data["brand"]["phone"] == "" and data["brand"]["whatsapp"] == ""


@pytest.mark.parametrize("cas,ok", [("7647-14-5", True), ("144-55-8", True), ("5949-29-1", True),
                                    ("7732-18-5", True), ("144-55-9", False), ("abc", False), ("N/A", False)])
def test_cas_check_digit(cas, ok):
    assert cas_is_valid(cas) is ok


def test_extract_json_variants():
    assert extract_json('```json\n{"a": 1}\n```')["a"] == 1
    assert extract_json('Sure! Here it is: {"a": {"b": "x}"}} hope it helps')["a"]["b"] == "x}"
    with pytest.raises(Exception):
        extract_json("no json here")


def test_product_normalisation():
    data = dict(SAMPLE_JSON, category="cosmetics grade", cas_number="", grades_available="BP, USP; Food",
                chemical_formula=None)
    p = ProductData.from_dict(data)
    assert p.category == "Cosmetic"
    assert p.cas_number == "N/A" and p.chemical_formula == "N/A"
    assert p.grades_available == ["BP", "USP", "Food"]
    assert normalize_category("Industrial chemicals") == "Industrial Chemical"
    with pytest.raises(ValueError):
        ProductData.from_dict(dict(SAMPLE_JSON, facebook_short_caption=""))


def _client(replies):
    cfg = LLMConfig(provider="groq", base_url="https://example.invalid/v1", api_key="k", model="m")
    fake = FakeOpenAI(replies)
    return LLMClient(cfg, client=fake), fake


def test_generate_product_uses_json_mode_and_retries_bad_output():
    client, fake = _client(["not json at all", "```json\n" + json.dumps(SAMPLE_JSON) + "\n```"])
    p = client.generate_product(ProductInput("citric acid", notes="25kg bag"), {"company_name": "SM Corporation"},
                                attempts=3, backoff=0.01)
    assert p.product_name == "Citric Acid Monohydrate"
    assert len(fake.calls) == 2
    assert fake.calls[0]["response_format"] == {"type": "json_object"}
    sys_prompt = fake.calls[0]["messages"][0]["content"]
    assert "SM Corporation" in sys_prompt and "facebook_short_caption" in sys_prompt
    assert "25kg bag" in fake.calls[0]["messages"][1]["content"]


def test_invalid_cas_is_dropped():
    client, _ = _client([json.dumps(dict(SAMPLE_JSON, cas_number="5949-29-9"))])
    assert client.generate_product(ProductInput("x"), {}, backoff=0.01).cas_number == "N/A"


def test_json_mode_fallback():
    client, fake = _client([Exception("response_format json_object is not supported by this model"),
                            json.dumps(SAMPLE_JSON)])
    client.generate_product(ProductInput("x"), {}, backoff=0.01)
    assert "response_format" not in fake.calls[-1]


def test_missing_model_is_not_retried():
    cfg = LLMConfig(provider="custom", base_url="https://x.invalid/v1", api_key="k", model="")
    fake = FakeOpenAI()
    with pytest.raises(LLMConfigError):
        LLMClient(cfg, client=fake).generate_product(ProductInput("x"), {}, attempts=3, backoff=0.01)
    assert fake.calls == []


def test_missing_key_message():
    with pytest.raises(LLMConfigError):
        LLMClient(LLMConfig(provider="groq", base_url="https://api.groq.com/openai/v1", api_key="", model="m")).client


def test_list_models_strips_prefix():
    client, _ = _client([json.dumps(SAMPLE_JSON)])
    assert client.list_models() == ["gemini-2.0-flash", "llama-3.3-70b"]


def test_ollama_needs_no_key():
    cfg = LLMConfig.from_settings({"provider": "ollama"})
    assert cfg.base_url == "http://localhost:11434/v1"
    assert LLMClient(cfg)._effective_key() == "ollama"


def test_input_parsing():
    txt = "# list\nCitric Acid | food grade\n\nGlycerin\ncitric acid\n"
    items = parse_txt(txt)
    assert [i.name for i in items] == ["Citric Acid", "Glycerin"]
    assert items[0].notes == "food grade"
    csv_text = "Product Name;Notes;Price;MOQ;image;Brand\nSorbitol 70%;liquid;150/kg;1 drum;img/s.png;Roquette\n"
    rows = parse_csv(csv_text)
    assert rows[0].name == "Sorbitol 70%" and rows[0].price == "150/kg" and rows[0].moq == "1 drum"
    assert rows[0].extra == {"image": "img/s.png", "Brand": "Roquette"}


def test_utils():
    assert slugify("Sodium Bicarbonate (Baking Soda)") == "sodium-bicarbonate-baking-soda"
    assert safe_format("{a} {missing} {b}", {"a": 1, "b": ["x", "y"]}) == "1 {missing} x, y"
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise IOError("boom")
        return "ok"

    assert retry(flaky, attempts=3, backoff=0.001) == "ok"
