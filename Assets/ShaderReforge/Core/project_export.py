"""Conservative desktop ShaderLab assembly with exact keyword domains and cached DXBC relift. No Unity runtime dependency."""
import native_bridge
from parallel_jobs import add_workers, worker_pool, export_progress
import os, collections, json, re, hashlib, shutil, uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from reconstruct import quote, prop, tags, state, repair_variant_keywords, skeleton
from variant_export import plan, directives, condition, inspect_domain, fog_snapshot, expanded_domain
from switch_lowering import lower_terminal_switches
from dependency_graph import DependencyGraph, LEGACY_ALIASES, recovered_names, local_targets
from functools import lru_cache, partial
from modern_bindings import QUALIFICATION, PROBE_QUALIFICATION, declaration_matched
from dxbc import analyze, full_precision_signature
from lift2 import lift, operand, swizzle, program_packet, program_result
from lift import Unsupported
from compiler_compatibility import EXPLICIT_GS_INIT_SHA256, QUALIFIED_FP64_SHA256
from sampler_calibration import SOURCE_VERSION, installed_calibration
from export_store import ExportConflict, check_shader_names, plain_path, publish_lock, published_shaders, shader_declarations

class Blocked(ValueError): pass

def need(ok,msg):
    if not ok: raise Blocked(msg)

@contextmanager
def staging_directory(parent, prefix):
    # Inherit the destination ACL. A Python private temp directory can keep its
    # private ACL after an NTFS rename, blocking a separately launched Unity.
    parent=Path(parent).resolve()
    stage=parent/(prefix+uuid.uuid4().hex)
    stage.mkdir()
    try:
        yield stage
    finally:
        if stage.resolve().parent==parent:
            shutil.rmtree(stage)

def identifier(s):
    need(isinstance(s,str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',s), 'invalid resource name: '+str(s))
    return s

# UnityCG declares these in the built-in pipeline. Explicit allowlist; do not
# invent variables with a unity_ name or silently bind an unknown matrix.
BUILTIN={'unity_ObjectToWorld':'float4x4','unity_WorldToObject':'float4x4','UNITY_MATRIX_VP':'float4x4',
         'UNITY_MATRIX_V':'float4x4','UNITY_MATRIX_P':'float4x4','unity_CameraProjection':'float4x4',
         '_WorldSpaceCameraPos':'float3','_Time':'float4','_SinTime':'float4','_CosTime':'float4',
         'unity_DeltaTime':'float4','_ScreenParams':'float4','_ProjectionParams':'float4','_ZBufferParams':'float4',
         'unity_OrthoParams':'float4','unity_WorldTransformParams':'float4',
         **{n:'float4' for n in ('unity_SHAr','unity_SHAg','unity_SHAb','unity_SHBr','unity_SHBg','unity_SHBb','unity_SHC','unity_LightmapST','unity_DynamicLightmapST','unity_FogColor','unity_FogParams','unity_SpecCube0_HDR','unity_SpecCube1_HDR','unity_SpecCube0_BoxMin','unity_SpecCube0_BoxMax','unity_SpecCube0_ProbePosition','unity_SpecCube1_BoxMin','unity_SpecCube1_BoxMax','unity_SpecCube1_ProbePosition','unity_OcclusionMaskSelector','unity_4LightPosX0','unity_4LightPosY0','unity_4LightPosZ0','unity_4LightAtten0','unity_LightShadowBias','_WorldSpaceLightPos0')},
         'unity_CameraToWorld':'float4x4','unity_WorldToCamera':'float4x4',
         'unity_CameraInvProjection':'float4x4','unity_IndirectSpecColor':'float4', 'unity_StereoEyeIndex':'int'}
# Exact array declarations from Unity built-in shader variables (D3D11).
BUILTIN.update({'unity_LightColor':'float4[8]', 'unity_LightPosition':'float4[8]',
                'unity_LightAtten':'float4[8]', 'unity_SpotDirection':'float4[8]',
                'unity_CameraWorldClipPlanes':'float4[6]', 'unity_WorldToShadow':'float4x4[4]'})
# UnityCG brings these point-shadow fields in through UnityShaderVariables.
# Qualify only the observed original UnityLighting layout before binding them.
POINT_SHADOW_OFFSETS={'_LightPositionRange':16,'_LightProjectionParams':32}
BUILTIN.update({name:'float4' for name in POINT_SHADOW_OFFSETS})
# Built-in pipeline texture/sampler names, declared by UnityCG.cginc.
BUILTIN.update({'unity_SpecCube0':'TextureCube<float4>', 'unity_SpecCube1':'TextureCube<float4>',
                'samplerunity_SpecCube0':'SamplerState',
                'unity_Lightmap':'Texture2D<float4>', 'unity_LightmapInd':'Texture2D<float4>',
                'samplerunity_Lightmap':'SamplerState', 'unity_ShadowMask':'Texture2D<float4>',
                'samplerunity_ShadowMask':'SamplerState', 'unity_DynamicLightmap':'Texture2D<float4>',
                'unity_DynamicDirectionality':'Texture2D<float4>', 'unity_DynamicNormal':'Texture2D<float4>',
                'samplerunity_DynamicLightmap':'SamplerState',
                'unity_MatrixInvV':'float4x4', 'glstate_lightmodel_ambient':'float4',
                'unity_ShadowFadeCenterAndType':'float4', 'unity_LightShadowData':'float4', '_LightShadowData':'float4',
                'unity_ShadowSplitSpheres':'float4[4]', 'unity_ShadowSplitSqRadii':'float4',
                '_LightSplitsNear':'float4','_LightSplitsFar':'float4','unity_ProbesOcclusion':'float4',
                'unity_ProbeVolumeWorldToObject':'float4x4','unity_ProbeVolumeParams':'float4',
                'unity_ProbeVolumeSizeInv':'float3','unity_ProbeVolumeMin':'float3',
                'unity_ProbeVolumeSH':'Texture3D<float4>','samplerunity_ProbeVolumeSH':'SamplerState'})
EXPLICIT_BUILTIN={'unity_WorldToLight':'float4x4','unity_Projector':'float4x4','unity_ProjectorClip':'float4x4',
                  'unity_NHxRoughness':'Texture2D<float4>','samplerunity_NHxRoughness':'SamplerState'}
EXPLICIT_BUILTIN['unity_VertexLightParams']='int4'
BUILTIN.update(EXPLICIT_BUILTIN)
# Unity 2022.3.22f1 SpeedTreeBillboardCommon.cginc. Retain the full named
# buffers even if FXC stripped unused members in this stage.
BILLBOARD_FIELDS={
    'UnityBillboardPerCamera':(48,(
        ('unity_BillboardNormal',0,3,0),('unity_BillboardTangent',16,3,0),
        ('unity_BillboardCameraParams',32,4,0))),
    'UnityBillboardPerBatch':(288,(
        ('unity_BillboardInfo',0,4,0),('unity_BillboardSize',16,4,0),
        ('unity_BillboardImageTexCoords',32,4,16)))}
BILLBOARD_LAYOUT={n:(cb,size,off,dim,count) for cb,(size,fields) in BILLBOARD_FIELDS.items()
                  for n,off,dim,count in fields}
BUILTIN.update({n:'float'+str(dim)+(f'[{count}]' if count else '')
                for n,(_,_,_,dim,count) in BILLBOARD_LAYOUT.items()})
BUILTIN['unity_LODFade']='float4'
# UnityCG/UnityShaderVariables supply these engine-owned globals.
BUILTIN.update({'unity_Lightmap_HDR':'float4','unity_ShadowColor':'float4'})
META_BOOL_OFFSETS={'unity_MetaVertexControl':0,'unity_MetaFragmentControl':16}
META_SCALARS={'unity_OneOverOutputBoost','unity_MaxOutputValue','unity_UseLinearSpace'}
META_BUILTINS=set(META_BOOL_OFFSETS)|META_SCALARS
BUILTIN.update({n:'bool4' for n in META_BOOL_OFFSETS})
BUILTIN.update({n:'float' for n in META_SCALARS})

def supported_bool_layout(cb,p):
    name=cb['resolved_name'];off=p['m_Index'];dim=p['m_Dim'];n=p['resolved_name']
    if p['m_ArraySize']!=0 or off<0 or off%4 or not 1<=dim<=4 or off+4*dim>cb['m_Size'] or off%16+4*dim>16:return False
    if name=='$Globals':return dim==1 and n not in META_BOOL_OFFSETS
    return name=='UnityMetaPass' and cb['m_Size']==48 and n in META_BOOL_OFFSETS and off==META_BOOL_OFFSETS[n] and dim==4

PROBE_LAYOUT={'unity_ProbeVolumeParams':(0,'float4'),
              'unity_ProbeVolumeWorldToObject':(16,'float4x4'),
              'unity_ProbeVolumeSizeInv':(80,'float3'), 'unity_ProbeVolumeMin':(96,'float3')}
PROBE_DECLS=set(PROBE_LAYOUT)|{'unity_ProbeVolumeSH','samplerunity_ProbeVolumeSH'}
# Older compiled variants may contain LPPV even though the target Unity tier
# has not enabled the conditional declarations in UnityShaderVariables.cginc.
# Re-declare the exact original buffer only when the include does not do so.
# Engine population in that tier still needs runtime validation.
PROBE_INCLUDE=['#if !UNITY_LIGHT_PROBE_PROXY_VOLUME',
               'Texture3D<float4> unity_ProbeVolumeSH;',
               'SamplerState samplerunity_ProbeVolumeSH;',
               'cbuffer UnityProbeVolume {',
               ' float4 unity_ProbeVolumeParams : packoffset(c0);',
               ' float4x4 unity_ProbeVolumeWorldToObject : packoffset(c1);',
               ' float3 unity_ProbeVolumeSizeInv : packoffset(c5);',
               ' float3 unity_ProbeVolumeMin : packoffset(c6);', '};','#endif']

def declaration(name,typ):
    m=re.fullmatch(r'(\w+)\[(\d+)\]',typ)
    return (m[1]+' '+name+'['+m[2]+']' if m else typ+' '+name)+';'

ALIASES={'unity_MatrixVP':'UNITY_MATRIX_VP','unity_MatrixV':'UNITY_MATRIX_V','glstate_matrix_projection':'UNITY_MATRIX_P'}

def grouped_declarations(decls,layouts,used_builtins=(),custom_instancing=None,inline_slots=None):
    groups={};lines=[]
    if META_BUILTINS.intersection(used_builtins):lines.append('#include "UnityMetaPass.cginc"')
    if PROBE_DECLS.intersection(used_builtins):lines.extend(PROBE_INCLUDE)
    if 'unity_StereoEyeIndex' in used_builtins:
        lines.extend(['#if defined(USING_STEREO_MATRICES)', '#error FACS only qualifies legacy per-frame stereo eye index', '#endif'])
    for cb,(_,fields) in BILLBOARD_FIELDS.items():
        if any(n in used_builtins for n,*_ in fields):
            lines.append('CBUFFER_START('+cb+')')
            lines.extend('    '+declaration(n,BUILTIN[n]) for n,*_ in fields)
            lines.append('CBUFFER_END')
    if 'FACSInstancingDualLOD' in used_builtins:
        lines.extend(['#if !defined(UNITY_USE_LODFADE_ARRAY) || !defined(UNITY_INSTANCING_SUPPORT_FLEXIBLE_ARRAY_SIZE) || UNITY_WORLDTOOBJECTARRAY_CB != 0 || defined(UNITY_USE_RENDERINGLAYER_ARRAY)',
                      '#error FACS two-matrix LOD layout not available','#endif'])
    if 'FACSInstancingLOD' in used_builtins:
        lines.extend(['#if !defined(UNITY_USE_LODFADE_ARRAY) || !defined(UNITY_INSTANCING_SUPPORT_FLEXIBLE_ARRAY_SIZE) || UNITY_WORLDTOOBJECTARRAY_CB != 1 || defined(UNITY_USE_RENDERINGLAYER_ARRAY)',
                      '#error FACS SpeedTree LOD instancing layout not available','#endif'])
    if 'FACSInstancingInverse' in used_builtins:
        lines.extend(['#if UNITY_WORLDTOOBJECTARRAY_CB != 1','#error FACS inverse instancing layout not available','#endif'])
    if 'FACSInstancingPerDraw0Uniform' in used_builtins:
        lines.extend(['#if !defined(UNITY_ASSUME_UNIFORM_SCALING) || UNITY_WORLDTOOBJECTARRAY_CB != 1 || defined(UNITY_USE_LODFADE_ARRAY) || defined(UNITY_USE_RENDERINGLAYER_ARRAY)', '#error FACS uniform PerDraw0 layout not available', '#endif'])
    if 'FACSInstancingPerDraw2' in used_builtins:
        lines.extend(['#if !defined(UNITY_USE_LIGHTMAPST_ARRAY) || defined(UNITY_USE_DYNAMICLIGHTMAPST_ARRAY) || defined(UNITY_USE_SHCOEFFS_ARRAYS) || defined(UNITY_USE_PROBESOCCLUSION_ARRAY)', '#error FACS PerDraw2 lightmap-only layout not available', '#endif'])
    if 'FACSInstancingPerDraw2SH' in used_builtins:
        lines.extend(['#if !defined(UNITY_USE_SHCOEFFS_ARRAYS) || defined(UNITY_USE_LIGHTMAPST_ARRAY) || defined(UNITY_USE_DYNAMICLIGHTMAPST_ARRAY) || defined(UNITY_USE_PROBESOCCLUSION_ARRAY)', '#error FACS PerDraw2 SH-only layout not available', '#endif'])
    for n in sorted(set(used_builtins)&EXPLICIT_BUILTIN.keys()):lines.append(declaration(n,EXPLICIT_BUILTIN[n]))
    if 'unity_DitherMask' in used_builtins:lines.append('Texture2D<float4> unity_DitherMask;')
    if 'samplerunity_DitherMask' in used_builtins:lines.append('SamplerState samplerunity_DitherMask;')
    strides=sorted({int(m[1]) for typ in decls.values() if (m:=re.fullmatch(r'StructuredBuffer<facs_struct(\d+)>',typ))})
    for stride in strides:
        need(4<=stride<=2048 and stride%4==0,'invalid structured buffer stride')
        need('facs_struct'+str(stride) not in decls,'generated structured type name collision')
        lines.append('struct facs_struct'+str(stride)+' { '+' '.join(f'uint w{j};' for j in range(stride//4))+' };')
    for n,typ in sorted(decls.items()):
        cb,off=layouts.get(n,(None,0))
        if inline_slots and n in inline_slots:
            slot=inline_slots[n]
            need(cb is None and typ=='SamplerState' and type(slot) is int and 0<=slot<16,'invalid inline register')
            lines.append(f'SamplerState {n} : register(s{slot});')
            continue
        if cb is None:lines.append(declaration(n,typ));continue
        groups.setdefault(cb,[]).append((off,n,typ))
    for suffix,fields in sorted((custom_instancing or {}).items()):
        need('UnityInstancing_'+suffix not in groups and suffix not in groups and suffix+'Array' not in decls,'custom instancing buffer collision')
        need(not any(n in decls or n in BUILTIN for _,n,_ in fields),'custom instancing property collision')
        lines.extend(['#if !defined(UNITY_INSTANCING_ENABLED) || UNITY_INSTANCED_ARRAY_SIZE != 2', '#error FACS custom instancing layout not qualified', '#endif', 'UNITY_INSTANCING_BUFFER_START('+suffix+')'])
        lines.extend('    UNITY_DEFINE_INSTANCED_PROP('+typ+', '+n+')' for _,n,typ in fields)
        lines.append('UNITY_INSTANCING_BUFFER_END('+suffix+')')
    if groups and all(cb not in decls and cb not in BUILTIN for cb in groups):
        emitted = native_bridge.grouped_buffers(groups)
        if emitted is not None:
            return lines + emitted
    for cb,items in sorted(groups.items()):
        need(cb not in decls and cb not in BUILTIN,'buffer name conflicts with variable '+cb)
        lines.append('cbuffer '+cb+' {');end=0
        for off,n,typ in sorted(items):
            m=re.fullmatch(r'(?:float|int)([1-4])?(?:\[(\d+)\])?',typ)
            matrix_array=re.fullmatch(r'float4x4\[(\d+)\]',typ)
            if matrix_array:need(off%16==0 and 1<=int(matrix_array[1])<=1024,'invalid grouped matrix array')
            need(typ=='float4x4' or m is not None or matrix_array is not None,'unsupported grouped constant type '+typ)
            size=64*int(matrix_array[1]) if matrix_array else 64 if typ=='float4x4' else 16*int(m[2]) if m[2] else 4*int(m[1] or 1)
            need(off>=end and off+size<=65536,'conflicting/oversized merged buffer '+cb);end=off+size
            lines.append('    '+declaration(n,typ)[:-1]+f' : packoffset(c{off//16}'+('.'+'xyzw'[(off%16)//4] if off%16 else '')+');')
        lines.append('};')
    return lines

# The ordinary two-matrix PerDraw0 and split layouts have separate validators.
# Use Unity's existing instancing declarations, not a second fake constant buffer.
INSTANCING_KEY='INSTANCING_ON'
INSTANCING_FIELDS=('unity_ObjectToWorldArray','unity_WorldToObjectArray')
INSTANCING_REMAP={'unity_ObjectToWorld','unity_WorldToObject','unity_SHAr','unity_SHAg','unity_SHAb','unity_SHBr','unity_SHBg','unity_SHBb','unity_SHC','unity_LightmapST','unity_DynamicLightmapST','unity_ProbesOcclusion','unity_LODFade','unity_RenderingLayer'}

def referenced_instancing_remaps(used_builtins, code):
    # Metadata alone is not evidence that the generated HLSL reads a global.
    # Exact identifier boundaries also avoid confusing unity_SHAr with its
    # explicitly indexed unity_SHArArray member.
    return {n for n in used_builtins&INSTANCING_REMAP if any(re.search(r'\b'+re.escape(n)+r'\b',src) for src in code)}

# These raw, non-instanced globals are still declared by UnityShaderVariables.
# UnityInstancing may redefine their names after the include; the original
# DXBC distinguishes the global and per-instance buffer explicitly.
RAW_INSTANCING_LAYOUT={**{n:('UnityLighting',768,624+16*i) for i,n in enumerate(('unity_SHAr','unity_SHAg','unity_SHAb','unity_SHBr','unity_SHBg','unity_SHBb','unity_SHC'))},
                       'unity_LightmapST':('UnityLightmaps',32,0),
                       'unity_DynamicLightmapST':('UnityLightmaps',32,16)}

def raw_instancing_remaps(variant, remapped):
    accepted=set()
    for n in remapped:
        if n=='unity_ObjectToWorld' and declaration_matched(variant):
            # Terrain instantiates patch data only. The original matrix is
            # still a single UnityPerDraw value shared by all patches.
            b=variant['bindings']
            cbs=b.get('m_ConstantBuffers',[])
            structs=[c for c in cbs if c.get('m_StructParams')]
            if len(structs)!=1 or structs[0]['resolved_name']!='UnityInstancing_Terrain':continue
            if custom_instance_layout(structs[0])[1:]!=TERRAIN_PATCH:continue
            matrices=[(c,m) for c in cbs for m in c.get('m_MatrixParams',[]) if m['resolved_name']==n]
            if len(matrices)!=1:continue
            c,m=matrices[0]
            if (c['resolved_name'],c['m_Size'],m['m_Index'],m['m_Type'],m['m_RowCount'],m['m_ArraySize'])==('UnityPerDraw',176,0,0,4,0) and all(
                    sum(x['resolved_name']==name for x in b['m_ConstantBufferBindings'])==1 for name in ('UnityPerDraw','UnityInstancing_Terrain')):
                accepted.add(n)
            continue
        if n=='unity_DynamicLightmapST' and not declaration_matched(variant):continue
        if n not in RAW_INSTANCING_LAYOUT:continue
        cbname,size,off=RAW_INSTANCING_LAYOUT[n]
        bindings=variant['bindings'];matches=[(cb,p) for cb in bindings.get('m_ConstantBuffers',[]) for p in cb.get('m_VectorParams',[]) if p.get('resolved_name')==n]
        if len(matches)!=1:continue
        cb,p=matches[0]
        if (cb.get('resolved_name'),cb.get('m_Size'),p.get('m_Index'),p.get('m_Type'),p.get('m_Dim'),p.get('m_ArraySize'))==(cbname,size,off,0,4,0) and sum(b.get('resolved_name')==cbname for b in bindings.get('m_ConstantBufferBindings',[]))==1:
            accepted.add(n)
    return accepted

def instancing_layout(cb):
    structs=cb.get('m_StructParams',[])
    need(cb['resolved_name']=='UnityInstancing_PerDraw0' and not cb.get('m_VectorParams') and not cb.get('m_MatrixParams') and len(structs)==1,'structured constant buffer')
    st=structs[0];members=st.get('m_MatrixMembers',[])
    need(st.get('resolved_name')=='unity_Builtins0Array' and st.get('m_Index')==0 and st.get('m_StructSize')==128 and st.get('m_ArraySize')==2 and cb.get('m_Size')==256 and not st.get('m_VectorMembers') and len(members)==2,'unsupported Unity PerDraw0 layout')
    expected={n:i*64 for i,n in enumerate(INSTANCING_FIELDS)}
    need({m.get('resolved_name'):m.get('m_Index') for m in members}==expected and all(m.get('m_Type')==0 and m.get('m_RowCount')==4 and m.get('m_ArraySize')==0 for m in members),'unsupported Unity PerDraw0 members')

def custom_vector_fields(rows, stride):
    # Only ordinary contiguous 32-bit HLSL scalar/vector packing is supported.
    # Gaps, implicit padding inside a register, matrices and arrays fail closed.
    need(type(stride) is int and 16<=stride<=32768 and stride%16==0 and rows,'unsupported custom instancing stride')
    end=0;fields=[];names=set()
    for p in sorted(rows,key=lambda x:x['m_Index']):
        n=identifier(p['resolved_name']);dim=p['m_Dim'];typ={0:'float',1:'int'}.get(p['m_Type']);off=p['m_Index']
        need(n not in names and n not in BUILTIN and not n.startswith(('Unity','unity_','UNITY_','glstate_','facs_','FACS')) and typ and type(dim) is int and 1<=dim<=4 and p['m_ArraySize']==0,'unsupported custom instancing member')
        if end%16+dim*4>16:end=(end+15)//16*16
        need(off==end,'custom instancing packing mismatch');end+=dim*4;names.add(n);fields.append((off,n,typ+(str(dim) if dim>1 else '')))
    need((end+15)//16*16==stride,'custom instancing stride mismatch')
    return tuple(fields)

def custom_instance_layout(cb):
    name=cb['resolved_name'];prefix='UnityInstancing_';need(name.startswith(prefix),'structured constant buffer')
    suffix=identifier(name[len(prefix):]);need(suffix not in ('PerDraw0','PerDraw1','PerDraw2','PerDraw3') and not suffix.startswith(('Unity','unity_','UNITY_','glstate_','FACS','facs_')),'unsupported custom instancing buffer')
    sts=cb.get('m_StructParams',[]);need(len(sts)==1 and not cb.get('m_VectorParams') and not cb.get('m_MatrixParams'),'unsupported custom instancing structure')
    st=sts[0];stride=st['m_StructSize'];need(st['resolved_name']==suffix+'Array' and st['m_Index']==0 and st['m_ArraySize']==2 and cb['m_Size']==2*stride and not st.get('m_MatrixMembers'),'unsupported custom instancing array')
    return suffix,stride,custom_vector_fields(st.get('m_VectorMembers',[]),stride)

TERRAIN_PATCH=(16,((0,'_TerrainPatchInstanceData','float4'),))

def paired_custom_layouts(vv):
    candidates={}; ordinary={}; inconsistent=set()
    for v in vv:
        if not declaration_matched(v):continue
        for cb in v['bindings'].get('m_ConstantBuffers',[]):
            n=cb['resolved_name'];inst='INSTANCING_ON' in v.get('keywords_from_pass',[])
            if n.startswith('UnityInstancing_') and n not in ('UnityInstancing_PerDraw0','UnityInstancing_PerDraw1','UnityInstancing_PerDraw2','UnityInstancing_PerDraw3'):
                suffix=n[len('UnityInstancing_'):]
                try:
                    if not inst:raise ValueError('missing instancing keyword')
                    _,stride,fields=custom_instance_layout(cb)
                    candidates.setdefault(suffix,set()).add((stride,fields))
                except (ValueError,KeyError,TypeError):inconsistent.add(suffix)
            elif not cb.get('m_StructParams') and not cb.get('m_MatrixParams') and cb.get('m_VectorParams'):
                try:
                    if inst:continue
                    ordinary.setdefault(n,set()).add((cb['m_Size'],custom_vector_fields(cb['m_VectorParams'],cb['m_Size'])))
                except (ValueError,KeyError,TypeError):inconsistent.add(n)
    return {n:next(iter(rows)) for n,rows in candidates.items() if n not in inconsistent and len(rows)==1 and
            (ordinary.get(n)==rows or (n=='Terrain' and n not in ordinary and rows=={TERRAIN_PATCH}))}

def custom_register(fields,stride,array,index,reg):
    # Keep the original DXBC register address, including base instance arithmetic.
    lanes=['0u']*4
    for off,n,typ in fields:
        if off//16!=reg:continue
        dim=int(typ[-1]) if typ[-1].isdigit() else 1
        for j in range(dim):lanes[(off%16)//4+j]='asuint('+array+'['+index+'].'+n+('.'+'xyzw'[j] if dim>1 else '')+')'
    return 'uint4('+', '.join(lanes)+')'

def uniform_instancing_layout(cb):
    structs=cb.get('m_StructParams',[])
    need(cb.get('resolved_name')=='UnityInstancing_PerDraw0' and cb.get('m_Size')==128 and not cb.get('m_VectorParams') and not cb.get('m_MatrixParams') and len(structs)==1,'unsupported uniform PerDraw0 layout')
    st=structs[0];members=st.get('m_MatrixMembers',[])
    need(st.get('resolved_name')=='unity_Builtins0Array' and st.get('m_Index')==0 and st.get('m_StructSize')==64 and st.get('m_ArraySize')==2 and not st.get('m_VectorMembers') and len(members)==1,'unsupported uniform PerDraw0 structure')
    m=members[0];need((m.get('resolved_name'),m.get('m_Index'),m.get('m_Type'),m.get('m_RowCount'),m.get('m_ArraySize'))==('unity_ObjectToWorldArray',0,0,4,0),'unsupported uniform PerDraw0 member')

def lightmap_instancing_layout(cb, keywords):
    # Exact observed one-vector PerDraw2 layout. Conditional Unity fields
    # are checked again by the generated preprocessor guard.
    need('LIGHTMAP_ON' in keywords and 'DYNAMICLIGHTMAP_ON' not in keywords, 'unsupported PerDraw2 keyword layout')
    st=cb.get('m_StructParams',[])
    need(cb.get('resolved_name')=='UnityInstancing_PerDraw2' and cb.get('m_Size')==32 and not cb.get('m_VectorParams') and not cb.get('m_MatrixParams') and len(st)==1,'unsupported Unity PerDraw2 layout')
    st=st[0];members=st.get('m_VectorMembers',[])
    need(st.get('resolved_name')=='unity_Builtins2Array' and st.get('m_Index')==0 and st.get('m_StructSize')==16 and st.get('m_ArraySize')==2 and not st.get('m_MatrixMembers') and len(members)==1,'unsupported Unity PerDraw2 structure')
    m=members[0]
    need(m.get('resolved_name')=='unity_LightmapSTArray' and m.get('m_Index')==0 and m.get('m_Type')==0 and m.get('m_Dim')==4 and m.get('m_ArraySize')==0,'unsupported Unity PerDraw2 member')

SH_INSTANCING_FIELDS=tuple('unity_SH'+n+'Array' for n in ('Ar','Ag','Ab','Br','Bg','Bb','C'))

def sh_instancing_layout(cb, keywords):
    # Seven full-width float4 coefficients per instance in the qualified SH layout.
    need('LIGHTPROBE_SH' in keywords and not set(keywords)&{'LIGHTMAP_ON','DYNAMICLIGHTMAP_ON'}, 'unsupported PerDraw2 SH keyword layout')
    structs=cb.get('m_StructParams',[])
    need(cb.get('resolved_name')=='UnityInstancing_PerDraw2' and cb.get('m_Size')==224 and not cb.get('m_VectorParams') and not cb.get('m_MatrixParams') and len(structs)==1,'unsupported Unity PerDraw2 SH layout')
    st=structs[0];members=st.get('m_VectorMembers',[])
    need(st.get('resolved_name')=='unity_Builtins2Array' and st.get('m_Index')==0 and st.get('m_StructSize')==112 and st.get('m_ArraySize')==2 and not st.get('m_MatrixMembers') and len(members)==7,'unsupported Unity PerDraw2 SH structure')
    need({m.get('resolved_name'):m.get('m_Index') for m in members}=={n:i*16 for i,n in enumerate(SH_INSTANCING_FIELDS)} and all(m.get('m_Type')==0 and m.get('m_Dim')==4 and m.get('m_ArraySize')==0 for m in members),'unsupported Unity PerDraw2 SH members')

def split_instancing_layout(cb,keywords):
    inverse=cb['resolved_name']=='UnityInstancing_PerDraw1'
    slot=1 if inverse else 0
    dual=not inverse and cb['m_Size']==288
    stride=64 if inverse else 144 if dual else 80
    sts=cb['m_StructParams']
    need(cb['resolved_name']==f'UnityInstancing_PerDraw{slot}' and cb['m_Size']==2*stride and
         not cb.get('m_VectorParams') and not cb.get('m_MatrixParams') and len(sts)==1,'unsupported split instance buffer')
    st=sts[0]
    need(st['resolved_name']==f'unity_Builtins{slot}Array' and st['m_Index']==0 and
         st['m_StructSize']==stride and st['m_ArraySize']==2,'unsupported split instance stride')
    matrix='unity_WorldToObjectArray' if inverse else 'unity_ObjectToWorldArray'
    def fields(key,dim):
        return [(x['resolved_name'],x['m_Index'],x['m_Type'],x[dim],x['m_ArraySize']) for x in st[key]]
    matrices=[(matrix,0,0,4,0)]
    if dual:matrices.append(('unity_WorldToObjectArray',64,0,4,0))
    need(sorted(fields('m_MatrixMembers','m_RowCount'))==matrices,'unsupported split matrix')
    need(fields('m_VectorMembers','m_Dim')==([] if inverse else [('unity_LODFadeArray',stride-16,0,2,0)]),'unsupported split LOD fields')
    need(inverse or set(keywords)&{'LOD_FADE_PERCENTAGE','LOD_FADE_CROSSFADE'},'missing LOD fade keyword')
    return stride//16

def split_register(regs,index,column):
    if regs==4:return f'asuint(transpose(unity_Builtins1Array[{index}].unity_WorldToObjectArray)[{column}])'
    if regs==9 and column in ('4','5','6','7'):
        return f'asuint(transpose(unity_Builtins0Array[{index}].unity_WorldToObjectArray)[{int(column)-4}])'
    if column==str(regs-1):return f'asuint(float4(unity_Builtins0Array[{index}].unity_LODFadeArray,0.0,0.0))'
    return f'asuint(transpose(unity_Builtins0Array[{index}].unity_ObjectToWorldArray)[{column}])'

def instancing_register(index):
    name=INSTANCING_FIELDS[(index%8)//4]
    return f'asuint(transpose(unity_Builtins0Array[{index//8}u].{name})[{index%4}])'

def verify_bool_reads(ir, bindings):
    """Normalize a serialized HLSL bool to 0/1 only if all DXBC reads are
    boolean tests. Reject numeric/bitwise uses and relative CB indexing."""
    lanes={}
    for cb in bindings.get('m_ConstantBuffers',[]):
        members=[p for p in cb.get('m_VectorParams',[]) if p.get('m_Type')==2]
        if not members:continue
        need(cb['resolved_name'] in ('$Globals','UnityMetaPass'),'unsupported bool buffer')
        indices=[b['m_Index'] for b in bindings.get('m_ConstantBufferBindings',[]) if b['resolved_name']==cb['resolved_name']]
        need(len(indices)==1,'unresolved bool buffer')
        for p in members:
            off=p['m_Index'];need(supported_bool_layout(cb,p),'unsupported bool layout')
            lanes.setdefault((indices[0],off//16),set()).update('xyzw'[(off%16)//4:(off%16)//4+p['m_Dim']])
    if not lanes:return False
    def touches(o):
        idx=o['indices']
        for i in idx:
            if isinstance(i,tuple):need(not touches(i[1]),'bool used as relative address')
        if o['type']!=8:return False
        need(len(idx)==2 and isinstance(idx[0],int),'unsupported bool buffer access')
        if not isinstance(idx[1],int):
            need(not any(b==idx[0] for b,_ in lanes),'relative bool buffer access')
            return False
        return (idx[0],idx[1]) in lanes and bool(lanes[idx[0],idx[1]]&set(swizzle(o)))
    for ins in ir['instructions']:
        name=ins['name']
        if name.startswith('dcl_') or name in ('customdata','op_143','op_161','op_162','op_206'):continue
        w=[int(x,16) for x in ins['tokens']];token=w[0];pos=1
        while token>>31:
            need(pos<len(w),'truncated opcode extension');token=w[pos];pos+=1
        ops=[]
        while pos<len(w):
            o,pos=operand(w,pos);ops.append(o)
        for j,o in enumerate(ops):
            if not touches(o):continue
            other=ops[2 if j==1 else 1] if name in ('ieq','ine') and len(ops)==3 and j in (1,2) else None
            zero_test=other is not None and other['type']==4 and not other['modifier'] and other['imm'] and all(x==0 for x in other['imm'])
            need(not o['modifier'] and ((name in ('if','breakc','continuec','retc','discard') and j==0) or (name=='movc' and j==1) or zero_test),'nonboolean use of bool constant')
    return True

def stage_source(src,variant,prefix,decls,layouts=None,used_builtins=None,bool_verified=False,allow_uniform=False,allow_procedural=False,inline_samplers=None,allow_dither=False,modern_matrix_layouts=(),custom_layouts=None,custom_instancing=None):
    src=lower_terminal_switches(src)
    bindings=variant['bindings']; buffers={}; names={}; array_ranges={}; bound_arrays={}; helpers={}; instancing_buffers=set(); bound_instancing=set(); uniform_buffers=set();bound_uniform=set(); lightmap_buffers=set(); bound_lightmap=set(); sh_buffers=set(); bound_sh=set()
    custom_buffers={};bound_custom={};split_buffers={};bound_split={}
    # FXC folds addresses in untaken branches when dispatching a raw CB
    # index across separately declared global arrays. Bound only the local
    # subscript inside its exact range. The register address stays unchanged.
    split_globals=set()
    instancing=INSTANCING_KEY in variant.get('keywords_from_pass',[]) and not any(k in variant.get('keywords_from_pass',[]) for k in ('PROCEDURAL_INSTANCING_ON','DOTS_INSTANCING_ON','STEREO_INSTANCING_ON','STEREO_MULTIVIEW_ON','UNITY_SINGLE_PASS_STEREO'))
    procedural=allow_procedural and 'PROCEDURAL_INSTANCING_ON' in variant.get('keywords_from_pass',[]) and not any(k in variant.get('keywords_from_pass',[]) for k in ('INSTANCING_ON','DOTS_INSTANCING_ON','STEREO_INSTANCING_ON','STEREO_MULTIVIEW_ON','UNITY_SINGLE_PASS_STEREO'))
    def declare(name,typ,cb=None,off=0):
        identifier(name)
        if allow_dither and name in ('unity_DitherMask','samplerunity_DitherMask'):
            need('LOD_FADE_CROSSFADE' in variant.get('keywords_from_pass',[]) and typ=={'unity_DitherMask':'Texture2D<float4>','samplerunity_DitherMask':'SamplerState'}[name] and used_builtins is not None,'unsupported dither resource layout')
            used_builtins.add(name);return
        if name in BUILTIN:
            need(BUILTIN[name]==typ,'built-in type mismatch '+name)
            if used_builtins is not None:used_builtins.add(name)
            return
        particle={'unity_ParticleInstanceData':'StructuredBuffer<facs_struct56>','unity_ParticleUVShiftData':'float4','unity_ParticleUseMeshColors':'float'}
        need(not name.startswith(('unity_','UNITY_','glstate_')) or (procedural and particle.get(name)==typ),'unsupported Unity global '+name)
        need(name not in decls or decls[name]==typ,'conflicting declarations '+name)
        decls[name]=typ
        if layouts is not None:
            layout=(cb,off if cb else 0)
            need(name not in layouts or layouts[name]==layout,'conflicting buffer layout '+name)
            layouts[name]=layout
    for cb in bindings.get('m_ConstantBuffers',[]):
        name=cb['resolved_name'];need(name not in buffers,'duplicate constant buffer')
        slots={};buffers[name]=slots; arrays=[];array_ranges[name]=arrays
        if cb.get('m_StructParams'):
            need(instancing,'structured constant buffer')
            if name=='UnityInstancing_PerDraw2':
                if 'LIGHTPROBE_SH' in variant.get('keywords_from_pass',[]) and 'LIGHTMAP_ON' not in variant.get('keywords_from_pass',[]):
                    sh_instancing_layout(cb,variant.get('keywords_from_pass',[]));sh_buffers.add(name)
                    if used_builtins is not None:used_builtins.add('FACSInstancingPerDraw2SH')
                    continue
                lightmap_instancing_layout(cb, variant.get('keywords_from_pass',[]));lightmap_buffers.add(name)
                if used_builtins is not None:used_builtins.add('FACSInstancingPerDraw2')
                continue
            if allow_uniform and declaration_matched(variant) and (name=='UnityInstancing_PerDraw1' or
                    (name=='UnityInstancing_PerDraw0' and cb.get('m_Size') in (160,288))):
                regs=split_instancing_layout(cb,variant['keywords_from_pass'])
                split_buffers[name]=regs
                need(used_builtins is not None,'split instancing requires layout tracking')
                used_builtins.add({4:'FACSInstancingInverse',5:'FACSInstancingLOD',9:'FACSInstancingDualLOD'}[regs])
                continue
            if allow_uniform and name=='UnityInstancing_PerDraw0' and cb.get('m_Size')==128:
                uniform_instancing_layout(cb);uniform_buffers.add(name)
                if used_builtins is not None:used_builtins.add('FACSInstancingPerDraw0Uniform')
                continue
            if name!='UnityInstancing_PerDraw0' and declaration_matched(variant) and custom_layouts and custom_instancing is not None:
                suffix,stride,fields=custom_instance_layout(cb)
                need(custom_layouts.get(suffix)==(stride,fields),'custom instancing layout lacks matching ordinary buffer')
                need(suffix not in custom_instancing or custom_instancing[suffix]==fields,'conflicting custom instancing layout')
                custom_instancing[suffix]=fields;custom_buffers[name]=(suffix,stride,fields)
                if used_builtins is not None:used_builtins.add('FACSCustomInstancing')
                continue
            instancing_layout(cb);instancing_buffers.add(name)
            if used_builtins is not None:used_builtins.add('FACSInstancingPerDraw0')
            continue
        if name=='UnityDrawCallInfo' and (instancing or procedural):
            vectors=cb.get('m_VectorParams',[])
            need(cb.get('m_Size')==16 and not cb.get('m_MatrixParams') and vectors and len(vectors)<=2,'unsupported UnityDrawCallInfo layout')
            for v in vectors:
                n=v.get('resolved_name');off=v.get('m_Index')
                need(n in ('unity_BaseInstanceID','unity_InstanceCount') and off=={'unity_BaseInstanceID':0,'unity_InstanceCount':4}[n] and v.get('m_ArraySize')==0 and v.get('m_Type')==1 and v.get('m_Dim')==1,'unsupported UnityDrawCallInfo member')
                slot=slots.setdefault(0,[None]*4);need(slot[off//4] is None,'duplicate UnityDrawCallInfo member');slot[off//4]=n
                if used_builtins is not None:used_builtins.add(n)
            continue
        # Preserve large named user buffers rather than flattening them into
        # $Globals. Do not assign new register numbers: Unity links by name.
        group=None
        if name=='UnityProbeVolume':
            need(cb.get('m_Size')==112,'unsupported UnityProbeVolume size')
            seen={p['resolved_name']:p['m_Index'] for p in cb.get('m_MatrixParams',[])+cb.get('m_VectorParams',[])}
            need(all(n in PROBE_LAYOUT and PROBE_LAYOUT[n][0]==off for n,off in seen.items()),'unsupported UnityProbeVolume layout')
        modern=declaration_matched(variant)
        user_buffer=name!='$Globals' and not name.startswith(('Unity','unity_','glstate_','UNITY_'))
        modern_matrix_buffer=modern and user_buffer and ((name,cb.get('m_Size')) in modern_matrix_layouts or any(p.get('m_ArraySize',0)>0 for p in cb.get('m_MatrixParams',[])))
        matched_custom_plain=modern and custom_layouts and name in custom_layouts
        if matched_custom_plain:
            need(not cb.get('m_StructParams') and not cb.get('m_MatrixParams') and custom_layouts[name]==(cb['m_Size'],custom_vector_fields(cb.get('m_VectorParams',[]),cb['m_Size'])),'custom instancing ordinary layout mismatch')
        if layouts is not None and (cb.get('m_Size',0)>=32768 or modern_matrix_buffer or matched_custom_plain) and user_buffer:
            group=identifier(name);need(cb['m_Size']<=65536,'oversized source constant buffer')
            need(all(p['resolved_name'] not in BUILTIN for p in cb.get('m_VectorParams',[])+cb.get('m_MatrixParams',[])),'mixed built-in named buffer')
        for p in cb.get('m_MatrixParams',[]):
            n=ALIASES.get(p['resolved_name'],p['resolved_name']);off=p['m_Index']
            if n=='unity_WorldToShadow' and p['m_ArraySize']:
                need((name,cb.get('m_Size'),off,p['m_Type'],p['m_RowCount'],p['m_ArraySize'])==('UnityShadows',416,128,0,4,4),'unsupported UnityShadows matrix array layout')
                declare(n,'float4x4[4]');arrays.append((off//16,16,n,0))
                for i in range(16):
                    k=off//16+i;need(k not in slots,'overlapping matrix array');slots[k]=[f'transpose({n}[{i//4}])[{i%4}].{c}' for c in 'xyzw']
                continue
            if modern and p['m_ArraySize'] and (name=='$Globals' or group==name) and n not in BUILTIN and not n.startswith(('Unity','unity_','glstate_','UNITY_')):
                count=p['m_ArraySize'];need(p['m_Type']==0 and p['m_RowCount']==4 and 1<=count<=1024 and off>=0 and off%16==0 and off+64*count<=cb['m_Size']<=65536,'unqualified modern matrix array layout')
                declare(n,f'float4x4[{count}]',group,off);arrays.append((off//16,4*count,n,0))
                for i in range(4*count):
                    k=off//16+i;need(k not in slots,'overlapping matrix array');slots[k]=[f'transpose({n}[{i//4}])[{i%4}].{c}' for c in 'xyzw']
                continue
            need(p['m_Type']==0 and p['m_RowCount']==4 and not p['m_ArraySize'] and off%16==0,'unsupported matrix '+str(n));declare(n,'float4x4',group,off);need(group is None or off+64<=cb['m_Size'],'matrix outside source constant buffer')
            for i in range(4):
                k=off//16+i;need(k not in slots,'overlapping matrix');slots[k]=[f'transpose({n})[{i}].{c}' for c in 'xyzw']
        for p in cb.get('m_VectorParams',[]):
            n=identifier(p['resolved_name']);off=p['m_Index'];dim=p['m_Dim'];typ={0:'float',1:'int',2:'bool'}.get(p['m_Type']);count=p['m_ArraySize'];need((typ in ('float','int') or (typ=='bool' and bool_verified and supported_bool_layout(cb,p))) and 1<=dim<=4 and off>=0 and off%4==0 and off%16+dim*4<=16 and 0<=count<=4096,'unsupported vector '+n)
            if n=='unity_VertexLightParams':
                need(modern and name=='$Globals' and cb['m_Size'] in (64,80) and (off,typ,dim,count)==(32,'int',4,0),'unsupported vertex light parameter layout')
            if n in BILLBOARD_LAYOUT or name in BILLBOARD_FIELDS:
                need(modern and typ=='float' and BILLBOARD_LAYOUT.get(n)==(name,cb['m_Size'],off,dim,count),'unsupported billboard layout')
            if n=='unity_Lightmap_HDR':
                need((name,off,typ,dim,count)==('$Globals',0,'float',4,0),'unsupported lightmap HDR layout')
            if n=='unity_ShadowColor':
                need((name,cb.get('m_Size'),off,typ,dim,count) in (('UnityPerFrame',96,80,'float',4,0),('UnityPerFrame',368,352,'float',4,0)),'unsupported shadow color layout')
            if n in META_SCALARS:
                need(name=='$Globals' and (typ,dim,count)==('float',1,0),'unsupported Unity meta scalar layout')
            if n in POINT_SHADOW_OFFSETS:
                need((name,cb.get('m_Size'),off,typ,dim,count)==('UnityLighting',768,POINT_SHADOW_OFFSETS[n],'float',4,0),'unsupported point-shadow UnityLighting layout')
            if n=='unity_LODFade':
                need((name,cb.get('m_Size'),off,typ,dim,count)==('UnityPerDraw',176,128,'float',4,0),'unsupported Unity LOD fade layout')
            if n=='unity_StereoEyeIndex':
                need(name=='UnityPerFrame' and cb.get('m_Size')==368 and off==336 and typ=='int' and dim==1 and count==0 and not instancing and not any(k in variant.get('keywords_from_pass',[]) for k in ('UNITY_SINGLE_PASS_STEREO','STEREO_INSTANCING_ON','STEREO_MULTIVIEW_ON','PROCEDURAL_INSTANCING_ON','DOTS_INSTANCING_ON')), 'unsupported stereo eye index layout')
            if n in ('unity_ParticleUVShiftData','unity_ParticleUseMeshColors'):
                need(procedural and name=='$Globals' and cb.get('m_Size')==96 and (off,typ,dim,count)==({'unity_ParticleUVShiftData':32,'unity_ParticleUseMeshColors':48}[n],'float',4 if n=='unity_ParticleUVShiftData' else 1,0),'unsupported particle globals layout')
            t=typ+(str(dim) if dim>1 else '')
            if count:
                need(off%16==0,'unaligned vector array '+n)
                declare(n,t+f'[{count}]',group,off);need(group is None or off+16*count<=cb['m_Size'],'array outside source constant buffer');arrays.append((off//16,count,n,dim))
            else:declare(n,t,group,off);need(group is None or off+dim*4<=cb['m_Size'],'vector outside source constant buffer')
            for j in range(count or 1):
                slot=slots.setdefault(off//16+j,[None]*4)
                for i in range(dim):
                    k=(off%16)//4+i;need(slot[k] is None,'overlapping vector');slot[k]=('('+n+('.'+'xyzw'[i] if dim>1 else '')+' ? 1u : 0u)' if typ=='bool' else n+(f'[{j}]' if count else '')+('.'+'xyzw'[i] if dim>1 else ''))
    for b in bindings.get('m_ConstantBufferBindings',[]):
        i=b['m_Index'];n=b['resolved_name'];need(n in buffers and i not in names,'unresolved/duplicate constant buffer '+str(n));names[i]=buffers[n];bound_arrays[i]=array_ranges[n]
        if n=='$Globals' and declaration_matched(variant):
            split_globals.add(i)
        if n in instancing_buffers:bound_instancing.add(i)
        if n in uniform_buffers:bound_uniform.add(i)
        if n in lightmap_buffers:bound_lightmap.add(i)
        if n in sh_buffers:bound_sh.add(i)
        if n in custom_buffers:bound_custom[i]=custom_buffers[n]
        if n in split_buffers:bound_split[i]=split_buffers[n]
    def reg(m):
        i,j=map(int,m.groups())
        if i in bound_split:
            regs=bound_split[i]
            need(0<=j<2*regs,'split instancing static index out of bounds')
            return split_register(regs,str(j//regs)+'u',str(j%regs))
        if i in bound_custom:
            suffix,stride,fields=bound_custom[i];regs=stride//16;need(0<=j<regs*2,'custom instancing static index out of bounds')
            return custom_register(fields,stride,suffix+'Array',str(j//regs)+'u',j%regs)
        if i in bound_sh:
            need(0<=j<14,'Unity PerDraw2 SH static index out of bounds')
            return f'asuint(float4(unity_Builtins2Array[{j//7}u].{SH_INSTANCING_FIELDS[j%7]}))'
        if i in bound_lightmap:
            need(0<=j<2,'Unity PerDraw2 static index out of bounds');return f'asuint(unity_Builtins2Array[{j}u].unity_LightmapSTArray)'
        if i in bound_uniform:
            need(0<=j<8,'uniform PerDraw0 static index out of bounds');return f'asuint(transpose(unity_Builtins0Array[{j//4}u].unity_ObjectToWorldArray)[{j%4}])'
        if i in bound_instancing:
            need(j<16,'Unity PerDraw0 static index out of bounds');return instancing_register(j)
        need(i in names and j in names[i],'unbound constant register b%d[%d]'%(i,j));slot=names[i][j]
        # Fold only a complete xyzw read of a single float4 matrix row.
        if len(slot)==4 and slot[0] and re.fullmatch(r'transpose\([A-Za-z_]\w*\)\[[0-3]\]\.x',slot[0]):
            vector=slot[0][:-2]
            if list(slot)==[vector+'.'+c for c in 'xyzw']:return 'asuint('+vector+')'
        return 'uint4('+', '.join('asuint('+x+')' if x is not None else '0u' for x in slot)+')'
    # Preserve the register address for dynamic reads. The helper dispatches
    # across all named registers of that buffer, not just the first array.
    # Padding/unmapped registers are not material properties; zero-fill follows
    # the existing static register padding policy. Runtime equivalence untested.
    def dynamic(m):
        i,base=int(m[1]),int(m[2]);expr=m[3]
        if i in bound_split:
            regs=bound_split[i]
            need(0<=base<2*regs,'split instancing dynamic base out of bounds')
            if i not in helpers:
                h=[f'uint4 {prefix}ReadCB{i}(uint index) {{',f'    uint instanceIndex = index / {regs}u;',f'    uint field = index % {regs}u;']
                if regs in (5,9):
                    h.append(f'    if (field == {regs-1}u) return '+split_register(regs,'instanceIndex',str(regs-1))+';')
                if regs==9:
                    h.append('    if (field >= 4u) return asuint(transpose(unity_Builtins0Array[instanceIndex].unity_WorldToObjectArray)[field & 3u]);')
                h.append('    return '+split_register(regs,'instanceIndex','field & 3u')+';')
                helpers[i]='\n'.join(h+['}'])
            return f'{prefix}ReadCB{i}({base}u + {expr})'
        if i in bound_custom:
            suffix,stride,fields=bound_custom[i];regs=stride//16;need(0<=base<regs*2,'custom instancing dynamic base out of bounds')
            if i not in helpers:
                h=[f'uint4 {prefix}ReadCB{i}(uint index) {{',f'    uint instanceIndex = index / {regs}u;',f'    uint field = index % {regs}u;']
                for j in range(regs):h.append(f'    if (field == {j}u) return '+custom_register(fields,stride,suffix+'Array','instanceIndex',j)+';')
                h.extend(['    return uint4(0u,0u,0u,0u);','}']);helpers[i]='\n'.join(h)
            return f'{prefix}ReadCB{i}({base}u + {expr})'
        if i in bound_sh:
            need(0<=base<14,'Unity PerDraw2 SH dynamic base out of bounds')
            if i not in helpers:
                h=[f'uint4 {prefix}ReadCB{i}(uint index) {{','    uint instanceIndex = index / 7u;','    uint field = index % 7u;']
                for j,n in enumerate(SH_INSTANCING_FIELDS[:-1]):h.append(f'    if (field == {j}u) return asuint(float4(unity_Builtins2Array[instanceIndex].{n}));')
                h.append(f'    return asuint(float4(unity_Builtins2Array[instanceIndex].{SH_INSTANCING_FIELDS[-1]}));');h.append('}');helpers[i]='\n'.join(h)
            return f'{prefix}ReadCB{i}({base}u + {expr})'
        if i in bound_lightmap:
            need(0<=base<2,'Unity PerDraw2 dynamic base out of bounds')
            if i not in helpers:
                helpers[i]='\n'.join([f'uint4 {prefix}ReadCB{i}(uint index) {{','    return asuint(unity_Builtins2Array[index].unity_LightmapSTArray);','}'])
            return f'{prefix}ReadCB{i}({base}u + {expr})'
        if i in bound_uniform:
            need(0<=base<8,'uniform PerDraw0 dynamic base out of bounds')
            if i not in helpers:helpers[i]=f'uint4 {prefix}ReadCB{i}(uint index) {{ return asuint(transpose(unity_Builtins0Array[index >> 2u].unity_ObjectToWorldArray)[index & 3u]); }}'
            return f'{prefix}ReadCB{i}({base}u + {expr})'
        if i in bound_instancing:
            need(base<16,'Unity PerDraw0 dynamic base out of bounds')
            if i not in helpers:
                # Logical original register address -> actual Unity instance and matrix column.
                # Do not clamp instance IDs to the serialized flexible array length of two.
                helpers[i]='\n'.join([f'uint4 {prefix}ReadCB{i}(uint index) {{','    uint instanceIndex = index >> 3u;','    uint column = index & 3u;',
                    '    if ((index & 4u) == 0u) return asuint(transpose(unity_Builtins0Array[instanceIndex].unity_ObjectToWorldArray)[column]);',
                    '    return asuint(transpose(unity_Builtins0Array[instanceIndex].unity_WorldToObjectArray)[column]);','}'])
            return f'{prefix}ReadCB{i}({base}u + {expr})'
        need(i in names and any(start<=base<start+count for start,count,_,_ in bound_arrays[i]),'dynamic/unresolved constant indexing')
        if i not in helpers:
            h=[f'uint4 {prefix}ReadCB{i}(uint index) {{','    uint4 value = uint4(0u,0u,0u,0u);']; covered=set()
            for start,count,n,dim in bound_arrays[i]:
                h.append(f'    if (index >= {start}u && index < {start+count}u) {{')
                local=f'index - {start}u'
                if i in split_globals:local=f'min({local}, {count-1}u)'
                h.append(f'        uint j = {local};')
                if dim==0:
                    h.append('        value = asuint(transpose('+n+'[j / 4u])[j % 4u]);')
                else:
                    vals=['asuint('+n+'[j]'+('.'+c if dim>1 else '')+')' for c in 'xyzw'[:dim]]+['0u']*(4-dim)
                    h.append('        value = uint4('+', '.join(vals)+');')
                h.append('    }');covered.update(range(start,start+count))
            for j,slot in sorted(names[i].items()):
                if j not in covered:h.append(f'    if (index == {j}u) value = uint4('+', '.join('asuint('+x+')' if x is not None else '0u' for x in slot)+');')
            h+=['    return value;','}'];helpers[i]='\n'.join(h)
        return f'{prefix}ReadCB{i}({base}u + {expr})'
    indexed = None
    if bound_custom or bound_split or '[(' in src:
        indexed = (prefix, bound_arrays, split_globals, bound_split, bound_custom)
    rewritten = native_bridge.constant_reads(
        src, names, bound_instancing, bound_uniform, bound_lightmap, bound_sh, indexed=indexed)
    if indexed is not None and rewritten is not None:
        helper, src = rewritten
        if helper:
            helpers[None] = helper
    else:
        if rewritten is None and indexed is not None and not bound_custom and not bound_split:
            # Older DLLs can still translate the static portion.
            rewritten = native_bridge.constant_reads(
                src, names, bound_instancing, bound_uniform, bound_lightmap, bound_sh)
        if rewritten is not None:
            src = rewritten
        else:
            src=re.sub(r'^cbuffer facs_cb\d+[^\n]*\n','',src,flags=re.M)
            src=re.sub(r'\bfacs_b(\d+)\[(\d+)\]',reg,src)
        src=re.sub(r'\bfacs_b(\d+)\[\((\d+)u \+ (\([^\[\]\n]+?\)\.x)\)\]',dynamic,src)
    need(not re.search(r'\bfacs_b\d+\b',src),'dynamic/unresolved constant indexing')
    tex={};sam={}
    for t in bindings.get('m_TextureParams',[]):
        i=t['m_Index'];n=identifier(t['resolved_name']);s=t['m_SamplerIndex'];need(i not in tex,'duplicate texture index');tex[i]=n
        if s>=0:
            sn='sampler'+n if n.startswith(('_','unity_')) else 'sampler_'+n
            need(s not in sam or sam[s]==sn,'shared sampler binding');sam[s]=sn
    # Preserve the serialized SRV name, never infer a name from t# alone.
    buffer_names={}
    if re.search(r'^(?:Buffer<|StructuredBuffer<|ByteAddressBuffer )',src,flags=re.M):
        for b in bindings.get('m_BufferParams',[]):
            i=b.get('m_Index');n=b.get('resolved_name')
            need(isinstance(i,int) and i>=0 and i not in buffer_names,'invalid/duplicate buffer binding')
            buffer_names[i]=n
    def texture(typ,i):
        i=int(i)
        if typ.startswith(('Buffer<','StructuredBuffer<','ByteAddressBuffer')):
            need(i in buffer_names and i not in tex,'unknown or ambiguous buffer t'+str(i))
            tex[i]=identifier(buffer_names[i]);declare(tex[i],typ);return ''
        need(i in tex and i not in buffer_names,'unknown or ambiguous texture t'+str(i));declare(tex[i],typ);return ''
    def sampler(typ,i):
        i=int(i)
        if i not in sam and inline_samplers and i in inline_samplers:
            need(typ=='SamplerState','inline comparison sampler not qualified')
            sam[i]=inline_samplers[i]
        need(i in sam,'unknown sampler s'+str(i));declare(sam[i],typ);return ''
    # Re-emit canonical stride structs once for the entire stage combination.
    resources = native_bridge.resource_declarations(src)
    if resources is not None:
        src, textures, samplers = resources
        for typ, index in textures:
            texture(typ, index)
        for typ, index in samplers:
            sampler(typ, index)
    else:
        src=re.sub(r'^struct facs_struct\d+ \{[^\n]*\};\n','',src,flags=re.M)
        src=re.sub(r'^((?:Texture\w+|Buffer)<(?:float|int|uint)4>|StructuredBuffer<facs_struct\d+>|ByteAddressBuffer) facs_t(\d+) : register\(t\d+\);\n',lambda m:texture(*m.groups()),src,flags=re.M)
        src=re.sub(r'^(Sampler\w+) facs_s(\d+) : register\(s\d+\);\n',lambda m:sampler(*m.groups()),src,flags=re.M)
    emitted=native_bridge.hlsl_stage(src,prefix,tex,sam)
    if emitted is not None:
        need(not re.search(r'\bfacs_(?:cb|t|s)\d+\b',emitted),'unresolved texture/sampler')
        return '\n'.join(helpers.values())+'\n'+emitted if helpers else emitted
    # A full float matrix row needs no round trip through uint bits.
    src=re.sub(r'\basfloat\(asuint\((transpose\([A-Za-z_]\w*\)\[[0-3]\])\)\.xyzw\)',r'\1',src)
    src=re.sub(r'\bfacs_t(\d+)\b',lambda m:tex[int(m[1])],src);src=re.sub(r'\bfacs_s(\d+)\b',lambda m:sam[int(m[1])],src)
    need(not re.search(r'\bfacs_(?:cb|t|s)\d+\b',src),'unresolved texture/sampler')
    for old,new in [('Input',prefix+'Input'),('Output',prefix+'Output'),('main',prefix),('facs_icb',prefix+'ICB'),('facs_ftou',prefix+'FToU'),('facs_ftoi',prefix+'FToI')]:src=re.sub(r'\b'+old+r'\b',new,src)
    return '\n'.join(helpers.values())+'\n'+src if helpers else src

def fog_supported(st):
    # -1 is the serialized Unknown/default mode, not a custom fog equation.
    if st.get('fogMode',0)==0: return True
    if st.get('fogMode')!=-1: return False
    for k,n in [('fogStart','unity_FogStart'),('fogEnd','unity_FogEnd'),('fogDensity','unity_FogDensity')]:
        d=st.get(k,{})
        if d.get('val',0)!=0 or d.get('name','') not in ('','<noninit>',n): return False
    c=st.get('fogColor',{})
    return c.get('name','') in ('','<noninit>','unity_FogColor') and all(c.get(k,{}).get('val',0)==0 and c.get(k,{}).get('name','') in ('','<noninit>') for k in 'xyzw')

def stencil_state(st):
    ops={0:'Keep',1:'Zero',2:'Replace',3:'IncrSat',4:'DecrSat',5:'Invert',6:'IncrWrap',7:'DecrWrap'}
    comps={1:'Never',2:'Less',3:'Equal',4:'LEqual',5:'Greater',6:'NotEqual',7:'GEqual',8:'Always'}
    def val(d,default,enum=None):
        n=d.get('name','');v=d.get('val',default)
        if n not in ('','<noninit>'):return '['+identifier(n)+']'
        need(isinstance(v,(int,float)) and int(v)==v,'invalid stencil value')
        if enum is not None:
            need(v in enum,'invalid stencil enum');return enum[v]
        need(0<=v<=255,'invalid stencil mask/reference');return str(int(v))
    scalars=[(label,val(st.get(k,{}),d),str(d)) for k,label,d in [('stencilRef','Ref',0),('stencilReadMask','ReadMask',255),('stencilWriteMask','WriteMask',255)]]
    groups=[]
    for k,suffix in [('stencilOp',''),('stencilOpFront','Front'),('stencilOpBack','Back')]:
        items=[]
        for f,label,d,enum in [('comp','Comp',8,comps),('pass','Pass',0,ops),('fail','Fail',0,ops),('zFail','ZFail',0,ops)]:
            items.append((label+suffix,val(st.get(k,{}).get(f,{}),d,enum),enum[d]))
        groups.append(items)
    changed=[any(v!=d for _,v,d in group) for group in groups]
    mixed=changed[0] and any(changed[1:])
    if mixed:
        # Only disjoint non-default common/face fields are unambiguous.
        # Omit default common fields so they cannot override face-specific values.
        need(not any(groups[0][i][1]!=groups[0][i][2] and any(g[i][1]!=g[i][2] for g in groups[1:]) for i in range(4)),'ambiguous common and face stencil state')
    if not any(changed) and all(v==d for _,v,d in scalars):return []
    selected=([x for g in groups for x in g if x[1]!=x[2]] if mixed else groups[1]+groups[2] if any(changed[1:]) else groups[0])
    return ['Stencil {']+[' '+k+' '+v for k,v,_ in scalars+selected]+['}']

@lru_cache(maxsize=256)
def relift_cached(path, expected, research_fp64=False):
    blob=Path(path).read_bytes()
    need(hashlib.sha256(blob).hexdigest()==expected,'cached DXBC hash mismatch')
    try:
        explicit = expected in EXPLICIT_GS_INIT_SHA256
        if native_bridge._transform and len(blob) <= 32*1024**2:
            packet = program_packet(blob, explicit_gs_init=explicit, research_fp64=research_fp64)
            result = native_bridge.transform(20, packet)
            if result is not None:
                return program_result(result)['hlsl']
        return lift(analyze(blob), explicit_gs_init=explicit, research_fp64=research_fp64)
    except (Unsupported,ValueError,TypeError,IndexError) as ex:raise Blocked('native HLSL unavailable: '+str(ex)) from ex

def candidate_source(root, info, sha, research_fp64=False, *, verify_dxbc=False):
    if not verify_dxbc and not research_fp64 and sha not in EXPLICIT_GS_INIT_SHA256 and info.get('hlsl_file') and not ({'ftoi','ftou','div','resinfo'} & info.get('opcode_histogram',{}).keys()):
        path=(root/info['hlsl_file']).resolve()
        need(path.is_relative_to(root.resolve()) and path.is_file(),'cached HLSL unavailable')
        return path.read_text(encoding='utf-8')
    need(info.get('format')=='DXBC' and info.get('file'),'native HLSL unavailable')
    path=(root/info['file']).resolve();need(path.is_relative_to(root.resolve()) and path.is_file(),'cached DXBC unavailable')
    return relift_cached(str(path),sha,research_fp64)

def grab_pass(pa,variants):
    need(not variants and not pa.get('m_ProgramMask') and not pa.get('m_UseName'),'unexpected GrabPass programs')
    need(not any(prog.get(k) for prog in pa.values() if isinstance(prog,dict) for k in ('m_SubPrograms','m_PlayerSubPrograms')),'unexpected GrabPass stage')
    n=pa.get('m_TextureName','');need(isinstance(n,str),'invalid GrabPass texture')
    if n:identifier(n)
    t=tags(pa.get('m_Tags',{}));state_tags=tags(pa.get('m_State',{}).get('m_Tags',{}))
    need(not t or not state_tags or t==state_tags,'conflicting GrabPass tags')
    return ['  GrabPass {']+(['   '+quote(n)] if n else [])+(['   '+(t or state_tags)] if t or state_tags else [])+['  }']

def extra_stage_inventory(variants,report):
    groups={}
    for v in variants:
        if v['stage'] in ('progVertex','progFragment'):continue
        k=(v['subshader'],v['pass'],v['stage']);g=groups.setdefault(k,{'subshader':k[0],'pass':k[1],'stage':k[2],'variants':[]})
        g['variants'].append({'keywords':v.get('keywords_from_pass',[]),'binding_status':v['binding_status'],
            'programs':[{'sha256':c['sha256'],'profile':report['unique_programs'].get(c['sha256'],{}).get('profile'),'ir_status':report['unique_programs'].get(c['sha256'],{}).get('ir_status')} for c in v['candidates']]})
    return {'scope':'Inventory of extra stages; standalone geometry lift is experimental, hull/domain not reconstructed','stages':list(groups.values())}

@lru_cache(maxsize=256)
def stage_signatures(path, expected):
    b=Path(path).read_bytes();need(hashlib.sha256(b).hexdigest()==expected,'geometry link DXBC SHA-256 mismatch')
    ir=analyze(b);return ir['profile'],ir['signatures']

def check_geometry_link(root,report,stages,allow_empty=False):
    sigs=[]
    for stage,profile in zip(stages,('vs_','ps_','gs_')):
        sha=stage['candidates'][0]['sha256'];info=report['unique_programs'][sha]
        need(info.get('file') and info.get('format')=='DXBC','geometry link missing DXBC')
        path=(root/info['file']).resolve();need(path.is_relative_to(root.resolve()) and path.is_file(),'geometry link missing DXBC')
        actual,s=stage_signatures(str(path),sha);need(actual.startswith(profile),'geometry link stage profile mismatch');sigs.append(s)
    def link(producer,consumer,rasterizer=False):
        try:
            out=full_precision_signature(producer,'OSGN','OSG1','OSG5');inp=full_precision_signature(consumer,'ISGN','ISG1')
        except ValueError as ex:raise Blocked(str(ex)) from ex
        need((out or (allow_empty and out==[] and not rasterizer)) and inp is not None,'geometry link missing signatures')
        # Rasterizer inputs do not need a preceding shader output. PrimitiveID
        # in GS comes from IA; in PS with GS it must come from GS output.
        generated={'SV_ISFRONTFACE','SV_SAMPLEINDEX','SV_COVERAGE'} if rasterizer else {'SV_PRIMITIVEID','SV_GSINSTANCEID'}
        table={}
        for item in out:
            k=(item['semantic'].upper(),item['index']);need(k not in table and item.get('stream',0)==0,'geometry link duplicate/multistream output');table[k]=item
        for item in inp:
            k=(item['semantic'].upper(),item['index'])
            if k[0] in generated:continue
            v=table.get(k);need(v is not None and v['component_type']==item['component_type'] and v['mask'].bit_count()>=item['mask'].bit_count(),'geometry link incompatible semantic '+str(k))
    link(sigs[0],sigs[2]);
    if not (allow_empty and full_precision_signature(sigs[2],'OSGN','OSG1','OSG5')==[]): link(sigs[2],sigs[1],True)


@lru_cache(maxsize=128)
def empty_stage_ir(path,sha):
    blob=Path(path).read_bytes();need(hashlib.sha256(blob).hexdigest()==sha,'empty stage DXBC hash mismatch')
    return analyze(blob)

def check_tessellation_instancing(stages,irs):
    from tess_research import sig,signature_key
    need([v['stage'] for v in stages]==['progVertex','progFragment','progHull','progDomain'] and
         all(v.get('modern_qualification')==QUALIFICATION and INSTANCING_KEY in v['keywords_from_pass']
             for v in stages),'tessellation instancing requires four qualified instance stages')
    vs,ps,hs,ds=irs
    def ids(ir,out=False):
        return [signature_key(x) for x in sig(ir,out) if x['semantic'].upper()=='SV_INSTANCEID']
    inputs=ids(vs)
    need(len(inputs)==1 and inputs[0][1:4]==(0,8,1) and inputs[0][-1]==1,'invalid vertex instance ID')
    outputs=ids(ds,True)
    need(len(outputs)==1 and outputs==ids(ps) and outputs[0][1:4]==(0,0,1) and outputs[0][-1]==1,
         'incompatible domain instance ID')
    for v in stages[2:]:
        b=v['bindings']
        cbs=[cb for cb in b.get('m_ConstantBuffers',[]) if cb['resolved_name']=='UnityInstancing_PerDraw0']
        need(len(cbs)==1 and sum(x['resolved_name']=='UnityInstancing_PerDraw0' for x in b.get('m_ConstantBufferBindings',[]))==1,
             'missing tessellation instance matrices')
        instancing_layout(cbs[0])


def check_projected_link(vertex_ir,fragment_ir):
    """Check actual DXBC VS/PS interface for inferred research pairs."""
    from tess_research import sig,check_link
    need(vertex_ir['profile'].startswith('vs_') and fragment_ir['profile'].startswith('ps_'),'projection stage profile mismatch')
    a,b=sig(vertex_ir,True),sig(fragment_ir)
    check_link(a,b,True)
    table={(v['semantic'].upper(),v['index']):v for v in a}
    seen=set()
    for v in b:
        k=(v['semantic'].upper(),v['index']);need(k not in seen,'duplicate projection consumer semantic');seen.add(k)
        if k[0] in ('SV_ISFRONTFACE','SV_SAMPLEINDEX','SV_COVERAGE','SV_PRIMITIVEID'):continue
        need(v['mask'] and table[k]['mask']&v['mask']==v['mask'],'projection incompatible semantic mask '+str(k))


def empty_stage_source(root,report,stages):
    """Only original empty signatures / system-only geometry are handled here.
    A synthetic transport semantic is never used by the original GS body.
    These research paths require target compiler/runtime qualification."""
    def read(v):
        sha=v['candidates'][0]['sha256']; info=report['unique_programs'][sha]
        path=(root/info['file']).resolve();need(path.is_relative_to(root.resolve()) and path.is_file(),'empty stage DXBC unavailable')
        return empty_stage_ir(str(path),sha)
    def sig(ir,output):return full_precision_signature(ir['signatures'], 'OSGN' if output else 'ISGN','OSG1' if output else 'ISG1','OSG5' if output and ir['profile'].startswith('gs_') else None)
    def is_ret_only(ir):
        return sig(ir,False)==[] and sig(ir,True)==[] and [i['name'] for i in ir['instructions'] if i['name']!='dcl_global_flags']==['ret'] and all(i['name']!='dcl_global_flags' or i['tokens'] in (['0100086a'],['0100006a']) for i in ir['instructions'])
    vs,ps=map(read,stages[:2]);src={};flags=[]
    if len(stages)==3:
        gs=read(stages[2]);inputs=sig(gs,False);outputs=sig(gs,True)
        if is_ret_only(vs) and inputs and all(x['semantic'].upper() in ('SV_PRIMITIVEID','SV_GSINSTANCEID') for x in inputs):
            src['progVertex']='// Original VS has empty signatures and returns immediately. Transport value is not read by GS.\nfloat4 main() : SV_Position { return float4(0,0,0,1); }\n'
            src['progGeometry']=lift(gs,system_only_gs=True)
            flags.append('EMPTY_VS_SYSTEM_ONLY_GS_TRANSPORT')
        elif outputs==[] and all(i['name'].startswith('dcl_') or i['name']=='ret' for i in gs['instructions']):
            src['progGeometry']=lift(gs,no_emit_gs=True)
            flags.append('ORIGINAL_ZERO_EMISSION_GS')
    elif is_ret_only(vs) and is_ret_only(ps):
        src={'progVertex':'// Original DXBC is ret-only with empty signatures.\nvoid main() { return; }\n', 'progFragment':'// Original DXBC is ret-only with empty signatures.\nvoid main() { return; }\n'}
        flags.append('ORIGINAL_RET_ONLY_PASS')
    return src,flags


def emit_variant_blocks(blocks,dynamic,fog_aliases,sections=None):
    """Share *exact emitted text*, never just DXBC hashes. The original
    keyword dispatch remains authoritative, including its missing-state error.
    Section order is unchanged, so includes, undefines and resource layouts
    retain their original per-variant preprocessing context. Unsupported
    shapes or non-beneficial factoring retain the old emitter verbatim.
    """
    selectors=[]
    if len(blocks)>1:
        selectors=native_bridge.selectors(blocks,dynamic,fog_aliases) if len(blocks)>=32 else None
        if selectors is None:
            selectors=[('#if ' if i==0 else '#elif ')+condition(k,dynamic,fog_aliases)
                       for i,(k,_) in enumerate(blocks)]
    legacy=[]
    for bi,(keywords,block) in enumerate(blocks):
        if selectors:legacy.append(selectors[bi])
        legacy+=block
    if len(blocks)>1:legacy+=['#else','#error FACS unexpected keyword combination','#endif']
    if len(blocks)<2 or sections is None or len(sections)!=len(blocks):return legacy
    # Each row has its unique validation marker, declarations, prelude,
    # vertex and fragment source. Never combine or reorder stage bodies.
    if any(len(row)!=5 or list(sum(row,()))!=block for row,(_,block) in zip(sections,blocks)):return legacy
    prefix='SHADERREFORGE_INTERNAL_VARIANT_'
    if any(prefix in k for keywords,_ in blocks for k in keywords) or any(prefix in str(v) for v in fog_aliases.values()):return legacy
    factored = native_bridge.factor_sections(selectors, sections)
    if factored is not None:
        return factored or legacy
    if any(prefix in line for line in legacy):return legacy
    # Source-location and counter macros are not safe to move between lines.
    if any(re.search(r'\b__(?:LINE|FILE|COUNTER|INCLUDE_LEVEL)__\b',line) for line in legacy):return legacy
    active=prefix+'ACTIVE'
    tables=[];indices=[]
    for column in range(1,5):
        # Python tuple equality checks the complete text, not a hash alone.
        lookup={};table=[];ids=[]
        for row in sections:
            part=row[column]
            if part not in lookup:lookup[part]=len(table);table.append(part)
            ids.append(lookup[part])
        tables.append(table);indices.append(ids)
    macros=[prefix+str(i) for i in range(len(tables))]
    result=[]
    # Clear internal macros even if a compiler invocation defined them.
    for macro in [active,*macros]:result.append('#undef '+macro)
    for bi,((keywords,_),row) in enumerate(zip(blocks,sections)):
        result.append(selectors[bi])
        result.extend(row[0]);result.append('#define '+active+' 1')
        for i,table in enumerate(tables):
            if len(table)>1:result.append('#define '+macros[i]+' '+str(indices[i][bi]))
    result+=['#else','#error FACS unexpected keyword combination','#endif','#if defined('+active+')']
    for i,table in enumerate(tables):
        if len(table)==1:result.extend(table[0]);continue
        for j,part in enumerate(table):
            result.append(('#if ' if j==0 else '#elif ')+macros[i]+' == '+str(j));result.extend(part)
        result+=['#else','#error ShaderReforge internal variant selector mismatch','#endif']
    result.append('#endif')
    for macro in [active,*macros]:result.append('#undef '+macro)
    return result if sum(len(x)+1 for x in result)<sum(len(x)+1 for x in legacy) else legacy


def validate_dependencies(dependencies):
    need(isinstance(dependencies,list),'invalid ShaderLab dependencies')
    seen=set()
    for dep in dependencies:
        need(isinstance(dep,dict),'invalid ShaderLab dependency')
        slot=dep.get('from')
        target=dep.get('to')
        need(isinstance(slot,str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',slot)
             and slot.casefold() not in seen,'invalid or duplicate ShaderLab dependency slot')
        need(isinstance(target,str) and target.strip() and not any(ord(c)<32 for c in target),'invalid dependency target')
        seen.add(slot.casefold())


def assemble(root,s,report,namespace,resolve=None,validation_plan=None,allow_sparse=False,sparse_records=None,diagnostic=None,allow_native=False,native_records=None,allow_unresolved_sampler=False,sampler_calibration=None,*, scoped_selection=None,export_name=None,qualified_shortcuts=False,modern_variants=None,probe_source=False):
    need(sampler_calibration is None or (allow_native and native_records is not None),"sampler calibration requires research qualification record")
    need(not allow_unresolved_sampler or (allow_native and allow_sparse and native_records is not None),"unresolved sampler is non-installable audit only")
    def context(**fields):
        if diagnostic is not None:diagnostic.clear();diagnostic.update(fields)
    context(phase="metadata")
    folder=root/s['folder'];parsed=json.loads((folder/'metadata.json').read_text(encoding='utf-8'))['m_ParsedForm']
    is_modern=any(prog.get('m_PlayerSubPrograms') for sub in parsed.get('m_SubShaders',[]) for pa in sub.get('m_Passes',[]) for prog in pa.values() if isinstance(prog,dict))
    need(not s['errors'],'extraction error')
    if is_modern:
        allowed=(QUALIFICATION,PROBE_QUALIFICATION) if probe_source else (QUALIFICATION,)
        need(modern_variants is not None and modern_variants and all(v.get('modern_qualification') in allowed for v in modern_variants), 'modern PlayerSubPrograms mapping not qualified')
        qualifications={v['modern_qualification'] for v in modern_variants}
        need(len(qualifications)==1,'mixed modern source qualifications')
        source_probe=PROBE_QUALIFICATION in qualifications
        vv=repair_variant_keywords(parsed,modern_variants)
        need(native_records is not None,'modern mapping requires research qualification record')
        rec={'model':['MODERN_PLAYER_SUBPROGRAMS'],'qualification':next(iter(qualifications)),'runtimeQualification':'NOT_RUN'}
        if source_probe:rec.update(sourceUnityVersion=s['unity_version'],sourceSemantics='UNVALIDATED')
        native_records.append(rec)
    else:
        source_probe=False
        vv=repair_variant_keywords(parsed,json.loads((folder/'variants.json').read_text(encoding='utf-8')))
    matrix_layouts={(cb['resolved_name'],cb['m_Size']) for v in vv for cb in v['bindings'].get('m_ConstantBuffers',[]) if declaration_matched(v) and any(p.get('m_ArraySize',0)>0 for p in cb.get('m_MatrixParams',[]))} if is_modern else set()
    custom_layouts=paired_custom_layouts(vv) if is_modern else {}
    dependencies=parsed.get('m_Dependencies',[])
    if dependencies:
        context(phase='dependencies')
        need(is_modern and resolve is not None and scoped_selection is None and not source_probe,'shader dependencies')
        validate_dependencies(dependencies)
    if scoped_selection is not None:
        # An independently matched original program tuple, exported as an
        # isolated pass. Never insert an alias into the ordinary shader domain.
        si,pi,selected=scoped_selection
        sub=parsed['m_SubShaders'][si]
        pa=sub['m_Passes'][pi]
        need(pa.get('m_Type',0)==0,'scoped selection must be a programmable pass')
        stage_variants=[v for v in vv if v['subshader']==si and v['pass']==pi and frozenset(v['keywords_from_pass'])==selected]
        vv=[dict(v,subshader=0,**{'pass':0}) for v in stage_variants]
        parsed=dict(parsed,m_SubShaders=[dict(sub,m_Passes=[pa])],m_FallbackName='')
    context(phase="fallback")
    fallback_name=parsed.get('m_FallbackName','')
    if fallback_name:
        if resolve is None:
            need(fallback_name in ('Diffuse','VertexLit'),'custom fallback not reconstructed');fallback=LEGACY_ALIASES[fallback_name]
        else:fallback=resolve(fallback_name,'Fallback')
    else:fallback=None
    context(phase="properties")
    name=export_name or recovered_names(namespace,report.get('shaders',[])).get(s['folder'],namespace+'/'+s['name']);lines=['// EXPERIMENTAL desktop reconstruction; verify in Unity. Not original source.','Shader '+quote(name),' {',' Properties {']
    if source_probe:lines.insert(1,'// SOURCE SCHEMA PROBE ONLY: '+s['unity_version']+'; semantics and runtime NOT qualified.')
    for p in parsed['m_PropInfo']['m_Props']:
        text=prop(p,modern=is_modern);need(not text.startswith('//'),'unsupported property');lines.append('  '+text)
    lines.append(' }');passed=0
    for si,sub in enumerate(parsed['m_SubShaders']):
        lines+=[' SubShader {','  '+tags(sub['m_Tags']),f'  LOD {sub["m_LOD"]}']
        for pi,pa in enumerate(sub['m_Passes']):
            context(phase="pass",subshader=si,passIndex=pi)
            variants=[v for v in vv if v['subshader']==si and v['pass']==pi]
            kind=pa.get('m_Type',0)
            if kind==2:
                lines+=grab_pass(pa,variants);continue
            if kind==1:
                need(resolve is not None and pa.get('m_UseName') and not variants and not pa.get('m_ProgramMask'),'unresolved UsePass')
                lines.append('  UsePass '+quote(resolve(pa['m_UseName'],'UsePass')));passed+=1;continue
            need(kind==0 and not pa.get('m_UseName'),'special pass')
            need(all(v['binding_status']=='MATCHED' for v in variants),'unresolved variant')
            tessellation=allow_native and any(v['stage'] in ('progHull','progDomain') for v in variants)
            need(all(v['stage'] in (('progVertex','progFragment','progHull','progDomain','progGeometry') if tessellation else ('progVertex','progFragment','progGeometry')) for v in variants),'extra GPU stage')
            geometry=any(v['stage']=='progGeometry' for v in variants)
            context(phase="domain",subshader=si,passIndex=pi,stages=sorted({v["stage"] for v in variants}))
            projection=[]
            domain,fixed,groups=plan(pa,variants,allow_sparse,allow_native,qualified_shortcuts=qualified_shortcuts,experimental_local_flags=is_modern,projection_records=projection if is_modern else None)
            reused={}
            if is_modern and not geometry and not tessellation:
                def source_ir(v):
                    sha=v['candidates'][0]['sha256'];path=(root/report['unique_programs'][sha]['file']).resolve()
                    need(path.is_relative_to(root.resolve()) and path.is_file(),'projection DXBC unavailable')
                    return empty_stage_ir(str(path),sha)
                for vs,ps in domain.values():check_projected_link(source_ir(vs),source_ir(ps))
                if projection and not source_probe and allow_sparse and qualified_shortcuts and allow_native:
                    from variant_export import orl_vertexlight_pairs
                    rec=projection[0]
                    for k,(vs,ps) in orl_vertexlight_pairs(parsed,pa,variants,domain,rec).items():
                        try:check_projected_link(source_ir(vs),source_ir(ps))
                        except Blocked:continue
                        reused[k]=(vs,ps)
                    if reused:
                        domain.update(reused)
                        left=[state for state in rec['unmatchedKeywords'] if frozenset(state) not in reused]
                        rec.update(combinedCount=len(domain),projectionBeforeReuse=rec['qualification'],
                                   qualification='INFERRED_ORL_VERTEXLIGHT_REUSE',reusedVertexCount=len(reused),
                                   reusedVertexKeywords=sorted(sorted(k) for k in reused),unmatchedKeywords=left)
                        if not left:del rec['missingStage']
            if projection:
                native_records.append({'subshader':si,'passIndex':pi,'model':['INFERRED_STAGE_PAIRING'],**projection[0],'signatureCheck':'PASS'})
            if is_modern and any(f==1 for v in variants for f in v.get("modern_keyword_flags",{}).values()):
                native_records.append({"subshader":si,"passIndex":pi,"model":["MODERN_LOCAL_KEYWORD_FLAGS"],"qualification":"SOURCE_KEYWORD_FLAGS_UNVALIDATED" if source_probe else "UNITY_2022_3_22F1_D3D11_KEYWORD_SPACE"})
            if is_modern:
                from variant_export import coupled_keywords
                linked=coupled_keywords(domain)
                if linked:native_records.append(dict(subshader=si,passIndex=pi,model=['CO_OCCURRING_KEYWORDS'],groups=linked,qualification='OBSERVED_TOGETHER_ONLY'))
            native_groups=[scope for scope,_ in groups if scope.startswith("native:")]
            if native_groups:
                need(native_records is not None,"native shortcut requires qualification record")
                qualification="UNITY_2022_3_22F1_D3D11_BUILTIN_EDITOR_INVENTORY" if qualified_shortcuts else "UNVERIFIED_TARGET_PRAGMA_EXPANSION"
                native_records.append({"subshader":si,"passIndex":pi,"model":native_groups,"observedCount":len(domain),"qualification":qualification})
            missing=expanded_domain(fixed,groups)-set(domain) if allow_sparse else set()
            if missing and sparse_records is not None:
                missing_keys=[sorted(k) for k in sorted(missing,key=lambda x:tuple(sorted(x)))]
                record={"subshader":si,"passIndex":pi,"observedCount":len(domain),"declaredCount":len(domain)+len(missing),"missingKeywords":missing_keys}
                if projection and 'missingStage' in projection[0]:
                    record.update(missingStage=projection[0]['missingStage'],unmatchedKeywords=projection[0]['unmatchedKeywords'])
                if allow_native and len(missing_keys)>4096:
                    record.update(missingCount=len(missing_keys),missingSha256=hashlib.sha256(json.dumps(missing_keys,separators=(',',':')).encode()).hexdigest(),missingKeywords=missing_keys[:128],missingKeywordsTruncated=True)
                sparse_records.append(record)
            dynamic=set().union(*domain)-fixed
            blocks=[];sections=[];markers={};uses_dither=False;uses_instancing=False;uses_procedural=allow_native and any('PROCEDURAL_INSTANCING_ON' in k for k in domain);instancing_layouts=set();instancing_branch_builtins=[];instancing_evidence=[]
            has_qualified_fp64=False
            for keywords,stages in sorted(domain.items(),key=lambda x:tuple(sorted(x[0]))):
                decls={};layouts={};used_builtins=set();code=[];custom_instancing={};inline_slots={}
                context(phase="stage_link",subshader=si,passIndex=pi,keywords=sorted(keywords),programs=[v["candidates"][0]["sha256"] for v in stages])
                research_sources={}
                if tessellation:
                    from tess_research import hull_program,domain_program,sig,check_link,signature_key,patch_signature
                    irs=[]
                    for v in stages:
                        sha=v['candidates'][0]['sha256'];info=report['unique_programs'][sha];path=(root/info['file']).resolve();need(path.is_relative_to(root.resolve()) and path.is_file(),'tessellation DXBC missing');irs.append(empty_stage_ir(str(path),sha))
                    vs,ps,hs,ds=irs[:4]
                    check_link(sig(vs,True),sig(hs));check_link(sig(hs,True),sig(ds))
                    if geometry:
                        gs=irs[4];check_link(sig(ds,True),[x for x in sig(gs) if x['semantic'].upper() not in ('SV_PRIMITIVEID','SV_GSINSTANCEID')]);check_link(sig(gs,True),sig(ps),True)
                    else:check_link(sig(ds,True),sig(ps),True)
                    if INSTANCING_KEY in keywords:
                        check_tessellation_instancing(stages,irs)
                    need([signature_key(x) for x in patch_signature(hs,True)]==[signature_key(x) for x in patch_signature(ds,True)],'tessellation patch constant interface mismatch')
                    need(native_records is not None,'tessellation requires qualification record')
                    rec={'subshader':si,'passIndex':pi,'model':['TRIANGULAR_TESSELLATION']+(['TESSELLATION_INSTANCING'] if INSTANCING_KEY in keywords else []),'qualification':'UNVERIFIED_TARGET_STAGE_INTERFACE'}
                    if rec not in native_records:native_records.append(rec)
                if allow_native and not tessellation:
                    # Only inspect unusual stages; ordinary output remains identical.
                    unusual=any(report['unique_programs'][v['candidates'][0]['sha256']].get('native_reason')=='missing legacy input/output signature' for v in stages)
                    if geometry:
                        try:check_geometry_link(root,report,stages)
                        except Blocked as ex:
                            if str(ex)!='geometry link missing signatures':raise
                            unusual=True
                    if unusual:
                        research_sources,flags=empty_stage_source(root,report,stages)
                        if flags:
                            need(native_records is not None,'research stage requires qualification record')
                            for f in flags:
                                rec={'subshader':si,'passIndex':pi,'model':[f],'qualification':'UNVERIFIED_TARGET_STAGE_INTERFACE'}
                                if rec not in native_records:native_records.append(rec)
                if geometry and not tessellation:check_geometry_link(root,report,stages, bool(research_sources))
                stage_starts=[]
                for v,prefix in zip(stages,('FACSVert','FACSFrag','FACSHull','FACSDomain','FACSGeom') if tessellation else ('FACSVert','FACSFrag','FACSGeom')):
                    stage_starts.append(len(code))
                    sha=v['candidates'][0]['sha256'];info=report['unique_programs'][sha]
                    context(phase='stage',subshader=si,passIndex=pi,keywords=sorted(keywords),stage=v['stage'],sha256=sha,profile=info.get('profile'),file=info.get('file'),native_reason=info.get('native_reason'),opcode_histogram=info.get('opcode_histogram',{}),bindings=v['bindings'])
                    need(info.get('validation',{}).get('status') not in ('COMPILE_FAILED','ERROR'),'FXC failed')
                    bool_verified=False
                    if any(p.get('m_Type')==2 for cb in v['bindings'].get('m_ConstantBuffers',[]) for p in cb.get('m_VectorParams',[])):
                        path=(root/info['file']).resolve();need(path.is_relative_to(root.resolve()) and path.is_file(),'bool verification DXBC unavailable');blob=path.read_bytes();need(hashlib.sha256(blob).hexdigest()==sha,'bool verification DXBC hash mismatch');bool_verified=verify_bool_reads(analyze(blob),v['bindings'])
                    if tessellation and v['stage'] in ('progHull','progDomain'):
                        funcs,wrapper=(hull_program(hs) if v['stage']=='progHull' else domain_program(ds))
                        code.extend(stage_source(src,v,p,decls,layouts,used_builtins,bool_verified,modern_matrix_layouts=matrix_layouts) for p,src in funcs);code.append(wrapper);continue
                    fp64=allow_native and sha==QUALIFIED_FP64_SHA256
                    has_qualified_fp64|=fp64
                    inline={};unresolved_inline=[]
                    if allow_native:
                        from sampler_research import inline_bindings
                        subprograms=pa.get(v['stage'],{}).get('m_SubPrograms',[])
                        # Older saved analyses can omit the serialized program
                        # table and retain only resolved bindings and programs.
                        sp={'m_Samplers':v['bindings'].get('m_Samplers',[])} if 'modern_group' in v else subprograms[v['variant']] if subprograms else {}
                        if sp.get('m_Samplers'):
                            path=(root/info['file']).resolve();need(path.is_relative_to(root.resolve()) and path.is_file(),'sampler DXBC unavailable')
                            inline=inline_bindings(path,sha,sp['m_Samplers'],v['bindings'],unresolved=unresolved_inline if allow_unresolved_sampler else None,calibration=sampler_calibration if s.get('unity_version')==SOURCE_VERSION else None,modern=is_modern)
                    if fp64 or (inline and not unresolved_inline):
                        need(native_records is not None,'FP64/inline sampler requires qualification record')
                        calibrated=bool(sampler_calibration and inline and any(x['sampler'] in (85,86) and x['bindPoint'] in inline for x in sp.get('m_Samplers',[])))
                        rec={'subshader':si,'passIndex':pi,'model':(['FP64_PRECISE'] if fp64 else [])+(['CALIBRATED_INLINE_SAMPLER' if calibrated else 'RDEF_INLINE_SAMPLER'] if inline and not unresolved_inline else []),'qualification':'UNVERIFIED_TARGET_COMPILER'}
                        if is_modern and inline:
                            for slot,sampler_name in inline.items():
                                need(sampler_name in inline_slots or sampler_name not in decls,'inline sampler name collision')
                                need(sampler_name not in inline_slots or inline_slots[sampler_name]==slot,'inline sampler slot conflict')
                                inline_slots[sampler_name]=slot
                            rec.update(model=['UNITY_2022_INLINE_SAMPLER'],qualification='SOURCE_SAMPLER_ENCODING_UNVALIDATED' if source_probe else 'MEASURED_D3D11_WIN64_2022_3_22F1',
                                       samplers=[dict(x,hlsl=inline[x['bindPoint']]) for x in sp['m_Samplers']])
                        elif calibrated:rec['calibrationInputSha256']=sampler_calibration['inputSha256']
                        if rec not in native_records:native_records.append(rec)
                    code.append(stage_source(research_sources[v['stage']] if v['stage'] in research_sources else candidate_source(root,info,sha,fp64,verify_dxbc=is_modern),v,prefix,decls,layouts,used_builtins,modern_matrix_layouts=matrix_layouts,custom_layouts=custom_layouts,custom_instancing=custom_instancing,**({"bool_verified":True} if bool_verified else {}),**({"allow_uniform":True,"allow_procedural":True,"inline_samplers":inline,"allow_dither":allow_sparse} if allow_native else {})))
                    if unresolved_inline:
                        rec={'subshader':si,'passIndex':pi,'stage':v['stage'],'keywords':sorted(keywords),'model':['UNRESOLVED_INLINE_SAMPLER'],'qualification':'BLOCKED_UNRESOLVED_SERIALIZED_STATE','states':unresolved_inline}
                        if rec not in native_records:native_records.append(rec)
                        code.append('#error FACS unresolved serialized inline sampler state: '+','.join(str(x) for x in sorted({a['code'] for a in unresolved_inline})))
                context(phase="merged_declarations",subshader=si,passIndex=pi,keywords=sorted(keywords))
                if 'unity_DitherMask' in used_builtins or 'samplerunity_DitherMask' in used_builtins:
                    uses_dither=True
                    need(native_records is not None and allow_native and allow_sparse,'dither resource audit only')
                    rec={'subshader':si,'passIndex':pi,'model':['LOD_DITHER_TYPED_RESOURCE'],'qualification':'UNVERIFIED_TARGET_INCLUDE_AND_RESOURCE_BINDING'}
                    if rec not in native_records:native_records.append(rec)
                instancing_layouts.update(used_builtins&{'FACSInstancingPerDraw0','FACSInstancingPerDraw0Uniform','FACSInstancingLOD','FACSInstancingInverse','FACSInstancingDualLOD'})
                if custom_instancing:
                    need(is_modern and native_records is not None and INSTANCING_KEY in keywords,'custom instancing research only')
                    rec={'subshader':si,'passIndex':pi,'model':['TERRAIN_PATCH_INSTANCING' if 'Terrain' in custom_instancing and custom_instancing['Terrain']==TERRAIN_PATCH[1] else 'CUSTOM_INSTANCING_PAIRED_LAYOUT'],'qualification':'UNVERIFIED_TARGET_INSTANCING_LAYOUT','buffers':sorted(custom_instancing)}
                    if rec not in native_records:native_records.append(rec)
                if used_builtins&{'FACSInstancingDualLOD','FACSInstancingLOD','FACSInstancingInverse','FACSCustomInstancing','FACSInstancingPerDraw0Uniform','FACSInstancingPerDraw0','FACSInstancingPerDraw2','FACSInstancingPerDraw2SH','unity_BaseInstanceID','unity_InstanceCount'}:
                    need(INSTANCING_KEY in keywords or (uses_procedural and 'PROCEDURAL_INSTANCING_ON' in keywords),'instancing buffer outside instancing branch');uses_instancing=True
                if 'unity_StereoEyeIndex' in used_builtins:
                    need(not (set(keywords)&{INSTANCING_KEY,'PROCEDURAL_INSTANCING_ON','DOTS_INSTANCING_ON','UNITY_SINGLE_PASS_STEREO','STEREO_INSTANCING_ON','STEREO_MULTIVIEW_ON'}),'legacy stereo index outside desktop/multipass domain')
                if INSTANCING_KEY in keywords:
                    remapped=referenced_instancing_remaps(used_builtins,code)
                    stage_code=['\n'.join(code[i:j]) for i,j in zip(stage_starts,stage_starts[1:]+[len(code)])]
                    raw_safe=set();unsafe=set()
                    for v,src in zip(stages,stage_code):
                        reads=referenced_instancing_remaps(used_builtins,[src]);qualified=raw_instancing_remaps(v,reads);raw_safe.update(qualified);unsafe.update(reads-qualified)
                    instancing_branch_builtins.append(unsafe)
                    # Scope macro removal to the selected original branch. All Unity
                    # includes have already been expanded; direct indexed reads
                    # continue to use unity_Builtins2Array rather than these names.
                    if remapped:
                        instancing_evidence.append({'keywords':sorted(keywords),'remappedGlobals':sorted(remapped),'stages':[{'stage':v['stage'],'sha256':v['candidates'][0]['sha256'],'remappedGlobals':sorted(referenced_instancing_remaps(used_builtins,[src])),'bindings':v['bindings']} for v,src in zip(stages,stage_code)]})
                    if raw_safe and not unsafe:code=['#undef '+n for n in sorted(raw_safe)]+code
                marker='facs_validation_branch_'+hashlib.sha256((str(si)+':'+str(pi)+':'+','.join(sorted(keywords))).encode()).hexdigest()[:20] if len(domain)>1 else ''
                markers[keywords]=marker
                marker_lines=['   static const uint '+marker+' = 0u;'] if marker else []
                declaration_lines=['   '+line for line in grouped_declarations(decls,layouts,used_builtins,custom_instancing,inline_slots)]
                blocks.append((keywords,marker_lines+declaration_lines+code))
                if (missing or is_modern) and not geometry and not tessellation and not uses_procedural and len(code)>=2 and all(x.startswith('#undef ') for x in code[:-2]) and all(not x.startswith('#error ') for x in code[-2:]):
                    sections.append(tuple(map(tuple,(marker_lines,declaration_lines,code[:-2],code[-2:-1],code[-1:]))))
            split_layout=instancing_layouts&{'FACSInstancingLOD','FACSInstancingInverse'}
            if 'FACSInstancingDualLOD' in instancing_layouts:
                need(not split_layout and 'FACSInstancingPerDraw0Uniform' not in instancing_layouts and native_records is not None,'mixed two-matrix LOD layout')
                native_records.append({'subshader':si,'passIndex':pi,'model':['DUAL_MATRIX_LOD'],'qualification':'UNVERIFIED_TARGET_INSTANCING_LAYOUT'})
            if split_layout:
                need('FACSInstancingPerDraw0' not in instancing_layouts and not uses_procedural and native_records is not None,'mixed split instancing layout')
                native_records.append({'subshader':si,'passIndex':pi,'model':sorted(split_layout),'qualification':'UNVERIFIED_TARGET_INSTANCING_LAYOUT'})
            if 'FACSInstancingPerDraw0Uniform' in instancing_layouts:
                need(allow_native and instancing_layouts-split_layout=={'FACSInstancingPerDraw0Uniform'} and native_records is not None,'mixed uniform instancing layout')
                native_records.append({'subshader':si,'passIndex':pi,'model':['UNIFORM_PERDRAW0'],'qualification':'UNVERIFIED_TARGET_INSTANCING_LAYOUT'})
            if uses_procedural:
                need(native_records is not None,'procedural instancing requires qualification record')
                native_records.append({'subshader':si,'passIndex':pi,'model':['PROCEDURAL_INSTANCING_ORIGINAL_BODY'],'qualification':'UNVERIFIED_TARGET_INSTANCING_LAYOUT'})
            if uses_instancing or uses_procedural:
                context(phase='instancing',subshader=si,passIndex=pi,instancingEvidence=instancing_evidence)
                need(any(scope=='global' and set(choices) in ([{frozenset(),frozenset({'PROCEDURAL_INSTANCING_ON'})},{frozenset(),frozenset({INSTANCING_KEY}),frozenset({'PROCEDURAL_INSTANCING_ON'})}] if uses_procedural else [{frozenset(),frozenset({INSTANCING_KEY})}]) for scope,choices in groups),'instancing must be an independent global keyword pair')
                need(not any(b & INSTANCING_REMAP for b in instancing_branch_builtins),'instancing branch has implicit Unity matrix/lighting remap')
            if validation_plan is not None:
                validation_plan.append({'subshader':si,'passIndex':pi,'passCount':len(sub['m_Passes']),
                    'name':pa['m_State'].get('m_Name',''),
                    **({'pairing':projection[0]['qualification'] if reused or 'missingStage' in projection[0] else 'INFERRED_SHARED_STAGE_PROJECTION',
                        'originalFullPairsVerified':False} if projection else {}),
                    'variants':[{'observed':sorted(k),'keywords':sorted(k&dynamic),'marker':markers[k],
                                 **({'reusedVertexWithout':'VERTEXLIGHT_ON'} if k in reused else {}),
                                 **({'inferredPair':True} if projection else {}),
                                 **({'stageKeywords':[sorted(v['keywords_from_pass']) for v in stages]} if is_modern else {}),
                                 **{n:v['candidates'][0]['sha256'] for n,v in zip(('vertexSha256','fragmentSha256','hullSha256','domainSha256','geometrySha256') if tessellation else ('vertexSha256','fragmentSha256','geometrySha256'),stages)}}
                                for k,stages in sorted(domain.items(),key=lambda x:tuple(sorted(x[0]))) ]})
            # Independently named stage I/O structs link by HLSL semantics.
            context(phase='render_state',subshader=si,passIndex=pi)
            st=pa['m_State'];need(not st.get('rtSeparateBlend'),'MRT separate blend');need(fog_supported(st),'explicit fog state')
            stencil=stencil_state(st)
            lines+=['  Pass {']
            if st.get('m_Name'):lines.append('   Name '+quote(st['m_Name']))
            lines+=['   '+tags(st.get('m_Tags',{}))]+['   '+x for x in state(st) if not x.startswith('//')]
            lines+=['   '+x for x in stencil]
            lines+=['   HLSLPROGRAM','   #pragma only_renderers d3d11','   #pragma target 5.0']
            if has_qualified_fp64:
                # The full FXC optimization of this lifted program took over
                # six minutes in Unity 2022.3.22f1. Limit the pragma to its pass.
                lines.append('   #pragma skip_optimizations d3d11')
            lines+=['   #pragma vertex FACSVert','   #pragma fragment FACSFrag']
            if geometry:lines.append('   #pragma geometry FACSGeom')
            if tessellation:lines+=['   #pragma hull FACSHull','   #pragma domain FACSDomain','   #pragma require tessellation tesshw']
            fog_directives, fog_aliases=fog_snapshot(st,dynamic)
            pragmas=directives(fixed,groups)
            if uses_procedural:
                original=next((x for x in pragmas if x.startswith('#pragma multi_compile ') and 'PROCEDURAL_INSTANCING_ON' in x.split()),None)
                need(original and set(original.split()[2:]) in ({'_','PROCEDURAL_INSTANCING_ON'},{'_','INSTANCING_ON','PROCEDURAL_INSTANCING_ON'}),'unexpected procedural instancing directive')
                pragmas=[('#pragma multi_compile_instancing' if x==original else x) for x in pragmas];pragmas.append('#pragma instancing_options procedural:FACSProceduralSetup')
                if 'INSTANCING_ON' not in original.split():pragmas.append('#pragma skip_variants INSTANCING_ON')
            elif uses_instancing:
                # Unity recognizes the standard instancing feature and provides the built-in buffers.
                need(pragmas.count('#pragma multi_compile _ INSTANCING_ON')==1,'unexpected instancing directive')
                pragmas=[('#pragma multi_compile_instancing' if x=='#pragma multi_compile _ INSTANCING_ON' else x) for x in pragmas]
            if split_layout or 'FACSInstancingPerDraw0Uniform' in instancing_layouts:pragmas.append('#pragma instancing_options assumeuniformscaling')
            lines+=['   '+x for x in pragmas+fog_directives]
            # The original UnityCG legacy sampler2D helper is unused by lifted
            # code. Hide only that include declaration in this offline audit.
            if uses_dither:lines+=['   #define unity_DitherMask facs_unused_legacy_dither_mask']
            lines+=['   #include "UnityCG.cginc"']
            if uses_dither:lines+=['   #undef unity_DitherMask']
            if uses_procedural:
                # Original DXBC already contains setup arithmetic (or does not
                # use it). Do not invoke Unity's setup a second time.
                lines+=['#if defined(UNITY_PROCEDURAL_INSTANCING_ENABLED)','void FACSProceduralSetup() {}','#endif']
            lines+=emit_variant_blocks(blocks,dynamic,fog_aliases,sections)
            lines+=['   ENDHLSL','  }'];passed+=1
        lines+=[' }']
    need(passed,'no executable passes')
    for dep in dependencies:
        context(phase='dependencies',slot=dep['from'])
        lines.append(' Dependency '+quote(dep['from'])+' = '+quote(resolve(dep['to'],'Dependency')))
    lines+=[' Fallback '+(quote(fallback) if fallback else 'Off'),'}'];return name,'\n'.join(lines)+'\n'

def diagnostic_program(root, report, sha):
    """Small verified evidence for unresolved declarations/signatures. Never
    re-read a bundle or influence eligibility based on diagnostic success."""
    row={'sha256':sha}
    try:
        info=report['unique_programs'][sha]
        if info.get('format')!='DXBC' or not info.get('file'):
            row['error']='DXBC unavailable';return row
        path=(root/info['file']).resolve()
        need(path.is_relative_to(root.resolve()) and path.is_file(),'diagnostic DXBC unavailable')
        blob=path.read_bytes();need(hashlib.sha256(blob).hexdigest()==sha,'diagnostic DXBC SHA-256 mismatch')
        ir=analyze(blob)
        row.update(profile=ir.get('profile'),chunks=ir['chunks'],signatures=ir['signatures'])
        # Include the exact instruction words for declaration flags, input/output
        # ranges and resource types. Limit to 64 rows per program, report truncation.
        wanted={'dcl_global_flags','dcl_index_range','dcl_input','dcl_input_sgv','dcl_input_siv','dcl_input_ps','dcl_input_ps_sgv','dcl_input_ps_siv','dcl_output','dcl_output_sgv','dcl_output_siv','dcl_resource','dcl_sampler','dcl_constant_buffer','dcl_gs_input_primitive','dcl_gs_output_primitive_topology'}
        records=[i for i in ir['instructions'] if i['name'] in wanted]
        row['declarations']=records[:64];row['declarationsOmitted']=max(0,len(records)-64)
    except (OSError,ValueError,TypeError,KeyError,IndexError) as ex:row['error']=str(ex)
    return row


def write_shader_metadata(source, destination, item, report, diagnostics,modern_variants=None):
    """Export repaired data and align blocker evidence with the emitted pass inventory."""
    md=json.loads((source/'metadata.json').read_text(encoding='utf-8'))
    raw=modern_variants if modern_variants is not None else json.loads((source/'variants.json').read_text(encoding='utf-8'))
    try:
        repaired=repair_variant_keywords(md['m_ParsedForm'],raw)
        (destination/'variants.json').write_text(json.dumps(repaired,indent=2,ensure_ascii=False),encoding='utf-8')
        (destination/'reconstructed.shaderlab.txt').write_text(skeleton(md,repaired),encoding='utf-8')
        if item['status']=='BLOCKED' and any(v['stage'] not in ('progVertex','progFragment') for v in repaired):
            inventory=extra_stage_inventory(repaired,report)
            (destination/'ExtraStages.json').write_text(json.dumps(inventory,indent=2,ensure_ascii=False),encoding='utf-8')
            for d in diagnostics:
                if d['folder']==item['folder'] and d['reason']=='extra GPU stage':
                    d['extraStageEvidence']=[x for x in inventory['stages'] if x['subshader']==d.get('subshader') and x['pass']==d.get('passIndex')]
        if item['status']=='BLOCKED' and 'keyword domain' in item.get('reason',''):
            domains=inspect_domain(md['m_ParsedForm'],repaired)
            (destination/'VariantDomain.json').write_text(json.dumps(domains,indent=2,ensure_ascii=False),encoding='utf-8')
            for d in diagnostics:
                if d['folder']==item['folder']:
                    d['domainEvidence']=[x for x in domains['passes'] if x['subshader']==d.get('subshader') and x['pass']==d.get('passIndex')]
    except (KeyError,ValueError,TypeError,IndexError):
        for filename in ('variants.json','reconstructed.shaderlab.txt'):
            shutil.copy2(source/filename,destination/filename)
    shutil.copy2(source/'metadata.json',destination/'metadata.json')


def export_report(root,project,allow_sparse=False,*, output_parent=None,compatibility=True,experimental_modern=False,modern=False,probe_source=False,workers=1):
    """Keep the original Python API default for existing integrations."""
    project=Path(project).resolve()
    need(not probe_source or (experimental_modern and output_parent is not None and not compatibility),'source version probe requires --stage-export --experimental-modern')
    need(not modern or not compatibility,'modern export requires the standard namespace')
    need(not experimental_modern or (output_parent is not None and not compatibility),'modern research requires --stage-export and nonlegacy namespace')
    try:
        if output_parent is not None:
            return _export_report(root,project,allow_sparse,Path(output_parent).resolve(),compatibility,experimental_modern or modern,probe_source,workers)
        need((project/'Assets').is_dir() and (project/'ProjectSettings/ProjectVersion.txt').is_file(),'not a Unity project')
        with publish_lock(project):
            return _export_report(root,project,allow_sparse,None,compatibility,modern,workers=workers)
    except ExportConflict as ex:
        raise Blocked(str(ex)) from ex


class _NeedsCoordinator(Exception):
    """The shader depends on another shader in the same export."""


def _make_builder(root,stage,r,namespace,names,published,calibration,allow_sparse,
                  compatibility,experimental_modern,probe_source,*,pending=None):
    # Each worker owns a graph. Only the coordinator can recurse across shaders.
    worker=pending is None
    if worker:
        names = names.copy()
    results={}
    diagnostics=[]
    modern_rows={}
    completed=set()
    by_key={s['folder']:s for s in r['shaders']}
    published_passes={}

    def existing(s):
        return published.get(Path(s['folder']).name.casefold())

    def checked_existing(s):
        row,source=existing(s)
        need(row['original']==s['name'],'published shader identity does not match the saved analysis')
        name,passes=shader_declarations(source,passes=True)
        need(name==quote(row['shader'])[1:-1],'published ShaderLab name changed: '+str(source))
        published_passes[s['folder']]=passes
        return row

    def read_parsed(s):
        need(s['folder'] in by_key,'dependency analysis unavailable: '+s['name'])
        if existing(s) and s['folder'] not in published_passes:checked_existing(s)
        return json.loads((root/s['folder']/'metadata.json').read_text(encoding='utf-8'))['m_ParsedForm']
    for s in r['shaders']:
        if existing(s):
            names[s['folder']]=existing(s)[0]['shader']
    graph=DependencyGraph(namespace,r.get('shader_catalog',r['shaders']),read_parsed,names=names,available_passes=published_passes.get)
    def research_pass(shader,pass_name,*,observed=False,partial=False):
        # Stage-only exception for an exact, complete named pass of an
        # otherwise inferred modern candidate. Never permits Fallback.
        key=shader['folder'];row=results.get(key,{})
        if observed:
            if compatibility or not allow_sparse or row.get('status')!='OBSERVED_ONLY_CANDIDATE':return False
        elif not (experimental_modern and allow_sparse and row.get('experimentalModern') and row.get('status')=='INFERRED_STAGE_CANDIDATE'):return False
        f=existing(shader)[1].parent if existing(shader) else stage/Path(key).name
        source=f/'Recovered.shader';plan_path=f/'ValidationPlan.json'
        if not source.is_file() or not plan_path.is_file():return False
        vp=json.loads(plan_path.read_text(encoding='utf-8'))
        if vp.get('shader')!=row['shader'] or not vp.get('observedOnly' if observed else 'inferredStagePairing'):return False
        if hashlib.sha256(source.read_bytes()).hexdigest()!=vp.get('sourceSha256'):return False
        matches=[p for p in vp['passes'] if p.get('name','').upper()==pass_name.upper()]
        if len(matches)!=1 or matches[0].get('pairing') or not matches[0].get('variants'):return False
        if any(v.get('inferredPair') for v in matches[0]['variants']):return False
        if vp.get('observedOnly') and not (f/'SparseCoverage.json').is_file():return False
        selected=matches[0];coverage=f/'SparseCoverage.json'
        gaps=[p for p in json.loads(coverage.read_text(encoding='utf-8'))['passes']
              if (p['subshader'],p['passIndex'])==(selected['subshader'],selected['passIndex'])] if coverage.exists() else []
        if partial:
            if not observed or len(gaps)!=1 or gaps[0]['observedCount']!=len(selected['variants']):return False
            if '#error FACS unexpected keyword combination' not in source.read_text(encoding='utf-8'):return False
        elif gaps:return False
        name,passes=shader_declarations(source,passes=True)
        return name==quote(row['shader'])[1:-1] and pass_name.upper() in passes
    def build(s):
        key=s['folder']
        if key in results:return results[key]['status']=='DESKTOP_CANDIDATE'
        need(key in by_key,'dependency analysis unavailable: '+s['name'])
        s=by_key[key]
        if existing(s):
            row=checked_existing(s)
            results[key]=row
            return row['status']=='DESKTOP_CANDIDATE'
        if not worker and key in pending:
            outcome=pending.pop(key).result()
            if outcome is not None:
                item,evidence=outcome
                results[key]=item
                diagnostics.extend(evidence)
                completed.add(key)
                return item['status']=='DESKTOP_CANDIDATE'
        f=stage/Path(key).name;f.mkdir(exist_ok=True);item={'original':s['name'],'folder':f.name}
        graph.active.add(key);failure_context={}
        try:
            plan_rows=[];sparse=[];native=[]
            if experimental_modern:
                from modern_bindings import build as build_modern
                md=json.loads((root/key/'metadata.json').read_text(encoding='utf-8'))
                if any(prog.get('m_PlayerSubPrograms') for sub in md['m_ParsedForm']['m_SubShaders'] for pa in sub['m_Passes'] for prog in pa.values() if isinstance(prog,dict)):
                    en=json.loads((root/key/'program_index.json').read_text(encoding='utf-8'))
                    modern_rows[key]=build_modern(md,en,root,s['unity_version'],s['build_target'],probe_source=probe_source)
                    item['experimentalModern']=True
            partial_fallbacks=[]
            exact_passes=[]
            partial_passes=[]
            partial_dependencies=[]
            qualified=key in modern_rows and not compatibility and not probe_source and s['unity_version']=='2022.3.22f1'
            def local(candidates):
                return local_targets(s,md.get('m_Dependencies',[]),candidates)
            def resolve_reference(ref,kind):
                target_name=ref.rpartition('/')[0] if kind=='UsePass' else ref
                if worker and target_name in graph.by_name:
                    raise _NeedsCoordinator
                def accept(target):
                    if build(target):
                        return True
                    if kind=='UsePass' and research_pass(target,ref.rsplit('/',1)[1],observed=True):
                        exact_passes.append(ref)
                        return True
                    if qualified and allow_sparse and kind=='Dependency' and local([target]):
                        # Follow a partial dependency only inside this verified export.
                        # A stale previously published file cannot qualify here.
                        row=results[target['folder']]
                        if not existing(target) and row['status'] in ('OBSERVED_ONLY_CANDIDATE','INFERRED_STAGE_CANDIDATE'):
                            partial_dependencies.append(ref)
                            return True
                    if qualified and allow_sparse and kind=='UsePass' and research_pass(target,ref.rsplit('/',1)[1],observed=True,partial=True):
                        partial_passes.append(ref)
                        return True
                    if kind!='Fallback' or compatibility or not allow_sparse:
                        return False
                    row=results[target['folder']]
                    if row['status']!='OBSERVED_ONLY_CANDIDATE':
                        return False
                    partial_fallbacks.append(ref)
                    return True
                name=graph.resolve(key,ref,kind,accept,research_pass=research_pass if experimental_modern and allow_sparse else None,
                                   local=local if qualified else None,modern=qualified,engine=qualified and allow_sparse)
                if kind=='Dependency':
                    edge=graph.edges[key][-1]
                    slot=failure_context.get('slot')
                    if slot:edge['slot']=slot
                    if ref in partial_dependencies:
                        edge['source']='research_partial_dependency'
                if kind=='UsePass' and ref in partial_passes:
                    graph.edges[key][-1]['source']='research_partial_usepass'
                if kind=='UsePass' and ref in exact_passes:
                    graph.edges[key][-1]['source']='verified_complete_pass_of_observed_target'
                if kind=='Fallback' and ref in partial_fallbacks:
                    graph.edges[key][-1]['source']='recovered_observed_only'
                return name
            n,src=assemble(root,s,r,namespace,resolve_reference,plan_rows,allow_sparse,sparse,failure_context,True,native,sampler_calibration=calibration,export_name=names[key],qualified_shortcuts=not compatibility,modern_variants=modern_rows.get(key),probe_source=probe_source)
            (f/'Recovered.shader').write_text(src,encoding='utf-8',newline='\n')
            inferred=any('INFERRED_STAGE_PAIRING' in rec.get('model',[]) for rec in native)
            dependency_research=any(e['source'].startswith('research_') for e in graph.edges[key])
            research_plan={'experimentalModern':True,'runtimeQualification':'NOT_RUN','reconstructionModels':native} if key in modern_rows else {}
            if any(v.get('modern_qualification')==PROBE_QUALIFICATION for v in modern_rows.get(key,[])):
                item['sourceVersionProbe']=True
                research_plan.update(sourceVersionProbe=True,sourceUnityVersion=s['unity_version'],sourceSemantics='UNVALIDATED')
            if inferred:research_plan['inferredStagePairing']=True
            if dependency_research:research_plan['researchDependencies']=[e for e in graph.edges[key] if e['source'].startswith('research_')]
            if partial_fallbacks:
                research_plan.update(observedOnly=True,partialFallbacks=partial_fallbacks)
            (f/'ValidationPlan.json').write_text(json.dumps({'version':1,'shader':n,'sourceSha256':hashlib.sha256(src.encode('utf-8')).hexdigest(),'passes':plan_rows,**({'observedOnly':True} if sparse else {}),**research_plan},indent=2,ensure_ascii=False),encoding='utf-8')
            item.update(status='INFERRED_STAGE_CANDIDATE' if inferred else 'RESEARCH_DEPENDENCY_CANDIDATE' if dependency_research else 'OBSERVED_ONLY_CANDIDATE' if sparse or partial_fallbacks else 'DESKTOP_CANDIDATE',shader=n)
            if inferred:item['inferredStagePairing']=True
            if dependency_research:
                item['researchDependency']=True
                item['reason']='Experimental links: '+', '.join(e['original'] for e in research_plan['researchDependencies'])
            if native:item['reconstructionModels']=native
            if sparse:
                item['reason']='sparse keyword domain: missing combinations intentionally fail compilation; not eligible for automatic A/B' if inferred else 'sparse keyword domain: observed variants only; missing combinations intentionally fail compilation; not eligible for automatic A/B'
                if dependency_research:item['reason']+=' Experimental links: '+', '.join(e['original'] for e in research_plan['researchDependencies'])
                (f/'SparseCoverage.json').write_text(json.dumps({'scope':'Partial experimental shader; missing states are not reconstructed','passes':sparse},indent=2),encoding='utf-8')
            if partial_fallbacks:
                item['partialFallbacks']=partial_fallbacks
                item['reason']=item.get('reason','')+' Partial Fallback: '+', '.join(partial_fallbacks)
        except (Blocked,KeyError,ValueError,TypeError,IndexError,OSError) as ex:
            item.update(status='BLOCKED',reason=str(ex))
            diag={'folder':f.name,'original':s['name'],'reason':str(ex),**failure_context}
            shas=([diag['sha256']] if 'sha256' in diag else diag.get('programs',[]))
            if shas:diag['programEvidence']=[diagnostic_program(root,r,sha) for sha in dict.fromkeys(shas)]
            diagnostics.append(diag)
        finally:graph.active.remove(key)
        if graph.edges[key]:item['dependencies']=graph.edges[key]
        results[key]=item
        return item['status']=='DESKTOP_CANDIDATE'

    def finish(key):
        shader=by_key[key]
        try:
            build(shader)
        except _NeedsCoordinator:
            modern_rows.pop(key,None)
            graph.edges.pop(key,None)
            return None
        item=results[key]
        if key not in completed:
            folder=stage/item['folder']
            write_shader_metadata(root/key,folder,item,r,diagnostics,modern_rows.pop(key,None))
            (folder/'Recovery.json').write_text(json.dumps(item,indent=2,ensure_ascii=False),encoding='utf-8')
        if worker:
            evidence=diagnostics[:]
            diagnostics.clear()
            results.pop(key)
            graph.edges.pop(key,None)
            return item,evidence
        return item

    return finish,diagnostics


_worker_finish = ContextVar('shader_worker_finish')


def _init_shader_worker(*settings):
    finish, _ = _make_builder(*settings)
    _worker_finish.set(finish)


def _shader_job(key):
    return _worker_finish.get()(key)


def _export_report(root,project,allow_sparse,output_parent,compatibility,experimental_modern=False,probe_source=False,workers=1):
    import pipeline_bridge
    if pipeline_bridge.enabled():
        try:
            return pipeline_bridge.export_project(root,project,allow_sparse,output_parent,compatibility,experimental_modern,probe_source,workers)
        except ValueError as ex:
            raise Blocked(str(ex)) from ex
    root=Path(root).resolve();project=Path(project).resolve();need((project/'Assets').is_dir() and (project/'ProjectSettings/ProjectVersion.txt').is_file(),'not a Unity project')
    r=json.loads((root/'report.json').read_text(encoding='utf-8'));need(r['status'] in ('EXTRACTED','PARTIAL'),'analysis did not finish')
    calibration=installed_calibration() if any(s.get('unity_version')==SOURCE_VERSION for s in r['shaders']) else None
    need(re.fullmatch(r'[0-9a-f]{64}',r['input_sha256']),'invalid analysis input SHA-256')
    identifiers=set()
    object_ids=set()
    export_names=set()
    for shader in r['shaders']:
        relative=Path(shader['folder'])
        folder=(root/relative).resolve()
        need(folder!=root and folder.is_relative_to(root),'shader folder escapes the saved analysis')
        identifier=folder.relative_to(root).as_posix().casefold()
        need(identifier not in identifiers,'duplicate shader identifier: '+shader['folder'])
        identifiers.add(identifier)
        if 'serialized_file' in shader and 'path_id' in shader:
            object_id=(shader['serialized_file'].casefold(),str(shader['path_id']))
            need(object_id not in object_ids,'duplicate serialized shader identity: '+shader['folder'])
            object_ids.add(object_id)
        name=relative.name.rstrip(' .').casefold()
        need(name and name not in export_names,'duplicate shader export folder: '+relative.name)
        export_names.add(name)
    namespace=('FACS/Recovered/' if compatibility else 'Recovered/')+r['input_sha256'][:12]
    parent=output_parent if output_parent is not None else project/'Assets'/('FACSRecoveredShaders' if compatibility else 'RecoveredShaders')
    if output_parent is not None:
        need(not any(part.lower() in ('assets','packages') for part in parent.parts) and not parent.is_relative_to(root),'staged export must be outside Assets, Packages and the source analysis')
    plain_path(parent)
    target=parent/r['input_sha256'][:12]
    plain_path(target)
    need(output_parent is None or not target.exists(),'export already exists; use a new staging folder: '+str(target))
    published=published_shaders(target,r['input_sha256']) if output_parent is None else {}
    destination=target/('Batch-'+uuid.uuid4().hex) if target.exists() else target
    names=recovered_names(namespace,r.get('shader_catalog',r['shaders']))
    if output_parent is not None:parent.mkdir(parents=True,exist_ok=True)
    # Stage outside Assets, publish once to avoid importing half-written shaders.
    with staging_directory(parent if output_parent is not None else project,'shaderreforge-export-') as tmp:
        stage=tmp/target.name
        stage.mkdir()
        items=[]
        reused=[]
        settings=(root,stage,r,namespace,names,published,calibration,allow_sparse,
                  compatibility,experimental_modern,probe_source)
        pending={}
        finish,diagnostics=_make_builder(*settings,pending=pending)
        notify=export_progress(len(r['shaders'])) if os.getenv('SR_PROGRESS') else None
        jobs=[s['folder'] for s in r['shaders'] if Path(s['folder']).name.casefold() not in published]
        with worker_pool(min(workers,max(1,len(jobs))),_init_shader_worker,settings) as pool:
            if pool:
                for key in jobs:
                    pending[key]=pool.submit(_shader_job,key)
                    if notify:pending[key].add_done_callback(partial(notify,key))
            for s in r['shaders']:
                previous=published.get(Path(s['folder']).name.casefold())
                if previous:
                    reused.append(previous[0])
                else:
                    items.append(finish(s['folder']))
                if notify:notify(s['folder'])
        version=json.loads((Path(__file__).resolve().parents[1] / 'package.json').read_bytes())['version']
        summary={'export_version':version,'observed_sparse_enabled':allow_sparse,'analysis_version':r.get('version'),'input':r['input'],'input_sha256':r['input_sha256'],'analysis':str(root),'selected':len(items),'excluded':len(r['excluded_shaders']),'statuses':dict(collections.Counter(i['status'] for i in items)),'shaders':items}
        if probe_source:summary.update(sourceVersionProbe=True,sourceSemantics='UNVALIDATED',runtimeQualification='NOT_RUN',stageOnly=True)
        if reused:summary['reused']=len(reused)
        if not items and target.exists():
            print('PROJECT EXPORT '+str(target),flush=True)
            print(f'Reused {len(reused)} existing shaders',flush=True)
            return summary
        if output_parent is None:
            check_shader_names(project/'Assets',[quote(row['shader'])[1:-1] for row in items if 'shader' in row])
        (stage/'BlockerDiagnostics.json').write_text(json.dumps({'scope':'First blocking location per shader; not exhaustive; source analysis unchanged; bounded DXBC declaration/signature evidence and failing keyword domain where available','input_sha256':r['input_sha256'],'reasons':dict(collections.Counter(d['reason'] for d in diagnostics)),'blocked':diagnostics},indent=2,ensure_ascii=False),encoding='utf-8')
        (stage/'ExportReport.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False),encoding='utf-8')
        parent.mkdir(parents=True,exist_ok=True)
        need(not destination.exists(),'export destination was created during staging')
        stage.rename(destination)
    print('PROJECT EXPORT '+str(target),flush=True);print(json.dumps(summary['statuses']),flush=True);return summary

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    add_workers(p)
    p.add_argument('analysis')
    p.add_argument('project')
    p.add_argument('--probe-modern-source',action='store_true',help='Research only: test the 2022.3 patch-family source schema')
    p.add_argument('--stage-export',help='Prepare the export under a new folder outside Unity Assets and Packages')
    p.add_argument('--observed-sparse',action='store_true',help='Opt in to incomplete sparse-domain candidates with explicit missing-state errors')
    p.add_argument('--modern',action='store_true',help='Reconstruct Unity 2022.3.22f1 Win64 D3D11 PlayerSubPrograms')
    p.add_argument('--experimental-modern',action='store_true',help='Stage-only 2022.3.22f1 D3D11 parameter mapping research; never publishes to Assets')
    p.add_argument('--legacy-export',action='store_true',help='Use Assets/FACSRecoveredShaders and FACS/Recovered shader names')
    a=p.parse_args()
    export_report(a.analysis,a.project,a.observed_sparse,output_parent=a.stage_export,compatibility=a.legacy_export,experimental_modern=a.experimental_modern,modern=a.modern,probe_source=a.probe_modern_source,workers=a.workers)
