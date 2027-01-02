use crate::{dxbc, hlsl, variants};

#[test]
fn stencil_face_overrides_are_unambiguous() {
    use crate::render::stencil;
    use serde_json::json;
    let mut state = json!({
        "fogMode":-1,
        "stencilRef":{"name":"_Stencil"},
        "stencilOp":{"comp":{"val":3.0}},
        "stencilOpBack":{"pass":{"val":2}}
    });
    assert_eq!(
        stencil(&state).unwrap(),
        json!([
            "Stencil {",
            " Ref [_Stencil]",
            " ReadMask 255",
            " WriteMask 255",
            " Comp Equal",
            " PassBack Replace",
            "}"
        ])
    );
    state["stencilOpBack"]["comp"] = json!({"val":4});
    assert_eq!(
        stencil(&state).unwrap_err(),
        "ambiguous common and face stencil state"
    );
    state["fogMode"] = json!(2);
    assert_eq!(stencil(&state).unwrap_err(), "explicit fog state");
}

fn words(items: &[u32]) -> Vec<u8> {
    items.iter().flat_map(|x| x.to_le_bytes()).collect()
}

#[test]
fn custom_data_and_unknown_opcode() {
    let input = words(&[0x50, 6, 53, 3, 0xffffffff, 0x010007ff]);
    let out = dxbc::instructions(&input).unwrap();
    assert_eq!(out[..28], words(&[24, 2, 53, 3, 5, 2047, 1]));
    assert_eq!(&out[28..], b"00000035 00000003 ffffffff 010007ff ");
    for n in 0..input.len() {
        assert!(dxbc::instructions(&input[..n]).is_err());
    }
    assert!(dxbc::instructions(&words(&[80, 4, 53, 5])).is_err());
    assert!(dxbc::instructions(&words(&[80, 3, 0])).is_err());
}

fn tables(rows: &[(u64, &[u64])]) -> Vec<u8> {
    let mut packet = words(&[rows.len() as u32]);
    for &(mask, keys) in rows {
        packet.extend(mask.to_le_bytes());
        packet.extend((keys.len() as u32).to_le_bytes());
        for key in keys {
            packet.extend(key.to_le_bytes());
        }
    }
    packet
}

#[test]
fn complete_domain_required() {
    let paired = tables(&[(1, &[1, 0]), (3, &[0, 1, 2]), (0, &[0])]);
    assert_eq!(
        variants::pairs(&paired, false).unwrap(),
        words(&[1, 1, 0, 0, 0, 1, 0, 1, 2, 0])
    );
    let lost = tables(&[(1, &[0]), (3, &[0, 1, 2])]);
    assert!(variants::pairs(&lost, false).is_err());
    let independent = tables(&[(1, &[0, 1]), (2, &[0, 2])]);
    assert!(variants::pairs(&independent, false).is_err());
    assert_eq!(
        variants::pairs(&independent, true).unwrap(),
        words(&[0, 0, 0, 1, 1, 0, 1, 1])
    );
}

#[test]
fn join_has_a_hard_limit() {
    let a: Vec<_> = (0..65u64).collect();
    let b: Vec<_> = (0..65u64).map(|v| v << 8).collect();
    assert!(variants::pairs(&tables(&[(255, &a), (0xff00, &b)]), true).is_err());
}

#[test]
fn matrix_simplification_keeps_swizzles() {
    let mut packet = words(&[0]);
    packet.extend(b"asfloat(asuint(transpose(_M)[3]).xyzw);asfloat(asuint(transpose(M)[0]).wxyz);");
    assert_eq!(
        hlsl::stage(&packet).unwrap(),
        b"transpose(_M)[3];asfloat(asuint(transpose(M)[0]).wxyz);"
    );
}

#[test]
fn keyword_order() {
    let mut p = words(&[2, 2, 1]);
    p.push(b'A');
    p.extend(words(&[1]));
    p.push(b'B');
    p.extend(2u64.to_le_bytes());
    p.extend(1u64.to_le_bytes());
    assert_eq!(
        hlsl::selectors(&p).unwrap(),
        b"#if !defined(A) && defined(B)\n#elif defined(A) && !defined(B)"
    );
    p.pop();
    assert!(hlsl::selectors(&p).is_err());
}
