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

pub(crate) fn usage_for(tool: &str) -> String {
    match tool_spec(tool) {
        Some(spec) => {
            let mut s = format!("usage: {} [-h] {{{}}} ...\n\nBOM-proof atomic editor (v3).\n\ncommands:\n", spec.prog, spec.cmds.join(","));
            for c in spec.cmds {
                s.push_str(&format!("  {c}\n"));
            }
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
