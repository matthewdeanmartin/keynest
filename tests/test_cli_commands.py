"""End-to-end CLI tests using the in-memory keyring."""

from __future__ import annotations

import pytest

from keynest.cli import main


@pytest.fixture(autouse=True)
def _isolate(mem_keyring, devsecrets_home):
    """All CLI tests run against an in-memory keyring and isolated home."""
    return None


@pytest.mark.integration
def test_set_list_get(capsys):
    assert main(["set", "my-app/dev", "DATABASE_URL", "postgres://x"]) == 0
    assert main(["list"]) == 0
    out = capsys.readouterr().out
    assert "/my-app/dev" in out

    assert main(["get", "my-app/dev", "DATABASE_URL"]) == 0
    assert capsys.readouterr().out.strip() == "postgres://x"


@pytest.mark.integration
def test_get_missing_key_returns_2(capsys):
    main(["set", "my-app/dev", "A", "1"])
    capsys.readouterr()
    assert main(["get", "my-app/dev", "MISSING"]) == 2


@pytest.mark.integration
def test_get_missing_map_returns_2():
    assert main(["get", "nope/nope", "X"]) == 2


@pytest.mark.integration
def test_run_injects_environment():
    main(["set", "my-app/dev", "KEYNEST_RUNTEST", "yes"])
    rc = main(
        [
            "run",
            "my-app/dev",
            "--",
            "python",
            "-c",
            "import os,sys; sys.exit(0 if os.environ.get('KEYNEST_RUNTEST')=='yes' else 9)",
        ]
    )
    assert rc == 0


@pytest.mark.integration
def test_export_requires_flag(tmp_path):
    main(["set", "my-app/dev", "A", "1"])
    dest = tmp_path / "out.env"
    assert main(["export-env", "my-app/dev", str(dest)]) == 2
    assert not dest.exists()
    assert main(["export-env", "my-app/dev", str(dest), "--i-understand-this-is-less-safe"]) == 0
    assert "A=1" in dest.read_text()


@pytest.mark.integration
def test_import_env(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text("A=1\nB=two\n")
    assert main(["import-env", "my-app/dev", str(env)]) == 0
    capsys.readouterr()
    assert main(["get", "my-app/dev", "B"]) == 0
    assert capsys.readouterr().out.strip() == "two"


@pytest.mark.integration
def test_print_code_python(capsys):
    main(["set", "my-app/dev", "DATABASE_URL", "x"])
    capsys.readouterr()
    assert main(["print-code", "my-app/dev", "--language", "python"]) == 0
    out = capsys.readouterr().out
    assert "import keyring" in out
    assert "import keynest" not in out


def test_aws_policy_with_explicit_account(capsys):
    rc = main(["aws-policy", "--account-id", "123456789012", "--region", "us-east-1", "--folder", "my-app"])
    assert rc == 0
    assert "devsecrets/my-app/*" in capsys.readouterr().out


@pytest.mark.integration
def test_health_os_keyring(capsys):
    assert main(["health"]) == 0
    assert "os-keyring" in capsys.readouterr().out


def test_aws_setup_yes_runs_wizard(capsys, monkeypatch):
    import keynest.services.aws_wizard as wiz

    calls = {}

    class FakeWizard:
        def __init__(self, profile=None, region=None):
            calls["profile"] = profile
            calls["region"] = region

        def run_all(self, *, allow_delete_in_policy=False):
            calls["allow_delete"] = allow_delete_in_policy
            return [
                wiz.WizardStep("detect", True, "ok"),
                wiz.WizardStep("policy", True, "done", {"policy": "{POLICY-JSON}"}),
            ]

    monkeypatch.setattr(wiz, "AwsSetupWizard", FakeWizard)
    assert main(["aws-setup", "--yes", "--allow-delete", "--profile", "p1"]) == 0
    out = capsys.readouterr().out
    assert "detect" in out and "{POLICY-JSON}" in out
    assert calls == {"profile": "p1", "region": None, "allow_delete": True}


def test_aws_setup_failed_step_returns_1(capsys, monkeypatch):
    import keynest.services.aws_wizard as wiz

    class FakeWizard:
        def __init__(self, profile=None, region=None):
            pass

        def run_all(self, *, allow_delete_in_policy=False):
            return [wiz.WizardStep("identity", False, "no creds")]

    monkeypatch.setattr(wiz, "AwsSetupWizard", FakeWizard)
    assert main(["aws-setup", "--yes"]) == 1
    assert "FAIL" in capsys.readouterr().out


# -- Phase 5 commands --------------------------------------------------------


@pytest.mark.integration
def test_diff(capsys):
    main(["set", "app/dev", "A", "1"])
    main(["set", "app/dev", "B", "2"])
    main(["set", "app/prod", "B", "9"])
    main(["set", "app/prod", "C", "3"])
    capsys.readouterr()
    assert main(["diff", "app/dev", "app/prod"]) == 0
    out = capsys.readouterr().out
    assert "- A" in out and "+ C" in out and "~ B" in out


@pytest.mark.integration
def test_lint_returns_1_on_findings(capsys):
    main(["set", "app/dev", "bad-key", "v"])
    capsys.readouterr()
    assert main(["lint", "app/dev"]) == 1
    assert "bad-key" in capsys.readouterr().out


@pytest.mark.integration
def test_lint_clean(capsys):
    main(["set", "app/dev", "GOOD_KEY", "v"])
    capsys.readouterr()
    assert main(["lint", "app/dev"]) == 0
    assert "clean" in capsys.readouterr().out


@pytest.mark.integration
def test_redact_export_hides_value(capsys):
    main(["set", "app/dev", "PASSWORD", "hunter2"])
    capsys.readouterr()
    assert main(["redact-export", "app/dev"]) == 0
    out = capsys.readouterr().out
    assert "hunter2" not in out and "REDACTED" in out


@pytest.mark.integration
def test_duplicate(capsys):
    main(["set", "app/dev", "A", "1"])
    capsys.readouterr()
    assert main(["duplicate", "app/dev", "copy"]) == 0
    capsys.readouterr()
    assert main(["get", "app/copy", "A"]) == 0
    assert capsys.readouterr().out.strip() == "1"


@pytest.mark.integration
def test_stale_lists_zero_day(capsys):
    main(["set", "app/dev", "A", "1"])
    capsys.readouterr()
    assert main(["stale", "--days", "0"]) == 0
    assert "/app/dev" in capsys.readouterr().out


@pytest.mark.integration
def test_recent_after_get(capsys):
    main(["set", "app/dev", "A", "1"])
    main(["get", "app/dev", "A"])
    capsys.readouterr()
    assert main(["recent"]) == 0
    out = capsys.readouterr().out
    assert "get" in out and "/app/dev" in out


@pytest.mark.integration
def test_diagnostics_runs(capsys):
    assert main(["diagnostics"]) == 0
    assert "keyring backend" in capsys.readouterr().out


@pytest.mark.integration
def test_backup_index(capsys):
    main(["set", "app/dev", "A", "1"])
    capsys.readouterr()
    assert main(["backup-index"]) == 0
    assert "Backed up index" in capsys.readouterr().out


# -- dry-run -----------------------------------------------------------------


@pytest.mark.integration
def test_set_dry_run_does_not_persist(capsys):
    assert main(["set", "app/dev", "A", "1", "--dry-run"]) == 0
    assert "[dry-run]" in capsys.readouterr().out
    # Nothing was written, so the map should not exist.
    assert main(["get", "app/dev", "A"]) == 2


@pytest.mark.integration
def test_run_dry_run_does_not_execute(capsys):
    main(["set", "app/dev", "A", "1"])
    capsys.readouterr()
    rc = main(["run", "app/dev", "--dry-run", "--", "definitely-not-a-real-binary-xyz"])
    assert rc == 0
    assert "[dry-run]" in capsys.readouterr().out


@pytest.mark.integration
def test_export_dry_run_writes_nothing(tmp_path, capsys):
    main(["set", "app/dev", "A", "1"])
    dest = tmp_path / "out.env"
    capsys.readouterr()
    rc = main(["export-env", "app/dev", str(dest), "--i-understand-this-is-less-safe", "--dry-run"])
    assert rc == 0
    assert not dest.exists()
    assert "[dry-run]" in capsys.readouterr().out


@pytest.mark.integration
def test_import_dry_run_does_not_persist(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text("A=1\n")
    capsys.readouterr()
    assert main(["import-env", "app/dev", str(env), "--dry-run"]) == 0
    assert "[dry-run]" in capsys.readouterr().out
    assert main(["get", "app/dev", "A"]) == 2


# -- delete / rename ---------------------------------------------------------- #


@pytest.mark.integration
def test_delete_prompt_declined_keeps_map(capsys, monkeypatch):
    main(["set", "my-app/dev", "A", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert main(["delete", "my-app/dev"]) == 1
    capsys.readouterr()
    assert main(["get", "my-app/dev", "A"]) == 0


@pytest.mark.integration
def test_delete_prompt_accepted_removes_map(capsys, monkeypatch):
    main(["set", "my-app/dev", "A", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    assert main(["delete", "my-app/dev"]) == 0
    capsys.readouterr()
    assert main(["get", "my-app/dev", "A"]) == 2


@pytest.mark.integration
def test_delete_yes_skips_prompt(capsys, monkeypatch):
    main(["set", "my-app/dev", "A", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("--yes must not prompt"))
    assert main(["delete", "my-app/dev", "--yes"]) == 0
    capsys.readouterr()
    assert main(["get", "my-app/dev", "A"]) == 2


@pytest.mark.integration
def test_delete_missing_map_returns_2():
    assert main(["delete", "nope/nope", "--yes"]) == 2


@pytest.mark.integration
def test_delete_dry_run_keeps_map(capsys):
    main(["set", "my-app/dev", "A", "1"])
    capsys.readouterr()
    assert main(["delete", "my-app/dev", "--dry-run"]) == 0
    assert "[dry-run]" in capsys.readouterr().out
    assert main(["get", "my-app/dev", "A"]) == 0


@pytest.mark.integration
def test_rename_moves_map(capsys):
    main(["set", "my-app/dev", "A", "1"])
    assert main(["rename", "my-app/dev", "my-app/staging"]) == 0
    capsys.readouterr()
    assert main(["get", "my-app/staging", "A"]) == 0
    assert main(["get", "my-app/dev", "A"]) == 2


@pytest.mark.integration
def test_rename_onto_existing_map_returns_1(capsys):
    main(["set", "app/one", "A", "1"])
    main(["set", "app/two", "B", "2"])
    capsys.readouterr()
    assert main(["rename", "app/one", "app/two"]) == 1
    assert "already exists" in capsys.readouterr().err
    # Both maps intact.
    assert main(["get", "app/one", "A"]) == 0
    assert main(["get", "app/two", "B"]) == 0


@pytest.mark.integration
def test_rename_same_path_is_noop(capsys):
    main(["set", "app/dev", "A", "1"])
    capsys.readouterr()
    assert main(["rename", "app/dev", "app/dev"]) == 0
    assert "nothing to do" in capsys.readouterr().out


@pytest.mark.integration
def test_rename_dry_run_does_not_move(capsys):
    main(["set", "app/dev", "A", "1"])
    capsys.readouterr()
    assert main(["rename", "app/dev", "app/prod", "--dry-run"]) == 0
    assert "[dry-run]" in capsys.readouterr().out
    assert main(["get", "app/dev", "A"]) == 0


# -- os-credentials ------------------------------------------------------------ #


def test_os_credentials_lists_names_only(capsys, monkeypatch):
    from keynest.model import RawCredential

    monkeypatch.setattr(
        "keynest.backends.os_keyring.OsKeyringBackend.list_raw_credentials",
        lambda self: [RawCredential("git:https://github.com", "alice"), RawCredential("wifi", None)],
    )
    assert main(["os-credentials"]) == 0
    captured = capsys.readouterr()
    assert "git:https://github.com" in captured.out
    assert "alice" in captured.out
    assert "wifi" in captured.out
    assert "never reads their values" in captured.err


def test_os_credentials_empty_message(capsys):
    # The in-memory test keyring cannot be enumerated.
    assert main(["os-credentials"]) == 0
    assert "no other OS credentials" in capsys.readouterr().out
