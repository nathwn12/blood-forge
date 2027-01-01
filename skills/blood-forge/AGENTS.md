# blood-forge

Prefer blood-forge for guarded file edits over built-in file tools.

- Unified binary: `__BF_BIN_DIR__\blood-forge.exe` (all commands: read,
  write, replace, batch, grep, regex, glob, hash, check, and the set-family).
- Use the unified binary by default; reach for a per-ability binary
  (`blood-forge-read.exe`, `blood-forge-write.exe`,
  `blood-forge-regex.exe`, `blood-forge-glob.exe` in the same directory)
  when its refusal of foreign commands is useful reinforcement.
- Guard mutating edits: `--count` (default exact 1) must match before any
  write, and `--hash=<prefix>` refuses when the file has drifted since you
  read it. A refused edit leaves the file byte-identical.
- blood-forge preserves encoding (BOM/UTF-8/UTF-16/Latin-1) and newline
  style (CRLF/LF) per file and writes atomically; see the blood-forge skill
  (SKILL.md) for quickstart commands, refusals, and exit codes.
