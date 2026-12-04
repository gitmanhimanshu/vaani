"""Windows UI Automation screen reader for the PC client.

Reads the foreground window depth-first with time and element limits and maps
visible elements into the exact JSON format expected by server/saathi/screen.py.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Callable

from .config import PcConfig, load_pc_config

log = logging.getLogger("pc_client.screen_reader")

SPARSE_HINT_ELEMENT = {
    "id": 0,
    "text": "(this window shows little to automation; try keyboard shortcuts)",
}

CLICKABLE_TYPES = {
    "ButtonControl", "MenuItemControl", "ListItemControl", "TabItemControl",
    "HyperlinkControl", "TreeItemControl", "CheckBoxControl", "RadioButtonControl",
    "SplitButtonControl",
    "Button", "MenuItem", "ListItem", "TabItem", "Hyperlink", "TreeItem",
    "CheckBox", "RadioButton", "SplitButton",
}

EDIT_TYPES = {"EditControl", "Edit"}
COMBO_OR_DOC_TYPES = {"ComboBoxControl", "ComboBox", "DocumentControl", "Document"}
TEXT_TYPES = {"TextControl", "Text", "ImageControl", "Image", "StatusBarControl", "StatusBar"}

CONTAINER_TYPES = {
    "WindowControl", "Window", "PaneControl", "Pane", "GroupControl", "Group",
    "CustomControl", "Custom", "ToolBarControl", "ToolBar", "MenuBarControl",
    "MenuBar", "MenuControl", "Menu", "TitleBarControl", "TitleBar",
    "ScrollBarControl", "ScrollBar", "SeparatorControl", "Separator",
    "TableControl", "Table", "TreeControl", "Tree", "ListControl", "List",
    "TabControl", "Tab", "DataGridControl", "DataGrid", "HeaderControl",
    "Header", "AppBarControl", "AppBar",
}

_dpi_initialized = False


def enable_dpi_awareness() -> None:
    """Ensure UI Automation bounds and mouse clicks share physical pixel coordinates."""
    global _dpi_initialized
    if _dpi_initialized or os.name != "nt":
        return
    _dpi_initialized = True
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _process_info_nt(pid: int) -> tuple[str, bool]:
    """Return (exe_stem, elevated_access_denied) for a Windows PID."""
    if os.name != "nt" or not pid:
        return "", False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    ERROR_ACCESS_DENIED = 5
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        err = ctypes.get_last_error() or kernel32.GetLastError()
        return "", err == ERROR_ACCESS_DENIED
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = ctypes.c_ulong(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            path = buf.value
            name = os.path.basename(path)
            if name.lower().endswith(".exe"):
                name = name[:-4]
            return name, False
    finally:
        kernel32.CloseHandle(handle)
    return "", False


def is_process_elevated(pid: int) -> bool:
    """Best-effort check whether target PID is elevated while we are not."""
    if os.name != "nt" or not pid:
        return False
    _, access_denied = _process_info_nt(pid)
    if access_denied:
        return True
    try:
        advapi32 = ctypes.windll.advapi32
        kernel32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        TOKEN_QUERY = 0x0008
        TokenElevation = 20
        h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h_proc:
            return False
        try:
            h_tok = ctypes.c_void_p()
            if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(h_tok)):
                return ctypes.get_last_error() == 5
            try:
                elev = ctypes.c_uint(0)
                ret_len = ctypes.c_ulong(0)
                ok = advapi32.GetTokenInformation(
                    h_tok, TokenElevation, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)
                )
                if not ok:
                    return False
                target_elevated = bool(elev.value)
            finally:
                kernel32.CloseHandle(h_tok)
        finally:
            kernel32.CloseHandle(h_proc)
        if not target_elevated:
            return False
        # Check if our own process is elevated too; if both are, UIA works normally.
        return not bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _clean_str(val: Any) -> str:
    if not val:
        return ""
    return " ".join(str(val).split()).strip()


def _safe_attr(obj: Any, name: str, default: Any = None) -> Any:
    try:
        return getattr(obj, name)
    except Exception:
        return default


def _get_pattern(ctrl: Any, pattern_name: str) -> Any:
    """Fetch a UIA pattern either from a uiautomation Control or a fake test double."""
    if hasattr(ctrl, "get_pattern"):
        try:
            return ctrl.get_pattern(pattern_name)
        except Exception:
            return None
    try:
        import uiautomation as auto

        pid = getattr(auto.PatternId, pattern_name, None)
        if pid is not None and hasattr(ctrl, "GetPattern"):
            return ctrl.GetPattern(pid)
    except Exception:
        pass
    getter = getattr(ctrl, f"Get{pattern_name}", None)
    if callable(getter):
        try:
            return getter()
        except Exception:
            return None
    return None


def _bounds_tuple(ctrl: Any) -> tuple[int, int, int, int] | None:
    rect = _safe_attr(ctrl, "BoundingRectangle", None)
    if rect is None:
        return None
    try:
        if isinstance(rect, tuple) and len(rect) == 4:
            l, t, r, b = (int(v) for v in rect)
        else:
            l = int(rect.left)
            t = int(rect.top)
            r = int(rect.right)
            b = int(rect.bottom)
        if r <= l or b <= t:
            return None
        return l, t, r, b
    except Exception:
        return None


def _read_value(ctrl: Any, ctype: str) -> tuple[str, bool, bool]:
    """Return (text_value, has_value_pattern, is_read_only)."""
    vp = _get_pattern(ctrl, "ValuePattern")
    if vp is not None:
        try:
            ro = bool(_safe_attr(vp, "IsReadOnly", False))
            val = _clean_str(_safe_attr(vp, "Value", ""))
            return val, True, ro
        except Exception:
            pass
    if ctype in EDIT_TYPES or ctype in COMBO_OR_DOC_TYPES:
        tp = _get_pattern(ctrl, "TextPattern")
        if tp is not None:
            try:
                doc_range = tp.DocumentRange
                if doc_range is not None:
                    val = _clean_str(doc_range.GetText(400))
                    return val, False, False
            except Exception:
                pass
    return "", False, False


def _collect_child_text(ctrl: Any, max_depth: int = 2, max_parts: int = 3) -> str:
    parts: list[str] = []

    def walk(node: Any, depth: int) -> None:
        if depth > max_depth or len(parts) >= max_parts:
            return
        try:
            children = node.GetChildren()
        except Exception:
            return
        for ch in children:
            if len(parts) >= max_parts:
                return
            name = _clean_str(_safe_attr(ch, "Name", ""))
            if name and name not in parts:
                parts.append(name)
            walk(ch, depth + 1)

    walk(ctrl, 1)
    return " | ".join(parts)


@dataclass
class ElementRef:
    """Reference to a UI element captured on the most recent screen read."""

    control: Any
    bounds: tuple[int, int, int, int]
    data: dict[str, Any]


def build_screen(
    root: Any,
    app: str = "",
    title: str = "",
    max_elements: int = 150,
    timeout: float = 1.5,
    max_depth: int = 35,
    note: str = "",
) -> tuple[dict[str, Any], dict[int, ElementRef]]:
    """Walk a UI Automation tree (real or fake) and build the Saathi screen JSON."""
    if root is None:
        screen = {
            "app": app,
            "title": title,
            "elements": [dict(SPARSE_HINT_ELEMENT)],
        }
        if note:
            screen["note"] = note
        return screen, {}

    deadline = time.monotonic() + max(0.1, timeout)
    max_candidates = max_elements * 5
    candidates: list[tuple[int, bool, dict[str, Any], Any, tuple[int, int, int, int]]] = []
    interactive_count = 0

    def walk(node: Any, depth: int, in_doc: bool) -> None:
        nonlocal interactive_count
        if depth > max_depth or len(candidates) >= max_candidates:
            return
        if interactive_count >= max_elements * 2 or time.monotonic() >= deadline:
            return
        if bool(_safe_attr(node, "IsOffscreen", False)):
            return

        ctype = _clean_str(_safe_attr(node, "ControlTypeName", ""))
        now_in_doc = in_doc or (ctype in ("DocumentControl", "Document"))
        bounds = _bounds_tuple(node)
        is_root = depth == 0

        if not is_root and bounds is not None:
            is_pwd = bool(_safe_attr(node, "IsPassword", False))
            name = _clean_str(_safe_attr(node, "Name", ""))
            help_text = _clean_str(_safe_attr(node, "HelpText", ""))
            auto_id = _clean_str(_safe_attr(node, "AutomationId", ""))

            val_str, has_vp, vp_ro = ("", False, False) if is_pwd else _read_value(node, ctype)
            has_text_edit = _get_pattern(node, "TextEditPattern") is not None
            is_edit = (
                (ctype in EDIT_TYPES and not vp_ro)
                or (ctype in COMBO_OR_DOC_TYPES and ((has_vp and not vp_ro) or (not has_vp and has_text_edit)))
                or has_text_edit
            )

            invoke_p = _get_pattern(node, "InvokePattern")
            toggle_p = _get_pattern(node, "TogglePattern")
            select_p = _get_pattern(node, "SelectionItemPattern")

            is_click = (
                ctype in CLICKABLE_TYPES
                or invoke_p is not None
                or toggle_p is not None
                or select_p is not None
            )

            checked: bool | None = None
            if toggle_p is not None:
                state = _safe_attr(toggle_p, "ToggleState", None)
                if state == 1:
                    checked = True
                elif state == 0:
                    checked = False

            is_selected = False
            if select_p is not None:
                is_selected = bool(_safe_attr(select_p, "IsSelected", False))

            is_interactive = is_edit or is_click
            is_container = ctype in CONTAINER_TYPES

            text = ""
            desc = ""
            if is_pwd:
                text = name[:400]
            elif val_str:
                text = val_str[:400]
                if name and name.lower() != text.lower():
                    desc = name[:80]
            else:
                text = name[:400]

            if help_text and help_text.lower() != text.lower() and not desc:
                desc = help_text[:80]

            if is_interactive and not text and not desc:
                child_text = _collect_child_text(node)
                if child_text:
                    text = child_text[:400]

            should_emit = is_interactive or (not is_container and bool(text or desc))
            if should_emit:
                item: dict[str, Any] = {}
                if text:
                    item["text"] = text
                if desc:
                    item["desc"] = desc
                if is_click:
                    item["click"] = True
                if is_edit:
                    item["edit"] = True
                if is_pwd:
                    item["pwd"] = True
                if checked is not None:
                    item["checked"] = checked
                if is_selected:
                    item["selected"] = True
                if auto_id and not name and not text:
                    item["res"] = auto_id[:80]
                item["b"] = f"{bounds[0]},{bounds[1]},{bounds[2]},{bounds[3]}"

                # Track whether it is an edit, tab/page interactive control, other interactive, or plain text
                if is_edit:
                    tier = 0
                elif is_interactive and (now_in_doc or ctype in ("TabItemControl", "TabItem")):
                    tier = 1
                elif is_interactive:
                    tier = 2
                else:
                    tier = 3

                candidates.append((tier, now_in_doc, item, node, bounds))
                if is_interactive:
                    interactive_count += 1

        try:
            children = node.GetChildren()
        except Exception:
            return
        for child in children:
            if len(candidates) >= max_candidates or interactive_count >= max_elements * 2:
                break
            if time.monotonic() >= deadline:
                break
            walk(child, depth + 1, now_in_doc)

    walk(root, 0, False)

    # For browser windows (DocumentControl present or >40 interactive items), prioritize inputs,
    # tabs, and page controls ahead of toolbar clutter. For small native windows, keep interactive
    # controls in natural top-to-bottom tree order ahead of plain text.
    has_doc = any(c[1] for c in candidates)
    if has_doc or interactive_count > 40:
        candidates.sort(key=lambda c: c[0])
    else:
        candidates.sort(key=lambda c: 0 if c[0] < 3 else 1)
    ordered = [(c[0], c[2], c[3], c[4]) for c in candidates[:max_elements]]

    elements: list[dict[str, Any]] = []
    node_map: dict[int, ElementRef] = {}
    for idx, (_, item, ctrl, bounds) in enumerate(ordered, start=1):
        entry = {"id": idx, **item}
        elements.append(entry)
        node_map[idx] = ElementRef(control=ctrl, bounds=bounds, data=entry)

    if len(elements) < 3:
        elements.append(dict(SPARSE_HINT_ELEMENT))

    screen: dict[str, Any] = {
        "app": app,
        "title": title,
        "elements": elements,
    }
    if note:
        screen["note"] = note
    return screen, node_map


class ScreenReader:
    """Stateful screen reader keeping the latest element map for actions."""

    def __init__(
        self,
        cfg: PcConfig | None = None,
        foreground_fn: Callable[[], tuple[Any, str, str, int]] | None = None,
    ) -> None:
        self.cfg = cfg or load_pc_config()
        self._foreground_fn = foreground_fn
        self.node_map: dict[int, ElementRef] = {}
        self.last_screen: dict[str, Any] = {"app": "", "title": "", "elements": []}
        self.last_pid: int = 0
        self.last_window: Any = None
        enable_dpi_awareness()

    def _default_foreground(self) -> tuple[Any, str, str, int]:
        import uiautomation as auto

        fg = auto.GetForegroundControl()
        if fg is None:
            return None, "", "", 0
        win = fg
        try:
            top = fg.GetTopLevelControl()
            if top is not None:
                win = top
        except Exception:
            pass
        pid = int(_safe_attr(win, "ProcessId", 0) or _safe_attr(fg, "ProcessId", 0) or 0)
        title = _clean_str(_safe_attr(win, "Name", ""))
        app, _ = _process_info_nt(pid)
        return win, app, title, pid

    def read_screen(self) -> dict[str, Any]:
        """Read the current foreground window and refresh node_map."""
        win, app, title, pid = (
            self._foreground_fn() if self._foreground_fn else self._default_foreground()
        )
        self.last_pid = pid
        self.last_window = win
        note = ""
        if pid and is_process_elevated(pid):
            note = "ERROR: this window runs as administrator"
            screen = {
                "app": app,
                "title": title,
                "note": note,
                "elements": [dict(SPARSE_HINT_ELEMENT)],
            }
            self.node_map = {}
            self.last_screen = screen
            return screen

        screen, node_map = build_screen(
            win,
            app=app,
            title=title,
            max_elements=self.cfg.max_elements,
            timeout=self.cfg.scan_timeout,
            max_depth=self.cfg.max_depth,
            note=note,
        )
        self.node_map = node_map
        self.last_screen = screen
        return screen

    def get_element(self, element_id: int) -> ElementRef | None:
        return self.node_map.get(element_id)


_DEFAULT_READER: ScreenReader | None = None


def get_default_reader() -> ScreenReader:
    global _DEFAULT_READER
    if _DEFAULT_READER is None:
        _DEFAULT_READER = ScreenReader()
    return _DEFAULT_READER


def main() -> None:
    reader = get_default_reader()
    screen = reader.read_screen()
    print(json.dumps(screen, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
