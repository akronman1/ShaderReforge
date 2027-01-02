//! Unity 2022.3.22f1 Win64/D3D11. Editor resources are excluded from
//! recovery but must never qualify a runtime dependency.
use serde_json::{json, Value};
use std::collections::{BTreeSet, HashMap};
use std::sync::OnceLock;

struct Catalog {
    known: BTreeSet<String>,
    runtime: Value,
}

fn catalog() -> &'static Catalog {
    static CATALOG: OnceLock<Catalog> = OnceLock::new();
    CATALOG.get_or_init(|| {
        let groups: HashMap<String, Vec<String>> = serde_json::from_str(include_str!(
            "../../Assets/ShaderReforge/Core/unity_builtins.json"
        )).expect("invalid embedded Unity shader catalog");
        let mut known = BTreeSet::new();
        for group in ["BUILTIN_EXTRA", "DEFAULT_RESOURCES", "PARTICLE_ALIASES"] {
            known.extend(groups[group].iter().cloned());
        }
        let runtime = json!(known);
        known.extend(groups["EDITOR_RESOURCES"].iter().cloned());
        Catalog { known, runtime }
    })
}

pub(crate) fn runtime() -> &'static Value {
    &catalog().runtime
}

// Explicit object/name selections are resolved by the two-pass reader
// before applying automatic exclusions.
pub(crate) fn reason(name: &str, options: &Value) -> Option<&'static str> {
    if options["include_known"] != true && catalog().known.contains(name) {
        return Some("KNOWN_BUILTIN_NAME");
    }
    if options["include_postprocessing"] != true && name.starts_with("Hidden/PostProcessing/") {
        return Some("KNOWN_POSTPROCESSING_NAMESPACE");
    }
    None
}
