import pytest

from scripts.smoke_dev_delivery import validate_destinations


def dev_config(config_factory):
    config = config_factory()
    config.bot_environment = "dev"
    config.consolidated_internship_channel_id = 333
    config.consolidated_new_grad_channel_id = 444
    return config


def test_smoke_rejects_production_environment(config_factory):
    config = dev_config(config_factory)
    config.bot_environment = "prod"
    with pytest.raises(RuntimeError, match="BOT_ENV=dev"):
        validate_destinations(config, allow_shared_channels=True)


def test_smoke_requires_all_four_development_destinations(config_factory):
    config = dev_config(config_factory)
    config.discord_new_grad_channel_id = None
    with pytest.raises(RuntimeError, match="four distinct"):
        validate_destinations(config)


def test_smoke_rejects_shared_destinations_without_explicit_override(config_factory, monkeypatch):
    config = dev_config(config_factory)
    monkeypatch.setenv("DISCORD_INTERNSHIP_CHANNEL_ID", "111")
    with pytest.raises(RuntimeError, match="overlap production"):
        validate_destinations(config)
    validate_destinations(config, allow_shared_channels=True)
