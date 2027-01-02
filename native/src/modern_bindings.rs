//! Windows D3D11 parameter records (Unity 2022.3.22f1).
use crate::transform::{Input, ResultBytes};
use std::collections::HashSet;
macro_rules! require {
    ($ok:expr) => {
        if !$ok {
            return Err(());
        }
    };
}
fn count(p: &mut Input) -> Result<usize, ()> {
    let n = p.u32()?;
    require!(n <= 4096);
    Ok(n)
}
// Name alphabet excludes quotes, backslashes and controls, so names can
// be inserted directly into the JSON result.
fn name<'a>(p: &mut Input<'a>, empty: bool) -> Result<&'a str, ()> {
    let n = count(p)?;
    let s = p.take(n)?;
    p.take((4 - n % 4) % 4)?;
    require!(empty || n != 0);
    for (i, &c) in s.iter().enumerate() {
        require!(
            c.is_ascii_alphabetic()
                || matches!(c, b'_' | b'$')
                || i > 0 && (c.is_ascii_digit() || matches!(c, b'.' | b'[' | b']'))
        );
    }
    std::str::from_utf8(s).map_err(|_| ())
}
fn extent(p: &mut Input) -> Result<usize, ()> {
    let n = p.u32()?;
    require!(n <= 65536 && n.is_multiple_of(4));
    Ok(n)
}
fn members(p: &mut Input) -> Result<(String, String), ()> {
    let mut vec = Vec::new();
    let mut mat = Vec::new();
    for _ in 0..count(p)? {
        let key = name(p, false)?;
        let ty = p.u32()?;
        let rows = p.u32()?;
        let cols = p.u32()?;
        let matrix = p.u32()?;
        let array = count(p)?;
        let off = extent(p)?;
        require!(ty <= 2 && (1..=4).contains(&cols) && matrix <= 1);
        let (group, field) = if matrix == 1 {
            require!(rows == 4 && cols == 4 && ty == 0);
            (&mut mat, "m_RowCount")
        } else {
            require!(rows == 1);
            (&mut vec, "m_Dim")
        };
        group.push(format!(r#"{{"resolved_name":"{key}","m_Index":{off},"m_Type":{ty},"m_ArraySize":{array},"{field}":{cols}}}"#));
    }
    Ok((vec.join(","), mat.join(",")))
}
pub fn decode(bytes: &[u8]) -> ResultBytes {
    let mut p = Input(bytes);
    require!(bytes.len() <= 4 << 20 && bytes.len().is_multiple_of(4) && p.u32()? == 202012090);
    let mut buffers = Vec::new();
    let mut cb_names = HashSet::new();
    for _ in 0..count(&mut p)? {
        let key = name(&mut p, true)?;
        let size = extent(&mut p)?;
        let (vec, mat) = members(&mut p)?;
        let mut structs = Vec::new();
        for _ in 0..count(&mut p)? {
            let field = name(&mut p, false)?;
            let off = p.u32()?;
            let array = count(&mut p)?;
            let stride = p.u32()?;
            require!(array > 0 && stride > 0 && off + array * stride <= size);
            let (sv, sm) = members(&mut p)?;
            structs.push(format!(r#"{{"resolved_name":"{field}","m_Index":{off},"m_ArraySize":{array},"m_StructSize":{stride},"m_VectorMembers":[{sv}],"m_MatrixMembers":[{sm}]}}"#));
        }
        if key.is_empty() {
            require!(size == 0 && vec.is_empty() && mat.is_empty() && structs.is_empty());
            continue;
        }
        require!(cb_names.insert(key));
        buffers.push(format!(r#"{{"resolved_name":"{key}","m_Size":{size},"m_VectorParams":[{vec}],"m_MatrixParams":[{mat}],"m_StructParams":[{}]}}"#,structs.join(",")));
    }
    let mut textures = Vec::new();
    let mut bindings = Vec::new();
    let mut resources = Vec::new();
    let mut samplers = Vec::new();
    let mut srv = HashSet::new();
    let mut cb = HashSet::new();
    let mut sampler = HashSet::new();
    let mut names = HashSet::new();
    for _ in 0..count(&mut p)? {
        let key = name(&mut p, true)?;
        let kind = p.u32()?;
        let i = p.u32()?;
        let v = p.u32()? as i32;
        require!(i < 128);
        match kind {
            0 => {
                let dim = p.u32()?;
                require!(
                    !key.is_empty()
                        && matches!(dim, 4 | 6 | 8 | 10)
                        && (-1..=15).contains(&v)
                        && srv.insert(i)
                );
                textures.push(format!(r#"{{"resolved_name":"{key}","m_Index":{i},"m_SamplerIndex":{v},"m_Dim":{},"m_MultiSampled":0}}"#,dim/2));
            }
            1 | 2 => {
                require!(!key.is_empty());
                let group = if kind == 1 {
                    require!(v == 0 && i < 14 && cb.insert(i));
                    &mut bindings
                } else {
                    require!(v == 1 && srv.insert(i) && names.insert(key));
                    &mut resources
                };
                group.push(format!(
                    r#"{{"resolved_name":"{key}","m_Index":{i},"m_ArraySize":1}}"#
                ));
            }
            4 => {
                require!(key.is_empty() && i < 16 && (0..=65535).contains(&v) && sampler.insert(i));
                samplers.push(format!(r#"{{"bindPoint":{i},"sampler":{v}}}"#));
            }
            _ => return Err(()),
        }
    }
    require!(p.0.is_empty());
    let extra = if resources.is_empty() {
        String::new()
    } else {
        format!(r#","m_BufferParams":[{}]"#, resources.join(","))
    };
    Ok(format!(r#"{{"m_ConstantBuffers":[{}],"m_ConstantBufferBindings":[{}],"m_TextureParams":[{}],"m_Samplers":[{}]{extra}}}"#,buffers.join(","),bindings.join(","),textures.join(","),samplers.join(",")).into_bytes())
}

// Only declaration records cross the DLL boundary. Validate every
// instruction length even when it does not contribute to the inventory.
pub fn inventory(stream: &[u8]) -> ResultBytes {
    let mut slots = HashSet::new();
    let mut out = Vec::new();
    crate::dxbc::walk(stream, |_, op, raw| {
        let kind = match op {
            88 | 162 => 0,
            89 => 1,
            90 => 2,
            156..=161 => return Err(()),
            _ => return Ok(()),
        };
        require!(raw.len() == if op == 90 { 12 } else { 16 });
        let mut p = Input(raw);
        let token = p.u32()?;
        let operand = p.u32()?;
        let i = p.u32()?;
        require!(slots.insert((kind, i)));
        let value = match op {
            88 => (token >> 11) & 31,
            90 => 0,
            162 => {
                let stride = p.u32()?;
                require!(
                    token == 0x040000a2
                        && operand == 0x00107000
                        && i < 128
                        && (4..=2048).contains(&stride)
                        && stride % 4 == 0
                );
                stride
            }
            _ => p.u32()?,
        };
        for v in [op, i, value] {
            out.extend((v as u32).to_le_bytes())
        }
        Ok(())
    })?;
    Ok(out)
}
