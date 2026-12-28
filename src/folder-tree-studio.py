# -*- coding: utf-8 -*-
"""フォルダ階層の tree 出力と tree からのフォルダ作成を行う GUI。"""
from __future__ import annotations

import ntpath
import os
import re
import stat
import tempfile
import traceback
import tkinter as tk
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Iterable, List, Optional, Sequence

APP_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = APP_DIR / "output"
DEFAULT_TREE_FILE = DEFAULT_OUTPUT_DIR / "folder_tree.txt"
PREVIEW_INITIAL_ROWS = 12
EXPORT_LOG_INITIAL_ROWS = 5
CREATE_LOG_INITIAL_ROWS = 15
TEXT_MIN_ROWS = 1


# tree の罫線に使う文字列
_BRANCH = "├─ "
_LAST = "└─ "
_PIPE = "│  "
_SPACE = "   "
_ROOT_ESCAPE = "./"
_TREE_PREFIX = re.compile(rf"((?:{re.escape(_PIPE)}|{re.escape(_SPACE)})*)(?:{re.escape(_BRANCH)}|{re.escape(_LAST)})")
_FOLDER_SUFFIXES = ("/", "\\")


@dataclass(frozen=True)
class TreeOptions:
    max_depth: Optional[int] = None
    exclude_hidden: bool = False
    excludes: Sequence[str] = ()
    include_root: bool = True


def _should_exclude(path: Path, root: Path, opts: TreeOptions, attributes: int) -> bool:
    """
    除外条件:
      - exclude_hidden が True の場合: Windows 属性 or 先頭 '.' を除外
      - excludes (glob) に一致するディレクトリ名/相対パスは除外
    """
    name = path.name

    if opts.exclude_hidden:
        # dot 始まりは OS を問わず hidden 扱い
        if name.startswith("."):
            return True
        # Windows の hidden/system 属性
        if attributes & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM):
            return True

    if opts.excludes:
        rel = path.relative_to(root).as_posix()  # glob しやすいよう / 区切り
        # どちらにも合うように「名前」「相対パス」両方で判定
        for pat in opts.excludes:
            pat = pat.strip()
            if not pat:
                continue
            # "foo" と書かれたら "foo" / "foo/**" の両方を除外したいことが多いので緩めに判定
            if name == pat or rel == pat or rel.startswith(pat.rstrip("/") + "/"):
                return True
            # glob での一致も許可
            if Path(rel).match(pat) or Path(name).match(pat):
                return True

    return False


def _iter_child_dirs(dir_path: Path, root: Path, opts: TreeOptions) -> List[Path]:
    """
    子ディレクトリを列挙してソートして返す（フォルダのみ）。
    """
    children: List[Path] = []
    for p in dir_path.iterdir():
        info = p.lstat()
        attributes = getattr(info, "st_file_attributes", 0)
        if (stat.S_ISDIR(info.st_mode)
                and not attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                and not _should_exclude(p, root, opts, attributes)):
            children.append(p)

    # OS によらず安定するよう小文字比較でソート
    children.sort(key=lambda x: x.name.lower())
    return children


def generate_tree_lines(root_dir: str | Path, opts: Optional[TreeOptions] = None) -> List[str]:
    """
    root_dir を起点にフォルダ階層を tree 形式のテキスト行として返す（改行なし）。

    出力は parse_tree() で読み取れる形式:
        Root/
        ├─ A/
        │  └─ B/
        └─ C/
    """
    opts = opts or TreeOptions()
    root = Path(root_dir).resolve()

    if not root.exists():
        raise FileNotFoundError(f"指定ディレクトリが存在しません: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"指定パスはディレクトリではありません: {root}")

    lines: List[str] = []

    if opts.include_root:
        root_name = root.name
        if root_name:
            _validate_folder_name(root_name)
            if _TREE_PREFIX.match(root_name):
                root_name = _ROOT_ESCAPE + root_name
            lines.append(f"{root_name}/")
        else:
            lines.append(_ROOT_ESCAPE)

    # include_root=True のとき: 直下を depth 1 とする
    # include_root=False のとき: root 自体が無いので、直下を depth 1 と同じ扱い
    pending = [(root, "", 0, True)]
    while pending:
        current, prefix, depth_from_root, is_last = pending.pop()
        if depth_from_root > 0:
            connector = _LAST if is_last else _BRANCH
            _validate_folder_name(current.name)
            lines.append(f"{prefix}{connector}{current.name}/")
            prefix += _SPACE if is_last else _PIPE

        if opts.max_depth is not None and depth_from_root >= opts.max_depth:
            continue

        children = _iter_child_dirs(current, root, opts)
        last_index = len(children) - 1
        for index in range(last_index, -1, -1):
            pending.append((children[index], prefix, depth_from_root + 1, index == last_index))

    return lines


def write_tree_file(output_path: str | Path, text: str) -> Path:
    out = Path(output_path).resolve()
    if out.exists() and not out.is_file():
        raise OSError(f"通常のファイルではありません: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=out.parent, delete=False)
    try:
        with temporary:
            temporary.write(text)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary.name, out)
    except BaseException:
        Path(temporary.name).unlink(missing_ok=True)
        raise
    return out


def output_dialog_directory(directory: Path = DEFAULT_OUTPUT_DIR) -> str:
    if directory.is_dir():
        return str(directory)
    if DEFAULT_OUTPUT_DIR.is_dir():
        return str(DEFAULT_OUTPUT_DIR)
    return str(APP_DIR)


def _validate_folder_name(name: str) -> None:
    if (not name or name in (".", "..") or "/" in name or "\\" in name
            or "\x00" in name or "\r" in name or "\n" in name or PureWindowsPath(name).drive):
        raise ValueError(f"フォルダ名として使用できません: {name!r}")
    if os.name == "nt" and ntpath.isreserved(name):
        raise ValueError(f"Windows のフォルダ名として使用できません: {name!r}")


def parse_tree(lines: Iterable[str]) -> List[str]:
    """末尾の / または \\ がある行だけをフォルダとして読み取る。"""
    stack: List[str] = []
    paths: List[str] = []
    has_root = False
    seen_entry = False
    for line_number, raw in enumerate(lines, 1):
        line = raw.rstrip(" \t\r\n")
        if not line.strip() or not line.replace(_PIPE[0], "").strip():
            continue
        if not seen_entry and line == _ROOT_ESCAPE:
            seen_entry = True
            continue
        match = _TREE_PREFIX.match(line)
        is_folder = line.endswith(_FOLDER_SUFFIXES)
        if match:
            depth = len(match.group(1)) // len(_SPACE) + int(has_root)
            name = line[match.end():]
        elif not seen_entry:
            depth = 0
            has_root = is_folder
            name = line.removeprefix(_ROOT_ESCAPE)
        else:
            raise ValueError(f"{line_number} 行目: tree の行頭形式が正しくありません。")
        seen_entry = True
        if depth > len(stack):
            raise ValueError(f"{line_number} 行目: 親フォルダが存在しません。")
        del stack[depth:]
        if not is_folder:
            continue
        name = name[:-1]
        try:
            _validate_folder_name(name)
        except ValueError as exc:
            raise ValueError(f"{line_number} 行目: {exc}") from exc
        stack.append(name)
        paths.append(os.path.join(*stack))
    return paths


def _directory_parts(rel_paths: Iterable[str]) -> list[tuple[str, ...]]:
    targets = []
    for rel in rel_paths:
        relative = Path(rel)
        if relative.is_absolute() or relative.anchor or not relative.parts:
            raise ValueError(f"相対パスではありません: {rel}")
        for name in relative.parts:
            _validate_folder_name(name)
        targets.append(relative.parts)
    return targets


class PosixDirectories:
    def __init__(self) -> None:
        self.flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    @contextmanager
    def open(self, parent, name: str, create: bool = False):
        created = False
        if create:
            try:
                os.mkdir(name, dir_fd=parent)
            except FileExistsError:
                pass
            else:
                created = True
        try:
            fd = os.open(name, self.flags, dir_fd=parent)
        except NotADirectoryError as exc:
            raise ValueError(f"通常のフォルダではありません: {name}") from exc
        try:
            yield fd, created
        finally:
            os.close(fd)


class WindowsDirectories:
    FILE_READ_ATTRIBUTES = 0x80
    FILE_TRAVERSE = 0x20
    SYNCHRONIZE = 0x100000
    FILE_SHARE_READ = 1
    FILE_SHARE_WRITE = 2
    FILE_OPEN = 1
    FILE_OPEN_IF = 3
    FILE_CREATED = 2
    FILE_DIRECTORY_FILE = 1
    FILE_SYNCHRONOUS_IO_NONALERT = 0x20
    FILE_OPEN_REPARSE_POINT = 0x00200000
    OBJ_CASE_INSENSITIVE = 0x40
    OBJ_DONT_REPARSE = 0x1000
    FILE_ATTRIBUTE_TAG_INFO = 9
    ERROR_FILE_NOT_FOUND = 2
    ERROR_PATH_NOT_FOUND = 3
    UTF16_CODE_UNIT_BYTES = 2
    UNICODE_STRING_MAX_BYTES = 0xFFFF

    def __init__(self) -> None:
        import ctypes as c
        from ctypes import wintypes as w

        class UnicodeString(c.Structure):
            _fields_ = [("Length", w.USHORT), ("MaximumLength", w.USHORT), ("Buffer", w.LPWSTR)]

        class ObjectAttributes(c.Structure):
            _fields_ = [("Length", w.ULONG), ("RootDirectory", w.HANDLE),
                        ("ObjectName", c.POINTER(UnicodeString)), ("Attributes", w.ULONG),
                        ("SecurityDescriptor", c.c_void_p), ("SecurityQualityOfService", c.c_void_p)]

        class IoStatusBlock(c.Structure):
            _fields_ = [("StatusOrPointer", c.c_void_p), ("Information", c.c_size_t)]

        class AttributeTagInfo(c.Structure):
            _fields_ = [("FileAttributes", w.DWORD), ("ReparseTag", w.DWORD)]

        self.c, self.w = c, w
        self.UnicodeString, self.ObjectAttributes = UnicodeString, ObjectAttributes
        self.IoStatusBlock, self.AttributeTagInfo = IoStatusBlock, AttributeTagInfo
        ntdll = c.WinDLL("ntdll")
        kernel = c.WinDLL("kernel32", use_last_error=True)
        self.nt_create = ntdll.NtCreateFile
        self.nt_create.argtypes = [c.POINTER(w.HANDLE), w.ULONG, c.POINTER(ObjectAttributes),
                                   c.POINTER(IoStatusBlock), c.c_void_p, w.ULONG, w.ULONG,
                                   w.ULONG, w.ULONG, c.c_void_p, w.ULONG]
        self.nt_create.restype = w.LONG
        self.to_error = ntdll.RtlNtStatusToDosError
        self.to_error.argtypes = [w.LONG]
        self.to_error.restype = w.ULONG
        self.attributes = kernel.GetFileInformationByHandleEx
        self.attributes.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
        self.attributes.restype = w.BOOL
        self.close = kernel.CloseHandle
        self.close.argtypes = [w.HANDLE]
        self.close.restype = w.BOOL

    def _open(self, parent, name: str, disposition: int):
        c, w = self.c, self.w
        if parent is None:
            if name.startswith("\\\\?\\"):
                name = "\\??\\" + name.removeprefix("\\\\?\\")
            elif name.startswith("\\\\.\\"):
                raise ValueError(f"デバイスパスは作成先に使用できません: {name}")
            elif name.startswith("\\\\"):
                name = "\\??\\UNC\\" + name.removeprefix("\\\\")
            else:
                name = "\\??\\" + name
        encoded = name.encode("utf-16-le")
        capacity = len(encoded) + self.UTF16_CODE_UNIT_BYTES
        if capacity > self.UNICODE_STRING_MAX_BYTES:
            raise ValueError("フォルダ名が長すぎます。")
        buffer = c.create_unicode_buffer(name, capacity // self.UTF16_CODE_UNIT_BYTES)
        unicode = self.UnicodeString(len(encoded), capacity, c.cast(buffer, w.LPWSTR))
        flags = self.OBJ_CASE_INSENSITIVE
        if parent is not None:
            flags |= self.OBJ_DONT_REPARSE
        attributes = self.ObjectAttributes(c.sizeof(self.ObjectAttributes), parent, c.pointer(unicode), flags, None, None)
        handle, status = w.HANDLE(), self.IoStatusBlock()
        options = self.FILE_SYNCHRONOUS_IO_NONALERT
        if disposition == self.FILE_OPEN_IF:
            options |= self.FILE_DIRECTORY_FILE
        else:
            options |= self.FILE_OPEN_REPARSE_POINT
        result = self.nt_create(c.byref(handle), self.FILE_READ_ATTRIBUTES | self.FILE_TRAVERSE | self.SYNCHRONIZE,
                                c.byref(attributes), c.byref(status), None, 0,
                                self.FILE_SHARE_READ | self.FILE_SHARE_WRITE, disposition, options, None, 0)
        if result < 0:
            error = self.to_error(result)
            if error in (self.ERROR_FILE_NOT_FOUND, self.ERROR_PATH_NOT_FOUND):
                raise FileNotFoundError(name)
            raise c.WinError(error)
        return handle, status.Information == self.FILE_CREATED

    @contextmanager
    def open(self, parent, name: str, create: bool = False):
        disposition = self.FILE_OPEN_IF if create else self.FILE_OPEN
        handle, created = self._open(parent, name, disposition)
        try:
            info = self.AttributeTagInfo()
            if not self.attributes(handle, self.FILE_ATTRIBUTE_TAG_INFO, self.c.byref(info), self.c.sizeof(info)):
                raise self.c.WinError(self.c.get_last_error())
            if (not info.FileAttributes & stat.FILE_ATTRIBUTE_DIRECTORY
                    or info.FileAttributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise ValueError(f"通常のフォルダではありません: {name}")
            yield handle, created
        finally:
            self.close(handle)


def create_folders(base_dir: str | Path, rel_paths: Iterable[str], log: Callable[[str], None]) -> tuple[int, int]:
    base_text = os.fspath(base_dir)
    if os.name == "nt" and base_text.startswith("\\\\?\\"):
        if "/" in base_text or any(name in (".", "..") for name in base_text.split("\\")):
            raise ValueError(f"拡張パスに相対指定は使用できません: {base_text}")
    base = Path(base_text)
    if not base.is_absolute():
        if base.drive and not base.root:
            base = Path(os.path.abspath(base.drive)).joinpath(*base.parts[1:])
        else:
            base = Path.cwd() / base
    targets = _directory_parts(rel_paths)
    directories = WindowsDirectories() if os.name == "nt" else PosixDirectories()
    created_count = existing_count = 0
    with ExitStack() as base_handles:
        root, _ = base_handles.enter_context(directories.open(None, base.anchor))
        ancestors = [root]
        base_parts = []
        for name in base.parts[1:]:
            if name == "..":
                if base_parts:
                    base_parts.pop()
                    ancestors.pop()
                continue
            _validate_folder_name(name)
            handle, _ = base_handles.enter_context(directories.open(ancestors[-1], name))
            ancestors.append(handle)
            base_parts.append(name)
        base_handle = ancestors[-1]
        base = Path(base.anchor, *base_parts)
        for parts in targets:
            with ExitStack() as handles:
                parent = base_handle
                for name in parts:
                    try:
                        parent, _ = handles.enter_context(directories.open(parent, name))
                    except FileNotFoundError:
                        break
        for parts in targets:
            with ExitStack() as handles:
                parent = base_handle
                for index, name in enumerate(parts, 1):
                    parent, created = handles.enter_context(directories.open(parent, name, create=True))
                    target = base.joinpath(*parts[:index])
                    if created:
                        created_count += 1
                        log(f"Created: {target}")
                    elif index == len(parts):
                        existing_count += 1
                        log(f"Exists: {target}")
    return created_count, existing_count


class ScrollText(tk.Text):
    def __init__(self, master: tk.Misc, **options) -> None:
        self.frame = tk.Frame(master)
        super().__init__(self.frame, **options)
        vertical = ttk.Scrollbar(self.frame, orient=tk.VERTICAL, command=self.yview)
        self.configure(yscrollcommand=vertical.set)
        self.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        if options.get("wrap") == tk.NONE:
            horizontal = ttk.Scrollbar(self.frame, orient=tk.HORIZONTAL, command=self.xview)
            self.configure(xscrollcommand=horizontal.set)
            horizontal.grid(row=1, column=0, sticky="ew")
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(0, weight=1)

    def append_log(self, message: str) -> None:
        self.configure(state=tk.NORMAL)
        self.insert(tk.END, message + "\n")
        self.see(tk.END)
        self.configure(state=tk.DISABLED)

    def clear_log(self) -> None:
        self.configure(state=tk.NORMAL)
        self.delete("1.0", tk.END)
        self.configure(state=tk.DISABLED)


class AdaptiveRow(tk.Frame):
    def __init__(self, master: tk.Misc, *, stack_when_narrow: bool = False) -> None:
        super().__init__(master)
        self.stack_when_narrow = stack_when_narrow
        self.items = []
        self.arrangement = None

    def add(self, widget: tk.Widget, *, padx: int = 0, stretch: bool = False, end: bool = False) -> None:
        self.items.append((widget, padx, stretch, end))
        self._arrange((tuple(range(len(self.items))),))

    def preferred_width(self) -> int:
        return sum(widget.winfo_reqwidth() + 2 * padx for widget, padx, _, _ in self.items)

    def adapt(self, width: int) -> bool:
        if self.stack_when_narrow and self.preferred_width() > width:
            rows = tuple((index,) for index in range(len(self.items)))
        else:
            rows_list = [[]]
            used = 0
            for index, (widget, padx, _, _) in enumerate(self.items):
                required = widget.winfo_reqwidth() + 2 * padx
                if rows_list[-1] and used + required > width:
                    rows_list.append([])
                    used = 0
                rows_list[-1].append(index)
                used += required
            rows = tuple(tuple(row) for row in rows_list)
        return self._arrange(rows)

    def _arrange(self, rows) -> bool:
        if rows == self.arrangement:
            return False
        self.arrangement = rows
        columns = max(map(len, rows))
        for column in range(len(self.items)):
            self.columnconfigure(column, weight=0)
        for row, indices in enumerate(rows):
            for column, index in enumerate(indices):
                widget, padx, stretch, end = self.items[index]
                span = columns - column if column == len(indices) - 1 else 1
                widget.grid(row=row, column=column, columnspan=span, padx=padx,
                            sticky="ew" if stretch else "e" if end else "w")
                if stretch or end:
                    self.columnconfigure(column, weight=1)
        return True


class ScrollableTab(ttk.Frame):
    """通常は画面に合わせて伸縮し、収まらない場合だけ外側をスクロールする。"""
    def __init__(self, master: tk.Misc, page_type: type[tk.Frame]) -> None:
        super().__init__(master)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        self.vertical = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self.canvas.yview)
        self.horizontal = ttk.Scrollbar(self, orient=tk.HORIZONTAL, command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.vertical.set, xscrollcommand=self.horizontal.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.page = page_type(self.canvas)
        self.item = self.canvas.create_window(0, 0, window=self.page, anchor="nw")
        self.page.update_idletasks()
        self.canvas.configure(width=self.page.winfo_reqwidth(), height=self.page.winfo_reqheight())
        for widget in self._descendants(self.page):
            if isinstance(widget, tk.Text):
                widget.configure(width=1, height=TEXT_MIN_ROWS)
            widget.bind("<Configure>", self._schedule_resize, add="+")
            widget.bind("<FocusIn>", self._focus_in, add="+")
        self._resize_pending = False
        self._viewport_size = None
        self._focus_pending = False
        self.bind("<Configure>", self._schedule_resize)
        self.page.bind("<Configure>", self._schedule_resize)
        self.canvas.bind("<Configure>", self._schedule_resize)
        self.bind("<Map>", self._schedule_resize)
        self.bind("<<ThemeChanged>>", self._schedule_resize)

    @staticmethod
    def _descendants(widget: tk.Misc):
        for child in widget.winfo_children():
            yield child
            yield from ScrollableTab._descendants(child)

    def _schedule_resize(self, event=None) -> None:
        if not self._resize_pending:
            self._resize_pending = True
            self.after_idle(self._resize)
        if event is not None and event.widget != self.page:
            focused = self._focused_child()
            if focused is not None and (event.widget == self.canvas or event.widget == focused
                    or str(focused).startswith(str(event.widget) + ".")):
                self._schedule_focus()

    def _resize(self) -> None:
        self._resize_pending = False
        width, height = self.winfo_width(), self.winfo_height()
        if self.page.adapt_layout(width, height):
            self._schedule_resize()
            return
        required_width, required_height = self.page.winfo_reqwidth(), self.page.winfo_reqheight()
        vertical_width = self.vertical.winfo_reqwidth()
        horizontal_height = self.horizontal.winfo_reqheight()
        need_x = required_width > width
        need_y = required_height > height
        need_x = need_x or (need_y and required_width > width - vertical_width)
        need_y = need_y or (need_x and required_height > height - horizontal_height)
        if need_x:
            self.horizontal.grid(row=1, column=0, sticky="ew")
        else:
            self.horizontal.grid_remove()
            self.canvas.xview_moveto(0)
        if need_y:
            self.vertical.grid(row=0, column=1, sticky="ns")
        else:
            self.vertical.grid_remove()
            self.canvas.yview_moveto(0)
        content_width = max(required_width, width - (vertical_width if need_y else 0))
        content_height = max(required_height, height - (horizontal_height if need_x else 0))
        self.canvas.itemconfigure(self.item, width=content_width, height=content_height)
        self.canvas.configure(scrollregion=(0, 0, content_width, content_height))
        if self._viewport_size != (width, height):
            self._viewport_size = (width, height)
            self._schedule_focus()

    def _focused_child(self):
        focused = self.focus_get() or self.focus_lastfor()
        if focused is not None and str(focused).startswith(str(self.page) + "."):
            return focused
        return None

    def _focus_in(self, event) -> None:
        self._schedule_focus()

    def _schedule_focus(self) -> None:
        if not self._focus_pending:
            self._focus_pending = True
            self.after_idle(self._show_focused)

    def _show_focused(self) -> None:
        self._focus_pending = False
        widget = self._focused_child()
        if widget is None or not widget.winfo_ismapped():
            return
        region = self.canvas.cget("scrollregion")
        if not region:
            return
        x0, y0, x1, y1 = map(float, region.split())
        for origin, extent, start, size, view, move in (
            (self.canvas.canvasx(0), self.canvas.winfo_width(),
             widget.winfo_rootx() - self.canvas.winfo_rootx(), widget.winfo_width(),
             x1 - x0, self.canvas.xview_moveto),
            (self.canvas.canvasy(0), self.canvas.winfo_height(),
             widget.winfo_rooty() - self.canvas.winfo_rooty(), widget.winfo_height(),
             y1 - y0, self.canvas.yview_moveto),
        ):
            if view <= extent:
                continue
            if start < 0 or size > extent:
                move((origin + start) / view)
            elif start + size > extent:
                move((origin + start + size - extent) / view)


class CreateTreeGUI(tk.Frame):
    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master)

        # 状態
        self.target_dir_var = tk.StringVar(value=os.getcwd())
        self.preview_generated = False
        self.output_file_var = tk.StringVar(
            value=str(DEFAULT_TREE_FILE)
        )
        self.max_depth_var = tk.StringVar(value="")
        self.exclude_hidden_var = tk.BooleanVar(value=True)
        self.excludes_var = tk.StringVar(value="__pycache__; .git; node_modules")
        self.include_root_var = tk.BooleanVar(value=True)

        self._build_widgets()

    # -----------------------------
    # UI
    # -----------------------------
    def _build_widgets(self) -> None:
        self.layout = tk.Frame(self)
        self.layout.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        self.controls = frm = tk.Frame(self.layout)
        self.results = tk.Frame(self.layout)
        self.side_by_side = False
        self.controls.grid(row=0, column=0, sticky="new")
        self.results.grid(row=1, column=0, sticky="nsew")
        self.layout.columnconfigure(0, weight=1)
        self.layout.rowconfigure(1, weight=1)

        # 対象ディレクトリ
        row0 = AdaptiveRow(frm, stack_when_narrow=True)
        row0.pack(fill=tk.X, pady=2)
        row0.add(tk.Label(row0, text="対象ディレクトリ:"))
        row0.add(tk.Entry(row0, textvariable=self.target_dir_var, width=1), padx=6, stretch=True)
        row0.add(tk.Button(row0, text="参照...", command=self._browse_target_dir))

        # 出力ファイル
        row1 = AdaptiveRow(frm, stack_when_narrow=True)
        row1.pack(fill=tk.X, pady=2)
        row1.add(tk.Label(row1, text="出力ファイル:"))
        row1.add(tk.Entry(row1, textvariable=self.output_file_var, width=1), padx=6, stretch=True)
        row1.add(tk.Button(row1, text="保存先...", command=self._browse_output_file))

        # オプション
        self.options_frame = opt = tk.LabelFrame(frm, text="オプション")
        opt.pack(fill=tk.X, pady=8)

        r2 = AdaptiveRow(opt)
        r2.pack(fill=tk.X, pady=2, padx=6)
        r2.add(tk.Label(r2, text="最大深さ:"))
        r2.add(tk.Entry(r2, width=6, textvariable=self.max_depth_var), padx=6)
        r2.add(tk.Label(r2, text="（空欄=無制限、1=直下まで）"))

        r3 = AdaptiveRow(opt)
        r3.pack(fill=tk.X, pady=2, padx=6)
        r3.add(tk.Checkbutton(r3, text="隠しフォルダを除外", variable=self.exclude_hidden_var))
        r3.add(tk.Checkbutton(r3, text="ルート行（Root/）を含める", variable=self.include_root_var), padx=14)

        r4 = AdaptiveRow(opt, stack_when_narrow=True)
        r4.pack(fill=tk.X, pady=2, padx=6)
        r4.add(tk.Label(r4, text="除外（; 区切り）:"))
        r4.add(tk.Entry(r4, textvariable=self.excludes_var, width=1), padx=6, stretch=True)

        # ボタン
        btns = AdaptiveRow(frm)
        btns.pack(fill=tk.X, pady=6)
        btns.add(tk.Button(btns, text="プレビュー生成", command=self._generate_preview))
        btns.add(tk.Button(btns, text="保存", command=self._save_to_file), padx=6)
        btns.add(tk.Button(btns, text="クリップボードにコピー", command=self._copy_to_clipboard), padx=6)
        btns.add(tk.Button(btns, text="クリア", command=self._clear_preview), end=True)
        self.control_rows = (row0, row1, btns)
        self.option_rows = (r2, r3, r4)

        # プレビュー
        pv = tk.LabelFrame(self.results, text="プレビュー")
        pv.pack(fill=tk.BOTH, expand=True, pady=6)
        # self.text = scrolledtext.ScrolledText(pv, wrap=tk.NONE, font=("Noto Sans Mono", 10))  #　Noto Sans Mono が表示されない。「日本語グリフを持つ等幅フォント」が必要なようだ。
        self.text = ScrollText(pv, wrap=tk.NONE, height=PREVIEW_INITIAL_ROWS)
        self.text.frame.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        log_frame = tk.LabelFrame(self.results, text="ログ")
        log_frame.pack(fill=tk.BOTH, expand=True, pady=6)
        self.log_text = ScrollText(log_frame, height=EXPORT_LOG_INITIAL_ROWS, state=tk.DISABLED)
        self.log_text.frame.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        self._append_log(
            "対象ディレクトリを選び、「プレビュー生成」→「保存」で tree を出力します。保存・コピーは表示中の内容を使用します。設定変更後は再生成してください。"
        )

    def adapt_layout(self, width: int, height: int) -> bool:
        horizontal_padding = self.winfo_pixels(self.layout.pack_info()["padx"]) * 2
        vertical_padding = self.winfo_pixels(self.layout.pack_info()["pady"]) * 2
        option_padding = max(row.winfo_pixels(row.pack_info()["padx"]) * 2 for row in self.option_rows)
        option_chrome = self.options_frame.winfo_reqwidth() - max(
            row.winfo_reqwidth() + option_padding for row in self.option_rows)
        option_overhead = option_padding + max(0, option_chrome)
        controls_width = max(*(row.preferred_width() for row in self.control_rows),
                             max(row.preferred_width() for row in self.option_rows) + option_overhead)
        controls_height = self.controls.winfo_reqheight()
        results_width = self.results.winfo_reqwidth()
        results_height = self.results.winfo_reqheight()
        side_by_side = (height < controls_height + results_height + vertical_padding
                        and width >= controls_width + results_width + horizontal_padding)
        available = controls_width if side_by_side else width - horizontal_padding
        changed = False
        for row in self.control_rows:
            changed = row.adapt(available) or changed
        for row in self.option_rows:
            changed = row.adapt(available - option_overhead) or changed
        if side_by_side == self.side_by_side:
            return changed
        self.side_by_side = side_by_side
        if side_by_side:
            self.controls.grid_configure(row=0, column=0, sticky="new")
            self.results.grid_configure(row=0, column=1, sticky="nsew")
            self.layout.columnconfigure(0, weight=0)
            self.layout.columnconfigure(1, weight=1)
            self.layout.rowconfigure(0, weight=1)
            self.layout.rowconfigure(1, weight=0)
        else:
            self.results.grid_configure(row=1, column=0, sticky="nsew")
            self.layout.columnconfigure(0, weight=1)
            self.layout.columnconfigure(1, weight=0)
            self.layout.rowconfigure(0, weight=0)
            self.layout.rowconfigure(1, weight=1)
        return True

    # -----------------------------
    # helpers
    # -----------------------------
    def _append_log(self, msg: str) -> None:
        self.log_text.append_log(msg)

    def _clear_preview(self) -> None:
        self.text.delete("1.0", tk.END)
        self.preview_generated = False
        self.text.edit_modified(False)
        self.log_text.clear_log()

    def _browse_target_dir(self) -> None:
        d = filedialog.askdirectory(initialdir=self.target_dir_var.get() or os.getcwd())
        if d:
            self.target_dir_var.set(d)

    def _browse_output_file(self) -> None:
        output_path = Path(self.output_file_var.get() or DEFAULT_TREE_FILE)
        path = filedialog.asksaveasfilename(
            defaultextension=".txt",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
            initialfile=output_path.name,
            initialdir=output_dialog_directory(output_path.parent),
        )
        if path:
            self.output_file_var.set(path)

    def _get_options(self) -> TreeOptions:
        # max_depth は空欄なら None
        md_raw = (self.max_depth_var.get() or "").strip()
        max_depth = None
        if md_raw:
            try:
                max_depth = int(md_raw)
                if max_depth <= 0:
                    raise ValueError()
            except ValueError:
                raise ValueError("最大深さは 1 以上の整数、または空欄にしてください。")

        excludes = []
        raw = self.excludes_var.get() or ""
        for part in raw.replace(",", ";").split(";"):
            part = part.strip()
            if part:
                excludes.append(part)

        return TreeOptions(
            max_depth=max_depth,
            exclude_hidden=bool(self.exclude_hidden_var.get()),
            excludes=excludes,
            include_root=bool(self.include_root_var.get()),
        )

    def _generate_preview(self) -> None:
        self._clear_preview()
        target = self.target_dir_var.get()
        if not target:
            messagebox.showerror("エラー", "対象ディレクトリを指定してください。")
            return

        try:
            opts = self._get_options()
            lines = generate_tree_lines(target, opts)
            self.text.insert(tk.END, "\n".join(lines) + ("\n" if lines else ""))
            self.preview_generated = True
            self._append_log(f"---\nプレビュー生成完了（{len(lines)} 行）\n---\n保存・コピーは表示中の内容を使用します。設定変更後は再生成してください。")
        except Exception as e:
            self._append_log("エラーが発生しました。詳細:")
            self._append_log(traceback.format_exc())
            messagebox.showerror("エラー", f"エラーが発生しました:\n{e}")

    def _preview_text(self) -> str:
        return self.text.get("1.0", "end-1c")

    def _has_preview(self) -> bool:
        return self.preview_generated or bool(self.text.edit_modified())

    def _save_to_file(self) -> None:
        out = self.output_file_var.get()
        if not out:
            messagebox.showerror("エラー", "出力ファイルを指定してください。")
            return
        if not self._has_preview():
            self._generate_preview()
            if not self.preview_generated:
                return
        try:
            out_path = write_tree_file(out, self._preview_text())
            self._append_log(f"保存しました: {out_path}")
            messagebox.showinfo("完了", f"保存しました:\n{out_path}")
        except Exception as e:
            self._append_log("エラーが発生しました。詳細:")
            self._append_log(traceback.format_exc())
            messagebox.showerror("エラー", f"エラーが発生しました:\n{e}")

    def _copy_to_clipboard(self) -> None:
        text = self._preview_text()
        if not self._has_preview():
            messagebox.showwarning(
                "注意", "コピーする内容がありません。先にプレビューを生成してください。"
            )
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self._append_log("クリップボードにコピーしました。")


class FolderTreeGUI(tk.Frame):
    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master)

        # 入力値を保持する変数
        self.tree_file_var = tk.StringVar()
        self.base_dir_var = tk.StringVar(value=str(DEFAULT_OUTPUT_DIR))

        self._build_widgets()

    # -----------------------------
    # 画面レイアウト
    # -----------------------------
    def _build_widgets(self) -> None:
        self.root_frame = root_frame = tk.Frame(self, padx=10, pady=10)
        root_frame.pack(fill="both", expand=True)

        # tree ファイル
        label_tree = tk.Label(root_frame, text="tree ファイル:")
        label_tree.grid(row=0, column=0, sticky="w")
        entry_tree = tk.Entry(root_frame, textvariable=self.tree_file_var, width=1)
        entry_tree.grid(row=0, column=1, sticky="we", padx=5)
        browse_tree = tk.Button(root_frame, text="参照...", command=self.browse_tree_file)
        browse_tree.grid(row=0, column=2, padx=5)

        # ベースディレクトリ
        label_base = tk.Label(root_frame, text="ベースディレクトリ:")
        label_base.grid(row=1, column=0, sticky="w", pady=(5, 0))
        entry_base = tk.Entry(root_frame, textvariable=self.base_dir_var, width=1)
        entry_base.grid(row=1, column=1, sticky="we", padx=5, pady=(5, 0))
        browse_base = tk.Button(root_frame, text="参照...", command=self.browse_base_dir)
        browse_base.grid(row=1, column=2, padx=5, pady=(5, 0))

        # 実行ボタン
        self.create_button = tk.Button(root_frame, text="フォルダ作成", command=self.run_create)
        self.create_button.grid(row=2, column=0, columnspan=3, pady=(10, 5))

        # ログ表示
        self.log_label = tk.Label(root_frame, text="ログ:")
        self.log_label.grid(row=3, column=0, sticky="nw")
        self.log_text = ScrollText(
            root_frame, height=CREATE_LOG_INITIAL_ROWS, state="disabled"
        )
        self.log_text.frame.grid(row=3, column=1, columnspan=2, sticky="nsew", padx=5)

        # リサイズ時の伸縮設定
        root_frame.columnconfigure(1, weight=1)
        root_frame.rowconfigure(3, weight=1)

        self.path_fields = ((label_tree, entry_tree, browse_tree), (label_base, entry_base, browse_base))
        self.compact_layout = False

    def adapt_layout(self, width: int, height: int) -> bool:
        frame = self.root_frame
        horizontal_padding = frame.winfo_pixels(frame.cget("padx")) * 2
        columns = zip(*self.path_fields)
        preferred = sum(max(widget.winfo_reqwidth() + 2 * widget.winfo_pixels(widget.grid_info()["padx"])
                            for widget in column) for column in columns)
        compact = width < preferred + horizontal_padding
        if compact == self.compact_layout:
            return False
        self.compact_layout = compact
        frame.rowconfigure(3, weight=0)
        frame.rowconfigure(8, weight=0)
        frame.columnconfigure(1, weight=0 if compact else 1)
        frame.columnconfigure(0, weight=1 if compact else 0)
        for index, (label, entry, browse) in enumerate(self.path_fields):
            if compact:
                row = index * 3
                label.grid_configure(row=row, column=0, columnspan=3)
                entry.grid_configure(row=row + 1, column=0, columnspan=3)
                browse.grid_configure(row=row + 2, column=0, columnspan=3, sticky="w")
            else:
                for column, widget in enumerate((label, entry, browse)):
                    widget.grid_configure(row=index, column=column, columnspan=1,
                                          sticky="w" if column == 0 else "we" if column == 1 else "")
        self.create_button.grid_configure(row=6 if compact else 2)
        self.log_label.grid_configure(row=7 if compact else 3)
        self.log_text.frame.grid_configure(row=8 if compact else 3, column=0 if compact else 1,
                                           columnspan=3 if compact else 2)
        frame.rowconfigure(8 if compact else 3, weight=1)
        return True

    # -----------------------------
    # イベントハンドラ
    # -----------------------------
    def browse_tree_file(self) -> None:
        path = filedialog.askopenfilename(
            title="tree ファイルを選択",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
            initialdir=output_dialog_directory(),
        )
        if path:
            self.tree_file_var.set(path)

    def browse_base_dir(self) -> None:
        path = filedialog.askdirectory(
            title="ベースディレクトリを選択",
            initialdir=output_dialog_directory(Path(self.base_dir_var.get() or DEFAULT_OUTPUT_DIR)),
            mustexist=True,
        )
        if path:
            self.base_dir_var.set(path)

    def append_log(self, message: str) -> None:
        self.log_text.append_log(message)

    def run_create(self) -> None:
        tree_file = self.tree_file_var.get()
        base_dir = self.base_dir_var.get()

        # 入力チェック
        if not tree_file:
            messagebox.showwarning("入力エラー", "tree ファイルを指定してください。")
            return
        if not os.path.exists(tree_file):
            messagebox.showerror(
                "エラー", f"tree ファイルが見つかりません:\n{tree_file}"
            )
            return

        if not base_dir:
            messagebox.showwarning(
                "入力エラー", "ベースディレクトリを指定してください。"
            )
            return
        try:
            # tree ファイル読み込み
            with open(tree_file, encoding="utf-8") as f:
                lines = f.readlines()

            rel_paths = parse_tree(lines)
            if Path(os.path.abspath(base_dir)) == DEFAULT_OUTPUT_DIR:
                DEFAULT_OUTPUT_DIR.mkdir(exist_ok=True)
            created_count, existing_count = create_folders(base_dir, rel_paths, self.append_log)

            self.append_log(f"フォルダ作成が完了しました。\n新規作成：{created_count} 件\n既存：{existing_count} 件\n処理対象：{created_count + existing_count} 件")
            messagebox.showinfo("完了", "フォルダ作成が完了しました。")

        except Exception as e:
            # 詳細なスタックトレースをログに表示
            self.append_log("エラーが発生しました。詳細:")
            self.append_log(traceback.format_exc())
            messagebox.showerror("エラー", f"エラーが発生しました:\n{e}")


class FolderTreeStudio(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.withdraw()
        self.title("Folder Tree Studio")
        notebook = ttk.Notebook(self)
        notebook.pack(fill=tk.BOTH, expand=True)
        notebook.add(ScrollableTab(notebook, CreateTreeGUI), text="tree 出力")
        notebook.add(ScrollableTab(notebook, FolderTreeGUI), text="フォルダ作成")
        notebook.enable_traversal()
        self.update_idletasks()
        max_width, max_height = self.maxsize()
        width = min(self.winfo_reqwidth(), max_width)
        height = min(self.winfo_reqheight(), max_height)
        self.geometry(f"{width}x{height}")
        self.deiconify()


def main() -> None:
    FolderTreeStudio().mainloop()


if __name__ == "__main__":
    main()
