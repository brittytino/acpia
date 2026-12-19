import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.config import Settings, get_settings
from app.core import ratelimit
from app.core.pdf_safe import pdf_safe
from app.lang.detect import Language, detect
from app.lang.normalize import normalize, normalize_token


# ---- rate limiter -------------------------------------------------------------------------------

def test_limiter_allows_the_quota_then_returns_429():
    limiter = ratelimit._FixedWindowLimiter()
    for _ in range(3):
        limiter.check("route:1.2.3.4", 3, 60)
    with pytest.raises(HTTPException) as error:
        limiter.check("route:1.2.3.4", 3, 60)
    assert error.value.status_code == 429


def test_limiter_counts_each_client_and_route_separately():
    limiter = ratelimit._FixedWindowLimiter()
    limiter.check("a", 1, 60)
    limiter.check("b", 1, 60)  # different key: unaffected
    with pytest.raises(HTTPException):
        limiter.check("a", 1, 60)


def test_limiter_forgets_hits_after_the_window(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: now[0])
    limiter = ratelimit._FixedWindowLimiter()
    limiter.check("a", 1, 10)
    now[0] += 11
    limiter.check("a", 1, 10)  # old hit expired


def test_rate_limit_dependency_keys_on_path_and_client_ip(monkeypatch):
    fresh = ratelimit._FixedWindowLimiter()
    monkeypatch.setattr(ratelimit, "_limiter", fresh)
    check = ratelimit.rate_limit(1, 60)
    request = SimpleNamespace(url=SimpleNamespace(path="/pair"), client=SimpleNamespace(host="9.9.9.9"))
    asyncio.run(check(request))
    with pytest.raises(HTTPException):
        asyncio.run(check(request))
    other_client = SimpleNamespace(url=SimpleNamespace(path="/pair"), client=SimpleNamespace(host="8.8.8.8"))
    asyncio.run(check(other_client))


# ---- pdf_safe -----------------------------------------------------------------------------------

def test_pdf_safe_handles_none_numbers_and_latin1_text():
    assert pdf_safe(None) == ""
    assert pdf_safe(42) == "42"
    assert pdf_safe("café") == "café"


def test_pdf_safe_degrades_tamil_instead_of_crashing_pdf_generation():
    result = pdf_safe("வணக்கம் case")
    assert result.endswith("case")
    result.encode("latin-1")  # must be encodable by the PDF core fonts


# ---- production configuration guard -------------------------------------------------------------

PRODUCTION_OK = {
    "ENVIRONMENT": "production",
    "SECRET_KEY": "a-real-secret-that-is-not-the-default-value",
    "DB_APP_PASSWORD": "a-real-db-password",
    "DATABASE_URL": "postgresql+asyncpg://acpia:s3cr3t@db.example.com/acpia",
    "CORS_ORIGINS": '["https://app.example.gov.in"]',
    "SEAL_URL": "https://seal.example.gov.in",
    "CONSOLE_URL": "https://console.example.gov.in",
    "OPENROUTER_API_KEY": "key",
    "GEMINI_API_KEY": "key",
    "CLOUDINARY_URL": "cloudinary://x:y@z",
}


def _production(monkeypatch, **overrides):
    for name, value in {**PRODUCTION_OK, **overrides}.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    try:
        return get_settings()
    finally:
        get_settings.cache_clear()


def test_production_starts_with_a_complete_real_configuration(monkeypatch):
    assert _production(monkeypatch).ENVIRONMENT == "production"


@pytest.mark.parametrize(
    "override, expected",
    [
        ({"SECRET_KEY": "insecure-dev-only-secret-set-a-real-one-in-.env"}, "SECRET_KEY"),
        ({"DB_APP_PASSWORD": "veritas_app_dev_pw"}, "DB_APP_PASSWORD"),
        ({"DATABASE_URL": "postgresql+asyncpg://acpia:password@db/acpia"}, "DATABASE_URL"),
        ({"CORS_ORIGINS": '["http://localhost:3000"]'}, "CORS_ORIGINS"),
        ({"SEAL_URL": "http://localhost:48803"}, "SEAL_URL"),
        ({"OPENROUTER_API_KEY": ""}, "OPENROUTER_API_KEY"),
        ({"SMTP_ENABLED": "true"}, "SMTP_USER/SMTP_PASSWORD"),
    ],
)
def test_production_refuses_to_start_with_insecure_or_missing_values(monkeypatch, override, expected):
    with pytest.raises(RuntimeError) as error:
        _production(monkeypatch, **override)
    assert expected in str(error.value)


def test_development_is_allowed_to_use_defaults():
    assert Settings(ENVIRONMENT="development").ENVIRONMENT == "development"


# ---- language detection and normalisation -------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("வணக்கம் நண்பா எப்படி இருக்கிறீர்கள்", Language.TAMIL),
        ("the report is not ready and we have to wait for them", Language.ENGLISH),
        ("machan romba kastam da naan illa", Language.TANGLISH),
        ("enna machan the meeting is at five and i can not come", Language.MIXED),
        ("", Language.UNKNOWN),
        ("zzzz qqqq xxxx", Language.UNKNOWN),
    ],
)
def test_detects_tamil_tanglish_english_and_mixed(text, expected):
    assert detect(text).language is expected


def test_tamil_share_adds_script_and_romanised_tamil():
    profile = detect("machan romba kastam da")
    assert profile.tamil_share == pytest.approx(profile.tamil_script_ratio + profile.tanglish_ratio)
    assert profile.token_count == 4


def test_spelling_variants_of_the_same_word_normalise_together():
    assert normalize_token("dhan") == normalize_token("than")
    assert normalize_token("thaan") == normalize_token("than")
    assert normalize_token("irukaaaa") == normalize_token("iruka")
    assert normalize_token("tamizh") == "tamil"
    # Elongated spellings collapse to one form (the "nee" -> "ne" result comes from the double-vowel rule).
    assert normalize("Machan  nee  VAA") == normalize("machan ne va")


def test_known_quirk_ee_and_oo_substitutions_are_unreachable():
    """normalize.py documents 'nee -> ni' and the oo -> u rule, but the double-vowel collapse runs first, so
    'ee' never reaches those substitutions. Pinned here so a future fix is a conscious change."""
    assert normalize_token("nee") == "ne"
    assert normalize_token("poo") == "po"
