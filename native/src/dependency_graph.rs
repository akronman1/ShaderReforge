//! Resolve published shader names and qualify references to Unity's built-ins.
//! The coordinator in export.rs owns the active dependency stack and build order.
use crate::{export::need, pipeline::*};
use serde_json::{json, Value as V};
use std::collections::{BTreeMap, HashMap, HashSet};

pub fn names(namespace: &str, catalog: &V, folded: &V) -> R<V> {
    let legacy = namespace.starts_with("FACS/Recovered/");
    let mut counts = HashMap::<&str, usize>::new();
    let mut used = HashSet::new();
    let mut sorted = BTreeMap::new();
    for (i, s) in list(catalog).iter().enumerate() {
        let key = s["folder"].as_str().ok_or("missing shader object folder")?;
        let name = s["name"].as_str().ok_or("missing shader name")?;
        // Windows host supplies Unicode case folding. Suffixes are ASCII and
        // must also avoid collisions with every name that has not been emitted yet.
        let cmp = if legacy {
            name
        } else {
            folded[i].as_str().ok_or("missing folded shader name")?
        };
        *counts.entry(cmp).or_default() += 1;
        used.insert(cmp.to_owned());
        need(
            sorted.insert(key, (name, cmp)).is_none(),
            format!("duplicate shader object folder {key}"),
        )?;
    }
    let mut out = json!({});
    for (key, (n, cmp)) in sorted {
        let mut name = format!("{namespace}/{n}");
        if counts[cmp] > 1 {
            let mut suffix = format!(
                "{}{}",
                if legacy { "__FACS_" } else { "__" },
                &digest(key.as_bytes())[..16]
            );
            while !used.insert(format!("{cmp}{suffix}")) {
                suffix.push('_')
            }
            name += &suffix;
        }
        out[key] = json!(name);
    }
    Ok(out)
}

pub fn engine(n: &str) -> bool {
    matches!(
        n,
        "Nature/Terrain/Diffuse"
            | "Nature/Terrain/Standard"
            | "Hidden/TerrainEngine/Details/Vertexlit"
            | "Hidden/TerrainEngine/Details/WavingDoublePass"
            | "Hidden/TerrainEngine/Details/BillboardWavingDoublePass"
            | "Hidden/TerrainEngine/BillboardTree"
            | "Hidden/Nature/Tree Creator Bark Rendertex"
            | "Hidden/Nature/Tree Creator Leaves Rendertex"
    ) || matches!(
        n.strip_prefix("Hidden/TerrainEngine/Splatmap/"),
        Some(
            "Diffuse-AddPass"
                | "Diffuse-Base"
                | "Standard-Base"
                | "Standard-AddPass"
                | "Diffuse-BaseGen"
                | "Standard-BaseGen"
        )
    )
}
pub fn builtin(
    reference: &str,
    kind: &str,
    target: &str,
    pass: &str,
    qualified: bool,
    sparse: bool,
    runtime: &V,
) -> R<V> {
    let alias = match target {
        "Diffuse" | "VertexLit" | "Transparent/Diffuse" | "Transparent/Cutout/Diffuse" => true,
        "Transparent/VertexLit" | "Transparent/Cutout/VertexLit" => qualified && kind == "Fallback",
        _ => false,
    };
    let mut resolved = if alias {
        format!("Legacy Shaders/{target}")
    } else {
        target.to_owned()
    };
    let special = engine(&resolved);
    let allowed = if special {
        qualified && sparse && matches!(kind, "Fallback" | "Dependency")
    } else {
        list(runtime).iter().any(|n| n == &resolved)
    };
    need(allowed, format!("unresolved {kind} shader {target}"))?;
    if !pass.is_empty() {
        need(
            resolved == "Standard" && pass == "DEFERRED",
            format!("unqualified builtin UsePass {reference}"),
        )?;
        resolved.push('/');
        resolved.push_str(pass);
    }
    Ok(
        json!({"kind":kind,"original":reference,"resolved":resolved,"source":if special{"research_engine_reference"}else{"unity_builtin_reference"}}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn duplicate_names_reserve_existing_suffixes() {
        let tail = &digest(b"one")[..16];
        let collision = format!("Example__{tail}");
        let catalog = json!([{"folder":"two","name":"EXAMPLE"},{"folder":"one","name":"Example"},{"folder":"three","name":collision}]);
        let folded = json!(["example", "example", collision.to_lowercase()]);
        let n = names("Recovered/a", &catalog, &folded).unwrap();
        assert_eq!(n["one"], format!("Recovered/a/{collision}_"));
        assert_eq!(n["three"], format!("Recovered/a/{collision}"));
        assert_eq!(
            names("FACS/Recovered/a", &catalog, &folded).unwrap()["one"],
            "FACS/Recovered/a/Example"
        );
    }
    #[test]
    fn engine_only_edges_require_qualification() {
        let n = "Nature/Terrain/Standard";
        for (modern, sparse) in [(true, false), (false, true), (false, false)] {
            assert!(builtin(n, "Dependency", n, "", modern, sparse, &json!([n])).is_err());
        }
        assert_eq!(
            builtin(n, "Dependency", n, "", true, true, &json!([])).unwrap()["source"],
            "research_engine_reference"
        );
        assert!(builtin(
            "Standard/BAD",
            "UsePass",
            "Standard",
            "BAD",
            true,
            true,
            &json!(["Standard"])
        )
        .is_err());
    }
}
