using System;
using System.IO;
using System.Linq;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEditor;
using UnityEditor.Rendering;
using Stage=UnityEditor.Rendering.ShaderType;

// Explicit checks for this input. No shader code or assets are embedded here.
public static class RuntimeCheck {
    static Shader Find(string name){
        var s=Shader.Find("Recovered/87c91441aec2/5ka/"+name);
        if(!s || !s.isSupported)throw new Exception("Unavailable "+name);
        return s;
    }
    static bool[] Draw(bool instanced, int control){
        var m=new Material(Find("Simple Rotate")){enableInstancing=instanced};
        var mesh=new Mesh();
        mesh.vertices=new[]{new Vector3(-.25f,-.21f,0),new Vector3(-.25f,.31f,0),new Vector3(.35f,-.21f,0)};
        mesh.triangles=new[]{0,1,2,2,1,0};
        mesh.RecalculateNormals();
        mesh.normals=Enumerable.Repeat(Vector3.back,3).ToArray();
        mesh.uv=new[]{Vector2.zero,Vector2.up,Vector2.right};
        var cmd=new CommandBuffer();
        var rt=RenderTexture.GetTemporary(384,128,24,RenderTextureFormat.ARGB32);
        cmd.SetRenderTarget(rt);
        cmd.ClearRenderTarget(true,true,Color.clear);
        cmd.SetViewProjectionMatrices(Matrix4x4.identity,GL.GetGPUProjectionMatrix(Matrix4x4.Ortho(-1.5f,1.5f,-.5f,.5f,.1f,10f),true));
        cmd.SetGlobalVector("_Time",new Vector4(.05f,1,2,3));
        var transforms=new[]{-1f,0f,1f}.Select(x=>Matrix4x4.Translate(new Vector3(x,0,-2))).ToArray();
        var axes=new[]{new Vector4(0,0,1,0),new Vector4(0,0,-1,0),new Vector4(0,0,1,0)};
        var speeds=new[]{0f,57f,134f};
        if(control==1)speeds=new float[3];
        if(control==2)axes[1]=axes[0];
        var mpb=new MaterialPropertyBlock();
        if(instanced){
            mpb.SetVectorArray("_RotationAxis",axes);
            mpb.SetFloatArray("_RotationSpeed",speeds);
            cmd.DrawMeshInstanced(mesh,0,m,0,transforms,3,mpb);
        }else for(int i=0;i<3;i++){
            mpb.SetVector("_RotationAxis",axes[i]);
            mpb.SetFloat("_RotationSpeed",speeds[i]);
            cmd.DrawMesh(mesh,transforms[i],m,0,0,mpb);
        }
        Graphics.ExecuteCommandBuffer(cmd);
        var prev=RenderTexture.active;
        RenderTexture.active=rt;
        var tex=new Texture2D(rt.width,rt.height,TextureFormat.RGBA32,false);
        tex.ReadPixels(new Rect(0,0,rt.width,rt.height),0,0);
        tex.Apply();
        var pixels=tex.GetPixels32().Select(p=>p.a>128).ToArray();
        RenderTexture.active=prev;
        cmd.Release();
        RenderTexture.ReleaseTemporary(rt);
        foreach(var o in new UnityEngine.Object[]{tex,m,mesh})UnityEngine.Object.DestroyImmediate(o);
        return pixels;
    }
    static int[] Delta(bool[] a,bool[] b){
        return Enumerable.Range(0,3).Select(i=>Enumerable.Range(0,a.Length).Count(j=>(j%384)/128==i && a[j]!=b[j])).ToArray();
    }
    static byte[] Compile(string name,Stage stage,string key) {
        var s=Find(name);
        var sub=ShaderUtil.GetShaderData(s).GetSubshader(0);
        var pass=Enumerable.Range(0,sub.PassCount).Select(i=>sub.GetPass(i)).Single(p=>p.Name=="SHADOW_CASTER");
        var r=pass.CompileVariant(stage,new[]{key},ShaderCompilerPlatform.D3D,BuildTarget.StandaloneWindows64);
        if(!r.Success || r.ShaderData==null || r.ShaderData.Length==0)throw new Exception("Shadow compile failed "+name);
        return r.ShaderData;
    }
    public static void Run(){
        ShaderUtil.allowAsyncCompilation=false;
        foreach(var stage in new[]{Stage.Vertex,Stage.Fragment})foreach(var key in new[]{"SHADOWS_DEPTH","SHADOWS_CUBE"}){
            var original=Compile("Simple",stage,key);
            foreach(var name in new[]{"Void","AudioLink","TV"}){
                bool same=original.SequenceEqual(Compile(name,stage,key));
                Debug.Log("USEPASS "+name+" "+key+" "+stage+" identical="+same);
                if(!same)throw new Exception("UsePass bytecode mismatch");
            }
        }
        var a=Draw(false,0);
        var b=Draw(true,0);
        var count=Delta(a,new bool[a.Length]);
        var delta=Delta(a,b);
        var speed=Delta(b,Draw(true,1));
        var axis=Delta(b,Draw(true,2));
        Debug.Log("INSTANCES pixels="+string.Join(",",count)+" mismatch="+string.Join(",",delta)+" speed="+string.Join(",",speed)+" axis="+string.Join(",",axis));
        if(count.Min()<100 || delta.Max()!=0 || speed[0]!=0 || speed[1]<100 || speed[2]<100 || axis[0]!=0 || axis[1]<100 || axis[2]!=0)
            throw new Exception("Instancing mismatch or weak control");
    }
}
