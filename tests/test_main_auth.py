import pytest

from fastapi import HTTPException

from app.main import _auth_header, require_api_key, require_admin_key
from app.core import config


def test__auth_header_strips_and_none():
    assert _auth_header(None) is None
    assert _auth_header("  key ") == "key"


def test_require_api_key_raises_and_accepts(monkeypatch):
    # configure an API key
    monkeypatch.setattr(config.settings, "api_key", "secret")

    # missing header should raise
    with pytest.raises(HTTPException) as exc:
        require_api_key(x_api_key=None)
    assert exc.value.status_code == 401

    # wrong header should raise
    with pytest.raises(HTTPException):
        require_api_key(x_api_key="wrong")

    # correct header (with surrounding spaces) should pass
    assert require_api_key(x_api_key="  secret  ") is None


def test_require_admin_key_priority_and_fallback(monkeypatch):
    # Case 1: admin key set -> requires X-Admin-Api-Key
    monkeypatch.setattr(config.settings, "admin_api_key", "adminsecret")
    monkeypatch.setattr(config.settings, "api_key", None)

    with pytest.raises(HTTPException) as exc:
        require_admin_key(x_admin_api_key=None, x_api_key=None)
    assert exc.value.status_code == 401

    assert require_admin_key(
        x_admin_api_key="adminsecret", x_api_key=None) is None

    # Case 2: no admin key, but api key set -> accept X-API-Key
    monkeypatch.setattr(config.settings, "admin_api_key", None)
    monkeypatch.setattr(config.settings, "api_key", "apisecret")

    with pytest.raises(HTTPException):
        require_admin_key(x_admin_api_key=None, x_api_key=None)

    assert require_admin_key(x_admin_api_key=None,
                             x_api_key="apisecret") is None

    # Case 3: neither set -> no-op
    monkeypatch.setattr(config.settings, "admin_api_key", None)
    monkeypatch.setattr(config.settings, "api_key", None)

    assert require_admin_key(x_admin_api_key=None, x_api_key=None) is None
