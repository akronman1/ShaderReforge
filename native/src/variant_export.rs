//! Plan desktop keyword domains. Stage indices always refer to original variants.
use crate::{
    assemble::{ident, strings},
    export::{need, Shader},
    pipeline::*,
};
use serde_json::{json, Value as V};
use std::{
    cmp::Reverse,
    collections::{BTreeMap as Map, BTreeSet as Set},
    sync::LazyLock,
};
type Keys = Set<String>;
type States = Set<Keys>;
type Domain = Map<Keys, Vec<usize>>;
type Scope = Map<String, String>;
type Groups = Vec<(String, Vec<Keys>)>;
type Layout = (Keys, Groups);
const QUAL: &str = "UNITY_2022_3_22F1_D3D11_DECLARATION_MATCH";
const LIMIT: usize = 131072;
fn keys(v: &V) -> Keys {
    strings(v).into_iter().collect()
}
fn words(s: &str) -> Keys {
    s.split_whitespace().map(str::to_owned).collect()
}
fn union<'a>(rows: impl IntoIterator<Item = &'a Keys>) -> Keys {
    rows.into_iter().flatten().cloned().collect()
}
fn stereo(k: &Keys) -> bool {
    k.iter().any(|s| {
        matches!(
            s.as_str(),
            "UNITY_SINGLE_PASS_STEREO" | "STEREO_INSTANCING_ON" | "STEREO_MULTIVIEW_ON"
        )
    })
}
fn inst(k: &Keys) -> bool {
    k.contains("INSTANCING_ON") || k.contains("PROCEDURAL_INSTANCING_ON")
}
pub(crate) fn pairs(v: &V) -> Vec<(String, &V)> {
    if let Some(obj) = v.as_object() {
        return obj.iter().map(|(k, x)| (k.clone(), x)).collect();
    }
    list(v)
        .iter()
        .map(|x| {
            if x.is_object() {
                (text(&x["first"]).into(), &x["second"])
            } else {
                (text(&x[0]).into(), &x[1])
            }
        })
        .collect()
}
fn modes(pa: &V) -> Vec<String> {
    pairs(&pa["m_State"]["m_Tags"]["tags"])
        .into_iter()
        .filter(|(k, _)| k.eq_ignore_ascii_case("lightmode"))
        .map(|(_, m)| text(m).to_ascii_uppercase())
        .collect()
}
struct Pass<'a> {
    pa: &'a V,
    vv: &'a [V],
    ids: Vec<usize>,
}
struct Table {
    rows: Map<Keys, usize>,
    mask: Keys,
}
struct Plan {
    domain: Domain,
    states: States,
    projection: V,
}
impl<'a> Pass<'a> {
    fn new(pa: &'a V, vv: &'a V, si: usize, pi: usize) -> Self {
        let vv = list(vv);
        let ids = vv
            .iter()
            .enumerate()
            .filter(|(_, v)| v["subshader"] == si && v["pass"] == pi)
            .map(|(i, _)| i)
            .collect();
        Self { pa, vv, ids }
    }
    fn all(&self, f: impl Fn(&V) -> bool) -> bool {
        self.ids.iter().all(|i| f(&self.vv[*i]))
    }
    fn table(&self, stage: &str) -> R<Table> {
        let mut rows = Map::<Keys, usize>::new();
        for &i in &self.ids {
            let v = &self.vv[i];
            if v["stage"] != stage {
                continue;
            }
            let k = keys(&v["keywords_from_pass"]);
            if stereo(&k) {
                continue;
            }
            need(
                k.iter().all(|n| ident(n) && n != "_" && n != "__"),
                "unresolved or invalid keyword",
            )?;
            need(
                v["binding_status"] == "MATCHED" && list(&v["candidates"]).len() == 1,
                "unresolved stage variant",
            )?;
            if let Some(&j) = rows.get(&k) {
                let old = &self.vv[j];
                need(
                    old["candidates"] == v["candidates"] && old["bindings"] == v["bindings"],
                    "conflicting hardware-tier variants",
                )?
            } else {
                rows.insert(k, i);
            }
        }
        need(!rows.is_empty(), format!("missing desktop {stage}"))?;
        let observed = union(rows.keys());
        let mut mask = None;
        let mut absent = false;
        for i in rows.values() {
            if let Some(m) = self.vv[*i].get("modern_stage_mask") {
                let m = keys(m);
                need(
                    mask.as_ref().is_none_or(|x| *x == m),
                    "inconsistent stage masks",
                )?;
                mask = Some(m)
            } else {
                absent = true
            }
        }
        need(!absent || mask.is_none(), "inconsistent stage masks")?;
        let mask = mask.unwrap_or_else(|| observed.clone());
        need(observed.is_subset(&mask), "keyword outside stage mask")?;
        Ok(Table { rows, mask })
    }
    fn tables(&self, tess: bool) -> R<Vec<Table>> {
        let mut names = vec!["progVertex", "progFragment"];
        if tess && !self.all(|v| !matches!(text(&v["stage"]), "progHull" | "progDomain")) {
            names.extend(["progHull", "progDomain"])
        }
        if !self.all(|v| v["stage"] != "progGeometry") {
            names.push("progGeometry")
        }
        let mut tables = names
            .into_iter()
            .map(|s| self.table(s))
            .collect::<R<Vec<_>>>()?;
        let active = union(tables.iter().flat_map(|t| t.rows.keys()));
        for t in &mut tables {
            t.mask = &t.mask & &active
        }
        Ok(tables)
    }
    fn scopes(&self, modern: bool) -> R<Scope> {
        let mut out = Scope::new();
        let names = crate::reconstruct::names(self.pa)?;
        for &i in &self.ids {
            let v = &self.vv[i];
            let k = keys(&v["keywords_from_pass"]);
            let idx = v["variant"].as_i64().unwrap_or(-1);
            if idx < 0 || stereo(&k) {
                continue;
            }
            if v.get("modern_group").is_some() {
                let flags = &v["modern_keyword_flags"];
                need(
                    flags.as_object().map_or(0, |m| m.len()) == k.len()
                        && k.iter().all(|n| flags[n] == 0 || modern && flags[n] == 1),
                    "modern keyword scope flags not qualified",
                )?;
                for n in k {
                    let s = if flags[&n] == 1 { "local" } else { "global" };
                    need(
                        out.insert(n.clone(), s.into()).is_none_or(|x| x == s),
                        format!("conflicting modern keyword scope {n}"),
                    )?
                }
            } else {
                let sp = self.pa[text(&v["stage"])]["m_SubPrograms"]
                    .get(idx as usize)
                    .ok_or("list index out of range")?;
                for (field, s) in [
                    ("m_KeywordIndices", "global"),
                    ("m_GlobalKeywordIndices", "global"),
                    ("m_LocalKeywordIndices", "local"),
                ] {
                    for j in list(&sp[field]) {
                        let n = j
                            .as_i64()
                            .and_then(|i| names.get(&i))
                            .ok_or("unresolved keyword scope")?;
                        need(
                            out.insert(n.clone(), s.into()).is_none_or(|x| x == s),
                            format!("conflicting keyword scope {n}"),
                        )?
                    }
                }
            }
        }
        Ok(out)
    }
    fn plan(&self, tables: &[Table], project: bool, partial: bool) -> R<Plan> {
        for t in tables {
            if tables.iter().all(|o| {
                o.mask.is_subset(&t.mask)
                    && t.rows
                        .keys()
                        .map(|k| k & &o.mask)
                        .collect::<States>()
                        .iter()
                        .eq(o.rows.keys())
            }) {
                need(t.rows.len() <= 4096, "variant domain too large")?;
                let domain = t
                    .rows
                    .keys()
                    .map(|k| {
                        (
                            k.clone(),
                            tables.iter().map(|o| o.rows[&(k & &o.mask)]).collect(),
                        )
                    })
                    .collect();
                return Ok(Plan {
                    domain,
                    states: t.rows.keys().cloned().collect(),
                    projection: V::Null,
                });
            }
        }
        need(project, "unpaired desktop variants")?;
        need(
            tables.len() == 2
                && self.all(|v| {
                    matches!(
                        text(&v["modern_qualification"]),
                        QUAL | "UNITY_2022_3_D3D11_SCHEMA_MATCH_SOURCE_UNVALIDATED"
                    ) && matches!(text(&v["stage"]), "progVertex" | "progFragment")
                }),
            "stage projection requires qualified modern VS/PS",
        )?;
        let (a, b) = (&tables[0], &tables[1]);
        let shared = &a.mask & &b.mask;
        let active = &a.mask | &b.mask;
        let masks = self.all(|v| v.get("modern_stage_mask").is_some());
        let qualified = masks && self.all(|v| v["modern_qualification"] == QUAL);
        let independent = (!shared.is_empty() || masks) && a.mask != shared && b.mask != shared;
        let mut domain = Domain::new();
        let mut holes = States::new();
        let (qual, missing) = if !independent {
            need(partial, "stage projection lacks independent shared domain")?;
            need(qualified, "partial pairing requires qualified VS/PS masks")?;
            need(
                a.mask != b.mask && (shared == a.mask || shared == b.mask),
                "partial pairing requires nested stage masks",
            )?;
            let i = usize::from(a.mask != active);
            let full = &tables[i].rows;
            let other = &tables[1 - i].rows;
            need(
                !shared.is_empty() && full.len() <= 4096,
                "invalid partial pairing domain",
            )?;
            let seen: States = full.keys().map(|k| k & &shared).collect();
            need(
                other.len() < seen.len() && other.keys().all(|k| seen.contains(k)),
                "partial pairing would drop both stages",
            )?;
            for (k, &j) in full {
                if let Some(&m) = other.get(&(k & &shared)) {
                    domain.insert(k.clone(), if i == 0 { vec![j, m] } else { vec![m, j] });
                } else {
                    holes.insert(k.clone());
                }
            }
            need(
                domain.len() > 1 && union(domain.keys()) == active,
                "partial pairing loses active keywords",
            )?;
            (
                "PARTIAL_NESTED_STAGE_PROJECTION",
                if i == 0 { "progFragment" } else { "progVertex" },
            )
        } else {
            let axis = |t: &Table| t.rows.keys().map(|k| k & &shared).collect::<States>();
            let (l, r) = (axis(a), axis(b));
            if l != r {
                need(partial, "stage projection shared domains differ")?;
                need(qualified, "partial projection requires modern masks")?;
                need(!shared.is_empty(), "independent stage axes required")?;
                need(
                    l.is_subset(&r) || r.is_subset(&l),
                    "shared gaps on both stages",
                )?;
                let private = |t: &Table| t.rows.keys().map(|k| k - &shared).collect::<States>();
                let (xs, ys) = (private(a), private(b));
                need(
                    l.len() * xs.len() == a.rows.len() && r.len() * ys.len() == b.rows.len(),
                    "incomplete private keyword axis",
                )?;
                need(
                    l.len().max(r.len()) * xs.len() * ys.len() <= 4096,
                    "oversized partial projection",
                )?;
                for common in l.union(&r) {
                    for x in &xs {
                        for y in &ys {
                            let k = &(common | x) | y;
                            if l.contains(common) && r.contains(common) {
                                domain
                                    .insert(k, vec![a.rows[&(common | x)], b.rows[&(common | y)]]);
                            } else {
                                holes.insert(k);
                            }
                        }
                    }
                }
                need(
                    domain.len() > 1 && union(domain.keys()) == active,
                    "partial projection loses active keywords",
                )?;
                (
                    "PARTIAL_SHARED_STAGE_PROJECTION",
                    if l.len() < r.len() {
                        "progVertex"
                    } else {
                        "progFragment"
                    },
                )
            } else {
                let mut buckets = Map::<Keys, Vec<_>>::new();
                for (k, i) in &b.rows {
                    buckets.entry(k & &shared).or_default().push((k, *i))
                }
                for (k, i) in &a.rows {
                    for (j, m) in &buckets[&(k & &shared)] {
                        need(
                            domain.len() < 4096 && domain.insert(k | *j, vec![*i, *m]).is_none(),
                            "ambiguous or oversized stage projection",
                        )?;
                    }
                }
                ("INFERRED_SHARED_STAGE_PROJECTION_NOT_ORIGINAL_PAIRS", "")
            }
        };
        let mut projection = json!({"qualification":qual,"combinedCount":domain.len()});
        if !missing.is_empty() {
            update(
                &mut projection,
                json!({"sharedKeywords":shared,"missingStage":missing,"unmatchedKeywords":holes}),
            )
        }
        holes.extend(domain.keys().cloned());
        Ok(Plan {
            domain,
            states: holes,
            projection,
        })
    }
}
fn fixed(rows: &States) -> Keys {
    let mut fixed = rows.first().cloned().unwrap_or_default();
    for k in rows {
        fixed.retain(|n| k.contains(n))
    }
    fixed
}
fn scope<'a>(s: &'a Scope, k: &str) -> &'a str {
    s.get(k).map(String::as_str).unwrap_or("global")
}
fn size(g: &Groups) -> usize {
    g.iter().fold(1usize, |n, (_, c)| n.saturating_mul(c.len()))
}
fn first(f: &Keys, g: &Groups) -> Keys {
    f | &union(g.iter().map(|(_, c)| &c[0]))
}
fn expanded(f: &Keys, g: &Groups) -> States {
    let mut out = States::from([f.clone()]);
    for (_, c) in g {
        out = out
            .iter()
            .flat_map(|k| c.iter().map(move |v| k | v))
            .collect()
    }
    out
}
fn choices(keys: &Keys, empty: bool) -> Vec<Keys> {
    let mut out = vec![];
    if empty {
        out.push(Keys::new())
    }
    out.extend(keys.iter().map(|n| Keys::from([n.clone()])));
    out
}
fn factor(rows: &States, s: &Scope, sparse: bool, research: bool) -> R<Layout> {
    need(!rows.is_empty(), "empty keyword domain")?;
    let f = fixed(rows);
    let mut remaining = &union(rows) - &f;
    if sparse {
        implicit(&remaining)?
    }
    let mut edges = Map::new();
    for n in &remaining {
        let seen = union(rows.iter().filter(|k| k.contains(n)));
        let mut e = &remaining - &seen;
        if sparse {
            e.retain(|m| scope(s, n) == scope(s, m))
        }
        edges.insert(n.clone(), e);
    }
    let mut groups = Groups::new();
    while !remaining.is_empty() {
        let mut component = Keys::new();
        if sparse {
            let mut order: Vec<_> = remaining.iter().collect();
            order.sort_by_key(|k| Reverse(edges[*k].intersection(&remaining).count()));
            for k in order {
                if component.is_subset(&edges[k]) {
                    component.insert(k.clone());
                }
            }
        } else {
            let mut todo = vec![remaining.first().unwrap().clone()];
            while let Some(k) = todo.pop() {
                if component.insert(k.clone()) {
                    todo.extend(edges[&k].difference(&component).cloned())
                }
            }
            need(
                component
                    .iter()
                    .all(|n| edges[n].len() + 1 == component.len()),
                "sparse keyword domain (nonexclusive dependencies)",
            )?;
        }
        let label = scope(s, component.first().unwrap());
        need(
            component.iter().all(|n| scope(s, n) == label),
            "mixed local/global keyword group",
        )?;
        groups.push((
            label.to_owned(),
            choices(&component, rows.iter().any(|k| k.is_disjoint(&component))),
        ));
        remaining = &remaining - &component;
    }
    // Each distinct state selects exactly one choice per group.
    if !sparse {
        need(
            size(&groups) == rows.len(),
            "sparse keyword domain (missing combinations)",
        )?
    } else {
        need(
            size(&groups) <= if research { LIMIT } else { 4096 },
            "sparse keyword expansion exceeds limit",
        )?;
        if research {
            let chosen = rows.iter().min_by_key(|k| (inst(k), k.len())).unwrap();
            for (_, c) in &mut groups {
                let all = union(c.iter());
                if !inst(&all) {
                    let preferred = chosen & &all;
                    c.sort_by_key(|k| *k != preferred)
                }
            }
        }
        need(
            rows.contains(&first(&f, &groups)),
            "sparse pragma-default combination absent",
        )?;
    }
    Ok((f, groups))
}
fn implicit(keys: &Keys) -> R<()> {
    need(
        !keys.iter().any(|k| k.starts_with("UNITY_PASS_")),
        "dynamic implicit Unity pass keyword",
    )
}
fn coupled(rows: &States) -> Vec<Vec<String>> {
    let mut columns = Map::<Vec<usize>, Vec<String>>::new();
    for k in union(rows) {
        let bits: Vec<_> = rows
            .iter()
            .enumerate()
            .filter_map(|(i, v)| v.contains(&k).then_some(i))
            .collect();
        if bits.len() < rows.len() {
            columns.entry(bits).or_default().push(k)
        }
    }
    let mut result: Vec<_> = columns.into_values().filter(|v| v.len() > 1).collect();
    result.sort();
    result
}

static PROFILES: LazyLock<V> =
    LazyLock::new(|| serde_json::from_str(include_str!("lighting_profiles.json")).unwrap());
fn lighting(mode: &str, rows: &States, s: &Scope, qualified: bool, sparse: bool) -> R<Layout> {
    let seen = union(rows);
    let mut best = None;
    let mut limit = LIMIT + 1;
    for profile in list(&PROFILES[if qualified { "qualified" } else { "legacy" }]) {
        if profile["mode"] != mode {
            continue;
        }
        let u = keys(&profile["keys"]);
        let skip = if qualified {
            keys(&profile["skip"])
        } else {
            &u - &seen
        };
        if !qualified && u.is_disjoint(&seen)
            || u.intersection(&seen).any(|n| scope(s, n) != "global")
        {
            continue;
        }
        let expected: States = list(&profile["rows"])
            .iter()
            .map(keys)
            .filter(|k| qualified || k.is_disjoint(&skip))
            .collect();
        let observed: States = rows.iter().map(|k| k & &u).collect();
        if !observed.is_subset(&expected) || (!qualified || !sparse) && observed != expected {
            continue;
        }
        let rest: States = rows.iter().map(|k| k - &u).collect();
        let Ok((f, mut g)) = factor(&rest, s, false, false).or_else(|e| {
            if sparse {
                factor(&rest, s, true, true)
            } else {
                Err(e)
            }
        }) else {
            continue;
        };
        let descriptor = format!(
            "native:{}:{}",
            text(&profile["pragma"]),
            skip.into_iter().collect::<Vec<_>>().join(",")
        );
        g.insert(0, (descriptor, expected.into_iter().collect()));
        let count = size(&g);
        if count < limit && (sparse || count == rows.len()) {
            best = Some((f, g));
            limit = count;
            if !qualified {
                break;
            }
        }
    }
    best.ok_or_else(|| "no Unity-qualified lighting shortcut covers the domain".into())
}
fn forward(g: &mut Groups, rows: &States, s: &Scope) -> R<()> {
    let lights = words("DIRECTIONAL DIRECTIONAL_COOKIE POINT POINT_COOKIE SPOT");
    if !lights.is_subset(&union(rows))
        || rows.iter().any(|k| k.intersection(&lights).count() != 1)
        || lights.iter().any(|k| scope(s, k) != "global")
    {
        return Ok(());
    }
    let affected: Vec<_> = g
        .iter()
        .filter(|(_, c)| c.iter().any(|k| !k.is_disjoint(&lights)))
        .collect();
    if affected.len() < 2 || affected.iter().any(|(label, _)| label != "global") {
        return Ok(());
    }
    let rest = &union(affected.iter().flat_map(|(_, c)| c)) - &lights;
    if rest.is_empty()
        || !rest.is_subset(&words("SHADOWS_DEPTH SHADOWS_SCREEN SHADOWS_CUBE"))
        || rows.iter().any(|k| k.intersection(&rest).count() > 1)
        || !rows.iter().any(|k| k.is_disjoint(&rest))
    {
        return Ok(());
    }
    g.retain(|(_, c)| c.iter().all(|k| k.is_disjoint(&lights)));
    g.insert(0, ("global".into(), choices(&rest, true)));
    g.insert(0, ("global".into(), choices(&lights, false)));
    need(
        size(g) <= LIMIT,
        "ForwardAdd keyword expansion exceeds limit",
    )
}
fn scoped(g: &mut Groups, d: &Domain, vv: &[V]) {
    let Some((_, row)) = d.first_key_value() else {
        return;
    };
    if row.len() != 2
        || row
            .iter()
            .any(|&i| vv[i].get("modern_stage_mask").is_none())
    {
        return;
    }
    let masks = row
        .iter()
        .map(|&i| keys(&vv[i]["modern_stage_mask"]))
        .collect::<Vec<_>>();
    let mut removed = [Keys::new(), Keys::new()];
    let mut defaults = removed.clone();
    for (label, c) in g {
        let all = union(c.iter());
        if inst(&all) || !matches!(label.as_str(), "local" | "global") {
            continue;
        }
        for (i, suffix) in ["vertex", "fragment"].iter().enumerate() {
            let j = 1 - i;
            if !all.is_subset(&(&masks[i] - &masks[j])) {
                continue;
            }
            let omit = &removed[j] | &all;
            let mut default = defaults[j].clone();
            if !c.iter().any(Keys::is_empty) {
                default.extend(c[0].iter().cloned())
            }
            if d.iter().all(|(k, p)| {
                d.get(&(&(k - &omit) | &default))
                    .is_some_and(|other| other[j] == p[j])
            }) {
                removed[j] = omit;
                defaults[j] = default;
                *label = format!("{}{suffix}", if label == "local" { "local_" } else { "" });
            }
        }
    }
}
fn directives(f: &Keys, g: &Groups) -> Vec<String> {
    let mut out = vec![];
    for (label, c) in g {
        if let Some((pragma, skips)) = label
            .strip_prefix("native:")
            .and_then(|s| s.split_once(':'))
        {
            out.push(format!("#pragma {pragma}"));
            if !skips.is_empty() {
                out.push(format!("#pragma skip_variants {}", skips.replace(',', " ")))
            }
            continue;
        }
        let names: Vec<_> = c
            .iter()
            .map(|k| k.first().map_or("_", String::as_str))
            .collect();
        let suffix = if label == "global" {
            String::new()
        } else {
            format!("_{label}")
        };
        out.push(format!("#pragma multi_compile{suffix} {}", names.join(" ")));
        if (label.ends_with("vertex") || label.ends_with("fragment")) && !names.contains(&"_") {
            let other = if label.ends_with("vertex") {
                "FRAGMENT"
            } else {
                "VERTEX"
            };
            let absent = names
                .iter()
                .map(|n| format!("!defined({n})"))
                .collect::<Vec<_>>()
                .join(" && ");
            out.extend([
                format!("#if defined(SHADER_STAGE_{other}) && {absent}"),
                format!("#define {} 1", names[0]),
                "#endif".into(),
            ])
        }
    }
    for k in f {
        if !k.starts_with("UNITY_PASS_") {
            out.extend([
                format!("#ifndef {k}"),
                format!("#define {k} 1"),
                "#endif".into(),
            ])
        }
    }
    out
}
impl Pass<'_> {
    fn layout(&self, plan: &Plan, modern: bool, sparse: bool, qualified: bool) -> R<Layout> {
        let s = self.scopes(modern)?;
        let rows = &plan.states;
        let modes = modes(self.pa);
        let mode = modes.first().map_or("", String::as_str);
        let light = || lighting(mode, rows, &s, qualified, sparse);
        let (f, mut g) = match factor(rows, &s, false, false) {
            Ok(layout) => layout,
            Err(e)
                if e == "mixed local/global keyword group"
                    && sparse
                    && modern
                    && self.all(|v| v["modern_qualification"] == QUAL) =>
            {
                factor(rows, &s, true, false)?
            }
            Err(e) if e.starts_with("sparse keyword domain") => {
                if modern && sparse && !coupled(rows).is_empty() {
                    match factor(rows, &s, true, true) {
                        Ok(layout) => {
                            if qualified {
                                light()
                                    .ok()
                                    .filter(|(_, g)| size(g) < size(&layout.1))
                                    .unwrap_or(layout)
                            } else {
                                layout
                            }
                        }
                        Err(e) if qualified && e == "sparse keyword expansion exceeds limit" => {
                            light()?
                        }
                        Err(e) => return Err(e),
                    }
                } else {
                    light().or_else(|_| {
                        if sparse {
                            factor(rows, &s, true, true)
                        } else {
                            Err(e)
                        }
                    })?
                }
            }
            Err(e) => return Err(e),
        };
        implicit(&(&union(rows) - &f))?;
        if modern && sparse && qualified && modes.iter().any(|m| m == "FORWARDADD") {
            forward(&mut g, rows, &s)?
        }
        if plan.states.len() != plan.domain.len() {
            need(
                rows.is_subset(&expanded(&f, &g)),
                "unmatched stage states lost from pragma layout",
            )?;
            if !g.iter().any(|(s, _)| s.starts_with("native:")) {
                need(
                    plan.domain.contains_key(&first(&f, &g)),
                    "unmatched partial stage default",
                )?
            }
        } else if modern {
            scoped(&mut g, &plan.domain, self.vv)
        }
        Ok((f, g))
    }
    fn orl(&self, parsed: &V, t: &[Table], plan: &Plan) -> Domain {
        let mut out = Domain::new();
        let rec = &plan.projection;
        if rec["missingStage"] != "progVertex"
            || parsed["m_CustomEditorName"] != "ORL.ShaderInspector.InspectorGUI"
            || !matches!(
                text(&parsed["m_Name"]),
                "orels1/Standard"
                    | "orels1/Standard Glass"
                    | "orels1/Standard Foliage"
                    | "orels1/Standard AudioLink Vertex Animation"
            )
        {
            return out;
        }
        let versions: Vec<_> = list(&parsed["m_PropInfo"]["m_Props"])
            .iter()
            .filter(|p| p["m_Name"] == "INTERNAL_ShaderVersion")
            .map(|p| p["m_DefValue[0]"].as_f64())
            .collect();
        let required = words("DIRECTIONAL LIGHTMAP_ON DIRLIGHTMAP_COMBINED VERTEXLIGHT_ON");
        if versions != [Some(700.)]
            || modes(self.pa) != ["FORWARDBASE"]
            || !required.is_subset(&keys(&rec["sharedKeywords"]))
            || t[0]
                .rows
                .keys()
                .any(|k| k.contains("VERTEXLIGHT_ON") && k.contains("LIGHTMAP_ON"))
        {
            return out;
        }
        for state in list(&rec["unmatchedKeywords"]) {
            let k = keys(state);
            let mut base = k.clone();
            base.remove("VERTEXLIGHT_ON");
            if !required.is_subset(&k) || plan.domain.contains_key(&k) {
                continue;
            }
            let Some(pair) = plan.domain.get(&base) else {
                continue;
            };
            let Some(&j) = t[1].rows.get(&(&k & &t[1].mask)) else {
                continue;
            };
            if t[0].rows.get(&(&base & &t[0].mask)) != Some(&pair[0])
                || t[1].rows.get(&(&base & &t[1].mask)) != Some(&pair[1])
            {
                continue;
            }
            let a = &self.vv[pair[0]];
            let b = &self.vv[j];
            if (&keys(&a["keywords_from_pass"]) | &keys(&b["keywords_from_pass"])) != k
                || b["bindings"] != self.vv[pair[1]]["bindings"]
            {
                continue;
            }
            if [a, b].iter().any(|v| {
                required
                    .intersection(&keys(&v["keywords_from_pass"]))
                    .any(|n| v["modern_keyword_flags"][n] != 0)
            }) {
                continue;
            }
            out.insert(k, vec![pair[0], j]);
        }
        out
    }
}
impl Shader<'_> {
    pub fn domain(&self, si: usize, pi: usize, probe: bool, geometry: bool, tess: bool) -> R<V> {
        let parsed = &self.md["m_ParsedForm"];
        let pa = &parsed["m_SubShaders"][si]["m_Passes"][pi];
        let pass = Pass::new(pa, &self.vv, si, pi);
        let tables = pass.tables(true)?;
        let sparse = flag(&self.project.opts["sparse"]);
        let qualified = !flag(&self.project.opts["compatibility"]);
        let mut plan = pass.plan(&tables, self.modern && sparse, self.modern && qualified)?;
        let (f, g) = pass.layout(&plan, self.modern, sparse, qualified)?;
        let mut reused = States::new();
        if self.modern && !geometry && !tess {
            let optional = if sparse && qualified && !probe {
                pass.orl(parsed, &tables, &plan)
            } else {
                Domain::new()
            };
            let mut cache = std::collections::HashMap::new();
            let mut verify = |pair: &[usize]| {
                let sha = |i: usize| text(&pass.vv[i]["candidates"][0]["sha256"]);
                self.verify_pair(sha(pair[0]), sha(pair[1]), &mut cache)
            };
            for pair in plan.domain.values() {
                verify(pair)?
            }
            for (k, pair) in optional {
                if verify(&pair).is_ok() {
                    reused.insert(k.clone());
                    plan.domain.insert(k, pair);
                }
            }
        }
        let actual: States = plan.domain.keys().cloned().collect();
        let dynamic = &union(&actual) - &f;
        let missing = if sparse {
            &expanded(&f, &g) - &actual
        } else {
            States::new()
        };
        let mut fog = vec![];
        let mut aliases = Map::new();
        if modes(pa)
            .first()
            .is_some_and(|m| matches!(m.as_str(), "SHADOWCASTER" | "DEFERRED" | "PREPASSBASE"))
        {
            for k in dynamic.intersection(&words("FOG_LINEAR FOG_EXP FOG_EXP2")) {
                let alias = format!("FACS_OBSERVED_{k}");
                fog.extend([
                    format!("#if defined({k})"),
                    format!("#define {alias} 1"),
                    "#endif".into(),
                ]);
                aliases.insert(k.clone(), alias);
            }
        }
        let mut rows = vec![];
        for (k, pair) in &plan.domain {
            let condition = if actual.len() == 1 {
                String::new()
            } else if dynamic.is_empty() {
                "1".into()
            } else {
                dynamic
                    .iter()
                    .map(|n| {
                        format!(
                            "{}defined({})",
                            if k.contains(n) { "" } else { "!" },
                            aliases.get(n).unwrap_or(n)
                        )
                    })
                    .collect::<Vec<_>>()
                    .join(" && ")
            };
            rows.push(json!([k, pair, reused.contains(k), condition]))
        }
        let projection = if plan.projection.is_null() {
            vec![]
        } else {
            vec![plan.projection]
        };
        Ok(
            json!({"rows":rows,"groups":g,"dynamic":dynamic,"missing":missing,"projection":projection,"linked":if self.modern{coupled(&actual)}else{vec![]},"fog":fog,"pragmas":directives(&f,&g)}),
        )
    }
}

pub fn inspect(parsed: &V, vv: &V) -> V {
    let mut result = vec![];
    for (si, sub) in list(&parsed["m_SubShaders"]).iter().enumerate() {
        for (pi, pa) in list(&sub["m_Passes"]).iter().enumerate() {
            if pa["m_Type"].as_i64().unwrap_or(0) != 0 {
                continue;
            }
            let mut row = json!({"subshader":si,"pass":pi,"name":text(&pa["m_State"]["m_Name"])});
            let pass = Pass::new(pa, vv, si, pi);
            let inspect = (|| -> R<()> {
                let plan = pass.plan(&pass.tables(false)?, false, false)?;
                let s = pass.scopes(pass.all(|v| {
                    matches!(
                        text(&v["modern_qualification"]),
                        QUAL | "UNITY_2022_3_D3D11_SCHEMA_MATCH_SOURCE_UNVALIDATED"
                    )
                }))?;
                let rows = &plan.states;
                let all = union(rows);
                let f = fixed(rows);
                let dyns = &all - &f;
                let scopes: Map<_, _> = all.iter().map(|n| (n, scope(&s, n))).collect();
                let mut observed = vec![];
                let mut implications = vec![];
                let mut exclusions = vec![];
                for (k, pair) in &plan.domain {
                    let mut item = json!({"keywords":k});
                    for (n, i) in ["vertex", "fragment", "geometry"].iter().zip(pair) {
                        item[*n] = pass.vv[*i]["candidates"][0]["sha256"].clone()
                    }
                    observed.push(item)
                }
                for a in &dyns {
                    for b in &dyns {
                        if a != b && rows.iter().all(|k| !k.contains(a) || k.contains(b)) {
                            implications.push(json!({"if":a,"then":b}))
                        }
                        if a < b && !rows.iter().any(|k| k.contains(a) && k.contains(b)) {
                            exclusions.push(json!([a, b]))
                        }
                    }
                }
                update(
                    &mut row,
                    json!({"scopes":scopes,"fixed":f,"observed":observed,"implications":implications,"exclusions":exclusions}),
                );
                match factor(rows, &s, false, false) {
                    Ok(_) => row["status"] = json!("EXACT_CARTESIAN"),
                    Err(e) => update(&mut row, json!({"status":"SPARSE_BLOCKED","reason":e})),
                }
                Ok(())
            })();
            if let Err(e) = inspect {
                update(&mut row, json!({"status":"UNPAIRED","reason":e}))
            }
            result.push(row)
        }
    }
    json!({"scope":"Observed D3D11 non-stereo pairs, not a reconstruction of missing variants","passes":result})
}

#[cfg(test)]
mod tests {
    use super::*;
    fn stage(stage: &str, mask: &str, state: &str) -> V {
        let k = words(state);
        let flags: Map<_, _> = k.iter().map(|n| (n, 0)).collect();
        json!({"subshader":0,"pass":0,"variant":0,"stage":stage,"modern_group":0,"modern_qualification":QUAL,
 "modern_stage_mask":words(mask),"modern_keyword_flags":flags,"keywords_from_pass":k,
 "candidates":[{"sha256":stage}],"bindings":{},"binding_status":"MATCHED"})
    }
    #[test]
    fn nested_orl_reuse_requires_matching_bindings() {
        let shared = "DIRECTIONAL LIGHTMAP_ON DIRLIGHTMAP_COMBINED VERTEXLIGHT_ON";
        let mut vv = json!([]);
        for k in [
            "DIRECTIONAL",
            "DIRECTIONAL VERTEXLIGHT_ON",
            "DIRECTIONAL LIGHTMAP_ON DIRLIGHTMAP_COMBINED",
        ] {
            push(&mut vv, stage("progVertex", shared, k));
        }
        for k in [
            "DIRECTIONAL",
            "DIRECTIONAL VERTEXLIGHT_ON",
            "DIRECTIONAL LIGHTMAP_ON DIRLIGHTMAP_COMBINED",
            shared,
        ] {
            for extra in ["", " F"] {
                push(
                    &mut vv,
                    stage(
                        "progFragment",
                        &format!("{shared} F"),
                        &format!("{k}{extra}"),
                    ),
                )
            }
        }
        let parsed = json!({"m_Name":"orels1/Standard","m_CustomEditorName":"ORL.ShaderInspector.InspectorGUI","m_PropInfo":{"m_Props":[{"m_Name":"INTERNAL_ShaderVersion","m_DefValue[0]":700.0}]}});
        let pa = json!({"m_State":{"m_Tags":{"tags":{"LightMode":"ForwardBase"}}}});
        for expected in [2, 1] {
            let p = Pass::new(&pa, &vv, 0, 0);
            let t = p.tables(true).unwrap();
            assert!(p.plan(&t, false, false).is_err());
            let plan = p.plan(&t, true, true).unwrap();
            assert_eq!(plan.domain.len(), 6);
            assert_eq!(plan.states.len(), 8);
            assert_eq!(plan.projection["missingStage"], "progVertex");
            assert_eq!(p.orl(&parsed, &t, &plan).len(), expected);
            vv[10]["bindings"] = json!({"different":true});
        }
    }
    #[test]
    fn independent_axes_are_inferred_only_with_opt_in() {
        let vv = json!([
            stage("progVertex", "V", ""),
            stage("progVertex", "V", "V"),
            stage("progFragment", "F", ""),
            stage("progFragment", "F", "F")
        ]);
        let pa = json!({});
        let p = Pass::new(&pa, &vv, 0, 0);
        let t = p.tables(true).unwrap();
        assert!(p.plan(&t, false, false).is_err());
        let plan = p.plan(&t, true, true).unwrap();
        assert_eq!(plan.domain.len(), 4);
        let (f, g) = p.layout(&plan, true, true, true).unwrap();
        assert_eq!(
            directives(&f, &g),
            [
                "#pragma multi_compile_fragment _ F",
                "#pragma multi_compile_vertex _ V"
            ]
        );
    }
    #[test]
    fn sparse_layout_preserves_holes_and_scopes() {
        let rows = States::from([Keys::new(), words("A B")]);
        let s = Scope::from([("A".into(), "local".into())]);
        assert!(factor(&rows, &s, false, false).is_err());
        let (f, g) = factor(&rows, &s, true, true).unwrap();
        assert_eq!(
            &expanded(&f, &g) - &rows,
            States::from([words("A"), words("B")])
        );
        assert_eq!(
            directives(&f, &g),
            [
                "#pragma multi_compile_local _ A",
                "#pragma multi_compile _ B"
            ]
        );
        assert_eq!(coupled(&rows), vec![vec!["A", "B"]]);
    }
    #[test]
    fn hardware_tier_conflicts_block_export() {
        let mut vv = json!([stage("progVertex", "A", "A"), stage("progVertex", "A", "A")]);
        vv[1]["bindings"] = json!({"different":true});
        let pa = json!({});
        let p = Pass::new(&pa, &vv, 0, 0);
        assert_eq!(
            p.table("progVertex").err().unwrap(),
            "conflicting hardware-tier variants"
        );
    }
}
