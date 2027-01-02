//! Serialized ShaderLab render state.
use crate::{assemble::ident, export::need, pipeline::*};
use serde_json::{json, Value as V};
pub(crate) fn grab(h: Bridge, pa: &V, empty: bool) -> R<Vec<String>> {
    need(
        empty
            && pa["m_ProgramMask"].as_u64().unwrap_or(0) == 0
            && text(&pa["m_UseName"]).is_empty(),
        "unexpected GrabPass programs",
    )?;
    need(
        !pa.as_object().into_iter().flatten().any(|(_, v)| {
            ["m_SubPrograms", "m_PlayerSubPrograms"]
                .iter()
                .any(|k| !list(&v[k]).is_empty())
        }),
        "unexpected GrabPass stage",
    )?;
    let n = pa
        .get("m_TextureName")
        .map_or(Some(""), V::as_str)
        .ok_or("invalid GrabPass texture")?;
    let mut out = vec!["  GrabPass {".into()];
    if !n.is_empty() {
        need(ident(n), format!("invalid resource name: {n}"))?;
        out.push(format!("   {}", json!(n)))
    }
    let tags = |x: &V| h.call("tags", x.get("m_Tags").unwrap_or(&json!({})));
    let a = tags(pa)?;
    let b = tags(&pa["m_State"])?;
    need(
        text(&a).is_empty() || text(&b).is_empty() || a == b,
        "conflicting GrabPass tags",
    )?;
    if let Some(t) = [text(&a), text(&b)].into_iter().find(|t| !t.is_empty()) {
        out.push(format!("   {t}"))
    }
    out.push("  }".into());
    Ok(out)
}
fn fog(s: &V) -> bool {
    if s.get("fogMode").is_none() || s["fogMode"] == 0 {
        return true;
    }
    let valid = |v: &V, k: &str| matches!(text(&v["name"]), "" | "<noninit>") || v["name"] == k;
    let zero = |v: &V, k: &str| valid(v, k) && v["val"].as_f64().unwrap_or(0.) == 0.;
    s["fogMode"] == -1
        && [
            ("fogStart", "unity_FogStart"),
            ("fogEnd", "unity_FogEnd"),
            ("fogDensity", "unity_FogDensity"),
        ]
        .iter()
        .all(|(k, n)| zero(&s[*k], n))
        && valid(&s["fogColor"], "unity_FogColor")
        && ["x", "y", "z", "w"]
            .iter()
            .all(|k| zero(&s["fogColor"][*k], ""))
}
fn val(v: &V, d: usize, table: &[&str]) -> R<String> {
    let n = text(&v["name"]);
    if !matches!(n, "" | "<noninit>") {
        need(ident(n), format!("invalid resource name: {n}"))?;
        return Ok(format!("[{n}]"));
    }
    let x = v
        .get("val")
        .map_or(Some(d as f64), V::as_f64)
        .ok_or("invalid stencil value")?;
    need(x.fract() == 0., "invalid stencil value")?;
    if table.is_empty() {
        need((0.0..=255.0).contains(&x), "invalid stencil mask/reference")?;
        return Ok((x as usize).to_string());
    }
    table
        .get(x as usize)
        .filter(|s| x >= 0. && !s.is_empty())
        .map(|s| s.to_string())
        .ok_or_else(|| "invalid stencil enum".into())
}
pub(crate) fn stencil(s: &V) -> R<V> {
    need(fog(s), "explicit fog state")?;
    let mut out = vec!["Stencil {".to_owned()];
    let mut changed = false;
    for (k, label, d) in [
        ("stencilRef", "Ref", 0),
        ("stencilReadMask", "ReadMask", 255),
        ("stencilWriteMask", "WriteMask", 255),
    ] {
        let v = val(&s[k], d, &[])?;
        changed |= v != d.to_string();
        out.push(format!(" {label} {v}"))
    }
    let ops = &[
        "Keep", "Zero", "Replace", "IncrSat", "DecrSat", "Invert", "IncrWrap", "DecrWrap",
    ][..];
    let cmp = &[
        "", "Never", "Less", "Equal", "LEqual", "Greater", "NotEqual", "GEqual", "Always",
    ][..];
    let mut rows = vec![];
    for suffix in ["", "Front", "Back"] {
        for (k, label, d, table) in [
            ("comp", "Comp", 8, cmp),
            ("pass", "Pass", 0, ops),
            ("fail", "Fail", 0, ops),
            ("zFail", "ZFail", 0, ops),
        ] {
            let x = val(&s[format!("stencilOp{suffix}")][k], d, table)?;
            rows.push((format!(" {label}{suffix} {x}"), x != table[d]));
        }
    }
    let common = rows[..4].iter().any(|r| r.1);
    let faces = rows[4..].iter().any(|r| r.1);
    if !common && !faces && !changed {
        return Ok(json!([]));
    }
    need(
        !(0..4).any(|i| rows[i].1 && (rows[i + 4].1 || rows[i + 8].1)),
        "ambiguous common and face stencil state",
    )?;
    for (i, (line, diff)) in rows.into_iter().enumerate() {
        if if common && faces {
            diff
        } else {
            (i >= 4) == faces
        } {
            out.push(line)
        }
    }
    out.push("}".into());
    Ok(json!(out))
}
