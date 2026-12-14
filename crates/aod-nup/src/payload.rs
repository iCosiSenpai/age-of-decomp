//! The game files that stay in the player's .nup. The build takes the compressed files out of it, checking each, and
//! leaves the uncompressed ones, most of the 47 GB, where they are: the game reads them while it plays. Nothing read
//! them before, so a copy that stopped before its end passed the setup, whose checks read the table at the file's
//! start, and the game ended hours later at the first file in the missing part (GitHub #105: the last 214 MB of the
//! .nup were zeros, and in them the film after a boss).

use crate::profile::{GameProfile, choose};
use crate::{Nup, Result};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::path::Path;

const BLOCK: usize = 4 << 20;
/// An empty end shorter than this is not named: it says nothing about how the copy was made.
const EMPTY_END: u64 = 1 << 20;

/// One uncompressed file of the game, as the .nup's own table describes it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Piece {
    pub name: String,
    pub offset: u64,
    pub size: u64,
    pub sha256: [u8; 32],
}

/// What is wrong with the player's copy.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Damage {
    pub name: String,
    /// How many bytes at the end of the .nup are zero: what a copy that stopped leaves in a file made in its full size.
    pub empty_end: u64,
    /// The system's words when the drive could not give the bytes at all.
    pub unreadable: Option<String>,
}

impl Damage {
    /// The missing megabytes of a copy that stopped before its end.
    pub fn missing_mb(&self) -> Option<u64> {
        (self.empty_end >= EMPTY_END).then(|| (self.empty_end + (1 << 19)) >> 20)
    }

    /// In a sentence or two, what is wrong and what to do.
    pub fn reason(&self) -> String {
        match (&self.unreadable, self.missing_mb()) {
            (Some(e), _) => format!(
                "This .nup cannot be read whole ({}: {e}). Copy it again from your dump; if that fails too, check the drive.",
                self.name
            ),
            (None, Some(mb)) => {
                format!("This .nup was not copied to its end: its last {mb} MB are empty. Copy it again from your dump.")
            }
            (None, None) => format!("This .nup is damaged ({} inside it has other contents). Copy it again from your dump.", self.name),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Outcome {
    Whole,
    Damaged(Damage),
    /// The caller asked to stop.
    Stopped,
}

/// The files of the game that are read from `nup` while playing, in the order they lie in it. A separate update's own
/// files are copied into the build, and checked there.
pub fn pieces(nup: &Nup, update_nup: Option<&Nup>, profile: &GameProfile) -> Result<Vec<Piece>> {
    let mut nups = vec![nup];
    nups.extend(update_nup);
    let (base, update) = choose(&nups, profile.title_id());
    let mut files = BTreeMap::new();
    for (n, p) in [base, update].into_iter().flatten() {
        if let Some(d) = p.romfs_dir {
            for (path, e) in n.walk(d)? {
                files.insert(path, (n, e)); // the update's file takes the place of the base game's
            }
        }
    }
    let mut out: Vec<Piece> = files
        .into_iter()
        .filter(|(_, (n, e))| std::ptr::eq(*n, nup) && e.codec == 0 && e.size > 0)
        .map(|(name, (_, e))| Piece { name, offset: e.extent_offset, size: e.size, sha256: e.sha256 })
        .collect();
    out.sort_by_key(|p| p.offset);
    out.dedup_by(|b, a| a.offset == b.offset && a.size == b.size && a.sha256 == b.sha256);
    Ok(out)
}

/// The piece's SHA-256, or None when `step`, told the bytes of each block, says to stop.
fn hash(file: &mut File, piece: &Piece, buf: &mut [u8], step: &mut dyn FnMut(u64) -> bool) -> io::Result<Option<[u8; 32]>> {
    file.seek(SeekFrom::Start(piece.offset))?;
    let (mut h, mut left) = (Sha256::new(), piece.size);
    while left > 0 {
        let n = usize::try_from(left).unwrap_or(usize::MAX).min(buf.len());
        file.read_exact(&mut buf[..n])?;
        h.update(&buf[..n]);
        left -= n as u64;
        if !step(n as u64) {
            return Ok(None);
        }
    }
    Ok(Some(h.finalize().into()))
}

/// Reads `pieces` from the .nup at `path` and compares each with its SHA-256, up to the first that differs. `go_on`
/// hears how many bytes of how many are done and returns false to stop.
pub fn check(path: &Path, pieces: &[Piece], go_on: &mut dyn FnMut(u64, u64) -> bool) -> Outcome {
    let total = pieces.iter().map(|p| p.size).sum();
    let mut done = 0u64;
    let damage = |p: &Piece, e: Option<io::Error>| {
        let empty_end = File::open(path).and_then(|mut f| empty_end(&mut f)).unwrap_or(0);
        Outcome::Damaged(Damage { name: p.name.clone(), empty_end, unreadable: e.map(|e| e.to_string()) })
    };
    let mut buf = vec![0u8; BLOCK];
    let mut file = match File::open(path) {
        Ok(f) => f,
        Err(e) => return pieces.first().map_or(Outcome::Whole, |p| damage(p, Some(e))),
    };
    for p in pieces {
        let before = done;
        match hash(&mut file, p, &mut buf, &mut |n| {
            done += n;
            go_on(done, total)
        }) {
            Ok(None) => return Outcome::Stopped,
            Ok(Some(h)) if h == p.sha256 => {}
            // Once more before the copy is called damaged: one read can go wrong on its own.
            Ok(Some(_)) => match hash(&mut file, p, &mut buf, &mut |_| go_on(done, total)) {
                Ok(None) => return Outcome::Stopped,
                Ok(Some(h)) if h == p.sha256 => {}
                Ok(Some(_)) => return damage(p, None),
                Err(e) => return damage(p, Some(e)),
            },
            Err(e) => return damage(p, Some(e)),
        }
        done = before + p.size;
    }
    Outcome::Whole
}

/// How many bytes at the end of the file are zero. Read in a few steps, not from end to end: back from the end in
/// growing strides to a block that holds something, then between the two.
fn empty_end(file: &mut File) -> io::Result<u64> {
    const STEP: u64 = 1 << 16;
    let len = file.seek(SeekFrom::End(0))?;
    let mut buf = vec![0u8; STEP as usize];
    let mut zeros = |at: u64, n: u64| -> io::Result<u64> {
        // the zero bytes at the end of [at, at + n)
        let b = &mut buf[..n as usize];
        file.seek(SeekFrom::Start(at))?;
        file.read_exact(b)?;
        Ok(b.iter().rev().take_while(|x| **x == 0).count() as u64)
    };
    let mut empty = len - len.min(STEP); // a block from here on holds only zeros
    let last = zeros(empty, len - empty)?;
    if last < len - empty || empty == 0 {
        return Ok(last);
    }
    let (mut stride, mut full) = (STEP, 0u64); // full: a block that holds something, or the start of the file
    while empty > 0 {
        let at = empty.saturating_sub(stride);
        if zeros(at, STEP)? < STEP {
            full = at;
            break;
        }
        empty = at;
        stride = stride.saturating_mul(2);
    }
    while empty > full + STEP {
        let middle = full + (empty - full) / 2;
        if zeros(middle, STEP)? < STEP { full = middle } else { empty = middle }
    }
    Ok(len - empty + zeros(full, empty - full)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    /// Files of 1 to 5 MiB, one after another, whose bytes are never zero for long.
    fn copy(name: &str) -> (PathBuf, Vec<u8>, Vec<Piece>) {
        let mut data = vec![7u8; 4096];
        let mut pieces = Vec::new();
        for (i, size) in [3 << 20, 1 << 20, (5 << 20) + 123].into_iter().enumerate() {
            let body: Vec<u8> = (0..size).map(|k: usize| (k * 31 + i * 7 + k / 251) as u8 | 1).collect();
            let sha256 = Sha256::digest(&body).into();
            pieces.push(Piece { name: format!("folder/{i}.bin"), offset: data.len() as u64, size: body.len() as u64, sha256 });
            data.extend_from_slice(&body);
        }
        data.extend_from_slice(&[9u8; 300]);
        let path = std::env::temp_dir().join(format!("aod-payload-{name}-{}.nup", std::process::id()));
        std::fs::write(&path, &data).unwrap();
        (path, data, pieces)
    }

    #[test]
    fn a_whole_copy_passes_and_says_how_far_it_is() {
        let (path, _, pieces) = copy("whole");
        let mut last = (0, 0);
        let outcome = check(&path, &pieces, &mut |done, total| {
            assert!(done >= last.0 && done <= total);
            last = (done, total);
            true
        });
        assert_eq!(outcome, Outcome::Whole);
        assert!(last.0 == last.1 && last.1 == pieces.iter().map(|p| p.size).sum::<u64>());
        assert_eq!(check(&path, &pieces, &mut |_, _| false), Outcome::Stopped);
        let _ = std::fs::remove_file(path);
    }

    #[test]
    fn a_copy_that_stopped_before_its_end_is_named_with_what_is_missing() {
        let (path, data, pieces) = copy("short");
        // The bytes are zero from the middle of the last file on, as in a copy made in its full size first (GitHub #105).
        for cut in [pieces[2].offset + 65536, pieces[2].offset + 1_234_567, pieces[1].offset + 5] {
            let mut short = data.clone();
            short[cut as usize..].fill(0);
            std::fs::write(&path, &short).unwrap();
            let Outcome::Damaged(d) = check(&path, &pieces, &mut |_, _| true) else { panic!("cut at {cut}") };
            assert_eq!(d.empty_end, data.len() as u64 - cut);
            assert_eq!(d.name, if cut < pieces[2].offset { "folder/1.bin" } else { "folder/2.bin" });
            assert!(d.reason().contains("not copied to its end") && d.reason().contains(&format!("{} MB", d.missing_mb().unwrap())));
        }
        std::fs::write(&path, vec![0u8; 200_000]).unwrap(); // nothing but zeros
        assert_eq!(empty_end(&mut File::open(&path).unwrap()).unwrap(), 200_000);
        std::fs::write(&path, b"").unwrap();
        assert_eq!(empty_end(&mut File::open(&path).unwrap()).unwrap(), 0);
        let _ = std::fs::remove_file(path);
    }

    #[test]
    fn one_wrong_byte_and_a_file_that_ends_early_are_damage_too() {
        let (path, mut data, pieces) = copy("byte");
        data[pieces[1].offset as usize + 99] ^= 0x10;
        std::fs::write(&path, &data).unwrap();
        let Outcome::Damaged(d) = check(&path, &pieces, &mut |_, _| true) else { panic!() };
        assert_eq!((d.name.as_str(), d.missing_mb(), &d.unreadable), ("folder/1.bin", None, &None));
        assert!(d.reason().contains("damaged"));
        data.truncate(pieces[0].offset as usize + 10);
        std::fs::write(&path, &data).unwrap();
        let Outcome::Damaged(d) = check(&path, &pieces, &mut |_, _| true) else { panic!() };
        assert!(d.name == "folder/0.bin" && d.unreadable.is_some() && d.reason().contains("cannot be read whole"));
        let _ = std::fs::remove_file(path);
    }
}
