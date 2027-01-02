//! SM5 triangular tessellation. Reuse the regular instruction lifter for
//! phase arithmetic, keeping patch/control-point indexing explicit.
use super::{lane, lanes, Input, Operand, State};
use crate::{assemble::ident, export::need, pipeline::*};
use serde_json::{json, Value as V};
use std::collections::{BTreeMap as Map, BTreeSet as Set};

struct Ins<'a> {
    op: u32,
    name: &'a str,
    offset: u32,
    w: Vec<u32>,
}
fn n(v: &V) -> u32 {
    v.as_u64()
        .and_then(|i| i.try_into().ok())
        .unwrap_or(u32::MAX)
}
fn parse(ir: &V) -> R<Vec<Ins<'_>>> {
    list(&ir["instructions"])
        .iter()
        .map(|i| {
            let w = list(&i["tokens"])
                .iter()
                .map(|x| u32::from_str_radix(text(x), 16).map_err(err))
                .collect::<R<Vec<_>>>()?;
            need(!w.is_empty(), "empty tessellation instruction")?;
            Ok(Ins {
                op: n(&i["opcode"]),
                name: text(&i["name"]),
                offset: n(&i["offset_dword"]),
                w,
            })
        })
        .collect()
}
fn operand(w: &[u32], p: &mut usize) -> R<Operand> {
    Operand::read(w, p, 0).ok_or_else(|| "invalid tessellation operand".into())
}
fn start(w: &[u32]) -> R<usize> {
    let mut i = 1;
    while w[i - 1] >> 31 != 0 {
        need(i < w.len(), "truncated tess opcode extension")?;
        i += 1
    }
    Ok(i)
}
fn mask(o: &Operand) -> R<String> {
    o.mask()
        .ok_or_else(|| "destination is not a four-component write mask".into())
}
fn sw(o: &Operand) -> R<String> {
    o.sw().ok_or_else(|| "masked source operand".into())
}
fn reg(s: &V) -> u32 {
    n(&s["register"])
}
fn sm(s: &V) -> String {
    lanes(n(&s["mask"]) & 15)
}
fn key(s: &V) -> V {
    json!([
        text(&s["semantic"]).to_uppercase(),
        s["index"],
        s["system_value"],
        s["component_type"],
        s["register"],
        s["mask"]
    ])
}
fn same(a: &[V], b: &[V]) -> bool {
    a.iter().map(key).eq(b.iter().map(key))
}
fn field(i: u32) -> String {
    match i {
        0..=2 => format!("edges[{i}]"),
        3 => "inside".into(),
        _ => format!("f{}", i - 4),
    }
}
fn structure(name: &str, ss: &[V], patch: bool) -> R<String> {
    let mut lines = vec![format!(
        "struct {name} {{{}",
        if patch {
            " float edges[3] : SV_TessFactor; float inside : SV_InsideTessFactor;"
        } else {
            ""
        }
    )];
    for (i, s) in ss.iter().enumerate() {
        let dim = sm(s).len();
        let t = n(&s["component_type"]);
        need(
            dim > 0 && (1..=3).contains(&t),
            "unsupported tess signature",
        )?;
        let mut sem = text(&s["semantic"]).to_owned();
        need(ident(&sem), "bad semantic")?;
        let upper = sem.to_ascii_uppercase();
        let idx = n(&s["index"]);
        if idx != 0 || !upper.starts_with("SV_") || upper == "SV_TARGET" {
            sem += &idx.to_string()
        }
        lines.push(format!(
            "    {}{} f{i} : {sem};",
            ["", "uint", "int", "float"][t as usize],
            super::suffix(dim)
        ))
    }
    lines.push("};".into());
    Ok(lines.join("\n"))
}
fn patch(ir: &V) -> R<&[V]> {
    need(
        ir["input"].is_array() && ir["output"].is_array(),
        "tessellation missing signature",
    )?;
    let pc = list(&ir["patch"]);
    need(pc.len() >= 4, "unsupported custom patch constant signature")?;
    for (i, s) in pc[..4].iter().enumerate() {
        need(
            text(&s["semantic"]).eq_ignore_ascii_case(if i < 3 {
                "SV_TESSFACTOR"
            } else {
                "SV_INSIDETESSFACTOR"
            }) && s["index"] == i % 3
                && s["component_type"] == 3
                && s["register"] == i
                && s["mask"] == 1,
            "unsupported patch constant layout",
        )?;
    }
    Ok(pc)
}
fn helper<'a, 'b: 'a>(
    ins: impl Iterator<Item = &'a Ins<'b>>,
    cp: &[V],
    outs: &[V],
    domain: bool,
    available: Option<&Set<u32>>,
) -> R<(String, Vec<String>)> {
    let mut slots = Map::new();
    let mut init = vec![];
    let mut body = vec![];
    for i in ins {
        let w = &i.w;
        let mut p = 1;
        match i.op {
            95..=100 => {
                let o = operand(w, &mut p)?;
                need(
                    matches!(o.kind, 25 | 27 | 28)
                        && p + usize::from(matches!(i.op, 96 | 97 | 99 | 100)) == w.len(),
                    "unsupported tess input declaration",
                )?;
                continue;
            }
            101..=103 => continue,
            91 => return Err("indexed tessellation declaration unsupported".into()),
            53 | 88..=90 | 104..=106 | 161 | 162 => {
                body.push((i, w.clone()));
                continue;
            }
            113..=116 | 147..=154 => return Err("unexpected tessellation phase declaration".into()),
            _ => (),
        }
        p = start(w)?;
        let mut new = w[..p].to_vec();
        while p < w.len() {
            let begin = p;
            let o = operand(w, &mut p)?;
            if !matches!(o.kind, 25 | 27 | 28) {
                need(
                    matches!(o.kind,0|2..=4|6..=9|13),
                    format!("unsupported tessellation operand type {}", o.kind),
                )?;
                new.extend(&w[begin..p]);
                continue;
            }
            need(
                o.idx.len()
                    == match o.kind {
                        25 => 2,
                        27 => 1,
                        _ => 0,
                    }
                    && o.idx.iter().all(|i| i.relative.is_none()),
                "relative tessellation input unsupported",
            )?;
            let k = (o.kind, o.index(0), o.index(1));
            let next = slots.len() as u32;
            let v = *slots.entry(k).or_insert(next);
            if v == next {
                need(v < 128, "too many tessellation helper registers")?;
                init.push(format!("    data.f{v} = uint4(0u,0u,0u,0u);"));
                match o.kind {
                    25 => {
                        let j = o.idx[0].base;
                        need(j < 3, "control point index out of bounds")?;
                        let mut hit = false;
                        for (idx, s) in cp
                            .iter()
                            .enumerate()
                            .filter(|(_, s)| reg(s) == o.idx[1].base)
                        {
                            hit = true;
                            let x = format!("points[{j}].f{idx}");
                            init.push(format!(
                                "    data.f{v}.{} = {};",
                                sm(s),
                                if s["component_type"] == 1 {
                                    x
                                } else {
                                    format!("asuint({x})")
                                }
                            ))
                        }
                        need(hit, "unknown control point register")?
                    }
                    28 => {
                        need(domain, "domain location outside DS")?;
                        init.push(format!("    data.f{v}.xyz = asuint(location);"))
                    }
                    _ => {
                        let r = o.idx[0].base;
                        need(
                            available.is_some_and(|s| s.contains(&r)),
                            "unwritten patch constant read",
                        )?;
                        init.push(format!("    data.f{v}.x = asuint(patch.{});", field(r)))
                    }
                }
            }
            new.push((w[begin] & 0x80000fff) | (1 << 12) | (1 << 20));
            if w[begin] >> 31 != 0 {
                new.push(w[begin + 1])
            }
            new.push(v);
        }
        need(new.len() < 128, "rewritten instruction too long")?;
        new[0] = (new[0] & 0x80ffffff) | ((new.len() as u32) << 24);
        body.push((i, new));
    }
    let mut header = Vec::new();
    fn words(b: &mut Vec<u8>, ns: &[u32]) {
        for n in ns {
            b.extend(n.to_le_bytes())
        }
    }
    fn string(b: &mut Vec<u8>, s: &str) {
        words(b, &[s.len() as u32]);
        b.extend(s.as_bytes())
    }
    words(&mut header, &[0]);
    string(&mut header, "vs_5_0");
    words(&mut header, &[slots.len() as u32]);
    for i in 0..slots.len() as u32 {
        string(&mut header, "TEXCOORD");
        words(&mut header, &[i, i, 1, 15, 0, 0])
    }
    words(&mut header, &[outs.len() as u32]);
    for (i, s) in outs.iter().enumerate() {
        string(
            &mut header,
            if domain {
                text(&s["semantic"])
            } else {
                "TEXCOORD"
            },
        );
        words(
            &mut header,
            &[
                if domain { n(&s["index"]) } else { i as u32 },
                reg(s),
                n(&s["component_type"]),
                n(&s["mask"]),
                if domain { n(&s["system_value"]) } else { 0 },
                s["stream"].as_u64().unwrap_or(0) as u32,
            ],
        )
    }
    let mut state =
        State::parse(&mut Input(&header)).ok_or("unsupported tessellation helper signature")?;
    for (i, w) in body {
        state.offset = i.offset;
        state
            .instruction(i.name, &w)
            .ok_or_else(|| format!("unsupported tessellation instruction {}", i.name))?
    }
    let src = String::from_utf8(state.finish().ok_or("invalid tessellation helper output")?)
        .map_err(err)?;
    Ok((src, init))
}
fn domain(ir: &V, pc: &[V]) -> R<V> {
    need(ir["profile"] == "ds_5_0", "not DS SM5")?;
    let cp = list(&ir["input"]);
    let out = list(&ir["output"]);
    need(
        pc[4..].iter().all(|x| x["read_write_mask"] == 0),
        "read custom DS patch constant unsupported",
    )?;
    let ins = parse(ir)?;
    for (op, t) in [(147, 0x01001893), (149, 0x01001095)] {
        need(
            ins.iter()
                .filter(|i| i.op == op)
                .map(|i| i.w.as_slice())
                .eq([&[t][..]]),
            "unsupported DS triangle control point layout",
        )?
    }
    let (src, init) = helper(
        ins.iter().filter(|i| !matches!(i.op, 147 | 149)),
        cp,
        out,
        true,
        None,
    )?;
    let mut wrapper=vec![structure("FACSDomainCP",cp,false)?,structure("FACSDomainPatch",&pc[4..],true)?,"[domain(\"tri\")]".into(),"FACSDomainBodyOutput FACSDomain(FACSDomainPatch patch, float3 location : SV_DomainLocation, const OutputPatch<FACSDomainCP,3> points) {".into()];
    let arg = if init.is_empty() {
        ""
    } else {
        wrapper.push("    FACSDomainBodyInput data;".into());
        wrapper.extend(init);
        "data"
    };
    wrapper.push(format!("    return FACSDomainBody({arg});\n}}\n"));
    Ok(json!([[["FACSDomainBody", src]], wrapper.join("\n")]))
}
fn valid(ss: &[V]) -> Set<(u32, u8)> {
    ss.iter()
        .flat_map(|s| sm(s).into_bytes().into_iter().map(move |c| (reg(s), c)))
        .collect()
}
fn explicit(body: &[&Ins], cp: &[V], out: &[V]) -> R<String> {
    let mut temps = Set::new();
    let mut writes = Set::new();
    let mut lines = vec![];
    let mut ret = false;
    for i in body {
        let w = &i.w;
        need(!ret, "instructions after CP return")?;
        match i.op {
            95..=97 | 101..=104 => continue,
            62 => {
                need(w.len() == 1, "invalid CP ret")?;
                ret = true;
                continue;
            }
            _ => need(
                i.op == 54 && w[0] & 0x80fff800 == 0,
                "unsupported explicit CP instruction",
            )?,
        }
        let mut p = 1;
        let d = operand(w, &mut p)?;
        let a = operand(w, &mut p)?;
        need(
            p == w.len() && d.modifier == 0 && a.modifier == 0,
            "unsupported CP operand",
        )?;
        let dm = mask(&d)?;
        if d.kind == 0 {
            need(
                dm == "x" && a.kind == 22 && a.idx.is_empty(),
                "unsupported CP temporary",
            )?;
            temps.insert(d.single().ok_or("unsupported CP temporary")?);
            continue;
        }
        need(d.kind == 2, "unsupported CP destination")?;
        let r = d.single().ok_or("unsupported CP destination")?;
        let mut values = Map::new();
        let swizzle = if a.kind == 22 {
            need(a.idx.is_empty() && a.count == 1, "invalid CP ID source")?;
            values.insert(b'x', "id".to_string());
            "xxxx".into()
        } else {
            need(
                a.kind == 1 && a.idx.len() == 2 && a.index(1).is_some(),
                "unsupported explicit CP input",
            )?;
            let rel = a.idx[0]
                .relative
                .as_ref()
                .ok_or("unsupported explicit CP input")?;
            need(
                a.idx[0].base == 0
                    && rel.kind == 0
                    && rel.single().is_some_and(|r| temps.contains(&r))
                    && sw(rel)? == "xxxx"
                    && rel.modifier == 0,
                "unsupported CP relative index",
            )?;
            for (k, s) in cp
                .iter()
                .enumerate()
                .filter(|(_, s)| reg(s) == a.idx[1].base)
            {
                let m = sm(s);
                for (j, c) in m.bytes().enumerate() {
                    let mut e = format!("points[id].f{k}");
                    if m.len() > 1 {
                        e.push('.');
                        e.push(b"xyzw"[j] as char)
                    }
                    values.insert(
                        c,
                        if s["component_type"] == 1 {
                            e
                        } else {
                            format!("asuint({e})")
                        },
                    );
                }
            }
            sw(&a)?
        };
        for c in dm.bytes() {
            let val = values
                .get(&swizzle.as_bytes()[lane(c) as usize])
                .ok_or("CP reads unavailable lane")?;
            lines.push(format!("    o{r}.{} = {val};", c as char));
            writes.insert((r, c));
        }
    }
    need(
        ret && writes == valid(out),
        "incomplete explicit CP write set",
    )?;
    let mut result = vec!["    FACSHullOutput output;".to_owned()];
    for r in out.iter().map(reg).collect::<Set<_>>() {
        result.push(format!("    uint4 o{r} = 0;"))
    }
    result.extend(lines);
    for (i, s) in out.iter().enumerate() {
        let e = format!("o{}.{}", reg(s), sm(s));
        result.push(format!(
            "    output.f{i} = {};",
            match n(&s["component_type"]) {
                1 => e,
                2 => format!("asint({e})"),
                _ => format!("asfloat({e})"),
            }
        ))
    }
    result.push("    return output;".into());
    Ok(result.join("\n"))
}

#[derive(Clone, PartialEq)]
enum Bits {
    Const(u32),
    Expr(String),
}
impl Bits {
    fn constant(&self) -> R<u32> {
        if let Self::Const(x) = self {
            Ok(*x)
        } else {
            Err("nonconstant fork address".into())
        }
    }
    fn code(&self) -> String {
        match self {
            Self::Const(x) => format!("0x{x:08x}u"),
            Self::Expr(s) => s.clone(),
        }
    }
}
type Registers = Map<(u32, u8), Bits>;
fn values(
    o: &Operand,
    temps: &Registers,
    cbs: &Map<u32, u32>,
    instance: Option<u32>,
) -> R<Vec<Option<Bits>>> {
    need(o.modifier == 0, "unsupported indexed HS modifier")?;
    let v: Vec<_> = match o.kind {
        23 => {
            need(o.idx.is_empty(), "invalid fork ID")?;
            vec![Some(Bits::Const(instance.ok_or("invalid fork ID")?)); 4]
        }
        4 => {
            need(o.idx.is_empty(), "indexed HS immediate index")?;
            o.imm
                .iter()
                .cycle()
                .take(4)
                .map(|x| Some(Bits::Const(*x)))
                .collect()
        }
        0 => {
            let r = o.single().ok_or("unsupported indexed HS temp")?;
            b"xyzw"
                .iter()
                .map(|c| temps.get(&(r, *c)).cloned())
                .collect()
        }
        8 => {
            let (b, j) = (
                o.index(0).ok_or("unsupported indexed HS cbuffer read")?,
                o.index(1).ok_or("unsupported indexed HS cbuffer read")?,
            );
            need(
                o.idx.len() == 2 && cbs.get(&b).is_some_and(|count| j < *count),
                "unsupported indexed HS cbuffer read",
            )?;
            "xyzw"
                .chars()
                .map(|c| Some(Bits::Expr(format!("facs_b{b}[{j}].{c}"))))
                .collect()
        }
        _ => return Err("unsupported indexed HS source".into()),
    };
    if o.count == 1 {
        return Ok(v);
    }
    Ok(sw(o)?
        .bytes()
        .map(|c| v[lane(c) as usize].clone())
        .collect())
}
fn indexed(
    header: &[&Ins],
    phases: &[(u32, Vec<&Ins>)],
    pc: &[V],
) -> R<(Vec<String>, Vec<String>)> {
    let mut cbs = Map::new();
    let mut decl = vec![];
    let mut writes = Registers::new();
    for i in header {
        let w = &i.w;
        if i.op == 106 {
            need(
                w.as_slice() == [0x0100086a] || w.as_slice() == [0x0100006a],
                "unsupported indexed HS flags",
            )?;
            continue;
        }
        need(i.op == 89, "unsupported indexed HS resource")?;
        let mut p = 1;
        let o = operand(w, &mut p)?;
        need(
            p == w.len() && o.kind == 8 && o.idx.len() == 2,
            "invalid indexed HS cbuffer",
        )?;
        let (b, count) = (
            o.index(0).ok_or("invalid indexed HS cbuffer")?,
            o.index(1).ok_or("invalid indexed HS cbuffer")?,
        );
        cbs.insert(b, count);
        decl.push(format!(
            "cbuffer facs_cb{b} : register(b{b}) {{ uint4 facs_b{b}[{count}]; }};"
        ))
    }
    for (op, body) in phases {
        need(*op == 115, "indexed join unsupported")?;
        let mut count = None;
        let mut allowed = Set::new();
        let mut ranges = vec![];
        for i in body {
            if i.op == 153 {
                need(count.is_none(), "duplicate fork count")?;
                count = Some(*i.w.get(1).ok_or("invalid fork count")?)
            }
            if !matches!(i.op, 91 | 101..=103) {
                continue;
            }
            let mut p = 1;
            let o = operand(&i.w, &mut p)?;
            let r = o.single().ok_or("unsupported indexed HS declaration")?;
            need(o.kind == 2, "unsupported indexed HS declaration")?;
            let m = mask(&o)?;
            if i.op == 91 {
                need(
                    p + 1 == i.w.len() && (1..=32).contains(&i.w[p]),
                    "invalid indexed output range",
                )?;
                ranges.push((r, i.w[p], m))
            } else {
                allowed.extend(m.bytes().map(|c| (r, c)))
            }
        }
        need(
            (1..=32).contains(&count.unwrap_or(1)),
            "unsupported fork count",
        )?;
        for instance in 0..count.unwrap_or(1) {
            let mut temps = Registers::new();
            let mut ret = false;
            for i in body {
                need(!ret, "indexed HS trailing code")?;
                let w = &i.w;
                let arity = match i.op {
                    95 | 101..=104 | 91 | 153 => continue,
                    62 => {
                        need(w.len() == 1, "indexed HS ret")?;
                        ret = true;
                        continue;
                    }
                    54 => 1,
                    30 | 79 | 56 => 2,
                    55 => 3,
                    _ => return Err("unsupported indexed HS instruction".into()),
                };
                need(w[0] & 0x80fff800 == 0, "unsupported indexed HS instruction")?;
                let mut p = 1;
                let d = operand(w, &mut p)?;
                let mut src = vec![];
                let read = |o: &Operand| values(o, &temps, &cbs, count.map(|_| instance));
                for _ in 0..arity {
                    src.push(read(&operand(w, &mut p)?)?)
                }
                need(
                    p == w.len() && matches!(d.kind, 0 | 2) && d.idx.len() == 1 && d.modifier == 0,
                    "invalid indexed HS operation",
                )?;
                let dm = mask(&d)?;
                let idx = &d.idx[0];
                let r = if let Some(rel) = &idx.relative {
                    let v = read(rel)?;
                    need(
                        d.kind == 2 && v.iter().all(|x| *x == v[0]),
                        "unknown indexed HS destination",
                    )?;
                    let delta = v[0]
                        .as_ref()
                        .ok_or("unknown indexed HS destination")?
                        .constant()?;
                    let r = idx
                        .base
                        .checked_add(delta)
                        .ok_or("indexed HS output outside declared range")?;
                    need(
                        ranges.iter().any(|(a, n, m)| {
                            r >= *a && r - *a < *n && dm.chars().all(|c| m.contains(c))
                        }),
                        "indexed HS output outside declared range",
                    )?;
                    r
                } else {
                    idx.base
                };
                for c in dm.bytes() {
                    let v = src
                        .iter()
                        .map(|a| {
                            a[lane(c) as usize]
                                .as_ref()
                                .ok_or("indexed HS uninitialized value")
                        })
                        .collect::<Result<Vec<_>, _>>()?;
                    let z = match i.op {
                        54 => v[0].clone(),
                        30 => Bits::Const(v[0].constant()?.wrapping_add(v[1].constant()?)),
                        79 => Bits::Const(if v[0].constant()? < v[1].constant()? {
                            u32::MAX
                        } else {
                            0
                        }),
                        55 => v[if v[0].constant().map_err(|_| "nonconstant fork branch")? != 0 {
                            1
                        } else {
                            2
                        }]
                        .clone(),
                        _ => {
                            let (a, b) = (v[0].code(), v[1].code());
                            need(
                                a.len() + b.len() < 1 << 20,
                                "indexed HS expression too large",
                            )?;
                            Bits::Expr(format!("asuint(asfloat({a}) * asfloat({b}))"))
                        }
                    };
                    if d.kind == 0 {
                        temps.insert((r, c), z);
                    } else {
                        need(
                            allowed.contains(&(r, c)) && writes.insert((r, c), z).is_none(),
                            "invalid/overlapping indexed HS write",
                        )?
                    }
                }
            }
            need(ret, "indexed HS missing ret")?;
        }
    }
    let mut fields = vec![];
    for (i, s) in pc.iter().enumerate() {
        need(
            s["component_type"] == 3,
            "unsupported indexed patch data type",
        )?;
        let mut a = vec![];
        for c in sm(s).bytes() {
            let x = writes
                .get(&(reg(s), c))
                .ok_or("incomplete indexed hull patch writes")?;
            a.push(format!("asfloat({})", x.code()))
        }
        let value = if a.len() == 1 {
            a.remove(0)
        } else {
            format!("float{}({})", a.len(), a.join(", "))
        };
        fields.push(format!("    patch.{} = {value};", field(i as u32)))
    }
    Ok((decl, fields))
}
fn outputs(body: &[&Ins], written: &Set<u32>) -> R<Vec<u32>> {
    let mut indices = vec![];
    for i in body {
        need(!matches!(i.op, 153 | 154), "indexed hull phase unsupported")?;
        if matches!(i.op, 101..=103) {
            let mut pos = 1;
            let o = operand(&i.w, &mut pos)?;
            let index = o
                .single()
                .ok_or("unsupported hull patch output declaration")?;
            need(
                o.kind == 2 && index < 4 && o.mode == 0 && o.sel == 1,
                "unsupported hull patch output declaration",
            )?;
            indices.push(index)
        }
    }
    let all: Set<_> = indices.iter().copied().collect();
    need(
        !indices.is_empty() && indices.len() == all.len() && written.is_disjoint(&all),
        "overlapping hull phase outputs",
    )?;
    let mut seen = Set::new();
    let mut branches = vec![];
    for i in body {
        match i.name {
            "loop" | "switch" | "retc" | "break" | "breakc" | "continue" | "continuec" => {
                return Err("unsupported hull output dataflow".into())
            }
            "if" => branches.push((seen.clone(), None)),
            "else" => {
                let (before, first) = branches.last_mut().ok_or("unexpected hull else")?;
                need(first.is_none(), "duplicate hull else")?;
                *first = Some(std::mem::replace(&mut seen, before.clone()))
            }
            "endif" => {
                let (before, first) = branches.pop().ok_or("unexpected hull endif")?;
                seen = &seen & &first.unwrap_or(before)
            }
            "ret" | "nop" | "endloop" | "case" | "default" | "endswitch" => (),
            _ if i.op < 88 => {
                let mut pos = start(&i.w)?;
                let o = operand(&i.w, &mut pos)?;
                if o.kind == 2 {
                    let r = o.single().ok_or("unexpected hull phase output write")?;
                    need(all.contains(&r), "unexpected hull phase output write")?;
                    if o.mode == 0 && o.sel & 1 != 0 {
                        seen.insert(r);
                    }
                }
            }
            _ => (),
        }
    }
    need(
        branches.is_empty() && seen == all,
        "unproven hull phase output initialization",
    )?;
    Ok(indices)
}
fn hull(ir: &V, pc: &[V]) -> R<V> {
    need(ir["profile"] == "hs_5_0", "not HS SM5")?;
    let cp = list(&ir["input"]);
    let out = list(&ir["output"]);
    let ins = parse(ir)?;
    let mut header = vec![];
    let mut decl = Map::new();
    let mut phases: Vec<(u32, Vec<&Ins>)> = vec![];
    for i in &ins {
        if matches!(i.op, 114..=116) {
            phases.push((i.op, vec![]))
        } else if let Some((_, body)) = phases.last_mut() {
            body.push(i)
        } else if matches!(i.op, 113 | 147..=151) {
            need(
                decl.insert(i.op, i.w.as_slice()).is_none(),
                "duplicate hull declaration",
            )?
        } else {
            need(
                matches!(i.op, 53 | 88..=90 | 106),
                "unexpected hull global declaration",
            )?;
            header.push(i)
        }
    }
    need(
        decl.len() == 6
            && [
                (113, 0x01000071),
                (147, 0x01001893),
                (148, 0x01001894),
                (149, 0x01001095),
            ]
            .iter()
            .all(|(op, t)| decl.get(op).is_some_and(|v| *v == [*t]))
            && decl.contains_key(&150)
            && decl.contains_key(&151),
        "unsupported hull triangle control point layout",
    )?;
    let partition = match (decl[&150][0] >> 11) & 7 {
        1 => "integer",
        2 => "pow2",
        3 => "fractional_odd",
        4 => "fractional_even",
        _ => return Err("unsupported hull partition/topology".into()),
    };
    let topology = match (decl[&151][0] >> 11) & 7 {
        3 => "triangle_cw",
        4 => "triangle_ccw",
        _ => return Err("unsupported hull partition/topology".into()),
    };
    let cpbody = if phases.first().is_some_and(|p| p.0 == 114) {
        Some(explicit(&phases.remove(0).1, cp, out)?)
    } else {
        need(same(cp, out), "missing hull CP transform")?;
        None
    };
    need(
        phases.first().is_some_and(|p| p.0 == 115)
            && phases.iter().all(|p| matches!(p.0, 115 | 116)),
        "unsupported hull phase order",
    )?;
    let mut code = vec![];
    let mut calls = vec![];
    let mut wrapper = vec![];
    let custom = pc.len() > 4;
    if custom {
        need(cpbody.is_none(), "custom explicit hull CP unsupported")?;
        (wrapper, calls) = indexed(&header, &phases, pc)?;
    } else {
        let mut written = Set::new();
        let mut join = false;
        for (i, (op, body)) in phases.iter().enumerate() {
            need(!join || *op == 116, "fork after join unsupported")?;
            join |= *op == 116;
            let indices = outputs(body, &written)?;
            let sigs: Vec<_> = indices.iter().map(|j| pc[*j as usize].clone()).collect();
            let prefix = format!("FACSHullPhase{i}");
            let (src, init) = helper(
                header.iter().chain(body).copied(),
                cp,
                &sigs,
                false,
                join.then_some(&written),
            )?;
            code.push(json!([prefix, src]));
            calls.push("    {".into());
            let arg = if init.is_empty() {
                ""
            } else {
                calls.push(format!("    {prefix}Input data;"));
                calls.extend(init);
                "data"
            };
            calls.push(format!("    {prefix}Output result = {prefix}({arg});"));
            for (j, index) in indices.into_iter().enumerate() {
                calls.push(format!("    patch.{} = result.f{j};", field(index)));
                written.insert(index);
            }
            calls.push("    }".into())
        }
        need(written.len() == 4, "incomplete hull patch constants")?;
    }
    wrapper.push(structure("FACSHullCP", cp, false)?);
    if cpbody.is_some() {
        wrapper.push(structure("FACSHullOutput", out, false)?)
    }
    wrapper.extend([
        structure("FACSHullPatchData", &pc[4..], true)?,
        "FACSHullPatchData FACSHullPatch(InputPatch<FACSHullCP,3> points) {".into(),
        "    FACSHullPatchData patch;".into(),
    ]);
    wrapper.extend(calls);
    let result = if cpbody.is_some() {
        "FACSHullOutput"
    } else {
        "FACSHullCP"
    };
    let func = if custom { "main" } else { "FACSHull" };
    wrapper.extend(["    return patch;".into(),"}".into(),"[domain(\"tri\")]".into(),format!("[partitioning(\"{partition}\")]"),format!("[outputtopology(\"{topology}\")]"),"[outputcontrolpoints(3)]".into(),"[patchconstantfunc(\"FACSHullPatch\")]".into(),
 format!("{result} {func}(InputPatch<FACSHullCP,3> points, uint id : SV_OutputControlPointID) {{ {} }}",cpbody.as_deref().unwrap_or("return points[id];"))]);
    let src = wrapper.join("\n") + "\n";
    Ok(if custom {
        json!([[["FACSHull", src]], ""])
    } else {
        json!([code, src])
    })
}
pub(crate) fn programs(hs: &V, ds: &V) -> R<(V, V)> {
    let (a, b) = (patch(hs)?, patch(ds)?);
    need(same(a, b), "tessellation patch constant interface mismatch")?;
    Ok((hull(hs, a)?, domain(ds, b)?))
}
