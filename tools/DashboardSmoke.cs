using System;
using System.IO;
using System.Linq;
using UnityEngine;
namespace ShaderReforge.Editor {
internal sealed partial class RecoveryDashboard {
    public static void Smoke() {
        var w = CreateInstance<RecoveryDashboard>();
        try {
            w.reports = Directory.GetFiles("Assets/RecoveredShaders","ExportReport.json",SearchOption.AllDirectories)
                .Select(p => new Location {export=Path.GetFullPath(p)}).ToArray();
            for(int i=0;i<w.reports.Length;i++) {
                w.current=i;
                w.Load();
                if(w.profileWarning || w.rows.Length==0) throw new Exception("Profile or report: "+w.error);
                Drain();
                if(w.rows.Any(r => r.import == ImportState.Failed)) throw new Exception("Import failed");
                bool quick=Environment.GetCommandLineArgs().Contains("-srQuick");
                if(quick) {
                    foreach(var candidate in w.rows.Where(r=>r.import==ImportState.Passed && r.stages<=8)) {
                        w.StartChecks(true,candidate);
                        Drain();
                    }
                } else {
                    w.StartChecks(true);
                    Drain();
                }
                void Drain() {
                    while(w.checks!=null) {
                        if(UnityEditor.EditorApplication.isUpdating || UnityEditor.EditorApplication.isCompiling)
                            throw new Exception("Wait for the Editor to finish importing before running this test");
                        w.TickChecks();
                    }
                }
                foreach(var r in w.rows.Where(Failed)) Debug.Log("FAIL "+r.original+" "+r.importDetails);
                Debug.Log($"SMOKE imported={w.rows.Count(r=>r.import==ImportState.Passed)} failed={w.rows.Count(Failed)} stages={w.rows.Sum(r=>r.checkedStages)}/{w.rows.Sum(r=>r.stages)} errors={w.rows.Sum(r=>r.failedStages)} "+w.error);
                if(w.rows.Any(Failed) || w.rows.Any(r=>(!quick || r.stages<=8) && r.checkedStages!=r.stages) || !w.rows.Any(r=>r.checkedStages>0)) throw new Exception("Validation incomplete");
                var fixture=w.rows.FirstOrDefault(x=>x.shader=="Recovered/Fixture/Mixed");
                if(fixture!=null) {
                    var r=fixture;
                    if(r.checkedStages!=6) throw new Exception("Missing fixture variants");
                    var shader=UnityEditor.AssetDatabase.LoadAssetAtPath<Shader>(r.assetPath);
                    var pass=Read<Plan>(Child(w.reports[w.current].export,r.folder,"ValidationPlan.json")).passes[0];
                    var v=pass.variants[0];
                    v.marker=pass.variants[1].marker;
                    bool rejected=false;
                    try { CheckStage(shader,pass,v,UnityEditor.Rendering.ShaderType.Vertex); }
                    catch(IOException ex) { rejected=ex.Message=="Wrong keyword branch"; }
                    if(!rejected) throw new Exception("Invalid marker accepted");
                    Debug.Log("SMOKE wrong marker rejected");
                }
            }
        } finally { DestroyImmediate(w); }
    }
}
}
