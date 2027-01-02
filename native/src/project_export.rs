//! Text generation for project_export. Binding policy and publication stay
//! with the coordinator. Decline unknown layouts for Python diagnostics.
use crate::transform::{Input, ResultBytes};
use std::collections::{BTreeMap, HashMap};
use std::fmt::Write;

fn decimal(s: &str) -> bool {
    !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit())
}

fn texture_type(typ: &str) -> bool {
    if typ == "ByteAddressBuffer" {
        return true;
    }
    if let Some(size) = typ
        .strip_prefix("StructuredBuffer<facs_struct")
        .and_then(|s| s.strip_suffix('>'))
    {
        return decimal(size);
    }
    let Some((kind, element)) = typ.split_once('<') else {
        return false;
    };
    matches!(element, "float4>" | "int4>" | "uint4>")
        && (kind == "Buffer"
            || kind
                .strip_prefix("Texture")
                .is_some_and(|s| !s.is_empty() && s.chars().all(word)))
}

fn resource(line: &str) -> Option<(u8, &str, &str)> {
    let (typ, rest) = line.strip_suffix(");\n")?.split_once(" facs_")?;
    let (tag, tail) = if texture_type(typ) {
        (b't', rest.strip_prefix('t')?)
    } else if typ
        .strip_prefix("Sampler")
        .is_some_and(|s| !s.is_empty() && s.chars().all(word))
    {
        (b's', rest.strip_prefix('s')?)
    } else {
        return None;
    };
    let (index, register) = tail.split_once(" : register(")?;
    let slot = register.strip_prefix(tag as char)?;
    (decimal(index) && decimal(slot)).then_some((tag, typ, index))
}

// Return declaration captures in input order. Python applies the existing
// binding checks in two passes (resources before samplers).
pub fn resources(bytes: &[u8]) -> ResultBytes {
    let src = std::str::from_utf8(bytes).map_err(|_| ())?;
    if !src.is_ascii() {
        return Err(());
    }
    let mut out = vec![0; 4];
    let mut body = Vec::<u8>::new();
    for line in src.split_inclusive('\n') {
        if let Some(s) = line
            .strip_prefix("struct facs_struct")
            .and_then(|s| s.strip_suffix("};\n"))
        {
            if s.split_once(" {").is_some_and(|(n, _)| decimal(n)) {
                continue;
            }
        }
        if let Some((kind, typ, index)) = resource(line) {
            out.push(kind);
            out.extend(typ.as_bytes());
            out.push(b' ');
            out.extend(index.as_bytes());
            out.push(b'\n');
            if out.len() > 1 << 20 {
                return Err(());
            }
        } else {
            body.extend(line.as_bytes())
        }
    }
    let offset = out.len() as u32;
    out[..4].copy_from_slice(&offset.to_le_bytes());
    out.extend(body);
    Ok(out)
}

const LIMIT: usize = 64 << 20;
fn text<'a>(p: &mut Input<'a>) -> Result<&'a str, ()> {
    let n = p.u32()?;
    std::str::from_utf8(p.take(n)?).map_err(|_| ())
}
fn word(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '_'
}
fn number(s: &str) -> Result<usize, ()> {
    if s.is_empty() || !s.bytes().all(|c| c.is_ascii_digit()) {
        return Err(());
    }
    s.parse().map_err(|_| ())
}

// Fold only an exact xyzw row of a single, non-array matrix.
fn row(slot: [&str; 4]) -> Option<&str> {
    let vector = slot[0].strip_suffix(".x")?;
    let (name, index) = vector.strip_prefix("transpose(")?.split_once(")[")?;
    if name.is_empty()
        || name.as_bytes()[0].is_ascii_digit()
        || !name.chars().all(word)
        || !matches!(index, "0]" | "1]" | "2]" | "3]")
    {
        return None;
    }
    for (value, suffix) in slot.iter().zip([".x", ".y", ".z", ".w"]) {
        if value.strip_prefix(vector) != Some(suffix) {
            return None;
        }
    }
    Some(vector)
}
fn static_slot(out: &mut String, slot: [&str; 4]) -> Result<(), ()> {
    if let Some(vector) = row(slot) {
        return write!(out, "asuint({vector})").map_err(|_| ());
    }
    out.push_str("uint4(");
    for (i, s) in slot.iter().enumerate() {
        if i > 0 {
            out.push_str(", ")
        }
        if s.is_empty() {
            out.push_str("0u")
        } else {
            write!(out, "asuint({s})").map_err(|_| ())?
        }
    }
    out.push(')');
    Ok(())
}

// The four standard instancing layouts use bounded static indices.
// Custom and split layouts stay on the original path.
fn instance(kind: usize, j: usize) -> Result<String, ()> {
    match kind {
        1 if j < 16 => {
            let name = if j % 8 < 4 {
                "unity_ObjectToWorldArray"
            } else {
                "unity_WorldToObjectArray"
            };
            Ok(format!(
                "asuint(transpose(unity_Builtins0Array[{}u].{name})[{}])",
                j / 8,
                j % 4
            ))
        }
        2 if j < 8 => Ok(format!(
            "asuint(transpose(unity_Builtins0Array[{}u].unity_ObjectToWorldArray)[{}])",
            j / 4,
            j % 4
        )),
        3 if j < 2 => Ok(format!(
            "asuint(unity_Builtins2Array[{j}u].unity_LightmapSTArray)"
        )),
        4 if j < 14 => {
            let name = ["Ar", "Ag", "Ab", "Br", "Bg", "Bb", "C"][j % 7];
            Ok(format!(
                "asuint(float4(unity_Builtins2Array[{}u].unity_SH{name}Array))",
                j / 7
            ))
        }
        _ => Err(()),
    }
}
#[path = "registers.rs"]
mod registers;

pub fn constants(bytes: &[u8]) -> ResultBytes {
    rewrite_constants(bytes, false)
}
pub fn indexed_constants(bytes: &[u8]) -> ResultBytes {
    rewrite_constants(bytes, true)
}
fn rewrite_constants(bytes: &[u8], indexed: bool) -> ResultBytes {
    let mut p = Input(bytes);
    let prefix = if indexed { text(&mut p)? } else { "" };
    if prefix.len() > 1024 {
        return Err(());
    }
    let mut layouts = HashMap::new();
    let mut slots = HashMap::new();
    let mut kinds = HashMap::new();
    for _ in 0..p.u32()? {
        let i = p.u32()?;
        let kind = p.u32()?;
        if kinds.insert(i, kind).is_some() {
            return Err(());
        }
        if indexed {
            if layouts.len() >= 128 {
                return Err(());
            }
            layouts.insert(i, registers::Layout::read(&mut p, kind)?);
        }
        for _ in 0..p.u32()? {
            let j = p.u32()?;
            let slot = [text(&mut p)?, text(&mut p)?, text(&mut p)?, text(&mut p)?];
            if slots.len() >= 65536 || slots.insert((i, j), slot).is_some() {
                return Err(());
            }
        }
    }
    let src = std::str::from_utf8(p.0).map_err(|_| ())?;
    if !src.is_ascii() {
        return Err(());
    }
    let mut out = String::new();
    for line in src.split_inclusive('\n') {
        if line.ends_with('\n')
            && line
                .strip_prefix("cbuffer facs_cb")
                .is_some_and(|s| s.starts_with(|c: char| c.is_ascii_digit()))
        {
            continue;
        }
        let mut last = 0;
        for (pos, _) in line.match_indices("facs_b") {
            if pos < last || line[..pos].ends_with(word) {
                continue;
            }
            let tail = &line[pos + 6..];
            let digits = tail.bytes().take_while(u8::is_ascii_digit).count();
            let Some(index) = tail[digits..].strip_prefix('[') else {
                continue;
            };
            let n = index.bytes().take_while(u8::is_ascii_digit).count();
            if digits == 0 || n == 0 || !index[n..].starts_with(']') {
                continue;
            }
            let i = number(&tail[..digits])?;
            let j = number(&index[..n])?;
            out.push_str(&line[last..pos]);
            let kind = *kinds.get(&i).ok_or(())?;
            if kind == 0 {
                static_slot(&mut out, *slots.get(&(i, j)).ok_or(())?)?
            } else if kind >= 5 {
                out.push_str(&layouts.get(&i).ok_or(())?.fixed(j)?)
            } else {
                out.push_str(&instance(kind, j)?)
            }
            if out.len() > LIMIT {
                return Err(());
            }
            last = line.len() - index.len() + n + 1;
        }
        out.push_str(&line[last..]);
        if out.len() > LIMIT {
            return Err(());
        }
    }
    if indexed {
        registers::rewrite(&out, prefix, &layouts, &slots)
    } else {
        Ok(out.into_bytes())
    }
}

fn grouped_type(typ: &str, off: usize) -> Result<(&str, &str, usize), ()> {
    let (base, suffix, count) = if let Some((base, tail)) = typ.split_once('[') {
        let count = number(tail.strip_suffix(']').ok_or(())?)?;
        (base, &typ[base.len()..], Some(count))
    } else {
        (typ, "", None)
    };
    let size = if base == "float4x4" {
        if count.is_some() && (off % 16 != 0 || !(1..=1024).contains(&count.unwrap_or(0))) {
            return Err(());
        }
        count.unwrap_or(1) * 64
    } else {
        let dim = base
            .strip_prefix("float")
            .or_else(|| base.strip_prefix("int"))
            .ok_or(())?;
        let width = match dim {
            "" | "1" => 1,
            "2" => 2,
            "3" => 3,
            "4" => 4,
            _ => return Err(()),
        };
        match count {
            Some(n) => n.checked_mul(16).ok_or(())?,
            None => 4 * width,
        }
    };
    Ok((base, suffix, size))
}

pub fn buffers(bytes: &[u8]) -> ResultBytes {
    let mut p = Input(bytes);
    let mut groups = BTreeMap::new();
    for _ in 0..p.u32()? {
        let cb = text(&mut p)?;
        let mut fields = Vec::new();
        for _ in 0..p.u32()? {
            let off = p.u32()?;
            fields.push((off, text(&mut p)?, text(&mut p)?));
            if fields.len() > 65536 {
                return Err(());
            }
        }
        if groups.len() >= 4096 || groups.insert(cb, fields).is_some() {
            return Err(());
        }
    }
    if !p.0.is_empty() {
        return Err(());
    }
    let mut out = String::new();
    for (cb, mut fields) in groups {
        writeln!(out, "cbuffer {cb} {{").map_err(|_| ())?;
        fields.sort_unstable();
        let mut end = 0;
        for (off, name, typ) in fields {
            let (base, suffix, size) = grouped_type(typ, off)?;
            if off < end || off > 65536 || size > 65536 - off {
                return Err(());
            }
            end = off + size;
            let swizzle = if off % 16 == 0 {
                ""
            } else {
                [".x", ".y", ".z", ".w"][off % 16 / 4]
            };
            writeln!(
                out,
                "    {base} {name}{suffix} : packoffset(c{}{swizzle});",
                off / 16
            )
            .map_err(|_| ())?;
            if out.len() > LIMIT {
                return Err(());
            }
        }
        out.push_str("};\n");
    }
    Ok(out.into_bytes())
}

const PREFIX: &str = "SHADERREFORGE_INTERNAL_VARIANT_";
const UNEXPECTED: [&str; 3] = [
    "#else",
    "#error FACS unexpected keyword combination",
    "#endif",
];

fn movable(s: &str) -> bool {
    !s.contains(PREFIX)
        && !s.split(|c| !word(c)).any(|token| {
            matches!(
                token,
                "__LINE__" | "__FILE__" | "__COUNTER__" | "__INCLUDE_LEVEL__"
            )
        })
}

// A line ID refers to the entire original string, including embedded newlines.
// Reserve zero for generated directives so stage bodies never need copying back.
#[derive(Default)]
struct Lines {
    data: Vec<u8>,
    size: usize,
}
impl Lines {
    fn literal(&mut self, s: &str) {
        self.data.extend(0u32.to_le_bytes());
        self.data.extend((s.len() as u32).to_le_bytes());
        self.data.extend(s.as_bytes());
        self.size += s.len() + 1;
    }
    fn refs(&mut self, ids: &[usize], lengths: &[usize]) {
        for &id in ids {
            self.size += lengths[id];
            self.data.extend((id as u32).to_le_bytes());
        }
    }
}
pub fn variants(bytes: &[u8]) -> ResultBytes {
    let mut p = Input(bytes);
    let n = p.u32()?;
    if !(2..=4096).contains(&n) {
        return Err(());
    }
    let mut lengths = vec![0];
    for _ in 0..p.u32()? {
        let s = text(&mut p)?;
        if lengths.len() > 1_000_000 || !s.is_ascii() {
            return Err(());
        }
        if !movable(s) {
            return Ok(vec![]);
        }
        lengths.push(s.len() + 1);
    }
    let mut legacy: usize = UNEXPECTED.iter().map(|s| s.len() + 1).sum();
    let mut rows = Vec::new();
    let mut tables: [Vec<Vec<usize>>; 4] = Default::default();
    let mut lookup: [HashMap<Vec<usize>, usize>; 4] = Default::default();
    let mut visits = 0;
    for _ in 0..n {
        let mut part = || -> Result<Vec<usize>, ()> {
            let count = p.u32()?;
            visits += count;
            if visits > 1_000_000 {
                return Err(());
            }
            let mut ids = Vec::with_capacity(count);
            for _ in 0..count {
                let id = p.u32()?;
                if id == 0 {
                    return Err(());
                }
                legacy += lengths.get(id).ok_or(())?;
                ids.push(id);
            }
            Ok(ids)
        };
        let marker = part()?;
        let mut indices = [0; 4];
        for col in 0..4 {
            let body = part()?;
            indices[col] = *lookup[col].entry(body.clone()).or_insert_with(|| {
                let index = tables[col].len();
                tables[col].push(body);
                index
            });
        }
        rows.push((marker, indices));
    }
    if !p.0.is_empty() {
        return Err(());
    }
    let mut out = Lines::default();
    let clear = |o: &mut Lines| {
        o.literal(&format!("#undef {PREFIX}ACTIVE"));
        for i in 0..4 {
            o.literal(&format!("#undef {PREFIX}{i}"))
        }
    };
    clear(&mut out);
    for (marker, ids) in rows {
        out.refs(&marker, &lengths);
        out.literal(&format!("#define {PREFIX}ACTIVE 1"));
        for (i, t) in tables.iter().enumerate() {
            if t.len() > 1 {
                out.literal(&format!("#define {PREFIX}{i} {}", ids[i]))
            }
        }
    }
    for line in UNEXPECTED {
        out.literal(line)
    }
    out.literal(&format!("#if defined({PREFIX}ACTIVE)"));
    for (i, table) in tables.iter().enumerate() {
        if table.len() == 1 {
            out.refs(&table[0], &lengths);
            continue;
        }
        for (j, body) in table.iter().enumerate() {
            let directive = if j == 0 { "#if" } else { "#elif" };
            out.literal(&format!("{directive} {PREFIX}{i} == {j}"));
            out.refs(body, &lengths);
        }
        for line in [
            "#else",
            "#error ShaderReforge internal variant selector mismatch",
            "#endif",
        ] {
            out.literal(line)
        }
    }
    out.literal("#endif");
    clear(&mut out);
    if out.size < legacy {
        Ok(out.data)
    } else {
        Ok(vec![])
    }
}
