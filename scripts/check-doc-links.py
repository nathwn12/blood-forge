#!/usr/bin/env python3
"""Check that every relative Markdown link in tracked *.md files resolves."""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LINK = re.compile(r'!?\[[^\]]*\]\(([^)\s]+)(?:\s+"[^"]*")?\)')


def tracked_markdown():
    out = subprocess.check_output(['git', '-C', str(ROOT), 'ls-files', '*.md'], text=True)
    return [line.strip() for line in out.splitlines() if line.strip()]


def main():
    files = tracked_markdown()
    broken = []
    for rel in files:
        path = ROOT / rel
        text = path.read_text(encoding='utf-8')
        if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', text):
            broken.append(f'{rel}: unexpected control character')
        for match in LINK.finditer(text):
            target = match.group(1).strip('<>')
            if not target or target.startswith('#') or '://' in target or target.startswith('mailto:'):
                continue
            local = target.split('#', 1)[0]
            if not local:
                continue
            resolved = (path.parent / local).resolve()
            if not resolved.exists():
                broken.append(f'{rel}: {target}')
    if broken:
        for item in broken:
            print(f'broken link {item}', file=sys.stderr)
        print(f'check-doc-links: {len(broken)} broken link(s) across {len(files)} files', file=sys.stderr)
        return 1
    print(f'check-doc-links: ok ({len(files)} files)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
