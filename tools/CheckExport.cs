using System;
using System.IO;
using System.Linq;
using UnityEditor;
using UnityEngine;
using UnityEngine.Rendering;

public static class CheckExport {
    public static void Properties() {
        if (Application.unityVersion!="2022.3.22f1" || SystemInfo.graphicsDeviceType!=GraphicsDeviceType.Direct3D11 ||
            GraphicsSettings.currentRenderPipeline) throw new Exception("Wrong target");
        using(var file=new StreamWriter("properties.tsv",false)) {
            foreach(var path in Directory.GetFiles("Assets/RecoveredShaders","Recovered.shader",SearchOption.AllDirectories)){
                var shader=AssetDatabase.LoadAssetAtPath<Shader>(path.Replace('\\','/'));
                if(shader)foreach(var m in ShaderUtil.GetShaderMessages(shader))
                    Debug.Log("MESSAGE "+shader.name+" "+m.severity+" "+m.line+" "+m.message);
                if(!shader || !shader.isSupported || ShaderUtil.ShaderHasError(shader))
                    throw new Exception("Import failed "+path);
                Debug.Log("IMPORTED "+shader.name);
                for(int i=0;i<shader.GetPropertyCount();++i)
                    file.WriteLine(string.Join("\t",shader.name,shader.GetPropertyName(i),(int)shader.GetPropertyFlags(i),(int)shader.GetPropertyType(i)));
            }
        }
        Debug.Log("PROPERTIES_DONE");
    }
    public static void BuildPartial(){
        PlayerSettings.SetUseDefaultGraphicsAPIs(BuildTarget.StandaloneWindows64,false);
        PlayerSettings.SetGraphicsAPIs(BuildTarget.StandaloneWindows64,new[]{GraphicsDeviceType.Direct3D11});
        var names=Directory.GetFiles("Assets/RecoveredShaders","SparseCoverage.json",SearchOption.AllDirectories)
            .Select(f=>Path.Combine(Path.GetDirectoryName(f),"Recovered.shader").Replace('\\','/')).ToArray();
        if(names.Length==0) throw new Exception("No sparse candidates");
        Directory.CreateDirectory("PartialBuild");
        var builds=new[]{new AssetBundleBuild{assetBundleName="partial",assetNames=names}};
        if(!BuildPipeline.BuildAssetBundles("PartialBuild",builds,BuildAssetBundleOptions.StrictMode | BuildAssetBundleOptions.ForceRebuildAssetBundle,BuildTarget.StandaloneWindows64))
            throw new Exception("Build failed");
        Debug.Log("PARTIAL_BUILT "+names.Length);
    }
    public static void Run(){Properties();BuildPartial();}
}
