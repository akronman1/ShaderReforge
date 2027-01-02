//! Validate stage interfaces against the original DXBC before pairing.
use crate::{
    export::{need, reference, Shader},
    pipeline::*,
};
use serde_json::{json, Value as V};
use std::collections::{HashMap, HashSet};
fn sem(v: &V) -> (String, u64) {
    (
        text(&v["semantic"]).to_uppercase(),
        v["index"].as_u64().unwrap_or(0),
    )
}
fn mask(v: &V) -> u64 {
    v["mask"].as_u64().unwrap_or(0)
}
fn check(a: &V, b: &V, raster: bool, geometry: bool, allow: bool, projection: bool) -> R<()> {
    let out = &a["output"];
    let input = &b["input"];
    if geometry {
        need(
            out.is_array() && (!list(out).is_empty() || allow && !raster) && input.is_array(),
            "geometry link missing signatures",
        )?
    } else {
        need(
            out.is_array() && input.is_array(),
            "tessellation missing signature",
        )?
    }
    let mut table = HashMap::new();
    let mut seen = HashSet::new();
    for p in list(out) {
        need(
            table.insert(sem(p), p).is_none()
                && (!geometry || p["stream"].as_u64().unwrap_or(0) == 0),
            if geometry {
                "geometry link duplicate/multistream output"
            } else {
                "duplicate tessellation producer semantic"
            },
        )?
    }
    for v in list(input) {
        let k = sem(v);
        let n = k.0.as_str();
        if projection {
            need(
                seen.insert(k.clone()),
                "duplicate projection consumer semantic",
            )?
        }
        if raster
            && (matches!(n, "SV_ISFRONTFACE" | "SV_SAMPLEINDEX" | "SV_COVERAGE")
                || !geometry && n == "SV_PRIMITIVEID")
            || !raster
                && text(&b["profile"]).starts_with("gs_")
                && matches!(n, "SV_PRIMITIVEID" | "SV_GSINSTANCEID")
        {
            continue;
        }
        let label = if geometry { "geometry" } else { "tessellation" };
        need(
            table.get(&k).is_some_and(|p| {
                p["component_type"] == v["component_type"]
                    && mask(p).count_ones() >= mask(v).count_ones()
            }),
            format!("{label} incompatible semantic ('{n}', {})", k.1),
        )?;
        if projection {
            need(
                mask(v) > 0 && mask(table[&k]) & mask(v) == mask(v),
                format!("projection incompatible semantic mask ('{n}', {})", k.1),
            )?
        }
    }
    Ok(())
}
fn ids(a: &V) -> Vec<V> {
    list(a)
        .iter()
        .filter(|v| sem(v).0 == "SV_INSTANCEID")
        .map(|v| {
            json!([
                v["index"],
                v["system_value"],
                v["component_type"],
                v["register"],
                v["mask"]
            ])
        })
        .collect()
}
fn valid(ids: &[V], system: usize) -> bool {
    ids.len() == 1 && ids[0][0] == 0 && ids[0][1] == system && ids[0][2] == 1 && ids[0][4] == 1
}
impl Shader<'_> {
    fn interface(&self, key: &str, msg: &str) -> R<V> {
        let info = &self.project.report["unique_programs"][key];
        let path = reference(&self.project.root, &info["file"]).map_err(|_| msg)?;
        self.project.host.call("interface", &json!([path, key]))
    }
    pub fn domain(&self, si: usize, pi: usize, probe: bool, geometry: bool, tess: bool) -> R<V> {
        let h = self.project.host;
        let mut args = json!([self.key, si, pi, self.modern, probe]);
        if self.modern && !geometry && !tess {
            let pairs = h.call("pairs", &args)?;
            let mut cache = HashMap::new();
            let mut check_pair = |pair: &V| -> R<()> {
                let (a, b) = (text(&pair[0]), text(&pair[1]));
                for key in [a, b] {
                    if !cache.contains_key(key) {
                        cache.insert(
                            key.to_owned(),
                            self.interface(key, "projection DXBC unavailable")?,
                        );
                    }
                }
                let (v, f) = (&cache[a], &cache[b]);
                need(
                    text(&v["profile"]).starts_with("vs_")
                        && text(&f["profile"]).starts_with("ps_"),
                    "projection stage profile mismatch",
                )?;
                check(v, f, true, false, false, true)
            };
            for pair in list(&pairs["required"]) {
                check_pair(pair)?
            }
            let mut accepted = vec![];
            for pair in list(&pairs["optional"]) {
                if check_pair(&pair[1]).is_ok() {
                    accepted.push(&pair[0])
                }
            }
            push(&mut args, json!(accepted));
        }
        h.call("domain", &args)
    }
    pub fn link(
        &self,
        stages: &[&V],
        hashes: &[&str],
        geometry: bool,
        tess: bool,
        inst: bool,
        unusual: bool,
    ) -> R<V> {
        let mut irs = vec![];
        for key in hashes {
            if geometry && !tess {
                need(
                    self.project.report["unique_programs"][key]["format"] == "DXBC",
                    "geometry link missing DXBC",
                )?
            }
            irs.push(self.interface(
                key,
                if tess {
                    "tessellation DXBC missing"
                } else if geometry {
                    "geometry link missing DXBC"
                } else {
                    "empty stage DXBC unavailable"
                },
            )?)
        }
        need(
            irs.len() == 2 + geometry as usize + 2 * tess as usize,
            "invalid stage count",
        )?;
        let (v, p) = (&irs[0], &irs[1]);
        let mut result = json!({"models":[]});
        let h = self.project.host;
        if tess {
            let (hs, ds) = (&irs[2], &irs[3]);
            check(v, hs, false, false, false, false)?;
            check(hs, ds, false, false, false, false)?;
            if geometry {
                check(ds, &irs[4], false, false, false, false)?;
                check(&irs[4], p, true, false, false, false)?
            } else {
                check(ds, p, true, false, false, false)?
            }
            let mut model = json!(["TRIANGULAR_TESSELLATION"]);
            if inst {
                need(
                    !geometry
                        && stages
                            .iter()
                            .zip(["progVertex", "progFragment", "progHull", "progDomain"])
                            .all(|(s, k)| {
                                s["stage"] == k
                                    && s["modern_qualification"]
                                        == "UNITY_2022_3_22F1_D3D11_DECLARATION_MATCH"
                                    && list(&s["keywords_from_pass"])
                                        .contains(&json!("INSTANCING_ON"))
                            }),
                    "tessellation instancing requires four qualified instance stages",
                )?;
                need(valid(&ids(&v["input"]), 8), "invalid vertex instance ID")?;
                let outputs = ids(&ds["output"]);
                need(
                    valid(&outputs, 0) && outputs == ids(&p["input"]),
                    "incompatible domain instance ID",
                )?;
                for s in &stages[2..] {
                    crate::stage::instance_matrices(s)?
                }
                push(&mut model, json!("TESSELLATION_INSTANCING"))
            }
            let funcs = h.call(
                "tess",
                &json!([hs["path"], hashes[2], ds["path"], hashes[3]]),
            )?;
            need(
                funcs[0] == funcs[1],
                "tessellation patch constant interface mismatch",
            )?;
            result["progHull"] = funcs[2].clone();
            result["progDomain"] = funcs[3].clone();
            push(&mut result["models"], model);
            return Ok(result);
        }
        let gs_check = |allow: bool| -> R<()> {
            let g = &irs[2];
            for (ir, pre) in [(v, "vs_"), (p, "ps_"), (g, "gs_")] {
                need(
                    text(&ir["profile"]).starts_with(pre),
                    "geometry link stage profile mismatch",
                )?
            }
            check(v, g, false, true, allow, false)?;
            if !allow || g["output"] != json!([]) {
                check(g, p, true, true, allow, false)?
            }
            Ok(())
        };
        let mut inspect = unusual;
        if geometry {
            if let Err(e) = gs_check(false) {
                if e != "geometry link missing signatures" {
                    return Err(e);
                }
                inspect = true
            }
        }
        let mut allow = false;
        if inspect && geometry {
            let g = &irs[2];
            let inputs = list(&g["input"]);
            let system = flag(&v["ret"])
                && !inputs.is_empty()
                && inputs
                    .iter()
                    .all(|i| matches!(sem(i).0.as_str(), "SV_PRIMITIVEID" | "SV_GSINSTANCEID"));
            if system || g["output"] == json!([]) && flag(&g["empty"]) {
                if system {
                    result["progVertex"]=json!("// Original VS has empty signatures and returns immediately. Transport value is not read by GS.\nfloat4 main() : SV_Position { return float4(0,0,0,1); }\n")
                }
                result["progGeometry"] =
                    h.call("geometry", &json!([g["path"], hashes[2], system]))?;
                push(
                    &mut result["models"],
                    json!([if system {
                        "EMPTY_VS_SYSTEM_ONLY_GS_TRANSPORT"
                    } else {
                        "ORIGINAL_ZERO_EMISSION_GS"
                    }]),
                );
                allow = true;
            }
        } else if inspect && flag(&v["ret"]) && flag(&p["ret"]) {
            for k in ["progVertex", "progFragment"] {
                result[k]=json!("// Original DXBC is ret-only with empty signatures.\nvoid main() { return; }\n")
            }
            push(&mut result["models"], json!(["ORIGINAL_RET_ONLY_PASS"]));
        }
        if geometry {
            gs_check(allow)?
        }
        Ok(result)
    }
}
