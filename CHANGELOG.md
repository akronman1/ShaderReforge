# Changelog

## 0.7.0-preview-public.5

- Renamed the standalone Unity Editor tool and CLI to ShaderReforge. Migrates standalone settings and carries forward existing asset GUIDs.
- Added per-object decoding quotas for aggregate values, allocation, payload bytes and depth. Bounded metadata tables, TypeTree strings and nodes, DXBC token IR, and aggregate shader segment and record sizes.
- Hardened GPU identification for DirectX containers, SPIR-V, Unity SMOL-V stage tables and Metal libraries. Text shader recognition continues when an incidental DXBC marker has an invalid container header.
- Added transactional incremental selection exports with stable names and unambiguous UsePass and Fallback resolution. Completed earlier files and Unity GUIDs are preserved.
- New project exports use `Assets/RecoveredShaders` and `Recovered/…`. The legacy mode retains support for older paths and ShaderLab names.
