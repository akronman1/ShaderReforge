using UnityEditor;
using UnityEngine;
using System.IO;
public static class ScopeProbe {
 public static void Run(){
    var shader = AssetDatabase.LoadAssetAtPath<Shader>("Assets/Scopes.shader");
    foreach(var k in shader.keywordSpace.keywords) Debug.Log("SCOPE "+k.name+" overridable="+k.isOverridable);
    Directory.CreateDirectory("ScopeBuild");
    var builds=new[]{new AssetBundleBuild{assetBundleName="scopes",assetNames=new[]{"Assets/Scopes.shader"}}};
    if(!BuildPipeline.BuildAssetBundles("ScopeBuild",builds,BuildAssetBundleOptions.ForceRebuildAssetBundle|BuildAssetBundleOptions.StrictMode,BuildTarget.StandaloneWindows64))throw new System.Exception("Build failed");
    StateProbe.Run();
 }
}
