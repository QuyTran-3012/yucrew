import os

import pytest

from aegisflow.delivery.credentials import CredentialRejected, read_token, save_token, token_file


def test_save_replace_and_permissions(tmp_path):
    token = "github" + "_pat_" + "a" * 30
    save_token(tmp_path, "profile-1", token)
    path = token_file(tmp_path, "profile-1")
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert read_token(tmp_path, "profile-1") == token
    replacement = "gh" + "s_" + "b" * 30
    save_token(tmp_path, "profile-1", replacement)
    assert read_token(tmp_path, "profile-1") == replacement


@pytest.mark.parametrize("ref", ["../bad", "", "-bad", "bad/name", "bad\nref"])
def test_invalid_ref_rejected(tmp_path, ref):
    with pytest.raises(CredentialRejected):
        token_file(tmp_path, ref)


def test_insecure_file_and_symlink_rejected(tmp_path):
    token = "gh" + "s_" + "a" * 30
    save_token(tmp_path, "safe", token)
    path = token_file(tmp_path, "safe")
    os.chmod(path, 0o644)
    with pytest.raises(CredentialRejected):
        read_token(tmp_path, "safe")
    path.unlink()
    path.symlink_to("/dev/null")
    with pytest.raises(CredentialRejected):
        token_file(tmp_path, "safe")


def test_invalid_token_is_not_exposed(tmp_path):
    token = "invalid" + " secret"
    with pytest.raises(CredentialRejected) as error:
        save_token(tmp_path, "safe", token)
    assert token not in str(error.value)
    assert token not in repr(error.value)


def test_remove_uses_safe_directory_and_is_repeatable(tmp_path):
    from aegisflow.delivery.credentials import remove_token_file

    save_token(tmp_path, "safe", "gh" + "s_" + "a" * 30)
    remove_token_file(tmp_path, "safe")
    remove_token_file(tmp_path, "safe")
    with pytest.raises(CredentialRejected):
        remove_token_file(tmp_path, "../bad")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "token").write_text("unchanged")
    (tmp_path / "github" / "linked").symlink_to(outside)
    with pytest.raises(CredentialRejected):
        remove_token_file(tmp_path, "linked")
    assert (outside / "token").read_text() == "unchanged"


def test_token_metadata_never_reads_contents(tmp_path, monkeypatch):
    from aegisflow.delivery.credentials import remove_token_file, token_modified_at

    save_token(tmp_path, "status", "gh" + "s_" + "a" * 30)
    monkeypatch.setattr("aegisflow.delivery.credentials.read_token", lambda *_: pytest.fail("secret read"))
    assert token_modified_at(tmp_path, "status") is not None
    remove_token_file(tmp_path, "status")
    assert token_modified_at(tmp_path, "status") is None
