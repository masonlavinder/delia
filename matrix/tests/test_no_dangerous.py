"""Crude but effective: assert dangerous constructs appear nowhere in the package.
Looks blunt; will catch a real regression eventually."""
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[2]
SOURCES = [*(REPO / "matrix" / "panel").rglob("*.py"),
           *(REPO / "web_app" / "server").glob("*.py")]

FORBIDDEN = [
    "subprocess",
    "os.system",
    "shell=True",
    "eval(",
    "exec(",
    "pickle",
    "yaml.load",
]


def test_no_dangerous_constructs():
    assert len(SOURCES) > 10, "scanning the wrong folder"     # it once scanned nothing
    offenders = []
    for path in SOURCES:
        text = path.read_text(encoding="utf-8")
        for token in FORBIDDEN:
            if token in text:
                offenders.append(f"{path.relative_to(REPO)}: {token!r}")
    assert not offenders, "dangerous constructs found: " + "; ".join(offenders)
