mod common;
mod glob;
mod read;
mod regex;
mod write;

use crate::common::*;
use crate::read::*;
use crate::write::*;
use crate::regex::*;
use crate::glob::*;

pub(crate) static PROG: std::sync::OnceLock<String> = std::sync::OnceLock::new();

pub(crate) fn prog() -> &'static str {
    PROG.get().map(|s| s.as_str()).unwrap_or("editrs")
}

pub(crate) struct ToolSpec {
    pub(crate) prog: &'static str,
    pub(crate) cmds: &'static [&'static str],
}

pub(crate) fn tool_spec(tool: &str) -> Option<ToolSpec> {
    match tool {
        "read" => Some(ToolSpec { prog: "editrs-read", cmds: &["read", "check", "hash"] }),
        "write" => Some(ToolSpec {
            prog: "editrs-write",
            cmds: &["strip-bom", "write", "append", "replace", "json-set", "batch", "toml-set", "env-set", "delete", "rename"],
        }),
        "regex" => Some(ToolSpec { prog: "editrs-regex", cmds: &["grep", "regex"] }),
        "glob" => Some(ToolSpec { prog: "editrs-glob", cmds: &["glob"] }),
        _ => None,
    }
}

pub(crate) const EXIT_CODES_LINE: &str =
    "exit codes: 0 ok/help, 1 check-bad or grep-no-match, 2 usage/guard/io error";

pub(crate) fn sub_usage(prog: &str, sub: &str) -> String {
    let (name, spec) = match sub {
        "read" => ("read", "FILE [--head=N|--tail=N|--lines=A-B] [--full]"),
        "check" => ("check", "FILE..."),
        "hash" => ("hash", "FILE..."),
        "write" => ("write", "FILE (--text TEXT|--from SRC) [--hash=PREFIX] [--no-backup] [--no-fsync]"),
        "append" => ("append", "FILE (--text TEXT|--from SRC) [--hash=PREFIX] [--no-backup] [--no-fsync]"),
        "replace" => (
            "replace",
            "FILE OLD NEW [--count=N|>=N|any] [--old/--new/--old-file/--new-file] [--hash=PREFIX] [--dry-run] [--no-backup] [--no-fsync]",
        ),
        "set" | "json-set" => (
            "json-set",
            "FILE KEY VALUE [--type=auto|str|int|bool|float] [--hash=PREFIX] [--dry-run] [--no-backup] [--no-fsync]",
        ),
        "toml-set" => (
            "toml-set",
            "FILE KEY VALUE [--type=auto|str|int|bool|float] [--hash=PREFIX] [--dry-run] [--no-backup] [--no-fsync]",
        ),
        "env-set" => (
            "env-set",
            "FILE KEY VALUE [--type=auto|str|int|bool|float] [--hash=PREFIX] [--dry-run] [--no-backup] [--no-fsync]",
        ),
        "delete" => ("delete", "FILE [--hash=PREFIX] [--no-backup]"),
        "rename" => ("rename", "FROM TO [--hash=PREFIX] [--no-fsync]"),
        "strip-bom" => ("strip-bom", "FILE..."),
        "batch" => (
            "batch",
            "(--ops FILE|-) [FILE] [--mode=M] [--dry-run] [--no-diff] [--full] [--no-backup] [--no-fsync]",
        ),
        "grep" => ("grep", "PATTERN FILE... [--max=N] [--glob=G] [--ignore-case] [--full]"),
        "regex" => (
            "regex",
            "FILE PATTERN REPLACEMENT [--count=N] [--hash=PREFIX] [--dry-run] [--no-backup] [--no-fsync]",
        ),
        "glob" => ("glob", "PATTERN... [--root=DIR]"),
        _ => (sub, ""),
    };
    if spec.is_empty() {
        format!("usage: {prog} {name}\n{EXIT_CODES_LINE}\n")
    } else {
        format!("usage: {prog} {name} {spec}\n{EXIT_CODES_LINE}\n")
    }
}

pub(crate) fn usage_for(tool: &str) -> String {
    match tool_spec(tool) {
        Some(spec) => {
            let mut s = format!("usage: {} [-h] {{{}}} ...\n\nBOM-proof atomic editor (v3).\n\ncommands:\n", spec.prog, spec.cmds.join(","));
            for c in spec.cmds {
                s.push_str(&format!("  {c}\n"));
            }
            s.push_str(&format!("\n{EXIT_CODES_LINE}\n"));
            s
        }
        None => USAGE.to_string(),
    }
}

pub(crate) fn main_for(tool: &str, rest: &[String]) -> i32 {
    let spec = match tool_spec(tool) {
        Some(s) => s,
        None => return 2,
    };
    let _ = PROG.set(spec.prog.to_string());
    if rest.is_empty() {
        eprint!("{}", usage_for(tool));
        return 2;
    }
    let sub = rest[0].as_str();
    let args: Vec<String> = rest[1..].to_vec();
    if sub == "-h" || sub == "--help" {
        print!("{}", usage_for(tool));
        return 0;
    }
    let allowed = spec.cmds.contains(&sub) || (sub == "set" && tool == "write");
    if !allowed {
        let choices: Vec<String> = spec.cmds.iter().map(|c| format!("'{c}'")).collect();
        eprintln!("{}: error: argument op: invalid choice: '{sub}' (choose from {})", spec.prog, choices.join(", "));
        return 2;
    }
    if matches!(args.first().map(|s| s.as_str()), Some("-h") | Some("--help")) {
        print!("{}", sub_usage(spec.prog, sub));
        return 0;
    }
    match sub {
        "replace" => cmd_replace(&args),
        "set" | "json-set" => cmd_set(&args),
        "batch" => cmd_batch(&args),
        "read" => cmd_read(&args),
        "grep" => cmd_grep(&args),
        "glob" => cmd_glob(&args),
        "regex" => cmd_regex(&args),
        "hash" => cmd_hash(&args),
        "check" => cmd_check(&args),
        "write" => cmd_write(&args),
        "append" => cmd_append(&args),
        "toml-set" => cmd_toml_set(&args),
        "env-set" => cmd_env_set(&args),
        "delete" => cmd_delete(&args),
        "rename" => cmd_rename(&args),
        "strip-bom" => cmd_strip_bom(&args),
        _ => 2,
    }
}

pub fn run_tool(tool: &str, args: &[String]) -> i32 {
    main_for(tool, args)
}
