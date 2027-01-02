//! Only lower structured switches emitted by the lifter. A case must
//! terminate with an unconditional break, with no other control transfers.
use regex::Regex;
use std::fmt::Write;
use std::sync::LazyLock;

static SWITCH: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^([ \t]*)switch \((.+)\) \{$").unwrap());
static CASE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^case (0x[0-9a-f]{8}u):$").unwrap());
static TRANSFER: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\b(?:break|continue|goto)\b").unwrap());

fn rewrite(lines: &[String], i: usize) -> Option<(usize, String)> {
    let head = SWITCH.captures(lines[i].trim_end_matches(['\r', '\n']))?;
    let (indent, expr) = (&head[1], &head[2]);
    let mut cases = Vec::new();
    let mut default = None;
    let mut labels = Vec::new();
    let mut j = i + 1;
    loop {
        let line = lines.get(j)?.trim();
        if line == "}" {
            break;
        }
        if let Some(c) = CASE.captures(line) {
            labels.push(Some(c.get(1)?.as_str()));
            j += 1;
            continue;
        }
        if line == "default:" {
            labels.push(None);
            j += 1;
            continue;
        }
        if line != "{" || labels.is_empty() {
            return None;
        }
        j += 1;
        let start = j;
        let mut depth = 1isize;
        loop {
            let line = lines.get(j)?;
            depth += line.matches('{').count() as isize - line.matches('}').count() as isize;
            if depth <= 0 {
                if depth != 0 || line.trim() != "}" {
                    return None;
                }
                break;
            }
            j += 1;
        }
        let (last, body) = lines[start..j].split_last()?;
        if last.trim() != "break;" || body.iter().any(|s| TRANSFER.is_match(s)) {
            return None;
        }
        if labels == [None] {
            if default.replace(body).is_some() {
                return None;
            }
        } else {
            let values = labels.iter().copied().collect::<Option<Vec<_>>>()?;
            cases.push((values, body));
        }
        labels.clear();
        j += 1;
    }
    if !labels.is_empty() || (cases.is_empty() && default.is_none()) {
        return None;
    }
    let name = format!("facs_switchSelector{i}");
    let mut out = format!("{indent}{{\n{indent}    uint {name} = {expr};\n");
    for (k, (values, body)) in cases.iter().enumerate() {
        let cond = values
            .iter()
            .map(|v| format!("{name} == {v}"))
            .collect::<Vec<_>>()
            .join(" || ");
        let keyword = if k == 0 { "if" } else { "else if" };
        writeln!(out, "{indent}    {keyword} ({cond}) {{").ok()?;
        for line in *body {
            out.push_str(line)
        }
        writeln!(out, "{indent}    }}").ok()?;
    }
    if let Some(body) = default {
        let keyword = if cases.is_empty() { "" } else { "else " };
        writeln!(out, "{indent}    {keyword}{{").ok()?;
        for line in body {
            out.push_str(line)
        }
        writeln!(out, "{indent}    }}").ok()?;
    }
    writeln!(out, "{indent}}}").ok()?;
    Some((j, out))
}

pub(crate) fn lower(source: &str) -> String {
    if !source.contains("switch (") {
        return source.to_owned();
    }
    let mut lines: Vec<_> = source.split_inclusive('\n').map(str::to_owned).collect();
    // Innermost switches first. A replacement never shifts earlier indices.
    for i in (0..lines.len()).rev() {
        if let Some((end, out)) = rewrite(&lines, i) {
            lines.splice(i..=end, out.split_inclusive('\n').map(str::to_owned));
        }
    }
    lines.concat()
}
