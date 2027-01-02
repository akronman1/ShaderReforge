//! Rebind lifted HLSL using serialized Unity parameter layouts.
use crate::{
    assemble::{ident, strings},
    export::{need, reference, Shader},
    pipeline::*,
    project_export as emit,
};
use serde_json::{json, Value as V};
use std::collections::{BTreeMap as Map, BTreeSet as Set};
use std::sync::LazyLock;
static U: LazyLock<V> =
    LazyLock::new(|| serde_json::from_str(include_str!("unity_layouts.json")).unwrap());
fn num(x: &V) -> usize {
    x.as_u64().unwrap_or(usize::MAX as u64) as usize
}
fn name(x: &V) -> &str {
    text(&x["resolved_name"])
}
fn id(s: &str) -> R<&str> {
    need(ident(s), format!("invalid resource name: {s}"))?;
    Ok(s)
}
fn unity(n: &str) -> bool {
    ["Unity", "unity_", "glstate_", "UNITY_"]
        .iter()
        .any(|p| n.starts_with(p))
}
fn has(v: &V, k: &str) -> bool {
    list(v).iter().any(|x| x == k)
}
fn matched(v: &V) -> bool {
    matches!(
        text(&v["modern_qualification"]),
        "UNITY_2022_3_22F1_D3D11_DECLARATION_MATCH"
            | "UNITY_2022_3_D3D11_SCHEMA_MATCH_SOURCE_UNVALIDATED"
    )
}
fn typ(t: &str, d: usize) -> String {
    if d == 1 {
        t.into()
    } else {
        format!("{t}{d}")
    }
}
fn component(i: usize) -> char {
    ['x', 'y', 'z', 'w'][i]
}
fn put(b: &mut Vec<u8>, n: usize) {
    b.extend((n as u32).to_le_bytes())
}
fn string(b: &mut Vec<u8>, s: &str) {
    put(b, s.len());
    b.extend(s.as_bytes())
}
fn parts(b: &[u8], skip: usize) -> R<(&str, &str)> {
    let n =
        u32::from_le_bytes(b.get(..4).ok_or("short record")?.try_into().unwrap()) as usize + skip;

    Ok((
        std::str::from_utf8(b.get(4..n).ok_or("invalid record")?).map_err(err)?,
        std::str::from_utf8(b.get(n..).ok_or("invalid record")?).map_err(err)?,
    ))
}
fn check_field(m: &V, n: &str, off: usize, dim: usize, matrix: bool) -> bool {
    name(m) == n
        && m["m_Index"] == off
        && m["m_Type"] == 0
        && m[if matrix { "m_RowCount" } else { "m_Dim" }] == dim
        && m["m_ArraySize"] == 0
}
fn custom_fields(rows: &[V], stride: usize) -> R<V> {
    need(
        (16..=32768).contains(&stride) && stride % 16 == 0 && !rows.is_empty(),
        "unsupported custom instancing stride",
    )?;
    let mut end = 0;
    let mut fields = vec![];
    let mut names = Set::new();
    let mut rows: Vec<_> = rows.iter().collect();
    rows.sort_by_key(|m| num(&m["m_Index"]));
    for p in rows {
        let n = id(name(p))?;
        let d = num(&p["m_Dim"]);
        let t = num(&p["m_Type"]);
        need(
            names.insert(n)
                && U["BUILTIN"].get(n).is_none()
                && !unity(n)
                && !n.starts_with("FACS")
                && !n.starts_with("facs_")
                && t < 2
                && (1..=4).contains(&d)
                && p["m_ArraySize"] == 0,
            "unsupported custom instancing member",
        )?;
        if end % 16 + 4 * d > 16 {
            end = (end + 15) / 16 * 16
        }
        need(p["m_Index"] == end, "custom instancing packing mismatch")?;
        fields.push(json!([end, n, typ(["float", "int"][t], d)]));
        end += d * 4;
    }
    need(
        (end + 15) / 16 * 16 == stride,
        "custom instancing stride mismatch",
    )?;
    Ok(json!([stride, fields]))
}
fn custom(cb: &V, suffix: &str) -> R<V> {
    id(suffix)?;
    need(
        !matches!(suffix, "PerDraw0" | "PerDraw1" | "PerDraw2" | "PerDraw3")
            && !unity(suffix)
            && !suffix.starts_with("facs_")
            && !suffix.starts_with("FACS"),
        "unsupported custom instancing buffer",
    )?;
    let st = &cb["m_StructParams"][0];
    let stride = num(&st["m_StructSize"]);
    need(
        list(&cb["m_StructParams"]).len() == 1
            && list(&cb["m_VectorParams"]).is_empty()
            && list(&cb["m_MatrixParams"]).is_empty(),
        "unsupported custom instancing structure",
    )?;
    need(
        name(st) == format!("{suffix}Array")
            && st["m_Index"] == 0
            && st["m_ArraySize"] == 2
            && stride <= 32768
            && cb["m_Size"] == 2 * stride
            && list(&st["m_MatrixMembers"]).is_empty(),
        "unsupported custom instancing array",
    )?;
    custom_fields(list(&st["m_VectorMembers"]), stride)
}
#[derive(Default)]
pub(crate) struct Layouts {
    matrix: Set<(String, usize)>,
    custom: Map<String, V>,
}
impl Layouts {
    pub fn new(vv: &V) -> Self {
        let mut out = Self::default();
        let mut ordinary = Map::new();
        let mut bad = Set::new();
        for v in list(vv).iter().filter(|v| matched(v)) {
            let inst = has(&v["keywords_from_pass"], "INSTANCING_ON");
            for cb in list(&v["bindings"]["m_ConstantBuffers"]) {
                let n = name(cb);
                let size = num(&cb["m_Size"]);
                if list(&cb["m_MatrixParams"])
                    .iter()
                    .any(|p| p["m_ArraySize"].as_u64().unwrap_or(0) > 0)
                {
                    out.matrix.insert((n.to_string(), size));
                }
                let (k, target, layout) = if let Some(s) = n
                    .strip_prefix("UnityInstancing_")
                    .filter(|s| !matches!(*s, "PerDraw0" | "PerDraw1" | "PerDraw2" | "PerDraw3"))
                {
                    if !inst {
                        bad.insert(s);
                        continue;
                    }
                    (s, &mut out.custom, custom(cb, s))
                } else if !inst
                    && list(&cb["m_StructParams"]).is_empty()
                    && list(&cb["m_MatrixParams"]).is_empty()
                    && !list(&cb["m_VectorParams"]).is_empty()
                {
                    (
                        n,
                        &mut ordinary,
                        custom_fields(list(&cb["m_VectorParams"]), size),
                    )
                } else {
                    continue;
                };
                match layout {
                    Ok(l) if target.get(k).is_none_or(|old| *old == l) => {
                        target.insert(k.to_owned(), l);
                    }
                    _ => {
                        bad.insert(k);
                    }
                }
            }
        }
        out.custom.retain(|k, l| {
            !bad.contains(k.as_str())
                && (ordinary.get(k) == Some(l)
                    || k == "Terrain"
                        && !ordinary.contains_key(k)
                        && *l == json!([16, [[0, "_TerrainPatchInstanceData", "float4"]]]))
        });
        out
    }
}
#[derive(Default)]
struct Buffer {
    slots: Map<usize, [String; 4]>,
    ranges: Vec<(usize, usize, String, usize)>,
    kind: usize,
    extra: Vec<u8>,
}
#[derive(Default)]
struct Branch {
    decls: Map<String, (String, String, usize)>,
    used: Set<String>,
    inline: Map<String, usize>,
    custom: Map<String, V>,
    procedural: bool,
    dither: bool,
}
impl Branch {
    fn declare(&mut self, n: &str, t: &str, cb: &str, off: usize, keys: &V) -> R<()> {
        id(n)?;
        if self.dither && matches!(n, "unity_DitherMask" | "samplerunity_DitherMask") {
            need(
                has(keys, "LOD_FADE_CROSSFADE")
                    && t == if n == "unity_DitherMask" {
                        "Texture2D<float4>"
                    } else {
                        "SamplerState"
                    },
                "unsupported dither resource layout",
            )?;
            self.used.insert(n.into());
            return Ok(());
        }
        if let Some(expected) = U["BUILTIN"].get(n) {
            need(expected == t, format!("built-in type mismatch {n}"))?;
            self.used.insert(n.into());
            return Ok(());
        }
        let particle = matches!(
            (n, t),
            (
                "unity_ParticleInstanceData",
                "StructuredBuffer<facs_struct56>"
            ) | ("unity_ParticleUVShiftData", "float4")
                | ("unity_ParticleUseMeshColors", "float")
        );
        need(
            !(n.starts_with("unity_") || n.starts_with("UNITY_") || n.starts_with("glstate_"))
                || self.procedural && particle,
            format!("unsupported Unity global {n}"),
        )?;
        let offset = if cb.is_empty() { 0 } else { off };
        if let Some((old, b, o)) = self.decls.get(n) {
            need(old == t, format!("conflicting declarations {n}"))?;
            need(
                b == cb && *o == offset,
                format!("conflicting buffer layout {n}"),
            )?
        }
        self.decls.insert(n.into(), (t.into(), cb.into(), offset));
        Ok(())
    }
    fn structure(
        &mut self,
        b: &mut Buffer,
        cb: &V,
        keys: &V,
        layouts: &Layouts,
        modern: bool,
        allow: bool,
    ) -> R<()> {
        let n = name(cb);
        let st = &cb["m_StructParams"][0];
        let size = num(&cb["m_Size"]);
        let ms = list(&st["m_MatrixMembers"]);
        let vs = list(&st["m_VectorMembers"]);
        need(
            list(&cb["m_VectorParams"]).is_empty()
                && list(&cb["m_MatrixParams"]).is_empty()
                && list(&cb["m_StructParams"]).len() == 1,
            "structured constant buffer",
        )?;
        let valid = |slot: usize, stride: usize| {
            size == 2 * stride
                && name(st) == format!("unity_Builtins{slot}Array")
                && st["m_Index"] == 0
                && st["m_ArraySize"] == 2
                && st["m_StructSize"] == stride
        };
        let matrix = |n: &str, off| ms.iter().any(|m| check_field(m, n, off, 4, true));
        let obj = "unity_ObjectToWorldArray";
        let inv = "unity_WorldToObjectArray";
        let (kind, used) = if n == "UnityInstancing_PerDraw2" {
            if has(keys, "LIGHTPROBE_SH") && !has(keys, "LIGHTMAP_ON") {
                need(
                    !has(keys, "DYNAMICLIGHTMAP_ON"),
                    "unsupported PerDraw2 SH keyword layout",
                )?;
                need(
                    valid(2, 112) && ms.is_empty() && vs.len() == 7,
                    "unsupported Unity PerDraw2 SH structure",
                )?;
                need(
                    ["Ar", "Ag", "Ab", "Br", "Bg", "Bb", "C"]
                        .iter()
                        .enumerate()
                        .all(|(i, f)| {
                            vs.iter().any(|p| {
                                check_field(p, &format!("unity_SH{f}Array"), 16 * i, 4, false)
                            })
                        }),
                    "unsupported Unity PerDraw2 SH members",
                )?;
                (4, "FACSInstancingPerDraw2SH")
            } else {
                need(
                    has(keys, "LIGHTMAP_ON") && !has(keys, "DYNAMICLIGHTMAP_ON"),
                    "unsupported PerDraw2 keyword layout",
                )?;
                need(
                    valid(2, 16)
                        && ms.is_empty()
                        && vs.len() == 1
                        && check_field(&vs[0], "unity_LightmapSTArray", 0, 4, false),
                    "unsupported Unity PerDraw2 structure",
                )?;
                (3, "FACSInstancingPerDraw2")
            }
        } else if allow
            && modern
            && (n == "UnityInstancing_PerDraw1"
                || n == "UnityInstancing_PerDraw0" && matches!(size, 160 | 288))
        {
            let inverse = n.ends_with('1');
            let dual = !inverse && size == 288;
            let stride = if inverse {
                64
            } else if dual {
                144
            } else {
                80
            };
            need(
                valid(inverse as usize, stride),
                "unsupported split instance stride",
            )?;
            need(
                ms.len() == 1 + dual as usize
                    && matrix(if inverse { inv } else { obj }, 0)
                    && (!dual || matrix(inv, 64)),
                "unsupported split matrix",
            )?;
            need(
                if inverse {
                    vs.is_empty()
                } else {
                    vs.len() == 1
                        && check_field(&vs[0], "unity_LODFadeArray", stride - 16, 2, false)
                },
                "unsupported split LOD fields",
            )?;
            need(
                inverse || has(keys, "LOD_FADE_PERCENTAGE") || has(keys, "LOD_FADE_CROSSFADE"),
                "missing LOD fade keyword",
            )?;
            put(&mut b.extra, stride / 16);
            (
                5,
                if inverse {
                    "FACSInstancingInverse"
                } else if dual {
                    "FACSInstancingDualLOD"
                } else {
                    "FACSInstancingLOD"
                },
            )
        } else if allow && n == "UnityInstancing_PerDraw0" && size == 128 {
            need(
                valid(0, 64) && vs.is_empty() && ms.len() == 1 && matrix(obj, 0),
                "unsupported uniform PerDraw0 structure",
            )?;
            (2, "FACSInstancingPerDraw0Uniform")
        } else if modern && allow && n != "UnityInstancing_PerDraw0" && !layouts.custom.is_empty() {
            let s = n
                .strip_prefix("UnityInstancing_")
                .ok_or("structured constant buffer")?;
            let l = custom(cb, s)?;
            need(
                layouts.custom.get(s) == Some(&l),
                "custom instancing layout lacks matching ordinary buffer",
            )?;
            self.custom.insert(s.to_owned(), l[1].clone());
            put(&mut b.extra, num(&l[0]) / 16);
            string(&mut b.extra, s);
            put(&mut b.extra, list(&l[1]).len());
            for f in list(&l[1]) {
                put(&mut b.extra, num(&f[0]));
                put(
                    &mut b.extra,
                    text(&f[2])
                        .chars()
                        .last()
                        .and_then(|c| c.to_digit(10))
                        .unwrap_or(1) as usize,
                );
                string(&mut b.extra, text(&f[1]))
            }
            (6, "FACSCustomInstancing")
        } else {
            need(
                n == "UnityInstancing_PerDraw0",
                "structured constant buffer",
            )?;
            need(
                valid(0, 128) && vs.is_empty() && ms.len() == 2,
                "unsupported Unity PerDraw0 layout",
            )?;
            need(
                matrix(obj, 0) && matrix(inv, 64),
                "unsupported Unity PerDraw0 members",
            )?;
            (1, "FACSInstancingPerDraw0")
        };
        b.kind = kind;
        self.used.insert(used.into());
        Ok(())
    }

    fn constants(
        &mut self,
        v: &V,
        layouts: &Layouts,
        allow: bool,
        prefix: &str,
        src: &str,
    ) -> R<(String, String)> {
        let bindings = &v["bindings"];
        let keys = &v["keywords_from_pass"];
        let modern = matched(v);
        let restricted = [
            "DOTS_INSTANCING_ON",
            "STEREO_INSTANCING_ON",
            "STEREO_MULTIVIEW_ON",
            "UNITY_SINGLE_PASS_STEREO",
        ]
        .iter()
        .any(|k| has(keys, k));
        let inst =
            !restricted && has(keys, "INSTANCING_ON") && !has(keys, "PROCEDURAL_INSTANCING_ON");
        self.procedural = allow
            && !restricted
            && !has(keys, "INSTANCING_ON")
            && has(keys, "PROCEDURAL_INSTANCING_ON");
        let mut buffers = Map::new();
        for cb in list(&bindings["m_ConstantBuffers"]) {
            let c = name(cb);
            let size = num(&cb["m_Size"]);
            let ms = list(&cb["m_MatrixParams"]);
            let vs = list(&cb["m_VectorParams"]);
            need(!buffers.contains_key(c), "duplicate constant buffer")?;
            let b = buffers.entry(c).or_insert_with(Buffer::default);
            if !list(&cb["m_StructParams"]).is_empty() {
                need(inst, "structured constant buffer")?;
                self.structure(b, cb, keys, layouts, modern, allow)?;
                continue;
            }
            if c == "UnityDrawCallInfo" && (inst || self.procedural) {
                need(
                    size == 16 && ms.is_empty() && (1..=2).contains(&vs.len()),
                    "unsupported UnityDrawCallInfo layout",
                )?;
                for p in vs {
                    let n = name(p);
                    let o = num(&p["m_Index"]);
                    need(
                        matches!(
                            (n, o),
                            ("unity_BaseInstanceID", 0) | ("unity_InstanceCount", 4)
                        ) && p["m_Type"] == 1
                            && p["m_ArraySize"] == 0
                            && p["m_Dim"] == 1,
                        "unsupported UnityDrawCallInfo member",
                    )?;
                    let lane = &mut b.slots.entry(0).or_default()[o / 4];
                    need(lane.is_empty(), "duplicate UnityDrawCallInfo member")?;
                    *lane = n.into();
                    self.used.insert(n.into());
                }
                continue;
            }
            if c == "UnityProbeVolume" {
                need(size == 112, "unsupported UnityProbeVolume size")?;
                need(
                    ms.iter()
                        .chain(vs)
                        .all(|p| U["PROBE_LAYOUT"][name(p)][0] == p["m_Index"]),
                    "unsupported UnityProbeVolume layout",
                )?;
            }
            let paired = modern && layouts.custom.contains_key(c);
            if paired {
                need(
                    ms.is_empty() && custom_fields(vs, size)? == layouts.custom[c],
                    "custom instancing ordinary layout mismatch",
                )?
            }
            let group = if c != "$Globals"
                && !unity(c)
                && (size >= 32768
                    || modern && layouts.matrix.contains(&(c.to_owned(), size))
                    || paired)
            {
                need(size <= 65536, "oversized source constant buffer")?;
                need(
                    ms.iter()
                        .chain(vs)
                        .all(|p| U["BUILTIN"].get(name(p)).is_none()),
                    "mixed built-in named buffer",
                )?;
                id(c)?
            } else {
                ""
            };
            for p in ms {
                let n = U["ALIASES"][name(p)].as_str().unwrap_or(name(p));
                let off = num(&p["m_Index"]);
                let count = num(&p["m_ArraySize"]);
                let valid =
                    p["m_Type"] == 0 && p["m_RowCount"] == 4 && off <= 65536 && off % 16 == 0;
                if count > 0 {
                    if n == "unity_WorldToShadow" {
                        need(
                            valid && c == "UnityShadows" && size == 416 && off == 128 && count == 4,
                            "unsupported UnityShadows matrix array layout",
                        )?
                    } else {
                        need(
                            modern
                                && (c == "$Globals" || group == c)
                                && U["BUILTIN"].get(n).is_none()
                                && !unity(n),
                            format!("unsupported matrix {n}"),
                        )?;
                        need(
                            valid && count <= 1024 && off + 64 * count <= size && size <= 65536,
                            "unqualified modern matrix array layout",
                        )?
                    }
                    self.declare(n, &format!("float4x4[{count}]"), group, off, keys)?;
                    b.ranges.push((off / 16, count * 4, n.into(), 0))
                } else {
                    need(valid, format!("unsupported matrix {n}"))?;
                    self.declare(n, "float4x4", group, off, keys)?;
                    need(
                        group.is_empty() || off + 64 <= size,
                        "matrix outside source constant buffer",
                    )?
                }
                for i in 0..4 * count.max(1) {
                    let arr = if count == 0 {
                        String::new()
                    } else {
                        format!("[{}]", i / 4)
                    };
                    let lanes = std::array::from_fn(|j| {
                        format!("transpose({n}{arr})[{}].{}", i % 4, component(j))
                    });
                    need(
                        b.slots.insert(off / 16 + i, lanes).is_none(),
                        if count > 0 {
                            "overlapping matrix array"
                        } else {
                            "overlapping matrix"
                        },
                    )?;
                }
            }
            for p in vs {
                let n = id(name(p))?;
                let off = num(&p["m_Index"]);
                let d = num(&p["m_Dim"]);
                let t = num(&p["m_Type"]);
                let count = num(&p["m_ArraySize"]);
                need(
                    t <= 2
                        && (1..=4).contains(&d)
                        && off <= 65536
                        && off % 4 == 0
                        && off % 16 + d * 4 <= 16
                        && count <= 4096,
                    format!("unsupported vector {n}"),
                )?;
                if t == 2 {
                    need(bool_layout(cb, p), "unsupported bool layout")?
                }
                let f4 = (t, d, count) == (0, 4, 0);
                if U["BILLBOARD_LAYOUT"].get(n).is_some() || U["BILLBOARD_FIELDS"].get(c).is_some()
                {
                    need(
                        modern
                            && t == 0
                            && U["BILLBOARD_LAYOUT"][n] == json!([c, size, off, d, count]),
                        "unsupported billboard layout",
                    )?
                }
                if has(&U["META_SCALARS"], n) {
                    need(
                        c == "$Globals" && (t, d, count) == (0, 1, 0),
                        "unsupported Unity meta scalar layout",
                    )?
                }
                if let Some(o) = U["POINT_SHADOW_OFFSETS"].get(n) {
                    need(
                        c == "UnityLighting" && size == 768 && *o == off && f4,
                        "unsupported point-shadow UnityLighting layout",
                    )?
                }
                match n {
                    "unity_VertexLightParams" => need(
                        modern
                            && c == "$Globals"
                            && matches!(size, 64 | 80)
                            && (off, t, d, count) == (32, 1, 4, 0),
                        "unsupported vertex light parameter layout",
                    )?,
                    "unity_Lightmap_HDR" => need(
                        c == "$Globals" && off == 0 && f4,
                        "unsupported lightmap HDR layout",
                    )?,
                    "unity_ShadowColor" => need(
                        c == "UnityPerFrame" && matches!((size, off), (96, 80) | (368, 352)) && f4,
                        "unsupported shadow color layout",
                    )?,
                    "unity_LODFade" => need(
                        c == "UnityPerDraw" && size == 176 && off == 128 && f4,
                        "unsupported Unity LOD fade layout",
                    )?,
                    "unity_StereoEyeIndex" => need(
                        c == "UnityPerFrame"
                            && size == 368
                            && (off, t, d, count) == (336, 1, 1, 0)
                            && !inst
                            && !restricted
                            && !has(keys, "PROCEDURAL_INSTANCING_ON"),
                        "unsupported stereo eye index layout",
                    )?,
                    "unity_ParticleUVShiftData" | "unity_ParticleUseMeshColors" => need(
                        self.procedural
                            && c == "$Globals"
                            && size == 96
                            && t == 0
                            && count == 0
                            && (off, d)
                                == if n == "unity_ParticleUVShiftData" {
                                    (32, 4)
                                } else {
                                    (48, 1)
                                },
                        "unsupported particle globals layout",
                    )?,
                    _ => (),
                }
                let ty = typ(["float", "int", "bool"][t], d);
                if count > 0 {
                    need(off % 16 == 0, format!("unaligned vector array {n}"))?;
                    self.declare(n, &format!("{ty}[{count}]"), group, off, keys)?;
                    need(
                        group.is_empty() || off + 16 * count <= size,
                        "array outside source constant buffer",
                    )?;
                    b.ranges.push((off / 16, count, n.into(), d));
                } else {
                    self.declare(n, &ty, group, off, keys)?;
                    need(
                        group.is_empty() || off + 4 * d <= size,
                        "vector outside source constant buffer",
                    )?
                }
                for j in 0..count.max(1) {
                    let slot = b.slots.entry(off / 16 + j).or_default();
                    for i in 0..d {
                        let lane = &mut slot[off % 16 / 4 + i];
                        need(lane.is_empty(), "overlapping vector")?;
                        let mut s = n.to_owned();
                        if count > 0 {
                            s += &format!("[{j}]")
                        }
                        if d > 1 {
                            s.push('.');
                            s.push(component(i))
                        }
                        *lane = if t == 2 {
                            format!("({s} ? 1u : 0u)")
                        } else {
                            s
                        };
                    }
                }
            }
        }
        let mut packet = vec![];
        string(&mut packet, prefix);
        let entries = list(&bindings["m_ConstantBufferBindings"]);
        put(&mut packet, entries.len());
        let mut seen = Set::new();
        for entry in entries {
            let i = num(&entry["m_Index"]);
            let n = name(entry);
            need(
                i <= u32::MAX as usize && seen.insert(i) && buffers.contains_key(n),
                format!("unresolved/duplicate constant buffer {n}"),
            )?;
            let b = &buffers[n];
            put(&mut packet, i);
            put(&mut packet, b.kind);
            if b.kind == 0 {
                put(&mut packet, (modern && n == "$Globals") as usize);
                put(&mut packet, b.ranges.len());
                for (start, len, n, dim) in &b.ranges {
                    put(&mut packet, *start);
                    put(&mut packet, *len);
                    put(&mut packet, *dim);
                    string(&mut packet, n)
                }
            } else {
                packet.extend(&b.extra)
            }
            put(&mut packet, b.slots.len());
            for (j, slot) in &b.slots {
                put(&mut packet, *j);
                for s in slot {
                    string(&mut packet, s)
                }
            }
        }
        packet.extend(src.as_bytes());
        let data =
            emit::indexed_constants(&packet).map_err(|_| "dynamic/unresolved constant indexing")?;
        let (helper, body) = parts(&data, 4)?;
        Ok((helper.into(), body.into()))
    }
    fn source(
        &mut self,
        src: &str,
        v: &V,
        layouts: &Layouts,
        prefix: &str,
        inline: &V,
        allow: bool,
    ) -> R<String> {
        let (helper, src) = self.constants(v, layouts, allow, prefix, src)?;
        let bindings = &v["bindings"];
        let keys = &v["keywords_from_pass"];
        let (mut tex, mut sam, mut buffers) = (Map::new(), Map::new(), Map::new());
        for p in list(&bindings["m_TextureParams"]) {
            let i = num(&p["m_Index"]);
            let n = id(name(p))?;
            need(
                tex.insert(i, n.to_owned()).is_none(),
                "duplicate texture index",
            )?;
            if let Some(s) = p["m_SamplerIndex"].as_u64() {
                let sn = if n.starts_with('_') || n.starts_with("unity_") {
                    format!("sampler{n}")
                } else {
                    format!("sampler_{n}")
                };
                need(
                    sam.insert(s as usize, sn.clone()).is_none_or(|x| x == sn),
                    "shared sampler binding",
                )?;
            }
        }
        let buffer_type = |s: &str| {
            s.starts_with("Buffer<")
                || s.starts_with("StructuredBuffer<")
                || s.starts_with("ByteAddressBuffer")
        };
        if src.lines().any(buffer_type) {
            for p in list(&bindings["m_BufferParams"]) {
                let i = num(&p["m_Index"]);
                need(
                    i != usize::MAX && buffers.insert(i, name(p)).is_none(),
                    "invalid/duplicate buffer binding",
                )?;
            }
        }
        let packet =
            emit::resources(src.as_bytes()).map_err(|_| "unsupported resource declaration")?;
        let (resources, body) = parts(&packet, 0)?;
        for k in ['t', 's'] {
            for line in resources.lines().filter_map(|s| s.strip_prefix(k)) {
                let (t, i) = line.split_once(' ').ok_or("invalid resource")?;
                let i = i.parse::<usize>().map_err(err)?;
                let n = if k == 't' {
                    if buffer_type(t) {
                        need(
                            buffers.contains_key(&i) && !tex.contains_key(&i),
                            format!("unknown or ambiguous buffer t{i}"),
                        )?;
                        tex.insert(i, id(buffers[&i])?.into());
                    } else {
                        need(
                            tex.contains_key(&i) && !buffers.contains_key(&i),
                            format!("unknown or ambiguous texture t{i}"),
                        )?
                    }
                    &tex[&i]
                } else {
                    if let Some(n) = inline
                        .get(i.to_string())
                        .and_then(V::as_str)
                        .filter(|_| !sam.contains_key(&i))
                    {
                        need(
                            t == "SamplerState",
                            "inline comparison sampler not qualified",
                        )?;
                        sam.insert(i, n.into());
                    }
                    sam.get(&i).ok_or_else(|| format!("unknown sampler s{i}"))?
                };
                self.declare(n, t, "", 0, keys)?;
            }
        }
        let mut packet = vec![];
        put(&mut packet, 6 + tex.len() + sam.len());
        for (k, t) in [
            ("Input", "Input"),
            ("Output", "Output"),
            ("main", ""),
            ("facs_icb", "ICB"),
            ("facs_ftou", "FToU"),
            ("facs_ftoi", "FToI"),
        ] {
            string(&mut packet, k);
            string(&mut packet, &format!("{prefix}{t}"))
        }
        for (stem, names) in [("facs_t", tex), ("facs_s", sam)] {
            for (i, n) in names {
                string(&mut packet, &format!("{stem}{i}"));
                string(&mut packet, &n)
            }
        }
        packet.extend(body.as_bytes());
        let out = String::from_utf8(
            crate::hlsl::stage(&packet).map_err(|_| "unresolved texture/sampler")?,
        )
        .map_err(err)?;
        static BAD: LazyLock<regex::Regex> =
            LazyLock::new(|| regex::Regex::new(r"\bfacs_(?:cb|t|s)\d+\b").unwrap());
        need(!BAD.is_match(&out), "unresolved texture/sampler")?;
        Ok(if helper.is_empty() {
            out
        } else {
            format!("{helper}\n{out}")
        })
    }

    fn declarations(&self) -> R<Vec<String>> {
        let mut lines = Vec::<String>::new();
        let decl = |n: &str, t: &str| {
            if let Some((base, rest)) = t.split_once('[') {
                format!("{base} {n}[{rest};")
            } else {
                format!("{t} {n};")
            }
        };
        let used = |k: &str| self.used.iter().any(|n| has(&U[k], n));
        if used("META_BUILTINS") {
            lines.push("#include \"UnityMetaPass.cginc\"".into())
        }
        if used("PROBE_DECLS") {
            lines.extend(strings(&U["PROBE_INCLUDE"]))
        }
        if self.used.contains("unity_StereoEyeIndex") {
            lines.extend([
                "#if defined(USING_STEREO_MATRICES)".into(),
                "#error FACS only qualifies legacy per-frame stereo eye index".into(),
                "#endif".into(),
            ])
        }
        for (c, b) in U["BILLBOARD_FIELDS"].as_object().unwrap() {
            let fields = list(&b[1]);
            if fields.iter().any(|p| self.used.contains(text(&p[0]))) {
                lines.push(format!("CBUFFER_START({c})"));
                for p in fields {
                    let n = text(&p[0]);
                    lines.push(format!("    {}", decl(n, text(&U["BUILTIN"][n]))))
                }
                lines.push("CBUFFER_END".into())
            }
        }
        for (k, v) in U["guards"].as_object().unwrap() {
            if self.used.contains(k) {
                lines.extend(strings(v))
            }
        }
        for n in &self.used {
            if let Some(t) = U["EXPLICIT_BUILTIN"][n].as_str() {
                lines.push(decl(n, t))
            }
        }
        for (n, t) in [
            ("unity_DitherMask", "Texture2D<float4>"),
            ("samplerunity_DitherMask", "SamplerState"),
        ] {
            if self.used.contains(n) {
                lines.push(decl(n, t))
            }
        }
        let strides: Set<usize> = self
            .decls
            .values()
            .filter_map(|(t, _, _)| {
                t.strip_prefix("StructuredBuffer<facs_struct")?
                    .strip_suffix('>')?
                    .parse()
                    .ok()
            })
            .collect();
        for s in strides {
            need(
                (4..=2048).contains(&s) && s % 4 == 0,
                "invalid structured buffer stride",
            )?;
            need(
                !self.decls.contains_key(&format!("facs_struct{s}")),
                "generated structured type name collision",
            )?;
            lines.push(format!(
                "struct facs_struct{s} {{ {} }};",
                (0..s / 4)
                    .map(|i| format!("uint w{i};"))
                    .collect::<Vec<_>>()
                    .join(" ")
            ))
        }
        let mut groups = Map::<&str, Vec<_>>::new();
        for (n, (t, c, o)) in &self.decls {
            if let Some(i) = self.inline.get(n) {
                need(
                    c.is_empty() && t == "SamplerState" && *i < 16,
                    "invalid inline register",
                )?;
                lines.push(format!("SamplerState {n} : register(s{i});"))
            } else if c.is_empty() {
                lines.push(decl(n, t))
            } else {
                groups.entry(c).or_default().push((*o, n, t))
            }
        }
        for (s, fields) in &self.custom {
            need(
                !groups.contains_key(format!("UnityInstancing_{s}").as_str())
                    && !groups.contains_key(s.as_str())
                    && !self.decls.contains_key(&format!("{s}Array")),
                "custom instancing buffer collision",
            )?;
            lines.extend([
                "#if !defined(UNITY_INSTANCING_ENABLED) || UNITY_INSTANCED_ARRAY_SIZE != 2".into(),
                "#error FACS custom instancing layout not qualified".into(),
                "#endif".into(),
                format!("UNITY_INSTANCING_BUFFER_START({s})"),
            ]);
            for f in list(fields) {
                let n = text(&f[1]);
                need(
                    !self.decls.contains_key(n) && U["BUILTIN"].get(n).is_none(),
                    "custom instancing property collision",
                )?;
                lines.push(format!(
                    "    UNITY_DEFINE_INSTANCED_PROP({}, {n})",
                    text(&f[2])
                ))
            }
            lines.push(format!("UNITY_INSTANCING_BUFFER_END({s})"))
        }
        if !groups.is_empty() {
            let mut p = vec![];
            put(&mut p, groups.len());
            for (c, rows) in groups {
                need(
                    !self.decls.contains_key(c) && U["BUILTIN"].get(c).is_none(),
                    format!("buffer name conflicts with variable {c}"),
                )?;
                string(&mut p, c);
                put(&mut p, rows.len());
                for (o, n, t) in rows {
                    put(&mut p, o);
                    string(&mut p, n);
                    string(&mut p, t)
                }
            }
            let grouped = String::from_utf8(
                emit::buffers(&p).map_err(|_| "conflicting/oversized merged buffer")?,
            )
            .map_err(err)?;
            lines.extend(grouped.lines().map(String::from))
        }
        Ok(lines.into_iter().map(|x| format!("   {x}")).collect())
    }
}
fn bool_layout(cb: &V, p: &V) -> bool {
    let o = num(&p["m_Index"]);
    let d = num(&p["m_Dim"]);
    let offset = &U["META_BOOL_OFFSETS"][name(p)];
    p["m_ArraySize"] == 0
        && o <= 65536
        && o % 4 == 0
        && (1..=4).contains(&d)
        && o + 4 * d <= num(&cb["m_Size"])
        && o % 16 + 4 * d <= 16
        && (name(cb) == "$Globals" && d == 1 && offset.is_null()
            || name(cb) == "UnityMetaPass" && cb["m_Size"] == 48 && *offset == o && d == 4)
}
fn raw_safe(v: &V, n: &str) -> bool {
    let b = &v["bindings"];
    let cbs = list(&b["m_ConstantBuffers"]);
    let bound = |c: &str| {
        list(&b["m_ConstantBufferBindings"])
            .iter()
            .filter(|x| name(x) == c)
            .count()
            == 1
    };
    let terrain = n == "unity_ObjectToWorld" && matched(v);
    let layout = &U["RAW_INSTANCING_LAYOUT"][n];
    if terrain {
        let structs: Vec<_> = cbs
            .iter()
            .filter(|c| !list(&c["m_StructParams"]).is_empty())
            .collect();
        if structs.len() != 1
            || name(structs[0]) != "UnityInstancing_Terrain"
            || !bound("UnityInstancing_Terrain")
            || custom(structs[0], "Terrain").ok()
                != Some(json!([16, [[0, "_TerrainPatchInstanceData", "float4"]]]))
        {
            return false;
        }
    } else if layout.is_null() || n == "unity_DynamicLightmapST" && !matched(v) {
        return false;
    }
    let (c, size, off) = if terrain {
        ("UnityPerDraw", 176, 0)
    } else {
        (text(&layout[0]), num(&layout[1]), num(&layout[2]))
    };
    let fields: Vec<_> = cbs
        .iter()
        .flat_map(|cb| {
            list(
                &cb[if terrain {
                    "m_MatrixParams"
                } else {
                    "m_VectorParams"
                }],
            )
            .iter()
            .map(move |p| (cb, p))
        })
        .filter(|(_, p)| name(p) == n)
        .collect();
    fields.len() == 1
        && bound(c)
        && name(fields[0].0) == c
        && fields[0].0["m_Size"] == size
        && check_field(fields[0].1, n, off, 4, terrain)
}
fn sha(v: &V) -> &str {
    text(&v["candidates"][0]["sha256"])
}
impl Shader<'_> {
    fn candidate(&self, info: &V, key: &str, fp64: bool) -> R<String> {
        let p = self.project;
        let explicit = has(&p.inventory["explicit"], key);
        if !self.modern
            && !fp64
            && !explicit
            && info["hlsl_file"].is_string()
            && !["ftoi", "ftou", "div", "resinfo"]
                .iter()
                .any(|k| info["opcode_histogram"].get(k).is_some())
        {
            let path =
                reference(&p.root, &info["hlsl_file"]).map_err(|_| "cached HLSL unavailable")?;
            return Ok(std::fs::read_to_string(path)
                .map_err(err)?
                .replace("\r\n", "\n"));
        }
        need(
            info["format"] == "DXBC" && info["file"].is_string(),
            "native HLSL unavailable",
        )?;
        let path = reference(&p.root, &info["file"]).map_err(|_| "cached DXBC unavailable")?;
        let blob = std::fs::read(&path).map_err(err)?;
        need(digest(&blob) == key, "cached DXBC hash mismatch")?;
        let ops = &p.opts["opcodes"];
        let mut table = vec![];
        put(&mut table, list(ops).len());
        for op in list(ops) {
            string(&mut table, text(op))
        }
        let mut packet = vec![];
        put(&mut packet, 16 + explicit as usize + 8 * fp64 as usize);
        put(&mut packet, table.len());
        packet.extend(table);
        packet.extend(blob);
        if let Some((_, src)) = crate::program::program(&packet)
            .ok()
            .and_then(|b| crate::shader_decompiler::hlsl(&b, ops))
        {
            return Ok(src);
        }
        p.host
            .call("lift", &json!([path, explicit, fp64]))
            .map(|v| text(&v).into())
            .map_err(|e| format!("native HLSL unavailable: {e}"))
    }

    #[allow(clippy::too_many_arguments)]
    pub fn branch(
        &mut self,
        si: usize,
        pi: usize,
        pa: &V,
        r: &V,
        layouts: &Layouts,
        geometry: bool,
        tess: bool,
        procedural: bool,
        probe: bool,
    ) -> R<V> {
        let p = self.project;
        let h = p.host;
        let keys = &r[0];
        let inst = has(keys, "INSTANCING_ON");
        let stages: Vec<_> = list(&r[1]).iter().map(|i| &self.vv[num(i)]).collect();
        let hashes: Vec<_> = stages.iter().map(|v| sha(v)).collect();
        self.diagnostic = json!({"phase":"stage_link","subshader":si,"passIndex":pi,"keywords":keys,"programs":hashes});
        let unusual = hashes.iter().any(|key| {
            p.report["unique_programs"][key]["native_reason"]
                == "missing legacy input/output signature"
        });
        let mut models = vec![];
        let mut evidence = vec![];
        let special = if geometry || tess || unusual {
            let link = self.link(&stages, &hashes, geometry, tess, inst, unusual)?;
            for model in list(&link["models"]) {
                models.push(json!({"subshader":si,"passIndex":pi,"model":model,"qualification":"UNVERIFIED_TARGET_STAGE_INTERFACE"}))
            }
            link
        } else {
            V::Null
        };
        let mut branch = Branch {
            dither: flag(&p.opts["sparse"]),
            ..Default::default()
        };
        let mut code = Vec::<String>::new();
        let mut starts = vec![];
        let mut has_fp64 = false;
        for v in &stages {
            starts.push(code.len());
            let key = sha(v);
            let info = &p.report["unique_programs"][key];
            let bindings = &v["bindings"];
            let stage = text(&v["stage"]);
            let prefix = match stage {
                "progVertex" => "FACSVert",
                "progFragment" => "FACSFrag",
                "progHull" => "FACSHull",
                "progDomain" => "FACSDomain",
                "progGeometry" => "FACSGeom",
                _ => return Err("invalid stage".into()),
            };
            self.diagnostic = json!({"phase":"stage","subshader":si,"passIndex":pi,"keywords":keys,"stage":stage,"sha256":key,"profile":info["profile"],"file":info["file"],"native_reason":info["native_reason"],"opcode_histogram":info.get("opcode_histogram").unwrap_or(&json!({})),"bindings":bindings});
            need(
                !matches!(
                    text(&info["validation"]["status"]),
                    "COMPILE_FAILED" | "ERROR"
                ),
                "FXC failed",
            )?;
            if list(&bindings["m_ConstantBuffers"])
                .iter()
                .any(|cb| list(&cb["m_VectorParams"]).iter().any(|m| m["m_Type"] == 2))
            {
                let path = reference(&p.root, &info["file"])
                    .map_err(|_| "bool verification DXBC unavailable")?;
                need(
                    file_sha(&path)? == key,
                    "bool verification DXBC hash mismatch",
                )?;
                verify_bool(bindings, &h.call("operands", &json!(path))?)?;
            }
            let lower = |s: &str| -> R<String> {
                if s.contains("switch") {
                    Ok(text(&h.call("lower", &json!(s))?).to_owned())
                } else {
                    Ok(s.to_owned())
                }
            };
            if tess && matches!(stage, "progHull" | "progDomain") {
                let funcs = &special[stage];
                for pair in list(&funcs[0]) {
                    code.push(branch.source(
                        &lower(text(&pair[1]))?,
                        v,
                        layouts,
                        text(&pair[0]),
                        &V::Null,
                        false,
                    )?)
                }
                code.push(text(&funcs[1]).into());
                continue;
            }
            let fp64 = p.inventory["fp64"] == key;
            has_fp64 |= fp64;
            let samplers = if v.get("modern_group").is_some() {
                &bindings["m_Samplers"]
            } else if !list(&pa[stage]["m_SubPrograms"]).is_empty() {
                &pa[stage]["m_SubPrograms"]
                    .get(num(&v["variant"]))
                    .ok_or("list index out of range")?["m_Samplers"]
            } else {
                &V::Null
            };
            let inline = if list(samplers).is_empty() {
                json!({})
            } else {
                let path =
                    reference(&p.root, &info["file"]).map_err(|_| "sampler DXBC unavailable")?;
                h.call(
                    "inline",
                    &json!([
                        path,
                        key,
                        samplers,
                        bindings,
                        self.row["unity_version"],
                        self.modern
                    ]),
                )?
            };
            let sam = &inline["slots"];
            let any = sam.as_object().is_some_and(|s| !s.is_empty());
            if fp64 || any {
                let mut types = vec![];
                if fp64 {
                    types.push("FP64_PRECISE")
                }
                let calibrated = any
                    && inline["calibration"].is_string()
                    && list(samplers).iter().any(|x| {
                        matches!(num(&x["sampler"]), 85 | 86)
                            && sam.get(x["bindPoint"].to_string()).is_some()
                    });
                if any {
                    types.push(if calibrated {
                        "CALIBRATED_INLINE_SAMPLER"
                    } else {
                        "RDEF_INLINE_SAMPLER"
                    })
                }
                let mut rec = json!({"subshader":si,"passIndex":pi,"model":types,"qualification":"UNVERIFIED_TARGET_COMPILER"});
                if self.modern && any {
                    for (slot, val) in sam.as_object().unwrap() {
                        let n = text(val);
                        let slot = slot.parse::<usize>().map_err(err)?;
                        need(
                            branch.inline.contains_key(n) || !branch.decls.contains_key(n),
                            "inline sampler name collision",
                        )?;
                        need(
                            branch
                                .inline
                                .insert(n.into(), slot)
                                .is_none_or(|i| i == slot),
                            "inline sampler slot conflict",
                        )?;
                    }
                    let data: Vec<_> = list(samplers)
                        .iter()
                        .map(|s| merge(s.clone(), json!({"hlsl":sam[s["bindPoint"].to_string()]})))
                        .collect();
                    update(
                        &mut rec,
                        json!({"model":["UNITY_2022_INLINE_SAMPLER"],"qualification":if probe{"SOURCE_SAMPLER_ENCODING_UNVALIDATED"}else{"MEASURED_D3D11_WIN64_2022_3_22F1"},"samplers":data}),
                    );
                } else if calibrated {
                    rec["calibrationInputSha256"] = inline["calibration"].clone()
                }
                models.push(rec)
            }
            let src = match special[stage].as_str() {
                Some(s) => s.to_owned(),
                None => self.candidate(info, key, fp64)?,
            };
            code.push(branch.source(&lower(&src)?, v, layouts, prefix, sam, true)?);
        }
        self.diagnostic =
            json!({"phase":"merged_declarations","subshader":si,"passIndex":pi,"keywords":keys});
        let used = &branch.used;
        let dither = used.contains("unity_DitherMask") || used.contains("samplerunity_DitherMask");
        if dither {
            need(branch.dither, "dither resource audit only")?;
            models.push(json!({"subshader":si,"passIndex":pi,"model":["LOD_DITHER_TYPED_RESOURCE"],"qualification":"UNVERIFIED_TARGET_INCLUDE_AND_RESOURCE_BINDING"}))
        }
        if !branch.custom.is_empty() {
            need(self.modern && inst, "custom instancing research only")?;
            let terrain = branch.custom.get("Terrain")
                == Some(&json!([[0, "_TerrainPatchInstanceData", "float4"]]));
            models.push(json!({"subshader":si,"passIndex":pi,"model":[if terrain{"TERRAIN_PATCH_INSTANCING"}else{"CUSTOM_INSTANCING_PAIRED_LAYOUT"}],"qualification":"UNVERIFIED_TARGET_INSTANCING_LAYOUT","buffers":branch.custom.keys().collect::<Vec<_>>()}))
        }
        let instancing = used.iter().any(|n| {
            n.starts_with("FACSInstancing")
                || matches!(
                    n.as_str(),
                    "FACSCustomInstancing" | "unity_BaseInstanceID" | "unity_InstanceCount"
                )
        });
        need(
            !instancing || inst || procedural && has(keys, "PROCEDURAL_INSTANCING_ON"),
            "instancing buffer outside instancing branch",
        )?;
        if used.contains("unity_StereoEyeIndex") {
            need(
                ![
                    "INSTANCING_ON",
                    "PROCEDURAL_INSTANCING_ON",
                    "DOTS_INSTANCING_ON",
                    "UNITY_SINGLE_PASS_STEREO",
                    "STEREO_INSTANCING_ON",
                    "STEREO_MULTIVIEW_ON",
                ]
                .iter()
                .any(|k| has(keys, k)),
                "legacy stereo index outside desktop/multipass domain",
            )?
        }
        let mut unsafe_remap = false;
        if inst {
            let mut all = Set::new();
            let mut items = vec![];
            starts.push(code.len());
            for (v, w) in stages.iter().zip(starts.windows(2)) {
                let mut reads = Set::new();
                for line in &code[w[0]..w[1]] {
                    for n in line.split(|c: char| !c.is_alphanumeric() && c != '_') {
                        if used.contains(n) && has(&U["INSTANCING_REMAP"], n) {
                            reads.insert(n.to_string());
                        }
                    }
                }
                unsafe_remap |= reads.iter().any(|n| !raw_safe(v, n));
                items.push(json!({"stage":v["stage"],"sha256":sha(v),"remappedGlobals":reads,"bindings":v["bindings"]}));
                all.extend(reads)
            }
            if !all.is_empty() {
                evidence.push(json!({"keywords":keys,"remappedGlobals":all,"stages":items}));
                if !unsafe_remap {
                    code.splice(0..0, all.iter().map(|n| format!("#undef {n}")));
                }
            }
        }
        let layouts: Vec<_> = used
            .iter()
            .filter(|n| {
                matches!(
                    n.as_str(),
                    "FACSInstancingPerDraw0"
                        | "FACSInstancingPerDraw0Uniform"
                        | "FACSInstancingLOD"
                        | "FACSInstancingInverse"
                        | "FACSInstancingDualLOD"
                )
            })
            .collect();
        Ok(
            json!({"models":models,"evidence":evidence,"layouts":layouts,"unsafe":unsafe_remap,"fp64":has_fp64,"dither":dither,"instancing":instancing,"declarations":branch.declarations()?,"code":code}),
        )
    }
}
fn verify_bool(bindings: &V, rows: &V) -> R<()> {
    let mut lanes = Map::<(usize, usize), Set<char>>::new();
    for cb in list(&bindings["m_ConstantBuffers"]) {
        for p in list(&cb["m_VectorParams"])
            .iter()
            .filter(|p| p["m_Type"] == 2)
        {
            need(
                matches!(name(cb), "$Globals" | "UnityMetaPass"),
                "unsupported bool buffer",
            )?;
            let indices: Vec<_> = list(&bindings["m_ConstantBufferBindings"])
                .iter()
                .filter(|b| name(b) == name(cb))
                .collect();
            need(indices.len() == 1, "unresolved bool buffer")?;
            need(bool_layout(cb, p), "unsupported bool layout")?;
            let o = num(&p["m_Index"]);
            let lane = lanes
                .entry((num(&indices[0]["m_Index"]), o / 16))
                .or_default();
            for i in 0..num(&p["m_Dim"]) {
                lane.insert(component(o % 16 / 4 + i));
            }
        }
    }
    fn touches(o: &V, lanes: &Map<(usize, usize), Set<char>>) -> R<bool> {
        let idx = list(&o["indices"]);
        for i in idx {
            if i.is_array() {
                need(!touches(&i[1], lanes)?, "bool used as relative address")?
            }
        }
        if o["type"] != 8 {
            return Ok(false);
        }
        need(
            idx.len() == 2 && idx[0].is_u64(),
            "unsupported bool buffer access",
        )?;
        let i = num(&idx[0]);
        if !idx[1].is_u64() {
            need(
                !lanes.keys().any(|(b, _)| *b == i),
                "relative bool buffer access",
            )?;
            return Ok(false);
        }
        Ok(lanes
            .get(&(i, num(&idx[1])))
            .is_some_and(|l| text(&o["swizzle"]).chars().any(|c| l.contains(&c))))
    }
    for row in list(rows) {
        let op = text(&row[0]);
        let ops = list(&row[1]);
        for (j, o) in ops.iter().enumerate() {
            if !touches(o, &lanes)? {
                continue;
            }
            let zero = if matches!(op, "ieq" | "ine") && ops.len() == 3 && matches!(j, 1 | 2) {
                let other = &ops[3 - j];
                other["type"] == 4
                    && other["modifier"] == 0
                    && !list(&other["imm"]).is_empty()
                    && list(&other["imm"]).iter().all(|x| x == 0)
            } else {
                false
            };
            need(
                o["modifier"] == 0
                    && (matches!(op, "if" | "breakc" | "continuec" | "retc" | "discard") && j == 0
                        || op == "movc" && j == 1
                        || zero),
                "nonboolean use of bool constant",
            )?;
        }
    }
    Ok(())
}

pub(crate) fn instance_matrices(v: &V) -> R<()> {
    let b = &v["bindings"];
    let cb: Vec<_> = list(&b["m_ConstantBuffers"])
        .iter()
        .filter(|x| name(x) == "UnityInstancing_PerDraw0")
        .collect();
    need(
        cb.len() == 1
            && list(&b["m_ConstantBufferBindings"])
                .iter()
                .filter(|x| name(x) == "UnityInstancing_PerDraw0")
                .count()
                == 1,
        "missing tessellation instance matrices",
    )?;
    Branch::default().structure(
        &mut Buffer::default(),
        cb[0],
        &v["keywords_from_pass"],
        &Layouts::default(),
        false,
        false,
    )
}
