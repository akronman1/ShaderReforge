//! Project staging, dependency ordering, validation records and publication.
use crate::pipeline::*;
use rayon::prelude::*;
use serde_json::{json, Value as V};
use std::{
    collections::{HashMap, HashSet},
    fs,
    path::{Path, PathBuf},
    sync::Mutex,
};
pub(crate) fn need(ok: bool, msg: impl Into<String>) -> R<()> {
    if ok {
        Ok(())
    } else {
        Err(msg.into())
    }
}
fn basename(key: &str) -> R<&str> {
    let name = Path::new(key)
        .file_name()
        .and_then(|s| s.to_str())
        .ok_or("invalid shader export folder")?;
    need(
        !name.contains([':', '/', '\\']) && !name.trim_end_matches(['.', ' ']).is_empty(),
        "invalid shader export folder",
    )?;
    Ok(name)
}
pub(crate) fn reference(root: &Path, file: &V) -> R<PathBuf> {
    let p = root.join(file.as_str().ok_or("missing shader file")?);
    need(
        p.is_file()
            && p.canonicalize()
                .map_err(err)?
                .starts_with(root.canonicalize().map_err(err)?),
        "shader file outside analysis",
    )?;
    Ok(p)
}
pub(crate) struct Project {
    pub host: Bridge,
    pub opts: V,
    pub root: PathBuf,
    pub stage: PathBuf,
    pub report: V,
    pub inventory: V,
    by_name: HashMap<String, Vec<String>>,
    by_key: HashMap<String, usize>,
    progress: Mutex<usize>,
}
#[derive(Default)]
struct Results {
    done: HashMap<String, V>,
    active: HashSet<String>,
    diagnostics: Vec<V>,
    defer: bool,
    waiting: bool,
}
pub(crate) struct Shader<'a> {
    pub project: &'a Project,
    pub key: &'a str,
    pub row: &'a V,
    pub md: V,
    pub vv: V,
    pub modern: bool,
    pub name: String,
    pub diagnostic: V,
    pub plans: Vec<V>,
    pub sparse: Vec<V>,
    pub models: Vec<V>,
    edges: Vec<V>,
    fallbacks: Vec<String>,
    results: &'a mut Results,
}
pub(crate) fn has_modern(md: &V) -> bool {
    list(&md["m_ParsedForm"]["m_SubShaders"])
        .iter()
        .flat_map(|s| list(&s["m_Passes"]))
        .any(|p| {
            p.as_object()
                .into_iter()
                .flatten()
                .any(|(_, v)| !list(&v["m_PlayerSubPrograms"]).is_empty())
        })
}
impl Project {
    fn progress(&self) -> R<()> {
        if flag(&self.opts["progress"]) {
            let mut n = self.progress.lock().map_err(err)?;
            *n += 1;
            self.host.call(
                "progress",
                &json!(format!("SR_EXPORT {} {}", *n, self.by_key.len())),
            )?;
        }
        Ok(())
    }
    fn previous(&self, key: &str) -> Option<&V> {
        self.inventory["existing"].get(key)
    }
    fn row(&self, key: &str) -> R<&V> {
        Ok(&self.report["shaders"][*self
            .by_key
            .get(key)
            .ok_or("dependency analysis unavailable")?])
    }
    fn previous_passes(&self, key: &str) -> R<V> {
        let existing = &self.inventory["existing"][key];
        need(
            existing[0]["original"] == self.row(key)?["name"],
            "published shader identity does not match the saved analysis",
        )?;
        let decl = self.host.call("existing", &existing[1])?;
        need(
            quoted_name(&existing[0]["shader"]) == decl[0],
            format!("published ShaderLab name changed: {}", text(&existing[1])),
        )?;
        Ok(decl[1].clone())
    }
    fn build(&self, key: &str, results: &mut Results) -> R<()> {
        if results.done.contains_key(key) {
            return Ok(());
        }
        if let Some(existing) = self.previous(key) {
            self.previous_passes(key)?;
            results.done.insert(key.into(), existing[0].clone());
            return Ok(());
        }
        let row = self.row(key)?;
        let dir = self.stage.join(basename(key)?);
        fs::create_dir_all(&dir).map_err(err)?;
        let md = read(&self.root.join(key).join("metadata.json"))?;
        let modern = flag(&self.opts["modern"]) && has_modern(&md);
        results.active.insert(key.into());
        let mut s = Shader {
            project: self,
            key,
            row,
            md,
            vv: V::Null,
            modern,
            name: text(&self.inventory["names"][key]).into(),
            diagnostic: json!({}),
            plans: vec![],
            sparse: vec![],
            models: vec![],
            edges: vec![],
            fallbacks: vec![],
            results,
        };
        let mut item = json!({"original":row["name"],"folder":basename(key)?});
        let result = (|| -> R<()> {
            if modern {
                let entries = read(&self.root.join(key).join("program_index.json"))?;
                s.vv = crate::binding_map::build(
                    &s.md,
                    list(&entries),
                    &self.root,
                    &row["unity_version"],
                    &row["build_target"],
                    flag(&self.opts["probe"]),
                )?;
                item["experimentalModern"] = json!(true);
            } else {
                s.vv = read(&self.root.join(key).join("variants.json"))?
            }
            let src = s.assemble()?;
            s.save(&dir, &mut item, src)
        })();
        s.results.active.remove(key);
        if s.results.waiting {
            return Ok(());
        }
        if let Err(e) = result {
            item["status"] = json!("BLOCKED");
            item["reason"] = json!(e);
            let mut diag = merge(
                json!({"folder":basename(key)?,"original":row["name"],"reason":e}),
                s.diagnostic.clone(),
            );
            let programs = if diag["sha256"].is_string() {
                vec![diag["sha256"].clone()]
            } else {
                list(&diag["programs"]).to_vec()
            };
            if !programs.is_empty() {
                let mut seen = HashSet::new();
                diag["programEvidence"] = V::Array(
                    programs
                        .iter()
                        .filter(|v| seen.insert(*v))
                        .map(|k| self.evidence(text(k)))
                        .collect(),
                );
            }
            s.results.diagnostics.push(diag);
        }
        if !s.edges.is_empty() {
            item["dependencies"] = json!(s.edges)
        }
        s.metadata(&dir, &item)?;
        write(&dir.join("Recovery.json"), &item)?;
        s.results.done.insert(key.into(), item);
        self.progress()
    }
    fn evidence(&self, sha: &str) -> V {
        let mut row = json!({"sha256":sha});
        let check = (|| -> R<()> {
            let info = &self.report["unique_programs"][sha];
            need(
                info["format"] == "DXBC" && info["file"].is_string(),
                "DXBC unavailable",
            )?;
            let p = reference(&self.root, &info["file"])?;
            need(file_sha(&p)? == sha, "diagnostic DXBC SHA-256 mismatch")?;
            let ir = self.host.call("inspect", &json!(p))?;
            for k in ["profile", "chunks", "signatures"] {
                row[k] = ir[k].clone()
            }
            let records: Vec<_> = list(&ir["instructions"])
                .iter()
                .filter(|i| {
                    matches!(
                        text(&i["name"]),
                        "dcl_global_flags"
                            | "dcl_index_range"
                            | "dcl_input"
                            | "dcl_input_sgv"
                            | "dcl_input_siv"
                            | "dcl_input_ps"
                            | "dcl_input_ps_sgv"
                            | "dcl_input_ps_siv"
                            | "dcl_output"
                            | "dcl_output_sgv"
                            | "dcl_output_siv"
                            | "dcl_resource"
                            | "dcl_sampler"
                            | "dcl_constant_buffer"
                            | "dcl_gs_input_primitive"
                            | "dcl_gs_output_primitive_topology"
                    )
                })
                .collect();
            row["declarations"] = json!(&records[..records.len().min(64)]);
            row["declarationsOmitted"] = json!(records.len().saturating_sub(64));
            Ok(())
        })();
        if let Err(e) = check {
            row["error"] = json!(e)
        }
        row
    }
    fn pass_ok(&self, key: &str, row: &V, pass: &str, partial: bool) -> R<bool> {
        let observed = row["status"] == "OBSERVED_ONLY_CANDIDATE";
        if !flag(&self.opts["sparse"])
            || !(observed && !flag(&self.opts["compatibility"])
                || !partial
                    && flag(&self.opts["modern"])
                    && flag(&row["experimentalModern"])
                    && row["status"] == "INFERRED_STAGE_CANDIDATE")
        {
            return Ok(false);
        }
        let dir = if let Some(prev) = self.previous(key) {
            path(&prev[1])?
                .parent()
                .ok_or("missing export directory")?
                .to_owned()
        } else {
            self.stage.join(basename(key)?)
        };
        let shader = dir.join("Recovered.shader");
        let file = dir.join("ValidationPlan.json");
        if !file.is_file() || !shader.is_file() {
            return Ok(false);
        }
        let plan = read(&file)?;
        if plan["shader"] != row["shader"]
            || !flag(
                &plan[if observed {
                    "observedOnly"
                } else {
                    "inferredStagePairing"
                }],
            )
            || plan["sourceSha256"] != file_sha(&shader)?
        {
            return Ok(false);
        }
        let matches: Vec<_> = list(&plan["passes"])
            .iter()
            .filter(|p| text(&p["name"]).to_uppercase() == pass)
            .collect();
        let [p] = matches.as_slice() else {
            return Ok(false);
        };
        let variants = list(&p["variants"]);
        if p.get("pairing").is_some()
            || variants.is_empty()
            || variants.iter().any(|v| flag(&v["inferredPair"]))
        {
            return Ok(false);
        }
        let coverage = dir.join("SparseCoverage.json");
        if flag(&plan["observedOnly"]) && !coverage.is_file() {
            return Ok(false);
        }
        let gaps = if coverage.exists() {
            read(&coverage)?
        } else {
            V::Null
        };
        let matching: Vec<_> = list(&gaps["passes"])
            .iter()
            .filter(|m| m["subshader"] == p["subshader"] && m["passIndex"] == p["passIndex"])
            .collect();
        if partial {
            if !observed
                || matching.len() != 1
                || matching[0]["observedCount"] != variants.len()
                || !fs::read_to_string(&shader)
                    .map_err(err)?
                    .contains("#error FACS unexpected keyword combination")
            {
                return Ok(false);
            }
        } else if !matching.is_empty() {
            return Ok(false);
        }
        let decl = self.host.call("existing", &json!(shader))?;
        Ok(decl[0] == quoted_name(&row["shader"]) && list(&decl[1]).contains(&json!(pass)))
    }
}
fn quoted_name(v: &V) -> String {
    let s = v.to_string();
    s[1..s.len() - 1].to_owned()
}
impl Shader<'_> {
    fn local(&self, key: &str) -> bool {
        let Ok(t) = self.project.row(key) else {
            return false;
        };
        self.row["serialized_file"].is_string()
            && self.row["serialized_file"] == t["serialized_file"]
            && list(&self.md["m_Dependencies"]).iter().any(|p| {
                p["m_FileID"] == 0
                    && p["m_PathID"].as_i64().is_some_and(|id| {
                        id != 0
                            && (t["path_id"] == id || text(&t["path_id"]).parse::<i64>() == Ok(id))
                    })
            })
    }
    pub fn resolve(&mut self, reference: &str, kind: &str) -> R<String> {
        let p = self.project;
        let use_pass = kind == "UsePass";
        let (target, pass) = if use_pass {
            let (t, n) = reference
                .rsplit_once('/')
                .filter(|(t, n)| !t.is_empty() && !n.is_empty())
                .ok_or_else(|| format!("invalid UsePass reference {reference}"))?;
            (t, n.to_uppercase())
        } else {
            (reference, String::new())
        };
        let qualified = self.modern
            && !flag(&p.opts["compatibility"])
            && !flag(&p.opts["probe"])
            && self.row["unity_version"] == "2022.3.22f1";
        let sparse = flag(&p.opts["sparse"]);
        let mut edge = if let Some(matches) = p.by_name.get(target) {
            if self.results.defer {
                self.results.waiting = true;
                return Err("dependency deferred".into());
            }
            let selected: Vec<_> = matches
                .iter()
                .filter(|k| matches.len() == 1 || !qualified || self.local(k))
                .collect();
            need(
                selected.len() == 1,
                format!("ambiguous {kind} shader {target}"),
            )?;
            let key = selected[0].as_str();
            need(
                !self.results.active.contains(key),
                format!("cyclic {kind} dependency {target}"),
            )?;
            need(
                self.results.active.len() < 96,
                "shader dependency chain exceeds depth limit",
            )?;
            need(
                p.by_key.contains_key(key),
                format!("dependency analysis unavailable: {target}"),
            )?;
            if use_pass {
                let md = read(&p.root.join(key).join("metadata.json"))?;
                let n = list(&md["m_ParsedForm"]["m_SubShaders"])
                    .iter()
                    .flat_map(|s| list(&s["m_Passes"]))
                    .filter(|pa| {
                        pa["m_Type"].as_i64().unwrap_or(0) == 0
                            && text(&pa["m_State"]["m_Name"]).to_uppercase() == pass
                    })
                    .count();
                need(n == 1, format!("missing or ambiguous UsePass {reference}"))?;
                if p.previous(key).is_some() {
                    need(
                        list(&p.previous_passes(key)?).contains(&json!(pass)),
                        format!("published shader no longer declares UsePass target {reference}"),
                    )?
                }
            }
            p.build(key, self.results)?;
            let row = &self.results.done[key];
            let status = text(&row["status"]);
            let mut resolved = text(&p.inventory["names"][key]).to_string();
            let source = if status == "DESKTOP_CANDIDATE" {
                "recovered"
            } else if use_pass
                && status == "OBSERVED_ONLY_CANDIDATE"
                && p.pass_ok(key, row, &pass, false)?
            {
                "verified_complete_pass_of_observed_target"
            } else if qualified
                && sparse
                && kind == "Dependency"
                && self.local(key)
                && p.previous(key).is_none()
                && matches!(
                    status,
                    "OBSERVED_ONLY_CANDIDATE" | "INFERRED_STAGE_CANDIDATE"
                )
            {
                "research_partial_dependency"
            } else if qualified && sparse && use_pass && p.pass_ok(key, row, &pass, true)? {
                "research_partial_usepass"
            } else if kind == "Fallback"
                && !flag(&p.opts["compatibility"])
                && sparse
                && status == "OBSERVED_ONLY_CANDIDATE"
            {
                self.fallbacks.push(reference.to_string());
                "recovered_observed_only"
            } else if qualified && sparse && !use_pass && crate::dependency_graph::engine(target) {
                resolved = target.into();
                "research_engine_reference"
            } else if use_pass && p.pass_ok(key, row, &pass, false)? {
                "research_exact_pass_of_inferred_target"
            } else {
                return Err(format!("{kind} target blocked: {target}"));
            };
            if use_pass {
                resolved += &format!("/{pass}")
            }
            json!({"kind":kind,"original":reference,"resolved":resolved,"source":source})
        } else {
            crate::dependency_graph::builtin(
                reference,
                kind,
                target,
                &pass,
                qualified,
                sparse,
                crate::selection::runtime(),
            )?
        };
        if kind == "Dependency" && self.diagnostic["slot"].is_string() {
            edge["slot"] = self.diagnostic["slot"].clone()
        }
        let resolved = text(&edge["resolved"]).to_string();
        self.edges.push(edge);
        Ok(resolved)
    }
    fn save(&self, dir: &Path, item: &mut V, source: String) -> R<()> {
        let inferred = self
            .models
            .iter()
            .any(|r| list(&r["model"]).contains(&json!("INFERRED_STAGE_PAIRING")));
        let research: Vec<_> = self
            .edges
            .iter()
            .filter(|e| text(&e["source"]).starts_with("research_"))
            .collect();
        let links = research
            .iter()
            .map(|e| text(&e["original"]))
            .collect::<Vec<_>>()
            .join(", ");
        let mut plan = json!({"version":1,"shader":self.name,"sourceSha256":digest(source.as_bytes()),"passes":self.plans});
        if !self.sparse.is_empty() {
            plan["observedOnly"] = json!(true)
        }
        if self.modern {
            update(
                &mut plan,
                json!({"experimentalModern":true,"runtimeQualification":"NOT_RUN","reconstructionModels":self.models}),
            );
            if flag(&self.project.opts["probe"]) && self.row["unity_version"] != "2022.3.22f1" {
                item["sourceVersionProbe"] = json!(true);
                update(
                    &mut plan,
                    json!({"sourceVersionProbe":true,"sourceUnityVersion":self.row["unity_version"],"sourceSemantics":"UNVALIDATED"}),
                );
            }
        }
        if inferred {
            plan["inferredStagePairing"] = json!(true)
        }
        if !research.is_empty() {
            plan["researchDependencies"] = json!(research)
        }
        if !self.fallbacks.is_empty() {
            update(
                &mut plan,
                json!({"observedOnly":true,"partialFallbacks":self.fallbacks}),
            )
        }
        fs::write(dir.join("Recovered.shader"), source).map_err(err)?;
        write(&dir.join("ValidationPlan.json"), &plan)?;
        item["status"] = json!(if inferred {
            "INFERRED_STAGE_CANDIDATE"
        } else if !research.is_empty() {
            "RESEARCH_DEPENDENCY_CANDIDATE"
        } else if !self.sparse.is_empty() || !self.fallbacks.is_empty() {
            "OBSERVED_ONLY_CANDIDATE"
        } else {
            "DESKTOP_CANDIDATE"
        });
        item["shader"] = json!(self.name);
        if inferred {
            item["inferredStagePairing"] = json!(true)
        }
        if !research.is_empty() {
            item["researchDependency"] = json!(true);
            item["reason"] = json!(format!("Experimental links: {links}"))
        }
        if !self.models.is_empty() {
            item["reconstructionModels"] = json!(self.models)
        }
        if !self.sparse.is_empty() {
            let mut reason=if inferred{"sparse keyword domain: missing combinations intentionally fail compilation; not eligible for automatic A/B"}else{"sparse keyword domain: observed variants only; missing combinations intentionally fail compilation; not eligible for automatic A/B"}.to_owned();
            if !research.is_empty() {
                reason += &format!(" Experimental links: {links}")
            }
            item["reason"] = json!(reason);
            write(
                &dir.join("SparseCoverage.json"),
                &json!({"scope":"Partial experimental shader; missing states are not reconstructed","passes":self.sparse}),
            )?;
        }
        if !self.fallbacks.is_empty() {
            item["partialFallbacks"] = json!(self.fallbacks);
            item["reason"] = json!(format!(
                "{} Partial Fallback: {}",
                text(&item["reason"]),
                self.fallbacks.join(", ")
            ));
        }
        Ok(())
    }

    fn metadata(&mut self, dir: &Path, item: &V) -> R<()> {
        let src = self.project.root.join(self.key);
        let blocked = item["status"] == "BLOCKED";
        let domains = blocked && text(&item["reason"]).contains("keyword domain");
        if self.vv.is_array() {
            let meta = crate::reconstruct::skeleton(&self.md, &self.vv);
            write(&dir.join("variants.json"), &self.vv)?;
            fs::write(dir.join("reconstructed.shaderlab.txt"), meta).map_err(err)?;
            if blocked {
                let inspection = if domains {
                    crate::variant_export::inspect(&self.md["m_ParsedForm"], &self.vv)
                } else {
                    V::Null
                };
                let mut stages: Vec<V> = Vec::new();
                for v in list(&self.vv) {
                    if matches!(text(&v["stage"]), "progVertex" | "progFragment") {
                        continue;
                    }
                    let i=stages.iter().position(|g|g["stage"]==v["stage"]&&g["subshader"]==v["subshader"]&&g["pass"]==v["pass"]).unwrap_or_else(||{
 stages.push(json!({"stage":v["stage"],"subshader":v["subshader"],"pass":v["pass"],"variants":[]}));stages.len()-1});
                    let programs:Vec<_>=list(&v["candidates"]).iter().map(|c|{
 let info=&self.project.report["unique_programs"][text(&c["sha256"])];
 json!({"sha256":c["sha256"],"profile":info["profile"],"ir_status":info["ir_status"]})
 }).collect();
                    push(
                        &mut stages[i]["variants"],
                        json!({"keywords":v["keywords_from_pass"],"binding_status":v["binding_status"],"programs":programs}),
                    );
                }
                if !stages.is_empty() {
                    write(
                        &dir.join("ExtraStages.json"),
                        &json!({"scope":"Inventory of extra stages; standalone geometry lift is experimental, hull/domain not reconstructed","stages":stages}),
                    )?
                }
                if domains {
                    write(&dir.join("VariantDomain.json"), &inspection)?
                }
                if let Some(d) = self.results.diagnostics.last_mut() {
                    if d["reason"] == "extra GPU stage" {
                        d["extraStageEvidence"] = V::Array(
                            stages
                                .into_iter()
                                .filter(|v| {
                                    v["subshader"] == d["subshader"] && v["pass"] == d["passIndex"]
                                })
                                .collect(),
                        )
                    }
                    if domains {
                        d["domainEvidence"] = V::Array(
                            list(&inspection["passes"])
                                .iter()
                                .filter(|v| {
                                    v["subshader"] == d["subshader"] && v["pass"] == d["passIndex"]
                                })
                                .cloned()
                                .collect(),
                        )
                    }
                }
            }
        } else {
            for file in ["variants.json", "reconstructed.shaderlab.txt"] {
                fs::copy(src.join(file), dir.join(file)).map_err(err)?;
            }
        }
        fs::copy(src.join("metadata.json"), dir.join("metadata.json")).map_err(err)?;
        Ok(())
    }
}

pub(crate) fn run(host: Bridge, opts: V) -> R<V> {
    let root = path(&opts["root"])?;
    let project = path(&opts["project"])?;
    need(
        project.join("Assets").is_dir()
            && project.join("ProjectSettings/ProjectVersion.txt").is_file(),
        "not a Unity project",
    )?;
    let report = read(&root.join("report.json"))?;
    need(
        matches!(text(&report["status"]), "EXTRACTED" | "PARTIAL"),
        "analysis did not finish",
    )?;
    let sha = text(&report["input_sha256"]);
    need(
        sha.len() == 64
            && sha
                .bytes()
                .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f')),
        "invalid analysis input SHA-256",
    )?;
    let tag = &sha[..12];
    let legacy = flag(&opts["compatibility"]);
    let staged = !opts["parent"].is_null();
    let namespace = format!(
        "{}{tag}",
        if legacy {
            "FACS/Recovered/"
        } else {
            "Recovered/"
        }
    );
    let parent = if staged {
        let p = path(&opts["parent"])?;
        need(
            !p.starts_with(&root)
                && !p.components().any(|c| {
                    matches!(
                        c.as_os_str().to_string_lossy().to_lowercase().as_str(),
                        "assets" | "packages"
                    )
                }),
            "staged export must be outside Assets, Packages and the source analysis",
        )?;
        p
    } else {
        project.join("Assets").join(if legacy {
            "FACSRecoveredShaders"
        } else {
            "RecoveredShaders"
        })
    };
    let target = parent.join(tag);
    need(
        !staged || !target.exists(),
        format!(
            "export already exists; use a new staging folder: {}",
            target.display()
        ),
    )?;
    crate::sampler_research::validate_calibration(&report["shaders"])?;
    let mut inventory = host.call(
        "inventory",
        &json!({"namespace":namespace,"target":target,"stage":staged,
            "input_sha256":sha, "shaders":report["shaders"],
            "catalog":report.get("shader_catalog").unwrap_or(&report["shaders"])}),
    )?;
    inventory["names"] = crate::dependency_graph::names(
        &namespace,
        report.get("shader_catalog").unwrap_or(&report["shaders"]),
        &inventory["folded"],
    )?;
    let mut by_key = HashMap::new();
    let mut ids = HashSet::new();
    let mut jobs = Vec::new();
    let mut reused = 0;
    for (i, s) in report["shaders"]
        .as_array()
        .ok_or("missing shader list")?
        .iter()
        .enumerate()
    {
        let key = text(&s["folder"]);
        basename(key)?;
        if s.get("serialized_file").is_some() && s.get("path_id").is_some() {
            need(
                ids.insert((
                    text(&s["serialized_file"]).to_lowercase(),
                    s["path_id"].to_string(),
                )),
                format!("duplicate serialized shader identity: {key}"),
            )?
        }
        by_key.insert(key.to_owned(), i);
        if let Some(row) = inventory["existing"].get(key) {
            inventory["names"][key] = row[0]["shader"].clone();
            reused += 1
        } else {
            jobs.push(key.to_owned())
        }
    }
    let mut by_name: HashMap<String, Vec<String>> = HashMap::new();
    for s in list(report.get("shader_catalog").unwrap_or(&report["shaders"])) {
        by_name
            .entry(text(&s["name"]).to_string())
            .or_default()
            .push(text(&s["folder"]).to_owned())
    }
    let batch = text(&opts["batch"]);
    need(
        batch.starts_with("Batch-")
            && batch.len() == 38
            && batch[6..].bytes().all(|c| c.is_ascii_hexdigit()),
        "invalid batch name",
    )?;
    let destination = if target.exists() {
        target.join(batch)
    } else {
        target.clone()
    };
    if staged {
        fs::create_dir_all(&parent).map_err(err)?
    }
    let temp = tempfile::Builder::new()
        .prefix("shaderreforge-export-")
        .tempdir_in(if staged { &parent } else { &project })
        .map_err(err)?;
    let stage = temp.path().join(tag);
    fs::create_dir(&stage).map_err(err)?;
    let p = Project {
        host,
        opts,
        root,
        stage,
        report,
        inventory,
        by_name,
        by_key,
        progress: Mutex::new(0),
    };
    let pool = pool(&p.opts)?;
    if flag(&p.opts["progress"]) {
        host.call(
            "progress",
            &json!(format!("SR_POOL rust {}", pool.current_num_threads())),
        )?;
    }
    let mut results = Results::default();
    if pool.current_num_threads() > 1 && jobs.len() > 1 {
        let chunks = pool.install(|| {
            jobs.par_iter()
                .map(|key| {
                    let mut r = Results {
                        defer: true,
                        ..Results::default()
                    };
                    p.build(key, &mut r)?;
                    Ok::<_, String>(r)
                })
                .collect::<Vec<_>>()
        });
        for chunk in chunks {
            let r = chunk?;
            results.done.extend(r.done);
            results.diagnostics.extend(r.diagnostics);
        }
    }
    let mut items = Vec::new();
    for key in jobs {
        p.build(&key, &mut results)?;
        items.push(results.done[&key].clone())
    }
    for _ in 0..reused {
        p.progress()?
    }
    let mut summary = json!({"export_version":p.opts["version"],"observed_sparse_enabled":p.opts["sparse"],"analysis_version":p.report["version"],"input":p.report["input"],"input_sha256":p.report["input_sha256"],"analysis":p.root,"selected":items.len(),"excluded":list(&p.report["excluded_shaders"]).len(),"statuses":counts(items.iter(),"status"),"shaders":items});
    if flag(&p.opts["probe"]) {
        update(
            &mut summary,
            json!({"sourceVersionProbe":true,"sourceSemantics":"UNVALIDATED","runtimeQualification":"NOT_RUN","stageOnly":true}),
        )
    }
    if reused > 0 {
        summary["reused"] = json!(reused)
    }
    if !items.is_empty() || !target.exists() {
        if !staged {
            host.call(
                "check_names",
                &V::Array(
                    items
                        .iter()
                        .filter_map(|row| row.get("shader").cloned())
                        .collect(),
                ),
            )?;
        }
        let diagnostics = json!({"scope":"First blocking location per shader; not exhaustive; source analysis unchanged; bounded DXBC declaration/signature evidence and failing keyword domain where available","input_sha256":p.report["input_sha256"],"reasons":counts(results.diagnostics.iter(),"reason"),"blocked":results.diagnostics});
        write(&p.stage.join("BlockerDiagnostics.json"), &diagnostics)?;
        write(&p.stage.join("ExportReport.json"), &summary)?;
        fs::create_dir_all(&parent).map_err(err)?;
        need(
            !destination.exists(),
            "export destination was created during staging",
        )?;
        fs::rename(&p.stage, &destination).map_err(err)?;
    }
    host.call(
        "progress",
        &json!(format!("PROJECT EXPORT {}", target.display())),
    )?;
    host.call("progress", &json!(summary["statuses"].to_string()))?;
    Ok(summary)
}
