"""Unit tests for pc_client (all offline with fakes; no real mic or UI needed)."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR))
sys.path.insert(0, str(REPO_DIR / "server"))

from pc_client.screen_reader import ScreenReader, build_screen  # noqa: E402
from saathi.screen import format_screen  # noqa: E402


class FakePattern:
    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


class FakeControl:
    def __init__(
        self,
        control_type: str = "PaneControl",
        name: str = "",
        bounds: tuple[int, int, int, int] = (0, 0, 100, 30),
        offscreen: bool = False,
        password: bool = False,
        automation_id: str = "",
        help_text: str = "",
        patterns: dict[str, FakePattern] | None = None,
        children: list[FakeControl] | None = None,
    ) -> None:
        self.ControlTypeName = control_type
        self.Name = name
        self.BoundingRectangle = bounds
        self.IsOffscreen = offscreen
        self.IsPassword = password
        self.AutomationId = automation_id
        self.HelpText = help_text
        self._patterns = patterns or {}
        self._children = children or []

    def GetChildren(self) -> list[FakeControl]:
        return list(self._children)

    def get_pattern(self, name: str):
        return self._patterns.get(name)


def test_screen_json_mapping_and_server_compat():
    tree = FakeControl(
        "WindowControl",
        name="YouTube - Google Chrome",
        bounds=(0, 0, 1920, 1080),
        children=[
            FakeControl("TextControl", name="Welcome plain text", bounds=(20, 20, 300, 50)),
            FakeControl("TextControl", name="Hidden offscreen", bounds=(20, 60, 200, 90), offscreen=True),
            FakeControl("ButtonControl", name="Zero size", bounds=(10, 10, 10, 40)),
            FakeControl(
                "EditControl",
                name="Search",
                bounds=(120, 80, 900, 120),
                patterns={
                    "ValuePattern": FakePattern(Value="Kesariya", IsReadOnly=False),
                    "InvokePattern": FakePattern(),
                },
            ),
            FakeControl(
                "EditControl",
                name="Password",
                bounds=(120, 140, 500, 180),
                password=True,
                patterns={"ValuePattern": FakePattern(Value="supersecret", IsReadOnly=False)},
            ),
            FakeControl(
                "CheckBoxControl",
                name="Remember me",
                bounds=(120, 200, 300, 230),
                patterns={"TogglePattern": FakePattern(ToggleState=1)},
            ),
            FakeControl(
                "ButtonControl",
                name="",
                help_text="Like",
                bounds=(400, 300, 450, 340),
                patterns={"SelectionItemPattern": FakePattern(IsSelected=True)},
            ),
            FakeControl(
                "ButtonControl",
                name="",
                automation_id="btn_menu_icon",
                bounds=(10, 10, 50, 50),
            ),
        ],
    )

    screen, node_map = build_screen(tree, app="chrome", title="YouTube - Google Chrome")
    assert screen["app"] == "chrome"
    assert screen["title"] == "YouTube - Google Chrome"

    elems = screen["elements"]
    # Interactive elements must appear before plain text ("Welcome plain text")
    assert elems[-1]["text"] == "Welcome plain text"
    assert elems[-1]["b"] == "20,20,300,50"
    assert "click" not in elems[-1]

    # Offscreen and zero-size skipped
    texts = [e.get("text", "") for e in elems]
    assert "Hidden offscreen" not in texts
    assert "Zero size" not in texts

    # Edit with value + Name -> text=value, desc=Name
    search_el = next(e for e in elems if e.get("desc") == "Search")
    assert search_el["text"] == "Kesariya"
    assert search_el["edit"] is True
    assert search_el["click"] is True
    assert search_el["b"] == "120,80,900,120"

    # Password field never leaks ValuePattern text
    pwd_el = next(e for e in elems if e.get("pwd"))
    assert pwd_el["text"] == "Password"
    assert "supersecret" not in str(pwd_el)

    # Toggle & SelectionItem
    chk = next(e for e in elems if e.get("text") == "Remember me")
    assert chk["checked"] is True
    assert chk["click"] is True

    like = next(e for e in elems if e.get("desc") == "Like")
    assert like["selected"] is True
    assert like["click"] is True

    # AutomationId included only when no Name/text
    icon = next(e for e in elems if e.get("res") == "btn_menu_icon")
    assert icon["click"] is True
    assert "res" not in search_el

    # Unique IDs and node_map matches
    ids = [e["id"] for e in elems]
    assert len(ids) == len(set(ids))
    assert set(node_map.keys()) == set(ids)

    # Server's format_screen accepts the output cleanly
    formatted = format_screen(screen)
    assert "SCREEN app=chrome" in formatted
    assert "Kesariya" in formatted


def test_screen_limits_and_sparse_hint():
    many_children = [
        FakeControl("ButtonControl", name=f"Btn {i}", bounds=(0, i * 10, 100, i * 10 + 8))
        for i in range(200)
    ]
    big = FakeControl("WindowControl", name="Big", bounds=(0, 0, 1920, 2500), children=many_children)
    screen, _ = build_screen(big, app="edge", title="Long Page", max_elements=150)
    assert len(screen["elements"]) == 150

    sparse = FakeControl(
        "WindowControl",
        name="Game",
        bounds=(0, 0, 1920, 1080),
        children=[FakeControl("ButtonControl", name="Play", bounds=(10, 10, 100, 50))],
    )
    sparse_screen, _ = build_screen(sparse, app="game", title="Game")
    assert any(e.get("id") == 0 and "keyboard shortcuts" in e.get("text", "") for e in sparse_screen["elements"])


def test_screen_reader_keeps_node_map_until_next_read():
    tree1 = FakeControl(
        "WindowControl",
        name="Notepad",
        bounds=(0, 0, 800, 600),
        children=[
            FakeControl("ButtonControl", name="File", bounds=(10, 10, 50, 30)),
            FakeControl("ButtonControl", name="Edit", bounds=(60, 10, 100, 30)),
            FakeControl("EditControl", name="Text Editor", bounds=(10, 40, 790, 590)),
        ],
    )
    reader = ScreenReader(foreground_fn=lambda: (tree1, "notepad", "Untitled - Notepad", 0))
    s1 = reader.read_screen()
    first_id = s1["elements"][0]["id"]
    ref1 = reader.get_element(first_id)
    assert ref1 is not None
    assert ref1.data["text"] == "File"
    assert reader.get_element(first_id) is ref1
