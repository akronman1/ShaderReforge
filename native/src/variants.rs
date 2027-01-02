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

// Input rows contain only non-fixed keywords, numbered in lexical order.
// Build co-occurrence masks once instead of rescanning every pair of names.
pub fn groups(bytes: &[u8]) -> ResultBytes {
    let mut p = Input(bytes);
    let sparse = p.u32()? != 0;
    let local = p.u64()?;
    let stage = read_stage(&mut p)?;
    if !p.0.is_empty() {
        return Err(());
    }
    let mut seen = [0u64; 64];
    let mut union = 0;
    for &row in &stage.keys {
        union |= row;
        let mut active = row;
        while active != 0 {
            seen[active.trailing_zeros() as usize] |= row;
            active &= active - 1;
        }
    }
    if union != stage.mask {
        return Err(());
    }
    let edges = |i: usize| {
        let scope = if !sparse {
            u64::MAX
        } else if local & (1 << i) != 0 {
            local
        } else {
            !local
        };
        union & scope & !seen[i]
    };
    let mut remaining = union;
    let mut result = Vec::new();
    let mut product = 1usize;
    while remaining != 0 {
        let component = if sparse {
            let mut order: Vec<usize> = (0..64).filter(|i| remaining & (1u64 << i) != 0).collect();
            order.sort_by_key(|&i| (std::cmp::Reverse((edges(i) & remaining).count_ones()), i));
            let mut group = 0;
            for i in order {
                if group & !edges(i) == 0 {
                    group |= 1u64 << i;
                }
            }
            group
        } else {
            let i = remaining.trailing_zeros() as usize;
            let group = edges(i) | (1u64 << i);
            if group & local != 0 && group & !local != 0 {
                return Err(());
            }
            let mut test = group;
            while test != 0 {
                let j = test.trailing_zeros() as usize;
                if (edges(j) | (1u64 << j)) != group {
                    return Err(());
                }
                test &= test - 1;
            }
            group
        };
        let empty = stage.keys.iter().any(|row| row & component == 0);
        remaining &= !component;
        result.extend(component.to_le_bytes());
        result.push(empty as u8);
        if !sparse {
            product = product
                .checked_mul(component.count_ones() as usize + empty as usize)
                .ok_or(())?;
        }
    }
    // Each distinct row selects at most one element per group. Equal
    // cardinality therefore proves that every combination is present.
    if !sparse && product != stage.keys.len() {
        return Err(());
    }
    Ok(result)
}
