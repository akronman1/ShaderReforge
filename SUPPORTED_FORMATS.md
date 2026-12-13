# Supported formats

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

## PlayerSubPrograms in public.8

Opt in with `--modern` for the [measured parameter layout](BINARY_FORMAT.md). Qualification covers Unity 2022.3.22f1, StandaloneWindows64, Built-in RP, D3D11 VS and PS. A successful browser classification or analysis does not imply exportability. The normal modern planner requires complete coverage. With `--observed-sparse`, separate statuses distinguish partial coverage, inferred stage pairs and exact named-pass dependencies. Unsupported layouts and unknown sampler states remain blocked.

## Lighting keyword domains

The default exporter only uses lighting shortcuts with measured Editor keyword inventories for Windows D3D11, Unity 2022.3.22f1, Built-in RP. The exporter checks the complete set of observed stage pairs and rejects ambiguous bindings. Legacy export keeps previous namespace and planner behavior for regression and existing projects. Observed-only export continues to reject extra combinations at compile time. If the built-in shader filter is disabled, extremely large Standard metadata can exceed the existing decode budget.
