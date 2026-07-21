from app.security import SecretBox, mask_secret
from app.settings import Settings


def test_secret_box_roundtrip(tmp_path):
    settings = Settings(
        data_dir=tmp_path,
        database_url=f"sqlite:///{tmp_path / 'eval.db'}",
        config_dir=tmp_path,
    )
    settings.ensure_directories()
    box = SecretBox(settings)
    encrypted = box.encrypt("sk-this-is-a-secret")

    assert encrypted != "sk-this-is-a-secret"
    assert box.decrypt(encrypted) == "sk-this-is-a-secret"
    assert (tmp_path / "secrets" / "master.key").stat().st_mode & 0o777 == 0o600


def test_mask_secret_never_returns_full_key():
    key = "sk-example-123456789"
    masked = mask_secret(key)
    assert key not in masked
    assert masked.startswith("sk-")
    assert masked.endswith("6789")

