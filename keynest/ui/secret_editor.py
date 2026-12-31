"""Middle panel: edit the selected secret map and its key/value grid."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from tkinter import messagebox, simpledialog, ttk

from keynest.model import SecretMap, key_warning
from keynest.services import value_tools

MASK = "•" * 8  # eight bullet characters


class SecretEditor(ttk.Frame):
    """Displays and edits one :class:`~keynest.model.SecretMap`."""

    def __init__(
        self,
        parent: tk.Misc,
        on_save: Callable[[SecretMap], bool | None],
        on_copy_value: Callable[[str, str], None],
    ) -> None:
        """Create the editor.

        Args:
            parent: Parent widget.
            on_save: Callback invoked with the edited map when the user saves.
            on_copy_value: Callback ``(key, value)`` for per-row copy.
        """
        super().__init__(parent, padding=(18, 12))
        self.saved: SecretMap | None = None
        self.new = False
        self._on_save = on_save
        self._on_copy_value = on_copy_value
        self._map: SecretMap | None = None
        self._revealed: set[str] = set()
        # When True, the panel shows a non-keynest (read-only) view: mutation
        # actions are inert and nothing is persisted.
        self._readonly = False

        header = ttk.Frame(self)
        header.pack(fill="x")
        self._title = ttk.Label(header, text="(no secret map selected)", style="Title.TLabel")
        self._title.pack(side="left")
        self._backend_label = ttk.Label(header, text="", style="Detail.TLabel")
        self._backend_label.pack(side="right")

        meta = ttk.Frame(self)
        meta.pack(fill="x", pady=(12, 8))
        ttk.Label(meta, text="Description").grid(row=0, column=0, sticky="w")
        self._desc_var = tk.StringVar()
        self.description = ttk.Entry(meta, textvariable=self._desc_var)
        self.description.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=2)
        ttk.Label(meta, text="Tags").grid(row=1, column=0, sticky="w")
        self._tags_var = tk.StringVar()
        self.tags = ttk.Entry(meta, textvariable=self._tags_var)
        self.tags.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=2)
        meta.columnconfigure(1, weight=1)

        tools = ttk.Frame(self)
        tools.pack(fill="x", pady=(6, 4))
        self.key_count = ttk.Label(tools, text="Keys", style="Section.TLabel")
        self.key_count.pack(side="left")
        self.key_actions = ttk.Menubutton(tools, text="Key actions", takefocus=True)
        menu = tk.Menu(self.key_actions, tearoff=False)
        for label, command in (
            ("Edit value", self._edit_value),
            ("Rename key", self._rename_key),
            ("Reveal / hide", self._toggle_reveal),
            ("Copy value", self._copy_value),
            ("Generate value", self._generate_value),
            ("Delete key", self._delete_key),
        ):
            menu.add_command(label=label, command=command)
        self.key_actions.configure(menu=menu)
        self.key_actions.pack(side="right")
        self.add_button = ttk.Button(tools, text="Add key", command=self._add_key)
        self.add_button.pack(side="right", padx=6)

        grid = ttk.Frame(self)
        grid.pack(fill="both", expand=True)
        self._tree = ttk.Treeview(
            grid, columns=("key", "value", "kind"), show="headings", height=6, selectmode="browse"
        )
        for column, label, width in (("key", "Key name", 205), ("value", "Value", 150), ("kind", "Kind", 76)):
            self._tree.heading(column, text=label, anchor="w")
            self._tree.column(column, width=width, minwidth=50, anchor="w")
        scroll = ttk.Scrollbar(grid, orient="vertical", command=self._tree.yview)
        self._tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self._tree.pack(fill="both", expand=True)
        self._tree.tag_configure("alternate", background="#f3f6f7")
        self._tree.bind("<Double-1>", lambda _e: self._toggle_reveal())
        self._tree.bind("<Return>", lambda _e: self._edit_value())
        self._tree.bind("<<TreeviewSelect>>", lambda _e: self.update_state())

        footer = ttk.Frame(self)
        footer.pack(fill="x", pady=(10, 0))
        self.state_label = ttk.Label(footer, style="State.TLabel")
        self.state_label.pack(side="left")
        self.save_button = ttk.Button(footer, text="Save map", style="Primary.TButton", command=self.save)
        self.save_button.pack(side="right")
        for variable in (self._desc_var, self._tags_var):
            variable.trace_add("write", lambda *_args: self.update_state())
        self.update_state()

    @property
    def dirty(self) -> bool:
        """Return whether the editable draft differs from the saved map."""
        if self._map is None or self.saved is None:
            return False
        draft = replace(self._map, description=self._desc_var.get().strip(), tags=self.tag_values())
        return self.new or draft != self.saved

    def tag_values(self) -> list[str]:
        """Read the comma-separated tag field."""
        return [tag.strip() for tag in self._tags_var.get().split(",") if tag.strip()]

    def update_state(self) -> None:
        """Keep available commands and the save state aligned with the selection."""
        editable = self._map is not None
        self.add_button.state(["!disabled" if editable else "disabled"])
        local_metadata = self._map is not None and self._map.backend == "os-keyring"
        for widget in (self.description, self.tags):
            widget.state(["!disabled" if local_metadata else "disabled"])
        self.key_actions.state(["!disabled" if editable and self._selected_key() else "disabled"])
        self.save_button.state(["!disabled" if self.dirty else "disabled"])
        state = "Unsaved changes" if self.dirty else "Saved"
        self.state_label.configure(text=state if editable else ("Read-only" if self._readonly else ""))
        self.key_count.configure(text=f"Keys ({len(self._map.values)})" if self._map else "Keys")

    def load(self, secret_map: SecretMap | None, *, new: bool = False) -> None:
        """Display ``secret_map`` (or clear the panel when ``None``)."""
        self.new = new
        self.saved = deepcopy(secret_map)
        self._map = secret_map
        self._readonly = False
        self._revealed.clear()
        if secret_map is None:
            self._title.configure(text="(no secret map selected)")
            self._backend_label.configure(text="")
            self._desc_var.set("")
            self._tags_var.set("")
            self.refresh_rows()
            return
        self._title.configure(text=secret_map.path)
        self._backend_label.configure(text=secret_map.backend)
        self._desc_var.set(secret_map.description)
        self._tags_var.set(", ".join(secret_map.tags))
        self.refresh_rows()

    def load_readonly(
        self,
        title: str,
        backend_label: str,
        description: str,
        value_rows: list[tuple[str, str]] | None = None,
    ) -> None:
        """Display a read-only, non-keynest view (e.g. a raw OS credential).

        Mutation actions (Add/Edit/Rename/Delete/Generate/Save) become inert and
        nothing is persisted. ``value_rows`` are shown verbatim as ``(key,
        shown)`` pairs and are never masked or fetched on the panel's behalf.

        Args:
            title: Heading text (e.g. the credential's service).
            backend_label: Right-aligned label (e.g. ``"os-keyring (read-only)"``).
            description: Free text shown in the description field.
            value_rows: Optional ``(label, shown_value)`` rows to display.
        """
        self.saved = None
        self.new = False
        self._map = None
        self._readonly = True
        self._revealed.clear()
        self._title.configure(text=title)
        self._backend_label.configure(text=backend_label)
        self._desc_var.set(description)
        self._tags_var.set("")
        self._tree.delete(*self._tree.get_children())
        for key, shown in value_rows or []:
            self._tree.insert("", "end", iid=key, values=(key, shown, "opaque"))

    # -- internals -----------------------------------------------------------

    def refresh_rows(self) -> None:
        """Redraw the draft with masked values and preserve the selected key."""
        selected = self._selected_key()
        self._tree.delete(*self._tree.get_children())
        self.update_state()
        if self._map is None:
            return
        for index, key in enumerate(self._map.keys):
            raw = self._map.values[key]
            shown = str(raw) if key in self._revealed else MASK
            kind = "config" if not self._map.is_secret_key(key) else "secret"
            self._tree.insert("", "end", iid=key, values=(key, shown, kind), tags=("alternate",) if index % 2 else ())
        if selected and self._tree.exists(selected):
            self._tree.selection_set(selected)
        self.update_state()

    def _selected_key(self) -> str | None:
        selection = self._tree.selection()
        return selection[0] if selection else None

    def _require_map(self) -> SecretMap | None:
        if self._readonly:
            messagebox.showinfo(
                "Read-only",
                "This is a non-keynest OS credential. keynest can show its "
                "identifiers and generate access code, but cannot edit it.",
            )
            return None
        if self._map is None:
            messagebox.showinfo("No selection", "Select or create a secret map first.")
        return self._map

    def _add_key(self) -> None:
        if (secret_map := self._require_map()) is None:
            return
        key = simpledialog.askstring("Add key", "Key name:", parent=self)
        if not key:
            return
        warning = key_warning(key)
        if warning and not messagebox.askyesno("Key name warning", f"{warning}\n\nAdd anyway?"):
            return
        if key in secret_map.values:
            messagebox.showinfo("Existing key", "Use Edit value to change this key.")
            return
        value = simpledialog.askstring("Add key", f"Value for {key}:", parent=self, show="*")
        if value is None:
            return
        secret_map.values[key] = value
        self.refresh_rows()

    def _edit_value(self) -> None:
        if (secret_map := self._require_map()) is None:
            return
        key = self._selected_key()
        if key is None:
            return
        current = str(secret_map.values.get(key, ""))
        new = simpledialog.askstring("Edit value", f"Value for {key}:", initialvalue=current, parent=self, show="*")
        if new is not None:
            secret_map.values[key] = new
            self.refresh_rows()

    def _rename_key(self) -> None:
        if (secret_map := self._require_map()) is None:
            return
        key = self._selected_key()
        if key is None:
            return
        new = simpledialog.askstring("Rename key", "New key name:", initialvalue=key, parent=self)
        if not new or new == key:
            return
        if new in secret_map.values:
            messagebox.showinfo("Existing key", "Choose an unused key name.")
            return
        self._revealed.discard(key)
        secret_map.non_secret_keys = [new if old == key else old for old in secret_map.non_secret_keys]
        secret_map.values[new] = secret_map.values.pop(key)
        self.refresh_rows()

    def _delete_key(self) -> None:
        if (secret_map := self._require_map()) is None:
            return
        key = self._selected_key()
        if key is None:
            return
        if messagebox.askyesno("Delete key", f"Delete key {key!r}?"):
            self._revealed.discard(key)
            secret_map.non_secret_keys = [item for item in secret_map.non_secret_keys if item != key]
            secret_map.values.pop(key, None)
            self.refresh_rows()

    def _toggle_reveal(self) -> None:
        key = self._selected_key()
        if key is None or self._map is None:
            return
        if key in self._revealed:
            self._revealed.discard(key)
        else:
            self._revealed.add(key)
        self.refresh_rows()

    def _copy_value(self) -> None:
        if (secret_map := self._require_map()) is None:
            return
        key = self._selected_key()
        if key is None:
            return
        self._on_copy_value(key, str(secret_map.values.get(key, "")))

    def _generate_value(self) -> None:
        if (secret_map := self._require_map()) is None:
            return
        key = self._selected_key()
        if key is None:
            messagebox.showinfo("Generate", "Select a key to fill with a generated value.")
            return
        secret_map.values[key] = value_tools.generate_password()
        self._revealed.discard(key)
        self.refresh_rows()

    def save(self) -> bool:
        """Persist the draft and advance its baseline only after a successful write."""
        if (secret_map := self._require_map()) is None:
            return False
        secret_map.description = self._desc_var.get().strip()
        secret_map.tags = self.tag_values()
        if self._on_save(secret_map) is False:
            return False
        self.saved = deepcopy(secret_map)
        self.new = False
        self.update_state()
        return True
