"""Workbench behavior with an isolated storage interface and clipboard."""

import tkinter as tk
from collections.abc import Iterator
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from keynest import app, cli
from keynest.backends.base import BackendError, SecretBackend
from keynest.model import RawCredential, SecretMap, SecretMapRef
from keynest.services import quick, repo_context
from keynest.services.clipboard import ClipboardManager
from keynest.ui import main_window as desktop
from keynest.ui.dialogs import DraftDialog
from keynest.ui.quick_dialogs import PasteEnvDialog, QuickAddPasswordDialog


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> Mock:
    store = Mock(spec=SecretBackend)
    store.list_folders.return_value = ["alpha"]
    store.list_secret_maps.return_value = [SecretMapRef("os-keyring", "alpha", name) for name in ("dev", "test")]
    store.get_secret_map.side_effect = lambda folder, name: SecretMap("os-keyring", folder, name, {"TOKEN": "example"})
    monkeypatch.setattr(desktop, "get_backend", lambda _id: store)
    return store


@pytest.fixture
def win(clean_tcl: None, backend: Mock, monkeypatch: pytest.MonkeyPatch) -> Iterator[desktop.MainWindow]:
    monkeypatch.setattr(repo_context, "detect", lambda: None)
    monkeypatch.setattr(desktop, "cached_notice", lambda: "")
    try:
        window = desktop.MainWindow()
    except tk.TclError as exc:
        if "display" in str(exc).lower():
            pytest.skip(str(exc))
        raise
    window.withdraw()
    window._select_map(backend.list_secret_maps.return_value[0])
    try:
        yield window
    finally:
        if window.children:
            window.destroy()


def decide(monkeypatch: pytest.MonkeyPatch, answer: str | None) -> None:
    monkeypatch.setattr(desktop, "DraftDialog", lambda *_args: SimpleNamespace(result=answer))


@pytest.mark.parametrize("answer", ["save", "discard", None])
def test_switch_handles_draft(
    win: desktop.MainWindow, backend: Mock, monkeypatch: pytest.MonkeyPatch, answer: str | None
) -> None:
    edit = win._editor
    edit._desc_var.set("new description")
    assert edit.state_label.cget("text") == "Unsaved changes"
    decide(monkeypatch, answer)
    win._select_map(backend.list_secret_maps.return_value[1])
    assert win._current_map is not None
    assert win._current_map.name == ("dev" if answer is None else "test")
    assert win._current_map is not None
    assert win._folder_panel.selected_ref() == win._current_map.ref
    assert edit.dirty == (answer is None)
    if answer == "save":
        assert backend.put_secret_map.call_args.args[0].description == "new description"
    else:
        backend.put_secret_map.assert_not_called()


def test_failed_create_keeps_draft_for_retry(
    win: desktop.MainWindow, backend: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(simpledialog, "askstring", lambda *a, **kw: "scratch")
    monkeypatch.setattr(messagebox, "showerror", Mock())
    win._new_map("alpha")
    win._editor._tags_var.set("local")
    backend.create_secret_map.side_effect = BackendError("occupied")
    decide(monkeypatch, "save")
    win._change_backend_filter("aws-secrets-manager")
    assert win._editor.dirty
    assert win._current_map is not None
    assert win._current_map.name == "scratch"
    assert win._folder_panel.active_backend_id() is None
    assert win.run_button.instate(["disabled"])
    backend.create_secret_map.side_effect = None
    win.save_shortcut(tk.Event())
    assert not win._editor.dirty
    assert win._current_map is not None
    assert win._current_map.tags == ["local"]
    assert backend.create_secret_map.call_count == 2
    assert win.run_button.instate(["!disabled"])


def test_close_via_window_manager_respects_cancel_and_clipboard(
    win: desktop.MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = Mock()
    clip.clipboard_get.return_value = "another app's text"
    win._clipboard = ClipboardManager(clip)
    win._clipboard.copy("a copied secret")
    win._editor._tags_var.set("changed")
    close = win.protocol("WM_DELETE_WINDOW")
    decide(monkeypatch, None)
    win.tk.call(close)
    assert win._editor.dirty
    clip.after_cancel.assert_not_called()
    decide(monkeypatch, "discard")
    win.tk.call(close)
    clip.after_cancel.assert_called_once()
    clip.clipboard_clear.assert_called_once()  # only the original copy


def test_copy_run_uses_selected_backend_and_quotes_without_values(
    win: desktop.MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shlex

    copied = Mock()
    monkeypatch.setattr(win, "clipboard_clear", Mock())
    monkeypatch.setattr(win, "clipboard_append", copied)
    win._current_map = SecretMap("aws-secrets-manager", "two words", "dev", {"TOKEN": "private-value"})
    win.copy_run_command()
    cmd = copied.call_args.args[0]
    assert shlex.split(cmd) == ["keynest", "run", "--aws", "two words/dev", "--", "python", "app.py"]
    assert "private-value" not in cmd


def test_import_edits_current_draft(win: desktop.MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "demo.env"
    source.write_text("HOST=localhost\n", encoding="utf-8")
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **_kw: str(source))
    win._editor._desc_var.set("still editing")
    win._import_env()
    assert win._editor.dirty and win._editor._tree.exists("HOST")
    assert win._editor._desc_var.get() == "still editing"
    assert win._editor.saved is not None
    assert win._editor.saved.values == {"TOKEN": "example"}


def test_read_only_navigation_preserves_a_cancelled_draft(
    win: desktop.MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    win._editor._tags_var.set("draft")
    decide(monkeypatch, None)
    raw = RawCredential(service="example", username="demo")
    win._select_raw_credential(raw)
    assert win._current_raw is None and win._editor.dirty
    decide(monkeypatch, "discard")
    win._select_raw_credential(raw)
    assert win._current_raw == raw
    assert win.run_button.instate(["disabled"])
    assert win._editor.description.instate(["disabled"])
    assert win.code_button.instate(["!disabled"])
    win._folder_selected(desktop.RAW_FOLDER)
    assert win._editor._title.cget("text") == desktop.RAW_FOLDER
    win._change_backend_filter("os-keyring")
    assert win._current_raw is None


def test_map_operations_use_selected_backend(
    win: desktop.MainWindow, backend: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert win._current_map is not None
    ref = win._current_map.ref
    monkeypatch.setattr(simpledialog, "askstring", Mock(side_effect=["alpha", "local", "sample"]))
    win._rename_map(ref)
    backend.rename_secret_map.assert_called_once_with(ref, SecretMapRef("os-keyring", "alpha", "local"))
    win._duplicate_map(ref)
    duplicate = backend.create_secret_map.call_args.args[0]
    assert duplicate.name == "sample" and duplicate.values == {"TOKEN": "example"}
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    win._delete_map(duplicate.ref)
    backend.delete_secret_map.assert_called_once_with("alpha", "sample")
    assert win._current_map is None


def test_quick_dialogs_save_and_select_without_exposing_value(
    win: desktop.MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = SecretMap("os-keyring", "alpha", "quick")
    save = Mock(return_value=created)
    monkeypatch.setattr(quick, "quick_create_password", save)
    win._quick_add_password()
    add = next(w for w in win.winfo_children() if isinstance(w, QuickAddPasswordDialog))
    add._name_var.set("quick")
    add._generate()
    add._save()
    assert save.call_args.kwargs["folder"] == "alpha"
    assert win._current_map is not None
    assert win._current_map.ref == created.ref
    pasted = Mock(return_value=(created, SimpleNamespace(warnings=[])))
    monkeypatch.setattr(quick, "bulk_set_from_env", pasted)
    win._paste_env()
    paste = next(w for w in win.winfo_children() if isinstance(w, PasteEnvDialog))
    paste._text.insert("1.0", "TOKEN=secret")
    paste._preview()
    paste._save()
    pasted.assert_called_once()
    assert "secret" not in win._status.cget("text")


def test_cli_gui_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    launch = Mock(return_value=7)
    monkeypatch.setattr(app, "main", launch)
    assert cli.main(["gui"]) == 7
    launch.assert_called_once_with()


def test_project_dashboard_reports_selected_map_and_tasks(
    win: desktop.MainWindow, backend: Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from keynest.services.project import Project
    from keynest.ui.project_dialog import ProjectDialog

    ctx = repo_context.RepoContext(tmp_path, "github.com", "demo", "field-notes", None, "remote")
    contract = Mock(tasks={"preview": []}, keys={"TOKEN": object()})
    contract.report.return_value = "Ready"
    project = Mock(contract=contract)
    monkeypatch.setattr(Project, "open", Mock(return_value=project))
    backend.backend_id = "os-keyring"
    win._repo_ctx = ctx
    win.open_project()
    dialog = next(w for w in win.winfo_children() if isinstance(w, ProjectDialog))
    assert dialog.task.get() == "preview" and "Ready" in dialog.report.get("1.0", "end")
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: False)
    dialog.invoke_action(dialog.launch)
    project.prepare.return_value.start.assert_not_called()
    project.prepare.side_effect = ValueError("unknown task")
    dialog.invoke_action(dialog.launch)
    assert "unknown task" in dialog.report.get("1.0", "end")


@pytest.mark.parametrize("decision", ["save", "discard", None])
def test_real_draft_dialog_buttons(win: desktop.MainWindow, decision: str | None) -> None:
    from tkinter import ttk

    def choose() -> None:
        dialog = next(w for w in win.winfo_children() if isinstance(w, DraftDialog))
        caption = decision.title() if decision else "Cancel"
        for row in dialog.winfo_children():
            for button in row.winfo_children():
                if isinstance(button, ttk.Button) and button.cget("text") == caption:
                    button.invoke()
                    return

    win.deiconify()
    win.update()
    win.after(80, choose)
    assert DraftDialog(win, "Unsaved changes").result == decision


def test_keyboard_save_and_refresh_keep_selection(win: desktop.MainWindow, backend: Mock) -> None:
    win.deiconify()
    win.update()
    win._editor.description.focus_force()
    win._editor._desc_var.set("local workspace")
    win._editor.description.event_generate("<Control-s>")
    win.update()
    backend.put_secret_map.assert_called_once()
    assert win._current_map is not None
    assert win._folder_panel.selected_ref() == win._current_map.ref
    assert win._editor.state_label.cget("text") == "Saved"


def test_clipboard_expiry_only_clears_owned_value() -> None:
    widget = Mock()
    clipboard = ClipboardManager(widget)
    clipboard.clear_now()
    widget.clipboard_get.assert_not_called()
    clipboard.copy("first")
    clipboard.copy("second")
    widget.after_cancel.assert_called_once()
    widget.clipboard_get.return_value = "second"
    widget.after.call_args.args[1]()
    widget.clipboard_append.assert_called_with("")


def test_selecting_the_same_map_keeps_its_draft(win: desktop.MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    assert win._current_map is not None
    win._editor._desc_var.set("draft")
    prompt = Mock()
    monkeypatch.setattr(desktop, "DraftDialog", prompt)
    win._select_map(win._current_map.ref)
    prompt.assert_not_called()
    assert win._editor._desc_var.get() == "draft"


def test_dashboard_scan_and_preview_use_only_names(
    win: desktop.MainWindow, backend: Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from keynest.services import adoption
    from keynest.services.dotenv_parser import parse_dotenv
    from keynest.services.project import Project
    from keynest.ui.project_dialog import ProjectDialog

    win._repo_ctx = repo_context.RepoContext(tmp_path)
    backend.backend_id = "os-keyring"
    project = Mock(root=tmp_path, contract=None, backend=backend)
    target = SecretMap("os-keyring", "alpha", "dev")
    project.load.return_value = target
    monkeypatch.setattr(Project, "open", Mock(return_value=project))
    source = adoption.Source(".env", parse_dotenv("TOKEN=pretend-value"))
    monkeypatch.setattr(adoption, "discover", lambda root: [source])
    win.open_project()
    dialog = next(w for w in win.winfo_children() if isinstance(w, ProjectDialog))
    dialog.scan(project)
    assert dialog.source.get() == ".env"
    assert "pretend-value" not in dialog.report.get("1.0", "end")
    confirm = Mock(return_value=False)
    write = Mock(return_value="Verified")
    monkeypatch.setattr(messagebox, "askyesno", confirm)
    monkeypatch.setattr(adoption, "adopt", write)
    dialog.import_file(project)
    assert "TOKEN" in confirm.call_args.args[1]
    assert "pretend-value" not in confirm.call_args.args[1]
    write.assert_not_called()
    confirm.return_value = True
    dialog.import_file(project)
    write.assert_called_once()
    assert "Verified" in dialog.report.get("1.0", "end")


def test_project_action_reports_current_map_without_raw_values(
    win: desktop.MainWindow, backend: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = Mock()
    monkeypatch.setattr(desktop, "TextDialog", text)
    win._redacted_export()
    assert "REDACTED" in text.call_args.args[2] and "example" not in text.call_args.args[2]
    win._lint_map()
    assert "clean" in text.call_args.args[2]
    monkeypatch.setattr(simpledialog, "askstring", lambda *a, **kw: "alpha/test")
    win._diff_maps()
    assert "identical" in text.call_args.args[2]
    win._run_command()
    assert "keynest run alpha/dev" in text.call_args.args[2]
