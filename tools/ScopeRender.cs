using System;
using System.Linq;
using UnityEngine;
using UnityEditor;
using UnityEngine.Rendering;
using System.Collections.Generic;

public static class ScopeRender {
    static float[] Pixels(Shader shader,int bits,Mesh mesh,RenderTexture rt) {
        var m=new Material(shader);
        var names=new[]{"PROBE_VERTEX","PROBE_FRAGMENT","PROBE_SHARED","PROBE_GLOBAL"};
        for(int i=0;i<names.Length;i++) if((bits & (1<<i))!=0) m.EnableKeyword(names[i]);
        var old=RenderTexture.active;
        var cmd=new CommandBuffer();
        cmd.SetRenderTarget(rt);
        cmd.ClearRenderTarget(true,true,Color.clear);
        cmd.DrawMesh(mesh, Matrix4x4.identity, m,0,0);
        Graphics.ExecuteCommandBuffer(cmd);
        cmd.Release();
        RenderTexture.active=rt;
        var tex=new Texture2D(rt.width,rt.height,TextureFormat.RGBAFloat,false,true);
        tex.ReadPixels(new Rect(0,0,rt.width,rt.height),0,0);
        tex.Apply();
        var result=tex.GetPixels().SelectMany(p=>new[]{p.r,p.g,p.b,p.a}).ToArray();
        RenderTexture.active=old;
        UnityEngine.Object.DestroyImmediate(tex);
        UnityEngine.Object.DestroyImmediate(m);
        return result;
    }
    public static void Run(){
        ShaderUtil.allowAsyncCompilation=false;
        var source=AssetDatabase.LoadAssetAtPath<Shader>("Assets/Scopes.shader");
        var recovered=AssetDatabase.LoadAssetAtPath<Shader>("Assets/RecoveredScopes.shader");
        var mesh=new Mesh();
        mesh.vertices=new[]{new Vector3(-.9f,-.9f,.5f),new Vector3(-.9f,-.1f,.5f),new Vector3(-.1f,-.9f,.5f)};
        mesh.triangles=new[]{0,1,2,2,1,0};
        var rt=RenderTexture.GetTemporary(32,32,24,RenderTextureFormat.ARGBFloat,RenderTextureReadWrite.Linear);
        var outputs=new List<float[]>();
        for(int i=0;i<16;++i){
            var a=Pixels(source,i,mesh,rt);
            var b=Pixels(recovered,i,mesh,rt);
            if(!a.SequenceEqual(b) || !a.Any(x=>x!=0) || outputs.Any(prev=>prev.SequenceEqual(a)))throw new Exception("Scope mismatch or weak control "+i);
            outputs.Add(a);
        }
        RenderTexture.ReleaseTemporary(rt);
        UnityEngine.Object.DestroyImmediate(mesh);
        Debug.Log("SCOPE_AB 16 distinct states, 32x32 RGBAFloat exact");
    }
}
