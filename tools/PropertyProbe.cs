using UnityEditor;
using UnityEngine;
using System.IO;
public static class PropertyProbe {
 public static void Run(){
    var shader = AssetDatabase.LoadAssetAtPath<Shader>("Assets/Properties.shader");
    for(int i=0;i<shader.GetPropertyCount();++i)
        Debug.Log("PROPERTY "+shader.GetPropertyName(i)+" type="+shader.GetPropertyType(i)+" flag="+(int)shader.GetPropertyFlags(i));
    Directory.CreateDirectory("PropertyBuild");
    var builds=new[]{new AssetBundleBuild{assetBundleName="properties",assetNames=new[]{"Assets/Properties.shader"}}};
    if(!BuildPipeline.BuildAssetBundles("PropertyBuild",builds,BuildAssetBundleOptions.ForceRebuildAssetBundle|BuildAssetBundleOptions.StrictMode,BuildTarget.StandaloneWindows64))throw new System.Exception("Build failed");
 }
}
