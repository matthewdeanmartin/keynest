"""The keynest main window: the desktop secret workbench."""

from __future__ import annotations

import os
import subprocess  # nosec
import sys
import threading
import tkinter as tk
from copy import deepcopy
from pathlib import PureWindowsPath
from tkinter import filedialog, messagebox, simpledialog, ttk

from keynest.backends.base import BackendError, SecretBackend
from keynest.backends.os_keyring import OsKeyringBackend
from keynest.backends.registry import get_backend
from keynest.model import BackendId, RawCredential, SecretMap, SecretMapRef, parse_path
from keynest.services import codegen, diagnostics, maptools, quick, repo_context
from keynest.services.audit import AuditLog
from keynest.services.aws_policy import generate_policy_json
from keynest.services.clipboard import CLIPBOARD_WARNING, ClipboardManager
from keynest.services.dotenv_parser import parse_dotenv_file, serialize_dotenv
from keynest.services.index_store import IndexStore
from keynest.ui import theme
from keynest.ui.aws_wizard import AwsWizardDialog
from keynest.ui.dialogs import CodeViewerDialog, DraftDialog, TextDialog
from keynest.ui.folder_panel import RAW_FOLDER, FolderPanel
from keynest.ui.geometry import center_fraction
from keynest.ui.project_dialog import ProjectDialog
from keynest.ui.quick_dialogs import PasteEnvDialog, QuickAddPasswordDialog
from keynest.ui.secret_editor import SecretEditor
from keynest.upgrade_integration import cached_notice, fresh_notice

SECURITY_NOTE = (
    "keynest protects against accidental commits, plaintext files, and casual "
    "shoulder-surfing. It does NOT protect against malware running as you, a "
    "compromised Python process, memory scraping, or AWS identity compromise."
)

KEYRING_LISTING_NOTE = (
    "keynest discovers maps differently depending on the active OS-keyring backend.\n\n"
    "On Windows Credential Manager, macOS Keychain, Linux Secret Service, and "
    "Linux libsecret, keynest can enumerate credential identifiers and show "
    "entries stored under its DeveloperSecretWorkbench service. On KWallet, "
    "headless/null keyrings, and other unsupported backends, listing falls back "
    "to keynest's non-secret index at ~/.devsecrets/index.json (override with "
    "DEVSECRETS_HOME).\n\n"
    "If a map you expect is missing:\n"
    "  - Check the selected backend and folder. The default All view queries "
    "only the OS keyring; AWS is opt-in.\n"
    "  - Run `keynest diagnostics` and `keynest health` to check which keyring "
    "is active and whether it works.\n"
    "  - On a backend that cannot enumerate, a missing or relocated index means "
    "stored values remain in the OS store but their paths cannot be listed.\n\n"
    "Credentials created by other applications are hidden by default. Enable "
    "'Show all OS credentials (names only)' to display their service/username "
    "identifiers read-only when enumeration is supported. keynest does not "
    "display, edit, or retain their values. On Windows, the native enumeration "
    "API may return credential blobs in its result; keynest ignores them."
)


class MainWindow(tk.Tk):
    """Top-level application window."""

    def __init__(self) -> None:
        """Build the map browser and editor, then load the OS keyring backend."""
        super().__init__()
        self.title("keynest — Developer Secret Workbench")
        # Open at 75% of the screen, centered.
        center_fraction(self, 0.75)
        theme.configure(self)
        self.protocol("WM_DELETE_WINDOW", self._quit)
        self.bind("<Control-s>", self.save_shortcut)

        self._backend_filter: BackendId | None = None
        self._show_all_os_creds = False
        self._current_map: SecretMap | None = None
        self.pending_create: SecretMap | None = None
        # The raw OS credential currently shown (read-only), if any.
        self._current_raw: RawCredential | None = None
        self._clipboard = ClipboardManager(self)

        # Transparent repo relocation: if launched inside a git repo, default the
        # folder to that repo's identity. This is a default, never a jail.
        self._repo_ctx = repo_context.detect()
        # When the user clicks "Use /default instead", we stop steering to the
        # repo folder for the rest of the session.
        self._repo_default_active = self._repo_ctx is not None
        # Pre-select the repo folder only on the first refresh, so we don't
        # override the user's later folder choices.
        self._repo_preselect_pending = self._repo_ctx is not None

        self._build_menu()
        self._build_toolbar()
        self._build_repo_banner()

        paned = ttk.Panedwindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True)

        self._folder_panel = FolderPanel(
            paned,
            on_select_map=self._select_map,
            on_new_map=self._new_map,
            on_backend_change=self._change_backend_filter,
            on_delete_map=self._delete_map,
            on_rename_map=self._rename_map,
            on_duplicate_map=self._duplicate_map,
            on_select_raw=self._select_raw_credential,
            on_show_all_change=self._toggle_show_all_os_creds,
            on_folder_select=self._folder_selected,
        )
        self._editor = SecretEditor(paned, on_save=self._save_map, on_copy_value=self._copy_value)

        paned.add(self._folder_panel, weight=0)
        paned.add(self._editor, weight=3)

        self._status = ttk.Label(self, text="Ready", anchor="w", style="Detail.TLabel", padding=(14, 5))
        self._status.pack(fill="x", side="bottom")

        self.refresh()
        self._show_startup_update_notice()

    # -- backend access ------------------------------------------------------

    def _backends_to_query(self) -> list[BackendId]:
        if self._backend_filter is None:
            # Only the OS keyring is queried by default; AWS requires creds and is
            # opt-in via the backend filter to avoid slow/failed calls on startup.
            return ["os-keyring"]
        return [self._backend_filter]

    def _backend_for(self, backend_id: BackendId) -> SecretBackend:
        return get_backend(backend_id)

    # -- menu ----------------------------------------------------------------

    def _build_menu(self) -> None:
        menubar = tk.Menu(self)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Quick add password...", command=self._quick_add_password)
        file_menu.add_command(label="Paste .env...", command=self._paste_env)
        file_menu.add_separator()
        file_menu.add_command(label="New secret map", command=self._new_map_default)
        file_menu.add_command(label="Refresh", command=self.refresh)
        file_menu.add_separator()
        file_menu.add_command(label="Quit", command=self._quit)
        menubar.add_cascade(label="File", menu=file_menu)

        backend_menu = tk.Menu(menubar, tearoff=0)
        backend_menu.add_command(label="Health check", command=self._health_check)
        backend_menu.add_command(label="AWS setup wizard...", command=self._aws_wizard)
        backend_menu.add_command(label="Generate AWS IAM policy", command=self._aws_policy)
        if sys.platform == "win32":
            backend_menu.add_separator()
            backend_menu.add_command(
                label="Windows Credential Manager...",
                command=self._open_credential_manager,
            )
        menubar.add_cascade(label="Backend", menu=backend_menu)

        tools_menu = tk.Menu(menubar, tearoff=0)
        tools_menu.add_command(label="Import .env", command=self._import_env)
        tools_menu.add_command(label="Export .env (less safe)", command=self._export_env)
        tools_menu.add_separator()
        tools_menu.add_command(label="Lint current map", command=self._lint_map)
        tools_menu.add_command(label="Diff maps...", command=self._diff_maps)
        tools_menu.add_command(label="Redacted export (current)", command=self._redacted_export)
        tools_menu.add_command(label="Stale maps...", command=self._stale_maps)
        tools_menu.add_separator()
        tools_menu.add_command(label="Recent activity", command=self._recent_activity)
        tools_menu.add_command(label="Diagnostics", command=self._show_diagnostics)
        tools_menu.add_command(label="Back up index", command=self._backup_index)
        menubar.add_cascade(label="Tools", menu=tools_menu)

        code_menu = tk.Menu(menubar, tearoff=0)
        code_menu.add_command(label="Show run command", command=self._run_command)
        code_menu.add_command(label="Generate code", command=self._generate_code)
        menubar.add_cascade(label="Code", menu=code_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="Why is my list empty?", command=self._show_keyring_help)
        help_menu.add_command(label="Security posture", command=self._show_security)
        help_menu.add_separator()
        help_menu.add_command(label="Check for updates...", command=self._check_updates)
        menubar.add_cascade(label="Help", menu=help_menu)

        self.config(menu=menubar)

    def _build_toolbar(self) -> None:
        """A thin toolbar with the most common, lowest-friction actions."""
        toolbar = ttk.Frame(self, padding=(16, 10), style="Hero.TFrame")
        toolbar.pack(fill="x")
        theme.key_mark(toolbar).pack(side="left", padx=(0, 10))
        ttk.Label(toolbar, text="Keynest", style="Brand.TLabel").pack(side="left")
        ttk.Label(toolbar, text="Secret workbench", style="Subtitle.TLabel").pack(side="left", padx=12)
        self.run_button = ttk.Button(
            toolbar, text="Copy run command", style="Hero.TButton", command=self.copy_run_command
        )
        self.run_button.pack(side="right")
        self.code_button = ttk.Button(toolbar, text="Generate code", style="Hero.TButton", command=self._generate_code)
        self.code_button.pack(side="right", padx=8)
        self.update_actions()

    def update_actions(self) -> None:
        """Enable map consumption commands for the open selection."""
        stored = self._current_map is not None and self.pending_create is None
        self.run_button.state(["!disabled" if stored else "disabled"])
        self.code_button.state(["!disabled" if stored or self._current_raw else "disabled"])

    def copy_run_command(self) -> None:
        """Copy a shell invocation containing the map path and no secret values."""
        if self._current_map is not None and self.pending_create is None:
            self.clipboard_clear()
            self.clipboard_append(codegen.bash_run(self._current_map).code)
            self._set_status("Copied run command for " + self._current_map.path)

    def save_shortcut(self, _event: tk.Event) -> str:
        """Save the current draft via the same path as the Save button."""
        if self._editor.dirty:
            self._editor.save()
        return "break"

    def confirm_leave(self) -> bool:
        """Resolve a draft before switching maps, changing storage, or quitting."""
        if not self._editor.dirty:
            return True
        choice = DraftDialog(self, "Unsaved changes").result
        if choice is None or (choice == "save" and not self._editor.save()):
            self._folder_panel.highlight(self._current_map.ref if self._current_map else None)
            return False
        if choice == "discard":
            self._current_map = None if self.pending_create else deepcopy(self._editor.saved)
            self.pending_create = None
            self._editor.load(self._current_map)
        return True

    def _build_repo_banner(self) -> None:
        """Show a dismissible banner when a repo was detected on launch."""
        self._repo_banner = ttk.Frame(self, padding=(8, 3))
        if self._repo_ctx is None:
            return
        ctx = self._repo_ctx
        slug = ctx.slug or ctx.root.name
        ttk.Button(self._repo_banner, text="Project dashboard…", command=self.open_project).pack(side="right", padx=6)
        ttk.Button(self._repo_banner, text="Use /default instead", command=self._disable_repo_default).pack(
            side="right"
        )
        ttk.Label(
            self._repo_banner,
            text=f"Project   {slug}    ·    /{ctx.default_folder}",
            style="Detail.TLabel",
            padding=(14, 6),
        ).pack(side="left")
        self._repo_banner.pack(fill="x")

    def open_project(self) -> None:
        """Open the dashboard for the detected checkout on the selected backend."""
        if self._repo_ctx is not None and self.confirm_leave():
            ProjectDialog(self, self._repo_ctx, self._backend_for(self._active_backend_id()), self._on_quick_saved)

    def _effective_default_folder(self) -> str:
        """The folder new maps default to: the repo folder, unless disabled."""
        if self._repo_default_active and self._repo_ctx is not None:
            return self._repo_ctx.default_folder
        return "default"

    def _new_map_default(self) -> None:
        """Create a new map in the effective default folder."""
        self._new_map(self._effective_default_folder())

    def _disable_repo_default(self) -> None:
        """Stop steering new secrets to the detected repo folder this session."""
        self._repo_default_active = False
        if hasattr(self, "_repo_banner"):
            self._repo_banner.pack_forget()
        self._set_status("Repo default disabled; new secrets go to /default.")
        self.refresh()

    # -- data refresh --------------------------------------------------------

    def refresh(self) -> None:
        """Reload folders and secret-map references from the active backend(s)."""
        folders: set[str] = {"default"}
        refs: list[SecretMapRef] = []
        for backend_id in self._backends_to_query():
            try:
                backend = self._backend_for(backend_id)
                for folder in backend.list_folders():
                    folders.add(folder)
                refs.extend(backend.list_secret_maps())
            except BackendError as exc:
                self._set_status(f"{backend_id}: {exc}")
        # Ensure the detected repo folder is visible even before any map exists
        # there, so the user can create the first secret in it.
        if self._repo_default_active and self._repo_ctx is not None:
            folders.add(self._repo_ctx.default_folder)
        raw = self._raw_credentials() if self._show_all_os_creds else []
        # On first load inside a repo, steer the selection to the repo folder.
        select = None
        if self._repo_preselect_pending and self._repo_ctx is not None:
            select = self._repo_ctx.default_folder
            self._repo_preselect_pending = False
        self._folder_panel.set_data(sorted(folders), refs, raw, select=select)
        if self._current_map:
            self._folder_panel.highlight(self._current_map.ref)
        self.update_actions()
        if not refs and not raw:
            self._set_status(
                "No secret maps found. Choose New map, File > Quick add password, or File > Paste .env. "
                "If you expected a map, see Help > Why is my list empty?"
            )
        elif raw:
            self._set_status(
                f"Showing {len(refs)} keynest map(s) and {len(raw)} other OS credential(s) (names only, read-only)."
            )

    def _raw_credentials(self) -> list[RawCredential]:
        """List non-keynest OS credentials, tolerating unsupported backends."""
        backend = self._backend_for("os-keyring")
        if not isinstance(backend, OsKeyringBackend):  # pragma: no cover - defensive
            return []
        try:
            return backend.list_raw_credentials()
        except BackendError as exc:
            self._set_status(f"os-keyring: {exc}")
            return []

    def _toggle_show_all_os_creds(self, show_all: bool) -> None:
        self._show_all_os_creds = show_all
        self.refresh()

    def _select_raw_credential(self, cred: RawCredential) -> None:
        """Show a read-only OS credential's identifiers; never read its value."""
        if not self.confirm_leave():
            return
        self._current_map = None
        self.pending_create = None
        self._current_raw = cred
        self.update_actions()
        user = cred.username or "(no username)"
        self._editor.load_readonly(
            title=cred.service,
            backend_label="os-keyring (read-only)",
            description=f"Non-keynest OS credential. Username: {user}",
            value_rows=[("value", "(opaque — not read; use Generate code)")],
        )
        self._set_status(
            f"OS credential — service: {cred.service}  |  username: {user}  "
            "(read-only; keynest does not manage or read this secret)"
        )

    def _folder_selected(self, folder: str | None) -> None:
        """React to a folder selection; show a summary for the OS-creds folder."""
        if self._current_map and folder == self._current_map.folder:
            self._folder_panel.highlight(self._current_map.ref)
            return
        if not self.confirm_leave():
            return
        self.pending_create = None
        self._current_map = None
        self._current_raw = None
        self._editor.load(None)
        self.update_actions()
        if folder == RAW_FOLDER:
            count = len(self._folder_panel.raw_credentials())
            self._current_map = None
            self._current_raw = None
            self._editor.load_readonly(
                title=RAW_FOLDER,
                backend_label="os-keyring (read-only)",
                description=(
                    f"{count} OS credential(s) created by other apps. "
                    "Select one to view its identifiers and generate access code. "
                    "keynest never reads their secret values."
                ),
            )

    def _change_backend_filter(self, backend_id: BackendId | None) -> None:
        if not self.confirm_leave():
            self._folder_panel.set_backend(self._backend_filter)
            return
        self.pending_create = self._current_map = None
        self._current_raw = None
        self._editor.load(None)
        self._backend_filter = backend_id
        self.refresh()

    # -- selection / save ----------------------------------------------------

    def _select_map(self, ref: SecretMapRef) -> None:
        if self._current_map and self._current_map.ref == ref and self._editor.dirty:
            return
        if not self.confirm_leave():
            return
        try:
            backend = self._backend_for(ref.backend)
            self._current_map = deepcopy(backend.get_secret_map(ref.folder, ref.name))
            self.pending_create = None
            self._current_raw = None
            self._editor.load(self._current_map)
            self.update_actions()
            self._folder_panel.highlight(ref)
            self._set_status(f"Loaded {ref.path}")
        except BackendError as exc:
            self._folder_panel.highlight(self._current_map.ref if self._current_map else None)
            messagebox.showerror("Load failed", str(exc))

    def _new_map(self, folder: str) -> None:
        name = simpledialog.askstring("New secret map", "Name:", parent=self)
        if not name or not self.confirm_leave():
            return
        backend_id = self._backend_filter or "os-keyring"
        new_map = SecretMap(backend=backend_id, folder=folder, name=name)
        self.pending_create = new_map
        self._current_map = new_map
        self._current_raw = None
        self._editor.load(new_map, new=True)
        self._folder_panel.highlight(None)
        self.update_actions()
        self._set_status(f"New map {new_map.path} (add keys, then Save)")

    def _active_backend_id(self) -> BackendId:
        """The backend to create new maps in (the filter, else OS keyring)."""
        return self._backend_filter or "os-keyring"

    def _on_quick_saved(self, ref: SecretMapRef) -> None:
        """Refresh and select a map produced by a quick dialog."""
        self.refresh()
        self._select_map(ref)

    def _target_folder(self) -> str:
        """Folder for new secrets: the selected real folder, else the default.

        The synthetic ``(os credentials)`` folder is read-only, so it never
        becomes a creation target.
        """
        selected = self._folder_panel.selected_folder()
        if selected and selected != RAW_FOLDER:
            return selected
        return self._effective_default_folder()

    def _quick_add_password(self) -> None:
        if not self.confirm_leave():
            return
        backend_id = self._active_backend_id()
        folder = self._target_folder()
        QuickAddPasswordDialog(self, self._backend_for(backend_id), backend_id, self._on_quick_saved, folder=folder)

    def _paste_env(self) -> None:
        if not self.confirm_leave():
            return
        backend_id = self._active_backend_id()
        folder = self._target_folder()
        PasteEnvDialog(
            self,
            self._backend_for(backend_id),
            backend_id,
            self._on_quick_saved,
            default_path=f"{folder}/pasted",
        )

    def _show_keyring_help(self) -> None:
        TextDialog(self, "Why is my list empty?", KEYRING_LISTING_NOTE)

    def _save_map(self, secret_map: SecretMap) -> bool:
        try:
            backend = self._backend_for(secret_map.backend)
            if self.pending_create is secret_map:
                backend.create_secret_map(secret_map)
                self.pending_create = None
            else:
                backend.put_secret_map(secret_map)
            self._set_status(f"Saved {secret_map.path}")
            self.refresh()
        except BackendError as exc:
            messagebox.showerror("Save failed", str(exc))
            return False
        return True

    def _delete_map(self, ref: SecretMapRef) -> None:
        if not messagebox.askyesno("Delete secret map", f"Delete {ref.path}? This cannot be undone."):
            return
        try:
            if self._current_map and self._current_map.ref == ref and not self.confirm_leave():
                return
            self._backend_for(ref.backend).delete_secret_map(ref.folder, ref.name)
            if self._current_map is not None and self._current_map.ref == ref:
                self._current_map = None
                self._editor.load(None)
            self._set_status(f"Deleted {ref.path}")
            self.refresh()
        except BackendError as exc:
            messagebox.showerror("Delete failed", str(exc))

    def _rename_map(self, ref: SecretMapRef) -> None:
        new_folder = simpledialog.askstring("Rename / move", "Folder:", initialvalue=ref.folder, parent=self)
        if new_folder is None:
            return
        new_name = simpledialog.askstring("Rename / move", "Name:", initialvalue=ref.name, parent=self)
        if not new_name:
            return
        new_ref = SecretMapRef(ref.backend, new_folder, new_name)
        if new_ref == ref or not self.confirm_leave():
            return
        try:
            self._backend_for(ref.backend).rename_secret_map(ref, new_ref)
            self._set_status(f"Renamed {ref.path} to {new_ref.path}")
            self.refresh()
            self._select_map(new_ref)
        except BackendError as exc:
            messagebox.showerror("Rename failed", str(exc))

    def _duplicate_map(self, ref: SecretMapRef) -> None:
        new_name = simpledialog.askstring(
            "Duplicate secret map", "New name:", initialvalue=f"{ref.name}-copy", parent=self
        )
        if not new_name or not self.confirm_leave():
            return
        try:
            backend = self._backend_for(ref.backend)
            source = backend.get_secret_map(ref.folder, ref.name)
            copy = maptools.duplicate_map(source, new_name)
            backend.create_secret_map(copy)
            self._set_status(f"Duplicated {ref.path} to {copy.path}")
            self.refresh()
            self._select_map(copy.ref)
        except BackendError as exc:
            messagebox.showerror("Duplicate failed", str(exc))

    # -- actions -------------------------------------------------------------

    def _require_current(self) -> SecretMap | None:
        if self._current_map is None:
            messagebox.showinfo("No selection", "Select or create a secret map first.")
        return self._current_map

    def _copy_value(self, key: str, value: str) -> None:
        self._clipboard.copy(value)
        self._set_status(f"Copied {key}; clears in {self._clipboard.clear_seconds}s. {CLIPBOARD_WARNING}")

    def _run_command(self) -> None:
        if (secret_map := self._require_current()) is None:
            return
        command = codegen.bash_run(secret_map).code
        TextDialog(
            self,
            "Run command with secrets",
            "Run from your terminal so secrets stay in the child process only:\n\n"
            f"    {command}\n\n"
            "This injects the map into the subprocess environment without writing\n"
            "secrets to disk or printing them.",
        )

    def _generate_code(self) -> None:
        # A raw OS credential has no keynest structure: emit raw-access snippets.
        if self._current_raw is not None:
            CodeViewerDialog(self, codegen.raw_snippets(self._current_raw))
            return
        if (secret_map := self._require_current()) is None:
            return
        CodeViewerDialog(self, codegen.all_snippets(secret_map))

    def _aws_policy(self) -> None:
        account = simpledialog.askstring("AWS IAM policy", "Account id:", parent=self) or "<account-id>"
        region = simpledialog.askstring("AWS IAM policy", "Region:", parent=self) or "<region>"
        folder = self._folder_panel.selected_folder()
        policy = generate_policy_json(region, account, folder=folder)
        TextDialog(self, "AWS IAM policy", policy, wrap=False)

    def _aws_wizard(self) -> None:
        AwsWizardDialog(self)

    def _import_env(self) -> None:
        if (secret_map := self._require_current()) is None:
            return
        path = filedialog.askopenfilename(title="Select .env file")
        if not path:
            return
        result = parse_dotenv_file(path)
        if result.warnings:
            messagebox.showwarning("Import warnings", "\n".join(result.warnings[:20]))
        conflicts = sorted(k for k, v in result.values.items() if k in secret_map.values and secret_map.values[k] != v)
        if conflicts and not messagebox.askyesno("Replace keys?", ", ".join(conflicts), default="no"):
            return
        quick.merge_values(secret_map, result.values, force=True)
        self._editor.refresh_rows()
        self._set_status(f"Imported {len(result.values)} key(s). Review, then Save.")

    def _export_env(self) -> None:
        if (secret_map := self._require_current()) is None:
            return
        proceed = messagebox.askyesno(
            "Export .env (less safe)",
            "Exporting writes plaintext secrets to disk.\n\n"
            "Prefer 'Run command with secrets' or 'Generate code'.\n\n"
            "Export anyway?",
            icon="warning",
            default="no",
        )
        if not proceed:
            return
        path = filedialog.asksaveasfilename(title="Export to .env", defaultextension=".env")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(serialize_dotenv(secret_map.values))
        self._set_status(f"Exported plaintext to {path}")

    def _run_path(self, secret_map: SecretMap) -> str:
        return f"{secret_map.folder}/{secret_map.name}"

    # -- Phase 5 report tools ------------------------------------------------

    def _lint_map(self) -> None:
        if (secret_map := self._require_current()) is None:
            return
        findings = maptools.lint_map(secret_map)
        if not findings:
            TextDialog(self, "Lint", f"{secret_map.path}: clean — no issues found.")
            return
        lines = [f"{f.key}: {f.message}" for f in findings]
        TextDialog(self, f"Lint — {secret_map.path}", "\n".join(lines))

    def _redacted_export(self) -> None:
        if (secret_map := self._require_current()) is None:
            return
        TextDialog(
            self,
            f"Redacted export — {secret_map.path}",
            maptools.export_redacted_json(secret_map),
            wrap=False,
        )

    def _diff_maps(self) -> None:
        if (left := self._require_current()) is None:
            return
        other = simpledialog.askstring("Diff maps", "Compare against (folder/name):", parent=self)
        if not other:
            return
        try:
            folder, name = parse_path(other)
            right = self._backend_for(left.backend).get_secret_map(folder, name)
        except (BackendError, ValueError) as exc:
            messagebox.showerror("Diff failed", str(exc))
            return
        diff = maptools.diff_maps(left, right)
        lines = [f"{left.path} -> {right.path}", ""]
        lines += [f"  + {k}" for k in diff.added]
        lines += [f"  - {k}" for k in diff.removed]
        lines += [f"  ~ {k}" for k in diff.changed]
        if not diff.has_changes:
            lines.append("  (identical keys and values)")
        TextDialog(self, "Diff maps", "\n".join(lines), wrap=False)

    def _stale_maps(self) -> None:
        days = simpledialog.askinteger(
            "Stale maps", "Staleness threshold (days):", initialvalue=90, minvalue=0, parent=self
        )
        if days is None:
            return
        index = IndexStore()
        lines = []
        for item in sorted(index.items(), key=lambda i: (i.folder, i.name)):
            if maptools.is_stale(item.updated_at, stale_days=days):
                age = maptools.age_in_days(item.updated_at)
                age_text = f"{age:.0f}d" if age is not None else "unknown"
                lines.append(f"/{item.folder}/{item.name}  (age: {age_text}, updated: {item.updated_at or 'never'})")
        body = "\n".join(lines) if lines else f"No maps older than {days} days."
        TextDialog(self, "Stale maps", body)

    def _recent_activity(self) -> None:
        events = AuditLog().events(limit=50)
        if not events:
            TextDialog(self, "Recent activity", "(no audit events)")
            return
        lines = [
            f"{e.timestamp}  {e.action:<12} /{e.folder}/{e.name}{(' ' + e.key) if e.key else ''}  [{e.backend}]"
            for e in events
        ]
        TextDialog(self, "Recent activity", "\n".join(lines), wrap=False)

    def _show_diagnostics(self) -> None:
        TextDialog(self, "Diagnostics", "\n".join(diagnostics.collect().as_lines()), wrap=False)

    def _backup_index(self) -> None:
        destination = IndexStore().backup()
        if destination is None:
            self._set_status("No index file to back up.")
            messagebox.showinfo("Back up index", "There is no index file to back up yet.")
            return
        self._set_status(f"Backed up index to {destination}")
        messagebox.showinfo("Back up index", f"Backed up index to:\n{destination}")

    def _health_check(self) -> None:
        lines = []
        for backend_id in ("os-keyring",):
            status = self._backend_for(backend_id).test_connection()
            marker = "OK" if status.ok else "FAIL"
            lines.append(f"[{marker}] {backend_id}: {status.detail}")
        TextDialog(self, "Health check", "\n".join(lines))

    def _show_security(self) -> None:
        TextDialog(self, "Security posture", SECURITY_NOTE)

    # -- updates ---------------------------------------------------------------

    def _show_startup_update_notice(self) -> None:
        """Surface a cached update notice in the status bar (cache-only, no network)."""
        try:
            notice = cached_notice()
        except Exception:  # pylint: disable=broad-exception-caught
            return
        if notice:
            self._set_status(notice.splitlines()[0])

    def _check_updates(self) -> None:
        """Check PyPI for keynest updates without blocking the Tk mainloop."""
        self._set_status("Checking for updates...")
        result: list[str] = []

        def worker() -> None:
            try:
                result.append(fresh_notice())
            except Exception as exc:  # pylint: disable=broad-exception-caught
                result.append(f"[warn] update check failed: {exc}")

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()

        def poll() -> None:
            if thread.is_alive():
                self.after(200, poll)
                return
            text = result[0] if result else ""
            self._set_status(text.splitlines()[0] if text else "keynest is up to date.")
            TextDialog(self, "Check for updates", text or "keynest is up to date.")

        self.after(200, poll)

    def _open_credential_manager(self) -> None:
        """Open the Windows Credential Manager UI (Windows only)."""
        try:
            # Popen, not run(): rundll32 stays alive until the Credential
            # Manager dialog is closed, and waiting here freezes the Tk mainloop.
            system_root = PureWindowsPath(os.environ.get("SYSTEMROOT", r"C:\Windows"))
            rundll32 = str(system_root / "System32" / "rundll32.exe")
            subprocess.Popen([rundll32, "keymgr.dll,KRShowKeyMgr"])  # pylint: disable=consider-using-with  # nosec B603
        except OSError as exc:
            messagebox.showerror("Credential Manager", f"Could not open Credential Manager:\n{exc}")

    # -- misc ----------------------------------------------------------------

    def _set_status(self, text: str) -> None:
        self._status.configure(text=text)

    def _quit(self) -> None:
        if self.confirm_leave():
            self._clipboard.clear_now()
            self.destroy()


def run() -> None:
    """Launch the keynest GUI."""
    app = MainWindow()
    app.mainloop()
