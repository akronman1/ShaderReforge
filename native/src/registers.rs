//! Dynamic constant buffer address translation after static substitution.
use super::{number, text, word, LIMIT};
use crate::transform::{Input, ResultBytes};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fmt::Write;

type Slots<'a> = HashMap<(usize, usize), [&'a str; 4]>;
#[derive(Default)]
pub(super) struct Layout<'a> {
    kind: usize,
    regs: usize,
    clamp: bool,
    fields: BTreeMap<usize, Vec<(usize, &'a str, usize)>>,
    suffix: &'a str,
    arrays: Vec<(usize, usize, &'a str, usize)>,
}
impl<'a> Layout<'a> {
    pub(super) fn read(p: &mut Input<'a>, kind: usize) -> Result<Self, ()> {
        let mut b = Self {
            kind,
            ..Self::default()
        };
        match kind {
            0 => {
                b.clamp = p.u32()? != 0;
                let n = p.u32()?;
                if n > 4096 {
                    return Err(());
                }
                for _ in 0..n {
                    let start = p.u32()?;
                    let count = p.u32()?;
                    let dim = p.u32()?;
                    let name = text(p)?;
                    if name.len() > 1024 || dim > 4 || count == 0 || start + count > 65536 {
                        return Err(());
                    }
                    b.arrays.push((start, count, name, dim));
                }
            }
            1 => b.regs = 8,
            2 => b.regs = 4,
            3 => b.regs = 1,
            4 => b.regs = 7,
            5 => {
                b.regs = p.u32()?;
                if !matches!(b.regs, 4 | 5 | 9) {
                    return Err(());
                }
            }
            6 => {
                b.regs = p.u32()?;
                b.suffix = text(p)?;
                if !(1..=2048).contains(&b.regs) || b.suffix.len() > 1024 {
                    return Err(());
                }
                let n = p.u32()?;
                if n > 8192 {
                    return Err(());
                }
                for _ in 0..n {
                    let off = p.u32()?;
                    let dim = p.u32()?;
                    let name = text(p)?;
                    if off / 16 >= b.regs
                        || off % 4 != 0
                        || !(1..=4).contains(&dim)
                        || off % 16 + dim * 4 > 16
                        || name.len() > 1024
                    {
                        return Err(());
                    }
                    b.fields
                        .entry(off / 16)
                        .or_default()
                        .push((off % 16 / 4, name, dim));
                }
            }
            _ => return Err(()),
        }
        Ok(b)
    }
    fn valid(&self, base: usize) -> bool {
        if self.kind == 0 {
            self.arrays
                .iter()
                .any(|&(s, n, _, _)| s <= base && base < s + n)
        } else {
            base < self.regs * 2
        }
    }
    fn custom(&self, index: &str, reg: usize) -> String {
        let mut lanes = ["0u".to_string(), "0u".into(), "0u".into(), "0u".into()];
        if let Some(fields) = self.fields.get(&reg) {
            for &(start, name, dim) in fields {
                for j in 0..dim {
                    let sw = if dim > 1 {
                        [".x", ".y", ".z", ".w"][j]
                    } else {
                        ""
                    };
                    lanes[start + j] = format!("asuint({}Array[{index}].{name}{sw})", self.suffix);
                }
            }
        }
        format!("uint4({})", lanes.join(", "))
    }
    fn split(&self, index: &str, field: Option<usize>) -> String {
        let col = field.map_or_else(|| "field & 3u".to_owned(), |j| j.to_string());
        if self.regs == 4 {
            return format!(
                "asuint(transpose(unity_Builtins1Array[{index}].unity_WorldToObjectArray)[{col}])"
            );
        }
        if field == Some(self.regs - 1) {
            return format!(
                "asuint(float4(unity_Builtins0Array[{index}].unity_LODFadeArray,0.0,0.0))"
            );
        }
        if let (9, Some(j @ 4..=7)) = (self.regs, field) {
            return format!(
                "asuint(transpose(unity_Builtins0Array[{index}].unity_WorldToObjectArray)[{}])",
                j - 4
            );
        }
        format!("asuint(transpose(unity_Builtins0Array[{index}].unity_ObjectToWorldArray)[{col}])")
    }
    pub(super) fn fixed(&self, j: usize) -> Result<String, ()> {
        if !self.valid(j) {
            return Err(());
        }
        let index = format!("{}u", j / self.regs);
        let field = j % self.regs;
        Ok(if self.kind == 5 {
            self.split(&index, Some(field))
        } else {
            self.custom(&index, field)
        })
    }
    fn helper(&self, name: &str, i: usize, slots: &Slots) -> Result<String, ()> {
        let mut h = vec![format!("uint4 {name}(uint index) {{")];
        match self.kind {
            0 => {
                h.push("    uint4 value = uint4(0u,0u,0u,0u);".into());
                let mut covered = vec![false; 65536];
                for &(start, count, n, dim) in &self.arrays {
                    let end = start + count;
                    covered[start..end].fill(true);
                    h.push(format!("    if (index >= {start}u && index < {end}u) {{"));
                    let mut local = format!("index - {start}u");
                    if self.clamp {
                        local = format!("min({local}, {}u)", count - 1)
                    }
                    h.push(format!("        uint j = {local};"));
                    if dim == 0 {
                        h.push(format!(
                            "        value = asuint(transpose({n}[j / 4u])[j % 4u]);"
                        ))
                    } else {
                        let vals = (0..4)
                            .map(|k| {
                                if k >= dim {
                                    "0u".to_string()
                                } else {
                                    let sw = if dim > 1 {
                                        [".x", ".y", ".z", ".w"][k]
                                    } else {
                                        ""
                                    };
                                    format!("asuint({n}[j]{sw})")
                                }
                            })
                            .collect::<Vec<_>>();
                        h.push(format!("        value = uint4({});", vals.join(", ")));
                    }
                    h.push("    }".into());
                }
                let mut other: Vec<_> = slots
                    .iter()
                    .filter(|((b, j), _)| *b == i && !covered.get(*j).copied().unwrap_or(false))
                    .collect();
                other.sort_by_key(|((_, j), _)| *j);
                for ((_, j), slot) in other {
                    let vals = slot
                        .iter()
                        .map(|x| {
                            if x.is_empty() {
                                "0u".to_owned()
                            } else {
                                format!("asuint({x})")
                            }
                        })
                        .collect::<Vec<_>>();
                    h.push(format!(
                        "    if (index == {j}u) value = uint4({});",
                        vals.join(", ")
                    ));
                }
                h.push("    return value;".into());
            }
            1 => {
                h.push("    uint instanceIndex = index >> 3u;".into());
                h.push("    uint column = index & 3u;".into());
                h.push("    if ((index & 4u) == 0u) return asuint(transpose(unity_Builtins0Array[instanceIndex].unity_ObjectToWorldArray)[column]);".into());
                h.push("    return asuint(transpose(unity_Builtins0Array[instanceIndex].unity_WorldToObjectArray)[column]);".into());
            }
            2 => {
                let expr="asuint(transpose(unity_Builtins0Array[index >> 2u].unity_ObjectToWorldArray)[index & 3u])";
                return Ok(format!("{} return {expr}; }}", h[0]));
            }
            3 => {
                h.push(
                    "    return asuint(unity_Builtins2Array[index].unity_LightmapSTArray);".into(),
                );
            }
            4..=6 => {
                let regs = self.regs;
                h.push(format!("    uint instanceIndex = index / {regs}u;"));
                h.push(format!("    uint field = index % {regs}u;"));
                match self.kind {
                    4 => {
                        for (j, key) in ["Ar", "Ag", "Ab", "Br", "Bg", "Bb"].iter().enumerate() {
                            h.push(format!("    if (field == {j}u) return asuint(float4(unity_Builtins2Array[instanceIndex].unity_SH{key}Array));"))
                        }
                        h.push("    return asuint(float4(unity_Builtins2Array[instanceIndex].unity_SHCArray));".into());
                    }
                    5 => {
                        if regs != 4 {
                            h.push(format!(
                                "    if (field == {}u) return {};",
                                regs - 1,
                                self.split("instanceIndex", Some(regs - 1))
                            ))
                        }
                        if regs == 9 {
                            h.push("    if (field >= 4u) return asuint(transpose(unity_Builtins0Array[instanceIndex].unity_WorldToObjectArray)[field & 3u]);".into())
                        }
                        h.push(format!("    return {};", self.split("instanceIndex", None)));
                    }
                    _ => {
                        for j in 0..regs {
                            h.push(format!(
                                "    if (field == {j}u) return {};",
                                self.custom("instanceIndex", j)
                            ))
                        }
                        h.push("    return uint4(0u,0u,0u,0u);".into());
                    }
                }
            }
            _ => return Err(()),
        }
        h.push("}".into());
        Ok(h.join("\n"))
    }
}

pub(super) fn rewrite(
    src: &str,
    prefix: &str,
    layouts: &HashMap<usize, Layout>,
    slots: &Slots,
) -> ResultBytes {
    let mut helpers = String::new();
    let mut emitted = HashSet::new();
    let mut out = String::new();
    let mut last = 0;
    for (pos, _) in src.match_indices("facs_b") {
        if pos < last || src[..pos].ends_with(word) {
            continue;
        }
        let tail = &src[pos + 6..];
        let digits = tail.bytes().take_while(u8::is_ascii_digit).count();
        if digits == 0 || tail[digits..].starts_with(word) {
            continue;
        }
        let i = number(&tail[..digits])?;
        let rest = tail[digits..].strip_prefix("[(").ok_or(())?;
        let (base, expr) = rest.split_once("u + ").ok_or(())?;
        let base = number(base)?;
        let stop = expr.find(").x)]").ok_or(())?;
        let end = src.len() - expr.len() + stop + 5;
        let expr = &expr[..stop + 3];
        if stop < 2 || !expr.starts_with('(') || expr.contains(['[', ']', '\n']) {
            return Err(());
        }
        let layout = layouts.get(&i).ok_or(())?;
        if !layout.valid(base) {
            return Err(());
        }
        let name = format!("{prefix}ReadCB{i}");
        if emitted.insert(i) {
            if !helpers.is_empty() {
                helpers.push('\n')
            }
            helpers.push_str(&layout.helper(&name, i, slots)?);
        }
        out.push_str(&src[last..pos]);
        write!(out, "{name}({base}u + {expr})").map_err(|_| ())?;
        last = end;
        if out.len() + helpers.len() > LIMIT {
            return Err(());
        }
    }
    out.push_str(&src[last..]);
    if out.len() + helpers.len() > LIMIT {
        return Err(());
    }
    let mut result = (helpers.len() as u32).to_le_bytes().to_vec();
    result.extend(helpers.as_bytes());
    result.extend(out.as_bytes());
    Ok(result)
}
