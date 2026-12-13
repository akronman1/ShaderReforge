"""Small synthetic Unity 2022.3.22f1 inline sampler calibration; never auto-qualifies a production mapping."""
import argparse, itertools, json, hashlib
from pathlib import Path
FILTERS=('Point','Linear','Trilinear'); WRAPS=('Repeat','Clamp','Mirror','MirrorOnce'); ANISO=('', 'Aniso2','Aniso4','Aniso8','Aniso16')
PREFIX='ShaderReforgeProbe/Sampler/'
MODES=tuple('_'.join(filter(None,x)) for x in itertools.product(FILTERS,WRAPS,ANISO))
CS='''using UnityEngine;
using UnityEngine.Rendering;
using UnityEditor;
using System;
using System.IO;
using System.Linq;
public static class ShaderReforgeSamplerProbe {
    public static void Build() {
        if (Application.unityVersion != "2022.3.22f1") throw new Exception("Wrong Unity version");
        if (EditorUserBuildSettings.activeBuildTarget != BuildTarget.StandaloneWindows64) throw new Exception("Use -buildTarget Win64");
        if (GraphicsSettings.currentRenderPipeline != null) throw new Exception("Built-in pipeline required");
        PlayerSettings.SetUseDefaultGraphicsAPIs(BuildTarget.StandaloneWindows64, false);
        PlayerSettings.SetGraphicsAPIs(BuildTarget.StandaloneWindows64, new[]{GraphicsDeviceType.Direct3D11});
        var names = Directory.GetFiles("Assets/SamplerProbe", "*.shader").Select(x=>x.Replace('\\\\','/')).OrderBy(x=>x, StringComparer.Ordinal).ToArray();
        if (names.Length != 60) throw new Exception("Incomplete shader fixture");
        var output = Path.GetFullPath("SamplerProbeBuild");
        if (Directory.Exists(output)) throw new Exception("Use a new fixture build destination");
        Directory.CreateDirectory(output);
        var builds = new[]{new AssetBundleBuild{assetBundleName="samplerprobe",assetNames=names}};
        var result = BuildPipeline.BuildAssetBundles(output, builds, BuildAssetBundleOptions.ForceRebuildAssetBundle | BuildAssetBundleOptions.ChunkBasedCompression | BuildAssetBundleOptions.StrictMode, BuildTarget.StandaloneWindows64);
        if (result == null || !File.Exists(Path.Combine(output,"samplerprobe"))) throw new Exception("AssetBundle build failed");
        Debug.Log("SHADERREFORGE_SAMPLER_PROBE_BUILT " + names.Length);
    }
}
'''
def shader(mode):
    return '''Shader "'''+PREFIX+mode+'''" {
 Properties { _MainTex ("Texture", 2D) = "white" {} }
 SubShader { Pass {
 HLSLPROGRAM
 #pragma only_renderers d3d11
 #pragma target 5.0
 #pragma vertex vert
 #pragma fragment frag
 #include "UnityCG.cginc"
 Texture2D<float4> _MainTex;
 SamplerState sampler_'''+mode+''';
 struct Out { float4 pos : SV_POSITION; float2 uv : TEXCOORD0; };
 Out vert(float4 p : POSITION, float2 uv : TEXCOORD0) { Out o; o.pos=UnityObjectToClipPos(p); o.uv=uv; return o; }
 float4 frag(Out i) : SV_Target { return _MainTex.Sample(sampler_'''+mode+''', i.uv); }
 ENDHLSL
 } }
 Fallback Off
}
'''
def generate(root):
    root=Path(root);root.mkdir(parents=True,exist_ok=False)
    (root/'Assets/SamplerProbe').mkdir(parents=True);(root/'Assets/Editor').mkdir();(root/'ProjectSettings').mkdir()
    (root/'ProjectSettings/ProjectVersion.txt').write_text('m_EditorVersion: 2022.3.22f1\nm_EditorVersionWithRevision: 2022.3.22f1 (887be4894c44)\n',encoding='utf-8')
    (root/'Assets/Editor/ShaderReforgeSamplerProbe.cs').write_text(CS,encoding='utf-8')
    for mode in MODES:(root/'Assets/SamplerProbe'/f'{mode}.shader').write_text(shader(mode),encoding='utf-8')
    return len(MODES)
def inspect(root):
    root=Path(root).resolve();report=json.loads((root/'report.json').read_text(encoding='utf-8'))
    if report.get('target')!='Windows/D3D11':raise ValueError('Wrong platform')
    rows={};errors={}
    for s in report['shaders']:
        name=s['name'];mode=name.removeprefix(PREFIX)
        if not name.startswith(PREFIX) or mode not in MODES:continue
        if mode in rows or mode in errors:raise ValueError('Duplicate fixture '+mode)
        try:
            if s['unity_version']!='2022.3.22f1' or s['build_target']!=19 or s.get('errors'):raise ValueError('Wrong source version/target or extraction error')
            path=(root/s['folder']/'variants.json').resolve()
            if not path.is_relative_to(root):raise ValueError('Invalid variant path')
            variants=json.loads(path.read_text(encoding='utf-8'));codes=set();hashes=set();checked=0
            for v in variants:
                if v['stage']!='progFragment' or not v.get('candidates'):continue
                if v.get('modern_qualification')!='UNITY_2022_3_22F1_D3D11_DECLARATION_MATCH' or v.get('binding_status')!='MATCHED':raise ValueError('Unqualified variant')
                b=v['bindings'];sam=b.get('m_Samplers',[]);tex=b.get('m_TextureParams',[])
                if len(sam)!=1 or len(tex)!=1 or tex[0]['resolved_name']!='_MainTex' or tex[0]['m_SamplerIndex']>=0:raise ValueError('Not a single independent inline sampler')
                code=sam[0]['sampler'];slot=sam[0]['bindPoint']
                if type(code) is not int or code<0 or type(slot) is not int or not 0<=slot<16:raise ValueError('Invalid sampler descriptor')
                codes.add(code);checked+=1
                for c in v['candidates']:
                    if c.get('format')!='DXBC':raise ValueError('Non-DXBC candidate')
                    sha=c['sha256'];path=(root/report['unique_programs'][sha]['file']).resolve()
                    if not path.is_relative_to(root) or hashlib.sha256(path.read_bytes()).hexdigest()!=sha:raise ValueError('DXBC hash mismatch')
                    hashes.add(sha)
            if len(codes)!=1 or not checked:raise ValueError('No unique sampler code')
            rows[mode]={'code':next(iter(codes)),'variants':checked,'dxbcSha256':sorted(hashes)}
        except (ValueError, KeyError, TypeError, OSError) as exc:errors[mode]=str(exc)
    for mode in MODES:
        if mode not in rows and mode not in errors:errors[mode]='Missing shader'
    matching=sorted(k for k,v in rows.items() if v['code']==1622)
    return {'version':'2022.3.22f1','target':'Windows/D3D11','inputSha256':report.get('input_sha256'),'expected':len(MODES),'measured':len(rows),'rows':rows,'errors':errors,'code1622Matches':matching,'decision':'UNIQUE_FIXTURE_MATCH_REVIEW_REQUIRED' if not errors and len(matching)==1 else 'BLOCKED_AMBIGUOUS_OR_INCOMPLETE','note':'Requires original build log, matching fixture source and runtime/compiler validation. Never automatically modifies the production mapping.'}
def main():
    p=argparse.ArgumentParser();sub=p.add_subparsers(dest='command',required=True);a=sub.add_parser('generate');a.add_argument('project',type=Path);a=sub.add_parser('inspect');a.add_argument('analysis',type=Path);a.add_argument('report',type=Path);args=p.parse_args()
    if args.command=='generate':print('Generated',generate(args.project),'synthetic shaders')
    else:
        data=inspect(args.analysis);args.report.write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8');print(json.dumps({k:data[k] for k in ('measured','code1622Matches','decision')}))
if __name__=='__main__':main()
