//! Serialized GPU slot segments. Independent LZ4 blocks may run on Rayon,
//! but record order and quota accounting follow the serialized table.
use crate::{
    export::need,
    pipeline::{list, text, R},
    transform::Input,
};
use rayon::prelude::*;
use serde_json::Value as V;

const BLOCK: usize = 256 << 20;
pub(crate) struct Budget {
    segments: usize,
    expanded: usize,
    entries: usize,
    raw: usize,
}
impl Default for Budget {
    fn default() -> Self {
        Self {
            segments: 4096,
            expanded: 2 * BLOCK,
            entries: 131072,
            raw: BLOCK,
        }
    }
}
fn charge(left: &mut usize, n: usize) -> R<()> {
    *left = left
        .checked_sub(n)
        .ok_or("shader program budget exceeded")?;
    Ok(())
}
fn array(v: &V) -> &[V] {
    v.as_array()
        .map(Vec::as_slice)
        .unwrap_or_else(|| std::slice::from_ref(v))
}
fn number(v: &V) -> R<usize> {
    v.as_u64()
        .and_then(|n| n.try_into().ok())
        .ok_or_else(|| "invalid segment extent".into())
}
fn wide_table(unity: &V) -> R<bool> {
    let (year, rest) = text(unity).split_once('.').ok_or("invalid Unity version")?;
    let minor = rest
        .split(|c: char| !c.is_ascii_digit())
        .next()
        .unwrap_or("");
    let parse = |s: &str| s.parse::<u32>().map_err(|_| "invalid Unity version");
    Ok((parse(year)?, parse(minor)?) >= (2019, 3))
}
pub(crate) struct Source<'a> {
    pub metadata: &'a V,
    pub unity: &'a V,
    pub blob: &'a [u8],
    pub budget: Budget,
}
impl Source<'_> {
    pub fn visit(
        &mut self,
        pool: &rayon::ThreadPool,
        slot: &V,
        mut emit: impl FnMut(u32, usize, usize, &[u8]),
    ) -> R<()> {
        need(
            self.blob.len() <= BLOCK,
            "compressed shader blob size limit",
        )?;
        let [platforms, offsets, packed, sizes] = [
            "platforms",
            "offsets",
            "compressedLengths",
            "decompressedLengths",
        ]
        .map(|k| list(&self.metadata[k]));
        need(
            [offsets, packed, sizes]
                .iter()
                .all(|a| a.len() == platforms.len()),
            "inconsistent platform arrays",
        )?;
        need(platforms.len() <= 128, "shader compiler slot limit")?;
        let wide = wide_table(self.unity)?;
        let platform = u32::try_from(number(slot)?).map_err(|_| "invalid compiler slot")?;
        for (i, p) in platforms.iter().enumerate() {
            if p != slot {
                continue;
            }
            let [off, cs, us] = [offsets, packed, sizes].map(|a| array(&a[i]));
            need(
                off.len() == cs.len() && off.len() == us.len(),
                "segment array mismatch",
            )?;
            charge(&mut self.budget.segments, off.len())?;
            let mut work = Vec::with_capacity(off.len());
            for j in 0..off.len() {
                let at = number(&off[j])?;
                let end = at
                    .checked_add(number(&cs[j])?)
                    .ok_or("compressed range outside shader blob")?;
                let src = self
                    .blob
                    .get(at..end)
                    .ok_or("compressed range outside shader blob")?;
                let size = number(&us[j])?;
                need(size <= BLOCK, "shader segment size limit")?;
                charge(&mut self.budget.expanded, size)?;
                work.push((src, size));
            }
            let expand = |&(src, size): &(&[u8], usize)| -> R<Vec<u8>> {
                let mut bytes = vec![0; size];
                if size != 0 {
                    crate::decode(src, &mut bytes).map_err(|_| "invalid LZ4 shader segment")?;
                }
                Ok(bytes)
            };
            let blocks = if work.len() > 1 {
                pool.install(|| work.par_iter().map(expand).collect::<R<Vec<_>>>())?
            } else {
                work.iter().map(expand).collect::<R<Vec<_>>>()?
            };
            let Some(first) = blocks.first().filter(|s| !s.is_empty()) else {
                continue;
            };
            let mut input = Input(first);
            let n = input.u32().map_err(|_| "truncated shader program table")?;
            charge(&mut self.budget.entries, n)?;
            let table_end = 4 + n * if wide { 12 } else { 8 };
            need(table_end <= first.len(), "truncated shader program table")?;
            for index in 0..n {
                let mut next = || input.u32().map_err(|_| "truncated shader program table");
                let (at, len, segment) = (next()?, next()?, if wide { next()? } else { 0 });
                let raw = blocks
                    .get(segment)
                    .and_then(|s| s.get(at..at + len))
                    .ok_or_else(|| format!("program {index} outside segment"))?;
                need(
                    segment != 0 || at >= table_end,
                    format!("program {index} overlaps table"),
                )?;
                need(len <= super::MAX, "shader program record size limit")?;
                charge(&mut self.budget.raw, len)?;
                emit(platform, index, segment, raw);
            }
        }
        Ok(())
    }
}
