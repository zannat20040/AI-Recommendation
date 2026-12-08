import pytest

from app.core.config import ProductionConfigError, Settings, validate_production_config


def _prod_settings(**overrides: object) -> Settings:
    defaults = dict(
        environment="production",
        crm_shared_secret="real-secret",
        pinecone_api_key="real-pinecone-key",
        resend_api_key="real-resend-key",
        # given here so the test does not depend on a local .env
        crm_api_email="test@example.com",
        crm_api_password="fake-password",
        # Explicitly blank, not left to Settings()'s own default -- backend/
        # .env has REAL EmailJS values in this dev environment (2026-08-06
        # setup), which pydantic-settings' env_file loading would otherwise
        # leak into every test below that doesn't override these itself,
        # silently making "neither provider configured" untestable.
        emailjs_service_id="",
        emailjs_template_id="",
        emailjs_public_key="",
        emailjs_private_key="",
        llm_provider="gemini",
        gemini_api_key="real-gemini-key",
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_passes_with_every_critical_key_set_gemini_provider() -> None:
    validate_production_config(_prod_settings())


def test_raises_when_crm_shared_secret_is_blank() -> None:
    with pytest.raises(ProductionConfigError, match="CRM_SHARED_SECRET"):
        validate_production_config(_prod_settings(crm_shared_secret=""))


def test_raises_when_pinecone_api_key_is_blank() -> None:
    with pytest.raises(ProductionConfigError, match="PINECONE_API_KEY"):
        validate_production_config(_prod_settings(pinecone_api_key=""))


def test_raises_when_resend_api_key_is_blank() -> None:
    with pytest.raises(ProductionConfigError, match="RESEND_API_KEY"):
        validate_production_config(_prod_settings(resend_api_key=""))


def test_passes_with_resend_blank_when_emailjs_is_fully_configured() -> None:
    # EmailJS is the real, working provider (Resend can't deliver to real
    # students until shabujglobal.com is domain-verified) -- either one
    # satisfies this gate, see config.py's own comment.
    validate_production_config(
        _prod_settings(
            resend_api_key="",
            emailjs_service_id="svc",
            emailjs_template_id="tpl",
            emailjs_public_key="pub",
            emailjs_private_key="priv",
        )
    )


def test_raises_when_emailjs_is_only_partially_configured_and_resend_is_blank() -> None:
    # All four EmailJS fields are required -- a private key alone (say)
    # can't actually authenticate a real send.
    with pytest.raises(ProductionConfigError, match="EMAILJS_PRIVATE_KEY"):
        validate_production_config(
            _prod_settings(
                resend_api_key="",
                emailjs_service_id="svc",
                emailjs_template_id="tpl",
                emailjs_public_key="pub",
                emailjs_private_key="",
            )
        )


def test_raises_when_neither_resend_nor_emailjs_is_configured() -> None:
    with pytest.raises(ProductionConfigError) as exc_info:
        validate_production_config(_prod_settings(resend_api_key=""))
    message = str(exc_info.value)
    assert "RESEND_API_KEY" in message
    assert "EMAILJS_SERVICE_ID" in message


def test_raises_when_active_gemini_key_is_blank() -> None:
    with pytest.raises(ProductionConfigError, match="GEMINI_API_KEY"):
        validate_production_config(_prod_settings(gemini_api_key=""))


def test_lists_every_missing_key_at_once_not_just_the_first() -> None:
    with pytest.raises(ProductionConfigError) as exc_info:
        validate_production_config(
            _prod_settings(crm_shared_secret="", pinecone_api_key="", resend_api_key="")
        )
    message = str(exc_info.value)
    assert "CRM_SHARED_SECRET" in message
    assert "PINECONE_API_KEY" in message
    assert "RESEND_API_KEY" in message


# ── gemini_api_key_list (multi-key rotation, 2026-09-27) ──


def test_gemini_api_key_list_is_empty_when_nothing_configured() -> None:
    settings = Settings(gemini_api_key="", gemini_api_keys_additional="")
    assert settings.gemini_api_key_list == []


def test_gemini_api_key_list_single_key() -> None:
    settings = Settings(gemini_api_key="key-1", gemini_api_keys_additional="")
    assert settings.gemini_api_key_list == ["key-1"]


def test_gemini_api_key_list_primary_key_comes_first() -> None:
    settings = Settings(gemini_api_key="key-1", gemini_api_keys_additional="key-2,key-3")
    assert settings.gemini_api_key_list == ["key-1", "key-2", "key-3"]


def test_gemini_api_key_list_strips_whitespace_and_drops_blank_entries() -> None:
    settings = Settings(gemini_api_key="key-1", gemini_api_keys_additional=" key-2 ,,key-3, ")
    assert settings.gemini_api_key_list == ["key-1", "key-2", "key-3"]


def test_gemini_api_key_list_additional_only_when_primary_blank() -> None:
    settings = Settings(gemini_api_key="", gemini_api_keys_additional="key-2,key-3")
    assert settings.gemini_api_key_list == ["key-2", "key-3"]
