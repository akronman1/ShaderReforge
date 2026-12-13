using System;
using System.IO;
using System.Runtime.InteropServices;
using UnityEditor;
using UnityEngine;
using UnityEngine.Rendering;
using P = System.IntPtr;

public static class StateProbe {
    // Windows SDK d3d11.h, ID3D11Texture2D, Device, DeviceContext, SamplerState
    delegate void GetPointer(P obj, out P value);
    delegate void GetSampler(P obj, uint first, uint count, out P sampler);
    delegate void GetDesc(P obj, [Out] int[] desc);
    static T Api<T>(P obj, int index) where T:Delegate {
        if(obj==P.Zero) throw new Exception("Missing COM object");
        return Marshal.GetDelegateForFunctionPointer<T>(Marshal.ReadIntPtr(Marshal.ReadIntPtr(obj),index*P.Size));
    }
    public static void CheckRecovered(){
        if (SystemInfo.graphicsDeviceType!=GraphicsDeviceType.Direct3D11 || SystemInfo.graphicsMultiThreaded || Application.unityVersion!="2022.3.22f1")
            throw new Exception("Requires 2022.3.22f1 -force-d3d11 -force-gfx-direct");
        ShaderUtil.allowAsyncCompilation=false;
        QualitySettings.anisotropicFiltering=AnisotropicFiltering.Enable;
        var dst=RenderTexture.GetTemporary(32,32);
        var source=new Texture2D(128,128,TextureFormat.RGBA32,true);
        source.Apply();
        P tex=source.GetNativeTexturePtr();
        Api<GetPointer>(tex,3)(tex,out var dev);
        Api<GetPointer>(dev,40)(dev,out var ctx);
        var mat=new Material(Shader.Find("Recovered/87c91441aec2/RED_SIM/GPU Snow"));
        mat.EnableKeyword("SNOW_SMEARING");
        mat.EnableKeyword("SNOW_USE_LIGHTVOLUMES");
        Graphics.Blit(source,dst,mat,0);
        Api<GetSampler>(ctx,75)(ctx,1,1,out var sampler);
        var d=new int[13];
        Api<GetDesc>(sampler,7)(sampler,d);
        Debug.Log("SNOW s1 descriptor="+string.Join(",",d));
        Marshal.Release(sampler);
        Marshal.Release(ctx);
        Marshal.Release(dev);
        UnityEngine.Object.DestroyImmediate(mat);
        UnityEngine.Object.DestroyImmediate(source);
        RenderTexture.ReleaseTemporary(dst);
        if(d[0]!=85 || d[1]!=3 || d[2]!=3 || d[3]!=3 || d[5]!=8)throw new Exception("Wrong sampler state");
    }
    public static void Run() {
        if (SystemInfo.graphicsDeviceType!=GraphicsDeviceType.Direct3D11 || SystemInfo.graphicsMultiThreaded || Application.unityVersion!="2022.3.22f1")
            throw new Exception("Requires 2022.3.22f1 -force-d3d11 -force-gfx-direct");
        var dst=RenderTexture.GetTemporary(32,32);
        var source=new Texture2D(128,128,TextureFormat.RGBA32,true);
        source.Apply();
        P tex=source.GetNativeTexturePtr();
        Api<GetPointer>(tex,3)(tex,out var dev);
        Api<GetPointer>(dev,40)(dev,out var ctx);
        var bundle=AssetBundle.LoadFromFile(Path.GetFullPath("SamplerProbeBuild/samplerprobe"));
        QualitySettings.anisotropicFiltering=AnisotropicFiltering.Enable;
        foreach(var mode in new[]{"Point_Repeat","Trilinear_Clamp","Trilinear_Clamp_Aniso4","Trilinear_Clamp_Aniso8","Trilinear_Clamp_Aniso16"}) {
            var mat=new Material(bundle.LoadAsset<Shader>("assets/samplerprobe/"+mode.ToLowerInvariant()+".shader"));
            Graphics.Blit(source,dst,mat,0);
            Api<GetSampler>(ctx,75)(ctx,0,1,out var sampler);
            var d=new int[13];
            Api<GetDesc>(sampler,7)(sampler,d);
            Debug.Log("PROBE "+mode+" descriptor="+string.Join(",",d));
            Marshal.Release(sampler);
            UnityEngine.Object.DestroyImmediate(mat);
        }
        Marshal.Release(ctx);
        Marshal.Release(dev);
        RenderTexture.ReleaseTemporary(dst);
        bundle.Unload(true);
    }
}
