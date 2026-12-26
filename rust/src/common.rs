use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::io::Write;
use std::path::{Path, PathBuf};
use serde_json::{Value};

use crate::write::*;

pub(crate) type Res<T> = Result<T, String>;

pub(crate) const BOM: &[u8] = b"\xef\xbb\xbf";

// ---------------- SHA-256 (hand-rolled; deps are serde + serde_json only) ----------------
pub(crate) const K256: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

pub(crate) fn sha256_compress(h: &mut [u32; 8], chunk: &[u8]) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([chunk[4 * i], chunk[4 * i + 1], chunk[4 * i + 2], chunk[4 * i + 3]]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16].wrapping_add(s0).wrapping_add(w[i - 7]).wrapping_add(s1);
        }
        let (mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh) =
            (h[0], h[1], h[2], h[3], h[4], h[5], h[6], h[7]);
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let t1 = hh.wrapping_add(s1).wrapping_add(ch).wrapping_add(K256[i]).wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);
            hh = g;
            g = f;
            f = e;
            e = d.wrapping_add(t1);
            d = c;
            c = b;
            b = a;
            a = t1.wrapping_add(t2);
        }
        h[0] = h[0].wrapping_add(a);
        h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c);
        h[3] = h[3].wrapping_add(d);
        h[4] = h[4].wrapping_add(e);
        h[5] = h[5].wrapping_add(f);
        h[6] = h[6].wrapping_add(g);
        h[7] = h[7].wrapping_add(hh);
    }

#[cfg(windows)]
pub(crate) struct BcryptFns {
    pub(crate) open: unsafe extern "system" fn(*mut *mut std::ffi::c_void, *const u16, *const u16, u32) -> i32,
    pub(crate) get_prop: unsafe extern "system" fn(*mut std::ffi::c_void, *const u16, *mut u8, u32, *mut u32, u32) -> i32,
    pub(crate) create: unsafe extern "system" fn(*mut std::ffi::c_void, *mut *mut std::ffi::c_void, *mut u8, u32, *mut u8, u32, u32) -> i32,
    pub(crate) hash_data: unsafe extern "system" fn(*mut std::ffi::c_void, *const u8, u32, u32) -> i32,
    pub(crate) finish: unsafe extern "system" fn(*mut std::ffi::c_void, *mut u8, u32, u32) -> i32,
    pub(crate) destroy: unsafe extern "system" fn(*mut std::ffi::c_void) -> i32,
    pub(crate) close: unsafe extern "system" fn(*mut std::ffi::c_void, u32) -> i32,
}

#[cfg(windows)]
pub(crate) fn bcrypt_fns() -> Option<&'static BcryptFns> {
    static FNS: std::sync::OnceLock<Option<BcryptFns>> = std::sync::OnceLock::new();
    FNS.get_or_init(|| unsafe {
        extern "system" {
            fn LoadLibraryA(name: *const u8) -> *mut std::ffi::c_void;
            fn GetProcAddress(module: *mut std::ffi::c_void, name: *const u8) -> *mut std::ffi::c_void;
        }
        let module = LoadLibraryA(b"bcrypt.dll\0".as_ptr());
        if module.is_null() {
            return None;
        }
        macro_rules! sym {
            ($n:literal, $t:ty) => {{
                let p = GetProcAddress(module, concat!($n, "\0").as_ptr());
                if p.is_null() {
                    return None;
                }
                std::mem::transmute::<*mut std::ffi::c_void, $t>(p)
            }};
        }
        Some(BcryptFns {
            open: sym!("BCryptOpenAlgorithmProvider", unsafe extern "system" fn(*mut *mut std::ffi::c_void, *const u16, *const u16, u32) -> i32),
            get_prop: sym!("BCryptGetProperty", unsafe extern "system" fn(*mut std::ffi::c_void, *const u16, *mut u8, u32, *mut u32, u32) -> i32),
            create: sym!("BCryptCreateHash", unsafe extern "system" fn(*mut std::ffi::c_void, *mut *mut std::ffi::c_void, *mut u8, u32, *mut u8, u32, u32) -> i32),
            hash_data: sym!("BCryptHashData", unsafe extern "system" fn(*mut std::ffi::c_void, *const u8, u32, u32) -> i32),
            finish: sym!("BCryptFinishHash", unsafe extern "system" fn(*mut std::ffi::c_void, *mut u8, u32, u32) -> i32),
            destroy: sym!("BCryptDestroyHash", unsafe extern "system" fn(*mut std::ffi::c_void) -> i32),
            close: sym!("BCryptCloseAlgorithmProvider", unsafe extern "system" fn(*mut std::ffi::c_void, u32) -> i32),
        })
    })
    .as_ref()
}

#[cfg(windows)]
pub(crate) fn sha256_hex_bcrypt(data: &[u8]) -> Option<String> {
    if data.len() > u32::MAX as usize {
        return None;
    }
    let f = bcrypt_fns()?;
    unsafe {
        let alg_name: Vec<u16> = "SHA256".encode_utf16().chain([0]).collect();
        let mut alg: *mut std::ffi::c_void = std::ptr::null_mut();
        if (f.open)(&mut alg, alg_name.as_ptr(), std::ptr::null(), 0) != 0 {
            return None;
        }
        let prop: Vec<u16> = "ObjectLength".encode_utf16().chain([0]).collect();
        let mut obj_len: u32 = 0;
        let mut cb: u32 = 0;
        let prop_ok = (f.get_prop)(alg, prop.as_ptr(), &mut obj_len as *mut u32 as *mut u8, 4, &mut cb, 0) == 0 && obj_len > 0;
        if !prop_ok {
            (f.close)(alg, 0);
            return None;
        }
        let mut obj_buf = vec![0u32; (obj_len as usize + 3) / 4];
        let mut hash: *mut std::ffi::c_void = std::ptr::null_mut();
        if (f.create)(alg, &mut hash, obj_buf.as_mut_ptr() as *mut u8, obj_len, std::ptr::null_mut(), 0, 0) != 0 {
            (f.close)(alg, 0);
            return None;
        }
        let mut ok = true;
        if !data.is_empty() && (f.hash_data)(hash, data.as_ptr(), data.len() as u32, 0) != 0 {
            ok = false;
        }
        let mut digest = [0u8; 32];
        if ok && (f.finish)(hash, digest.as_mut_ptr(), 32, 0) != 0 {
            ok = false;
        }
        (f.destroy)(hash);
        (f.close)(alg, 0);
        if !ok {
            return None;
        }
        let mut out = String::with_capacity(64);
        for b in digest {
            out.push_str(&format!("{:02x}", b));
        }
        Some(out)
    }
}

#[cfg(not(windows))]
pub(crate) fn sha256_hex_bcrypt(_data: &[u8]) -> Option<String> {
    None
}

pub(crate) fn sha256_hex(data: &[u8]) -> String {
    #[cfg(windows)]
    if data.len() >= 8192 {
        if let Some(s) = sha256_hex_bcrypt(data) {
            return s;
        }
    }
    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
        0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
    ];
    let bitlen = (data.len() as u64).wrapping_mul(8);
    let full = data.len() - data.len() % 64;
    for chunk in data[..full].chunks_exact(64) {
        sha256_compress(&mut h, chunk);
    }
    let rem = &data[full..];
    let mut tail = [0u8; 128];
    tail[..rem.len()].copy_from_slice(rem);
    tail[rem.len()] = 0x80;
    let tail_len = if rem.len() < 56 { 64 } else { 128 };
    tail[tail_len - 8..tail_len].copy_from_slice(&bitlen.to_be_bytes());
    for chunk in tail[..tail_len].chunks_exact(64) {
        sha256_compress(&mut h, chunk);
    }
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(64);
    for v in h {
        for shift in [28u32, 24, 20, 16, 12, 8, 4, 0] {
            out.push(HEX[((v >> shift) & 0xf) as usize] as char);
        }
    }
    out
}

// ---------------- cross-process target locks ----------------
// Read-modify-write on a target file is serialized across processes with an
// OS-released lock: Windows LockFileEx byte lock (Unix flock fallback) on a
// sidecar under %TEMP%\\forgers-locks keyed by sha256 of the canonical
// absolute target path. A killed process closes its handle, so the OS drops
// the lock and no stale lock can remain.

#[cfg(windows)]
#[repr(C)]
pub(crate) struct LockOverlapped {
    pub(crate) internal: usize,
    pub(crate) internal_high: usize,
    pub(crate) offset: u32,
    pub(crate) offset_high: u32,
    pub(crate) h_event: *mut std::ffi::c_void,
}

#[cfg(windows)]
extern "system" {
    fn LockFileEx(h: *mut std::ffi::c_void, flags: u32, reserved: u32, low: u32, high: u32, ov: *mut LockOverlapped) -> i32;
    fn UnlockFileEx(h: *mut std::ffi::c_void, reserved: u32, low: u32, high: u32, ov: *mut LockOverlapped) -> i32;
}

pub(crate) fn lock_key_for_path(path: &str, parent_cache: &mut HashMap<PathBuf, PathBuf>) -> String {
    let p = Path::new(path);
    let parent = p
        .parent()
        .filter(|x| !x.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    let canon_parent = match parent_cache.get(parent) {
        Some(c) => Some(c.clone()),
        None => {
            let c = std::fs::canonicalize(parent).ok();
            if let Some(ref cp) = c {
                parent_cache.insert(parent.to_path_buf(), cp.clone());
            }
            c
        }
    };
    let abs: PathBuf = match canon_parent {
        Some(cp) => match p.file_name() {
            Some(name) => cp.join(name),
            None => cp,
        },
        None => {
            if p.is_absolute() {
                p.to_path_buf()
            } else {
                std::env::current_dir()
                    .map(|d| d.join(p))
                    .unwrap_or_else(|_| p.to_path_buf())
            }
        }
    };
    let mut s = abs.to_string_lossy().into_owned();
    #[cfg(windows)]
    {
        s = s.to_lowercase();
    }
    sha256_hex(s.as_bytes())
}

// One shared lock file per process; each target key owns a 1-byte range at a
// 48-bit offset derived from the key. LockFileEx on the same handle at
// different offsets is independent, so acquiring a batch costs one open.
#[cfg(windows)]
pub(crate) fn lock_offset(key: &str) -> u64 {
    u64::from_str_radix(&key[..12], 16).unwrap_or(0) & 0x0000_FFFF_FFFF_FFFF
}

#[cfg(windows)]
pub(crate) static LOCK_HANDLE: std::sync::OnceLock<Result<std::fs::File, String>> = std::sync::OnceLock::new();

#[cfg(windows)]
pub(crate) fn global_lock_handle() -> Res<&'static std::fs::File> {
    let r = LOCK_HANDLE.get_or_init(|| {
        let dir = std::env::temp_dir().join("forgers-locks");
        std::fs::create_dir_all(&dir)
            .map_err(|e| format!("cannot create lock directory {}: {e}", dir.display()))?;
        let lp = dir.join("targets.lock");
        std::fs::OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .open(&lp)
            .map_err(|e| format!("cannot open lock file {}: {e}", lp.display()))
    });
    match r {
        Ok(f) => Ok(f),
        Err(e) => Err(e.clone()),
    }
}

#[cfg(windows)]
pub(crate) fn lock_byte(file: &std::fs::File, offset: u64) -> std::io::Result<()> {
    use std::os::windows::io::AsRawHandle;
    let mut ov = LockOverlapped {
        internal: 0,
        internal_high: 0,
        offset: offset as u32,
        offset_high: (offset >> 32) as u32,
        h_event: std::ptr::null_mut(),
    };
    // Blocking exclusive lock on the target's byte; released by Drop or by
    // the OS when this process exits or is killed.
    let ok = unsafe {
        LockFileEx(file.as_raw_handle() as *mut std::ffi::c_void, 0x2, 0, 1, 0, &mut ov)
    };
    if ok == 0 {
        Err(std::io::Error::last_os_error())
    } else {
        Ok(())
    }
}

#[cfg(windows)]
pub(crate) fn unlock_byte(file: &std::fs::File, offset: u64) {
    use std::os::windows::io::AsRawHandle;
    let mut ov = LockOverlapped {
        internal: 0,
        internal_high: 0,
        offset: offset as u32,
        offset_high: (offset >> 32) as u32,
        h_event: std::ptr::null_mut(),
    };
    unsafe {
        UnlockFileEx(file.as_raw_handle() as *mut std::ffi::c_void, 0, 1, 0, &mut ov);
    }
}

pub(crate) struct TargetLock {
    #[cfg(windows)]
    pub(crate) offset: u64,
    #[cfg(all(unix, not(windows)))]
    pub(crate) file: std::fs::File,
}

impl TargetLock {
    pub(crate) fn acquire(path: &str) -> Res<TargetLock> {
        let mut parent_cache: HashMap<PathBuf, PathBuf> = HashMap::new();
        let key = lock_key_for_path(path, &mut parent_cache);
        Self::acquire_key(&key, path)
    }

    pub(crate) fn acquire_key(key: &str, path: &str) -> Res<TargetLock> {
        #[cfg(windows)]
        {
            let file = global_lock_handle().map_err(|e| format!("{path}: {e}"))?;
            let offset = lock_offset(key);
            lock_byte(file, offset).map_err(|e| format!("{path}: cannot acquire lock: {e}"))?;
            Ok(TargetLock { offset })
        }
        #[cfg(all(unix, not(windows)))]
        {
            let dir = std::env::temp_dir().join("forgers-locks");
            std::fs::create_dir_all(&dir)
                .map_err(|e| format!("{path}: cannot create lock directory {}: {e}", dir.display()))?;
            let lp = dir.join(format!("{key}.lock"));
            let file = std::fs::OpenOptions::new()
                .read(true)
                .write(true)
                .create(true)
                .open(&lp)
                .map_err(|e| format!("{path}: cannot open lock file {}: {e}", lp.display()))?;
            use std::os::unix::io::AsRawFd;
            extern "C" {
                fn flock(fd: i32, op: i32) -> i32;
            }
            loop {
                if unsafe { flock(file.as_raw_fd(), 2) } == 0 {
                    break;
                }
                let err = std::io::Error::last_os_error();
                if err.kind() == std::io::ErrorKind::Interrupted {
                    continue;
                }
                return Err(format!("{path}: cannot acquire lock: {err}"));
            }
            Ok(TargetLock { file })
        }
        #[cfg(not(any(windows, unix)))]
        {
            let _ = (key, path);
            Ok(TargetLock {})
        }
    }
}

impl Drop for TargetLock {
    fn drop(&mut self) {
        #[cfg(windows)]
        {
            if let Some(Ok(file)) = LOCK_HANDLE.get() {
                unlock_byte(file, self.offset);
            }
        }
        #[cfg(all(unix, not(windows)))]
        {
            use std::os::unix::io::AsRawFd;
            extern "C" {
                fn flock(fd: i32, op: i32) -> i32;
            }
            unsafe {
                flock(self.file.as_raw_fd(), 8);
            }
        }
    }
}

// Locks a set of target paths in sorted key order (deadlock-free).
pub(crate) struct MultiLock {
    #[allow(dead_code)]
    pub(crate) locks: Vec<TargetLock>,
}

pub(crate) fn acquire_locks<'a, I: IntoIterator<Item = &'a str>>(paths: I) -> Res<MultiLock> {
    let mut entries: Vec<(String, String)> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    let mut parent_cache: HashMap<PathBuf, PathBuf> = HashMap::new();
    for p in paths {
        if p.is_empty() {
            continue;
        }
        let k = lock_key_for_path(p, &mut parent_cache);
        if seen.insert(k.clone()) {
            entries.push((k, p.to_string()));
        }
    }
    entries.sort_by(|a, b| a.0.cmp(&b.0));
    let mut locks = Vec::with_capacity(entries.len());
    for (k, p) in entries {
        locks.push(TargetLock::acquire_key(&k, &p)?);
    }
    Ok(MultiLock { locks })
}

// ---------------- text / file helpers ----------------
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Enc {
    Utf8,
    Utf16Le,
    Utf16Be,
    Latin1,
}

pub(crate) fn sniff_enc(raw: &[u8]) -> Enc {
    if raw.starts_with(&[0xFF, 0xFE]) {
        Enc::Utf16Le
    } else if raw.starts_with(&[0xFE, 0xFF]) {
        Enc::Utf16Be
    } else if raw.starts_with(BOM) {
        Enc::Utf8
    } else if raw[..raw.len().min(8192)].contains(&0) {
        Enc::Utf8
    } else if std::str::from_utf8(raw).is_ok() {
        Enc::Utf8
    } else {
        Enc::Latin1
    }
}

pub(crate) fn has_any_bom(raw: &[u8]) -> bool {
    raw.starts_with(BOM) || raw.starts_with(&[0xFF, 0xFE]) || raw.starts_with(&[0xFE, 0xFF])
}

pub(crate) fn binary_err(path: &str) -> String {
    format!("{path}: binary file (refusing to decode as text)")
}

pub(crate) fn decode_utf16_units(bytes: &[u8], big: bool, path: &str) -> Res<String> {
    if bytes.len() % 2 != 0 {
        return Err(format!("{path}: cannot decode as utf-16 text"));
    }
    let units: Vec<u16> = bytes
        .chunks_exact(2)
        .map(|c| {
            if big {
                u16::from_be_bytes([c[0], c[1]])
            } else {
                u16::from_le_bytes([c[0], c[1]])
            }
        })
        .collect();
    let mut s = String::with_capacity(bytes.len() / 2);
    for r in char::decode_utf16(units) {
        match r {
            Ok(ch) => s.push(ch),
            Err(_) => return Err(format!("{path}: cannot decode as utf-16 text")),
        }
    }
    Ok(s)
}

pub(crate) fn decode_strict(raw: &[u8], path: &str) -> Res<(String, Enc)> {
    let enc = sniff_enc(raw);
    match enc {
        Enc::Utf8 => {
            let bytes = if raw.starts_with(BOM) { &raw[BOM.len()..] } else { raw };
            let text = match std::str::from_utf8(bytes) {
                Ok(s) => s.to_string(),
                Err(_) => return Err(format!("{path}: cannot decode as utf-8 text")),
            };
            Ok((text, enc))
        }
        Enc::Utf16Le => Ok((decode_utf16_units(&raw[2..], false, path)?, enc)),
        Enc::Utf16Be => Ok((decode_utf16_units(&raw[2..], true, path)?, enc)),
        Enc::Latin1 => Ok((raw.iter().map(|&b| b as char).collect(), enc)),
    }
}

pub(crate) fn decode_target(raw: &[u8], path: &str) -> Res<(String, Enc)> {
    let enc = sniff_enc(raw);
    match enc {
        Enc::Utf8 => {
            let upto = raw.len().min(8192);
            if raw[..upto].contains(&0) {
                return Err(binary_err(path));
            }
            decode_strict(raw, path)
        }
        Enc::Utf16Le | Enc::Utf16Be => {
            let (text, e) = decode_strict(raw, path)?;
            if text.contains('\u{0}') {
                return Err(binary_err(path));
            }
            Ok((text, e))
        }
        Enc::Latin1 => decode_strict(raw, path),
    }
}

pub(crate) fn encode_text(text: &str, enc: Enc) -> Res<Vec<u8>> {
    let stripped = text.strip_prefix('\u{feff}').unwrap_or(text);
    match enc {
        Enc::Utf8 => Ok(stripped.as_bytes().to_vec()),
        Enc::Utf16Le => {
            let mut v = vec![0xFFu8, 0xFEu8];
            for u in stripped.encode_utf16() {
                v.extend_from_slice(&u.to_le_bytes());
            }
            Ok(v)
        }
        Enc::Utf16Be => {
            let mut v = vec![0xFEu8, 0xFFu8];
            for u in stripped.encode_utf16() {
                v.extend_from_slice(&u.to_be_bytes());
            }
            Ok(v)
        }
        Enc::Latin1 => {
            let mut v = Vec::with_capacity(stripped.len());
            for ch in stripped.chars() {
                let cp = ch as u32;
                if cp > 0xFF {
                    return Err("cannot encode as latin-1 text".to_string());
                }
                v.push(cp as u8);
            }
            Ok(v)
        }
    }
}

pub(crate) fn validate_encodable(text: &str, enc: Enc, path: &str) -> Res<()> {
    // UTF-8/UTF-16 encodings cannot fail; only Latin-1 needs the check
    // (avoids a full encode copy on every mutating op).
    if enc == Enc::Latin1 {
        for ch in text.chars() {
            if ch as u32 > 0xFF {
                return Err(format!("{path}: cannot encode as latin-1 text"));
            }
        }
    }
    Ok(())
}

pub(crate) fn read_raw(path: &str) -> Res<Vec<u8>> {
    std::fs::read(path).map_err(|e| format!("{path}: {e}"))
}

pub(crate) fn read_text(path: &str) -> Res<(String, Vec<u8>, Enc)> {
    let raw = read_raw(path)?;
    let (text, enc) = decode_target(&raw, path)?;
    Ok((text, raw, enc))
}

pub(crate) fn read_source_text(path: &str) -> Res<String> {
    let raw = read_raw(path)?;
    let (text, _) = decode_strict(&raw, path)?;
    Ok(text)
}

pub(crate) fn dominant_nl(text: &str) -> &'static str {
    if text.contains("\r\n") { "\r\n" } else { "\n" }
}

pub(crate) fn to_file_nl<'a>(fragment: &'a str, nl: &str) -> Cow<'a, str> {
    if !fragment.contains('\r') {
        if nl == "\r\n" && fragment.contains('\n') {
            Cow::Owned(fragment.replace('\n', "\r\n"))
        } else {
            Cow::Borrowed(fragment)
        }
    } else {
        let normalized = fragment.replace("\r\n", "\n").replace('\r', "\n");
        if nl == "\r\n" {
            Cow::Owned(normalized.replace('\n', "\r\n"))
        } else {
            Cow::Owned(normalized)
        }
    }
}

pub(crate) fn is_json_path(path: &str) -> bool {
    path.to_lowercase().ends_with(".json")
}

pub(crate) fn check_json(path: &str, text: &str) -> Res<()> {
    if is_json_path(path) {
        serde_json::from_str::<Value>(text).map_err(|e| format!("{path}: invalid JSON: {e}"))?;
    }
    Ok(())
}

pub(crate) fn check_json_tolerant(path: &str, text: &str) -> Res<()> {
    if is_json_path(path) {
        if serde_json::from_str::<Value>(text).is_ok() {
            return Ok(());
        }
        let masked = jsonc_mask(text);
        serde_json::from_str::<Value>(&masked)
            .map_err(|e| format!("{path}: invalid JSON: {e}"))?;
    }
    Ok(())
}

pub(crate) fn guard_hash(path: &str, raw: &[u8], cur_text: Option<&str>, enc: Enc, expected: &str) -> Res<()> {
    if !expected.is_empty() {
        let want = expected.to_lowercase();
        let actual = sha256_hex(raw);
        let mut ok = actual.starts_with(&want);
        if !ok {
            if let Some(t) = cur_text {
                if let Ok(enc_bytes) = encode_text(t, enc) {
                    if sha256_hex(&enc_bytes).starts_with(&want) {
                        ok = true;
                    }
                }
            }
        }
        if !ok {
            return Err(format!(
                "hash guard failed for {path} (expected {expected}, actual {})",
                &actual[..12]
            ));
        }
    }
    Ok(())
}

// ---------------- count guard + replace ----------------
#[derive(Clone, Debug)]
pub(crate) enum CountSpec {
    Any,
    Min(i64),
    Eq(i64),
}

pub(crate) fn parse_count(spec: &str) -> Res<CountSpec> {
    let s = spec.trim();
    if s == "any" {
        return Ok(CountSpec::Any);
    }
    if let Some(rest) = s.strip_prefix(">=") {
        let n: i64 = rest
            .trim()
            .parse()
            .map_err(|_| format!("invalid count spec {spec:?}"))?;
        return Ok(CountSpec::Min(n));
    }
    let n: i64 = s
        .parse()
        .map_err(|_| format!("invalid count spec {spec:?}"))?;
    Ok(CountSpec::Eq(n))
}

pub(crate) fn count_ok(found: usize, spec: &CountSpec) -> bool {
    match spec {
        CountSpec::Any => true,
        CountSpec::Min(n) => (found as i64) >= *n,
        CountSpec::Eq(n) => (found as i64) == *n,
    }
}

pub(crate) fn push_diff_line(out: &mut String, line: &str, full: bool) {
    if full || line.len() <= 200 {
        out.push_str(line);
        return;
    }
    let count = line.chars().count();
    if count <= 200 {
        out.push_str(line);
        return;
    }
    let cut = line.char_indices().nth(200).map(|(i, _)| i).unwrap_or(line.len());
    out.push_str(&line[..cut]);
    out.push_str(&format!("...[+{} chars]", count - 200));
}

// ---------------- unified diff (hand-rolled LCS) ----------------
pub(crate) fn format_range(start0: usize, count: usize) -> String {
    let beginning = start0 + 1;
    if count == 1 {
        format!("{beginning}")
    } else if count == 0 {
        format!("{},0", beginning - 1)
    } else {
        format!("{beginning},{count}")
    }
}

pub(crate) fn unified_diff(path: &str, old: &str, new: &str, full: bool) -> String {
    if old == new {
        return String::new();
    }
    let nl: &str = if old.is_empty() {
        "\n"
    } else {
        dominant_nl(old)
    };
    let a: Vec<&str> = old.lines().collect();
    let b: Vec<&str> = new.lines().collect();
    let old_no_nl = !old.is_empty() && !old.ends_with('\n');
    let new_no_nl = !new.is_empty() && !new.ends_with('\n');
    let a_len = a.len();
    let b_len = b.len();
    let lines_eq = |i: usize, j: usize| -> bool {
        if a.get(i) != b.get(j) {
            return false;
        }
        let ah = !(old_no_nl && i + 1 == a_len);
        let bh = !(new_no_nl && j + 1 == b_len);
        ah == bh
    };
    let ctx_marker = |ai: usize, bi: usize| -> bool {
        (old_no_nl && ai + 1 == a_len) || (new_no_nl && bi + 1 == b_len)
    };
    // Trim common prefix/suffix lines first: identical ' ' ops, LCS only on the middle.
    let mut pre = 0usize;
    while pre < a.len().min(b.len()) && lines_eq(pre, pre) {
        pre += 1;
    }
    let mut suf = 0usize;
    while suf < (a.len() - pre).min(b.len() - pre)
        && lines_eq(a.len() - 1 - suf, b.len() - 1 - suf)
    {
        suf += 1;
    }
    let a_mid = &a[pre..a.len() - suf];
    let b_mid = &b[pre..b.len() - suf];
    // ops: (tag, line, no-nl-marker-after) tag in ' ', '-', '+'
    let mut ops: Vec<(char, &str, bool)> = Vec::new();
    for k in 0..pre {
        ops.push((' ', a[k], ctx_marker(k, k)));
    }
    let too_big = (a_mid.len() + 1).saturating_mul(b_mid.len() + 1) > 4_000_000;
    if too_big {
        for (k, l) in a_mid.iter().enumerate() {
            let ai = pre + k;
            ops.push(('-', l, old_no_nl && ai + 1 == a_len));
        }
        for (k, l) in b_mid.iter().enumerate() {
            let bi = pre + k;
            ops.push(('+', l, new_no_nl && bi + 1 == b_len));
        }
    } else {
        let n = a_mid.len();
        let m = b_mid.len();
        let mut dp = vec![vec![0u32; m + 1]; n + 1];
        for i in 1..=n {
            for j in 1..=m {
                dp[i][j] = if lines_eq(pre + i - 1, pre + j - 1) {
                    dp[i - 1][j - 1] + 1
                } else {
                    dp[i - 1][j].max(dp[i][j - 1])
                };
            }
        }
        let mut rev: Vec<(char, &str, bool)> = Vec::new();
        let (mut i, mut j) = (n, m);
        while i > 0 || j > 0 {
            if i > 0 && j > 0 && lines_eq(pre + i - 1, pre + j - 1) {
                let ai = pre + i - 1;
                let bi = pre + j - 1;
                rev.push((' ', a_mid[i - 1], ctx_marker(ai, bi)));
                i -= 1;
                j -= 1;
            } else if j > 0 && (i == 0 || dp[i][j - 1] >= dp[i - 1][j]) {
                let bi = pre + j - 1;
                rev.push(('+', b_mid[j - 1], new_no_nl && bi + 1 == b_len));
                j -= 1;
            } else {
                let ai = pre + i - 1;
                rev.push(('-', a_mid[i - 1], old_no_nl && ai + 1 == a_len));
                i -= 1;
            }
        }
        rev.reverse();
        ops.extend(rev);
    }
    for s_off in 0..suf {
        let ai = a.len() - suf + s_off;
        let bi = b.len() - suf + s_off;
        ops.push((' ', a[ai], ctx_marker(ai, bi)));
    }
    let ctx: usize = 3;
    let change_idx: Vec<usize> = ops
        .iter()
        .enumerate()
        .filter(|(_, (t, _, _))| *t != ' ')
        .map(|(i, _)| i)
        .collect();
    if change_idx.is_empty() {
        return String::new();
    }
    // group changes into hunks (merge when gap of equal ops <= 2*ctx)
    let mut hunks: Vec<(usize, usize)> = Vec::new(); // (start_op, end_op_exclusive)
    let mut h_start = change_idx[0].saturating_sub(ctx);
    let mut h_last_change = change_idx[0];
    for &ci in &change_idx[1..] {
        if ci - h_last_change - 1 <= 2 * ctx {
            h_last_change = ci;
        } else {
            hunks.push((h_start, (h_last_change + ctx + 1).min(ops.len())));
            h_start = ci.saturating_sub(ctx);
            h_last_change = ci;
        }
    }
    hunks.push((h_start, (h_last_change + ctx + 1).min(ops.len())));
    // prefix counts of old/new lines consumed before each op index
    let mut old_before = vec![0usize; ops.len() + 1];
    let mut new_before = vec![0usize; ops.len() + 1];
    for (i, (t, _, _)) in ops.iter().enumerate() {
        old_before[i + 1] = old_before[i] + if *t == '+' { 0 } else { 1 };
        new_before[i + 1] = new_before[i] + if *t == '-' { 0 } else { 1 };
    }
    let mut out = String::with_capacity(old.len() + new.len() + 64);
    out.push_str(&format!("--- {path}{nl}+++ {path}{nl}"));
    for (s, e) in hunks {
        let oc = old_before[e] - old_before[s];
        let nc = new_before[e] - new_before[s];
        out.push_str(&format!(
            "@@ -{} +{} @@{nl}",
            format_range(old_before[s], oc),
            format_range(new_before[s], nc)
        ));
        for (t, line, marker) in &ops[s..e] {
            out.push(*t);
            // Content lines only (the ---/+++/@@ headers above are never
            // elided): cap at 200 unicode scalars unless opted out.
            push_diff_line(&mut out, line, full);
            // A final line without a newline terminates with LF (and so
            // does its marker) even in CRLF patches, matching git diff.
            let term = if *marker { "\n" } else { nl };
            out.push_str(term);
            if *marker {
                out.push_str("\\ No newline at end of file");
                out.push_str("\n");
            }
        }
    }
    out
}

pub(crate) fn delete_diff(path: &str, old: &str, full: bool) -> String {
    let nl: &str = if old.is_empty() {
        "\n"
    } else {
        dominant_nl(old)
    };
    let lines: Vec<&str> = old.lines().collect();
    let mut out = String::with_capacity(old.len() + 96);
    out.push_str(&format!(
        "--- a/{path}{nl}+++ /dev/null{nl}@@ -{} +0,0 @@{nl}",
        format_range(0, lines.len())
    ));
    let no_nl = !old.is_empty() && !old.ends_with('\n') && !lines.is_empty();
    for (idx, line) in lines.iter().enumerate() {
        out.push('-');
        push_diff_line(&mut out, line, full);
        if no_nl && idx + 1 == lines.len() {
            out.push('\n');
        } else {
            out.push_str(nl);
        }
    }
    if no_nl {
        out.push_str("\\ No newline at end of file");
        out.push('\n');
    }
    out
}

pub(crate) fn creation_diff(path: &str, new: &str, full: bool, nl: &str) -> String {
    let lines: Vec<&str> = new.lines().collect();
    let mut out = String::with_capacity(new.len() + 96);
    out.push_str(&format!(
        "--- /dev/null{nl}+++ b/{path}{nl}@@ -0,0 +{} @@{nl}",
        format_range(0, lines.len())
    ));
    let no_nl = !new.is_empty() && !new.ends_with('\n') && !lines.is_empty();
    for (idx, line) in lines.iter().enumerate() {
        out.push('+');
        push_diff_line(&mut out, line, full);
        if no_nl && idx + 1 == lines.len() {
            out.push('\n');
        } else {
            out.push_str(nl);
        }
    }
    if no_nl {
        out.push_str("\\ No newline at end of file");
        out.push('\n');
    }
    out
}

// ---------------- CLI argument parsing ----------------
pub(crate) struct Parsed {
    pub(crate) pos: Vec<String>,
    pub(crate) flags: HashMap<String, Option<String>>,
}

impl Parsed {
    pub(crate) fn get(&self, name: &str) -> Option<&str> {
        self.flags.get(name).and_then(|v| v.as_deref())
    }
    pub(crate) fn get_any(&self, names: &[&str]) -> Option<&str> {
        for n in names {
            if let Some(v) = self.get(n) {
                return Some(v);
            }
        }
        None
    }
    pub(crate) fn has(&self, name: &str) -> bool {
        self.flags.contains_key(name)
    }
}

pub(crate) fn parse_cli(
    args: &[String],
    value_flags: &[&str],
    bool_flags: &[&str],
    literal_slots: usize,
    max_pos: usize,
) -> Res<Parsed> {
    let mut pos: Vec<String> = Vec::new();
    let mut flags: HashMap<String, Option<String>> = HashMap::new();
    let mut i = 0usize;
    let mut after_ddash = false;
    while i < args.len() {
        let tok = &args[i];
        if after_ddash {
            pos.push(tok.clone());
            i += 1;
            continue;
        }
        if tok == "--" {
            after_ddash = true;
            i += 1;
            continue;
        }
        if let Some(rest) = tok.strip_prefix("--") {
            let (name, inline_val): (&str, Option<String>) = match rest.split_once('=') {
                Some((n, v)) => (n, Some(v.to_string())),
                None => (rest, None),
            };
            if value_flags.contains(&name) {
                let val = match inline_val {
                    Some(v) => v,
                    None => {
                        i += 1;
                        if i >= args.len() {
                            return Err(format!("flag --{name} needs a value"));
                        }
                        args[i].clone()
                    }
                };
                flags.insert(name.to_string(), Some(val));
            } else if bool_flags.contains(&name) {
                flags.insert(name.to_string(), Some(String::new()));
            } else if name != "help" && pos.len() < literal_slots {
                // v6.1 arity-literal: unknown dash token fills an open
                // required positional slot verbatim.
                pos.push(tok.clone());
            } else {
                return Err(format!("unknown flag --{name}"));
            }
            i += 1;
            continue;
        }
        if tok.starts_with('-') && tok.len() > 1 && tok != "-" {
            // short flags: only -i carries meaning in this tool
            let chars: Vec<char> = tok[1..].chars().collect();
            let known = bool_flags.contains(&"ignore-case") && chars.iter().all(|c| *c == 'i');
            if known {
                flags.insert("ignore-case".to_string(), Some(String::new()));
            } else if tok.as_str() != "-h" && pos.len() < literal_slots {
                pos.push(tok.clone());
            } else {
                return Err(format!("unknown flag {tok}"));
            }
            i += 1;
            continue;
        }
        pos.push(tok.clone());
        i += 1;
    }
    if pos.len() > max_pos {
        return Err(format!("unexpected extra positional {}", pos[max_pos]));
    }
    Ok(Parsed { pos, flags })
}

pub(crate) fn cli_fail(msg: &str) -> i32 {
    eprintln!("{}: error: {msg}", crate::prog());
    2
}

pub(crate) const USAGE: &str = "editrs - BOM-proof atomic editor + read/write/exec wrapper\n\
commands:\n\
  replace FILE OLD NEW [--count=SPEC] [--hash=PREFIX] [--dry-run] [--no-backup] [--no-fsync]\n\
  set FILE KEY VALUE [--type=auto|str|int|bool|float] [--hash=PREFIX] [--no-backup] [--dry-run]\n\
  toml-set FILE KEY VALUE [--type=auto|str|int|bool|float] [--hash=PREFIX] [--no-backup]\n\
  env-set FILE KEY VALUE [--hash=PREFIX] [--no-backup]\n\
  delete FILE [--no-backup] [--hash=PREFIX]\n\
  rename FROM TO [--hash=PREFIX]\n\
  batch --ops FILE-or-dash [--no-diff] [--full] [--no-backup] [--no-fsync]\n\
  read FILE [--head=N | --tail=N | --lines=A-B] [--full]\n\
  grep PATTERN FILE... [-i] [--max=N] [--glob=PATTERN] [--full]\n\
  glob PATTERN... [--root=DIR]\n\
  regex FILE PATTERN REPL [--count=SPEC] [--hash=PREFIX] [--dry-run] [--no-backup] [--no-fsync]\n\
  hash FILE...\n\
  check FILE...\n\
  serve\n\
  write FILE (--from F | --text T) [--hash=PREFIX] [--no-backup] [--no-fsync]\n\
  append FILE (--from F | --text T) [--hash=PREFIX] [--no-backup] [--no-fsync]\n\
  strip-bom FILE...";

pub(crate) fn hash_guard_cli(path: &str, raw: &[u8], cur_text: Option<&str>, enc: Enc, parsed: &Parsed) -> Result<(), i32> {
    if let Some(exp) = parsed.get_any(&["hash", "expect-hash"]) {
        if let Err(e) = guard_hash(path, raw, cur_text, enc, exp) {
            eprintln!("{}: error: {path}: {e}; file untouched", crate::prog());
            return Err(2);
        }
    }
    Ok(())
}

pub(crate) fn parse_i64_flag(parsed: &Parsed, name: &str) -> Result<Option<i64>, i32> {
    match parsed.get(name) {
        None => Ok(None),
        Some(v) => match v.trim().parse::<i64>() {
            Ok(n) => Ok(Some(n)),
            Err(_) => Err(cli_fail(&format!("invalid --{name} value {v:?}"))),
        },
    }
}

pub(crate) fn write_stdout_all(data: &str) {
    #[cfg(windows)]
    {
        use std::os::windows::io::FromRawHandle;
        extern "system" {
            fn GetStdHandle(n_std_handle: u32) -> *mut std::ffi::c_void;
        }
        let h = unsafe { GetStdHandle((-11i32) as u32) };
        if !h.is_null() && h != (-1isize) as *mut std::ffi::c_void {
            let mut f = std::mem::ManuallyDrop::new(unsafe { std::fs::File::from_raw_handle(h) });
            if f.write_all(data.as_bytes()).is_ok() {
                return;
            }
        }
    }
    print!("{data}");
    let _ = std::io::stdout().flush();
}

