//! Analysis coordinator. Original bytes are owned by Rust until each
//! shader's Rayon batch finishes; report order follows the serialized file.
use crate::{gpu_programs, pipeline::*, transform::Input};
use rayon::prelude::*;
use serde_json::{json, Value as V};
use std::{
    collections::{BTreeSet, HashMap, HashSet},
    fs,
    path::{Path, PathBuf},
};

struct Session {
    host: Bridge,
    options: V,
    root: PathBuf,
    report: V,
    pool: rayon::ThreadPool,
    prefix: Vec<u8>,
    attempts: u64,
    discovered: usize,
}
fn passes(md: &V) -> impl Iterator<Item = (usize, usize, &V)> {
    list(&md["m_ParsedForm"]["m_SubShaders"])
        .iter()
        .enumerate()
        .flat_map(|(si, s)| {
            list(&s["m_Passes"])
                .iter()
                .enumerate()
                .map(move |(pi, p)| (si, pi, p))
        })
}
fn entries(v: &V) -> impl Iterator<Item = (&String, &V)> {
    v.as_object().into_iter().flatten()
}
fn named(v: &mut V, names: &HashMap<i64, String>) {
    match v {
        V::Array(a) => {
            for item in a {
                named(item, names)
            }
        }
        V::Object(d) => {
            for item in d.values_mut() {
                named(item, names)
            }
            if let Some(ix) = d.get("m_NameIndex") {
                d.insert(
                    "resolved_name".into(),
                    json!(ix.as_i64().and_then(|i| names.get(&i))),
                );
            }
        }
        _ => (),
    }
}
fn variants(md: &V, records: &[V]) -> R<V> {
    let mut out = Vec::new();
    let mut by_index: HashMap<_, Vec<V>> = HashMap::new();
    for r in records {
        by_index
            .entry((&r["blob_index"], &r["gpu_program_type"]))
            .or_default()
            .push(json!({"platform":r["platform"],"sha256":r["sha256"],"format":r["format"]}));
    }
    for (si, pi, pass) in passes(md) {
        let mut names = HashMap::new();
        for pair in list(&pass["m_NameIndices"]) {
            names.insert(
                pair["second"].as_i64().ok_or("invalid name index")?,
                text(&pair["first"]).to_owned(),
            );
        }
        for (key, index) in entries(&pass["m_NameIndices"]) {
            names.insert(index.as_i64().ok_or("invalid name index")?, key.clone());
        }
        for (stage, prog) in entries(pass) {
            if prog.get("m_SubPrograms").is_none() {
                continue;
            }
            if !list(&prog["m_PlayerSubPrograms"]).is_empty() {
                out.push(json!({"subshader":si,"stage":stage,"variant":-1,"blob_index":null,"gpu_program_type":null,"keywords_from_pass":[],"hardware_tier":null,"candidates":[],"binding_status":"UNRESOLVED","bindings":{},"reason":"PlayerSubPrograms parameter-blob mapping not implemented","pass":pi}));
            }
            for (vi, sp) in list(&prog["m_SubPrograms"]).iter().enumerate() {
                let bi = &sp["m_BlobIndex"];
                let typ = &sp["m_GpuProgramType"];
                let candidates = by_index
                    .get(&(bi, typ))
                    .map(Vec::as_slice)
                    .unwrap_or_default();
                let mut kw = Vec::new();
                let mut seen = HashSet::new();
                for field in [
                    "m_KeywordIndices",
                    "m_GlobalKeywordIndices",
                    "m_LocalKeywordIndices",
                ] {
                    for i in list(&sp[field]) {
                        let name = i
                            .as_i64()
                            .and_then(|ix| names.get(&ix))
                            .cloned()
                            .unwrap_or_else(|| format!("#index:{i}"));
                        if seen.insert(name.clone()) {
                            kw.push(name)
                        }
                    }
                }
                let mut bindings = json!({});
                for group in [
                    "m_TextureParams",
                    "m_ConstantBufferBindings",
                    "m_ConstantBuffers",
                    "m_VectorParams",
                    "m_MatrixParams",
                    "m_BufferParams",
                    "m_UAVParams",
                    "m_Samplers",
                ] {
                    if !list(&sp[group]).is_empty() {
                        let mut v = sp[group].clone();
                        named(&mut v, &names);
                        bindings[group] = v
                    }
                }
                let status = match candidates.len() {
                    0 => "UNRESOLVED",
                    1 => "MATCHED",
                    _ => "AMBIGUOUS",
                };
                out.push(json!({"subshader":si,"pass":pi,"stage":stage,"variant":vi,"blob_index":bi,"gpu_program_type":typ,"keywords_from_pass":kw,"hardware_tier":sp["m_ShaderHardwareTier"],"candidates":candidates,"binding_status":status,"bindings":bindings}));
            }
        }
    }
    Ok(V::Array(out))
}
struct Record {
    slot: u32,
    index: usize,
    segment: usize,
    raw: Vec<u8>,
    header: V,
    fmt: String,
    offset: usize,
    length: usize,
}
fn parse_record(raw: &[u8]) -> Option<(V, &'static str, usize, usize)> {
    let header = gpu_programs::unpack(raw).ok()?;
    let mut p = Input(&header);
    let version = p.u32().ok()?;
    let ty = p.u32().ok()? as i32;
    let mut group = || -> Option<Vec<String>> {
        let mut v = Vec::new();
        for _ in 0..p.u32().ok()? {
            let n = p.u32().ok()?;
            v.push(String::from_utf8_lossy(p.take(n).ok()?).to_string())
        }
        Some(v)
    };
    let global = group()?;
    let local = group()?;
    let start = p.u32().ok()?;
    let size = p.u32().ok()?;
    let tail = p.u32().ok()?;
    let code = &raw[start..start + size];
    let (kind, prefix, len) = gpu_programs::identify(code, ty as usize)?;
    let fmt = if size == 0 {
        "EMPTY"
    } else {
        [
            "UNKNOWN",
            "DXBC",
            "DXIL",
            "SPIRV",
            "SPIRV_SMOLV",
            "METAL",
            "GLES",
            "GLSL",
        ][kind]
    };
    Some((
        json!({"header_version":version,"gpu_program_type":ty,"keywords":global,"local_keywords":local,"code_size":size,"wrapper_tail_bytes":tail,"payload_offset":if size==0{None}else{Some(prefix)}}),
        fmt,
        start + prefix,
        len,
    ))
}
fn records(host: Bridge, unity: &V, slot: &V, errors: &mut Vec<V>) -> R<Vec<Record>> {
    host.call("slot", &json!([unity, slot]))?;
    let mut out = Vec::new();
    loop {
        let bytes = match host.bytes("record", &V::Null) {
            Ok(b) => b,
            Err(e) => {
                errors.push(json!({"platform":slot,"error":e}));
                break;
            }
        };
        if bytes.is_empty() {
            break;
        }
        let mut p = Input(&bytes);
        let slot = p.u32().map_err(|_| "missing slot")? as u32;
        let index = p.u32().map_err(|_| "missing blob index")?;
        let segment = p.u32().map_err(|_| "missing segment")?;
        let raw = p.0.to_vec();
        let (header, fmt, offset, length) = if let Some((h, f, o, n)) = parse_record(&raw) {
            (h, f.to_string(), o, n)
        } else if gpu_programs::unpack(&raw).is_ok() {
            let packet = host.call("fallback_record", &V::Null)?;
            let mut h = packet[0].clone();
            h["payload_offset"] = packet[2].clone();
            let tail = h["wrapper_tail_bytes"]
                .as_u64()
                .ok_or("missing wrapper size")? as usize;
            let code = h["code_size"].as_u64().ok_or("missing program size")? as usize;
            let start = raw
                .len()
                .checked_sub(tail)
                .and_then(|n| n.checked_sub(code.checked_next_multiple_of(4)?))
                .ok_or("invalid program size")?;
            (
                h,
                text(&packet[1]).into(),
                start + packet[2].as_u64().unwrap_or(0) as usize,
                packet[3].as_u64().unwrap_or(0) as usize,
            )
        } else {
            (V::Null, "ERROR".into(), 0, 0)
        };
        if offset > raw.len() || length > raw.len() - offset {
            return Err("invalid program range".into());
        }
        out.push(Record {
            slot,
            index,
            segment,
            raw,
            header,
            fmt,
            offset,
            length,
        });
    }
    Ok(out)
}
fn hex(data: &[u8]) -> String {
    use std::fmt::Write;
    let mut s = String::with_capacity(data.len() * 2);
    for b in data {
        write!(s, "{b:02x}").unwrap()
    }
    s
}
fn parameters(md: &V, rows: &[Record]) -> HashSet<usize> {
    let code: HashMap<_, _> = rows
        .iter()
        .filter(|r| r.fmt == "DXBC")
        .map(|r| (r.index, &r.header["gpu_program_type"]))
        .collect();
    let mut refs = HashSet::new();
    let mixed = md["platforms"] == json!([4, 15, 18]);
    for (_, _, pa) in passes(md) {
        for (_, prog) in entries(pa) {
            let sub = list(&prog["m_PlayerSubPrograms"]);
            let params = list(&prog["m_ParameterBlobIndices"]);
            if sub.len() != params.len() {
                continue;
            }
            for (ss, pp) in sub.iter().zip(params) {
                if list(ss).len() != list(pp).len() {
                    continue;
                }
                let pairs: Vec<_> = list(ss)
                    .iter()
                    .zip(list(pp))
                    .filter(|(s, _)| {
                        !mixed || !matches!(s["m_GpuProgramType"].as_i64(), Some(6 | 25))
                    })
                    .collect();
                if pairs.iter().all(|(s, _)| {
                    s["m_BlobIndex"]
                        .as_u64()
                        .and_then(|i| code.get(&(i as usize)))
                        .copied()
                        == Some(&s["m_GpuProgramType"])
                }) {
                    for (_, p) in pairs {
                        if let Some(i) = p.as_u64() {
                            if !code.contains_key(&(i as usize)) {
                                refs.insert(i as usize);
                            }
                        }
                    }
                }
            }
        }
    }
    refs
}
pub(crate) fn hlsl(packet: &[u8], names: &V) -> Option<(V, String)> {
    let (raw, footer) = packet.split_at(packet.len().checked_sub(4)?);
    let version = Input(footer).u32().ok()?;
    let profile = format!(
        "{}_{}_{}",
        ["ps", "vs", "gs"].get(version >> 16)?,
        (version >> 4) & 15,
        version & 15
    );
    let mut p = Input(raw);
    let mut hist = json!({});
    let mut count = 0;
    for _ in 0..p.u32().ok()? {
        let op = p.u32().ok()?;
        let n = p.u32().ok()?;
        add(
            &mut hist,
            names[op].as_str().unwrap_or(&format!("op_{op}")),
            n as u64,
        );
        count += n;
    }
    Some((
        json!({"profile":profile,"instruction_count":count,"opcode_histogram":hist,"ir_status":"PARSED"}),
        std::str::from_utf8(p.0).ok()?.to_string(),
    ))
}
fn windows(v: &V) -> bool {
    matches!(
        v.as_str().unwrap_or(&v.to_string()).rsplit('.').next(),
        Some("5" | "19" | "StandaloneWindows" | "StandaloneWindows64")
    )
}

fn normalized_signature(ir: &V) -> V {
    let mut result = json!({});
    for (tag, rows) in entries(&ir["signatures"]) {
        let mut items: Vec<_> = list(rows)
            .iter()
            .map(|r| {
                json!([
                    text(&r["semantic"]).to_uppercase(),
                    r["index"],
                    r["component_type"],
                    r["mask"],
                    r["stream"].as_u64().unwrap_or(0)
                ])
            })
            .collect();
        items.sort_by_key(V::to_string);
        result[if tag == "OSG5" { "OSGN" } else { tag }] = V::Array(items);
    }
    result
}
fn external(host: Bridge, path: &Path) -> R<String> {
    let tmp = tempfile::tempdir().map_err(err)?;
    let input = tmp.path().join("program.bin");
    fs::copy(path, &input).map_err(err)?;
    let reply=host.call("external",&json!({"fxc":false,"args":["-D",input],"cwd":tmp.path(),"log":path.with_extension("external.log")}))?;
    let outputs: Vec<_> = fs::read_dir(tmp.path())
        .map_err(err)?
        .filter_map(Result::ok)
        .map(|d| d.path())
        .filter(|p| {
            p.extension()
                .is_some_and(|s| s.eq_ignore_ascii_case("hlsl"))
        })
        .collect();
    if reply[0] != 0 || outputs.len() != 1 || outputs[0].metadata().map_err(err)?.len() == 0 {
        return Err(format!(
            "backend exit={}; HLSL files={}",
            reply[0],
            outputs.len()
        ));
    }
    let file = path.with_extension("external.hlsl");
    fs::copy(&outputs[0], &file).map_err(err)?;
    Ok(format!(
        "programs/{}",
        file.file_name().unwrap().to_string_lossy()
    ))
}
fn compile(host: Bridge, src: &Path, path: &Path, profile: &V) -> R<V> {
    let tmp = tempfile::tempdir().map_err(err)?;
    let obj = tmp.path().join("compiled.dxbc");
    let mut retry = false;
    loop {
        let mut args = vec![json!("/nologo")];
        if retry {
            args.push(json!("/Od"))
        }
        args.extend([
            json!("/T"),
            profile.clone(),
            json!("/E"),
            json!("main"),
            json!("/Fo"),
            json!(obj),
            json!(path),
        ]);
        let log = path.with_extension(if retry { "fxc-retry.log" } else { "fxc.log" });
        let result = host.call(
            "external",
            &json!({"fxc":true,"args":args,"cwd":null,"log":log}),
        )?;
        if result[0] == 0 && obj.is_file() {
            break;
        }
        if retry || !flag(&result[1]) {
            return Ok(
                json!({"status":"COMPILE_FAILED","exit_code":result[0],"retry_without_optimization":retry}),
            );
        }
        retry = true;
        if obj.exists() {
            fs::remove_file(&obj).map_err(err)?
        }
    }
    let ir = host.call("inspect", &json!(obj))?;
    let original = host.call("inspect", &json!(src))?;
    let dest = path.with_extension("recompiled.dxbc");
    fs::copy(&obj, &dest).map_err(err)?;
    Ok(
        json!({"status":"COMPILED","retry_without_optimization":retry,"profile":ir["profile"],"signature_match":normalized_signature(&ir)==normalized_signature(&original),"byte_identical":file_sha(&obj)?==file_sha(src)?,"compiled_file":dest.file_name().unwrap().to_string_lossy()}),
    )
}
impl Session {
    fn decode(&self, key: &str, data: &[u8]) -> R<V> {
        let file = format!("programs/{key}.dxbc");
        let path = self.root.join(&file);
        fs::write(&path, data).map_err(err)?;
        let mut info =
            json!({"format":"DXBC","bytes":data.len(),"file":file,"hlsl_status":"NOT_REQUESTED"});
        let ir = flag(&self.options["ir"]);
        let direct = if !ir && data.len() <= 32 << 20 {
            let mut packet = self.prefix.clone();
            packet.extend(data);
            crate::program::program(&packet)
                .ok()
                .and_then(|b| hlsl(&b, &self.options["opcodes"]))
        } else {
            None
        };
        let source = if let Some((header, source)) = direct {
            update(&mut info, header);
            source
        } else {
            let reply = match self.host.call("ir", &json!(path)) {
                Ok(v) => v,
                Err(e) => {
                    info["ir_status"] = json!("ERROR");
                    info["ir_error"] = json!(e);
                    return Ok(info);
                }
            };
            let full = &reply[0];
            for k in ["profile", "instruction_count", "opcode_histogram"] {
                info[k] = full[k].clone()
            }
            info["ir_status"] = json!("PARSED");
            if ir {
                fs::write(path.with_extension("ir.json"), full.to_string()).map_err(err)?;
            }
            if reply[1].is_null() {
                info["hlsl_status"] = json!("NATIVE_UNSUPPORTED");
                info["native_reason"] = reply[2].clone();
                return Ok(info);
            }
            text(&reply[1]).to_owned()
        };
        let candidate = format!("programs/{key}.native.hlsl");
        fs::write(self.root.join(&candidate), source).map_err(err)?;
        info["hlsl_status"] = json!("NATIVE_CANDIDATE_UNVALIDATED");
        info["hlsl_file"] = json!(candidate);
        Ok(info)
    }
    fn programs(&mut self, work: Vec<(String, &[u8])>) -> R<()> {
        let external_enabled = !self.options["decompiler"].is_null();
        let fxc = !self.options["fxc"].is_null();
        let results = self.pool.install(|| {
            work.par_iter()
                .map(|(key, data)| self.decode(key, data))
                .collect::<Vec<_>>()
        });
        for ((key, _), result) in work.into_iter().zip(results) {
            let mut info = result?;
            let file = self.root.join(text(&info["file"]));
            if external_enabled
                && (flag(&self.options["external_all"])
                    || info["hlsl_status"] != "NATIVE_CANDIDATE_UNVALIDATED")
            {
                if self.options["max_decompile"]
                    .as_u64()
                    .is_some_and(|n| self.attempts >= n)
                {
                    info["hlsl_status"] = json!("SKIPPED_LIMIT")
                } else {
                    self.attempts += 1;
                    match external(self.host, &file) {
                        Ok(out) => {
                            info["hlsl_status"] = json!("EXTERNAL_CANDIDATE_UNVALIDATED");
                            info["external_file"] = json!(out)
                        }
                        Err(e) => {
                            info["hlsl_status"] = json!("BACKEND_ERROR");
                            info["hlsl_error"] = json!(e)
                        }
                    }
                }
            }
            if fxc && !info["profile"].is_null() {
                if let Some(candidate) = info["external_file"]
                    .as_str()
                    .or_else(|| info["hlsl_file"].as_str())
                {
                    info["validation"] = compile(
                        self.host,
                        &file,
                        &self.root.join(candidate),
                        &info["profile"],
                    )
                    .unwrap_or_else(|e| json!({"status":"ERROR","error":e}));
                }
            }
            self.report["unique_programs"][key] = info;
        }
        Ok(())
    }
    fn gpu(&mut self, loc: &V, name: &str, r: &Record, extra: bool) -> R<Option<V>> {
        let ext = self.options["extensions"][&r.fmt].as_str();
        if !extra && ext.is_none() {
            return Ok(None);
        }
        let (fmt, ext, data) = if let Some(ext) = ext {
            (r.fmt.as_str(), ext, &r.raw[r.offset..r.offset + r.length])
        } else {
            ("RAW_ENTRY", "bin", r.raw.as_slice())
        };
        let hash = digest(data);
        let file = format!("gpu/{hash}.{ext}");
        fs::create_dir_all(self.root.join("gpu")).map_err(err)?;
        let path = self.root.join(&file);
        if !path.exists() {
            fs::write(path, data).map_err(err)?
        }
        let mut row = merge(
            loc.clone(),
            json!({"shader":name,"platform":r.slot,"blob_index":r.index,"segment":r.segment}),
        );
        if extra {
            update(&mut row, r.header.clone());
            row.as_object_mut().unwrap().shift_remove("payload_offset");
        }
        update(
            &mut row,
            json!({"format":fmt,"sha256":hash,"file":file,"bytes":data.len()}),
        );
        push(&mut self.report["gpu_programs"], row);
        Ok(Some(json!({"file":file,"payload_sha256":hash})))
    }
    fn shader(&mut self, loc: V, name: &str, folder: &str, md: V) -> R<()> {
        let dir = self.root.join(folder);
        fs::create_dir(&dir).map_err(err)?;
        write(&dir.join("metadata.json"), &md)?;
        let unity = &loc["unity_version"];
        let platform = &loc["build_target"];
        let platforms = list(&md["platforms"]);
        let d3d = platforms.contains(&json!(4));
        let slots = if d3d {
            vec![json!(4)]
        } else {
            platforms.to_vec()
        };
        let excluded: Vec<_> = platforms.iter().filter(|v| !slots.contains(v)).collect();
        let modern = passes(&md)
            .any(|(_, _, p)| entries(p).any(|(_, v)| !list(&v["m_PlayerSubPrograms"]).is_empty()));
        let mut errors = Vec::new();
        let mut rows = Vec::new();
        let mut seen = HashSet::new();
        self.host.call("segments", &V::Null)?;
        for &slot in &excluded {
            if !seen.insert(slot) {
                continue;
            }
            let mut failures = Vec::new();
            for r in records(self.host, unity, slot, &mut failures)? {
                self.gpu(&loc, name, &r, true)?;
            }
            for failure in failures {
                push(
                    &mut self.report["errors"],
                    merge(loc.clone(), merge(json!({"shader":name}), failure)),
                )
            }
        }
        self.host.call("segments", &V::Null)?;
        let mut hashes = HashSet::new();
        for slot in &slots {
            let records = records(self.host, unity, slot, &mut errors)?;
            let params = if modern && d3d {
                parameters(&md, &records)
            } else {
                HashSet::new()
            };
            let mut work = Vec::new();
            for r in &records {
                let i = r.index;
                let mut entry = json!({"platform":r.slot,"blob_index":i,"segment":r.segment,"entry_sha256":digest(&r.raw),"entry_bytes":r.raw.len()});
                if params.contains(&i) {
                    let file = format!("{folder}/parameter_{i}.bin");
                    fs::write(self.root.join(&file), &r.raw).map_err(err)?;
                    update(
                        &mut entry,
                        json!({"format":"PARAMETERS_UNDECODED","file":file}),
                    );
                } else if r.fmt == "ERROR" {
                    let reason = self
                        .host
                        .call("fallback_record", &json!(hex(&r.raw)))
                        .err()
                        .unwrap_or_else(|| "invalid program header".into());
                    update(&mut entry, json!({"format":"ERROR","error":reason}));
                    errors.push(json!({"blob_index":i,"platform":r.slot,"error":reason}));
                } else {
                    update(&mut entry, r.header.clone());
                    entry["format"] = json!(r.fmt);
                    let data = &r.raw[r.offset..r.offset + r.length];
                    if r.fmt == "DXBC" {
                        let key = digest(data);
                        if hashes.insert(key.clone())
                            && self.report["unique_programs"].get(&key).is_none()
                        {
                            work.push((key.clone(), data))
                        }
                        entry["sha256"] = json!(key);
                        entry["file"] = json!(format!("programs/{key}.dxbc"));
                    } else if !data.is_empty() {
                        if let Some(stored) = self.gpu(&loc, name, r, false)? {
                            update(&mut entry, stored)
                        } else {
                            entry["unsupported_payload_sha256"] = json!(digest(data));
                            errors.push(json!({"blob_index":i,"platform":r.slot,"error":format!("Unsupported payload format {} in compiler slot {}",r.fmt,r.slot)}));
                        }
                    }
                }
                rows.push(entry);
            }
            self.programs(work)?;
        }
        let probe = flag(&self.options["probe_modern_source"]);
        let mut vv = variants(&md, &rows)?;
        let supported = unity == "2022.3.22f1";
        if modern
            && (supported || probe)
            && windows(platform)
            && (platforms == [json!(4)] || supported && md["platforms"] == json!([4, 15, 18]))
        {
            match self.host.call(
                "modern",
                &json!({"entries":rows,"unity":unity,"platform":platform,"probe":probe}),
            ) {
                Ok(result) => {
                    vv = result;
                    let mut decoded = HashSet::new();
                    for v in list(&vv) {
                        if v["binding_status"] != "MATCHED" {
                            errors.push(json!({"stage":v["stage"],"blob_index":v["blob_index"],"parameter_blob_index":v["parameter_blob_index"],"error":v["reason"].as_str().unwrap_or("unresolved modern reference")}))
                        }
                        if v["modern_qualification"].is_string() {
                            decoded.insert(&v["parameter_blob_index"]);
                        }
                    }
                    for row in &mut rows {
                        if row["format"] == "PARAMETERS_UNDECODED"
                            && decoded.contains(&row["blob_index"])
                        {
                            row["format"] = json!("PARAMETERS_DECODED")
                        }
                    }
                }
                Err(e) => {
                    errors.push(json!({"error":format!("modern binding qualification: {e}")}))
                }
            }
        }
        if modern && !supported && !probe {
            errors.push(json!({"error":format!("modern source version {} not qualified; run offline --probe-modern-source",text(unity))}))
        }
        if modern && probe && (!windows(platform) || md["platforms"] != json!([4])) {
            errors.push(json!({"error":"modern source probe: unsupported source platform or compiler slot layout"}))
        }
        write(&dir.join("variants.json"), &vv)?;
        fs::write(
            dir.join("reconstructed.shaderlab.txt"),
            self.host.bytes("skeleton", &vv)?,
        )
        .map_err(err)?;
        let by_hash = &self.report["unique_programs"];
        let ok = !hashes.is_empty()
            && errors.is_empty()
            && rows
                .iter()
                .all(|e| matches!(text(&e["format"]), "DXBC" | "PARAMETERS_DECODED"))
            && list(&vv).iter().all(|v| v["binding_status"] == "MATCHED")
            && hashes.iter().all(|k| {
                matches!(
                    text(&by_hash[k]["hlsl_status"]),
                    "NATIVE_CANDIDATE_UNVALIDATED" | "EXTERNAL_CANDIDATE_UNVALIDATED"
                )
            });
        let summary = json!({"name":name,"excluded_compiler_platforms":excluded,"folder":folder,"programs":rows.len(),"formats":counts(rows.iter(),"format"),"variant_count":list(&vv).len(),"binding_status":counts(list(&vv).iter(),"binding_status"),"errors":errors,"unique_dxbc":hashes.len(),"candidate_status":counts(hashes.iter().map(|k|&by_hash[k]),"hlsl_status"),"all_dxbc_have_candidates":ok});
        let n = rows.len();
        write(&dir.join("program_index.json"), &V::Array(rows))?;
        push(&mut self.report["shaders"], merge(loc.clone(), summary));
        let index = list(&self.report["shaders"]).len();
        self.host.call(
            "progress",
            &json!(format!(
                "{index:3} {name}: {n} program entries, {} errors",
                errors.len()
            )),
        )?;
        for e in errors {
            push(
                &mut self.report["errors"],
                merge(merge(loc.clone(), json!({"shader":name})), e),
            )
        }
        Ok(())
    }
}

fn ident(loc: &V) -> R<String> {
    let id = text(&loc["path_id"]);
    id.parse::<i64>().map_err(err)?;
    Ok(format!(
        "{}_{id}",
        &digest(text(&loc["serialized_file"]).as_bytes())[..8]
    ))
}
fn folder(loc: &V, name: &str) -> R<String> {
    static SAFE: std::sync::LazyLock<regex::Regex> =
        std::sync::LazyLock::new(|| regex::Regex::new("[^a-zA-Z0-9._-]+").unwrap());
    let tmp = SAFE.replace_all(name, "_");
    let safe = tmp.trim_matches(['.', '_']);
    Ok(format!(
        "shaders/{}_{}",
        ident(loc)?,
        if safe.is_empty() {
            "unnamed"
        } else {
            &safe[..safe.len().min(70)]
        }
    ))
}
fn key(loc: &V) -> (String, String) {
    (
        text(&loc["serialized_file"]).into(),
        text(&loc["path_id"]).into(),
    )
}

fn summary(r: &mut V, discovered: usize, ext: &V) {
    let shaders = list(&r["shaders"]);
    let compute = list(&r["compute_shaders"]);
    let kernels: Vec<_> = compute.iter().flat_map(|c| list(&c["programs"])).collect();
    let mut formats = json!({});
    let mut bindings = json!({});
    let mut n = 0u64;
    for s in shaders {
        n += s["programs"].as_u64().unwrap_or_default();
        for (k, v) in entries(&s["formats"]) {
            add(&mut formats, k, v.as_u64().unwrap_or_default())
        }
        for (k, v) in entries(&s["binding_status"]) {
            add(&mut bindings, k, v.as_u64().unwrap_or_default())
        }
    }
    let by_hash = r["unique_programs"].as_object().unwrap();
    let partial = !list(&r["errors"]).is_empty()
        || bindings.get("UNRESOLVED").is_some()
        || bindings.get("AMBIGUOUS").is_some()
        || by_hash
            .values()
            .any(|e| e["ir_status"] == "ERROR" || e["hlsl_status"] == "BACKEND_ERROR");
    let gpu = counts(
        list(&r["gpu_programs"])
            .iter()
            .chain(kernels.iter().copied())
            .filter(|v| ext.get(text(&v["format"])).is_some()),
        "format",
    );
    let totals = json!({"discovered_shaders":discovered,"excluded_shaders":list(&r["excluded_shaders"]).len(),"shaders":shaders.len(),"shaders_all_dxbc_have_candidates":shaders.iter().filter(|s|flag(&s["all_dxbc_have_candidates"])).count(),"materials":list(&r["materials"]).len(),"program_entries":n,"unique_payloads":by_hash.len(),"unique_formats":counts(by_hash.values(),"format"),"entry_formats":formats,"variant_bindings":bindings,"ir_status":counts(by_hash.values(),"ir_status"),"hlsl_status":counts(by_hash.values(),"hlsl_status"),"errors":list(&r["errors"]).len(),"compute_shaders":compute.len(),"compute_programs":kernels.len(),"compute_candidates":kernels.iter().filter(|r|r.get("candidate").is_some()).count(),"gpu_formats":gpu});
    r["summary"] = totals;
    r["status"] = json!(if partial { "PARTIAL" } else { "EXTRACTED" });
}
pub fn run(host: Bridge, mut options: V) -> R<V> {
    let src = path(&options["bundle"])?;
    let root = path(&options["output"])?;
    if !src.is_file() {
        return Err("input file not found".into());
    }
    if root.exists() && (!root.is_dir() || fs::read_dir(&root).map_err(err)?.next().is_some()) {
        return Err("choose a new or empty output directory (no overwrite)".into());
    }
    if !options["fxc"].is_null() || !options["decompiler"].is_null() {
        options["workers"] = json!(1)
    }
    let pool = pool(&options)?;
    for dir in ["programs", "shaders", "materials"] {
        fs::create_dir_all(root.join(dir)).map_err(err)?
    }
    let backend = options["decompiler"]
        .as_str()
        .and_then(|s| Path::new(s).file_name())
        .map(|s| s.to_string_lossy().to_string());
    let mut report = json!({"version":options["version"],"input":src.file_name().unwrap().to_string_lossy(),"input_sha256":file_sha(&src)?,"reader":options["reader"],"target":"Windows/D3D11","status":"IN_PROGRESS","shaders":[],"excluded_shaders":[],"materials":[],"errors":[],"selection":{"include_known":options["include_known"],"include_postprocessing":options["include_postprocessing"],"names":options["shader_name"]},"unique_programs":{},"decompiler_backend":backend,"compute_shaders":[],"gpu_programs":[]});
    let output = root.join("report.json");
    write(&output, &report)?;
    let schema = host.call("open", &options["schema_cache"])?;
    if !options["schema_cache"].is_null() {
        report["schema_cache"] = json!({"sha256":file_sha(&path(&options["schema_cache"])?)?,"exact_type_hash_only":true,"schema_count":schema})
    }
    if flag(&options["probe_modern_source"]) {
        report["source_probe"] = json!({"build":options["version"],"policy":"2022.3 patch-family structural checks only","runtimeQualification":"NOT_RUN"})
    }
    let chosen: BTreeSet<_> = list(&options["shader_object"])
        .iter()
        .map(|p| (text(&p[0]).to_owned(), text(&p[1]).to_owned()))
        .collect();
    let explicit = !chosen.is_empty() || !list(&options["shader_name"]).is_empty();
    let mut included = chosen.clone();
    if explicit {
        let mut catalog = Vec::new();
        let mut names: HashMap<String, Vec<_>> = HashMap::new();
        let mut refs = HashMap::new();
        host.call("reader", &json!({"compute":false,"filter":false}))?;
        loop {
            let row = host.call("next", &V::Null)?;
            if row.is_null() {
                break;
            }
            if row[1] != 48 || !row[2].is_null() {
                continue;
            }
            let id = key(&row[0]);
            let name = if row[3] == "" {
                "Unnamed"
            } else {
                text(&row[3])
            };
            if list(&options["shader_name"]).contains(&json!(name)) {
                included.insert(id.clone());
            }
            catalog.push(json!({"name":name,"folder":folder(&row[0],name)?}));
            names.entry(name.into()).or_default().push(id.clone());
            let md = host.call("metadata", &V::Null)?;
            let mut links = vec![text(&md["m_ParsedForm"]["m_FallbackName"]).to_owned()];
            for (_, _, p) in passes(&md) {
                if p["m_Type"] == 1 {
                    if let Some((target, _)) = text(&p["m_UseName"]).rsplit_once('/') {
                        links.push(target.to_string())
                    }
                }
            }
            refs.insert(id, links);
        }
        let mut stack: Vec<_> = included.iter().cloned().collect();
        while let Some(id) = stack.pop() {
            for link in refs.get(&id).into_iter().flatten() {
                if let Some([one]) = names.get(link).map(Vec::as_slice) {
                    if included.insert(one.clone()) {
                        stack.push(one.clone())
                    }
                }
            }
        }
        report["shader_catalog"] = V::Array(catalog);
    }
    let mut located = BTreeSet::new();
    let filter =
        !explicit && !(flag(&options["include_known"]) && flag(&options["include_postprocessing"]));
    host.call("reader", &json!({"compute":true,"filter":filter}))?;
    let mut table = Vec::new();
    let ops = list(&options["opcodes"]);
    table.extend((ops.len() as u32).to_le_bytes());
    for op in ops {
        let s = text(op);
        table.extend((s.len() as u32).to_le_bytes());
        table.extend(s.as_bytes())
    }
    let mut prefix = 16u32.to_le_bytes().to_vec();
    prefix.extend((table.len() as u32).to_le_bytes());
    prefix.extend(table);
    let mut s = Session {
        host,
        options,
        root,
        report,
        pool,
        prefix,
        attempts: 0,
        discovered: 0,
    };
    if flag(&s.options["progress"]) {
        host.call(
            "progress",
            &json!(format!("SR_POOL rust {}", s.pool.current_num_threads())),
        )?;
    }
    loop {
        let row = host.call("next", &V::Null)?;
        if row.is_null() {
            break;
        }
        let loc = row[0].clone();
        let id = key(&loc);
        let cl = row[1].as_i64().unwrap_or_default();
        if matches!(cl, 48 | 72) && chosen.contains(&id) {
            located.insert(id.clone());
        }
        if !row[2].is_null() {
            push(
                &mut s.report["errors"],
                merge(loc, json!({"error":row[2],"class_id":cl})),
            );
            continue;
        }
        let name = text(&row[3]);
        if cl == 72 {
            if explicit
                && !chosen.contains(&id)
                && !list(&s.options["shader_name"]).contains(&row[3])
            {
                continue;
            }
            let rel = format!("compute/{}", ident(&loc)?);
            let dir = s.root.join(&rel);
            fs::create_dir_all(&dir).map_err(err)?;
            let mut record = merge(loc.clone(), json!({"name":name,"folder":rel,"programs":[]}));
            match host.call(
                "compute",
                &json!([
                    rel,
                    loc["unity_version"] == "2022.3.22f1" && windows(&loc["build_target"])
                ]),
            ) {
                Ok(rows) => {
                    if list(&rows).is_empty() || list(&rows).iter().any(|r| r["status"] == "ERROR")
                    {
                        push(
                            &mut s.report["errors"],
                            merge(
                                loc,
                                json!({"class_id":72,"error":"Incomplete ComputeShader payloads"}),
                            ),
                        )
                    }
                    write(&dir.join("program_index.json"), &rows)?;
                    write(
                        &dir.join("metadata.json"),
                        &host.call("metadata", &json!("compute"))?,
                    )?;
                    record["programs"] = rows;
                }
                Err(e) => push(
                    &mut s.report["errors"],
                    merge(loc, json!({"class_id":72,"error":e})),
                ),
            }
            push(&mut s.report["compute_shaders"], record);
            continue;
        }
        if cl == 21 {
            let file = format!("materials/{}.json", ident(&loc)?);
            let md = host.call("metadata", &V::Null)?;
            write(&s.root.join(&file), &md)?;
            push(
                &mut s.report["materials"],
                merge(
                    loc,
                    json!({"name":name,"shader_ref":md["m_Shader"],"file":file}),
                ),
            );
            continue;
        }
        s.discovered += 1;
        if explicit && !included.contains(&id) {
            continue;
        }
        let name = if name.is_empty() { "Unnamed" } else { name };
        let reason = if !row[4].is_null() {
            row[4].clone()
        } else if !explicit {
            host.call("selection", &json!(name))?
        } else {
            V::Null
        };
        if !reason.is_null() {
            let mut excluded = merge(loc, json!({"name":name,"reason":reason}));
            if !row[4].is_null() {
                excluded["name_only"] = json!(true)
            }
            push(&mut s.report["excluded_shaders"], excluded);
            host.call(
                "progress",
                &json!(format!("SKIP {}: {name}", text(&reason))),
            )?;
            continue;
        }
        let rel = folder(&loc, name)?;
        s.shader(loc, name, &rel, host.call("metadata", &V::Null)?)?;
    }
    for (filename, pid) in chosen.difference(&located) {
        push(
            &mut s.report["errors"],
            json!({"serialized_file":filename,"path_id":pid,"error":"Selected shader object was not found"}),
        )
    }
    summary(&mut s.report, s.discovered, &s.options["extensions"]);
    write(&output, &s.report)?;
    host.call("progress", &json!(format!("{:#}", s.report["summary"])))?;
    Ok(json!(if s.report["status"] == "PARTIAL" {
        1
    } else {
        0
    }))
}
