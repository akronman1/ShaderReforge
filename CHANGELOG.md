# Changelog

## 0.7.0-preview-public.14

- Fit the Results dashboard to docked windows with compact metric rows, circular status markers and responsive spacing.

- Recover a single file or check shaders by name. Show per-file reading and export progress.
- Show recovery outcomes before extraction details.
- In partial mode, propagate observed-only Fallback coverage and verify individual UsePass targets against their plans and source hashes.


## 0.7.0-preview-public.9

- Adds Unity Package Manager Git installation via the package subfolder and resolves the Python backend through PackageInfo for cached/embedded packages. The UnityPackage installation remains available.

- Adds the opt-in source probe for Unity 2022.3 patch sources, with exact embedded schema matching, DXBC SHA-256 inventory, provenance and explicit diagnostics.
- Adds separate inventory of Shader and ComputeShader objects; compute reconstruction is not qualified.
- Includes Results UI: recovery status totals, search, filters, diagnostics and report links (RU/EN). Hotfix 1 normalizes missing and invalid report paths when reopening the dashboard.
- Maintainer confirmed local KF3 shader recovery. This is still a preview; complete binary coverage and GPU equivalence are not asserted.
- Consolidates documentation for public distribution. OSL-3.0 and third-party notices are unchanged.

## 0.7.0-preview-public.8

- Adds opt-in PlayerSubPrograms reconstruction in the Editor and CLI for Unity 2022.3.22f1 Win64 D3D11. Checks parameter indices, hashes, common layouts, stage masks, keyword scopes and signatures.
- Maps 60 measured inline sampler codes, including 1622, and preserves their explicit sampler slots.
- Keeps dependent toggles distinct, records partial coverage and filters unsupported split states in eligible D3D builds. Marks inferred VS/PS combinations and exact UsePass dependencies separately.
- Restores paired ordinary and instanced properties, ShaderLab flags and Integer defaults. Rebuilds modern HLSL from verified DXBC, bounds split array reads and shares identical sections.
- Includes large LZMA handling from the development series, synthetic probes, Unity stage validation and a deterministic release builder. See the [validation notes](docs/REFERENCE.md#validation) for limits.

## 0.7.0-preview-public.7

- Applies the bounded name scan before decoding shaders excluded by Decompile All filters. Explicit selection and its dependencies keep the existing object reader and limits.
- Supports the observed Unity lightmap HDR, shadow color and META layouts. Boolean reads retain the verified opcode and lane checks.
- Uses measured Built-in D3D11 keyword profiles for eligible ForwardBase and ForwardAdd passes. Missing combinations in observed-only exports remain explicit errors.
- Shares identical HLSL sections while retaining exact per-keyword dispatch and validation markers.
- Includes the public.6 Editor fixes for invalid selection paths, interpreter launch errors and asynchronous IMGUI layout.

## 0.7.0-preview-public.6

- Restored independent, persistent Editor toggles to exclude known Unity built-in shader names and Hidden/PostProcessing shaders from Decompile All. Both default to enabled. Explicit selections and their dependencies retain the previous behavior.
- Added four exact known built-in names, including the legacy additive-soft particle shader and its older name. Modified Standard shader names remain eligible.
- Updated CLI version and package documentation. The report schema version remains unchanged. Historical manifests and reports apply only to the versions they describe.

## 0.7.0-preview-public.5

- Renamed the standalone Unity Editor tool and CLI to ShaderReforge. Migrates standalone settings and carries forward existing asset GUIDs.
- Added per-object decoding quotas for aggregate values, allocation, payload bytes and depth. Bounded metadata tables, TypeTree strings and nodes, DXBC token IR, and aggregate shader segment and record sizes.
- Hardened GPU identification for DirectX containers, SPIR-V, Unity SMOL-V stage tables and Metal libraries. Text shader recognition continues when an incidental DXBC marker has an invalid container header.
- Added transactional incremental selection exports with stable names and unambiguous UsePass and Fallback resolution. Completed earlier files and Unity GUIDs are preserved.
- New project exports use `Assets/RecoveredShaders` and `Recovered/…`. The legacy mode retains support for older paths and shader names.
