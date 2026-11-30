//! On-disk index format + substring query engine.
//!
//! Layout (all little endian, every section 4-byte aligned):
//!
//!   header  : magic "BOLTIDX\x01", u32 n_files, n_grams, n_postings, n_dirs,
//!             then 10 x (u64 offset, u64 length) section descriptors
//!   paths   : concatenated absolute path bytes (original on-disk bytes)
//!   poff    : u32[n+1]   offsets into paths
//!   names   : concatenated folded basenames (NFD + lowercase)
//!   noff    : u32[n+1]   offsets into names
//!   gk      : u32[g]     sorted trigram keys (b0<<16 | b1<<8 | b2)
//!   gs      : u32[g+1]   posting-list start offsets
//!   post    : u32[p]     entry ids, ascending inside each list
//!   root    : bytes      indexed root path
//!   dblob   : bytes      concatenated directory paths (including empty ones)
//!   doff    : u32[nd+1]
//!
//! A query is folded the same way the names were, then the rarest trigram of
//! the query selects a candidate posting list which is verified by a real
//! substring test.  That keeps the per-query candidate set around ~100 for
//! this corpus instead of 200k.

use std::fs;
use std::io::Write;
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};

use crate::norm;

const MAGIC: &[u8; 8] = b"BOLTIDX\x01";
const HEADER: usize = 192;
const NSEC: usize = 10;

fn align4(v: usize) -> usize {
    (v + 3) & !3
}

fn as_bytes(v: &[u32]) -> &[u8] {
    unsafe { std::slice::from_raw_parts(v.as_ptr() as *const u8, v.len() * 4) }
}

/// Build-time index (owned, mutable).
pub struct Index {
    pub files: Vec<PathBuf>,
    pub dirs: Vec<PathBuf>,
    paths: Vec<u8>,
    path_off: Vec<u32>,
    names: Vec<u8>,
    name_off: Vec<u32>,
    gk: Vec<u32>,
    gs: Vec<u32>,
    post: Vec<u32>,
    root: Vec<u8>,
    dblob: Vec<u8>,
    doff: Vec<u32>,
}

impl Index {
    pub fn build(root: &Path, files: Vec<PathBuf>, dirs: Vec<PathBuf>) -> Index {
        let n = files.len();
        let mut paths = Vec::with_capacity(n * 56);
        let mut path_off = Vec::with_capacity(n + 1);
        let mut names = Vec::with_capacity(n * 20);
        let mut name_off = Vec::with_capacity(n + 1);
        let mut keys: Vec<u64> = Vec::with_capacity(n * 18);

        for (i, p) in files.iter().enumerate() {
            path_off.push(paths.len() as u32);
            paths.extend_from_slice(p.as_os_str().as_bytes());

            name_off.push(names.len() as u32);
            let base = p.file_name().map(|s| s.as_bytes()).unwrap_or(b"");
            let folded = norm::fold_bytes(base);
            if folded.len() >= 3 {
                let mut prev: u32 = u32::MAX;
                for w in folded.windows(3) {
                    let g = ((w[0] as u32) << 16) | ((w[1] as u32) << 8) | (w[2] as u32);
                    if g != prev {
                        keys.push(((g as u64) << 32) | (i as u64));
                        prev = g;
                    }
                }
            }
            names.extend_from_slice(&folded);
        }
        path_off.push(paths.len() as u32);
        name_off.push(names.len() as u32);

        keys.sort_unstable();

        let mut gk: Vec<u32> = Vec::new();
        let mut gs: Vec<u32> = Vec::new();
        let mut post: Vec<u32> = Vec::with_capacity(keys.len());
        let mut prev_g: u32 = u32::MAX;
        let mut prev_id: u32 = u32::MAX;
        for k in keys.iter() {
            let g = (k >> 32) as u32;
            let id = *k as u32;
            if g != prev_g {
                gk.push(g);
                gs.push(post.len() as u32);
                prev_g = g;
                prev_id = u32::MAX;
            }
            if id != prev_id {
                post.push(id);
                prev_id = id;
            }
        }
        gs.push(post.len() as u32);
        drop(keys);

        let mut dblob = Vec::with_capacity(dirs.len() * 48);
        let mut doff = Vec::with_capacity(dirs.len() + 1);
        for d in dirs.iter() {
            doff.push(dblob.len() as u32);
            dblob.extend_from_slice(d.as_os_str().as_bytes());
        }
        doff.push(dblob.len() as u32);

        Index {
            files,
            dirs,
            paths,
            path_off,
            names,
            name_off,
            gk,
            gs,
            post,
            root: root.as_os_str().as_bytes().to_vec(),
            dblob,
            doff,
        }
    }

    /// Write the database atomically.
    ///
    /// Sections are streamed straight to the temp file instead of being
    /// assembled in one big buffer: on a real home directory that buffer would
    /// have been hundreds of megabytes of pure copy.
    pub fn save(&self, db: &Path) -> std::io::Result<()> {
        let secs: [&[u8]; NSEC] = [
            &self.paths,
            as_bytes(&self.path_off),
            &self.names,
            as_bytes(&self.name_off),
            as_bytes(&self.gk),
            as_bytes(&self.gs),
            as_bytes(&self.post),
            &self.root,
            &self.dblob,
            as_bytes(&self.doff),
        ];

        let mut header = [0u8; HEADER];
        header[0..8].copy_from_slice(MAGIC);
        header[8..12].copy_from_slice(&(self.files.len() as u32).to_le_bytes());
        header[12..16].copy_from_slice(&(self.gk.len() as u32).to_le_bytes());
        header[16..20].copy_from_slice(&(self.post.len() as u32).to_le_bytes());
        header[20..24].copy_from_slice(&(self.dirs.len() as u32).to_le_bytes());

        let mut off = HEADER;
        let mut desc = [(0usize, 0usize); NSEC];
        for (i, b) in secs.iter().enumerate() {
            desc[i] = (off, b.len());
            off += align4(b.len());
        }
        for (i, (o, l)) in desc.iter().enumerate() {
            let slot = 24 + i * 16;
            header[slot..slot + 8].copy_from_slice(&(*o as u64).to_le_bytes());
            header[slot + 8..slot + 16].copy_from_slice(&(*l as u64).to_le_bytes());
        }

        let mut tmp = db.as_os_str().to_os_string();
        tmp.push(format!(".tmp.{}", std::process::id()));
        let tmp = PathBuf::from(tmp);
        {
            let f = fs::File::create(&tmp)?;
            let mut w = std::io::BufWriter::with_capacity(1 << 20, f);
            w.write_all(&header)?;
            for b in secs.iter() {
                w.write_all(b)?;
                let pad = align4(b.len()) - b.len();
                if pad > 0 {
                    w.write_all(&ZEROS[..pad])?;
                }
            }
            w.flush()?;
        }
        fs::rename(&tmp, db)?;
        Ok(())
    }
}

const ZEROS: [u8; 4] = [0u8; 4];

/// Read-only query view of the index (loaded once, kept in one aligned buffer).
pub struct Db {
    buf: Vec<u32>,
    pub n: usize,
    pub nd: usize,
    root: Vec<u8>,
    o_paths: usize,
    o_poff: usize,
    o_names: usize,
    o_noff: usize,
    o_gk: usize,
    l_gk: usize,
    o_gs: usize,
    o_post: usize,
    l_post: usize,
    o_dblob: usize,
    l_dblob: usize,
    o_doff: usize,
}

impl Db {
    pub fn load(path: &Path) -> std::io::Result<Db> {
        let mut bytes = fs::read(path)?;
        if bytes.len() < HEADER {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidData,
                "db too small",
            ));
        }
        if &bytes[0..8] != MAGIC {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidData,
                "bad magic (rebuild the index)",
            ));
        }
        let rd_u32 = |b: &[u8], o: usize| u32::from_le_bytes([b[o], b[o + 1], b[o + 2], b[o + 3]]) as usize;
        let rd_u64 = |b: &[u8], o: usize| {
            u64::from_le_bytes([
                b[o], b[o + 1], b[o + 2], b[o + 3], b[o + 4], b[o + 5], b[o + 6], b[o + 7],
            ]) as usize
        };
        let n = rd_u32(&bytes, 8);
        let nd = rd_u32(&bytes, 20);
        let mut sec = [(0usize, 0usize); NSEC];
        for (i, s) in sec.iter_mut().enumerate() {
            *s = (rd_u64(&bytes, 24 + i * 16), rd_u64(&bytes, 32 + i * 16));
        }

        // Copy into a 4-byte aligned buffer so the u32 arrays can be viewed in
        // place with no per-element decoding.
        let nwords = (bytes.len() + 3) / 4;
        let mut buf: Vec<u32> = vec![0u32; nwords];
        unsafe {
            std::ptr::copy_nonoverlapping(bytes.as_ptr(), buf.as_mut_ptr() as *mut u8, bytes.len());
        }
        bytes.clear();

        let ptr = buf.as_ptr() as *const u8;
        let root = unsafe { std::slice::from_raw_parts(ptr.add(sec[7].0), sec[7].1) }.to_vec();

        Ok(Db {
            buf,
            n,
            nd,
            root,
            o_paths: sec[0].0,
            o_poff: sec[1].0,
            o_names: sec[2].0,
            o_noff: sec[3].0,
            o_gk: sec[4].0,
            l_gk: sec[4].1 / 4,
            o_gs: sec[5].0,
            o_post: sec[6].0,
            l_post: sec[6].1 / 4,
            o_dblob: sec[8].0,
            l_dblob: sec[8].1,
            o_doff: sec[9].0,
        })
    }

    #[inline]
    fn bytes_at(&self, off: usize, len: usize) -> &[u8] {
        unsafe { std::slice::from_raw_parts((self.buf.as_ptr() as *const u8).add(off), len) }
    }

    #[inline]
    fn u32s_at(&self, off: usize, len: usize) -> &[u32] {
        unsafe { std::slice::from_raw_parts((self.buf.as_ptr() as *const u32).add(off / 4), len) }
    }

    #[inline]
    pub fn path_of(&self, id: usize) -> &[u8] {
        let off = self.u32s_at(self.o_poff, self.n + 1);
        let s = off[id] as usize;
        let e = off[id + 1] as usize;
        self.bytes_at(self.o_paths + s, e - s)
    }

    #[inline]
    fn name_of(&self, id: usize) -> &[u8] {
        let off = self.u32s_at(self.o_noff, self.n + 1);
        let s = off[id] as usize;
        let e = off[id + 1] as usize;
        self.bytes_at(self.o_names + s, e - s)
    }

    pub fn root_path(&self) -> PathBuf {
        PathBuf::from(std::ffi::OsStr::from_bytes(&self.root))
    }

    pub fn dir_paths(&self) -> Vec<PathBuf> {
        let off = self.u32s_at(self.o_doff, self.nd + 1);
        let blob = self.bytes_at(self.o_dblob, self.l_dblob);
        let mut out = Vec::with_capacity(self.nd);
        for i in 0..self.nd {
            let s = off[i] as usize;
            let e = off[i + 1] as usize;
            out.push(PathBuf::from(std::ffi::OsStr::from_bytes(&blob[s..e])));
        }
        out
    }

    pub fn file_paths(&self) -> Vec<PathBuf> {
        let mut out = Vec::with_capacity(self.n);
        for i in 0..self.n {
            out.push(PathBuf::from(std::ffi::OsStr::from_bytes(self.path_of(i))));
        }
        out
    }

    /// Folded query -> up to `limit` entry ids, prefix matches first.
    ///
    /// Ranking, in order: prefix hits before substring hits, then shortest
    /// stem, then shallowest path, then shortest name, then path.  "Shortest
    /// stem" is what puts `notes.md` above `my-notes-archive.md` for `notes`;
    /// "shallowest" puts a real file above the copies that backup and
    /// snapshot directories accumulate at depth.
    pub fn search(&self, query: &[u8], limit: usize) -> Vec<u32> {
        if limit == 0 || self.n == 0 || query.is_empty() {
            return Vec::new();
        }
        let mut pre: Vec<(u64, u32)> = Vec::new();
        let mut sub: Vec<(u64, u32)> = Vec::new();
        const CAP: usize = 8192;

        if query.len() >= 3 && self.l_gk > 0 {
            let gk = self.u32s_at(self.o_gk, self.l_gk);
            let gs = self.u32s_at(self.o_gs, self.l_gk + 1);
            let post = self.u32s_at(self.o_post, self.l_post);

            // The rarest trigram of the query gives the smallest candidate list.
            let mut best: Option<(usize, usize)> = None;
            for w in query.windows(3) {
                let g = ((w[0] as u32) << 16) | ((w[1] as u32) << 8) | (w[2] as u32);
                match gk.binary_search(&g) {
                    Ok(i) => {
                        let s = gs[i] as usize;
                        let len = gs[i + 1] as usize - s;
                        if len == 0 {
                            return Vec::new();
                        }
                        if best.map_or(true, |(_, bl)| len < bl) {
                            best = Some((s, len));
                        }
                    }
                    Err(_) => return Vec::new(),
                }
            }
            if let Some((s, len)) = best {
                let mut last = u32::MAX;
                for &id in &post[s..s + len] {
                    if id == last {
                        continue;
                    }
                    last = id;
                    if id as usize >= self.n {
                        continue;
                    }
                    let name = self.name_of(id as usize);
                    if contains(name, query) {
                        let key = self.sort_key(id as usize);
                        if name.starts_with(query) {
                            if pre.len() < CAP {
                                pre.push((key, id));
                            }
                        } else if sub.len() < CAP {
                            sub.push((key, id));
                        }
                    }
                }
            }
        } else {
            for id in 0..self.n {
                let name = self.name_of(id);
                if contains(name, query) {
                    let key = self.sort_key(id);
                    if name.starts_with(query) {
                        if pre.len() < CAP {
                            pre.push((key, id as u32));
                        }
                    } else if sub.len() < CAP {
                        sub.push((key, id as u32));
                    }
                }
            }
        }

        pre.sort_unstable_by(|a, b| a.0.cmp(&b.0).then_with(|| self.path_of(a.1 as usize).cmp(self.path_of(b.1 as usize))));
        sub.sort_unstable_by(|a, b| a.0.cmp(&b.0).then_with(|| self.path_of(a.1 as usize).cmp(self.path_of(b.1 as usize))));

        let mut out: Vec<u32> = Vec::with_capacity(limit);
        out.extend(pre.into_iter().take(limit).map(|e| e.1));
        if out.len() < limit {
            out.extend(sub.into_iter().take(limit - out.len()).map(|e| e.1));
        }
        out
    }

    /// Packed ordering key: stem length (24 bits) | depth (16) | name length (24).
    /// One u64 comparison resolves almost every tie without touching strings.
    #[inline]
    fn sort_key(&self, id: usize) -> u64 {
        let name = self.name_of(id);
        let path = self.path_of(id);
        let sl = match name.iter().rposition(|&c| c == b'.') {
            Some(i) if i > 0 => i,
            _ => name.len(),
        } as u64;
        let d = path.iter().filter(|&&c| c == b'/').count() as u64;
        (sl << 40) | (d << 24) | (name.len() as u64 & 0xff_ffff)
    }
}

#[inline]
pub fn contains(hay: &[u8], needle: &[u8]) -> bool {
    if needle.is_empty() {
        return true;
    }
    if needle.len() > hay.len() {
        return false;
    }
    let n0 = needle[0];
    let last = hay.len() - needle.len();
    let mut i = 0usize;
    while i <= last {
        while i <= last && hay[i] != n0 {
            i += 1;
        }
        if i > last {
            return false;
        }
        if &hay[i..i + needle.len()] == needle {
            return true;
        }
        i += 1;
    }
    false
}
