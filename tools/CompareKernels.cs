using System;
using System.IO;
using System.Linq;
using UnityEditor;
using UnityEngine;
using UnityEngine.Rendering;

public static class CompareKernels
{
    static uint[] Run(string path, string name, uint[] expectedSize)
    {
        var shader = AssetDatabase.LoadAssetAtPath<ComputeShader>(path);
        if (!shader || !shader.HasKernel(name)) throw new Exception("Kernel missing: " + path);
        int k = shader.FindKernel(name);
        shader.GetKernelThreadGroupSizes(k, out uint x, out uint y, out uint z);
        if (!new[]{x,y,z}.SequenceEqual(expectedSize)) throw new Exception("Wrong group size");
        using var buffer = new ComputeBuffer(8, 4);
        var data = Enumerable.Repeat(12345u, 8).ToArray();
        buffer.SetData(data);
        shader.SetBuffer(k, "Result", buffer);
        shader.Dispatch(k, 1, 1, 1);
        buffer.GetData(data);
        return data;
    }
    static ComputeShader LoadKernel(string name, bool recovered)
    {
        string path = recovered ? Directory.GetFiles("Assets","kernel_*.compute")
            .Single(p=>File.ReadLines(p).First()=="#pragma kernel "+name) : "Assets/Probe.compute";
        var shader=AssetDatabase.LoadAssetAtPath<ComputeShader>(path.Replace('\\','/'));
        if(!shader || !shader.HasKernel(name)) throw new Exception("Missing "+name);
        shader.GetKernelThreadGroupSizes(shader.FindKernel(name),out uint x,out uint y,out uint z);
        if(z!=1 || (name=="WriteImage" ? (x!=4 || y!=2) : (x!=8 || y!=1))) throw new Exception("Invalid group size");
        return shader;
    }

    static float[] RunBuffer(string name, bool recovered, float[] values)
    {
        var shader=LoadKernel(name,recovered);
        int k=shader.FindKernel(name);
        using var input=new ComputeBuffer(values.Length,4);
        using var output=new ComputeBuffer(values.Length,4);
        input.SetData(values);
        float[] result=Enumerable.Repeat(float.NaN,values.Length).ToArray();
        output.SetData(result);
        shader.SetBuffer(k,"Samples",input);
        shader.SetBuffer(k,"Values",output);
        shader.Dispatch(k,values.Length/8,1,1);
        output.GetData(result);
        return result;
    }

    static float[] RunImage(bool recovered)
    {
        var shader=LoadKernel("WriteImage",recovered);
        int k=shader.FindKernel("WriteImage");
        var image=new RenderTexture(8,4,0,RenderTextureFormat.ARGBFloat,RenderTextureReadWrite.Linear);
        try {
            image.enableRandomWrite=true;
            if(!image.Create()) throw new Exception("Render texture creation failed");
            shader.SetTexture(k,"Image",image);
            shader.Dispatch(k,2,2,1);
            var read=AsyncGPUReadback.Request(image,0);
            read.WaitForCompletion();
            if(read.hasError) throw new Exception("Readback failed");
            return read.GetData<float>().ToArray();
        } finally { image.Release(); UnityEngine.Object.DestroyImmediate(image); }
    }

    static void CheckExtended()
    {
        var values=Enumerable.Range(0,16).Select(i=>(i-7)*0.25f).ToArray();
        foreach(var name in new[]{"Scale","Reverse","Blend"}) {
            var a=RunBuffer(name,false,values);
            var b=RunBuffer(name,true,values);
            var expected=values.Select((x,i)=>name=="Scale" ? x*1.5f-0.25f :
                name=="Reverse" ? values[i ^ 7] : x*x+2.0f);
            if(!a.SequenceEqual(b) || !b.SequenceEqual(expected)) throw new Exception("Mismatch "+name);
            Debug.Log("GPU MATCH "+name+" "+b.Length+" floats");
        }
        var original=RunImage(false);
        var recovered=RunImage(true);
        var pixels=Enumerable.Range(0,32).SelectMany(i=>new[]{(i%8)*0.25f,(float)(i/8),0.5f,1f});
        if(!original.SequenceEqual(recovered) || !recovered.SequenceEqual(pixels)) throw new Exception("Mismatch WriteImage");
        Debug.Log("GPU MATCH WriteImage "+recovered.Length+" channels");
    }

    public static void Check()
    {
        if (SystemInfo.graphicsDeviceType != GraphicsDeviceType.Direct3D11 || !SystemInfo.supportsComputeShaders)
            throw new Exception("D3D11 compute required");
        foreach (var name in new[]{"Fill","ClearBuffer"})
        {
            var size = name=="Fill" ? new uint[]{8,1,1} : new uint[]{4,2,1};
            var expected = Run("Assets/Probe.compute",name,size);
            var path = Directory.GetFiles("Assets","kernel_*.compute").Single(p=>File.ReadLines(p).First()=="#pragma kernel "+name);
            var actual = Run(path.Replace('\\','/'),name,size);
            if (!actual.SequenceEqual(expected) || actual.Where((v,i)=>v!=(name=="Fill" ? (uint)(i*2+7) : 0u)).Any())
                throw new Exception("Mismatch " + name);
            Debug.Log("GPU MATCH " + name+" "+string.Join(",", actual));
        }
        CheckExtended();
        var files = Directory.GetFiles("Assets/RecoveredShaders","Recovered.shader", SearchOption.AllDirectories);
        foreach (var path in files)
        {
            var shader = AssetDatabase.LoadAssetAtPath<Shader>(path.Replace('\\','/'));
            if (!shader || ShaderUtil.ShaderHasError(shader) || !shader.isSupported) throw new Exception("Shader import failed: "+path);
        }
        Debug.Log("IMPORT MATCH "+files.Length);
        if(files.Length==0 || (Environment.GetCommandLineArgs().Contains("-srFullCorpus") && files.Length!=38)) throw new Exception("Incomplete exports");
    }
}
