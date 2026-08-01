import pytest

from app.core.config import ProductionConfigError, Settings, validate_production_config


def _prod_settings(**overrides: object) -> Settings:
    defaults = dict(
        environment="production",
        crm_shared_secret="real-secret",
        pinecone_api_key="real-pinecone-key",
        resend_api_key="real-resend-key",
        llm_provider="gemini",
        gemini_api_key="real-gemini-key",
        anthropic_api_key="",
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_passes_with_every_critical_key_set_gemini_provider() -> None:
    validate_production_config(_prod_settings())


def test_passes_with_every_critical_key_set_anthropic_provider() -> None:
    validate_production_config(
        _prod_settings(
            llm_provider="anthropic", gemini_api_key="", anthropic_api_key="real-anthropic-key"
        )
    )


def test_raises_when_crm_shared_secret_is_blank() -> None:
    with pytest.raises(ProductionConfigError, match="CRM_SHARED_SECRET"):
        validate_production_config(_prod_settings(crm_shared_secret=""))


def test_raises_when_pinecone_api_key_is_blank() -> None:
    with pytest.raises(ProductionConfigError, match="PINECONE_API_KEY"):
        validate_production_config(_prod_settings(pinecone_api_key=""))


def test_raises_when_resend_api_key_is_blank() -> None:
    with pytest.raises(ProductionConfigError, match="RESEND_API_KEY"):
        validate_production_config(_prod_settings(resend_api_key=""))


def test_raises_when_active_gemini_key_is_blank() -> None:
    with pytest.raises(ProductionConfigError, match="GEMINI_API_KEY"):
        validate_production_config(_prod_settings(gemini_api_key=""))


def test_raises_when_active_anthropic_key_is_blank() -> None:
    with pytest.raises(ProductionConfigError, match="ANTHROPIC_API_KEY"):
        validate_production_config(
            _prod_settings(llm_provider="anthropic", gemini_api_key="", anthropic_api_key="")
        )


def test_does_not_require_the_inactive_providers_key() -> None:
    # llm_provider="gemini" -- a blank anthropic_api_key must never block startup
    validate_production_config(_prod_settings(anthropic_api_key=""))


def test_lists_every_missing_key_at_once_not_just_the_first() -> None:
    with pytest.raises(ProductionConfigError) as exc_info:
        validate_production_config(
            _prod_settings(crm_shared_secret="", pinecone_api_key="", resend_api_key="")
        )
    message = str(exc_info.value)
    assert "CRM_SHARED_SECRET" in message
    assert "PINECONE_API_KEY" in message
    assert "RESEND_API_KEY" in message
