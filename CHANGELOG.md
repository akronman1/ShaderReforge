# Changelog

## 0.8.0

- Switch from public.27 to semantic versioning. Use minor releases for new features and patch releases for fixes.
- Use the Unity package version for CLI output, analysis and export reports, and release archives.

## 0.7.0-preview-public.27

- Use a scrolling shader catalog with local search, filters, multi-selection and a side panel in the main editor window.
- Resolve large shader names with the same bounded scan as extraction. Show compute objects through a separate filter.
- Preview desktop variant counts directly from shader metadata on first open. Prefer validation plans from matching exports when available.

## 0.7.0-preview-public.26

- Show a compact report toolbar, five metrics, a continuously scrolling shader list and a selection inspector in Unity.
- Include excluded shader names from matching analysis reports. Focus the first blocker and show unresolved Fallback references. Move checks and file commands to the overview and menu.

## 0.7.0-preview-public.25

- Adapt both Unity Editor windows to wide and narrow docks. Place recovery options beside or below the browser and share the language preference.
- Open export reports in a searchable table. Inspect variant counts per pass, dependencies, diagnostics and validation actions alongside the selected shader. Keep the overview available as a separate tab.

## 0.7.0-preview-public.24

- Recover additional ORL lightmapped ForwardBase combinations in experimental modern observed-sparse exports. Preserve the recorded fragment program and borrow the vertex program from the matching state without VERTEXLIGHT_ON.
- Record reuse in ExportReport.json and ValidationPlan.json. Show the count in the Unity dashboard and retain inferred status.

## 0.7.0-preview-public.23

- Pair complete private vertex and fragment keyword axes across matching shared states in modern observed-only exports. Report unmatched tuples and keep explicit error branches.
- Try qualified lighting shortcuts when a generic sparse layout exceeds the expansion cap.
- Support instanced four-stage tessellation with checked instance IDs and Unity PerDraw0 matrices. Track emitted helper functions with their owning stage.

## 0.7.0-preview-public.22

- Expand the exact-name exclusion list to include 202 runtime and 92 editor shaders from Unity 2022.3.22f1. Keep five legacy particle aliases.
- Keep explicit selection available and exclude editor-only names from built-in player dependency resolution.

## 0.7.0-preview-public.21

- Decode type 2 buffer bindings from Unity 2022.3.22f1 D3D11 player subprograms. Verify structured SRV declarations and slot ownership against DXBC.
- Recover procedural particle and visibility buffers while preserving the original stride and variant-specific names.
- Handle two-matrix PerDraw0 arrays with LOD fade in the ninth register.

## 0.7.0-preview-public.20

- Recover the Built-in Terrain patch buffer with its original per-draw object matrix and support global dynamic lightmap transforms in instanced variants.
- Handle split SpeedTree instancing buffers, LOD fade, and billboard camera and batch properties.
- Validate the two observed vertex-light parameter layouts for Terrain details.

## 0.7.0-preview-public.19

- Restore Any texture dimensions and named ShaderLab dependencies for the modern profile.
- Resolve two transparent VertexLit aliases and disambiguate duplicate shader names using local serialized object references.
- Mark partial UsePass and dependency references, including verified engine names, as experimental when sparse mode is enabled.

## 0.7.0-preview-public.18

- Recover compatible vertex and fragment pairs in partial mode when one verified stage mask covers all active keywords and the opposite stage lacks some shared states.
- Separate the mandatory ForwardAdd light enum from optional shadows when sparse groups mix them.
- Preserve missing states as guarded holes and report the absent stage and affected keywords. Mark these candidates as inferred in Results. Strict mode is unchanged.

## 0.7.0-preview-public.17

- Lift straight-line cs_5_0 float arithmetic, structured loads, float4 image stores, group indices and synchronized shared memory for supported layouts.
- Omit identity swizzles and redundant full destination masks for graphics registers.
- Expand the D3D11 test bundle and compare recovered kernels against original dispatches and expected values.

## 0.7.0-preview-public.16

- Give stage fields semantic names and simplify complete float matrix row reads.
- Browse and extract ComputeShader variants. Emit experimental D3D11 candidates for a subset of scalar uint kernels.
- Preserve additional GPU payloads separately. Resolve D3D11 graphics programs for the tested Win64 D3D11, GLCore, Vulkan slot order.

## 0.7.0-preview-public.15

- Check imports in Results and optionally verify planned keyword branches and compile their stages on Unity 2022.3.22f1 Win64 D3D11 Built-in. Show failures separately from reconstruction status.
- Recover mixed local and global exclusive keyword choices in partial mode when the default is observed. Reject missing combinations.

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
