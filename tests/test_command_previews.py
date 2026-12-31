"""CLI contracts with storage, subprocesses and external credentials isolated."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from keynest import cli
from keynest.backends.base import BackendError, BackendStatus, SecretBackend
from keynest.model import SecretMap


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Mock:
    backend = Mock(spec=SecretBackend)
    sample = SecretMap("os-keyring", "sample", "dev", {"TOKEN": "fixture-secret"})
    backend.get_secret_map.return_value = sample
    backend.list_secret_maps.return_value = [sample.ref]
    backend.test_connection.return_value = BackendStatus("os-keyring", True, "ready")
    monkeypatch.setattr(cli, "get_backend", lambda *a, **kw: backend)
    monkeypatch.setenv("DEVSECRETS_HOME", str(tmp_path))
    monkeypatch.setenv("KEYNEST_NO_REPO", "1")
    return backend


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["get", "sample/dev", "TOKEN"], "would print TOKEN"),
        (["run", "sample/dev", "--", "python", "app.py"], "1 injected"),
        (["delete", "sample/dev"], "would delete /sample/dev"),
        (["set", "sample/dev", "TOKEN", "replacement"], "would replace TOKEN"),
        (["rename", "sample/dev", "sample/qa"], "/sample/qa"),
        (["duplicate", "sample/dev", "qa"], "/sample/qa"),
        (["health"], "would check connectivity"),
        (["aws-setup"], "would check AWS identity"),
        (["export-env", "sample/dev", "unused", "--i-understand-this-is-less-safe"], "plaintext"),
        (["backup-index"], "would back up index"),
    ],
)
def test_previews_leave_backend_and_process_untouched(
    store: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str], expected: str
) -> None:
    launch = Mock()
    monkeypatch.setattr(cli, "run_with_secrets", launch)
    assert cli.main([args[0], "--dry-run", *args[1:]]) == 0
    report = capsys.readouterr()
    assert expected in report.out
    assert "fixture-secret" not in report.out + report.err
    for action in (
        store.create_secret_map,
        store.put_secret_map,
        store.delete_secret_map,
        store.rename_secret_map,
        launch,
    ):
        action.assert_not_called()


@pytest.mark.parametrize(
    ("args", "code", "expected"),
    [
        (["list", "--search", "sample"], 0, "/sample/dev"),
        (["list", "--search", "elsewhere"], 0, "no secret maps"),
        (["get", "sample/dev", "MISSING"], 2, "Key not found"),
        (["print-code", "sample/dev", "--language", "python"], 0, "import keyring"),
        (["print-code", "sample/dev", "--language", "unknown"], 2, "No snippet"),
        (["lint", "sample/dev"], 0, "clean"),
        (["redact-export", "sample/dev"], 0, "REDACTED"),
        (["diff", "sample/dev", "sample/dev"], 0, "identical"),
        (["recent"], 0, "no audit events"),
        (["stale"], 0, "No maps older"),
        (["health"], 0, "ready"),
        (["backup-index"], 0, "No index file"),
    ],
)
def test_read_only_commands_mask_values(
    store: Mock, capsys: pytest.CaptureFixture[str], args: list[str], code: int, expected: str
) -> None:
    assert cli.main(args) == code
    report = capsys.readouterr()
    assert expected in report.out + report.err
    assert "fixture-secret" not in report.out + report.err


def test_copy_and_move_send_correct_destination(store: Mock) -> None:
    assert cli.main(["duplicate", "sample/dev", "qa"]) == 0
    copy = store.create_secret_map.call_args.args[0]
    assert copy.path == "/sample/qa"
    assert cli.main(["rename", "sample/dev", "other/qa"]) == 0
    source, target = store.rename_secret_map.call_args.args
    assert (source.path, target.path) == ("/sample/dev", "/other/qa")


def test_failed_store_is_reported(store: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    store.put_secret_map.side_effect = BackendError("write unavailable")
    assert cli.main(["set", "sample/dev", "NEW", "example"]) == 1
    assert "write unavailable" in capsys.readouterr().err


def test_import_preview_and_exclusive_export(store: Mock, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sample = tmp_path / "sample.env"
    sample.write_text("TOKEN=other\n", encoding="utf-8")
    assert cli.main(["import-env", "--dry-run", "sample/dev", str(sample)]) == 0
    assert "TOKEN" in capsys.readouterr().out
    assert cli.main(["export-env", "sample/dev", str(sample), "--i-understand-this-is-less-safe"]) == 1
    assert sample.read_text(encoding="utf-8") == "TOKEN=other\n"
