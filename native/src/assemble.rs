//! ShaderLab pass assembly and validation plans.
use crate::{
    export::{need, Shader},
    pipeline::*,
};
use serde_json::{json, Value as V};
use std::collections::BTreeSet;
pub(crate) fn strings(v: &V) -> Vec<String> {
    list(v).iter().map(|x| text(x).to_owned()).collect()
}
pub(crate) fn ident(s: &str) -> bool {
    !s.is_empty()
        && !s.as_bytes()[0].is_ascii_digit()
        && s.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
}
fn add_once(out: &mut Vec<V>, v: V) {
    if !out.contains(&v) {
        out.push(v)
    }
}
fn indent(out: &mut Vec<String>, lines: &V) {
    out.extend(strings(lines).iter().map(|x| format!("   {x}")))
}
fn record(si: usize, pi: usize, model: V, q: &str) -> V {
    json!({"subshader":si,"passIndex":pi,"model":model,"qualification":q})
}
impl Shader<'_> {
    pub(crate) fn assemble(&mut self) -> R<String> {
        let result = self.shader();
        self.project.host.call("release", &json!(self.key))?;
        result
    }
    fn shader(&mut self) -> R<String> {
        let h = self.project.host;
        self.diagnostic = json!({"phase":"metadata"});
        let parsed = self
            .md
            .get("m_ParsedForm")
            .ok_or("missing parsed shader")?
            .clone();
        need(list(&self.row["errors"]).is_empty(), "extraction error")?;
        let mut probe = false;
        if super::export::has_modern(&self.md) {
            let q = text(&self.vv[0]["modern_qualification"]);
            let valid = |q: &str| {
                q == "UNITY_2022_3_22F1_D3D11_DECLARATION_MATCH"
                    || flag(&self.project.opts["probe"])
                        && q == "UNITY_2022_3_D3D11_SCHEMA_MATCH_SOURCE_UNVALIDATED"
            };
            need(
                self.modern
                    && !list(&self.vv).is_empty()
                    && list(&self.vv)
                        .iter()
                        .all(|v| valid(text(&v["modern_qualification"]))),
                "modern PlayerSubPrograms mapping not qualified",
            )?;
            need(
                list(&self.vv)
                    .iter()
                    .all(|v| v["modern_qualification"] == q),
                "mixed modern source qualifications",
            )?;
            probe = q.ends_with("_UNVALIDATED");
            let mut rec = json!({"model":["MODERN_PLAYER_SUBPROGRAMS"],"qualification":q,"runtimeQualification":"NOT_RUN"});
            if probe {
                update(
                    &mut rec,
                    json!({"sourceUnityVersion":self.row["unity_version"],"sourceSemantics":"UNVALIDATED"}),
                )
            }
            self.models.push(rec);
        }
        self.vv = h.call("repair", &json!([parsed, self.vv]))?;
        h.call("prepare", &json!([self.key, parsed, self.vv, self.modern]))?;
        let deps = &parsed["m_Dependencies"];
        if !deps.is_null() && deps != &json!([]) {
            self.diagnostic = json!({"phase":"dependencies"});
            need(self.modern && !probe, "shader dependencies")?;
            need(deps.is_array(), "invalid ShaderLab dependencies")?;
            let mut seen = BTreeSet::new();
            for d in list(deps) {
                need(d.is_object(), "invalid ShaderLab dependency")?;
                let slot = text(&d["from"]);
                let target = text(&d["to"]);
                need(
                    ident(slot) && seen.insert(slot.to_ascii_lowercase()),
                    "invalid or duplicate ShaderLab dependency slot",
                )?;
                need(
                    !target.trim().is_empty() && !target.chars().any(|c| c < ' '),
                    "invalid dependency target",
                )?;
            }
        }
        self.diagnostic = json!({"phase":"fallback"});
        let fallback = match text(&parsed["m_FallbackName"]) {
            "" => "Off".to_string(),
            n => json!(self.resolve(n, "Fallback")?).to_string(),
        };
        self.diagnostic = json!({"phase":"properties"});
        let mut lines = vec![
            "// EXPERIMENTAL desktop reconstruction; verify in Unity. Not original source."
                .to_owned(),
        ];
        if probe {
            lines.push(format!(
                "// SOURCE SCHEMA PROBE ONLY: {}; semantics and runtime NOT qualified.",
                text(&self.row["unity_version"])
            ))
        }
        lines.extend([
            format!("Shader {}", json!(self.name)),
            " {".into(),
            " Properties {".into(),
        ]);
        for prop in parsed["m_PropInfo"]["m_Props"]
            .as_array()
            .ok_or("missing shader properties")?
        {
            let s = h.call("property", &json!([prop, self.modern]))?;
            need(!text(&s).starts_with("//"), "unsupported property")?;
            lines.push(format!("  {}", text(&s)));
        }
        lines.push(" }".into());
        let mut passed = 0;
        let stage_layouts = crate::stage::Layouts::new(&self.vv);
        for (si, sub) in list(&parsed["m_SubShaders"]).iter().enumerate() {
            lines.extend([
                " SubShader {".into(),
                format!("  {}", text(&h.call("tags", &sub["m_Tags"])?)),
                format!("  LOD {}", sub["m_LOD"]),
            ]);
            let passes = list(&sub["m_Passes"]);
            for (pi, pa) in passes.iter().enumerate() {
                self.diagnostic = json!({"phase":"pass","subshader":si,"passIndex":pi});
                let variants: Vec<_> = list(&self.vv)
                    .iter()
                    .filter(|v| v["subshader"] == si && v["pass"] == pi)
                    .collect();
                let use_name = text(&pa["m_UseName"]);
                match pa["m_Type"].as_i64().unwrap_or(0) {
                    2 => {
                        lines.extend(crate::render::grab(h, pa, variants.is_empty())?);
                        continue;
                    }
                    1 => {
                        need(
                            !use_name.is_empty()
                                && variants.is_empty()
                                && pa["m_ProgramMask"].as_u64().unwrap_or(0) == 0,
                            "unresolved UsePass",
                        )?;
                        lines.push(format!(
                            "  UsePass {}",
                            json!(self.resolve(use_name, "UsePass")?)
                        ));
                    }
                    0 if use_name.is_empty() => {
                        need(
                            variants.iter().all(|v| v["binding_status"] == "MATCHED"),
                            "unresolved variant",
                        )?;
                        let stages: BTreeSet<_> =
                            variants.iter().map(|v| text(&v["stage"])).collect();
                        need(
                            stages.iter().all(|s| {
                                matches!(
                                    *s,
                                    "progVertex"
                                        | "progFragment"
                                        | "progGeometry"
                                        | "progDomain"
                                        | "progHull"
                                )
                            }),
                            "extra GPU stage",
                        )?;
                        let local = variants.iter().any(|v| {
                            v["modern_keyword_flags"]
                                .as_object()
                                .is_some_and(|m| m.values().any(|v| v == 1))
                        });
                        self.diagnostic =
                            json!({"phase":"domain","subshader":si,"passIndex":pi,"stages":stages});
                        self.pass(
                            pa,
                            &stage_layouts,
                            si,
                            pi,
                            passes.len(),
                            probe,
                            local,
                            stages.contains("progGeometry"),
                            stages.contains("progHull") || stages.contains("progDomain"),
                            &mut lines,
                        )?;
                    }
                    _ => return Err("special pass".into()),
                }
                passed += 1;
            }
            lines.push(" }".into());
        }
        need(passed > 0, "no executable passes")?;
        for d in list(deps) {
            self.diagnostic = json!({"phase":"dependencies","slot":d["from"]});
            lines.push(format!(
                " Dependency {} = {}",
                d["from"],
                json!(self.resolve(text(&d["to"]), "Dependency")?)
            ));
        }
        lines.push(format!(" Fallback {fallback}\n}}\n"));
        Ok(lines.join("\n"))
    }
    #[allow(clippy::too_many_arguments)]
    fn pass(
        &mut self,
        pa: &V,
        stage_layouts: &crate::stage::Layouts,
        si: usize,
        pi: usize,
        count: usize,
        probe: bool,
        local: bool,
        geometry: bool,
        tess: bool,
        lines: &mut Vec<String>,
    ) -> R<()> {
        let h = self.project.host;
        let modern = self.modern;
        let mut domain = self.domain(si, pi, probe, geometry, tess)?;
        let reused: Vec<_> = list(&domain["rows"])
            .iter()
            .filter(|r| flag(&r[2]))
            .map(|r| r[0].clone())
            .collect();
        if !reused.is_empty() {
            let count = list(&domain["rows"]).len();
            let rec = &mut domain["projection"][0];
            let left: Vec<_> = list(&rec["unmatchedKeywords"])
                .iter()
                .filter(|state| {
                    let mut ks = strings(state);
                    ks.sort();
                    !reused.contains(&json!(ks))
                })
                .cloned()
                .collect();
            if left.is_empty() {
                rec.as_object_mut()
                    .ok_or("missing projection")?
                    .shift_remove("missingStage");
            }
            let before = rec["qualification"].clone();
            update(
                rec,
                json!({"combinedCount":count,"projectionBeforeReuse":before,"qualification":"INFERRED_ORL_VERTEXLIGHT_REUSE","reusedVertexCount":reused.len(),"reusedVertexKeywords":reused,"unmatchedKeywords":left}),
            );
        }
        let rows = list(&domain["rows"]);
        let n = rows.len();
        need(n > 0, "empty keyword domain")?;
        let projection = &domain["projection"][0];
        let inferred = !projection.is_null();
        if inferred {
            self.models.push(merge(json!({"subshader":si,"passIndex":pi,"model":["INFERRED_STAGE_PAIRING"],"signatureCheck":"PASS"}),projection.clone()))
        }
        if modern && local {
            self.models.push(record(
                si,
                pi,
                json!(["MODERN_LOCAL_KEYWORD_FLAGS"]),
                if probe {
                    "SOURCE_KEYWORD_FLAGS_UNVALIDATED"
                } else {
                    "UNITY_2022_3_22F1_D3D11_KEYWORD_SPACE"
                },
            ))
        }
        if !list(&domain["linked"]).is_empty() {
            self.models.push(merge(
                record(
                    si,
                    pi,
                    json!(["CO_OCCURRING_KEYWORDS"]),
                    "OBSERVED_TOGETHER_ONLY",
                ),
                json!({"groups":domain["linked"]}),
            ))
        }
        let groups = list(&domain["groups"]);
        let native: Vec<_> = groups
            .iter()
            .map(|g| text(&g[0]))
            .filter(|s| s.starts_with("native:"))
            .collect();
        if !native.is_empty() {
            self.models.push(merge(
                record(
                    si,
                    pi,
                    json!(native),
                    if flag(&self.project.opts["compatibility"]) {
                        "UNVERIFIED_TARGET_PRAGMA_EXPANSION"
                    } else {
                        "UNITY_2022_3_22F1_D3D11_BUILTIN_EDITOR_INVENTORY"
                    },
                ),
                json!({"observedCount":n}),
            ))
        }
        let missing = list(&domain["missing"]);
        if !missing.is_empty() {
            let mut rec = json!({"subshader":si,"passIndex":pi,"observedCount":n,"declaredCount":n+missing.len(),"missingKeywords":missing});
            if projection.get("missingStage").is_some() {
                update(
                    &mut rec,
                    json!({"missingStage":projection["missingStage"],"unmatchedKeywords":projection["unmatchedKeywords"]}),
                )
            }
            if missing.len() > 4096 {
                update(
                    &mut rec,
                    json!({"missingCount":missing.len(),"missingSha256":digest(&serde_json::to_vec(missing).map_err(err)?),"missingKeywords":&missing[..128],"missingKeywordsTruncated":true}),
                )
            }
            self.sparse.push(rec)
        }
        let dyns = strings(&domain["dynamic"]);
        let procedural = dyns.iter().any(|x| x == "PROCEDURAL_INSTANCING_ON")
            || rows
                .iter()
                .any(|r| list(&r[0]).contains(&json!("PROCEDURAL_INSTANCING_ON")));
        let mut layouts = BTreeSet::<String>::new();
        let mut evidence = vec![];
        let (mut fp64, mut dither, mut inst, mut unsafe_remap) = (false, false, false, false);
        let (mut plans, mut selectors, mut sections, mut blocks) = (vec![], vec![], vec![], vec![]);
        let mut reused = false;
        for (i, r) in rows.iter().enumerate() {
            let keys = strings(&r[0]);
            let idx = &r[1];
            let b = self.branch(
                si,
                pi,
                pa,
                r,
                stage_layouts,
                geometry,
                tess,
                procedural,
                probe,
            )?;
            for rec in list(&b["models"]) {
                add_once(&mut self.models, rec.clone())
            }
            fp64 |= flag(&b["fp64"]);
            dither |= flag(&b["dither"]);
            inst |= flag(&b["instancing"]);
            unsafe_remap |= flag(&b["unsafe"]);
            layouts.extend(strings(&b["layouts"]));
            evidence.extend_from_slice(list(&b["evidence"]));
            let marker = if n > 1 {
                format!(
                    "facs_validation_branch_{}",
                    &digest(format!("{si}:{pi}:{}", keys.join(",")).as_bytes())[..20]
                )
            } else {
                String::new()
            };
            let active: Vec<_> = keys.iter().filter(|k| dyns.contains(k)).collect();
            let mut item = json!({"observed":keys,"keywords":active,"marker":marker});
            if flag(&r[2]) {
                reused = true;
                item["reusedVertexWithout"] = json!("VERTEXLIGHT_ON")
            }
            if inferred {
                item["inferredPair"] = json!(true)
            }
            let mut stage_keys = vec![];
            for id in list(idx) {
                let v = &self.vv[id.as_u64().ok_or("invalid variant index")? as usize];
                let field = match text(&v["stage"]) {
                    "progVertex" => "vertexSha256",
                    "progFragment" => "fragmentSha256",
                    "progHull" => "hullSha256",
                    "progDomain" => "domainSha256",
                    "progGeometry" => "geometrySha256",
                    _ => return Err("invalid stage".into()),
                };
                item[field] = v["candidates"][0]["sha256"].clone();
                if modern {
                    let mut ks = strings(&v["keywords_from_pass"]);
                    ks.sort();
                    stage_keys.push(ks)
                }
            }
            if modern {
                item["stageKeywords"] = json!(stage_keys)
            }
            plans.push(item);
            let mark = if n > 1 {
                selectors.push(format!(
                    "{}{}",
                    if i == 0 { "#if " } else { "#elif " },
                    text(&r[3])
                ));
                vec![format!("   static const uint {marker} = 0u;")]
            } else {
                vec![]
            };
            let decls = strings(&b["declarations"]);
            let code = strings(&b["code"]);
            let m = code.len();
            if (!missing.is_empty() || modern)
                && !geometry
                && !tess
                && !procedural
                && m >= 2
                && code[..m - 2].iter().all(|x| x.starts_with("#undef "))
                && code[m - 2..].iter().all(|x| !x.starts_with("#error "))
            {
                sections.push(json!([
                    mark,
                    decls,
                    &code[..m - 2],
                    &code[m - 2..m - 1],
                    &code[m - 1..]
                ]))
            }
            if n > 1 {
                blocks.push(selectors[i].clone())
            }
            blocks.extend(mark);
            blocks.extend(decls);
            blocks.extend(code)
        }

        let split: Vec<_> = layouts
            .iter()
            .filter(|s| matches!(s.as_str(), "FACSInstancingLOD" | "FACSInstancingInverse"))
            .collect();
        let uniform = layouts.contains("FACSInstancingPerDraw0Uniform");
        let mut model = |m| {
            self.models
                .push(record(si, pi, m, "UNVERIFIED_TARGET_INSTANCING_LAYOUT"))
        };
        if layouts.contains("FACSInstancingDualLOD") {
            need(split.is_empty() && !uniform, "mixed two-matrix LOD layout")?;
            model(json!(["DUAL_MATRIX_LOD"]))
        }
        if !split.is_empty() {
            need(
                !layouts.contains("FACSInstancingPerDraw0") && !procedural,
                "mixed split instancing layout",
            )?;
            model(json!(split))
        }
        if uniform {
            need(
                layouts.len() == split.len() + 1,
                "mixed uniform instancing layout",
            )?;
            model(json!(["UNIFORM_PERDRAW0"]))
        }
        if procedural {
            model(json!(["PROCEDURAL_INSTANCING_ORIGINAL_BODY"]))
        }
        if inst || procedural {
            self.diagnostic = json!({"phase":"instancing","subshader":si,"passIndex":pi,"instancingEvidence":evidence});
            need(
                groups.iter().any(|g| {
                    let choices = list(&g[1]);
                    let has = |v: V| choices.contains(&v);
                    g[0] == "global"
                        && has(json!([]))
                        && if procedural {
                            has(json!(["PROCEDURAL_INSTANCING_ON"]))
                                && (choices.len() == 2
                                    || choices.len() == 3 && has(json!(["INSTANCING_ON"])))
                        } else {
                            choices.len() == 2 && has(json!(["INSTANCING_ON"]))
                        }
                }),
                "instancing must be an independent global keyword pair",
            )?;
            need(
                !unsafe_remap,
                "instancing branch has implicit Unity matrix/lighting remap",
            )?
        }
        let st = &pa["m_State"];
        let name = text(&st["m_Name"]);
        let mut plan =
            json!({"subshader":si,"passIndex":pi,"passCount":count,"name":name,"variants":plans});
        if inferred {
            plan["pairing"] = if reused || projection.get("missingStage").is_some() {
                projection["qualification"].clone()
            } else {
                json!("INFERRED_SHARED_STAGE_PROJECTION")
            };
            plan["originalFullPairsVerified"] = json!(false)
        }
        self.plans.push(plan);
        self.diagnostic = json!({"phase":"render_state","subshader":si,"passIndex":pi});
        need(
            !flag(&st["rtSeparateBlend"]) && st["rtSeparateBlend"].as_i64().unwrap_or(0) == 0,
            "MRT separate blend",
        )?;
        let stencil = crate::render::stencil(st)?;
        lines.push("  Pass {".into());
        if !name.is_empty() {
            lines.push(format!("   Name {}", json!(name)))
        }
        lines.push(format!(
            "   {}",
            text(&h.call("tags", st.get("m_Tags").unwrap_or(&json!({})))?)
        ));
        indent(lines, &h.call("state", st)?);
        indent(lines, &stencil);
        indent(
            lines,
            &json!([
                "HLSLPROGRAM",
                "#pragma only_renderers d3d11",
                "#pragma target 5.0"
            ]),
        );
        if fp64 {
            lines.push("   #pragma skip_optimizations d3d11".into())
        }
        indent(
            lines,
            &json!(["#pragma vertex FACSVert", "#pragma fragment FACSFrag"]),
        );
        if geometry {
            lines.push("   #pragma geometry FACSGeom".into())
        }
        if tess {
            indent(
                lines,
                &json!([
                    "#pragma hull FACSHull",
                    "#pragma domain FACSDomain",
                    "#pragma require tessellation tesshw"
                ]),
            )
        }
        let mut pragmas = strings(&domain["pragmas"]);
        if procedural {
            let p = pragmas
                .iter_mut()
                .find(|p| {
                    p.starts_with("#pragma multi_compile ")
                        && p.split_whitespace()
                            .any(|x| x == "PROCEDURAL_INSTANCING_ON")
                })
                .ok_or("unexpected procedural instancing directive")?;
            let tokens: BTreeSet<_> = p.split_whitespace().skip(2).collect();
            let skip = !tokens.contains("INSTANCING_ON");
            need(
                tokens.contains("_") && tokens.len() == if skip { 2 } else { 3 },
                "unexpected procedural instancing directive",
            )?;
            *p = "#pragma multi_compile_instancing".into();
            pragmas.push("#pragma instancing_options procedural:FACSProceduralSetup".into());
            if skip {
                pragmas.push("#pragma skip_variants INSTANCING_ON".into())
            }
        } else if inst {
            let mut matches = pragmas
                .iter_mut()
                .filter(|p| p.as_str() == "#pragma multi_compile _ INSTANCING_ON");
            *matches.next().ok_or("unexpected instancing directive")? =
                "#pragma multi_compile_instancing".into();
            need(matches.next().is_none(), "unexpected instancing directive")?;
        }
        if uniform || !split.is_empty() {
            pragmas.push("#pragma instancing_options assumeuniformscaling".into())
        }
        indent(lines, &json!(pragmas));
        indent(lines, &domain["fog"]);
        if dither {
            lines.push("   #define unity_DitherMask facs_unused_legacy_dither_mask".into())
        }
        lines.push("   #include \"UnityCG.cginc\"".into());
        if dither {
            lines.push("   #undef unity_DitherMask".into())
        }
        if procedural {
            lines.extend([
                "#if defined(UNITY_PROCEDURAL_INSTANCING_ENABLED)".into(),
                "void FACSProceduralSetup() {}".into(),
                "#endif".into(),
            ])
        }
        if n > 1 {
            blocks.extend([
                "#else".into(),
                "#error FACS unexpected keyword combination".into(),
                "#endif".into(),
            ]);
            if sections.len() == n
                && !selectors
                    .iter()
                    .any(|s| s.contains("SHADERREFORGE_INTERNAL_VARIANT_"))
            {
                let factored = h.call("factor", &json!([selectors, sections]))?;
                if !list(&factored).is_empty() {
                    blocks = strings(&factored)
                }
            }
        }
        lines.extend(blocks);
        lines.extend(["   ENDHLSL".into(), "  }".into()]);
        Ok(())
    }
}
