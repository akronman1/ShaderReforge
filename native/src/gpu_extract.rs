//! Experimental cs_5_0 emission. Any unrecognised layout or instruction
//! declines the entire kernel so the reference path supplies the diagnostic.
use super::{number, text, Operand, LANES};
use crate::transform::{Input, ResultBytes};
use std::collections::{HashMap, HashSet};
type Size = [u32; 3];
struct Buffer<'a> {
    name: &'a str,
    slot: u32,
    dim: u32,
}
struct Kernel<'a> {
    name: &'a str,
    size: Size,
    output: Buffer<'a>,
    input: Option<Buffer<'a>>,
    instructions: Vec<(u32, Vec<u32>)>,
}
fn group(words: &[u32], size: Size) -> bool {
    words == size
        && size.iter().all(|&x| (1..=1024).contains(&x))
        && size[2] <= 64
        && size.iter().product::<u32>() <= 1024
}
fn buffer<'a>(p: &mut Input<'a>, limit: u32) -> Option<Buffer<'a>> {
    let name = text(p)?;
    let slot = number(p)?;
    let dim = number(p)?;
    check!(slot < limit);
    Some(Buffer { name, slot, dim })
}
fn parse(bytes: &[u8]) -> Option<String> {
    let mut p = Input(bytes);
    let name = text(&mut p)?;
    let size = [number(&mut p)?, number(&mut p)?, number(&mut p)?];
    let output = buffer(&mut p, 8)?;
    let input = if number(&mut p)? != 0 {
        Some(buffer(&mut p, 128)?)
    } else {
        None
    };
    let n = p.u32().ok()?;
    let instructions = if n == u32::MAX as usize {
        let mut rows = Vec::new();
        crate::dxbc::walk(p.0, |_, op, raw| {
            if rows.len() >= 8192 || raw.len() > 127 * 4 {
                return Err(());
            }
            let words = raw
                .as_chunks::<4>()
                .0
                .iter()
                .map(|w| u32::from_le_bytes(*w))
                .collect::<Vec<_>>();
            rows.push((op as u32, words));
            Ok(())
        })
        .ok()?;
        check!(rows.pop()?.1 == [0x0100003e]);
        rows
    } else {
        check!(n < 8192);
        let mut instructions = Vec::with_capacity(n);
        for _ in 0..n {
            let op = number(&mut p)?;
            let count = p.u32().ok()?;
            check!((1..=127).contains(&count) && op <= 2047);
            let mut words = Vec::with_capacity(count);
            for _ in 0..count {
                words.push(number(&mut p)?)
            }
            instructions.push((op, words))
        }
        check!(p.0.is_empty());
        instructions
    };
    let vector = input.is_some()
        || instructions
            .iter()
            .any(|(op, _)| matches!(op, 0 | 14 | 50 | 56 | 86 | 156 | 160));
    let k = Kernel {
        name,
        size,
        output,
        input,
        instructions,
    };
    if vector {
        vector_source(&k)
    } else {
        scalar(&k)
    }
}
pub fn compute(bytes: &[u8]) -> ResultBytes {
    parse(bytes).map(String::into_bytes).ok_or(())
}

fn emit(
    k: &Kernel,
    description: &str,
    decl: Vec<String>,
    signature: Vec<&str>,
    body: Vec<String>,
) -> String {
    let [x, y, z] = k.size;
    let mut lines = vec![
        format!("#pragma kernel {}", k.name),
        "#pragma only_renderers d3d11".into(),
        String::new(),
        description.into(),
    ];
    lines.extend(decl);
    lines.extend([
        String::new(),
        format!("[numthreads({x}, {y}, {z})]"),
        format!("void {}({})", k.name, signature.join(", ")),
        "{".into(),
    ]);
    lines.extend(body.into_iter().map(|s| format!("    {s}")));
    lines.push("}\n".into());
    lines.join("\n")
}
fn binary(op: u32) -> Option<(&'static str, &'static str)> {
    Some(match op {
        0 => ("+", "float"),
        14 => ("/", "float"),
        56 => ("*", "float"),
        30 => ("+", "uint"),
        41 => ("<<", "uint"),
        85 => (">>", "uint"),
        1 => ("&", "uint"),
        60 => ("|", "uint"),
        87 => ("^", "uint"),
        _ => return None,
    })
}
fn rhs(op: u32, value: String) -> String {
    if matches!(op, 41 | 85) {
        format!("({value} & 31u)")
    } else {
        value
    }
}
fn scalar(k: &Kernel) -> Option<String> {
    let buf = k.output.name;
    let slot = k.output.slot;
    let mut declared = HashSet::new();
    let mut init = HashSet::new();
    let mut mask = 0;
    let mut temps = 0;
    let mut stored = false;
    let mut body = Vec::new();
    for &(op, ref w) in &k.instructions {
        if w == &[0x0100086a] && declared.is_empty() && body.is_empty() {
            declared.insert(106);
            continue;
        }
        check!(w[0] == (w.len() as u32) << 24 | op);
        let mut args = w[1..].iter().copied();
        let temp = |v: u32| (v < temps).then(|| format!("srTemp{v}"));
        let source = |a: &mut std::iter::Copied<std::slice::Iter<'_, u32>>| -> Option<String> {
            Some(match a.next()? {
                0x4001 => format!("{}u", a.next()?),
                0x10000a => {
                    let key = temp(a.next()?)?;
                    check!(init.contains(&key));
                    key
                }
                t @ (0x2000a | 0x2001a | 0x2002a) => {
                    let i = (t >> 4) & 3;
                    check!(mask & (1 << i) != 0);
                    format!("srThread.{}", LANES.as_bytes()[i as usize] as char)
                }
                _ => return None,
            })
        };
        match op {
            158 | 95 | 104 | 155 => {
                check!(body.is_empty() && declared.insert(op));
                match op {
                    158 => check!(w[1..] == [0x11e000, slot, 4]),
                    95 => {
                        mask = (*w.get(1)? >> 4) & 7;
                        check!(mask != 0 && w[1..] == [0x20002 | mask << 4]);
                    }
                    104 => {
                        temps = *w.get(1)?;
                        check!(temps <= 256 && w.len() == 2);
                    }
                    _ => check!(group(&w[1..], k.size)),
                }
                continue;
            }
            30 | 41 | 85 | 1 | 60 | 87 | 54 => {
                check!(args.next()? == 0x100012);
                let key = temp(args.next()?)?;
                let mut expr = source(&mut args)?;
                if op != 54 {
                    expr = format!("{expr} {} {}", binary(op)?.0, rhs(op, source(&mut args)?));
                }
                let ty = if init.insert(key.clone()) {
                    "uint "
                } else {
                    ""
                };
                body.push(format!("{ty}{key} = {expr};"));
            }
            168 => {
                check!(declared.contains(&158) && args.next()? == 0x11e012 && args.next()? == slot);
                let index = source(&mut args)?;
                check!(source(&mut args)? == "0u");
                body.push(format!("{buf}[{index}] = {};", source(&mut args)?));
                stored = true;
            }
            _ => return None,
        }
        check!(args.next().is_none());
    }
    check!(
        stored
            && declared.contains(&155)
            && [buf, k.name]
                .iter()
                .all(|&s| s != "srThread" && !init.contains(s))
    );
    Some(emit(
        k,
        "// Experimental DXBC recovery. Verify dispatch dimensions and buffer layout.",
        vec![format!(
            "RWStructuredBuffer<uint> {buf} : register(u{slot});"
        )],
        vec!["uint3 srThread : SV_DispatchThreadID"],
        body,
    ))
}

#[derive(Default)]
struct Registers {
    values: HashMap<(u32, char), (&'static str, String)>,
    mask: u32,
    lane: bool,
    temps: u32,
}
impl Registers {
    fn read(&self, o: &Operand, i: usize, ty: &str) -> Option<String> {
        let (actual, mut value) = if o.kind == 4 {
            check!(o.idx.is_empty() && o.mode == 0 && o.sel == 0);
            let bits = o.imm[if o.imm.len() == 1 { 0 } else { i }];
            if ty == "float" && (bits == 0 || (1..255).contains(&((bits >> 23) & 255))) {
                let v = f32::from_bits(bits) as f64;
                // Python uses signed, padded exponents. Delegate rare scientific literals.
                let literal = format!("{v:?}");
                check!(!literal.contains('e'));
                ("float", format!("{literal}f"))
            } else {
                ("uint", format!("{bits}u"))
            }
        } else {
            let c = o.sw()?.as_bytes()[i] as char;
            match o.kind {
                0 => self.values.get(&(o.single()?, c))?.clone(),
                32 => {
                    check!(o.idx.is_empty() && self.mask & (1 << LANES.find(c)?) != 0);
                    ("uint", format!("srThread.{c}"))
                }
                36 => {
                    check!(o.idx.is_empty() && c == 'x' && self.lane);
                    ("uint", "srLane".into())
                }
                _ => return None,
            }
        };
        if actual != ty {
            value = format!("as{ty}({value})")
        }
        check!(ty == "float" || o.modifier <= 1);
        if matches!(o.modifier, 2 | 3) {
            value = format!("abs({value})")
        }
        if matches!(o.modifier, 1 | 3) {
            value = if ty == "uint" {
                format!("(0u - {value})")
            } else {
                format!("(-{value})")
            }
        }
        Some(value)
    }
    fn write(
        &mut self,
        body: &mut Vec<String>,
        dst: &Operand,
        ty: &'static str,
        expr: impl Fn(&Self, usize) -> Option<String>,
    ) -> Option<()> {
        let reg = dst.single()?;
        check!(dst.kind == 0 && dst.modifier == 0 && reg < self.temps);
        let mut pending = Vec::new();
        for c in dst.mask()?.chars() {
            let key = format!("srValue{}", body.len());
            let value = expr(self, LANES.find(c)?)?;
            body.push(format!("{ty} {key} = {value};"));
            pending.push(((reg, c), (ty, key)));
        }
        self.values.extend(pending);
        Some(())
    }
}

fn vector_source(k: &Kernel) -> Option<String> {
    for name in [
        Some(k.name),
        Some(k.output.name),
        k.input.as_ref().map(|b| b.name),
    ]
    .into_iter()
    .flatten()
    {
        check!(
            !matches!(name, "srThread" | "srLane" | "srShared")
                && !name
                    .strip_prefix("srValue")
                    .is_some_and(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()))
        );
    }
    let mut declared = HashSet::new();
    let mut regs = Registers::default();
    let mut body = Vec::new();
    let mut decl = Vec::new();
    let mut signature = Vec::new();
    let mut image = false;
    let mut shared = false;
    let mut stored = false;
    for &(op, ref w) in &k.instructions {
        let mut once = |name| body.is_empty() && declared.insert(name);
        if w == &[0x0100086a] {
            check!(once("flags"));
            continue;
        }
        if w == &[0x010018be] {
            check!(shared);
            body.push("GroupMemoryBarrierWithGroupSync();".into());
            continue;
        }
        let mut pos = 1;
        let flags = if op == 167 && w[0] >> 31 != 0 {
            check!(w.get(1..3)? == [0x80002302, 0x199983]);
            pos = 3;
            0x80000000
        } else if op == 156 {
            0x1800
        } else {
            0
        };
        check!(w[0] == (w.len() as u32) << 24 | flags | op);
        match op {
            162 | 158 | 156 => {
                let (kind, b, token, ty) = match op {
                    162 => ("t", k.input.as_ref()?, 0x107000, "StructuredBuffer<uint>"),
                    158 => ("u", &k.output, 0x11e000, "RWStructuredBuffer<uint>"),
                    _ => ("u", &k.output, 0x11e000, "RWTexture2D<float4>"),
                };
                check!(
                    once(kind)
                        && w[1..] == [token, b.slot, if op == 156 { 0x5555 } else { 4 }]
                        && b.dim == if op == 156 { 2 } else { u32::MAX }
                );
                image |= op == 156;
                decl.push(format!("{ty} {} : register({kind}{});", b.name, b.slot));
            }
            95 if w[1..] == [0x24000] => {
                check!(once("lane"));
                regs.lane = true;
                signature.push("uint srLane : SV_GroupIndex")
            }
            95 => {
                check!(once("thread"));
                regs.mask = (*w.get(1)? >> 4) & 7;
                check!(regs.mask != 0 && w[1..] == [0x20002 | regs.mask << 4]);
                signature.push("uint3 srThread : SV_DispatchThreadID")
            }
            104 => {
                check!(once("temps") && w.len() == 2 && w[1] <= 256);
                regs.temps = w[1];
            }
            160 => {
                check!(
                    once("shared")
                        && w.len() == 5
                        && w[1..4] == [0x11f000, 0, 4]
                        && (1..=8192).contains(&w[4])
                );
                shared = true;
                decl.push(format!("groupshared uint srShared[{}];", w[4]));
            }
            155 => check!(once("threads") && group(&w[1..], k.size)),
            _ => {
                check!(declared.contains("threads"));
                let mut args = Vec::new();
                while pos < w.len() {
                    let a = Operand::read(w, &mut pos, 0)?;
                    check!(a.idx.iter().all(|j| j.relative.is_none()) && args.len() < 4);
                    args.push(a);
                }
                let (dst, src) = args.split_first()?;
                match (op, src) {
                    (_, [a, b]) if binary(op).is_some() => {
                        let (symbol, ty) = binary(op)?;
                        regs.write(&mut body, dst, ty, |r, i| {
                            Some(format!(
                                "{} {symbol} {}",
                                r.read(a, i, ty)?,
                                rhs(op, r.read(b, i, ty)?)
                            ))
                        })?;
                    }
                    (50, [a, b, c]) => regs.write(&mut body, dst, "float", |r, i| {
                        Some(format!(
                            "mad({}, {}, {})",
                            r.read(a, i, "float")?,
                            r.read(b, i, "float")?,
                            r.read(c, i, "float")?
                        ))
                    })?,
                    (86, [a]) => regs.write(&mut body, dst, "float", |r, i| {
                        Some(format!("float({})", r.read(a, i, "uint")?))
                    })?,
                    (54, [a]) => regs.write(&mut body, dst, "uint", |r, i| r.read(a, i, "uint"))?,
                    (167 | 168, [index, offset, value]) => {
                        check!(regs.read(offset, 0, "uint")? == "0u");
                        let address = regs.read(index, 0, "uint")?;
                        let target = if op == 167 { value } else { dst };
                        check!(target.modifier == 0);
                        let slot = target.single()?;
                        let key = match target.kind {
                            31 if shared && slot == 0 => "srShared",
                            7 if op == 167
                                && declared.contains("t")
                                && slot == k.input.as_ref()?.slot =>
                            {
                                k.input.as_ref()?.name
                            }
                            30 if op == 168
                                && declared.contains("u")
                                && slot == k.output.slot
                                && !image =>
                            {
                                k.output.name
                            }
                            _ => return None,
                        };
                        if op == 167 {
                            let mask = dst.mask()?;
                            check!(
                                mask.len() == 1
                                    && target.sw()?.as_bytes()[LANES.find(&mask)?] == b'x'
                            );
                            regs.write(&mut body, dst, "uint", |_, _| {
                                Some(format!("{key}[{address}]"))
                            })?;
                        } else {
                            check!(dst.mask()? == "x");
                            body.push(format!(
                                "{key}[{address}] = {};",
                                regs.read(value, 0, "uint")?
                            ));
                            stored |= target.kind == 30;
                        }
                    }
                    (164, [a, b]) => {
                        check!(
                            image
                                && dst.kind == 30
                                && dst.single()? == k.output.slot
                                && dst.modifier == 0
                                && dst.mask()? == "xyzw"
                        );
                        let coord =
                            format!("{}, {}", regs.read(a, 0, "uint")?, regs.read(a, 1, "uint")?);
                        let rgba = (0..4)
                            .map(|i| regs.read(b, i, "float"))
                            .collect::<Option<Vec<_>>>()?
                            .join(", ");
                        body.push(format!(
                            "{}[uint2({coord})] = float4({rgba});",
                            k.output.name
                        ));
                        stored = true;
                    }
                    _ => return None,
                }
            }
        }
    }
    check!(
        stored
            && declared.contains("threads")
            && declared.contains("u")
            && (k.input.is_none() || declared.contains("t"))
    );
    Some(emit(
        k,
        "// Experimental recovery. Structured buffers preserve raw 32-bit values.",
        decl,
        signature,
        body,
    ))
}
