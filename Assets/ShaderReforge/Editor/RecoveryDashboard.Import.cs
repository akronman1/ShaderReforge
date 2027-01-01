using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text.RegularExpressions;
using UnityEditor;
using UnityEditor.Rendering;
using UnityEngine;
using UnityEngine.Rendering;
using Stage = UnityEditor.Rendering.ShaderType;

namespace ShaderReforge.Editor
{
    internal sealed partial class RecoveryDashboard
    {
        private enum ImportState { Skipped, Pending, Passed, Failed }
        private bool failuresOnly, profileWarning;
        private IEnumerator<Action> checks;
        private static readonly Regex Markers = new Regex(@"\bfacs_validation_branch_[a-f0-9]{20}\b");

        private void OnDisable() => StopChecks();
        private void StopChecks()
        {
            EditorApplication.update -= TickChecks;
            checks?.Dispose();
            checks = null;
        }

        private void StartChecks(bool deep = false, ShaderRow only = null)
        {
            StopChecks();
            if (only == null) { failuresOnly = false; tableScroll = Vector2.zero; }
            profileWarning = Application.unityVersion != "2022.3.22f1" ||
                Application.platform != RuntimePlatform.WindowsEditor ||
                SystemInfo.graphicsDeviceType != GraphicsDeviceType.Direct3D11 ||
                GraphicsSettings.currentRenderPipeline ||
                EditorUserBuildSettings.activeBuildTarget != BuildTarget.StandaloneWindows64;
            string root = Path.GetFullPath(Application.dataPath) + Path.DirectorySeparatorChar;
            foreach (var r in rows)
            {
                if (only != null && only != r) continue;
                r.import = ImportState.Skipped;
                r.assetPath = r.importDetails = null;
                r.planFailed = false;
                r.checkedStages = r.failedStages = 0;
                if (profileWarning || Array.IndexOf(Statuses, r.status) is < 0 or >= 4) continue;
                string file = Child(reports[current].export, r.folder, "Recovered.shader");
                if (file == null || !file.StartsWith(root, StringComparison.OrdinalIgnoreCase)) continue;
                r.assetPath = "Assets/" + file.Substring(root.Length).Replace('\\', '/');
                r.import = ImportState.Pending;
            }
            if (!rows.Any(r => r.import == ImportState.Pending && (only == null || only == r))) return;
            checks = Work(deep, only).GetEnumerator();
            EditorApplication.update += TickChecks;
        }

        private void TickChecks()
        {
            if (EditorApplication.isUpdating || EditorApplication.isCompiling) return;
            try
            {
                if (checks.MoveNext()) checks.Current();
                else StopChecks();
            }
            catch (Exception e) { StopChecks(); AddError(e.Message); }
            Repaint();
        }

        private IEnumerable<Action> Work(bool deep, ShaderRow only)
        {
            foreach (var r in rows.Where(row => row.import == ImportState.Pending && (only == null || row == only)))
            {
                Shader shader = null;
                Plan plan = null;
                yield return () =>
                {
                    try
                    {
                        shader = AssetDatabase.LoadAssetAtPath<Shader>(r.assetPath);
                        if (!shader) throw new IOException("Missing shader asset: " + r.assetPath);
                        r.importDetails = string.Join("\n", ShaderUtil.GetShaderMessages(shader).Take(12)
                            .Select(m => $"{m.severity} {m.file}:{m.line} {m.message}"));
                        if (!shader.isSupported || ShaderUtil.ShaderHasError(shader))
                            throw new IOException("Unsupported shader or Unity import error");
                        if (shader.name != r.shader) throw new IOException("Shader name mismatch: " + shader.name);
                        r.import = ImportState.Passed;
                        if (!deep) return;
                        var p = Read<Plan>(Child(reports[current].export, r.folder, "ValidationPlan.json"));
                        using var sha = SHA256.Create();
                        string hash = BitConverter.ToString(sha.ComputeHash(File.ReadAllBytes(r.assetPath))).Replace("-", "").ToLowerInvariant();
                        if (p?.passes == null || p.version != 1 || p.shader != shader.name || p.sourceSha256 != hash || p.passes.Length == 0 ||
                            p.passes.Any(x => x?.variants == null || x.variants.Length == 0 || x.variants.Any(v =>
                                v?.keywords == null || !Has(v.vertexSha256) || !Has(v.fragmentSha256) || (x.variants.Length > 1 && !Has(v.marker)))))
                            throw new IOException("Missing, invalid or outdated ValidationPlan.json");
                        plan = p;
                    }
                    catch (Exception e)
                    {
                        if (r.import != ImportState.Passed) r.import = ImportState.Failed;
                        else r.planFailed = true;
                        r.importDetails += "\n" + e.Message;
                    }
                };
                if (plan == null) continue;
                foreach (var pass in plan.passes)
                foreach (var v in pass.variants)
                foreach (var stage in Stages(v))
                    yield return () =>
                    {
                        try { CheckStage(shader, pass, v, stage); }
                        catch (Exception e)
                        {
                            if (++r.failedStages <= 10)
                                r.importDetails += $"\n{pass.subshader}/{pass.passIndex} {stage} [{string.Join(" ", v.keywords)}] {e.Message}";
                        }
                        r.checkedStages++;
                    };
            }
        }

        private static IEnumerable<Stage> Stages(Variant v)
        {
            yield return Stage.Vertex;
            yield return Stage.Fragment;
            if (Has(v.geometrySha256)) yield return Stage.Geometry;
            if (Has(v.hullSha256)) yield return Stage.Hull;
            if (Has(v.domainSha256)) yield return Stage.Domain;
        }

        private static void CheckStage(Shader shader, PlanPass p, Variant v, Stage stage)
        {
            var sub = ShaderUtil.GetShaderData(shader).GetSubshader(p.subshader);
            if (sub.PassCount != p.passCount || p.passIndex < 0 || p.passIndex >= sub.PassCount)
                throw new IOException("Pass count or index mismatch");
            var pass = sub.GetPass(p.passIndex);
            if (pass.IsGrabPass || !pass.HasShaderStage(stage) ||
                (Has(p.name) && !string.Equals(p.name, pass.Name, StringComparison.OrdinalIgnoreCase)))
                throw new IOException("Pass or stage mismatch");
            const BuildTarget target = BuildTarget.StandaloneWindows64;
            const ShaderCompilerPlatform api = ShaderCompilerPlatform.D3D;
            var pre = pass.PreprocessVariant(stage, v.keywords, api, target, true);
            if (!pre.Success || !Has(pre.PreprocessedCode))
                throw new IOException("Preprocess: " + string.Join(" | ", pre.Messages.Select(m => m.message)));
            if (Has(v.marker) && !Markers.Matches(pre.PreprocessedCode).Cast<Match>().Select(m => m.Value)
                .Distinct().SequenceEqual(new[] { v.marker })) throw new IOException("Wrong keyword branch");
            var result = pass.CompileVariant(stage, v.keywords, api, target);
            if (!result.Success || result.ShaderData == null || result.ShaderData.Length == 0 ||
                result.Messages.Any(m => m.severity == ShaderCompilerMessageSeverity.Error))
                throw new IOException("Compile: " + string.Join(" | ", result.Messages.Select(m => m.line + " " + m.message)));
        }
        private static bool Failed(ShaderRow r) => r.import == ImportState.Failed || r.planFailed || r.failedStages > 0;
        private void DrawChecks()
        {
            if (profileWarning)
            {
                EditorGUILayout.HelpBox(T("Checks require ", "Для проверки требуется ") + "Unity 2022.3.22f1 / Win64 / D3D11 / Built-in", MessageType.Info);
                return;
            }
            int total = rows.Count(r => r.import != ImportState.Skipped);
            if (total == 0) return;
            int done = rows.Sum(r => r.checkedStages), bad = rows.Sum(r => r.failedStages);
            EditorGUILayout.LabelField(T("Imported: ", "Импортировано: ") + rows.Count(r => r.import == ImportState.Passed) +
                "/" + total + T("   Stages passed: ", "   Стадий успешно: ") + (done-bad) + "/" +
                rows.Where(r => r.import != ImportState.Skipped).Sum(r => r.stages) + T("   Stage errors: ", "   Ошибок стадий: ") + bad, smallWrap);
            using (new EditorGUILayout.HorizontalScope())
            {
                if (checks != null)
                {
                    GUILayout.Label(T("Checked stages: ", "Проверено стадий: ") + done, EditorStyles.miniLabel);
                    if (GUILayout.Button(T("Stop", "Остановить"))) Defer(StopChecks);
                }
                else
                {
                    if (GUILayout.Button(T("Import check", "Импорт"))) Defer(() => StartChecks());
                    if (GUILayout.Button(T("Check variants", "Варианты"))) Defer(() => StartChecks(true));
                }
                if (GUILayout.Button((failuresOnly ? T("Show all", "Показать все") : T("Errors", "Ошибки")) + " (" + rows.Count(Failed) + ")"))
                    Defer(() => { failuresOnly = !failuresOnly; view = 1; tableScroll = Vector2.zero; filter = 0; search = ""; scroll = Vector2.zero; });
            }
        }

        private void DrawImportRow(ShaderRow r)
        {
            if (r.import == ImportState.Skipped) return;
            string label = r.import == ImportState.Pending ? T("Unchecked", "Не проверен") :
                r.import == ImportState.Failed ? T("Import failed", "Ошибка импорта") : T("Imported", "Импортирован");
            if (r.planFailed) label += T(" · Invalid plan", " · Ошибка плана");
            if (r.checkedStages > 0) label += T(" · Stages passed: ", " · Стадий успешно: ") +
                (r.checkedStages-r.failedStages) + "/" + r.stages + T(" · Errors: ", " · Ошибок: ") + r.failedStages;
            EditorGUILayout.LabelField(label, smallWrap);
            if (expanded != r) return;
            if (checks == null && GUILayout.Button(T("Check variants for this shader", "Проверить варианты этого шейдера")))
                Defer(() => StartChecks(true, r));
            if (!Has(r.importDetails)) return;
            EditorGUILayout.HelpBox(r.importDetails.Trim(), Failed(r) ? MessageType.Error : MessageType.Warning);
            if (GUILayout.Button(T("Copy diagnostics", "Скопировать диагностику")))
                EditorGUIUtility.systemCopyBuffer = r.assetPath + "\n" + r.importDetails.Trim();
        }
    }
}

