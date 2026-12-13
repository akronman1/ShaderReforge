using System;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using System.Security.Cryptography;
using UnityEditor;
using UnityEditor.Rendering;
using UnityEngine;
using UnityEngine.Rendering;
using Stage=UnityEditor.Rendering.ShaderType;

public static class CheckStages {
    [Serializable] class Row {
        public string[] keywords, observed;
        public string marker, vertexSha256, fragmentSha256;
        public bool inferredPair;
    }
    [Serializable] class Pass {
        public int subshader, passCount, passIndex;
        public string name;
        public Row[] variants;
    }
    [Serializable] class Plan {
        public string shader, sourceSha256;
        public Pass[] passes;
    }
    static string Hash(byte[] bytes) {
        using(var sha=SHA256.Create()) return BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-","").ToLowerInvariant();
    }
    static string Messages(ShaderMessage[] items) => string.Join(" | ",items.Select(m=>m.severity+" "+m.line+" "+m.message));
    static string Check(ShaderData.Pass pass, Stage stage, Row row) {
        if(!pass.HasShaderStage(stage)) throw new Exception("Stage missing");
        var p=pass.PreprocessVariant(stage,row.keywords,ShaderCompilerPlatform.D3D,BuildTarget.StandaloneWindows64,true);
        if(!p.Success || string.IsNullOrEmpty(p.PreprocessedCode)) throw new Exception("Preprocess "+Messages(p.Messages));
        var markers=Regex.Matches(p.PreprocessedCode,@"\bfacs_validation_branch_[a-f0-9]{20}\b").Cast<Match>().Select(m=>m.Value).Distinct().ToArray();
        if(!string.IsNullOrEmpty(row.marker) && (markers.Length!=1 || markers[0]!=row.marker))
            throw new Exception("Wrong branch "+string.Join(",",markers));
        var r=pass.CompileVariant(stage,row.keywords,ShaderCompilerPlatform.D3D,BuildTarget.StandaloneWindows64);
        if(!r.Success || r.ShaderData==null || r.ShaderData.Length==0 || r.Messages.Any(m=>m.severity.ToString()=="Error"))
            throw new Exception("Compile "+Messages(r.Messages));
        return Hash(r.ShaderData)+"\t"+Messages(r.Messages);
    }
    public static void Run(){
        if(Application.unityVersion!="2022.3.22f1" || SystemInfo.graphicsDeviceType!=GraphicsDeviceType.Direct3D11 ||
           GraphicsSettings.currentRenderPipeline || EditorUserBuildSettings.activeBuildTarget!=BuildTarget.StandaloneWindows64)
            throw new Exception("Wrong target");
        int failures=0;
        using(var log=new StreamWriter("checks.tsv",false)) {
            log.AutoFlush=true;
            foreach(var file in Directory.GetFiles("Assets/Recovered","ValidationPlan.json",SearchOption.AllDirectories).OrderBy(f=>f)) {
                string path=Path.Combine(Path.GetDirectoryName(file),"Recovered.shader").Replace('\\','/');
                var plan=JsonUtility.FromJson<Plan>(File.ReadAllText(file));
                var shader=AssetDatabase.LoadAssetAtPath<Shader>(path);
                if(!shader || shader.name!=plan.shader || Hash(File.ReadAllBytes(path))!=plan.sourceSha256)throw new Exception("Source mismatch "+path);
                var data=ShaderUtil.GetShaderData(shader);
                Debug.Log("CHECK "+shader.name+" "+Messages(ShaderUtil.GetShaderMessages(shader)));
                foreach(var pp in plan.passes){
                    var sub=data.GetSubshader(pp.subshader);
                    var pass=sub.GetPass(pp.passIndex);
                    if(sub.PassCount!=pp.passCount || pass.IsGrabPass || (!string.IsNullOrEmpty(pp.name) && !string.Equals(pp.name,pass.Name,StringComparison.OrdinalIgnoreCase)))
                        throw new Exception("Pass mismatch "+path+" "+pp.passIndex+" "+sub.PassCount+" "+pass.Name);
                    foreach(var row in pp.variants)foreach(var stage in new[]{Stage.Vertex,Stage.Fragment}) {
                        string api="";
                        Application.LogCallback cb=(m,s,t)=>{if(t==LogType.Error || t==LogType.Assert || t==LogType.Exception || m.IndexOf("incompatible keyword",StringComparison.OrdinalIgnoreCase)>=0) api+=m;};
                        string result;
                        Application.logMessageReceived+=cb;
                        try{
                            result=Check(pass,stage,row);
                            if(api!="")throw new Exception(api);
                        }catch(Exception e){result="FAIL\t"+e.Message;failures++;}
                        finally{Application.logMessageReceived-=cb;}
                        log.WriteLine(string.Join("\t",shader.name,pp.subshader,pp.passIndex,stage,string.Join(" ",row.keywords),row.marker,
                            stage==Stage.Vertex?row.vertexSha256:row.fragmentSha256,row.inferredPair,result.Replace("\r"," ").Replace("\n"," ")));
                    }
                }
            }
        }
        if(failures!=0)throw new Exception("Stage failures "+failures);
    }
}
