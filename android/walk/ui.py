"""Drive the installed app over adb: find what the screen says, tap it, type into it."""

import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

PACKAGE = "com.dossiermd"
OUT = Path("/tmp/walk")  # noqa: S108 - a throwaway runner
WIDTH, HEIGHT = 1080, 2280


class Stuck(Exception):
    """The screen does not hold what the walk expects."""


class Crashed(Exception):
    """The app closed itself."""


@dataclass(frozen=True)
class Node:
    text: str
    kind: str
    box: tuple[int, int, int, int]
    enabled: bool
    clickable: bool
    checked: bool | None
    scrollable: bool
    ours: bool

    @property
    def middle(self) -> tuple[int, int]:
        left, top, right, bottom = self.box
        return (left + right) // 2, (top + bottom) // 2


def adb(*args: str) -> bytes:
    command = [f"{os.environ['ANDROID_HOME']}/platform-tools/adb", *args]
    return subprocess.run(command, capture_output=True, timeout=60, check=False).stdout  # noqa: S603


def shell(command: str) -> str:
    return adb("shell", command).decode(errors="replace")


def crash_log() -> str:
    """The app's own crashes and freezes since the log was last cleared."""
    log = adb("logcat", "-d", "-b", "crash").decode(errors="replace")
    frozen = adb("logcat", "-d", "-b", "events", "-s", "am_anr").decode(errors="replace")
    # The first is how a crash in Kotlin names the app, the second how one in native code does.
    found = log if f"Process: {PACKAGE}," in log or f">>> {PACKAGE} <<<" in log else ""
    if f",{PACKAGE}," in frozen:
        found += frozen
    return found


def nodes() -> list[Node]:
    """What is on screen now, in reading order. Raises [Crashed] when the app is gone."""
    for _ in range(6):
        raw = adb(
            "exec-out",
            "f=/data/local/tmp/w.xml; uiautomator dump --compressed $f >/dev/null; cat $f; rm $f",
        )
        if crash := crash_log():
            raise Crashed(crash)
        try:
            root = ET.fromstring(raw)  # noqa: S314 - our own emulator wrote it
            break
        except ET.ParseError:
            time.sleep(1)
    else:
        raise Stuck("the screen could not be read")
    found = []
    for n in root.iter("node"):
        left, top, right, bottom = map(int, re.findall(r"-?\d+", n.get("bounds", "")))
        if right <= left or bottom <= top:
            continue
        found.append(
            Node(
                text=(n.get("text") or n.get("content-desc") or "").strip().lstrip("▸▾ "),
                kind=n.get("class", "").rsplit(".", 1)[-1],
                box=(left, top, right, bottom),
                enabled=n.get("enabled") == "true",
                clickable=n.get("clickable") == "true",
                checked=n.get("checked") == "true" if n.get("checkable") == "true" else None,
                scrollable=n.get("scrollable") == "true",
                ours=n.get("package") == PACKAGE,
            )
        )
    return found


def show() -> None:
    for n in nodes():
        if n.text or n.clickable or n.kind == "EditText" or n.scrollable:
            flags = "".join(
                [
                    "c" if n.clickable else "",
                    "" if n.enabled else "-off",
                    "" if n.checked is None else f"-check:{n.checked}",
                    "-scroll" if n.scrollable else "",
                ]
            )
            print(f"  {n.text[:100]!r} {n.kind} {n.box} {flags}")


def match(label: str, seen: list[Node], exact: bool = False) -> Node | None:
    """The node that says [label], else (unless [exact]) one that starts with it. The last one wins:
    a sheet is drawn after the page under it."""
    hits = [n for n in seen if n.text == label]
    if not hits and not exact:
        hits = [n for n in seen if n.text.lower().startswith(label.lower())]
    return hits[-1] if hits else None


def swipe(up: bool = True, seen: list[Node] | None = None) -> None:
    """Scroll the largest list on screen ([seen], when it was just read), along its left edge:
    nothing there reacts to a touch."""
    lists = [n.box for n in (seen or []) if n.scrollable and n.box[3] - n.box[1] > 300]
    left, top, _, bottom = max(
        lists, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), default=(0, 300, WIDTH, 1900)
    )
    low, high = bottom - (bottom - top) // 6, top + (bottom - top) // 4
    a, b = (low, high) if up else (high, low)
    shell(f"input swipe {left + 30} {a} {left + 30} {b} 350")
    time.sleep(0.4)


def find(label: str, scroll: bool = True, wait: float = 12, exact: bool = False) -> Node:
    """Wait for [label], looking for it further down and then from the top between tries."""
    end = time.time() + wait
    while True:
        seen = nodes()
        if hit := match(label, seen, exact):
            return hit
        if scroll and any(n.scrollable for n in seen):
            for up in (True, False):
                for _ in range(25):
                    swipe(up, seen)
                    now = nodes()
                    if hit := match(label, now, exact):
                        return hit
                    if now == seen:
                        break
                    seen = now
        elif scroll and match("Drag handle", seen):
            swipe()  # a sheet that opened half way: pull it up
        if time.time() > end:
            raise Stuck(f"{label!r} is not on the screen")
        time.sleep(0.5)


def has(label: str, exact: bool = False) -> bool:
    return match(label, nodes(), exact) is not None


def button(node: Node, seen: list[Node]) -> Node:
    """What a tap on [node] reaches: the smallest control drawn around it, or the node itself."""
    x, y = node.middle
    around = [
        n for n in seen if n.clickable and n.box[0] <= x <= n.box[2] and n.box[1] <= y <= n.box[3]
    ]
    return min(around, key=lambda n: (n.box[2] - n.box[0]) * (n.box[3] - n.box[1]), default=node)


def press(node: Node) -> None:
    x, y = node.middle
    shell(f"input tap {x} {y}")
    time.sleep(0.6)


def tap(*labels: str, scroll: bool = True, wait: float = 12, exact: bool = False) -> None:
    """Tap each of [labels] in turn, once it is there and not greyed out."""
    for label in labels:
        end = time.time() + wait
        while True:
            node = find(label, scroll, wait, exact)
            if button(node, nodes()).enabled:
                break
            if time.time() > end:
                raise Stuck(f"{label!r} stays greyed out")
            time.sleep(0.5)
        print(f"    tap {label!r} -> {node.text[:60]!r} {node.middle}")
        press(node)


def see(label: str, wait: float = 20) -> None:
    find(label, scroll=False, wait=wait)


def says(words: str, wait: float = 20) -> None:
    """Wait for [words] anywhere in a line, where the line starts with a date or a count."""
    end = time.time() + wait
    while not any(words in n.text for n in nodes()):
        if time.time() > end:
            raise Stuck(f"no line says {words!r}")
        time.sleep(0.5)


def gone(label: str, wait: float = 20, exact: bool = False) -> None:
    """Wait for [label] to go. A button that says "Saving…" in between is still that button."""
    end = time.time() + wait
    while match(label, seen := nodes(), exact) or any(re.match(r"\w+ing…$", n.text) for n in seen):
        if time.time() > end:
            raise Stuck(f"{label!r} is still on the screen")
        time.sleep(0.5)


def write(value: str) -> None:
    quoted = value.replace("'", "'\\''").replace(" ", "%s")
    shell(f"input text '{quoted}'")
    time.sleep(0.4)


def fields() -> list[Node]:
    return [n for n in nodes() if n.kind == "EditText"]


def check(label: str) -> None:
    """Switch on the box, chip or switch named [label]. Pressed at its edge: its text may link."""
    node = button(find(label), nodes())
    if not node.checked:
        shell(f"input tap {node.box[0] + 40} {node.middle[1]}")
        time.sleep(0.6)


def pick(field: str, option: str, search: str = "") -> None:
    """Choose [option] in the picker [field], typing [search] first."""
    tap(field)
    if search:
        press(fields()[0])
        write(search)
    tap(option)


def fill(label: str, value: str) -> None:
    """Type into the text field whose label is [label]. It is drawn inside the field's box."""
    said = find(label)
    x, y = said.middle
    for box in fields():
        left, top, right, bottom = box.box
        if left <= x <= right and top <= y <= bottom:
            print(f"    type {value!r} into {label!r}")
            press(box)
            if box.text:  # it starts with a value: type over it, not behind it
                shell("input keyevent MOVE_END" + " DEL" * len(box.text))
            write(value)
            return
    raise Stuck(f"{label!r} is not the label of a text field")


def pick_day(field: str) -> None:
    """Choose the 15th of next month in the date picker [field]."""
    tap(field, "Change to next month")
    press(next(n for n in nodes() if re.search(r"\w+day, \w+ 15, \d{4}$", n.text)))
    tap("OK")


def key(name: str) -> None:
    shell(f"input keyevent {name}")
    time.sleep(0.6)


def back() -> None:
    key("BACK")


def shot(name: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))


def launch() -> None:
    shell(f"am start -W -n {PACKAGE}/.MainActivity")
    time.sleep(2)
