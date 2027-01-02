//! Typed DXBC -> HLSL. A declined packet returns to lift2.py for the
//! original diagnostic. No unhandled opcode may produce a partial shader.
use crate::transform::{Input, ResultBytes};
use std::cell::{Cell, RefCell};
use std::collections::{BTreeMap as Map, BTreeSet as Set};

const LANES: &str = "xyzw";
const LIMIT: usize = 64 << 20;
macro_rules! check {
    ($ok:expr) => {
        if !($ok) {
            return None;
        }
    };
}
#[path = "tess_research.rs"]
pub(crate) mod tess_research;
#[path = "gpu_extract.rs"]
pub(crate) mod gpu_extract;

fn lanes(mask: u32) -> String {
    LANES
        .chars()
        .enumerate()
        .filter_map(|(i, c)| (mask & (1 << i) != 0).then_some(c))
        .collect()
}
fn vector(f: impl Fn(char) -> String) -> String {
    LANES.chars().map(f).collect::<Vec<_>>().join(", ")
}
fn hex(n: u32) -> String {
    format!("0x{n:08x}u")
}
fn modified(mut e: String, m: u32) -> String {
    if m >= 2 {
        e = format!("abs({e})");
    }
    if m & 1 != 0 {
        e = format!("-({e})");
    }
    e
}
fn number(input: &mut Input) -> Option<u32> {
    input.u32().ok().map(|n| n as u32)
}
fn text<'a>(input: &mut Input<'a>) -> Option<&'a str> {
    let n = input.u32().ok()?;
    std::str::from_utf8(input.take(n).ok()?).ok()
}

struct Index {
    base: u32,
    relative: Option<Box<Operand>>,
}
struct Operand {
    kind: u32,
    count: u32,
    mode: u32,
    sel: u32,
    modifier: u32,
    idx: Vec<Index>,
    imm: Vec<u32>,
}
impl Operand {
    fn read(w: &[u32], pos: &mut usize, depth: u32) -> Option<Self> {
        check!(depth < 8);
        let token = *w.get(*pos)?;
        *pos += 1;
        let kind = (token >> 12) & 255;
        let count = token & 3;
        let modifier = if token >> 31 != 0 {
            let ex = *w.get(*pos)?;
            *pos += 1;
            check!(ex & 63 == 1 && ex & !0x3fc1 == 0 && (ex >> 6) & 255 <= 3);
            (ex >> 6) & 255
        } else {
            0
        };
        let dim = (token >> 20) & 3;
        let mut idx = Vec::with_capacity(dim as usize);
        for i in 0..dim {
            let repr = (token >> (22 + 3 * i)) & 7;
            check!(matches!(repr, 0 | 2 | 3));
            let base = if repr == 2 {
                0
            } else {
                let v = *w.get(*pos)?;
                *pos += 1;
                v
            };
            let relative = if repr == 0 {
                None
            } else {
                Some(Box::new(Self::read(w, pos, depth + 1)?))
            };
            idx.push(Index { base, relative });
        }
        let mut imm = Vec::new();
        if matches!(kind, 4 | 5) {
            check!(count == 2 || (count == 1 && kind == 4));
            let n = if count == 1 { 1 } else { 4 };
            imm.extend_from_slice(w.get(*pos..*pos + n)?);
            *pos += n;
        }
        Some(Self {
            kind,
            count,
            mode: (token >> 2) & 3,
            sel: (token >> 4) & 255,
            modifier,
            idx,
            imm,
        })
    }
    fn encode(&self, b: &mut Vec<u8>) {
        for n in [
            self.kind,
            self.count,
            self.mode,
            self.sel,
            self.modifier,
            self.idx.len() as u32,
            self.imm.len() as u32,
        ] {
            b.push(n as u8);
        }
        for j in &self.idx {
            b.extend(j.base.to_le_bytes());
            b.push(j.relative.is_some() as u8);
            if let Some(rel) = &j.relative {
                rel.encode(b);
            }
        }
        for v in &self.imm {
            b.extend(v.to_le_bytes());
        }
    }
    fn index(&self, i: usize) -> Option<u32> {
        let j = self.idx.get(i)?;
        j.relative.is_none().then_some(j.base)
    }
    fn single(&self) -> Option<u32> {
        check!(self.idx.len() == 1);
        self.index(0)
    }
    fn mask(&self) -> Option<String> {
        check!(self.count == 2 && self.mode == 0 && (1..16).contains(&self.sel));
        Some(lanes(self.sel))
    }
    fn sw(&self) -> Option<String> {
        check!(self.count == 2 && matches!(self.mode, 1 | 2));
        Some(
            (0..4)
                .map(|i| {
                    let shift = if self.mode == 2 { 0 } else { 2 * i };
                    LANES.as_bytes()[((self.sel >> shift) & 3) as usize] as char
                })
                .collect(),
        )
    }
    fn scalar(&self) -> bool {
        self.kind == 4 && self.count == 1 || self.count == 2 && self.mode == 2
    }
    fn depth(&self) -> bool {
        matches!(self.kind, 12 | 38 | 39)
    }
}

fn operands(w: &[u32], mut pos: usize, count: usize) -> Option<Vec<Operand>> {
    let mut args = Vec::with_capacity(count);
    for _ in 0..count {
        args.push(Operand::read(w, &mut pos, 0)?);
    }
    check!(pos == w.len());
    Some(args)
}

// The standalone operand API is also used by compute and tessellation callers.
pub fn operand(bytes: &[u8]) -> ResultBytes {
    let mut input = Input(bytes);
    let depth = number(&mut input).ok_or(())?;
    if input.0.len() % 4 != 0 || input.0.len() > 4096 {
        return Err(());
    }
    let words = input
        .0
        .as_chunks::<4>()
        .0
        .iter()
        .map(|b| u32::from_le_bytes(*b))
        .collect::<Vec<_>>();
    let mut pos = 0;
    let o = Operand::read(&words, &mut pos, depth).ok_or(())?;
    let mut result = (pos as u32).to_le_bytes().to_vec();
    o.encode(&mut result);
    Ok(result)
}

struct Sig {
    semantic: String,
    field: String,
    ty: &'static str,
    reg: u32,
    mask: u32,
    system: u32,
    special: u32,
}
impl Sig {
    fn parse(
        input: &mut Input,
        i: usize,
        flags: u32,
        geometry: bool,
        output: bool,
    ) -> Option<Self> {
        let name = text(input)?;
        check!(
            !name.is_empty()
                && name.len() <= 4096
                && !name.as_bytes()[0].is_ascii_digit()
                && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
        );
        let index = number(input)?;
        let reg = number(input)?;
        let ty = match number(input)? {
            1 => "uint",
            2 => "int",
            3 => "float",
            _ => return None,
        };
        let mask = number(input)?;
        let system = number(input)?;
        let stream = number(input)?;
        check!(!geometry || !output || stream == 0);
        let upper = name.to_ascii_uppercase();
        let special = if reg == u32::MAX && mask == 1 {
            match (output, upper.as_str(), ty) {
                (true, "SV_DEPTH", "float") => 12,
                (true, "SV_DEPTHGREATEREQUAL", "float") => 38,
                (true, "SV_DEPTHLESSEQUAL", "float") => 39,
                (true, "SV_COVERAGE", "uint") => 15,
                (false, "SV_PRIMITIVEID", "uint") if geometry => 11,
                (false, "SV_GSINSTANCEID", "uint") if geometry => 37,
                _ => return None,
            }
        } else {
            check!(reg < 128 && mask & 15 != 0);
            0
        };
        let semantic = if index != 0 || !upper.starts_with("SV_") || upper == "SV_TARGET" {
            format!("{name}{index}")
        } else {
            name.to_string()
        };
        let field = if flags & 16 != 0 {
            format!("sr_{}_{i}", semantic.to_ascii_lowercase())
        } else {
            format!("f{i}")
        };
        Some(Self {
            semantic,
            field,
            ty,
            reg,
            mask,
            system,
            special,
        })
    }
}

#[derive(Default)]
struct Switch {
    labels: Set<u32>,
    default: bool,
    open: bool,
    terminal: bool,
}
impl Switch {
    fn labeled(&self) -> bool {
        self.default || !self.labels.is_empty()
    }
}

#[derive(Clone, Copy)]
struct Texture {
    kind: &'static str,
    dim: usize,
    ty: &'static str,
    code: u32,
    rt: u32,
}
impl Texture {
    fn spatial(self) -> usize {
        self.dim - usize::from(self.kind.ends_with("Array"))
    }
}

#[derive(Default)]
struct State<'a> {
    profile: &'a str,
    geometry: bool,
    pixel: bool,
    sm5: bool,
    explicit: bool,
    system_only: bool,
    no_emit: bool,
    research: bool,
    inputs: Vec<Sig>,
    outputs: Vec<Sig>,
    inregs: Set<u32>,
    outregs: Set<u32>,
    depth: u32,
    coverage: bool,
    primitive_id: bool,
    instance_sig: bool,
    temps: u32,
    indexable: Map<u32, u32>,
    buffers: Map<u32, u32>,
    icb: Vec<u32>,
    textures: Map<u32, Texture>,
    samplers: Map<u32, u32>,
    raw: Set<u32>,
    structured: Map<u32, u32>,
    interp: Map<u32, u32>,
    ranges: Vec<(u32, u32, u32)>,
    used: RefCell<Set<(u32, u32, u32)>>,
    primitive: Option<(&'static str, u32)>,
    topology: Option<&'static str>,
    max_vertices: Option<u32>,
    stream: bool,
    instances: Option<u32>,
    vertices: Set<u32>,
    id_decl: bool,
    instance_decl: bool,
    instance_used: Cell<bool>,
    fp64: bool,
    precise: bool,
    code_started: bool,
    returned: bool,
    offset: u32,
    conversions: Set<String>,
    stack: Vec<&'static str>,
    switches: Vec<Switch>,
    body: Vec<String>,
    bytes: usize,
}

impl<'a> State<'a> {
    fn parse(input: &mut Input<'a>) -> Option<Self> {
        let flags = number(input)?;
        let profile = text(input)?;
        check!(matches!(
            profile,
            "vs_4_0"
                | "vs_4_1"
                | "vs_5_0"
                | "ps_4_0"
                | "ps_4_1"
                | "ps_5_0"
                | "gs_4_0"
                | "gs_4_1"
                | "gs_5_0"
        ));
        let mut s = State {
            profile,
            geometry: profile.starts_with("gs"),
            pixel: profile.starts_with("ps"),
            sm5: profile.ends_with("_5_0"),
            explicit: flags & 1 != 0,
            system_only: flags & 2 != 0,
            no_emit: flags & 4 != 0,
            research: flags & 8 != 0,
            ..Self::default()
        };
        check!(s.geometry || !(s.explicit || s.no_emit));
        for output in [false, true] {
            let n = number(input)?;
            check!(n <= 16384);
            for _ in 0..n {
                let i = if output {
                    s.outputs.len()
                } else {
                    s.inputs.len()
                };
                let sig = Sig::parse(input, i, flags, s.geometry, output)?;
                match sig.special {
                    11 => {
                        check!(!s.primitive_id);
                        s.primitive_id = true;
                        continue;
                    }
                    37 => {
                        check!(!s.instance_sig);
                        s.instance_sig = true;
                        continue;
                    }
                    15 => {
                        check!(s.pixel);
                        s.coverage = true;
                    }
                    12 | 38 | 39 => {
                        check!(s.pixel && s.depth == 0 && (sig.special == 12 || s.sm5));
                        s.depth = sig.special;
                    }
                    _ => {
                        if output {
                            s.outregs.insert(sig.reg);
                        } else {
                            s.inregs.insert(sig.reg);
                        }
                    }
                }
                if output {
                    s.outputs.push(sig);
                } else {
                    s.inputs.push(sig);
                }
            }
        }
        check!(s.outputs.is_empty() == s.no_emit);
        Some(s)
    }
    fn emit(&mut self, line: impl AsRef<str>) -> Option<()> {
        let line = line.as_ref();
        check!(self.stack.len() < 1024);
        self.bytes += line.len() + 4 * (self.stack.len() + 1) + 1;
        check!(self.bytes <= LIMIT);
        self.body.push("    ".repeat(self.stack.len() + 1) + line);
        Some(())
    }
    fn reg(&self, o: &Operand) -> Option<String> {
        let idx = &o.idx;
        if self.geometry && o.kind == 1 {
            check!(idx.len() == 2);
            let reg = o.index(1)?;
            check!(self.inregs.contains(&reg));
            return Some(format!(
                "v{reg}[{}]",
                self.subscript(&idx[0], self.primitive?.1)?
            ));
        }
        if o.kind == 1 && !self.geometry && idx.len() == 1 && idx[0].relative.is_some() {
            let b = idx[0].base;
            let rel = idx[0].relative.as_ref()?;
            check!(matches!(rel.kind, 0 | 1) && rel.modifier == 0 && rel.single().is_some());
            let sw = rel.sw()?;
            check!(sw.as_bytes().iter().all(|&x| x == sw.as_bytes()[0]));
            let bits = o.sw()?.bytes().fold(0u32, |v, c| v | (1 << lane(c)));
            let candidates = |any: bool| {
                self.ranges
                    .iter()
                    .copied()
                    .filter(move |&(lo, n, m)| bits & m == bits && (any || lo <= b && b < lo + n))
            };
            let mut found = candidates(false);
            if found.clone().next().is_none() && b == 0 {
                found = candidates(true);
            }
            let (lo, n, m) = found.next()?;
            check!(found.next().is_none());
            for i in lo..lo + n {
                let mut covered = 0;
                for sig in self.inputs.iter().filter(|s| s.reg == i && s.mask & m != 0) {
                    check!(
                        sig.system == 0
                            && !sig.semantic.to_ascii_uppercase().starts_with("SV_")
                            && covered & sig.mask & m == 0
                    );
                    covered |= sig.mask & m;
                }
                check!(
                    covered == m
                        && (!self.pixel
                            || self.interp.contains_key(&lo)
                                && self.interp.get(&i) == self.interp.get(&lo))
                );
            }
            self.used.borrow_mut().insert((lo, n, m));
            return Some(format!(
                "facs_input_range_{lo}_{m}[({b}u + ({}).x - {lo}u)]",
                self.src(rel, "uint")?
            ));
        }
        if o.kind <= 2 {
            let i = o.single()?;
            check!(match o.kind {
                0 => i < self.temps,
                1 => self.inregs.contains(&i),
                _ => self.outregs.contains(&i),
            });
            return Some(format!("{}{i}", ["r", "v", "o"][o.kind as usize]));
        }
        let (base, size) = match o.kind {
            3 | 8 => {
                check!(idx.len() == 2);
                let i = o.index(0)?;
                if o.kind == 3 {
                    (format!("x{i}"), *self.indexable.get(&i)?)
                } else {
                    (format!("facs_b{i}"), *self.buffers.get(&i)?)
                }
            }
            9 => {
                check!(idx.len() == 1 && !self.icb.is_empty());
                ("facs_icb".into(), (self.icb.len() / 4) as u32)
            }
            _ => return None,
        };
        Some(format!("{base}[{}]", self.subscript(idx.last()?, size)?))
    }
    fn subscript(&self, j: &Index, size: u32) -> Option<String> {
        if let Some(rel) = &j.relative {
            check!(matches!(rel.kind, 0 | 1) && rel.modifier == 0);
            Some(format!("({}u + ({}).x)", j.base, self.src(rel, "uint")?))
        } else {
            check!(j.base < size);
            Some(j.base.to_string())
        }
    }
    fn src(&self, o: &Operand, ty: &str) -> Option<String> {
        let e = self.unmodified(o, ty)?;
        check!(o.modifier == 0 || matches!(ty, "float" | "int"));
        Some(modified(e, o.modifier))
    }
    fn unmodified(&self, o: &Operand, ty: &str) -> Option<String> {
        let mut e = match o.kind {
            4 => {
                let mut value = format!(
                    "uint4({})",
                    o.imm
                        .iter()
                        .cycle()
                        .take(4)
                        .map(|&v| hex(v))
                        .collect::<Vec<_>>()
                        .join(", ")
                );
                if o.count == 2 {
                    if o.mode == 0 {
                        check!(o.sel == 0);
                    } else {
                        value.push('.');
                        value.push_str(&o.sw()?);
                    }
                }
                value
            }
            11 if self.geometry => {
                check!(
                    self.primitive_id
                        && self.id_decl
                        && o.idx.is_empty()
                        && o.count == 1
                        && o.modifier == 0
                );
                format!("uint4({})", ["facs_primitive_id"; 4].join(","))
            }
            37 if self.geometry => {
                check!(
                    self.sm5
                        && self.instances.is_some()
                        && o.idx.is_empty()
                        && (o.count == 1 || o.count == 2 && o.mode == 2 && o.sel == 0)
                        && o.modifier == 0
                );
                self.instance_used.set(true);
                format!("uint4({})", ["facs_gs_instance_id"; 4].join(","))
            }
            _ => format!("{}.{}", self.reg(o)?, o.sw()?),
        };
        if o.kind <= 3 && e.ends_with(".xyzw") {
            e.truncate(e.len() - 5);
        }
        if ty != "uint" {
            e = format!("as{ty}({e})");
        }
        Some(e)
    }
    fn store(&mut self, d: &Operand, e: String, ty: &str, sat: bool) -> Option<()> {
        self.write(d, e, ty, sat, false)
    }
    fn write(
        &mut self,
        d: &Operand,
        mut e: String,
        ty: &str,
        sat: bool,
        projected: bool,
    ) -> Option<()> {
        if d.kind == 13 {
            return Some(());
        }
        check!(d.modifier == 0);
        let special = d.depth() || d.kind == 15;
        let m = if special {
            check!(
                d.count == 1
                    && d.idx.is_empty()
                    && (d.kind == self.depth && ty == "float"
                        || d.kind == 15 && self.coverage && ty == "uint")
            );
            "x".to_string()
        } else {
            check!(matches!(d.kind, 0 | 2 | 3));
            d.mask()?
        };
        if sat {
            check!(ty == "float");
            e = format!("saturate({e})");
        }
        if self.precise && ty == "float" {
            let name = format!("facs_precise{}_{}", self.offset, self.body.len());
            let width = if projected { m.len() } else { 4 };
            self.emit(format!("precise float{} {name} = {e};", suffix(width)))?;
            e = name;
        }
        if ty != "uint" {
            e = format!("asuint({e})");
        }
        let dst = if d.depth() {
            "facs_depth".into()
        } else if d.kind == 15 {
            "facs_coverage".into()
        } else {
            self.reg(d)?
        };
        if m == "xyzw" {
            self.emit(format!("{dst} = {e};"))
        } else if projected {
            self.emit(format!("{dst}.{m} = {e};"))
        } else {
            self.emit(format!("{dst}.{m} = ({e}).{m};"))
        }
    }

    fn declare(&mut self, op: &str, w: &[u32], flags: u32) -> Option<()> {
        let mut p = 1;
        let f = flags >> 11;
        match op {
            "dcl_gs_input_primitive" if self.geometry => {
                check!(w.len() == 1 && self.primitive.is_none());
                self.primitive = Some(match f {
                    1 => ("point", 1),
                    2 => ("line", 2),
                    3 => ("triangle", 3),
                    6 => ("lineadj", 4),
                    7 => ("triangleadj", 6),
                    _ => return None,
                });
            }
            "dcl_gs_output_primitive_topology" if self.geometry => {
                check!(w.len() == 1 && self.topology.is_none());
                self.topology = Some(match f {
                    1 => "PointStream",
                    3 => "LineStream",
                    5 => "TriangleStream",
                    _ => return None,
                });
            }
            "dcl_max_output_vertex_count" if self.geometry => {
                check!(
                    w.len() == 2
                        && f == 0
                        && self.max_vertices.is_none()
                        && (1..=1024).contains(&w[1])
                );
                self.max_vertices = Some(w[1]);
            }
            "op_143" if self.geometry => {
                let o = Operand::read(w, &mut p, 0)?;
                check!(
                    p == w.len()
                        && f == 0
                        && o.kind == 16
                        && o.single()? == 0
                        && o.count == 0
                        && !self.stream
                );
                self.stream = true;
            }
            "op_206" if self.geometry => {
                check!(
                    self.sm5
                        && w.len() == 2
                        && f == 0
                        && self.instances.is_none()
                        && (1..=32).contains(&w[1])
                );
                self.instances = Some(w[1]);
            }
            "op_161" | "op_162" | "dcl_resource" => {
                let o = Operand::read(w, &mut p, 0)?;
                let i = o.single()?;
                check!(
                    o.kind == 7
                        && !self.textures.contains_key(&i)
                        && !self.raw.contains(&i)
                        && !self.structured.contains_key(&i)
                );
                if op == "dcl_resource" {
                    check!(p + 1 == w.len() && flags & !0xf800 == 0);
                    let (kind, dim) = match f {
                        1 => ("Buffer", 1),
                        2 => ("Texture1D", 1),
                        3 => ("Texture2D", 2),
                        5 => ("Texture3D", 3),
                        6 => ("TextureCube", 3),
                        7 => ("Texture1DArray", 2),
                        8 => ("Texture2DArray", 3),
                        _ => return None,
                    };
                    let rt = w[p];
                    let ty = match rt {
                        0x1111 | 0x2222 | 0x5555 => "float",
                        0x3333 => "int",
                        0x4444 => "uint",
                        _ => return None,
                    };
                    self.textures.insert(
                        i,
                        Texture {
                            kind,
                            dim,
                            ty,
                            code: f,
                            rt,
                        },
                    );
                } else {
                    check!(self.sm5 && f == 0 && o.modifier == 0);
                    if op == "op_161" {
                        check!(p == w.len());
                        self.raw.insert(i);
                    } else {
                        check!(p + 1 == w.len() && (4..=2048).contains(&w[p]) && w[p] % 4 == 0);
                        self.structured.insert(i, w[p]);
                    }
                }
            }
            "dcl_temps" => {
                check!(w.len() == 2 && w[1] < 4096);
                self.temps = w[1];
            }
            "dcl_indexable_temp" => {
                check!(
                    w.len() == 4
                        && w[1] < 4096
                        && (1..=4096).contains(&w[2])
                        && w[3] == 4
                        && !self.indexable.contains_key(&w[1])
                        && self.indexable.values().sum::<u32>() + w[2] <= 4096
                );
                self.indexable.insert(w[1], w[2]);
            }
            "dcl_constant_buffer" => {
                let o = Operand::read(w, &mut p, 0)?;
                check!(
                    p == w.len()
                        && o.kind == 8
                        && o.idx.len() == 2
                        && (1..=4096).contains(&o.index(1)?)
                );
                self.buffers.insert(o.index(0)?, o.index(1)?);
            }
            "dcl_sampler" => {
                let o = Operand::read(w, &mut p, 0)?;
                check!(o.kind == 6 && p == w.len() && f & 15 <= 1);
                self.samplers.insert(o.single()?, f & 15);
            }
            "dcl_index_range" => {
                let o = Operand::read(w, &mut p, 0)?;
                let n = *w.get(p)?;
                check!(
                    f == 0
                        && matches!(o.kind, 1 | 2)
                        && o.modifier == 0
                        && p + 1 == w.len()
                        && o.mask().is_some()
                        && (1..=128).contains(&n)
                );
                let gs = self.geometry && o.kind == 1;
                check!(o.idx.len() == if gs { 2 } else { 1 });
                if gs {
                    check!(o.index(0)? == self.primitive?.1);
                }
                check!(!(self.pixel && o.kind == 2));
                let start = o.index(o.idx.len() - 1)?;
                let regs = if o.kind == 1 {
                    &self.inregs
                } else {
                    &self.outregs
                };
                check!(start < 128 && (start..start + n).all(|i| regs.contains(&i)));
                if o.kind == 1 && !gs {
                    self.ranges.push((start, n, o.sel));
                }
            }
            "dcl_input" | "dcl_input_siv" | "dcl_input_sgv" | "dcl_output" | "dcl_output_siv"
            | "dcl_output_sgv" | "dcl_input_ps" | "dcl_input_ps_siv" | "dcl_input_ps_sgv" => {
                let o = Operand::read(w, &mut p, 0)?;
                let end = p + usize::from(op.ends_with("siv") || op.ends_with("sgv"));
                if self.geometry && matches!(op, "dcl_input" | "dcl_input_siv" | "dcl_input_sgv") {
                    if o.kind == 37 {
                        check!(
                            self.sm5
                                && op == "dcl_input"
                                && !self.instance_decl
                                && o.idx.is_empty()
                                && o.count <= 1
                                && o.modifier == 0
                                && p == w.len()
                        );
                        self.instance_decl = true;
                    } else if o.kind == 11 {
                        check!(
                            op == "dcl_input"
                                && self.primitive_id
                                && !self.id_decl
                                && o.idx.is_empty()
                                && o.count == 0
                                && p == w.len()
                        );
                        self.id_decl = true;
                    } else {
                        check!(
                            o.kind == 1
                                && o.idx.len() == 2
                                && self.inregs.contains(&o.index(1)?)
                                && end == w.len()
                        );
                        self.vertices.insert(o.index(0)?);
                    }
                } else if op == "dcl_output" && o.kind == 15 {
                    check!(self.coverage && o.count <= 1 && o.idx.is_empty() && p == w.len());
                } else if op == "dcl_output" && o.depth() {
                    check!(
                        o.kind == self.depth && o.count == 1 && o.idx.is_empty() && p == w.len()
                    );
                } else {
                    let i = o.single()?;
                    check!(
                        end == w.len()
                            && (o.kind == 1 && self.inregs.contains(&i)
                                || o.kind == 2 && self.outregs.contains(&i))
                    );
                    if op.starts_with("dcl_input_ps") {
                        check!(f & 15 < 8);
                        self.interp.insert(i, f & 15);
                    }
                }
            }
            "dcl_global_flags" => {
                self.fp64 = self.research && self.profile == "ps_5_0" && f == 0x43;
                check!(self.fp64 || f <= 1 || self.sm5 && matches!(f, 8 | 9));
            }
            _ => return None,
        }
        Some(())
    }

    fn assignments(&self) -> Vec<String> {
        self.outputs
            .iter()
            .map(|s| {
                let e = match s.special {
                    15 => "facs_coverage.x".to_owned(),
                    0 => format!("o{}.{}", s.reg, lanes(s.mask)),
                    _ => "facs_depth.x".to_owned(),
                };
                let value = if s.ty == "uint" {
                    e
                } else {
                    format!("as{}({e})", s.ty)
                };
                format!("output.{} = {value};", s.field)
            })
            .collect()
    }
    fn returns(&self) -> Vec<String> {
        if self.geometry {
            return vec!["return;".into()];
        }
        let mut lines = self.assignments();
        lines.push("return output;".into());
        lines
    }
    fn label(&mut self, op: &str, w: &[u32], pos: usize) -> Option<()> {
        check!(self.stack.last() == Some(&"switch"));
        let mut info = self.switches.pop()?;
        if info.open {
            check!(info.terminal || op == "endswitch");
            if !info.terminal {
                self.emit("    break;")?;
            }
            self.emit("}")?;
        }
        if op == "endswitch" {
            check!(w.len() == 1 && info.labeled());
            if !info.open && !info.terminal {
                self.emit("    break;")?;
            }
            self.stack.pop();
            return self.emit("}");
        }
        if op == "case" {
            let a = operands(w, pos, 1)?;
            let o = &a[0];
            check!(o.kind == 4 && o.count == 1 && o.modifier == 0 && info.labels.insert(o.imm[0]));
            self.emit(format!("case {}:", hex(o.imm[0])))?;
        } else {
            check!(w.len() == 1 && !info.default);
            info.default = true;
            self.emit("default:")?;
        }
        info.terminal = false;
        info.open = false;
        self.switches.push(info);
        Some(())
    }

    fn instruction(&mut self, op: &str, w: &[u32]) -> Option<()> {
        check!(!self.returned && (!self.no_emit || op.starts_with("dcl_") || op == "ret"));
        let token = *w.first()?;
        let mut flags = token & 0xfff800;
        if op == "customdata" {
            check!(
                !self.code_started
                    && self.icb.is_empty()
                    && token == 0x1835
                    && w.len() >= 6
                    && w[1] as usize == w.len()
                    && (w.len() - 2) % 4 == 0
            );
            self.icb.extend_from_slice(&w[2..]);
            return Some(());
        }
        if op.starts_with("dcl_") || matches!(op, "op_143" | "op_206" | "op_161" | "op_162") {
            check!(!self.code_started && token >> 31 == 0);
            return self.declare(op, w, flags);
        }
        self.code_started = true;
        self.precise = self.fp64 && flags & 0x780000 != 0;
        if self.fp64 {
            flags &= !0x780000;
        }
        let (pos, ext) = Extension::parse(op, w)?;
        if matches!(op, "case" | "default" | "endswitch") {
            check!(flags == 0);
            return self.label(op, w, pos);
        }
        if self.stack.last() == Some(&"switch") {
            let sw = self.switches.last_mut()?;
            check!(sw.labeled() && !sw.terminal);
            let start = !sw.open;
            sw.open = true;
            sw.terminal = matches!(op, "break" | "ret" | "continue");
            if start {
                self.emit("{")?;
            }
        }
        match op {
            "switch" => {
                check!(flags == 0);
                let a = operands(w, pos, 1)?;
                self.emit(format!("switch (({}).x) {{", self.src(&a[0], "uint")?))?;
                self.stack.push("switch");
                self.switches.push(Switch::default());
            }
            "if" | "breakc" | "continuec" | "discard" | "retc" => {
                check!(matches!(flags, 0 | 0x40000));
                let a = operands(w, pos, 1)?;
                check!(a[0].modifier == 0);
                let test = if flags == 0 { "==" } else { "!=" };
                let condition = format!("if (({}).x {test} 0u)", self.src(&a[0], "uint")?);
                match op {
                    "if" => {
                        self.emit(condition + " {")?;
                        self.stack.push("if");
                    }
                    "discard" => {
                        check!(self.pixel);
                        self.emit(condition + " discard;")?;
                    }
                    "retc" => {
                        self.emit(condition + " {")?;
                        for line in self.returns() {
                            self.emit(format!("    {line}"))?;
                        }
                        self.emit("}")?;
                    }
                    _ => {
                        check!(
                            self.stack.contains(&"loop")
                                || op == "breakc" && self.stack.contains(&"switch")
                        );
                        self.emit(format!("{condition} {};", op.strip_suffix('c')?))?;
                    }
                }
            }
            "loop" | "endloop" | "endif" | "else" | "break" | "continue" | "ret" | "nop" => {
                check!(w.len() == 1 && flags == 0);
                match op {
                    "loop" => {
                        self.emit("[loop] while (true) {")?;
                        self.stack.push("loop");
                    }
                    "endloop" | "endif" | "else" => {
                        let top = self.stack.pop()?;
                        check!(matches!(
                            (op, top),
                            ("endloop", "loop") | ("else", "if") | ("endif", "if" | "else")
                        ));
                        if op == "else" {
                            self.emit("} else {")?;
                            self.stack.push("else");
                        } else {
                            self.emit("}")?;
                        }
                    }
                    "break" | "continue" => {
                        check!(
                            self.stack.contains(&"loop")
                                || op == "break" && self.stack.contains(&"switch")
                        );
                        self.emit(format!("{op};"))?;
                    }
                    "ret" => {
                        if self.stack.is_empty() {
                            self.returned = true;
                        } else {
                            for line in self.returns() {
                                self.emit(line)?;
                            }
                        }
                    }
                    _ => {}
                }
            }
            "emit" | "cut" | "emitthencut" | "op_117" | "op_118" | "op_119" => {
                check!(
                    self.geometry
                        && self.topology.is_some()
                        && self.max_vertices.is_some()
                        && flags == 0
                );
                let n = self.primitive?.1;
                check!(self.vertices.iter().all(|&x| x == n));
                if op.starts_with("op_") {
                    let a = operands(w, pos, 1)?;
                    let o = &a[0];
                    check!(
                        self.stream
                            && o.kind == 16
                            && o.single()? == 0
                            && o.count == 0
                            && o.modifier == 0
                    );
                } else {
                    check!(w.len() == 1 && !self.stream);
                }
                if matches!(op, "emit" | "emitthencut" | "op_117" | "op_119") {
                    let indent = if self.explicit { "    " } else { "" };
                    if self.explicit {
                        self.emit("{")?;
                        self.emit("    Output output = (Output)0;")?;
                    }
                    for line in self.assignments() {
                        self.emit(format!("{indent}{line}"))?;
                    }
                    self.emit(format!("{indent}facs_stream.Append(output);"))?;
                    if self.explicit {
                        self.emit("}")?;
                    }
                    for i in self.outregs.clone() {
                        self.emit(format!("o{i} = 0;"))?;
                    }
                }
                if matches!(op, "cut" | "emitthencut" | "op_118" | "op_119") {
                    self.emit("facs_stream.RestartStrip();")?;
                }
            }
            "op_111" | "resinfo" => return self.info(op, w, pos, flags, &ext),
            _ => {
                check!(matches!(flags, 0 | 0x2000));
                let sat = flags != 0;
                match op {
                    "op_165" | "op_167" | "op_121" | "ld" | "sample" | "sample_l" | "sample_c"
                    | "sample_c_lz" | "sample_d" | "sample_b" => {
                        return self.load(op, w, pos, sat, &ext)
                    }
                    "op_194" | "op_210" | "op_215" | "op_216" | "op_217" => {
                        return self.double(op, w, pos, sat)
                    }
                    "op_130" | "op_131" | "op_134" | "op_135" | "op_136" | "op_137" | "op_138"
                    | "op_139" | "op_140" | "op_141" | "op_142" => {
                        return self.bits(op, w, pos, sat)
                    }
                    _ => return self.arithmetic(op, w, pos, sat),
                }
            }
        }
        Some(())
    }

    fn arithmetic(&mut self, op: &str, w: &[u32], pos: usize, sat: bool) -> Option<()> {
        let n = self.offset;
        let count = match op {
            "movc" | "udiv" | "imul" | "umul" | "imad" | "umad" | "mad" => 4,
            "sincos" | "eq" | "ne" | "lt" | "ge" | "ieq" | "ine" | "ilt" | "ige" | "ult"
            | "uge" | "imax" | "imin" | "umax" | "umin" | "and" | "or" | "xor" | "iadd"
            | "ishl" | "ishr" | "ushr" | "dp2" | "dp3" | "dp4" | "add" | "mul" | "div" | "min"
            | "max" => 3,
            _ => 2,
        };
        let a = operands(w, pos, count)?;
        let d = &a[0];
        let x = &a[1];
        let uint = |o: &Operand| self.src(o, "uint");
        let float = |o: &Operand| self.src(o, "float");
        let bits = |o: &Operand| {
            if o.modifier == 1 {
                Some(format!("(0u - {})", self.unmodified(o, "uint")?))
            } else {
                uint(o)
            }
        };
        let (expr, ty) = match op {
            "sincos" => {
                let e = float(&a[2])?;
                self.emit(format!("float4 facs_sin{n} = sin({e});"))?;
                self.emit(format!("float4 facs_cos{n} = cos({e});"))?;
                self.store(d, format!("facs_sin{n}"), "float", sat)?;
                return self.store(x, format!("facs_cos{n}"), "float", sat);
            }
            "mov" => {
                let ty = if d.depth() || x.modifier != 0 || sat {
                    "float"
                } else {
                    "uint"
                };
                (self.src(x, ty)?, ty)
            }
            "movc" => {
                let ty = if d.depth() || sat || a[2..].iter().any(|o| o.modifier != 0) {
                    "float"
                } else {
                    "uint"
                };
                let c = uint(x)?;
                let l = self.src(&a[2], ty)?;
                let r = self.src(&a[3], ty)?;
                let values = vector(|k| format!("(({c}).{k} != 0u ? ({l}).{k} : ({r}).{k})"));
                (format!("{ty}4({values})"), ty)
            }
            "eq" | "ne" | "lt" | "ge" | "ieq" | "ine" | "ilt" | "ige" | "ult" | "uge" => {
                check!(!sat);
                let ty = if op.starts_with('i') {
                    "int"
                } else if op.starts_with('u') {
                    "uint"
                } else {
                    "float"
                };
                let sign = match &op[op.len() - 2..] {
                    "eq" => "==",
                    "ne" => "!=",
                    "lt" => "<",
                    _ => ">=",
                };
                let l = self.src(x, ty)?;
                let r = self.src(&a[2], ty)?;
                let values = vector(|k| format!("(({l}).{k} {sign} ({r}).{k} ? 0xffffffffu : 0u)"));
                (format!("uint4({values})"), "uint")
            }
            "udiv" => {
                check!(!sat);
                let l = uint(&a[2])?;
                let r = uint(&a[3])?;
                self.emit(format!("uint4 facs_divx{n} = {l};"))?;
                self.emit(format!("uint4 facs_divy{n} = {r};"))?;
                for (dest, sign) in [(d, "/"), (x, "%")] {
                    let values = vector(|k| {
                        format!("(facs_divy{n}.{k} == 0u ? 0xffffffffu : facs_divx{n}.{k} {sign} max(facs_divy{n}.{k},1u))")
                    });
                    self.store(dest, format!("uint4({values})"), "uint", false)?;
                }
                return Some(());
            }
            "imul" | "umul" => {
                check!(!sat && d.kind == 13);
                let e = format!("({} * {})", bits(&a[2])?, bits(&a[3])?);
                return self.store(x, e, "uint", false);
            }
            "ineg" => (format!("(0u - {})", bits(x)?), "uint"),
            "imad" | "umad" => (
                format!("({} * {} + {})", bits(x)?, bits(&a[2])?, bits(&a[3])?),
                "uint",
            ),
            "imax" | "imin" | "umax" | "umin" => {
                let ty = if op.starts_with('i') { "int" } else { "uint" };
                (
                    format!(
                        "{}({}, {})",
                        &op[1..],
                        self.src(x, ty)?,
                        self.src(&a[2], ty)?
                    ),
                    ty,
                )
            }
            "and" | "or" | "xor" | "iadd" | "ishl" | "ishr" | "ushr" => {
                let ty = if op == "ishr" { "int" } else { "uint" };
                let l = if op == "iadd" {
                    bits(x)?
                } else {
                    self.src(x, ty)?
                };
                let mut r = if op == "iadd" {
                    bits(&a[2])?
                } else {
                    uint(&a[2])?
                };
                let sign = match op {
                    "and" => "&",
                    "or" => "|",
                    "xor" => "^",
                    "iadd" => "+",
                    "ishl" => "<<",
                    _ => ">>",
                };
                if sign.len() == 2 {
                    r = format!("({r} & 31u)");
                }
                (format!("({l} {sign} {r})"), ty)
            }
            "not" => (format!("~({})", uint(x)?), "uint"),
            "ftoi" | "ftou" => {
                check!(!sat);
                let value = if x.modifier == 0 {
                    uint(x)?
                } else {
                    format!("asuint({})", float(x)?)
                };
                self.conversions.insert(op.into());
                self.emit(format!("uint4 facs_convert{n} = {value};"))?;
                let values = vector(|c| format!("facs_{op}(facs_convert{n}.{c})"));
                (format!("uint4({values})"), "uint")
            }
            "itof" | "utof" => (
                format!(
                    "(float4)({})",
                    self.src(x, if op == "itof" { "int" } else { "uint" })?
                ),
                "float",
            ),
            "dp2" | "dp3" | "dp4" => {
                let k = &LANES[..(op.as_bytes()[2] - b'0') as usize];
                (
                    format!("(dot(({}).{k}, ({}).{k})).xxxx", float(x)?, float(&a[2])?),
                    "float",
                )
            }
            "div" | "add" | "mul" => {
                let sign = match op {
                    "add" => "+",
                    "mul" => "*",
                    _ => "/",
                };
                if op == "div" {
                    if d.kind == 13 {
                        return Some(());
                    }
                    let m = if d.depth() { "x".into() } else { d.mask()? };
                    if m != "xyzw" {
                        let e = format!("(({}).{m} / ({}).{m})", float(x)?, float(&a[2])?);
                        return self.write(d, e, "float", sat, true);
                    }
                }
                (format!("({} {sign} {})", float(x)?, float(&a[2])?), "float")
            }
            _ => {
                let fun = match op {
                    "min" | "max" | "mad" | "sqrt" => op,
                    "rsq" => "rsqrt",
                    "exp" => "exp2",
                    "log" => "log2",
                    "frc" => "frac",
                    "round_ne" => "round",
                    "round_ni" => "floor",
                    "round_pi" => "ceil",
                    "round_z" => "trunc",
                    "deriv_rtx" => "ddx",
                    "deriv_rty" => "ddy",
                    "op_122" => "ddx_coarse",
                    "op_123" => "ddx_fine",
                    "op_124" => "ddy_coarse",
                    "op_125" => "ddy_fine",
                    "op_129" => "rcp",
                    _ => return None,
                };
                let args = a[1..].iter().map(float).collect::<Option<Vec<_>>>()?;
                (format!("{fun}({})", args.join(", ")), "float")
            }
        };
        check!(!sat || ty == "float");
        self.store(d, expr, ty, sat)
    }

    fn bits(&mut self, op: &str, w: &[u32], pos: usize, sat: bool) -> Option<()> {
        check!(!sat && (self.sm5 || matches!(op, "op_138" | "op_139" | "op_140")));
        let n = self.offset;
        let count = match op {
            "op_142" | "op_140" => 5,
            "op_138" | "op_139" => 4,
            _ => 2,
        };
        let a = operands(w, pos, count)?;
        let d = &a[0];
        let x = &a[1];
        let expr = match op {
            "op_130" => format!("f32tof16({})", self.src(x, "float")?),
            "op_131" => {
                check!(x.modifier == 0);
                return self.store(
                    d,
                    format!("f16tof32({})", self.src(x, "uint")?),
                    "float",
                    false,
                );
            }
            "op_134" | "op_141" => {
                let fun = if op == "op_134" {
                    "countbits"
                } else {
                    "reversebits"
                };
                format!("{fun}({})", self.src(x, "uint")?)
            }
            "op_135" | "op_136" | "op_137" => {
                check!(x.modifier == 0);
                let fun = if op == "op_136" {
                    "firstbitlow"
                } else {
                    "firstbithigh"
                };
                let ty = if op == "op_137" { "int" } else { "uint" };
                self.emit(format!(
                    "int4 facs_bitIndex{n} = {fun}({});",
                    self.src(x, ty)?
                ))?;
                let values = vector(|c| {
                    let name = format!("facs_bitIndex{n}.{c}");
                    let i = if op == "op_136" {
                        name.clone()
                    } else {
                        format!("(31 - {name})")
                    };
                    format!("({name} < 0 ? 0xffffffffu : (uint){i})")
                });
                format!("uint4({values})")
            }
            "op_142" => {
                // Both addresses and all sources precede the first write.
                for (label, o) in ["Cond", "X", "Y"].iter().zip(&a[2..]) {
                    check!(o.modifier == 0);
                    self.emit(format!(
                        "uint4 facs_swap{label}{n} = {};",
                        self.src(o, "uint")?
                    ))?;
                }
                let mut writes = Vec::new();
                for (j, dst) in a[..2].iter().enumerate() {
                    if dst.kind == 13 {
                        continue;
                    }
                    check!(matches!(dst.kind, 0 | 2 | 3) && dst.modifier == 0);
                    let mut target = self.reg(dst)?;
                    if dst.kind == 3 && dst.idx[1].relative.is_some() {
                        let (base, addr) = target.split_once('[')?;
                        self.emit(format!(
                            "uint facs_swapAddress{n}_{j} = {};",
                            addr.strip_suffix(']')?
                        ))?;
                        target = format!("{base}[facs_swapAddress{n}_{j}]");
                    }
                    let (t, f) = if j == 0 { ("Y", "X") } else { ("X", "Y") };
                    let m = dst.mask()?;
                    let values = vector(|c| {
                        format!("(facs_swapCond{n}.{c} != 0u ? facs_swap{t}{n}.{c} : facs_swap{f}{n}.{c})")
                    });
                    writes.push(format!("{target}.{m} = (uint4({values})).{m};"));
                }
                for line in writes {
                    self.emit(line)?;
                }
                return Some(());
            }
            "op_138" | "op_139" | "op_140" => {
                let width = self.src(x, "uint")?;
                let offset = self.src(&a[2], "uint")?;
                let value = self.src(&a[3], "uint")?;
                if op == "op_140" {
                    let base = self.src(&a[4], "uint")?;
                    self.emit(format!("uint4 facs_bfiOffset{n} = {offset} & 31u;"))?;
                    self.emit(format!("uint4 facs_bfiMask{n} = ((1u << ({width} & 31u)) - 1u) << facs_bfiOffset{n};"))?;
                    format!("((({value} << facs_bfiOffset{n}) & facs_bfiMask{n}) | ({base} & ~facs_bfiMask{n}))")
                } else {
                    self.emit(format!("uint4 facs_bfeWidth{n} = {width} & 31u;"))?;
                    self.emit(format!("uint4 facs_bfeOffset{n} = {offset} & 31u;"))?;
                    if op == "op_138" {
                        format!(
                            "(({value} >> facs_bfeOffset{n}) & ((1u << facs_bfeWidth{n}) - 1u))"
                        )
                    } else {
                        self.emit(format!("uint4 facs_bfeCount{n} = min(facs_bfeWidth{n}, 32u - facs_bfeOffset{n});"))?;
                        self.emit(format!(
                            "uint4 facs_bfeShift{n} = (32u - facs_bfeCount{n}) & 31u;"
                        ))?;
                        self.emit(format!(
                            "uint4 facs_bfeBits{n} = {value} >> facs_bfeOffset{n};"
                        ))?;
                        let values = vector(|c| {
                            format!("(facs_bfeCount{n}.{c} == 0u ? 0u : asuint(asint(facs_bfeBits{n}.{c} << facs_bfeShift{n}.{c}) >> facs_bfeShift{n}.{c}))")
                        });
                        format!("uint4({values})")
                    }
                }
            }
            _ => return None,
        };
        self.store(d, expr, "uint", false)
    }
    fn pair(&self, o: &Operand, j: usize) -> Option<String> {
        check!(o.count == 2);
        let bits = if o.kind == 5 {
            check!(o.mode == 0 && o.sel == 0 && o.imm.len() == 4);
            format!("{}, {}", hex(o.imm[j * 2]), hex(o.imm[j * 2 + 1]))
        } else {
            check!(matches!(
                o.sw()?.as_str(),
                "xyzw" | "xyxy" | "zwxy" | "zwzw"
            ));
            let e = self.unmodified(o, "uint")?;
            format!(
                "({e}).{}, ({e}).{}",
                &LANES[j * 2..j * 2 + 1],
                &LANES[j * 2 + 1..j * 2 + 2]
            )
        };
        Some(modified(format!("asdouble({bits})"), o.modifier))
    }
    fn double(&mut self, op: &str, w: &[u32], pos: usize, sat: bool) -> Option<()> {
        check!(self.fp64 && !sat);
        let a = operands(
            w,
            pos,
            if matches!(op, "op_194" | "op_210") {
                3
            } else {
                2
            },
        )?;
        let d = &a[0];
        let x = &a[1];
        let n = self.offset;
        check!(d.kind == 0 && d.modifier == 0);
        let m = d.mask()?;
        let target = self.reg(d)?;
        if op == "op_215" {
            check!(m.len() <= 2);
            for j in 0..m.len() {
                let name = format!("facs_dtoi{n}_{j}");
                let v = format!("facs_i64result{n}_{j}");
                self.emit(format!("precise double {name} = {};", self.pair(x, j)?))?;
                self.emit(format!("uint {v};"))?;
                self.emit(format!("if ({name} != {name}) {v} = 0u;"))?;
                self.emit(format!(
                    "else if ({name} >= (double)2147483647) {v} = 0x7fffffffu;"
                ))?;
                self.emit(format!(
                    "else if ({name} <= (double)(-2147483647 - 1)) {v} = 0x80000000u;"
                ))?;
                self.emit(format!("else {v} = asuint((int){name});"))?;
            }
            for (j, c) in m.chars().enumerate() {
                self.emit(format!("{target}.{c} = facs_i64result{n}_{j};"))?;
            }
            return Some(());
        }
        check!(matches!(m.as_str(), "xy" | "zw" | "xyzw"));
        let mut writes = Vec::new();
        for j in 0..2 {
            let part = &LANES[2 * j..2 * j + 2];
            if !m.contains(part) {
                continue;
            }
            let expr = if matches!(op, "op_216" | "op_217") {
                check!(x.modifier == 0);
                let ty = if op == "op_216" { "int" } else { "uint" };
                format!("(double)({}).{}", self.src(x, ty)?, &LANES[j..j + 1])
            } else {
                let sign = if op == "op_194" { "*" } else { "/" };
                format!("({} {sign} {})", self.pair(x, j)?, self.pair(&a[2], j)?)
            };
            let name = format!("facs_double{n}_{j}");
            self.emit(format!("precise double {name} = {expr};"))?;
            self.emit(format!("uint {name}Lo, {name}Hi;"))?;
            self.emit(format!("asuint({name}, {name}Lo, {name}Hi);"))?;
            writes.push(format!("{target}.{part} = uint2({name}Lo, {name}Hi);"));
        }
        for line in writes {
            self.emit(line)?;
        }
        Some(())
    }

    fn resource(&self, i: u32, ext: &Extension) -> Option<()> {
        let (dim, stride, ret) = if let Some(t) = self.textures.get(&i) {
            (t.code, 0, t.rt)
        } else if self.raw.contains(&i) {
            (11, 0, 0x6666)
        } else {
            (12, *self.structured.get(&i)?, 0x6666)
        };
        check!(ext.resource.is_none_or(|r| r == (dim, stride)) && ext.ret.is_none_or(|r| r == ret));
        Some(())
    }
    fn info(&mut self, op: &str, w: &[u32], pos: usize, flags: u32, ext: &Extension) -> Option<()> {
        if op == "op_111" {
            check!(self.pixel && matches!(flags, 0 | 0x800));
            let a = operands(w, pos, 2)?;
            let r = &a[1];
            check!(r.kind == 14 && r.idx.is_empty() && r.modifier == 0);
            let ty = if flags == 0x800 { "uint" } else { "float" };
            return self.store(
                &a[0],
                format!(
                    "({ty}4(({ty})GetRenderTargetSampleCount(), 0, 0, 0)).{}",
                    r.sw()?
                ),
                ty,
                false,
            );
        }
        check!(matches!(flags, 0 | 0x800 | 0x1000));
        let a = operands(w, pos, 3)?;
        let r = &a[2];
        check!(r.kind == 7 && r.modifier == 0 && a[1].scalar());
        let i = r.single()?;
        self.resource(i, ext)?;
        let t = *self.textures.get(&i)?;
        check!(t.kind != "Buffer");
        let dim = if t.kind == "TextureCube" { 2 } else { t.dim };
        let n = self.offset;
        let mip = format!("facs_mip{n}");
        let levels = format!("facs_resinfo{n}Levels");
        self.emit(format!("uint {mip} = ({}).x;", self.src(&a[1], "uint")?))?;
        let mut names = LANES[..dim]
            .chars()
            .map(|c| format!("facs_resinfo{n}{c}"))
            .collect::<Vec<_>>();
        names.push(levels.clone());
        self.emit(format!("uint {} = 0u;", names.join(" = 0u, ")))?;
        let args = names.join(", ");
        self.emit(format!("facs_t{i}.GetDimensions(0u, {args});"))?;
        self.emit(format!("if ({mip} < {levels}) {{"))?;
        self.emit(format!("    facs_t{i}.GetDimensions({mip}, {args});"))?;
        self.emit("} else {")?;
        names.pop();
        for name in &names {
            self.emit(format!("    {name} = 0u;"))?;
        }
        self.emit("}")?;
        let ty = if flags == 0x1000 {
            names.resize(3, "0u".into());
            names.push(levels);
            "uint"
        } else {
            for (j, name) in names.iter_mut().enumerate() {
                *name = if flags == 0x800 && !(t.kind.ends_with("Array") && j == dim - 1) {
                    format!("rcp((float){name})")
                } else {
                    format!("(float){name}")
                };
            }
            names.resize(3, "0.0".into());
            names.push(format!("(float){levels}"));
            "float"
        };
        self.store(
            &a[0],
            format!("({ty}4({})).{}", names.join(", "), r.sw()?),
            ty,
            false,
        )
    }
    fn load(&mut self, op: &str, w: &[u32], pos: usize, sat: bool, ext: &Extension) -> Option<()> {
        let n = self.offset;
        let count = match op {
            "op_121" => 2,
            "op_165" | "ld" => 3,
            "op_167" | "sample" => 4,
            "sample_d" => 6,
            _ => 5,
        };
        let a = operands(w, pos, count)?;
        let dst = &a[0];
        let coord = &a[1];
        if matches!(op, "op_121" | "op_165" | "op_167") {
            check!(!sat && self.sm5);
            let res = a.last()?;
            check!(res.kind == 7 && res.modifier == 0);
            let i = res.single()?;
            if op == "op_121" {
                check!(
                    self.raw.contains(&i)
                        || self.structured.contains_key(&i)
                        || self.textures.get(&i).is_some_and(|t| t.kind == "Buffer")
                );
                let v = format!("facs_bufinfo{n}");
                self.emit(format!("uint {v} = 0u;"))?;
                if self.structured.contains_key(&i) {
                    self.emit(format!("uint {v}Stride = 0u;"))?;
                    self.emit(format!("facs_t{i}.GetDimensions({v}, {v}Stride);"))?;
                } else {
                    self.emit(format!("facs_t{i}.GetDimensions({v});"))?;
                }
                return self.store(dst, format!("uint4({v}, {v}, {v}, {v})"), "uint", false);
            }
            check!(if op == "op_165" {
                self.raw.contains(&i)
            } else {
                self.structured.contains_key(&i)
            });
            self.resource(i, ext)?;
            if dst.kind == 13 {
                return Some(());
            }
            check!(matches!(dst.kind, 0 | 2 | 3) && coord.scalar());
            let m = dst.mask()?;
            let sw = res.sw()?;
            let addr = format!("facs_loadAddress{n}");
            self.emit(format!("uint {addr} = ({}).x;", self.src(coord, "uint")?))?;
            let mut values = Vec::new();
            for (c, b) in LANES.chars().zip(sw.bytes()) {
                if !m.contains(c) {
                    values.push("0u".into());
                    continue;
                }
                let lane = lane(b);
                if op == "op_167" {
                    let off = &a[2];
                    check!(
                        off.kind == 4 && off.count == 1 && off.modifier == 0 && off.imm[0] % 4 == 0
                    );
                    let j = off.imm[0] / 4 + lane;
                    check!(j < self.structured[&i] / 4);
                    values.push(format!("facs_t{i}[{addr}].w{j}"));
                } else {
                    check!(coord.kind != 4 || coord.imm[0] % 4 == 0);
                    values.push(format!("facs_t{i}.Load({addr} + {}u)", 4 * lane));
                }
            }
            return self.store(dst, format!("uint4({})", values.join(", ")), "uint", false);
        }
        let tex = &a[2];
        check!(tex.kind == 7);
        let i = tex.single()?;
        let t = *self.textures.get(&i)?;
        self.resource(i, ext)?;
        let channels = &LANES[..t.dim];
        let spatial = t.spatial();
        let mut args = Vec::new();
        let (fun, sw) = if op == "ld" {
            check!(t.kind != "TextureCube");
            let mask = if t.kind == "Buffer" {
                String::from("x")
            } else {
                format!("{channels}w")
            };
            args.push(format!("({}).{mask}", self.src(coord, "int")?));
            ("Load", tex.sw()?)
        } else {
            let samp = &a[3];
            let si = samp.single()?;
            let comparison = matches!(op, "sample_c" | "sample_c_lz");
            check!(
                samp.kind == 6
                    && t.kind != "Buffer"
                    && t.ty == "float"
                    && *self.samplers.get(&si)? == u32::from(comparison)
            );
            check!(!comparison || t.kind != "Texture3D" && (op != "sample_c" || self.pixel));
            args.push(format!("facs_s{si}"));
            args.push(format!("({}).{channels}", self.src(coord, "float")?));
            for extra in &a[4..] {
                let mask = if op == "sample_d" {
                    &LANES[..spatial]
                } else {
                    "x"
                };
                args.push(format!("({}).{mask}", self.src(extra, "float")?));
            }
            let fun = match op {
                "sample" => "Sample",
                "sample_l" => "SampleLevel",
                "sample_c" => "SampleCmp",
                "sample_c_lz" => "SampleCmpLevelZero",
                "sample_d" => "SampleGrad",
                "sample_b" => "SampleBias",
                _ => return None,
            };
            (fun, if comparison { "xxxx".into() } else { tex.sw()? })
        };
        if let Some(offset) = ext.offset {
            check!(
                !matches!(t.kind, "TextureCube" | "Buffer")
                    && offset[spatial..].iter().all(|&x| x == 0)
            );
            let s = offset[..spatial]
                .iter()
                .map(i32::to_string)
                .collect::<Vec<_>>()
                .join(", ");
            args.push(if spatial == 1 {
                s
            } else {
                format!("int{spatial}({s})")
            });
        }
        self.store(
            dst,
            format!("(facs_t{i}.{fun}({})).{sw}", args.join(", ")),
            t.ty,
            sat,
        )
    }

    fn finish(mut self) -> Option<Vec<u8>> {
        check!(self.returned && self.stack.is_empty());
        let mut lines = vec![
            "// Typed DXBC register lift v0.2; standalone stage, UNVALIDATED.".into(),
            "// Original resource names and binding metadata are separate.".into(),
        ];
        for op in &self.conversions {
            lines.push(format!("uint facs_{op}(uint b) {{"));
            lines.extend(
                [
                    "    uint e = (b >> 23u) & 255u;",
                    "    uint f = b & 0x007fffffu;",
                    "    bool neg = (b & 0x80000000u) != 0u;",
                    "    if (e == 255u && f != 0u) return 0u;",
                    "    if (e < 127u) return 0u;",
                ]
                .map(String::from),
            );
            if op == "ftou" {
                lines.push("    if (neg) return 0u;".into());
                lines.push("    if (e >= 159u) return 0xffffffffu;".into());
            } else {
                lines.push("    if (e >= 158u) return neg ? 0x80000000u : 0x7fffffffu;".into());
            }
            lines.push("    uint m = f | 0x00800000u;".into());
            lines.push(
                "    uint mag = e >= 150u ? (m << ((e - 150u) & 31u)) : (m >> ((150u - e) & 31u));"
                    .into(),
            );
            lines.push(
                if op == "ftou" {
                    "    return mag;"
                } else {
                    "    return neg ? 0u - mag : mag;"
                }
                .into(),
            );
            lines.push("}".into());
        }
        if !self.icb.is_empty() {
            let rows = self
                .icb
                .as_chunks::<4>()
                .0
                .iter()
                .map(|row| format!("uint4({})", row.map(hex).join(", ")))
                .collect::<Vec<_>>();
            lines.push(format!(
                "static const uint4 facs_icb[{}] = {{ {} }};",
                rows.len(),
                rows.join(", ")
            ));
        }
        for (i, n) in &self.buffers {
            lines.push(format!(
                "cbuffer facs_cb{i} : register(b{i}) {{ uint4 facs_b{i}[{n}]; }};"
            ));
        }
        for (i, t) in &self.textures {
            lines.push(format!("{}<{}4> facs_t{i} : register(t{i});", t.kind, t.ty));
        }
        for i in &self.raw {
            lines.push(format!("ByteAddressBuffer facs_t{i} : register(t{i});"));
        }
        let mut seen = Set::new();
        for (i, &stride) in &self.structured {
            if seen.insert(stride) {
                let fields = (0..stride / 4)
                    .map(|j| format!("uint w{j};"))
                    .collect::<Vec<_>>()
                    .join(" ");
                lines.push(format!("struct facs_struct{stride} {{ {fields} }};"));
            }
            lines.push(format!(
                "StructuredBuffer<facs_struct{stride}> facs_t{i} : register(t{i});"
            ));
        }
        for (i, &mode) in &self.samplers {
            let ty = if mode == 0 {
                "SamplerState"
            } else {
                "SamplerComparisonState"
            };
            lines.push(format!("{ty} facs_s{i} : register(s{i});"));
        }
        let modifiers = [
            "",
            "nointerpolation ",
            "",
            "centroid ",
            "noperspective ",
            "noperspective centroid ",
            "sample ",
            "noperspective sample ",
        ];
        for (name, sigs) in [("Input", &self.inputs), ("Output", &self.outputs)] {
            if sigs.is_empty() {
                continue;
            }
            lines.push(format!("struct {name} {{"));
            for s in sigs {
                let prefix = if name == "Input" {
                    modifiers[self.interp.get(&s.reg).copied().unwrap_or(0) as usize]
                } else {
                    ""
                };
                lines.push(format!(
                    "    {prefix}{}{} {} : {};",
                    s.ty,
                    suffix(lanes(s.mask).len()),
                    s.field,
                    s.semantic
                ));
            }
            lines.push("};".into());
        }
        if self.geometry {
            let (ty, n) = self.primitive?;
            let max = self.max_vertices?;
            let topology = if self.no_emit {
                "TriangleStream"
            } else {
                self.topology?
            };
            let instance = self.instance_used.get() || self.instance_sig;
            check!(self.id_decl == self.primitive_id && (!self.sm5 || self.stream || self.no_emit));
            check!(
                max * self.instances.unwrap_or(1) <= 1024
                    && (!(instance || self.instance_decl) || self.instances.is_some())
            );
            let mut args = if self.inputs.is_empty() {
                check!(self.system_only && self.primitive_id && self.vertices.is_empty());
                format!("{ty} float4 facs_unused_input[{n}] : SV_Position, ")
            } else {
                check!(self.vertices.len() == 1 && self.vertices.contains(&n));
                format!("{ty} Input input[{n}], ")
            };
            if self.no_emit {
                lines.push("struct Output { float4 unused : SV_Position; };".into());
            }
            if self.primitive_id {
                args.push_str("uint facs_primitive_id : SV_PrimitiveID, ");
            }
            if instance {
                args.push_str("uint facs_gs_instance_id : SV_GSInstanceID, ");
            }
            if let Some(count) = self.instances {
                if count > 1 || instance {
                    lines.push(format!("[instance({count})]"));
                }
            }
            lines.push(format!("[maxvertexcount({max})]"));
            lines.push(format!(
                "void main({args}inout {topology}<Output> facs_stream) {{"
            ));
            if !self.explicit {
                lines.push("    Output output;".into());
            }
            for i in &self.inregs {
                lines.push(format!("    uint4 v{i}[{n}];"));
                for k in 0..n {
                    lines.push(format!("    v{i}[{k}] = 0;"));
                }
            }
        } else {
            let arg = if self.inputs.is_empty() {
                ""
            } else {
                "Input input"
            };
            lines.push(format!("Output main({arg}) {{"));
            lines.push("    Output output;".into());
            for i in &self.inregs {
                lines.push(format!("    uint4 v{i} = 0;"));
            }
        }
        for i in &self.outregs {
            lines.push(format!("    uint4 o{i} = 0;"));
        }
        for i in 0..self.temps {
            lines.push(format!("    uint4 r{i} = 0;"));
        }
        for (i, &n) in &self.indexable {
            if self.explicit {
                let values = vec!["uint4(0u, 0u, 0u, 0u)"; n as usize].join(", ");
                lines.push(format!("    uint4 x{i}[{n}] = {{{values}}};"));
            } else {
                lines.push(format!("    uint4 x{i}[{n}];"));
                lines.push(format!("    [unroll] for (uint facs_init{i}=0; facs_init{i}<{n}u; ++facs_init{i}) x{i}[facs_init{i}]=0;"));
            }
        }
        for s in &self.inputs {
            for j in 0..self.primitive.map_or(1, |(_, n)| n) {
                let idx = if self.geometry {
                    format!("[{j}]")
                } else {
                    String::new()
                };
                let mut value = format!("input{idx}.{}", s.field);
                if s.ty != "uint" {
                    value = format!("asuint({value})");
                }
                lines.push(format!("    v{}{idx}.{} = {value};", s.reg, lanes(s.mask)));
            }
        }
        for &(lo, n, m) in self.used.borrow().iter() {
            check!(
                self.ranges
                    .iter()
                    .filter(|&&(a, count, mask)| a < lo + n && lo < a + count && mask & m != 0)
                    .count()
                    == 1
            );
            lines.push(format!("    uint4 facs_input_range_{lo}_{m}[{n}];"));
            for j in 0..n {
                lines.push(format!("    facs_input_range_{lo}_{m}[{j}] = v{};", lo + j));
            }
        }
        if self.depth != 0 {
            lines.push("    uint4 facs_depth = 0;".into());
        }
        if self.coverage {
            lines.push("    uint4 facs_coverage = 0;".into());
        }
        if !self.body.is_empty() {
            lines.push(String::new());
            lines.push(format!(
                "    // {} instructions. uint4 registers preserve the original bits.",
                self.profile
            ));
        }
        lines.append(&mut self.body);
        if !self.outputs.is_empty() && !self.geometry {
            lines.push(String::new());
            lines.push("    // Write stage outputs.".into());
        }
        for line in self.returns() {
            lines.push(format!("    {line}"));
        }
        lines.push("}".into());
        lines.push(String::new());
        check!(lines.iter().map(|s| s.len() + 1).sum::<usize>() <= LIMIT);
        Some(lines.join("\n").into_bytes())
    }
}

fn lane(c: u8) -> u32 {
    match c {
        b'x' => 0,
        b'y' => 1,
        b'z' => 2,
        _ => 3,
    }
}
fn suffix(n: usize) -> String {
    if n <= 1 {
        String::new()
    } else {
        n.to_string()
    }
}

#[derive(Default)]
struct Extension {
    offset: Option<[i32; 3]>,
    resource: Option<(u32, u32)>,
    ret: Option<u32>,
}
impl Extension {
    fn parse(op: &str, w: &[u32]) -> Option<(usize, Self)> {
        let mut ext = Self::default();
        let mut pos = 1;
        while w[pos - 1] >> 31 != 0 {
            check!(matches!(
                op,
                "sample"
                    | "sample_l"
                    | "sample_c"
                    | "sample_c_lz"
                    | "sample_d"
                    | "sample_b"
                    | "ld"
                    | "resinfo"
                    | "op_165"
                    | "op_167"
            ));
            let e = *w.get(pos)?;
            pos += 1;
            match e & 63 {
                1 => {
                    check!(
                        !matches!(op, "resinfo" | "op_165" | "op_167")
                            && ext.offset.is_none()
                            && e & 0x7fe001c0 == 0
                    );
                    ext.offset =
                        Some([9, 13, 17].map(|shift| (((e >> shift) & 15u32) as i32) << 28 >> 28));
                }
                2 => {
                    check!(ext.resource.is_none() && e & 0x7f800000 == 0);
                    ext.resource = Some(((e >> 6) & 31, (e >> 11) & 0xfff));
                }
                3 => {
                    check!(ext.ret.is_none() && e & 0x7fc00000 == 0);
                    ext.ret = Some((e >> 6) & 0xffff);
                }
                _ => return None,
            }
        }
        Some((pos, ext))
    }
}

// Input retains the existing IR's eight-digit hex tokens. Decode in Rust so
// Python never creates a second list of integer objects for the whole shader.
fn translate(bytes: &[u8]) -> Option<Vec<u8>> {
    let mut packet = Input(bytes);
    let mut state = State::parse(&mut packet)?;
    let count = number(&mut packet)?;
    check!(count <= 100_000);
    let mut words = Vec::new();
    let mut remaining = 1_000_000;
    for _ in 0..count {
        state.offset = number(&mut packet)?;
        let name = text(&mut packet)?;
        let n = packet.u32().ok()?;
        check!(n > 0 && n <= remaining);
        remaining -= n;
        words.clear();
        for chunk in packet.take(n * 8).ok()?.as_chunks::<8>().0 {
            words.push(u32::from_str_radix(std::str::from_utf8(chunk).ok()?, 16).ok()?);
        }
        state.instruction(name, &words)?;
    }
    check!(packet.0.is_empty());
    state.finish()
}

pub fn lift(bytes: &[u8]) -> ResultBytes {
    translate(bytes).ok_or(())
}

/// Default analysis needs HLSL and a histogram, not a Python dictionary
/// per instruction. Preserve opcode order by recording each first sighting.
pub fn binary_stage(bytes: &[u8]) -> ResultBytes {
    let mut input = Input(bytes);
    let state = State::parse(&mut input).ok_or(())?;
    let names = opcode_names(&mut input)?;
    emit_stage(state, names, input.0)
}

pub(crate) fn binary_parts(header: &[u8], table: &[u8], code: &[u8]) -> ResultBytes {
    let mut h = Input(header);
    let mut t = Input(table);
    let state = State::parse(&mut h).ok_or(())?;
    let names = opcode_names(&mut t)?;
    if !h.0.is_empty() || !t.0.is_empty() {
        return Err(());
    }
    emit_stage(state, names, code)
}

fn opcode_names<'a>(input: &mut Input<'a>) -> Result<Vec<&'a str>, ()> {
    let n = input.u32()?;
    if n > 2048 {
        return Err(());
    }
    let mut names = Vec::with_capacity(n);
    for _ in 0..n {
        names.push(text(input).ok_or(())?);
    }
    Ok(names)
}

fn emit_stage(mut state: State<'_>, names: Vec<&str>, code: &[u8]) -> ResultBytes {
    let mut counts = [0u32; 2048];
    let mut order = Vec::new();
    let mut words = Vec::new();
    crate::dxbc::walk(code, |offset, opcode, raw| {
        state.offset = offset as u32;
        if counts[opcode] == 0 {
            order.push(opcode);
        }
        counts[opcode] += 1;
        words.clear();
        words.extend(
            raw.as_chunks::<4>()
                .0
                .iter()
                .map(|w| u32::from_le_bytes(*w)),
        );
        let fallback;
        let name = match names.get(opcode) {
            Some(name) => *name,
            None => {
                fallback = format!("op_{opcode}");
                &fallback
            }
        };
        state.instruction(name, &words).ok_or(())
    })?;
    let hlsl = state.finish().ok_or(())?;
    let mut out = Vec::with_capacity(4 + order.len() * 8 + hlsl.len());
    out.extend((order.len() as u32).to_le_bytes());
    for op in order {
        out.extend((op as u32).to_le_bytes());
        out.extend(counts[op].to_le_bytes());
    }
    out.extend(hlsl);
    Ok(out)
}
