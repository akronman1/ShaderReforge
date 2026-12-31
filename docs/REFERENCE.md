# Technical reference

## Supported formats

| Input | Open / list internal files | Object index and metadata | GPU payload access | HLSL / ShaderLab |
|---|---|---|---|---|
| UnityFS v6–8, embedded TypeTree | Native | Native for SerializedFile 17, 21 and 22 | Native for readable shader wrappers | DXBC with supported bindings |
| Standalone SerializedFile 17, 21, 22 | Native | Native with embedded TypeTree | Same shader wrappers as UnityFS | Same DXBC backend |
| Stripped TypeTree | Native for supported envelopes | Native IDs and class table. Optional UnityPy for names and fields when its type database matches | Via UnityPy on matching layouts | DXBC, subject to the same binding rules |
| UnityRaw v1–5 / UnityWeb v1–5 | Optional reader path. Implemented envelope range, fixture-tested on v3 | UnityPy on recognized serialized entries | Via UnityPy if layout is recognized | DXBC if bindings are supported |
| UnityRaw/UnityWeb v6, UnityArchive, encrypted or unknown envelopes | No | No | No | No |
| Other serialized revisions 9–22 | Header detection | UnityPy where supported, coverage depends on revision and class | Layout-dependent | DXBC if bindings are supported |
| `.assets`, CAB names, custom suffix, no suffix | Same as the detected container or serialized header | Same as detected format | Same as detected format | Same as detected format |

UnityFS block modes are None, LZMA, LZ4 and LZ4HC. The native reader limits input and the declared expanded bundle to 2 GiB and uses a memory map with selective block reads. It also bounds metadata, blocks, object decoding and table counts. A large LZMA block may cover the whole input, and that block is decoded as a unit. The optional reader accepts up to 256 MiB of input and expanded bundle data. Legacy UnityRaw/UnityWeb envelopes are read as one stream. Internal names are display labels and identifiers. The browser does not extract them to disk.

| GPU format | Browser recognition | Decompilation |
|---|---|---|
| DXBC | Bounded container and SHDR/SHEX token header | Native DXBC backend. Existing rules gate ShaderLab generation |
| DXIL | Bounded DXIL program and bitcode headers in a DirectX container | No |
| SPIR-V | SPIR-V header and instruction framing or bounded Unity Vulkan SMOL-V stage extents | No |
| GLSL / GLES | Source text with recognized directives. GLES syntax or Unity GPU type distinguishes ES | No |
| Metal | MTLB header with declared file and section bounds or recognizable Metal source | No |
| Unknown | Unrecognized data or unsupported program wrapper | No |

Opening or indexing an asset does not invoke decompilation. GPU classification reads one shader on request. The browser reads external references as identifiers and does not import referenced assets or execute scripts from inputs. Modern player-specific parameter layouts can be browsed and classified even where the existing variant binder cannot generate ShaderLab. Bundle build target is displayed as metadata and is not the backend selector.

[Unity Shader Import settings](https://docs.unity.cn/Manual/class-ShaderImporter.html) · [SMOL-V format](https://github.com/aras-p/smol-v)

## Reader limits

The native reader bounds serialized metadata ranges. Per-file limits include 200,000 TypeTree nodes and 500,000 object index entries. Each object has quotas for aggregate values, estimated Python allocation, captured bytes and nesting. Packed byte arrays have a separate payload budget. The optional UnityPy reader uses the same object decoder. Supported native revisions are preflighted before UnityPy indexes them.

The shader reader limits segment counts, expanded segment bytes and cumulative record bytes per shader. DXBC IR has token, instruction and signature quotas. A recognized GPU header indicates a structurally plausible payload. Raw SMOL-V streams expose a decoded size in their header. The Unity Vulkan wrapper additionally identifies the bounds of each encoded stage.

[DXIL header](https://github.com/microsoft/DirectXShaderCompiler/blob/main/include/dxc/DxilContainer/DxilContainer.h) · [SPIR-V binary format](https://registry.khronos.org/SPIR-V/specs/unified1/SPIRV.html#_physical_layout_of_a_spir_v_module_and_instruction) · [Metal library format observations](https://github.com/YuAo/MetalLibraryArchive)

## PlayerSubPrograms

Opt in with `--modern` for the [measured parameter layout](#observed-parameter-format). Qualification covers Unity 2022.3.22f1, StandaloneWindows64, Built-in RP, D3D11 VS and PS. A successful browser classification or analysis does not imply exportability. The normal modern planner requires complete coverage. With `--observed-sparse`, separate statuses distinguish partial coverage, inferred stage pairs and exact named-pass dependencies. Unsupported layouts and unknown sampler states remain blocked.

## Lighting keyword domains

The default exporter only uses lighting shortcuts with measured Editor keyword inventories for Windows D3D11, Unity 2022.3.22f1, Built-in RP. The exporter checks the complete set of observed stage pairs and rejects ambiguous bindings. Legacy export keeps previous namespace and planner behavior for regression and existing projects. Observed-only export continues to reject extra combinations at compile time. If the built-in shader filter is disabled, extremely large Standard metadata can exceed the existing decode budget.

## Newer source versions

The source probe is an opt-in CLI path for final Unity 2022.3 patch releases. It inventories unmodified DXBC, records source-file/object/variant provenance and stages candidate ShaderLab outside Unity. It does not change Unity version headers. Example (run from the repository root; choose fresh output directories outside the input tree):

```powershell
python tools/source_probe.py test "path/to/input" "path/to/probe-output" --collect-schemas --store-dxbc
python tools/source_probe.py inventory "path/to/corpus" "path/to/inventory-output" --additional-root "path/to/extra-inputs" --schema-cache "path/to/probe-output/schemas/schemas.json" --store-dxbc
```

Optional: `--expected-names-file`, `--required-names-file`, `--expect-shader-names`, `--input-list`, `--reference` (requires UnityPy), or `--reader unitypy`. Run `python tools/source_probe.py --help` for current options. The inventory stores hashes and references in SQLite, emits diagnostics and a greedy binary-coverage report; it does not prove that unresolved objects or streams are covered. ComputeShader inventory is separate; reconstruction as .compute is not qualified. The native reader requires exact embedded schema matches for stripped objects; unsupported layouts fail explicitly.

Exit codes: 0 = offline test conditions met; 1 = incomplete or blocked result; 2 = tool error. A candidate is not a GPU-equivalence guarantee. Compile and compare in an isolated Unity project with `tools/check_stages.py` and `tools/verify_stages.py` as applicable.


### Архитектура и ограничения

- UnityFS 6/7/8 и native SerializedFile 17/21/22 уже были поддержаны. Чтение по сигнатуре, а не расширению. Старый FACS Universal и текущий ShaderReforge используют Python-ядро; C# — интеграция Unity Editor. Новый код переиспользует ядро, не запускает AssetBundle.LoadFromFile и не требует обновлять редактор.
- В public.8 проверка `modern_bindings.build` жестко ограничивала исходную версию 2022.3.22f1; `shader_decompiler.run` даже не вызывал квалификатор для других версий. Новый `--probe-modern-source` разрешает **попытку** проверенного формата для финальных patch-релизов 2022.3.xfy. Не изменяет исходные заголовки. Сохраняются проверки параметрического заголовка 202012090, групп, масок, ключей, реальных DXBC-деклараций, типов ресурсов, диапазонов и SHA-256. Многоплатформенные современные таблицы, иные форматы и неизвестные типы остаются блокировками.
- `UNITY_2022_3_D3D11_SCHEMA_MATCH_SOURCE_UNVALIDATED` — совпадение структуры, не доказательство семантики исходной версии. Маппинг семплеров и флагов исходного patch-релиза отмечен как непроверенный. Автоматический экспорт в Assets для этой квалификации запрещен. Существующий профиль 2022.3.22f1 сохранен.
- Реестр native-схем `schemas.json` строится только из реально встроенных type trees. Ключ: serialized format, точная Unity-версия, build target, endian, Class ID, stripped type flag, script index, 128-битный type hash. Конфликтующий ключ исключается. Неполные объекты не принимаются; совпадение схемы и полное потребление байтов проверяются. При отсутствии точной встроенной схемы — явный отказ или отдельный необязательный UnityPy fallback. UnityPy не требуется для native режима.
- `tools/source_probe.py`: SQLite-учет всех исходных контейнеров, объектов Shader (48) и ComputeShader (72), Path ID, SHA-256 входа, shader program slot, blob index, segment, raw entry hash, DXBC hash, pass/stage/variant, keyword indices, параметрические ссылки. Код сохраняется в CAS по SHA-256 с проверкой исходного диапазона. Для ComputeShader извлекаются только валидные CS DXBC из явных полей `code` / `m_Code`; сериализованные сведения о kernel/вариантной карте сохраняются, но их семантика и восстановление .compute не квалифицированы. Статусы отдельно.
- Bundle-ресурсы и внешние `.resS` / `.resource` не принимаются за Shader по расширению. Сопутствующие потоки перечисляются/учитываются и не модифицируются. Автоматическое разрешение внешних shader program streams пока не реализовано, так как не наблюдалось соответствующей схемы. Не выдавать учет потоков за полноценное извлечение из внешних ссылок.
- Greedy set cover покрывает все **обнаруженные** SHA-256, не просто имена. Не гарантирует математический минимум; не может доказать покрытие неразобранных файлов/программ. Все частичные результаты и блокировки остаются в БД/отчетах.

## Migration
For public.5, public.6 or public.7, import the current package over Assets/ShaderReforge. Back up local edits to the tool first. Existing recovered assets stay where they are.

Use a fresh analysis to capture the new property and binding metadata. Existing published shaders are preserved on repeated exports. Compare regenerated shaders in an isolated project. For public.3 and public.4 follow these steps.

1. Close Unity and back up the project.
2. Move the old standalone folder and its adjacent .meta together to a backup outside Assets and Packages. Use `Assets/FACSShaderDecompiler` for FACS Shader Decompiler public.3 or `Assets/UnityShaderDecompiler` for Unity Shader Decompiler public.4. Back up any personal files or edits inside the old product folder before importing.
3. Open Unity, wait for the Editor to finish refreshing the previous installation, import the current package and open **Tools → ShaderReforge**. The package uses the same asset GUIDs for the existing standalone files and folders.
4. In **Python and export options**, verify the interpreter and external backend. On first open ShaderReforge reads the most recent available standalone preferences.

For the integrated public.2 FACS Shader Decompiler, use its installation manifest to identify the decompiler files. The public.2 installation manifest is at `FACS_ShaderDecompiler_Install/manifest.json`. Back up only the four decompiler-owned Editor scripts listed there and their .meta files: `FACSShaderDecompilerWindow.cs`, `FACSLongEnumDrawer.cs`, `FACSShaderValidation.cs` and `FACSShaderVariantValidation.cs`. Leave original FACS Utilities files and any pre-existing files in their package.

Keep existing scenes, materials, caches, recovered shaders and .meta files. The `FACSLongEnum` ShaderLab drawer and HLSL symbols used in earlier exports retain their identifiers. Choose **Use legacy export paths and shader names** if new recoveries should continue under `Assets/FACSRecoveredShaders` and `FACS/Recovered/…`.

For rollback, close Unity, move `Assets/ShaderReforge` and its .meta outside Assets and restore the old directory and .meta to their former paths.

## Observed parameter format

Unity 2022.3.22f1 Windows D3D11.

Independent reconstruction from the supplied night-world sample, not a general Unity format specification. Integers are signed little-endian 32-bit; names are length-prefixed ASCII with 4-byte alignment.

- Header: `202012090`, constant-buffer count.
- Each buffer: name, byte extent, member count, members, structure count, structures. An empty-name zero-size buffer with zero members is a sentinel; other empty-name layouts are rejected.
- Member: name, type, rows, columns, matrix flag, array count (0 for scalar/nonarray), byte offset. Observed type 0 float, type 1 int. Matrix 4x4; vector one row.
- Structure: name, byte offset, array count, stride, member count, member records.
- Resource count follows buffers. Each record: name, kind, slot, value. Kind 0 texture has additional dimension word (4/6/8/10 correspond to observed 2D/3D/Cube/2DArray); value is sampler slot (-1 = none). Kind 1 CB has zero value. Kind 4 unnamed inline sampler retains raw state integer; exporter must independently qualify it.
- `m_PlayerSubPrograms[3][i]` pairs with `m_ParameterBlobIndices[3][i]` in the same pass/stage. Actual program header GPU type and wrapper keywords must match the metadata. `m_KeywordNames` (shader-level) is separate from pass `m_NameIndices` (resource names).
- CommonParameters are resolved through the pass resource name table. The per-variant blob CB size is authoritative; merged fields must fit and not overlap. The source common CB size can differ.
- Verify exact CB, SRV and sampler declaration slot sets, CB declared register extents, texture dimensions, DXBC stage/profile and hashes. No invented parameter names. See the validation section below for the scope of runtime checks.

## Scope and stage domains

On this profile, a synthetic bundle and Editor LocalKeyword.isOverridable match m_KeywordFlags 0 (overridable) and 1 (local). Other values or conflicting scopes fail. The VS and PS masks determine which keys can vary in each stage. A missing observed state alone does not establish that a key is stage-private. The optional extended planner joins only compatible projections on shared keys, checks DXBC signatures, component types and masks, and records inferredPair on inferred combinations. A mandatory stage-private enum needs a valid opposite-stage branch even when none of its values is defined there. Such a branch requires invariant opposite-stage output in the plan.

Two separate toggles can have equal columns after stripping. Preserve both material keywords, report missing combinations and keep the compile guard. The Editor build filter only handles coupled local toggles present in every program of an unchanged, explicitly partial modern candidate with a matching plan and coverage file. Its effect is restricted to D3D in this Unity version.

## Sampler and buffer evidence

The 60 measured states are an exact lookup over f + 84w + 512a. In order from zero, f selects Point, Linear or Trilinear, w selects Repeat, Clamp, Mirror or MirrorOnce on all axes, and a selects omitted, Aniso2, Aniso4, Aniso8 or Aniso16. This covers no other combinations of bits. State 1622 equals 2 + 84 + 1536. A conflicting RDEF, duplicate slot, overlap with texture samplers or unknown code blocks the modern export. Emit explicit register(sN) for inline samplers.

Named matrix-containing buffers preserve identity and offsets even when some variants omit a member. Split arrays in $Globals are read only inside their register ranges. The local upper bound inside each range makes the index legal for FXC. Instance indexing retains the actual instance ID. For ShaderLab Integer defaults preserve the original four bytes instead of numerically converting the serialized float value.

Unsupported versions/platforms, ambiguous groups, unsupported resource kinds, missing files, bad hashes, overlaps and inconsistent indices fail closed.

## Validation

- The public.8 baseline was tested on Unity 2022.3.22f1, Windows D3D11, Built-in RP: 37/37 shader imports, 341/341 property checks and 2,460/2,460 GPU-stage compilation requests. 144 stage combinations remained inferred, and whole-scene visual equivalence was not established.
- The public.9 source probe was regression-tested against earlier exports, with 37/37 and 11/11 reconstructed ShaderLab hashes matching. The maintainer subsequently confirmed local recovery from newer-version resources. Full binary coverage, compute semantics, external resource streams and independent visual/GPU equivalence across Unity versions are not established.
- The integrated Results UI hotfix was reviewed and the package manifest and 62 Python tests were verified; Unity GUI was not rerun in the publication environment.
- Source evidence is retained in [public.8 validation](validation/public8.json) and [public.9 development validation](validation/public9-source-probe.json). These are historical snapshots, not fresh measurements of this release; the local source-root path was redacted.

## Results checks in public.15

Use Unity 2022.3.22f1 with Windows x64 selected, D3D11 and Built-in RP. The dashboard inspects candidates under the current project's Assets folder after opening a report. A successful import means the asset loads under the expected name, is supported and has no Unity shader errors. External exports and blocked rows are skipped.

Check variants reads the version 1 validation plan, checks the source hash and pass layout, then preprocesses each planned stage and checks its branch marker where present. It compiles each stage with the recorded keywords. Calls run one at a time on the Editor thread. A heavy compiler call can take several seconds. Stop takes effect between calls. Counts reflect the current dashboard session. Reload resets them. Rerunning one shader keeps the other rows. The details show up to 12 import messages and the first 10 stage failures per shader.

Compilation covers planned combinations only. Unobserved holes retain the explicit error branch. Inferred pairs keep their original status even after successful compilation. Rendering equivalence and player builds require separate testing.

For the Editor smoke test, copy tools/DashboardSmoke.cs beside RecoveryDashboard.cs in a disposable test project with recovered exports. Optionally run python tests/mixed_fixture.py PROJECT before opening Unity to add a synthetic mixed-scope case. Run Unity with -batchmode -quit -force-d3d11 -buildTarget Win64 -projectPath PROJECT -executeMethod ShaderReforge.Editor.RecoveryDashboard.Smoke. Add -srQuick for all import checks and per-shader compilation of plans with at most eight stages.

## public.16 GPU programs

The main recovery command includes class 72 in full runs. Choose shaders supports individual ComputeShader objects. The analysis folder contains compute/OBJECT/metadata.json for variant maps and resource metadata, program_index.json for renderer, kernel, variant, group size, hashes and candidate paths, and gpu/ for payloads deduplicated by SHA-256. The Results overview links to the analysis folder. Compute candidates stay outside the project. Test them in a disposable project before use.

D3D11 reconstruction is experimental for Windows Unity 2022.3.22f1 cs_5_0 with one structured UAV of stride 4, scalar uint operations, dispatch IDs and direct stores. Each supported kernel variant gets a separate file. Unsupported instructions or resource layouts retain their data and reason. Original C# bindings, dispatch sizes and cross-kernel dependencies are outside the reconstruction. The ordinary graphics import validator does not validate compute dispatch.

The tested mixed graphics layout is [4,15,18]. Only slot 4 feeds D3D11 reconstruction. Supplemental entries live in gpu_programs in report.json. GLSL and GLES are saved as text, SPIR-V as binary and packaged SMOL-V as an intact payload including the Unity wrapper. Detection of DXIL and Metal permits extraction without translation. RAW_ENTRY may include parameter records. These formats do not imply HLSL reconstruction or runtime support on those APIs.

To reproduce the test in a disposable Windows project, copy tools/Probe.compute and tools/Test.shader to Assets and tools/ComputeProbe.cs to Assets/Editor. ComputeProbe.Build changes the project's graphics API list and builds Probe/probe.bundle. Analyze the bundle and copy the generated kernel files to Assets. Run tools/CompareKernels.cs from Assets/Editor with CompareKernels.Check on D3D11. It compares the GPU results with the originals and expected values. The local regression run included 37 additional graphics shaders.

## public.17 compute coverage

The Windows D3D11 backend can translate a subset of straight-line cs_5_0 instructions. The extended path handles float add, multiply, divide, mad and uint-to-float conversion, selected integer operations, an optional 4-byte StructuredBuffer input, one 4-byte structured output or RWTexture2D<float4>, and one structured group shared array with SV_GroupIndex and GroupMemoryBarrierWithGroupSync. Structured buffers use uint to preserve bits. The generated kernel casts loaded values to float where required by DXBC. Keep the original stride and dispatch dimensions.

General branching, atomics, multiple UAVs, texture reads, arbitrary strides and custom constant buffers remain unsupported. Inspect the reason in program_index.json when a candidate is unavailable. Kernel creation alone does not establish runtime equivalence.

The test uses six kernels in Probe.compute. Scale, Reverse and Blend run over two groups of eight elements. WriteImage covers an 8 × 4 float4 render texture. Use the public.16 reproduction steps above with this release's test files. The optional -srFullCorpus switch in CompareKernels.Check also requires the 37 additional graphics exports.

## public.18 partial VS/PS pairing

With --modern --observed-sparse, Unity 2022.3.22f1 Win64 D3D11 passes with verified declarations and strictly nested VS/PS keyword masks can keep a subset of full tuples. The larger mask supplies complete states. Its projection onto shared keys must be a strict superset of the smaller stage table. Each retained state uses an exact shared-key match, including inactive keys. Signature checks still apply. The planner refuses to lose an active keyword, discard states on both sides, or substitute programs for missing states.

Pragmas cover the original larger table. Only matched tuples generate branches. Missing states retain the explicit compilation error. ValidationPlan.json labels the applicable passes PARTIAL_NESTED_STAGE_PROJECTION. SparseCoverage.json includes missingStage and unmatchedKeywords. These states differ from other gaps introduced by pragma expansion. The dashboard identifies which stage was missing. INFERRED_STAGE_CANDIDATE remains a review status. Importing the default variant does not validate all material keyword combinations.

For ForwardAdd, when the observed domain requires exactly one of all five global light types, a sparse partition that mixes them with exclusive shadow modes is split into a mandatory light enum and a separate shadow group. This avoids a default with no light. Only verified pairs receive code. Other tuples remain guarded.

## public.19 ShaderLab references

The Unity 2022.3.22f1 Win64 Built-in D3D11 exporter maps serialized texture dimension 1 to ShaderLab `any`. A named Dependency retains its slot and resolves the target through the shader graph. Duplicate slots and cyclic references are rejected. Duplicate shader names require a unique local PathID in the same serialized file. The two transparent VertexLit aliases resolve to Legacy Shaders only when a local target is absent.

With `--modern --observed-sparse`, the exporter may retain a reference to a known Unity engine shader when its recovered target is unavailable. The exact allowlist is in `dependency_graph.py`. A partial named dependency requires a local pointer and a target generated in the same export. A partial UsePass requires a unique pass, a source hash matching the plan, matching coverage counts and explicit missing-state guards. The consuming shader has an experimental status. See `dependencies` in Recovery.json and `researchDependencies` in ValidationPlan.json. Check the target plan and SparseCoverage.json before using a partial pass. Engine references require the corresponding built-in shader at runtime. Import alone cannot establish rendering equivalence.

## public.20 Unity constant buffers

The 2022.3.22f1 Win64 Built-in D3D11 exporter recognizes the following layouts in modern player subprograms.

- TerrainArray uses one float4 patch property per 16-byte instance. A separate 176-byte UnityPerDraw buffer can supply the shared object matrix at byte 0. Both bindings are required for the raw matrix read.
- SpeedTree PerDraw0 stores a 4x4 object matrix followed by a float2 LOD fade at byte 64 with an 80-byte stride. PerDraw1 uses 64-byte inverse matrices. Dynamic register reads retain the original instance index arithmetic. Target layout guards check Unity instancing macros.
- UnityBillboardPerCamera and UnityBillboardPerBatch retain the complete 48-byte and 288-byte declarations, including 16 UV rectangles.
- unity_VertexLightParams uses an int4 at offset 32 in 64- or 80-byte globals. unity_DynamicLightmapST uses a float4 at offset 16 in UnityLightmaps.

Unknown layouts remain blocked. A passing stage check demonstrates successful keyword selection and compilation. Runtime buffer population and visual equivalence still require rendering tests.

## public.21 Structured buffer extraction

A type 2 player parameter records the name and register of a single read-only buffer. The exporter checks each t-register against its shader model 5 DXBC declaration. A structured element has a stride of 4 to 2048 bytes divisible by four. Unity particle instances require the observed 56-byte stride. Other buffers use the stride declared by the program. Names can change between variants using the same register. Raw resources, UAVs, ambiguous slots and unrecognized layouts remain unsupported in this mapping.

The two-matrix LOD layout uses 144 bytes per instance. It stores object-to-world and world-to-object at offsets 0 and 64 followed by two fade components at offset 128. This layout is independent of procedural visibility buffers. Compiling a variant does not verify how a renderer populates the buffers.

## public.22 Built-in exclusions

The catalog in `Assets/ShaderReforge/Core/selection.py` was collected from Unity 2022.3.22f1 on Windows with Built-in RP and Direct3D 11. The editor inventory was cross-checked against the Shader objects in unity_builtin_extra (196 unique names), unity default resources (6) and unity editor resources (92). Five legacy particle names are kept for compatibility. Editor-only resources cannot satisfy built-in player dependencies.

Bulk recovery matches full names case-sensitively. Disable **Exclude known Unity built-in shaders** or use `--include-known` to include them. Explicit selection overrides this filter. The PostProcessing namespace has its own setting. Package shaders and custom shaders are not excluded by broad prefix rules. A custom shader with the same name as a built-in also matches.

## public.23 Shared states and instanced tessellation

In modern observed-only mode, PARTIAL_SHARED_STAGE_PROJECTION requires complete private keyword axes, shared states nested in one direction, and at most 4096 combined tuples. Each exported pair agrees on every shared keyword. SparseCoverage.json identifies the missing stage and rejected tuples. A qualified lighting shortcut may cover the domain within the existing 131072 expansion limit. Strict pairing is unchanged.

Instanced tessellation requires qualified vertex, fragment, hull and domain records with INSTANCING_ON, an unsigned vertex instance ID, matching domain output and fragment input IDs, and a checked two-matrix UnityInstancing_PerDraw0 layout in both tessellation stages. The existing patch and stage interface checks still apply. Renderer buffer contents and visual equivalence require a scene test.

## public.24 ORL ForwardBase

The ORL 7.3.1 generator declares VERTEXLIGHT_ON separately for fragments in the PBR path. In the Win64 D3D11 research profile, the exporter recognizes the tested Standard, Standard Glass, Standard Foliage and Standard AudioLink Vertex Animation definitions by name, ORL inspector and INTERNAL_ShaderVersion 700. This marker alone cannot identify the exact generator release.

Only an existing one-sided vertex gap on a directional lightmap with DIRLIGHTMAP_COMBINED can qualify. All four lighting keywords must be global. A complete pair must exist with only VERTEXLIGHT_ON removed. The fragment program comes from the requested state and must have the same bindings as the donor fragment. The vertex program comes from the donor. Both must pass the DXBC stage interface checks. Other missing states retain their guards.

The validation plan records reusedVertexWithout per added pair and retains stageKeywords and original SHA-256 values. ExportReport.json lists reusedVertexKeywords. INFERRED_ORL_VERTEXLIGHT_REUSE is experimental. It does not prove original runtime selection or visual equivalence. Strict pairing and automatic A/B eligibility are unchanged.
