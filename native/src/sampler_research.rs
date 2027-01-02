//! Inline samplers from the exact program's RDEF and Unity state codes.
use crate::{
    export::need,
    gpu_programs::chunk_spans,
    pipeline::{digest, err, list, R},
};
use serde_json::{json, Value as V};
use std::{
    collections::{HashMap, HashSet},
    path::Path,
    sync::LazyLock,
};

const SOURCE: &str = "2019.4.31f1";
const FIXTURE: &str = "4ec489da893f086a21ad2a10d0e2796bb7c497a327246e1cf7218be92843e176";
const FILTER: [&str; 3] = ["Point", "Linear", "Trilinear"];
const WRAP: [&str; 4] = ["Repeat", "Clamp", "Mirror", "MirrorOnce"];
const ANISO: [&str; 5] = ["", "_Aniso2", "_Aniso4", "_Aniso8", "_Aniso16"];

// No bit masking: mixed axes and comparison modes are not qualified.
static MODES: LazyLock<HashMap<u64, String>> = LazyLock::new(|| {
    let mut modes = HashMap::new();
    for (f, filter) in FILTER.iter().enumerate() {
        for (w, wrap) in WRAP.iter().enumerate() {
            for (a, aniso) in ANISO.iter().enumerate() {
                modes.insert(
                    (f + 84 * w + 512 * a) as u64,
                    format!("{filter}_{wrap}{aniso}"),
                );
            }
        }
    }
    modes
});

static CALIBRATION: LazyLock<R<V>> = LazyLock::new(|| {
    let data: V = serde_json::from_str(include_str!(
        "../../Assets/ShaderReforge/Core/data/unity-2019-inline-samplers.json"
    ))
    .map_err(err)?;
    let mut mapping = json!({});
    for (&code, mode) in MODES.iter().filter(|(k, _)| **k < 512) {
        mapping[code.to_string()] = json!(mode.to_ascii_lowercase());
    }
    need(
        data == json!({"version":SOURCE,"inputSha256":FIXTURE,"mapping":mapping}),
        "Packaged Unity 2019 inline sampler calibration differs from the verified mapping",
    )?;
    Ok(data)
});

pub(crate) fn validate_calibration(shaders: &V) -> R<()> {
    if list(shaders).iter().any(|s| s["unity_version"] == SOURCE) {
        CALIBRATION.as_ref().map_err(Clone::clone)?;
    }
    Ok(())
}

fn word(bytes: &[u8], at: usize) -> u32 {
    u32::from_le_bytes(bytes[at..at + 4].try_into().unwrap())
}
fn rdef(blob: &[u8]) -> R<HashMap<u32, &str>> {
    let (_, spans) = chunk_spans(blob).ok_or("invalid sampler DXBC")?;
    let mut found = HashMap::new();
    for (start, end) in spans {
        if &blob[start..start + 4] != b"RDEF" {
            continue;
        }
        let data = &blob[start + 8..end];
        need(data.len() >= 28, "short RDEF")?;
        if !matches!(word(data, 16) & 0xffff, 0x400 | 0x401 | 0x500) {
            continue;
        }
        let n = word(data, 8) as usize;
        let off = word(data, 12) as usize;
        need(
            n <= 4096 && off >= 28 && off + n * 32 <= data.len(),
            "invalid RDEF resource table",
        )?;
        for entry in data[off..off + n * 32].chunks_exact(32) {
            if word(entry, 4) != 3 || word(entry, 24) != 1 {
                continue;
            }
            let tail = data
                .get(word(entry, 0) as usize..)
                .ok_or("RDEF name offset out of range")?;
            let len = tail
                .iter()
                .position(|&b| b == 0)
                .ok_or("unterminated RDEF sampler name")?;
            need(tail[..len].is_ascii(), "invalid RDEF sampler name")?;
            let name = std::str::from_utf8(&tail[..len]).map_err(err)?;
            need(
                found.insert(word(entry, 20), name).is_none(),
                "duplicate RDEF sampler slot",
            )?;
        }
    }
    Ok(found)
}

fn agrees(name: &str, mode: &str) -> bool {
    let Some(s) = name
        .get(8..)
        .filter(|_| name[..8].eq_ignore_ascii_case("sampler_"))
    else {
        return false;
    };
    let suffix = match s.split_once('_') {
        Some((digits, rest))
            if !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()) =>
        {
            rest
        }
        _ => s,
    };
    suffix.eq_ignore_ascii_case(mode)
}

pub(crate) fn inline(
    path: &Path,
    expected: &str,
    states: &V,
    bindings: &V,
    version: &V,
    modern: bool,
) -> R<V> {
    let bytes = std::fs::read(path).map_err(err)?;
    need(digest(&bytes) == expected, "sampler DXBC hash mismatch")?;
    let names = rdef(&bytes)?;
    let mut used: HashSet<u64> = list(&bindings["m_TextureParams"])
        .iter()
        .filter_map(|t| t["m_SamplerIndex"].as_u64())
        .collect();
    let calibration = if version == SOURCE {
        Some(CALIBRATION.as_ref().map_err(Clone::clone)?)
    } else {
        None
    };
    let mut slots = json!({});
    for state in list(states) {
        let slot = state["bindPoint"]
            .as_u64()
            .filter(|s| *s < 16 && used.insert(*s))
            .ok_or("ambiguous inline sampler slot")?;
        let name = names.get(&(slot as u32)).copied().unwrap_or("");
        let code = state["sampler"].as_u64();
        let symbol = if modern {
            let mode = code.and_then(|c| MODES.get(&c)).ok_or_else(|| {
                format!("unknown inline sampler s{slot} state {}", state["sampler"])
            })?;
            need(
                name.is_empty() || agrees(name, mode),
                "modern sampler contradicts same-program RDEF",
            )?;
            format!("sampler_{slot}_{mode}")
        } else if code == Some(84) && agrees(name, "point_clamp") {
            format!("facs_inline_point_clamp_s{slot}")
        } else if let (Some(cal), Some(c @ (85 | 86))) = (calibration, code) {
            let mode = cal["mapping"][c.to_string()]
                .as_str()
                .ok_or("invalid calibrated sampler mode")?;
            need(
                name.is_empty() || agrees(name, mode),
                "calibrated sampler contradicts same-program RDEF",
            )?;
            format!("facs_inline_{mode}_s{slot}")
        } else {
            continue;
        };
        slots[slot.to_string()] = json!(symbol);
    }
    Ok(json!({"slots":slots,"calibration":calibration.map(|_|FIXTURE)}))
}
