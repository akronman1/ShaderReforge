#if UNITY_2022_3_OR_NEWER
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Rendering;
using UnityEngine;
using UnityEngine.Rendering;

namespace ShaderReforge.Editor
{
    // Only prune split states of local toggles which have the same on/off
    // column in every pass. Never replace a requested material keyword.
    internal sealed class ObservedKeywordFilter : IPreprocessShaders
    {
        public int callbackOrder => 0;

#pragma warning disable 0649
        [Serializable] private class Row { public string[] keywords; }
        [Serializable] private class Pass { public Row[] variants; }
        [Serializable] private class Plan
        {
            public int version;
            public string shader, sourceSha256;
            public bool experimentalModern, observedOnly;
            public Pass[] passes;
        }
#pragma warning restore 0649

        private static readonly Regex Toggle = new Regex(
            @"(?m)^[ \t]*#pragma multi_compile_local _ ([a-zA-Z_]\w*)[ \t]*$");

        private static LocalKeyword[][] Groups(Shader shader, string path)
        {
            var empty = Array.Empty<LocalKeyword[]>();
            string file = Path.Combine(Path.GetDirectoryName(path), "ValidationPlan.json");
            if (!File.Exists(file) || !File.Exists(Path.Combine(Path.GetDirectoryName(path), "SparseCoverage.json")))
                return empty;
            if (new FileInfo(file).Length > 16*1024*1024 || new FileInfo(path).Length > 32*1024*1024)
                return empty;
            var plan = JsonUtility.FromJson<Plan>(File.ReadAllText(file));
            if (plan == null || plan.version != 1 || !plan.experimentalModern || !plan.observedOnly ||
                plan.shader != shader.name || plan.passes == null || plan.passes.Length == 0 ||
                plan.passes.Any(p => p?.variants == null || p.variants.Length == 0 ||
                    p.variants.Any(v => v?.keywords == null))) return empty;

            var source = File.ReadAllText(path).Replace("\r\n", "\n");
            using (var sha = SHA256.Create())
            {
                var hash = BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(source))).Replace("-", "").ToLowerInvariant();
                if (hash != plan.sourceSha256) return empty;
            }
            // Unity can assign the same name to different passes. Only use
            // optional both-stage toggles present once in every program.
            var programs = source.Split(new[]{"HLSLPROGRAM"}, StringSplitOptions.None).Skip(1).ToArray();
            if (programs.Length != plan.passes.Length) return empty;
            var toggles = programs.Select(program => Toggle.Matches(program).Cast<Match>()
                .Select(m => m.Groups[1].Value).ToArray()).ToArray();
            var columns = new Dictionary<string,List<LocalKeyword>>();
            foreach (var name in toggles[0].Distinct())
            {
                if (toggles.Any(keys => keys.Count(k => k == name) != 1)) continue;
                var key = shader.keywordSpace.FindKeyword(name);
                if (!key.isValid || key.isOverridable) continue;
                var bits = string.Concat(plan.passes.SelectMany(p => p.variants)
                    .Select(v => v.keywords.Contains(name) ? "1" : "0"));
                if (!bits.Contains("1") || !bits.Contains("0")) continue;
                if (!columns.TryGetValue(bits, out var group)) columns.Add(bits, group = new List<LocalKeyword>());
                group.Add(key);
            }
            return columns.Values.Where(g => g.Count > 1).Select(g => g.ToArray()).ToArray();
        }

        public void OnProcessShader(Shader shader, ShaderSnippetData snippet, IList<ShaderCompilerData> data)
        {
            if (Application.unityVersion != "2022.3.22f1" || !shader.name.StartsWith("Recovered/", StringComparison.Ordinal))
                return;
            var path = AssetDatabase.GetAssetPath(shader);
            if (!path.StartsWith("Assets/RecoveredShaders/", StringComparison.Ordinal) ||
                !path.EndsWith("/Recovered.shader", StringComparison.Ordinal)) return;
            var groups = Groups(shader, path);
            if (groups.Length == 0) return;
            int before = data.Count;
            for (int i = before - 1; i >= 0; --i)
            {
                if (data[i].shaderCompilerPlatform != ShaderCompilerPlatform.D3D) continue;
                var set = data[i].shaderKeywordSet;
                if (groups.Any(g => g.Skip(1).Any(k => set.IsEnabled(k) != set.IsEnabled(g[0]))))
                    data.RemoveAt(i);
            }
            if (data.Count < before)
                Debug.Log($"ShaderReforge {shader.name} {snippet.passName} {snippet.shaderType} excluded {before-data.Count} split states, retained {data.Count}.");
        }
    }
}
#endif
