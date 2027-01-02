//! Serialize ShaderLab from original metadata, including cached analysis repair.
use crate::{assemble::ident, export::need, pipeline::*, variant_export::pairs};
use serde_json::{json, Value as V};
use std::collections::{HashMap, HashSet};
pub(crate) fn names(pa: &V) -> R<HashMap<i64, String>> {
    pairs(&pa["m_NameIndices"])
        .into_iter()
        .map(|(n, i)| {
            Ok((
                i.as_i64()
                    .or_else(|| text(i).parse().ok())
                    .ok_or("invalid name index")?,
                n,
            ))
        })
        .collect()
}
pub(crate) fn keywords(names: &HashMap<i64, String>, sp: &V) -> Vec<String> {
    let mut out = vec![];
    let mut seen = HashSet::new();
    for f in [
        "m_KeywordIndices",
        "m_GlobalKeywordIndices",
        "m_LocalKeywordIndices",
    ] {
        for i in list(&sp[f]) {
            let n = i
                .as_i64()
                .and_then(|i| names.get(&i))
                .cloned()
                .unwrap_or_else(|| format!("#index:{i}"));
            if seen.insert(n.clone()) {
                out.push(n)
            }
        }
    }
    out
}
pub(crate) fn flags(parsed: &V) -> R<Vec<u8>> {
    let names = list(&parsed["m_KeywordNames"]);
    let raw = &parsed["m_KeywordFlags"];
    let values = if raw.is_object() {
        need(raw["encoding"] == "hex", "unknown keyword flags encoding")?;
        let s = text(&raw["data"]);
        need(
            s.is_ascii() && s.len() % 2 == 0,
            "invalid modern keyword table",
        )?;
        (0..s.len())
            .step_by(2)
            .map(|i| u8::from_str_radix(&s[i..i + 2], 16).map_err(err))
            .collect::<R<Vec<_>>>()?
    } else {
        list(raw)
            .iter()
            .map(|x| x.as_u64().and_then(|n| u8::try_from(n).ok()).unwrap_or(255))
            .collect()
    };
    need(
        names.len() == values.len() && names.iter().collect::<HashSet<_>>().len() == names.len(),
        "invalid modern keyword table",
    )?;
    need(
        values.iter().all(|n| *n <= 1),
        "unsupported keyword scope flags",
    )?;
    Ok(values)
}
pub(crate) fn repair(parsed: &V, vv: &mut V) -> R<()> {
    let mut tables = HashMap::new();
    let mut modern = None;
    for v in vv.as_array_mut().ok_or("missing shader variants")? {
        let Some(idx) = v["variant"].as_u64().map(|x| x as usize) else {
            continue;
        };
        let si = v["subshader"].as_u64().ok_or("missing subshader")? as usize;
        let pi = v["pass"].as_u64().ok_or("missing pass")? as usize;
        let pa = &parsed["m_SubShaders"][si]["m_Passes"][pi];
        let prog = &pa[text(&v["stage"])];
        let sp = if let Some(group) = v["modern_group"].as_u64() {
            let group = group as usize;
            let sp = &prog["m_PlayerSubPrograms"][group][idx];
            need(
                prog["m_ParameterBlobIndices"][group][idx] == v["parameter_blob_index"]
                    && !v["parameter_blob_index"].is_null(),
                "cached modern parameter reference mismatch",
            )?;
            if modern.is_none() {
                modern = Some(flags(parsed)?)
            }
            let table = modern.as_ref().unwrap();
            let mut kw = vec![];
            let mut seen = HashSet::new();
            let mut scopes = json!({});
            for i in sp["m_KeywordIndices"]
                .as_array()
                .ok_or("invalid keyword index")?
            {
                let i = i.as_u64().ok_or("invalid keyword index")? as usize;
                need(i < table.len() && seen.insert(i), "invalid keyword index")?;
                let n = text(&parsed["m_KeywordNames"][i]);
                need(ident(n), "invalid keyword name")?;
                kw.push(n);
                scopes[n] = json!(table[i]);
            }
            need(
                json!(kw) == v["keywords_from_pass"] && scopes == v["modern_keyword_flags"],
                "cached modern keyword mismatch",
            )?;
            sp
        } else {
            let sp = &prog["m_SubPrograms"][idx];
            let table = tables.entry((si, pi)).or_insert_with(|| names(pa));
            v["keywords_from_pass"] = json!(keywords(table.as_ref().map_err(Clone::clone)?, sp));
            sp
        };
        need(
            sp.is_object()
                && sp["m_BlobIndex"] == v["blob_index"]
                && sp["m_GpuProgramType"] == v["gpu_program_type"],
            "cached variant does not match original metadata",
        )?;
    }
    Ok(())
}
// Nine significant digits, expanded to plain decimal for Unity's property parser.
fn number(x: f64) -> String {
    if !x.is_finite() {
        return "0 /* nonfinite */".into();
    }
    let sci = format!("{:.8e}", x.abs());
    let (m, e) = sci.split_once('e').unwrap();
    let pos = e.parse::<i32>().unwrap() + 1;
    let mantissa = m.replace('.', "");
    let digits = mantissa.trim_end_matches('0');
    let mut s = if x.is_sign_negative() { "-" } else { "" }.to_owned();
    if digits.is_empty() {
        s.push('0')
    } else if pos <= 0 {
        s += "0.";
        s += &"0".repeat((-pos) as usize);
        s += digits
    } else if pos as usize >= digits.len() {
        s += digits;
        s += &"0".repeat(pos as usize - digits.len())
    } else {
        let (a, b) = digits.split_at(pos as usize);
        s += a;
        s.push('.');
        s += b
    }
    s
}
pub(crate) fn tags(data: &V) -> String {
    let parts: Vec<_> = pairs(&data["tags"])
        .into_iter()
        .map(|(k, v)| format!("{}={}", json!(k), json!(text(v))))
        .collect();
    if parts.is_empty() {
        String::new()
    } else {
        format!("Tags {{ {} }}", parts.join(" "))
    }
}
fn drawer(attr: &str) -> String {
    let Some(body) = attr.strip_prefix("Enum(").and_then(|s| s.strip_suffix(')')) else {
        return attr.into();
    };
    let parts: Vec<_> = body.split(',').map(str::trim).collect();
    if !(16..=128).contains(&parts.len()) || parts.len() % 2 != 0 {
        return attr.into();
    }
    for pair in parts.chunks_exact(2) {
        let n = pair[0];
        if n.is_empty()
            || n.contains(['\r', '\n', '\0'])
            || n.parse::<f64>().is_ok_and(f64::is_finite)
            || !pair[1]
                .parse::<f64>()
                .is_ok_and(|x| x.abs() <= 3.402823466e38)
        {
            return attr.into();
        }
    }
    let payload: String = parts
        .join("\0")
        .bytes()
        .map(|b| format!("{b:02x}"))
        .collect();
    format!("FACSLongEnum(FACS_{payload})")
}
pub(crate) fn property(p: &V, modern: bool) -> String {
    let n = text(&p["m_Name"]);
    let q = json!(n);
    if !ident(n) {
        return format!("// unsupported property {q}");
    }
    let attrs = list(&p["m_Attributes"]);
    let mut prefix = String::new();
    for a in attrs
        .iter()
        .filter_map(V::as_str)
        .filter(|a| !a.contains('\n'))
    {
        prefix += &format!("[{}] ", drawer(a))
    }
    if modern {
        let flags = p
            .get("m_Flags")
            .map_or(Some(0), V::as_u64)
            .unwrap_or(u64::MAX);
        if flags >= 512 {
            return format!("// unsupported property flags {q}");
        }
        for (i, label) in [
            "HideInInspector",
            "PerRendererData",
            "NoScaleOffset",
            "Normal",
            "HDR",
            "Gamma",
            "NonModifiableTextureData",
            "MainTexture",
            "MainColor",
        ]
        .iter()
        .enumerate()
        {
            if flags & (1 << i) != 0 && !attrs.iter().any(|a| a == label) {
                prefix += &format!("[{label}] ")
            }
        }
    }
    let vals: [f64; 4] = std::array::from_fn(|i| {
        p.get(format!("m_DefValue[{i}]"))
            .or_else(|| p.get(format!("m_DefValue_{i}_")))
            .map_or(0., |x| x.as_f64().unwrap_or(f64::NAN))
    });
    let t = p["m_Type"].as_u64();
    let (ty, default): (String, String) = match t {
        Some(0 | 1) => (
            if t == Some(0) { "Color" } else { "Vector" }.into(),
            format!("({})", vals.map(number).join(", ")),
        ),
        Some(2) => ("Float".into(), number(vals[0])),
        Some(3) => (
            format!("Range({}, {})", number(vals[1]), number(vals[2])),
            number(vals[0]),
        ),
        Some(4) => {
            let tex = &p["m_DefTexture"];
            let ty = match tex["m_TexDim"].as_u64() {
                Some(1) if modern => "any",
                Some(2) => "2D",
                Some(3) => "3D",
                Some(4) => "Cube",
                Some(5) => "2DArray",
                Some(6) => "CubeArray",
                _ => return format!("// unsupported texture dimension {q}"),
            };
            (
                ty.into(),
                format!("{} {{}}", json!(text(&tex["m_DefaultName"]))),
            )
        }
        Some(5) if modern => {
            let bits = &p["integer_default_bits"];
            let raw = p.get("m_DefValue[0]").or_else(|| p.get("m_DefValue_0_"));
            let val = if bits.is_null() && raw.is_none_or(V::is_f64) && vals[0].is_finite() {
                Some((vals[0] as f32).to_bits() as i32)
            } else {
                bits.as_i64().and_then(|x| i32::try_from(x).ok())
            };
            let Some(val) = val else {
                return format!("// unavailable integer default {q}");
            };
            ("Integer".into(), val.to_string())
        }
        _ => return format!("// unsupported property type {} {q}", p["m_Type"]),
    };
    format!(
        "{prefix}{n} ({}, {ty}) = {default}",
        json!(p["m_Description"].as_str().unwrap_or(n))
    )
}
fn sv(v: &V, table: &[&str]) -> Option<String> {
    let n = text(&v["name"]);
    if !matches!(n, "" | "<noninit>") {
        return Some(format!("[{n}]"));
    }
    let x = v["val"].as_f64()?;
    if table.is_empty() {
        return Some(number(x));
    }
    if x < 0. || x.fract() != 0. {
        return None;
    }
    table.get(x as usize).map(|s| s.to_string())
}
pub(crate) fn state(s: &V) -> Vec<String> {
    let mut out = vec![];
    let on = &["Off", "On"][..];
    for (k, label, table) in [
        ("zClip", "ZClip", on),
        ("zWrite", "ZWrite", on),
        ("culling", "Cull", &["Off", "Front", "Back"]),
        (
            "zTest",
            "ZTest",
            &[
                "Off", "Never", "Less", "Equal", "LEqual", "Greater", "NotEqual", "GEqual",
                "Always",
            ],
        ),
        ("alphaToMask", "AlphaToMask", on),
    ] {
        if let Some(v) = sv(&s[k], table) {
            out.push(format!("{label} {v}"))
        }
    }
    if let (Some(a), Some(b)) = (sv(&s["offsetFactor"], &[]), sv(&s["offsetUnits"], &[])) {
        out.push(format!("Offset {a}, {b}"))
    }
    let blend = &s["rtBlend0"];
    let modes = [
        "Zero",
        "One",
        "DstColor",
        "SrcColor",
        "OneMinusDstColor",
        "SrcAlpha",
        "OneMinusSrcColor",
        "DstAlpha",
        "OneMinusDstAlpha",
        "SrcAlphaSaturate",
        "OneMinusSrcAlpha",
    ];
    if let [Some(a), Some(b), Some(c), Some(d)] =
        ["srcBlend", "destBlend", "srcBlendAlpha", "destBlendAlpha"].map(|k| sv(&blend[k], &modes))
    {
        out.push(format!("Blend {a} {b}, {c} {d}"))
    }
    let ops = ["Add", "Sub", "RevSub", "Min", "Max"];
    if let [Some(a), Some(b)] = ["blendOp", "blendOpAlpha"].map(|k| sv(&blend[k], &ops)) {
        out.push(format!("BlendOp {a}, {b}"))
    }
    let mask = &blend["colMask"];
    let n = text(&mask["name"]);
    if !matches!(n, "" | "<noninit>") {
        out.push(format!("ColorMask [{n}]"))
    } else if let Some(x) = mask["val"]
        .as_f64()
        .filter(|x| (0.0..=15.0).contains(x) && x.fract() == 0.)
    {
        let mut letters: String = "RGBA"
            .chars()
            .enumerate()
            .filter_map(|(i, c)| ((x as usize) & (8 >> i) != 0).then_some(c))
            .collect();
        if letters.is_empty() {
            letters.push('0')
        }
        out.push(format!("ColorMask {letters}"))
    }
    out
}
pub(crate) fn skeleton(md: &V, vv: &V) -> String {
    let parsed = &md["m_ParsedForm"];
    let n = parsed["m_Name"]
        .as_str()
        .filter(|s| !s.is_empty())
        .or_else(|| md["m_Name"].as_str())
        .unwrap_or("Unnamed");
    let mut out = vec![
        "// INCOMPLETE ShaderLab reconstruction. Not a compilable replacement.".into(),
        "// GPU stage code and variants are separate artifacts; do not rename to .shader.".into(),
        format!("Shader {}", json!(n)),
        " {".into(),
        "  Properties {".into(),
    ];
    let modern = list(vv).iter().any(|v| v.get("modern_group").is_some());
    for p in list(&parsed["m_PropInfo"]["m_Props"]) {
        out.push(format!("    {}", property(p, modern)))
    }
    out.push("  }".into());
    for (si, sub) in list(&parsed["m_SubShaders"]).iter().enumerate() {
        out.extend([
            "  SubShader {".into(),
            format!("    {}", tags(&sub["m_Tags"])),
            format!("    LOD {}", sub["m_LOD"].as_i64().unwrap_or(0)),
        ]);
        for (pi, p) in list(&sub["m_Passes"]).iter().enumerate() {
            if !text(&p["m_UseName"]).is_empty() {
                out.push(format!("    UsePass {}", p["m_UseName"]));
                continue;
            }
            out.push("    Pass {".into());
            let st = &p["m_State"];
            let name = if text(&st["m_Name"]).is_empty() {
                &p["m_Name"]
            } else {
                &st["m_Name"]
            };
            if !text(name).is_empty() {
                out.push(format!("      Name {name}"))
            }
            out.push(format!("      {}", tags(&st["m_Tags"])));
            for line in state(st) {
                out.push(format!("      {line}"))
            }
            let count = list(vv)
                .iter()
                .filter(|v| v["subshader"] == si && v["pass"] == pi)
                .count();
            out.extend(["      // Stencil, MRT, fog and full render-state data: metadata.json (not emitted yet).".into(),format!("      // {count} stage variants, see variants.json"),"      // TODO: pair compatible stages and reconstruct HLSLPROGRAM.".into(),"    }".into()]);
        }
        out.push("  }".into())
    }
    if !text(&parsed["m_FallbackName"]).is_empty() {
        out.push(format!("  Fallback {}", parsed["m_FallbackName"]))
    }
    out.push("}\n".into());
    out.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn property_precision_and_flags() {
        assert_eq!(number(1.2345678951e-10), "0.00000000012345679");
        assert_eq!(number(-0.0), "-0");
        assert_eq!(number(1.23000001e11), "123000001000");
        let p = json!({"m_Name":"_Count","m_Type":5,"m_Flags":17,"m_Attributes":["HDR"],"integer_default_bits":-42});
        assert_eq!(
            property(&p, true),
            "[HDR] [HideInInspector] _Count (\"_Count\", Integer) = -42"
        );
    }
    #[test]
    fn render_state_preserves_named_values_and_channel_order() {
        let st = json!({"zWrite":{"name":"_Write"},"rtBlend0":{"colMask":{"val":9.0}}});
        assert_eq!(state(&st), ["ZWrite [_Write]", "ColorMask RA"]);
    }
    #[test]
    fn cached_modern_variants_must_match_serialized_flags() {
        let mut parsed = json!({"m_KeywordNames":["X"],"m_KeywordFlags":{"encoding":"hex","data":"01"},
 "m_SubShaders":[{"m_Passes":[{"progVertex":{"m_PlayerSubPrograms":[[{"m_KeywordIndices":[0],"m_BlobIndex":1,"m_GpuProgramType":15}]],"m_ParameterBlobIndices":[[2]]}}]}]});
        let mut vv = json!([{"subshader":0,"pass":0,"stage":"progVertex","variant":0,"blob_index":1,"gpu_program_type":15,"modern_group":0,"parameter_blob_index":2,"keywords_from_pass":["X"],"modern_keyword_flags":{"X":1}}]);
        repair(&parsed, &mut vv).unwrap();
        parsed["m_KeywordFlags"]["data"] = json!("00");
        assert_eq!(
            repair(&parsed, &mut vv).unwrap_err(),
            "cached modern keyword mismatch"
        );
    }
}
