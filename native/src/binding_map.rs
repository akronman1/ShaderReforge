//! Resolve 2022.3 PlayerSubPrograms against original parameter and DXBC records.
use crate::{
    assemble::ident,
    export::{need, reference},
    modern_bindings::{decode, inventory},
    pipeline::*,
    reconstruct::{flags, names},
    transform::Input,
};
use serde_json::{json, Value as V};
use std::{
    collections::{HashMap as Map, HashSet as Set},
    path::Path,
};
const QUAL: &str = "UNITY_2022_3_22F1_D3D11_DECLARATION_MATCH";
const PROBE: &str = "UNITY_2022_3_D3D11_SCHEMA_MATCH_SOURCE_UNVALIDATED";
fn num(v: &V) -> u64 {
    v.as_u64().unwrap_or(u64::MAX)
}
fn populated(v: &V) -> bool {
    match v {
        V::Array(a) => !a.is_empty(),
        V::Object(m) => !m.is_empty(),
        V::String(s) => !s.is_empty(),
        V::Bool(b) => *b,
        V::Number(_) => v.as_f64() != Some(0.),
        V::Null => false,
    }
}
fn resolve(v: &mut V, names: &Map<i64, String>) -> R<()> {
    match v {
        V::Array(a) => {
            for item in a {
                resolve(item, names)?
            }
        }
        V::Object(o) => {
            if let Some(i) = o.shift_remove("m_NameIndex") {
                let name = i
                    .as_i64()
                    .and_then(|i| names.get(&i))
                    .ok_or("unresolved common name")?;
                o.insert("resolved_name".into(), json!(name));
            }
            for item in o.values_mut() {
                resolve(item, names)?
            }
        }
        _ => (),
    }
    Ok(())
}
fn common(v: &V, names: &Map<i64, String>) -> R<V> {
    let mut out = v.clone();
    for (k, item) in v.as_object().ok_or("missing common parameters")? {
        if !populated(item) {
            continue;
        }
        match k.as_str() {
            "m_VectorParams" | "m_MatrixParams" | "m_BufferParams" | "m_UAVParams" => {
                return Err("unsupported common parameter group".into())
            }
            "m_TextureParams" | "m_ConstantBuffers" | "m_ConstantBufferBindings" | "m_Samplers" => {
                ()
            }
            _ => return Err("unknown common parameter group".into()),
        }
    }
    resolve(&mut out, names)?;
    Ok(out)
}
fn combine(a: &V, b: &V, key: &str) -> R<Vec<V>> {
    let mut out = list(a).to_vec();
    let mut seen = Map::new();
    let mut other = Set::new();
    for row in list(a) {
        need(
            row.get(key).is_some() && seen.insert(&row[key], row).is_none(),
            "duplicate parameter",
        )?
    }
    for row in list(b) {
        need(
            row.get(key).is_some() && other.insert(&row[key]),
            "duplicate common parameter",
        )?;
        if let Some(prev) = seen.get(&row[key]) {
            need(*prev == row, "conflicting common parameter")?
        } else {
            out.push(row.clone())
        }
    }
    Ok(out)
}
fn check_layout(cb: &V, size: u64, nested: bool) -> R<()> {
    let mut ranges = vec![];
    let groups = if nested {
        ["m_VectorMembers", "m_MatrixMembers"]
    } else {
        ["m_VectorParams", "m_MatrixParams"]
    };
    for (i, k) in groups.iter().enumerate() {
        for p in list(&cb[*k]) {
            let (o, a, d, t) = (
                num(&p["m_Index"]),
                num(&p["m_ArraySize"]),
                num(&p["m_Dim"]),
                num(&p["m_Type"]),
            );
            need(
                o <= 65536 && o % 4 == 0 && a <= 4096 && t <= 2 && (i == 1 || (1..=4).contains(&d)),
                "invalid member extent",
            )?;
            let len = if i == 1 {
                need(
                    p["m_RowCount"] == 4 && t == 0 && o % 16 == 0,
                    "unsupported common matrix",
                )?;
                64 * a.max(1)
            } else {
                need(
                    o % 16 + d * 4 <= 16 && (a == 0 || o % 16 == 0),
                    "vector crosses register",
                )?;
                if a == 0 {
                    4 * d
                } else {
                    16 * a
                }
            };
            ranges.push((o, o + len))
        }
    }
    if !nested {
        for st in list(&cb["m_StructParams"]) {
            let (o, d, c) = (
                num(&st["m_Index"]),
                num(&st["m_StructSize"]),
                num(&st["m_ArraySize"]),
            );
            need(
                o <= 65536 && (1..=65536).contains(&d) && (1..=65536).contains(&c),
                "invalid common struct extent",
            )?;
            check_layout(st, d, true)?;
            ranges.push((o, o + d * c))
        }
    }
    ranges.sort_unstable();
    need(
        size <= 65536
            && ranges.iter().all(|(a, b)| a < b && *b <= size)
            && ranges.windows(2).all(|p| p[0].1 <= p[1].0),
        "overlapping/out-of-range members",
    )
}
fn merge_bindings(raw: &V, common: &V) -> R<V> {
    let mut out = json!({});
    let mut cbs = vec![];
    let mut pending = Map::new();
    for cb in list(&common["m_ConstantBuffers"]) {
        need(
            pending.insert(text(&cb["resolved_name"]), cb).is_none(),
            "duplicate common CB",
        )?
    }
    for cb in list(&raw["m_ConstantBuffers"]) {
        let mut row = cb.clone();
        let extra = pending
            .remove(text(&cb["resolved_name"]))
            .unwrap_or(&V::Null);
        for k in ["m_VectorParams", "m_MatrixParams", "m_StructParams"] {
            row[k] = V::Array(combine(&cb[k], &extra[k], "resolved_name")?)
        }
        check_layout(&row, num(&row["m_Size"]), false)?;
        cbs.push(row)
    }
    need(pending.is_empty(), "common CB not in parameter blob")?;
    for k in [
        "m_TextureParams",
        "m_ConstantBufferBindings",
        "m_Samplers",
        "m_BufferParams",
    ] {
        let rows = combine(
            &raw[k],
            &common[k],
            if k == "m_Samplers" {
                "bindPoint"
            } else {
                "m_Index"
            },
        )?;
        if !rows.is_empty() {
            out[k] = V::Array(rows)
        }
    }
    if !cbs.is_empty() {
        out["m_ConstantBuffers"] = V::Array(cbs)
    }
    Ok(out)
}
struct Declarations {
    profile: String,
    cb: Map<u64, u64>,
    tex: Map<u64, u64>,
    sam: Set<u64>,
    structured: Map<u64, u64>,
}
fn declarations(blob: &[u8]) -> R<Declarations> {
    let mut stream = None;
    let (size, spans) = crate::gpu_programs::chunk_spans(blob).ok_or("invalid DXBC container")?;
    need(size == blob.len(), "invalid DXBC container size")?;
    for (start, end) in spans {
        if matches!(&blob[start..start + 4], b"SHDR" | b"SHEX") {
            need(
                stream.replace(&blob[start + 8..end]).is_none(),
                "multiple DXBC shader streams",
            )?
        }
    }
    let code = stream.ok_or("missing DXBC shader stream")?;
    let v = Input(code).u32().map_err(|_| "missing DXBC version")?;
    let kind = ["ps", "vs", "gs", "hs", "ds"]
        .get(v >> 16)
        .ok_or("DXBC stage/profile mismatch")?;
    let mut out = Declarations {
        profile: format!("{}_{}_{}", kind, (v >> 4) & 15, v & 15),
        cb: Map::new(),
        tex: Map::new(),
        sam: Set::new(),
        structured: Map::new(),
    };
    let raw = inventory(code).map_err(|_| "unsupported DXBC resource declarations")?;
    let mut p = Input(&raw);
    while !p.0.is_empty() {
        let mut next = || {
            p.u32()
                .map(|x| x as u64)
                .map_err(|_| "invalid declaration inventory")
        };
        let (op, slot, val) = (next()?, next()?, next()?);
        match op {
            89 => {
                out.cb.insert(slot, val);
            }
            88 => {
                out.tex.insert(slot, val);
            }
            90 => {
                out.sam.insert(slot);
            }
            162 => {
                out.structured.insert(slot, val);
            }
            _ => return Err("invalid declaration inventory".into()),
        }
    }
    Ok(out)
}
fn verify(b: &V, d: &Declarations, stage: &str, typ: u64) -> R<()> {
    let prefix = match stage {
        "progVertex" => "vs",
        "progFragment" => "ps",
        "progGeometry" => "gs",
        "progHull" => "hs",
        "progDomain" => "ds",
        _ => return Err("unknown modern stage".into()),
    };
    need(
        d.profile.starts_with(prefix)
            && matches!(d.profile.get(2..), Some("_4_0" | "_4_1" | "_5_0")),
        "DXBC stage/profile mismatch",
    )?;
    let resources = list(&b["m_BufferParams"]);
    need(
        resources.len() == d.structured.len()
            && resources
                .iter()
                .all(|r| d.structured.contains_key(&num(&r["m_Index"]))),
        "structured buffer declaration slots mismatch",
    )?;
    for r in resources {
        need(
            d.profile.ends_with("_5_0") && r["m_ArraySize"] == 1,
            "unsupported structured buffer profile or array",
        )?;
        if r["resolved_name"] == "unity_ParticleInstanceData" {
            need(
                d.structured[&num(&r["m_Index"])] == 56,
                "unsupported Unity particle stride",
            )?
        }
    }
    let slots = list(&b["m_ConstantBufferBindings"]);
    let textures = list(&b["m_TextureParams"]);
    need(
        slots.iter().all(|s| num(&s["m_Index"]) < 14),
        "invalid CB register",
    )?;
    need(
        textures.iter().all(|s| num(&s["m_Index"]) < 128),
        "invalid texture register",
    )?;
    need(
        textures.iter().all(|s| {
            s["m_SamplerIndex"]
                .as_i64()
                .is_some_and(|x| (-1..16).contains(&x))
        }),
        "invalid texture sampler",
    )?;
    need(d.sam.iter().all(|i| *i < 16), "invalid sampler register")?;
    need(slots.len() == d.cb.len(), "CB declaration slots mismatch")?;
    need(
        textures.len() == d.tex.len(),
        "texture declaration slots mismatch",
    )?;
    for s in slots {
        let regs = *d
            .cb
            .get(&num(&s["m_Index"]))
            .ok_or("CB declaration slots mismatch")?;
        need(
            regs > 0
                && list(&b["m_ConstantBuffers"]).iter().any(|cb| {
                    cb["resolved_name"] == s["resolved_name"] && num(&cb["m_Size"]) >= regs * 16
                }),
            "CB declaration extent mismatch",
        )?
    }
    let mut sam = Set::new();
    for t in textures {
        let dim = *d
            .tex
            .get(&num(&t["m_Index"]))
            .ok_or("texture declaration slots mismatch")?;
        need(
            matches!((num(&t["m_Dim"]), dim), (2, 3) | (3, 5) | (4, 6) | (5, 8))
                && t["m_MultiSampled"] == 0,
            "texture dimension mismatch",
        )?;
        if let Some(slot) = t["m_SamplerIndex"].as_u64() {
            sam.insert(slot);
        }
    }
    for t in list(&b["m_Samplers"]) {
        need(
            sam.insert(num(&t["bindPoint"])),
            "sampler declaration slots mismatch",
        )?
    }
    need(sam == d.sam, "sampler declaration slots mismatch")?;
    need(
        (15..=22).contains(&typ)
            && d.profile
                == [
                    "vs_4_0", "vs_5_0", "ps_4_0", "ps_5_0", "gs_4_0", "gs_5_0", "hs_5_0", "ds_5_0",
                ][(typ - 15) as usize],
        "GPU type/profile mismatch",
    )
}
fn keyword_data(parsed: &V, table: &[u8], indices: &V) -> R<(Vec<String>, V)> {
    let mut names = vec![];
    let mut flags = json!({});
    for i in indices.as_array().ok_or("invalid keyword index")? {
        let ix = num(i) as usize;
        let f = table.get(ix).ok_or("invalid keyword index")?;
        let n = text(&parsed["m_KeywordNames"][ix]);
        need(ident(n), "invalid keyword name")?;
        need(flags.get(n).is_none(), "invalid keyword index")?;
        names.push(n.to_owned());
        flags[n] = json!(f)
    }
    Ok((names, flags))
}
fn verified(root: &Path, e: &V, hash: &V) -> R<Vec<u8>> {
    let p = reference(root, &e["file"]).map_err(|_| "record file unavailable")?;
    let bytes = std::fs::read(p).map_err(err)?;
    need(&json!(digest(&bytes)) == hash, "record hash mismatch")?;
    Ok(bytes)
}
pub(crate) fn build(
    md: &V,
    entries: &[V],
    root: &Path,
    unity: &V,
    target: &V,
    probe: bool,
) -> R<V> {
    let qual = if unity == "2022.3.22f1" {
        QUAL
    } else {
        need(
            probe
                && regex::Regex::new(r"^2022\.3\.[0-9]+f[0-9]+$")
                    .unwrap()
                    .is_match(text(unity)),
            format!("unqualified modern source version: {}", text(unity)),
        )?;
        PROBE
    };
    let mixed = md["platforms"] != json!([4]);
    need(
        crate::shader_decompiler::windows(target)
            && (!mixed || qual == QUAL && md["platforms"] == json!([4, 15, 18])),
        "unqualified modern source platform/slot layout",
    )?;
    let parsed = &md["m_ParsedForm"];
    let mut by_index = Map::new();
    let mut programs = Map::new();
    let mut params = Map::<u64, V>::new();
    let mut out = vec![];
    for e in entries {
        let index = e["blob_index"].as_u64().ok_or("invalid blob index")?;
        need(by_index.insert(index, e).is_none(), "duplicate blob index")?
    }
    let mut table = None;
    for (si, sub) in list(&parsed["m_SubShaders"]).iter().enumerate() {
        for (pi, pa) in list(&sub["m_Passes"]).iter().enumerate() {
            let names = names(pa)?;
            need(
                names.len() == crate::variant_export::pairs(&pa["m_NameIndices"]).len(),
                "duplicate common name index",
            )?;
            for (stage, prog) in pa
                .as_object()
                .ok_or("invalid pass")?
                .iter()
                .filter(|(_, x)| x.is_object())
            {
                need(
                    !populated(&prog["m_SubPrograms"]),
                    "mixed legacy and modern program tables",
                )?;
                let groups = list(&prog["m_PlayerSubPrograms"]);
                let indices = list(&prog["m_ParameterBlobIndices"]);
                if !groups.iter().any(populated) {
                    need(!indices.iter().any(populated), "orphan parameter indices")?;
                    continue;
                }
                need(
                    matches!(
                        stage.as_str(),
                        "progVertex" | "progFragment" | "progGeometry" | "progHull" | "progDomain"
                    ),
                    "unknown modern stage",
                )?;
                if table.is_none() {
                    table = Some(flags(parsed)?)
                }
                let flags = table.as_ref().unwrap();
                let (mask, _) = keyword_data(parsed, flags, &prog["m_SerializedKeywordStateMask"])?;
                need(
                    groups.len() == 4 && indices.len() == 4,
                    "unqualified modern group layout",
                )?;
                need(
                    !groups[..3].iter().any(populated)
                        && groups
                            .iter()
                            .zip(indices)
                            .all(|(g, i)| list(g).len() == list(i).len()),
                    "ambiguous modern program group",
                )?;
                let common = common(&prog["m_CommonParameters"], &names)?;
                let programs_in_group = list(&groups[3]);
                need(
                    !mixed
                        || programs_in_group
                            .iter()
                            .any(|sp| (15..=22).contains(&num(&sp["m_GpuProgramType"]))),
                    "no D3D11 program in stage",
                )?;
                for (vi, (sp, param)) in programs_in_group.iter().zip(list(&indices[3])).enumerate()
                {
                    let typ = num(&sp["m_GpuProgramType"]);
                    if mixed && matches!(typ, 6 | 25) {
                        continue;
                    }
                    let mut v = json!({"subshader":si,"stage":stage,"variant":vi,"blob_index":sp["m_BlobIndex"],"gpu_program_type":sp["m_GpuProgramType"],"hardware_tier":null,"candidates":[],"bindings":{},"keywords_from_pass":[],"binding_status":"UNRESOLVED","modern_group":3,"parameter_blob_index":param,"pass":pi});
                    let result = (|| -> R<()> {
                        let (bi, ix) = (num(&sp["m_BlobIndex"]), num(param));
                        need(
                            ![bi, ix, typ].contains(&u64::MAX),
                            "invalid program or parameter index",
                        )?;
                        let (kw, scopes) = keyword_data(parsed, flags, &sp["m_KeywordIndices"])?;
                        need(
                            kw.iter().all(|s| mask.contains(s)),
                            "keyword outside serialized stage mask",
                        )?;
                        update(
                            &mut v,
                            json!({"keywords_from_pass":kw,"modern_keyword_flags":scopes,"modern_stage_mask":mask}),
                        );
                        let e = *by_index.get(&bi).ok_or_else(|| bi.to_string())?;
                        let p = *by_index.get(&ix).ok_or_else(|| ix.to_string())?;
                        need(
                            e["platform"] == 4
                                && p["platform"] == 4
                                && e["format"] == "DXBC"
                                && e["gpu_program_type"] == typ
                                && e["header_version"] == 202012090,
                            "program reference mismatch",
                        )?;
                        let wrapper = list(&e["keywords"]);
                        need(
                            wrapper.len() == kw.len()
                                && kw.iter().all(|k| wrapper.iter().any(|x| x == k)),
                            "wrapper keyword mismatch",
                        )?;
                        need(
                            matches!(
                                text(&p["format"]),
                                "PARAMETERS_UNDECODED" | "PARAMETERS_DECODED"
                            ),
                            "parameter reference mismatch",
                        )?;
                        let hash = &e["sha256"];
                        v["candidates"] = json!([{"platform":4,"sha256":hash,"format":"DXBC"}]);
                        if let std::collections::hash_map::Entry::Vacant(slot) = params.entry(ix) {
                            let blob = verified(root, p, &p["entry_sha256"])?;
                            let raw =
                                decode(&blob).map_err(|_| "unsupported parameter blob layout")?;
                            slot.insert(serde_json::from_slice(&raw).map_err(err)?);
                        }
                        let b = merge_bindings(&params[&ix], &common)?;
                        let key = (text(hash), text(&e["file"]));
                        if let std::collections::hash_map::Entry::Vacant(slot) = programs.entry(key)
                        {
                            slot.insert(declarations(&verified(root, e, hash)?)?);
                        }
                        verify(&b, &programs[&key], stage, typ)?;
                        update(
                            &mut v,
                            json!({"bindings":b,"binding_status":"MATCHED","modern_qualification":qual,"parameter_sha256":p["entry_sha256"]}),
                        );
                        if qual == PROBE {
                            update(
                                &mut v,
                                json!({"source_unity_version":unity,"source_semantics":"UNVALIDATED"}),
                            )
                        }
                        Ok(())
                    })();
                    if let Err(e) = result {
                        v["reason"] = json!(e)
                    }
                    out.push(v)
                }
            }
        }
    }
    Ok(V::Array(out))
}
