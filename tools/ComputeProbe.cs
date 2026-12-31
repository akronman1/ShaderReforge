using UnityEditor;
using UnityEngine;
using UnityEngine.Rendering;
using System.IO;
public static class ComputeProbe {
    public static void Build() {
        Directory.CreateDirectory("Probe");
        PlayerSettings.SetUseDefaultGraphicsAPIs(BuildTarget.StandaloneWindows64,false);
        PlayerSettings.SetGraphicsAPIs(BuildTarget.StandaloneWindows64,new[]{GraphicsDeviceType.Direct3D11,GraphicsDeviceType.Vulkan,GraphicsDeviceType.OpenGLCore});
        var list=new[]{new AssetBundleBuild{assetBundleName="probe.bundle",assetNames=new[]{"Assets/Probe.compute","Assets/Test.shader"}}};
        if(!BuildPipeline.BuildAssetBundles("Probe",list,BuildAssetBundleOptions.ChunkBasedCompression,BuildTarget.StandaloneWindows64)) throw new System.Exception("Build failed");
    }
}
