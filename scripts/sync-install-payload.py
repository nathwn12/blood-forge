#!/usr/bin/env python3
"""Generate blood/install_payload.blood from the canonical skill templates.

Reads skills/blood-forge/SKILL.md and skills/blood-forge/AGENTS.md, escapes
them into Blood string literals, and writes blood/install_payload.blood
(namespace bloodforge, install_skill_template / install_agents_template).

Usage:
    python scripts/sync-install-payload.py           # regenerate payload
    python scripts/sync-install-payload.py --check   # exit 1 if payload differs
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "blood-forge" / "SKILL.md"
AGENTS = ROOT / "skills" / "blood-forge" / "AGENTS.md"
PAYLOAD = ROOT / "blood" / "install_payload.blood"


def blood_escape(text: str) -> str:
    out = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "$":
            out.append("$$")
        else:
            out.append(ch)
    return "".join(out)


def render() -> str:
    skill = SKILL.read_bytes().decode("utf-8").replace("\r\n", "\n")
    agents = AGENTS.read_bytes().decode("utf-8").replace("\r\n", "\n")
    return (
        "namespace bloodforge\n"
        "\n"
        "pub fn install_skill_template() -> str {\n"
        '    "' + blood_escape(skill) + '"\n'
        "}\n"
        "\n"
        "pub fn install_agents_template() -> str {\n"
        '    "' + blood_escape(agents) + '"\n'
        "}\n"
    )


def main(argv: list[str]) -> int:
    check = False
    for arg in argv[1:]:
        if arg == "--check":
            check = True
        elif arg in ("-h", "--help"):
            print(__doc__.strip())
            return 0
        else:
            print(f"sync-install-payload: unknown argument {arg}", file=sys.stderr)
            return 2
    generated = render()
    if check:
        current = PAYLOAD.read_bytes().decode("utf-8").replace("\r\n", "\n") if PAYLOAD.exists() else None
        if current != generated:
            print(f"sync-install-payload: {PAYLOAD} is out of date; run without --check", file=sys.stderr)
            return 1
        print(f"sync-install-payload: ok ({PAYLOAD})")
        return 0
    PAYLOAD.write_bytes(generated.encode("utf-8"))
    print(f"sync-install-payload: wrote {PAYLOAD} ({len(generated.encode('utf-8'))} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))