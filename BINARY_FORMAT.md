# Observed parameter format — Unity 2022.3.22f1 Windows D3D11

Independent reconstruction from the supplied night-world sample, not a general Unity format specification. Integers are signed little-endian 32-bit; names are length-prefixed ASCII with 4-byte alignment.

- Header: `202012090`, constant-buffer count.
- Each buffer: name, byte extent, member count, members, structure count, structures. An empty-name zero-size buffer with zero members is a sentinel; other empty-name layouts are rejected.
- Member: name, type, rows, columns, matrix flag, array count (0 for scalar/nonarray), byte offset. Observed type 0 float, type 1 int. Matrix 4x4; vector one row.
- Structure: name, byte offset, array count, stride, member count, member records.
- Resource count follows buffers. Each record: name, kind, slot, value. Kind 0 texture has additional dimension word (4/6/8/10 correspond to observed 2D/3D/Cube/2DArray); value is sampler slot (-1 = none). Kind 1 CB has zero value. Kind 4 unnamed inline sampler retains raw state integer; exporter must independently qualify it.
- `m_PlayerSubPrograms[3][i]` pairs with `m_ParameterBlobIndices[3][i]` in the same pass/stage. Actual program header GPU type and wrapper keywords must match the metadata. `m_KeywordNames` (shader-level) is separate from pass `m_NameIndices` (resource names).
- CommonParameters are resolved through the pass resource name table. The per-variant blob CB size is authoritative; merged fields must fit and not overlap. The source common CB size can differ.
- Verify exact CB, SRV and sampler declaration slot sets, CB declared register extents, texture dimensions, DXBC stage/profile and hashes. No invented parameter names. See the validation report for the specific runtime checks.

## Scope and stage domains

On this profile, a synthetic bundle and Editor LocalKeyword.isOverridable match m_KeywordFlags 0 (overridable) and 1 (local). Other values or conflicting scopes fail. The VS and PS masks determine which keys can vary in each stage. A missing observed state alone does not establish that a key is stage-private. The optional extended planner joins only compatible projections on shared keys, checks DXBC signatures, component types and masks, and records inferredPair on inferred combinations. A mandatory stage-private enum needs a valid opposite-stage branch even when none of its values is defined there. Such a branch requires invariant opposite-stage output in the plan.

Two separate toggles can have equal columns after stripping. Preserve both material keywords, report missing combinations and keep the compile guard. The Editor build filter only handles coupled local toggles present in every program of an unchanged, explicitly partial modern candidate with a matching plan and coverage file. Its effect is restricted to D3D in this Unity version.

## Sampler and buffer evidence

The 60 measured states are an exact lookup over f + 84w + 512a. In order from zero, f selects Point, Linear or Trilinear, w selects Repeat, Clamp, Mirror or MirrorOnce on all axes, and a selects omitted, Aniso2, Aniso4, Aniso8 or Aniso16. This covers no other combinations of bits. State 1622 equals 2 + 84 + 1536. A conflicting RDEF, duplicate slot, overlap with texture samplers or unknown code blocks the modern export. Emit explicit register(sN) for inline samplers.

Named matrix-containing buffers preserve identity and offsets even when some variants omit a member. Split arrays in $Globals are read only inside their register ranges. The local upper bound inside each range makes the index legal for FXC. Instance indexing retains the actual instance ID. For ShaderLab Integer defaults preserve the original four bytes instead of numerically converting the serialized float value.

Unsupported versions/platforms, ambiguous groups, unsupported resource kinds, missing files, bad hashes, overlaps and inconsistent indices fail closed.
