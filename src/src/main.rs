//! `bolt` — a persistent filename index with millisecond substring queries.
//!
//! Commands
//!   bolt index  <path> [--db FILE]
//!   bolt search <query> [--db FILE] [-n N]
//!   bolt search --batch FILE [--db FILE]
//!   bolt watch  <path> [--db FILE]

mod db;
mod norm;
mod norm_table;
mod watch;

use std::ffi::OsString;
use std::fs;
use std::io::{self, BufWriter, Read, Write};
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};

use db::{Db, Index};

const DEFAULT_DB: &str = ".bolt.idx";

fn main() {
    let args: Vec<OsString> = std::env::args_os().skip(1).collect();
    let mut db_path = PathBuf::from(std::env::var_os("BOLT_DB").unwrap_or_else(|| OsString::from(DEFAULT_DB)));
    let mut limit: usize = 20;
    let mut batch: Option<PathBuf> = None;
    let mut positional: Vec<OsString> = Vec::new();

    let mut i = 0usize;
    while i < args.len() {
        let a = &args[i];
        let s = a.to_str();
        match s {
            Some("--db") => {
                i += 1;
                if i < args.len() {
                    db_path = PathBuf::from(&args[i]);
                }
            }
            Some("-n") => {
                i += 1;
                if i < args.len() {
                    if let Some(v) = args[i].to_str().and_then(|t| t.parse::<usize>().ok()) {
                        limit = v;
                    }
                }
            }
            Some("--batch") => {
                i += 1;
                if i < args.len() {
                    batch = Some(PathBuf::from(&args[i]));
                }
            }
            Some(t) if t.starts_with("--db=") => db_path = PathBuf::from(&t[5..]),
            Some(t) if t.starts_with("-n=") => {
                if let Ok(v) = t[3..].parse::<usize>() {
                    limit = v;
                }
            }
            Some(t) if t.starts_with("--batch=") => batch = Some(PathBuf::from(&t[8..])),
            _ => positional.push(a.clone()),
        }
        i += 1;
    }

    if positional.is_empty() {
        usage();
        std::process::exit(2);
    }
    let cmd = positional[0].to_string_lossy().to_string();

    let rc = match cmd.as_str() {
        "index" => cmd_index(&positional[1..], &db_path),
        "search" => cmd_search(&positional[1..], &db_path, limit, batch.as_deref()),
        "watch" => cmd_watch(&positional[1..], &db_path),
        "--help" | "-h" | "help" => {
            usage();
            0
        }
        "--version" | "-V" => {
            println!("bolt 1.0");
            0
        }
        other => {
            eprintln!("bolt: unknown command {:?}", other);
            usage();
            2
        }
    };
    std::process::exit(rc);
}

fn usage() {
    eprintln!("usage:");
    eprintln!("  bolt index  <path> [--db FILE]");
    eprintln!("  bolt search <query> [--db FILE] [-n N]");
    eprintln!("  bolt search --batch FILE [--db FILE]");
    eprintln!("  bolt watch  <path> [--db FILE]");
}

fn cmd_index(rest: &[OsString], db_path: &Path) -> i32 {
    let root_arg = match rest.first() {
        Some(p) => PathBuf::from(p),
        None => {
            eprintln!("bolt: index needs a path");
            return 2;
        }
    };
    let root = match fs::canonicalize(&root_arg) {
        Ok(p) => p,
        Err(e) => {
            eprintln!("bolt: cannot open {}: {}", root_arg.display(), e);
            return 1;
        }
    };
    if !root.is_dir() {
        eprintln!("bolt: not a directory: {}", root.display());
        return 1;
    }

    let t0 = std::time::Instant::now();
    let (files, dirs) = walk(&root);
    let idx = Index::build(&root, files, dirs);
    if let Err(e) = idx.save(db_path) {
        eprintln!("bolt: cannot write {}: {}", db_path.display(), e);
        return 1;
    }
    let dt = t0.elapsed();
    eprintln!(
        "indexed {} files, {} dirs into {} in {:.3}s",
        idx.files.len(),
        idx.dirs.len(),
        db_path.display(),
        dt.as_secs_f64()
    );
    0
}

fn cmd_watch(rest: &[OsString], db_path: &Path) -> i32 {
    let root_arg = match rest.first() {
        Some(p) => PathBuf::from(p),
        None => {
            eprintln!("bolt: watch needs a path");
            return 2;
        }
    };
    let root = match fs::canonicalize(&root_arg) {
        Ok(p) => p,
        Err(e) => {
            eprintln!("bolt: cannot open {}: {}", root_arg.display(), e);
            return 1;
        }
    };
    match watch::run(&root, db_path) {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("bolt: watch failed: {}", e);
            1
        }
    }
}

fn cmd_search(rest: &[OsString], db_path: &Path, limit: usize, batch: Option<&Path>) -> i32 {
    if let Some(bq) = batch {
        return search_batch(bq, db_path, limit);
    }
    if rest.is_empty() {
        eprintln!("bolt: search needs a query");
        return 2;
    }
    let mut q = String::new();
    for (k, part) in rest.iter().enumerate() {
        if k > 0 {
            q.push(' ');
        }
        q.push_str(&part.to_string_lossy());
    }
    let db = match Db::load(db_path) {
        Ok(d) => d,
        Err(e) => {
            eprintln!("bolt: cannot load {}: {}", db_path.display(), e);
            return 1;
        }
    };
    let folded = norm::fold(&q);
    let hits = db.search(folded.as_bytes(), limit);
    let stdout = io::stdout();
    let mut out = BufWriter::with_capacity(64 * 1024, stdout.lock());
    for id in hits {
        let _ = out.write_all(db.path_of(id as usize));
        let _ = out.write_all(b"\n");
    }
    let _ = out.flush();
    0
}

fn search_batch(path: &Path, db_path: &Path, limit: usize) -> i32 {
    let db = match Db::load(db_path) {
        Ok(d) => d,
        Err(e) => {
            eprintln!("bolt: cannot load {}: {}", db_path.display(), e);
            return 1;
        }
    };
    let mut text = Vec::new();
    if let Err(e) = fs::File::open(path).and_then(|mut f| f.read_to_end(&mut text)) {
        eprintln!("bolt: cannot read {}: {}", path.display(), e);
        return 1;
    }

    let mut lines: Vec<&[u8]> = text.split(|&b| b == b'\n').collect();
    if let Some(last) = lines.last() {
        if last.is_empty() {
            lines.pop();
        }
    }

    let stdout = io::stdout();
    let mut out = BufWriter::with_capacity(256 * 1024, stdout.lock());
    // Output must stay 1:1 with input lines, so nothing is ever skipped.
    for line in lines {
        let mut line = line;
        if line.last() == Some(&b'\r') {
            line = &line[..line.len() - 1];
        }
        let q = if line.first() == Some(&b'{') {
            extract_query(line).unwrap_or_else(|| String::from_utf8_lossy(line).into_owned())
        } else {
            String::from_utf8_lossy(line).into_owned()
        };
        let folded = norm::fold(&q);
        let hits = db.search(folded.as_bytes(), limit);

        let _ = out.write_all(b"{\"q\":");
        write_json_str(&mut out, &q);
        let _ = out.write_all(b",\"results\":[");
        for (k, id) in hits.iter().enumerate() {
            if k > 0 {
                let _ = out.write_all(b",");
            }
            write_json_str(&mut out, std::str::from_utf8(db.path_of(*id as usize)).unwrap_or(""));
        }
        let _ = out.write_all(b"]}\n");
    }
    let _ = out.flush();
    0
}

/// Pull the `"q"` string out of one JSON object without a full parser.
fn extract_query(line: &[u8]) -> Option<String> {
    let mut i = 0usize;
    while i < line.len() {
        if line[i] != b'"' {
            i += 1;
            continue;
        }
        let start = i + 1;
        let mut j = start;
        while j < line.len() && line[j] != b'"' {
            if line[j] == b'\\' {
                j += 1;
            }
            j += 1;
        }
        if j >= line.len() {
            return None;
        }
        let key = &line[start..j];
        let mut k = j + 1;
        while k < line.len() && line[k] != b':' {
            k += 1;
        }
        k += 1;
        while k < line.len() && (line[k] == b' ' || line[k] == b'\t') {
            k += 1;
        }
        if k < line.len() && line[k] == b'"' {
            let (s, _) = json_string_at(line, k)?;
            if key == b"q" || key == b"query" {
                return Some(s);
            }
            i = k + 1;
            continue;
        }
        i = j + 1;
    }
    None
}

fn json_string_at(line: &[u8], open: usize) -> Option<(String, usize)> {
    let mut out: Vec<u8> = Vec::new();
    let mut i = open + 1;
    while i < line.len() {
        match line[i] {
            b'"' => return Some((String::from_utf8_lossy(&out).into_owned(), i + 1)),
            b'\\' => {
                i += 1;
                if i >= line.len() {
                    return None;
                }
                match line[i] {
                    b'n' => out.push(b'\n'),
                    b't' => out.push(b'\t'),
                    b'r' => out.push(b'\r'),
                    b'b' => out.push(8),
                    b'f' => out.push(12),
                    b'u' => {
                        if i + 4 < line.len() {
                            let hex = std::str::from_utf8(&line[i + 1..i + 5]).ok()?;
                            let cp = u32::from_str_radix(hex, 16).ok()?;
                            i += 4;
                            if (0xD800..0xDC00).contains(&cp) && i + 6 < line.len()
                                && line[i + 1] == b'\\' && line[i + 2] == b'u'
                            {
                                let hex2 = std::str::from_utf8(&line[i + 3..i + 7]).ok()?;
                                let lo = u32::from_str_radix(hex2, 16).ok()?;
                                if (0xDC00..0xE000).contains(&lo) {
                                    let c = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                                    i += 6;
                                    push_utf8(&mut out, c);
                                } else {
                                    out.push(b'?');
                                }
                            } else {
                                push_utf8(&mut out, cp);
                            }
                        }
                    }
                    other => out.push(other),
                }
            }
            c => out.push(c),
        }
        i += 1;
    }
    None
}

fn push_utf8(out: &mut Vec<u8>, cp: u32) {
    if let Some(c) = char::from_u32(cp) {
        let mut buf = [0u8; 4];
        out.extend_from_slice(c.encode_utf8(&mut buf).as_bytes());
    } else {
        out.push(b'?');
    }
}

fn write_json_str<W: Write>(out: &mut W, s: &str) {
    let _ = out.write_all(b"\"");
    let mut start = 0usize;
    let b = s.as_bytes();
    for i in 0..b.len() {
        let esc: &[u8] = match b[i] {
            b'"' => b"\\\"",
            b'\\' => b"\\\\",
            b'\n' => b"\\n",
            b'\r' => b"\\r",
            b'\t' => b"\\t",
            0..=0x1f => b"\\u0000",
            _ => continue,
        };
        if start < i {
            let _ = out.write_all(&b[start..i]);
        }
        if esc == b"\\u0000" {
            let _ = write!(out, "\\u{:04x}", b[i]);
        } else {
            let _ = out.write_all(esc);
        }
        start = i + 1;
    }
    if start < b.len() {
        let _ = out.write_all(&b[start..]);
    }
    let _ = out.write_all(b"\"");
}

/// Directory names that are never indexed.
///
/// The default set is the machine-generated half of a home directory: package
/// caches, virtualenvs, build caches and the macOS Library tree.  They are the
/// single biggest source of duplicate filenames (a home directory here holds
/// ~870k files under `~/Library` and ~680k under cache directories), and a
/// filename index that spends its 20 result slots on 30 copies of the same
/// cache file is useless.  Override with `BOLT_SKIP_DIRS=a,b,c` (replaces the
/// set) or `BOLT_SKIP_DIRS=` to index everything.
const DEFAULT_SKIP: &[&str] = &[
    ".git",
    "node_modules",
    ".trash",
    "__pycache__",
    ".venv",
    ".cache",
    ".npm",
    ".uvcache",
    ".uvpy",
    ".dshhome",
    "library",
];
fn skip_set() -> &'static Vec<Vec<u8>> {
    static SKIP: std::sync::OnceLock<Vec<Vec<u8>>> = std::sync::OnceLock::new();
    SKIP.get_or_init(|| match std::env::var_os("BOLT_SKIP_DIRS") {
        Some(v) => v
            .to_string_lossy()
            .split(',')
            .filter(|s| !s.is_empty())
            .map(|s| s.to_ascii_lowercase().into_bytes())
            .collect(),
        None => DEFAULT_SKIP.iter().map(|s| s.as_bytes().to_vec()).collect(),
    })
}

fn is_skipped_dir(name: &[u8]) -> bool {
    if name.len() > 24 {
        return false;
    }
    let mut lower = [0u8; 24];
    for (i, &c) in name.iter().enumerate() {
        lower[i] = c.to_ascii_lowercase();
    }
    skip_set().iter().any(|s| s.as_slice() == &lower[..name.len()])
}

/// Cache files that carry no user meaning.
fn is_skipped_file(name: &[u8]) -> bool {
    name == b".DS_Store" || name == b".ds_store"
}

/// Full walk of `root`. Symlinks are recorded as entries but never descended
/// into, so no cycles and no double counting of link targets.
pub fn walk(root: &Path) -> (Vec<PathBuf>, Vec<PathBuf>) {
    let mut dirs: Vec<PathBuf> = Vec::with_capacity(1024);
    let mut files: Vec<PathBuf> = Vec::with_capacity(1 << 18);
    let mut stack: Vec<PathBuf> = vec![root.to_path_buf()];

    while let Some(d) = stack.pop() {
        let rd = match fs::read_dir(&d) {
            Ok(r) => r,
            Err(_) => {
                // still recorded so `watch` can notice it becoming readable
                dirs.push(d);
                continue;
            }
        };
        for ent in rd {
            let ent = match ent {
                Ok(e) => e,
                Err(_) => continue,
            };
            let ft = match ent.file_type() {
                Ok(f) => f,
                Err(_) => continue,
            };
            let name = ent.file_name();
            if ft.is_dir() {
                if is_skipped_dir(name.as_bytes()) {
                    continue;
                }
                stack.push(ent.path());
            } else if !is_skipped_file(name.as_bytes()) {
                files.push(ent.path());
            }
        }
        dirs.push(d);
    }

    files.sort_unstable_by(|a, b| a.as_os_str().as_bytes().cmp(b.as_os_str().as_bytes()));
    dirs.sort_unstable_by(|a, b| a.as_os_str().as_bytes().cmp(b.as_os_str().as_bytes()));
    (files, dirs)
}
