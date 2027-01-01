use crate::transform::{Input, ResultBytes};
use std::collections::{HashMap, HashSet};

struct Stage {
    mask: u64,
    keys: Vec<u64>,
    indices: HashMap<u64, u32>,
}

fn read_stage(data: &mut Input) -> Result<Stage, ()> {
    let mask = data.u64()?;
    let count = data.u32()?;
    if count == 0 || count > 4096 {
        return Err(());
    }
    let mut keys = Vec::with_capacity(count);
    let mut indices = HashMap::with_capacity(count);
    for i in 0..count {
        let k = data.u64()?;
        if k & !mask != 0 || indices.insert(k, i as u32).is_some() {
            return Err(());
        }
        keys.push(k);
    }
    Ok(Stage {
        mask,
        keys,
        indices,
    })
}

pub fn pairs(bytes: &[u8], project: bool) -> ResultBytes {
    let mut data = Input(bytes);
    let count = data.u32()?;
    if !(2..=5).contains(&count) || (project && count != 2) {
        return Err(());
    }
    let stages = (0..count)
        .map(|_| read_stage(&mut data))
        .collect::<Result<Vec<_>, _>>()?;
    if !data.0.is_empty() {
        return Err(());
    }
    if project {
        return projected(&stages[0], &stages[1]);
    }
    // An observed stage must cover every other stage's complete domain.
    for (i, base) in stages.iter().enumerate() {
        if stages.iter().any(|s| s.mask & !base.mask != 0) {
            continue;
        }
        let mut out = (i as u32).to_le_bytes().to_vec();
        let mut seen: Vec<_> = stages.iter().map(|s| vec![false; s.keys.len()]).collect();
        for &key in &base.keys {
            for (s, flags) in stages.iter().zip(&mut seen) {
                let Some(&j) = s.indices.get(&(key & s.mask)) else {
                    return Err(());
                };
                flags[j as usize] = true;
                out.extend_from_slice(&j.to_le_bytes());
            }
        }
        if seen.iter().flatten().all(|v| *v) {
            return Ok(out);
        }
    }
    Err(())
}

fn projected(a: &Stage, b: &Stage) -> ResultBytes {
    let shared = a.mask & b.mask;
    let mut buckets: HashMap<u64, Vec<usize>> = HashMap::new();
    for (i, &key) in b.keys.iter().enumerate() {
        buckets.entry(key & shared).or_default().push(i);
    }
    let mut covered = HashSet::new();
    let mut out = Vec::new();
    for (i, &key) in a.keys.iter().enumerate() {
        let group = key & shared;
        covered.insert(group);
        for &j in buckets.get(&group).ok_or(())? {
            if out.len() >= 4096 * 8 {
                return Err(());
            }
            out.extend_from_slice(&(i as u32).to_le_bytes());
            out.extend_from_slice(&(j as u32).to_le_bytes());
        }
    }
    if covered.len() != buckets.len() {
        return Err(());
    }
    Ok(out)
}
