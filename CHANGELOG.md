# Changelog

## 0.7.0-preview-public.6

- Restored independent, persistent Editor toggles to exclude known Unity built-in shader names and Hidden/PostProcessing shaders from Decompile All. Both default to enabled. Explicit selections and their dependencies retain the previous behavior.
- Added four exact known built-in names, including the legacy additive-soft particle shader and its older name. Modified Standard shader names remain eligible.
- Updated CLI version and package documentation. The report schema version remains unchanged. The public.5 PACKAGE_MANIFEST.json and TEST_REPORT_RU.md describe the historical public.5 distribution, not public.6.

## 0.7.0-preview-public.5

- Renamed the standalone Unity Editor tool and CLI to ShaderReforge. Migrates standalone settings and carries forward existing asset GUIDs.
- Added per-object decoding quotas for aggregate values, allocation, payload bytes and depth. Bounded metadata tables, TypeTree strings and nodes, DXBC token IR, and aggregate shader segment and record sizes.
- Hardened GPU identification for DirectX containers, SPIR-V, Unity SMOL-V stage tables and Metal libraries. Text shader recognition continues when an incidental DXBC marker has an invalid container header.
- Added transactional incremental selection exports with stable names and unambiguous UsePass and Fallback resolution. Completed earlier files and Unity GUIDs are preserved.
- New project exports use `Assets/RecoveredShaders` and `Recovered/…`. The legacy mode retains support for older paths and shader names.
