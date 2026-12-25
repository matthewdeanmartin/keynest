"""Project dashboard for a single checkout, backed by the same actions as the CLI."""

from __future__ import annotations

import subprocess  # nosec B404
import tkinter as tk
from collections.abc import Callable
from tkinter import messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

from keynest.backends.base import BackendError, SecretBackend
from keynest.model import SecretMapRef
from keynest.services import adoption, repo_context
from keynest.services.project import Project
from keynest.ui.geometry import center_window

__all__ = ["ProjectDialog"]


class ProjectDialog(tk.Toplevel):
    """Inspect readiness, adopt one dotenv file and review named tasks."""

    def __init__(
        self,
        parent: tk.Tk,
        ctx: repo_context.RepoContext,
        backend: SecretBackend,
        on_saved: Callable[[SecretMapRef], None],
    ) -> None:
        """Open on the current repository without scanning files or launching code."""
        super().__init__(parent)
        self.title("Keynest • Project")
        center_window(self, 760, 540)
        self.ctx = ctx
        self.backend = backend
        self.on_saved = on_saved
        self.map_name = tk.StringVar(self, ctx.default_map or "dev")
        self.source = tk.StringVar(self)
        self.task = tk.StringVar(self)
        body = ttk.Frame(self, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=ctx.root.name, font=("", 14, "bold")).pack(anchor="w")
        ttk.Label(body, text=f"{ctx.root}   •   {backend.backend_id}").pack(anchor="w")
        top = ttk.Frame(body)
        top.pack(fill="x", pady=8)
        ttk.Label(top, text="Map").pack(side="left")
        ttk.Entry(top, textvariable=self.map_name, width=18).pack(side="left", padx=6)
        ttk.Button(top, text="Check", command=lambda: self.invoke_action(self.check)).pack(side="left")
        ttk.Button(top, text="Set up…", command=lambda: self.invoke_action(self.setup)).pack(side="left", padx=4)
        self.tasks = ttk.Combobox(top, textvariable=self.task, state="readonly", width=16)
        self.tasks.pack(side="left", padx=6)
        ttk.Button(top, text="Review task…", command=lambda: self.invoke_action(self.launch)).pack(side="left")
        self.report = ScrolledText(body, wrap="word", height=12, width=60, padx=10, pady=10, state="disabled")
        self.report.pack(fill="both", expand=True)
        bottom = ttk.Frame(body)
        bottom.pack(fill="x", pady=(10, 0))
        ttk.Button(bottom, text="Find .env files", command=lambda: self.invoke_action(self.scan)).pack(side="left")
        self.files = ttk.Combobox(bottom, textvariable=self.source, state="readonly")
        self.files.pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(bottom, text="Adopt…", command=lambda: self.invoke_action(self.import_file)).pack(side="left")
        ttk.Button(bottom, text="Close", command=self.destroy).pack(side="left", padx=(8, 0))
        self.grab_set()
        self.invoke_action(self.check)

    def display(self, text: str) -> None:
        """Replace the read-only report."""
        self.report.configure(state="normal")
        self.report.delete("1.0", "end")
        self.report.insert("1.0", text)
        self.report.configure(state="disabled")

    def invoke_action(self, action: Callable[[Project], None]) -> None:
        """Read settings afresh at each explicit user action."""
        try:
            project = Project.open(self.ctx, self.backend, self.map_name.get())
            action(project)
        except (OSError, ValueError, BackendError) as exc:
            self.display(str(exc))

    def check(self, project: Project) -> None:
        """Refresh task choices and explain missing requirements."""
        contract = project.contract
        choices = list(contract.tasks) if contract else []
        self.tasks.configure(values=choices)
        if self.task.get() not in choices:
            self.task.set(choices[0] if choices else "")
        if not contract or not (contract.keys or contract.tasks):
            self.display("Find .env files to adopt a project, or add requirements to your project settings.")
            return
        self.display(contract.report(project.load()) + "\n\nTasks: " + (", ".join(choices) or "(none)"))

    def setup(self, project: Project) -> None:
        """Prompt with masking and write once after collecting all repairs."""
        target = project.setup(
            lambda prompt: simpledialog.askstring(
                f"Set up /{project.folder}/{project.name}", prompt, parent=self, show="*"
            )
        )
        if target.values:
            self.on_saved(target.ref)
        self.check(project)

    def scan(self, project: Project) -> None:
        """List possible sources without importing any of them."""
        sources = adoption.discover(project.root)
        choices = [item.path for item in sources if not item.template and item.parsed is not None]
        self.files.configure(values=choices)
        self.source.set(choices[0] if len(choices) == 1 else "")
        self.display(adoption.inventory(project.root, sources))

    def import_file(self, project: Project) -> None:
        """Review a selected source before storing it. Conflicts require CLI resolution."""
        source = next((s for s in adoption.discover(project.root) if s.path == self.source.get()), None)
        if source is None:
            raise ValueError("Find .env files and select one source first.")
        values = source.select()
        target = project.load()
        plan = "Keep existing project settings." if project.contract else "Create .keynest with the key names."
        if not messagebox.askyesno(
            "Adopt file",
            f"{source.path!r} → {target.path} ({target.backend})\n"
            f"{', '.join(sorted(values))}\n{plan}\nKeep the original file. Proceed?",
            parent=self,
            default="no",
        ):
            return
        message = adoption.adopt(project.root, project.backend, target, source, project.contract)
        self.on_saved(target.ref)
        self.display(message)

    def launch(self, project: Project) -> None:
        """Require review every time, then wait asynchronously for the exit status."""
        launch = project.prepare(self.task.get())
        if messagebox.askyesno("Trust this project and run?", launch.preview(), parent=self, default="no"):
            child = launch.start()
            self.display(f"Running {self.task.get()} (PID {child.pid}). Closing this window leaves it running.")
            self.after(300, self.poll_child, child)

    def poll_child(self, child: subprocess.Popen[bytes]) -> None:
        """Keep Tk responsive while a task runs."""
        if child.poll() is None:
            self.after(300, self.poll_child, child)
        else:
            self.display(f"Process {child.pid} exited with status {child.returncode}.")
