//! Unicode canonical normalisation (NFD) + case folding used as a match key.
//!
//! We do not need NFC: two strings are canonically equivalent iff their NFD
//! forms are identical, and NFD is much simpler to implement (no composition
//! exclusions).  Both indexed names and queries go through exactly this
//! function, so NFC/NFD pairs collapse onto the same key.

#[path = "norm_table.rs"]
mod norm_table;

use norm_table::{CCC_KEYS, CCC_VALS, DECOMP_KEYS, DECOMP_VALS};

#[inline]
fn decomp_of(c: u32) -> Option<&'static [u32; 4]> {
    match DECOMP_KEYS.binary_search(&c) {
        Ok(i) => Some(&DECOMP_VALS[i]),
        Err(_) => None,
    }
}

#[inline]
fn combining_class(c: u32) -> u8 {
    match CCC_KEYS.binary_search(&c) {
        Ok(i) => CCC_VALS[i],
        Err(_) => 0,
    }
}

const S_BASE: u32 = 0xAC00;
const L_BASE: u32 = 0x1100;
const V_BASE: u32 = 0x1161;
const T_BASE: u32 = 0x11A7;
const L_COUNT: u32 = 19;
const V_COUNT: u32 = 21;
const T_COUNT: u32 = 28;
const N_COUNT: u32 = V_COUNT * T_COUNT;
const S_COUNT: u32 = L_COUNT * N_COUNT;

fn push_nfd(out: &mut Vec<u32>, cp: u32, depth: u32) {
    if (S_BASE..S_BASE + S_COUNT).contains(&cp) {
        let si = cp - S_BASE;
        out.push(L_BASE + si / N_COUNT);
        out.push(V_BASE + (si % N_COUNT) / T_COUNT);
        let t = si % T_COUNT;
        if t != 0 {
            out.push(T_BASE + t);
        }
        return;
    }
    if depth < 8 {
        if let Some(d) = decomp_of(cp) {
            for &x in d.iter() {
                if x == 0 {
                    break;
                }
                push_nfd(out, x, depth + 1);
            }
            return;
        }
    }
    out.push(cp);
}

/// Canonical ordering: stable-sort every run of non-starters by combining class.
fn canonical_order(buf: &mut [u32]) {
    let mut i = 0;
    while i < buf.len() {
        if combining_class(buf[i]) == 0 {
            i += 1;
            continue;
        }
        let start = i;
        let mut end = i;
        while end < buf.len() && combining_class(buf[end]) != 0 {
            end += 1;
        }
        for a in start + 1..end {
            let v = buf[a];
            let cv = combining_class(v);
            let mut b = a;
            while b > start && combining_class(buf[b - 1]) > cv {
                buf[b] = buf[b - 1];
                b -= 1;
            }
            buf[b] = v;
        }
        i = end;
    }
}

/// Canonical match key: NFD -> lowercase -> NFD again -> canonical order.
pub fn fold(s: &str) -> String {
    let mut a: Vec<u32> = Vec::with_capacity(s.len() + 4);
    for ch in s.chars() {
        push_nfd(&mut a, ch as u32, 0);
    }
    canonical_order(&mut a);

    let mut b: Vec<u32> = Vec::with_capacity(a.len() + 4);
    for cp in a {
        match char::from_u32(cp) {
            Some(c) => {
                for lc in c.to_lowercase() {
                    b.push(lc as u32);
                }
            }
            None => b.push(cp),
        }
    }

    let mut c: Vec<u32> = Vec::with_capacity(b.len() + 4);
    for cp in b {
        push_nfd(&mut c, cp, 0);
    }
    canonical_order(&mut c);

    let mut out = String::with_capacity(c.len());
    for cp in c {
        if let Some(ch) = char::from_u32(cp) {
            out.push(ch);
        }
    }
    out
}

/// Fold raw bytes that may not be valid UTF-8 (macOS allows arbitrary bytes).
pub fn fold_bytes(b: &[u8]) -> Vec<u8> {
    match std::str::from_utf8(b) {
        Ok(s) => fold(s).into_bytes(),
        Err(_) => fold(&String::from_utf8_lossy(b)).into_bytes(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nfc_nfd_equivalence() {
        let nfc = fold("caf\u{e9}");
        let nfd = fold("cafe\u{301}");
        assert_eq!(nfc, nfd);
        assert_eq!(fold("Z\u{fc}rich"), fold("Zu\u{308}rich"));
        assert_eq!(fold("NA\u{cf}VE"), "nai\u{308}ve");
    }
}
