using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using UnityEditor;
using UnityEngine;

namespace ShaderReforge.Editor
{
    internal sealed class ShaderDecompilerWindow : EditorWindow
    {
        private const string Pref = "ShaderReforge.";
        private const string PreviousPref = "UnityShaderDecompiler.";
        private const string LegacyPref = "FACS.StandaloneShaderDecompiler.";
        private readonly List<Input> inputs = new List<Input>();
        private readonly Queue<Job> jobs = new Queue<Job>();
        private readonly List<string> exports = new List<string>();
        private readonly List<RecoveryDashboard.Location> dashboardReports = new List<RecoveryDashboard.Location>();
        private string output = "", python = "", external = "", search = "";
        private string log = "", result = "", activity = "", resolvedPython = "", pythonSetting;
        private string selectionFile, runOutput;
        private bool exportProject = true, partial = true, modern = true, settings, showLog, legacyExport;
        private bool excludeKnown = true, excludePostprocessing = true;
        private int completed, failures, totalJobs;
        private Vector2 scroll, logScroll;
        private Process process;
        private ConcurrentQueue<(string line, bool error)> pending;
        private Action<int, string> finished;
        private readonly StringBuilder response = new StringBuilder();
        private bool jsonResponse;
        private float fraction;
        private double started;
        private bool selective;
        private bool technical;
        private bool windowVisible;

        [Serializable] private sealed class Discovery { public Input[] inputs; public string[] errors; }
        [Serializable] private sealed class Input
        {
            public string path, format;
            [NonSerialized] public bool open, fallback;
            [NonSerialized] public Outline outline;
            [NonSerialized] public Dictionary<string, Selection> selected;
        }
        [Serializable] private sealed class Outline
        {
            public string format, unity, compressionLabel, metadataCompression, reader;
            public int version;
            public Node[] files;
        }
        [Serializable] private sealed class Node
        {
            public int index;
            public long size;
            public bool serialized;
            public string name;
            [NonSerialized] public bool open;
            [NonSerialized] public int page;
            [NonSerialized] public ObjectPage objects;
        }
        [Serializable] private sealed class ObjectPage
        {
            public int total, pageSize, version;
            public string unity, target, typeTree;
            public AssetObject[] objects;
        }
        [Serializable] private sealed class AssetObject
        {
            public string id, kind, name;
            public int classId;
            public long size;
            [NonSerialized] public Details details;
        }
        [Serializable] private sealed class Details
        {
            public string name;
            public ProgramInfo[] programs;
            public string[] references, errors;
        }
        [Serializable] private sealed class ProgramInfo { public int slot, count; public string format; }
        [Serializable] private sealed class Selection { public string file, id; }
        [Serializable] private sealed class SelectionList { public Selection[] shaders; }
        private sealed class Job { public string source, destination; public bool fallback; public Selection[] shaders; }

        [MenuItem("Tools/ShaderReforge")]
        private static void Open() => GetWindow<ShaderDecompilerWindow>("ShaderReforge");

        private void OnEnable()
        {
            minSize = new Vector2(560, 420);
            output = NewOutput(Path.GetDirectoryName(Application.dataPath));
            python = EditorPrefs.GetString(Pref + "Python", EditorPrefs.GetString(PreviousPref + "Python", EditorPrefs.GetString(LegacyPref + "Python", "")));
            external = EditorPrefs.GetString(Pref + "Backend", EditorPrefs.GetString(PreviousPref + "Backend", EditorPrefs.GetString(LegacyPref + "Backend", "")));
            legacyExport = EditorPrefs.GetBool(Pref + "LegacyExport", false);
            excludeKnown = EditorPrefs.GetBool(Pref + "ExcludeKnown", true);
            excludePostprocessing = EditorPrefs.GetBool(Pref + "ExcludePostprocessing", true);
            EditorApplication.update += Tick;
        }

        private void OnDisable()
        {
            EditorApplication.update -= Tick;
            Cancel();
            EditorPrefs.SetString(Pref + "Python", python);
            EditorPrefs.SetString(Pref + "Backend", external);
            EditorPrefs.SetBool(Pref + "LegacyExport", legacyExport);
            EditorPrefs.SetBool(Pref + "ExcludeKnown", excludeKnown);
            EditorPrefs.SetBool(Pref + "ExcludePostprocessing", excludePostprocessing);
        }

        private static string NewOutput(string project) =>
            Path.Combine(project, "ShaderReforgeAnalysis", DateTime.Now.ToString("yyyyMMdd_HHmmss_fff"));

        private static string PathField(string label, string value, bool folder = false)
        {
            using (new EditorGUILayout.HorizontalScope())
            {
                string edited = EditorGUILayout.TextField(label, value);
                if (!GUILayout.Button("Browse…", GUILayout.Width(85))) return edited;
                string chosen = folder ? EditorUtility.OpenFolderPanel(label, "", "") :
                    EditorUtility.OpenFilePanel(label, "", "");
                return string.IsNullOrEmpty(chosen) ? edited : chosen;
            }
        }

        private void OnBecameVisible() => windowVisible = true;
        private void OnBecameInvisible() => windowVisible = false;

        private void Tick()
        {
            if (process == null) return;
            // Visible windows apply asynchronous UI changes before layout, not between layout and repaint.
            if (windowVisible) Repaint();
            else Poll();
        }

        private void OnGUI()
        {
            windowVisible = true;
            if (Event.current.type == EventType.Layout) Poll();
            EditorGUILayout.LabelField("ShaderReforge", EditorStyles.boldLabel);
            EditorGUILayout.LabelField("From bytecode to source. | 0.7.0-preview-public.24", EditorStyles.miniLabel);
            using (new EditorGUI.DisabledScope(process != null))
            {
                using (new EditorGUILayout.HorizontalScope())
                {
                    if (GUILayout.Button("Open File…"))
                        OpenInputs(new[] { EditorUtility.OpenFilePanel("Open Unity file", "", "") });
                    if (GUILayout.Button("Clear", GUILayout.Width(60))) { inputs.Clear(); result = ""; search = ""; }
                }
                var drop = GUILayoutUtility.GetRect(0, 35, GUILayout.ExpandWidth(true));
                GUI.Box(drop, "Drop one AssetBundle or Unity file here");
                var evt = Event.current;
                if (process == null && drop.Contains(evt.mousePosition) && (evt.type == EventType.DragUpdated || evt.type == EventType.DragPerform))
                {
                    DragAndDrop.visualMode = DragAndDropVisualMode.Copy;
                    if (evt.type == EventType.DragPerform)
                    {
                        DragAndDrop.AcceptDrag();
                        OpenInputs(DragAndDrop.paths);
                    }
                    evt.Use();
                }
                bool choose = GUILayout.Toolbar(selective ? 1 : 0, new[] { "All custom shaders", "Choose shaders" }) == 1;
                if (choose && !selective && inputs.Count == 1 && inputs[0].outline == null && process == null)
                    OpenContainer(inputs[0]);
                selective = choose;
                if (selective && inputs.Count == 1)
                {
                    using (new EditorGUILayout.HorizontalScope())
                    {
                        search = EditorGUILayout.TextField("Shader name or ID", search);
                        if (GUILayout.Button("Find", GUILayout.Width(60))) SearchOpenFiles();
                        if (GUILayout.Button("Uncheck all", GUILayout.Width(95))) inputs[0].selected.Clear();
                    }
                }
            }
            scroll = EditorGUILayout.BeginScrollView(scroll, GUILayout.MinHeight(95), GUILayout.ExpandHeight(true));
            using (new EditorGUI.DisabledScope(process != null))
            {
                if (inputs.Count == 0) EditorGUILayout.HelpBox("Open a file to recover its shaders.", MessageType.Info);
                foreach (var input in inputs)
                {
                    EditorGUILayout.LabelField(Path.GetFileName(input.path), EditorStyles.boldLabel);
                    if (selective) DrawInput(input);
                    else EditorGUILayout.HelpBox("Recover all matching shaders. Switch to Choose shaders to check individual names.", MessageType.Info);
                }
            }
            EditorGUILayout.EndScrollView();

            var loadable = inputs.Count(i => i.format != "Unrecognized");
            var selected = inputs.Sum(i => i.selected.Count);
            using (new EditorGUI.DisabledScope(process != null))
            {
                settings = EditorGUILayout.Foldout(settings, "Advanced settings", true);
                if (settings)
                {
                    output = PathField("Output directory", output, true);
                    if (GUILayout.Button("Choose a new project output"))
                        output = NewOutput(Path.GetDirectoryName(Application.dataPath));
                    python = PathField("Python 3.10+ (blank = auto)", python);
                    external = PathField("External DXBC tool (optional)", external);
                    exportProject = EditorGUILayout.ToggleLeft("Create recovered shaders in Assets", exportProject);
                    if (exportProject)
                    {
                        partial = EditorGUILayout.ToggleLeft("Include partial keyword variants", partial);
                        legacyExport = EditorGUILayout.ToggleLeft("Use legacy export paths and shader names", legacyExport);
                        if (!legacyExport)
                        {
                            modern = EditorGUILayout.ToggleLeft("Reconstruct Unity 2022.3.22f1 D3D11 PlayerSubPrograms", modern);
                            if (modern && partial)
                                EditorGUILayout.HelpBox("Includes inferred stage pairs and partial keyword sets. Review ValidationPlan.json before use.", MessageType.Info);
                        }
                    }
                }
                if (settings) {
                EditorGUI.BeginChangeCheck();
                excludeKnown = EditorGUILayout.ToggleLeft(new GUIContent("Exclude known Unity built-in shaders", "Exact Unity 2022.3.22f1 names, including editor resources and legacy particle aliases. Choose shaders to recover a custom shader with a matching name."), excludeKnown);
                excludePostprocessing = EditorGUILayout.ToggleLeft("Exclude Unity PostProcessing shaders", excludePostprocessing);
                if (EditorGUI.EndChangeCheck())
                {
                    EditorPrefs.SetBool(Pref + "ExcludeKnown", excludeKnown);
                    EditorPrefs.SetBool(Pref + "ExcludePostprocessing", excludePostprocessing);
                }
                EditorGUILayout.LabelField("Exclusions apply to All custom shaders only.", EditorStyles.miniLabel);
                }
                using (new EditorGUI.DisabledScope(loadable == 0 || (selective && selected == 0)))
                    if (GUILayout.Button(selective ? $"Recover checked shaders ({selected})" : "Recover all custom shaders", GUILayout.Height(30)))
                        StartDecompile(!selective);
            }
            if (process != null)
            {
                EditorGUI.ProgressBar(EditorGUILayout.GetControlRect(false, 22), fraction,
                    activity + "   " + (int)(EditorApplication.timeSinceStartup - started) + " s");
                if (GUILayout.Button("Cancel")) Cancel();
            }
            EditorGUILayout.HelpBox(string.IsNullOrEmpty(result) ? "Ready." : result, MessageType.Info);
            using (new EditorGUILayout.HorizontalScope())
            {
                // Directory existence can change independently of the Editor GUI event loop.
                // Always reserve both controls; only their enabled state may change.
                bool outputExists = Directory.Exists(runOutput);
                using (new EditorGUI.DisabledScope(!outputExists))
                    if (GUILayout.Button("Open output folder") && outputExists) EditorUtility.RevealInFinder(runOutput);
                bool hasExport = exports.Count > 0;
                using (new EditorGUI.DisabledScope(!hasExport))
                    if (GUILayout.Button("Open recovered shaders") && hasExport) EditorUtility.RevealInFinder(Path.GetDirectoryName(exports[0]));
            }
            if (GUILayout.Button("View recovery results")) RecoveryDashboard.Open();
            showLog = EditorGUILayout.Foldout(showLog, "Log", true);
            if (showLog)
            {
                logScroll = EditorGUILayout.BeginScrollView(logScroll, GUILayout.Height(110));
                EditorGUILayout.TextArea(log, GUILayout.ExpandHeight(true));
                EditorGUILayout.EndScrollView();
            }
        }

        private void DrawInput(Input input)
        {
            using (new EditorGUI.IndentLevelScope())
            {
                if (input.outline == null && process == null && GUILayout.Button("List shaders")) OpenContainer(input);
                technical = EditorGUILayout.Foldout(technical, "Reader details", true);
                if (technical)
                {
                if (input.outline == null || input.outline.reader != "UnityPy")
                {
                    if (input.format != "Unrecognized" && GUILayout.Button("Read with optional UnityPy", GUILayout.Width(185)))
                    {
                        input.fallback = true;
                        input.outline = null;
                        input.selected.Clear();
                        OpenContainer(input);
                    }
                }
                else if (GUILayout.Button("Use native reader", GUILayout.Width(185)))
                {
                    input.fallback = false;
                    input.outline = null;
                    input.selected.Clear();
                    OpenContainer(input);
                }
                var outline = input.outline;
                if (outline != null) EditorGUILayout.LabelField(outline.format + " - Unity " + outline.unity);
                }
                if (input.outline == null) return;
                foreach (var node in input.outline.files)
                {
                    if (!node.serialized || node.objects == null) continue;
                    if (node.objects.total > 0) DrawNode(input, node);
                }
            }
        }

        private void DrawNode(Input input, Node node)
        {
            using (new EditorGUI.IndentLevelScope())
            {
                if (node.objects == null)
                {
                    if (GUILayout.Button("Read objects", GUILayout.Width(100))) ReadObjects(input, node, 0);
                    return;
                }
                var page = node.objects;
                EditorGUILayout.LabelField(node.name, EditorStyles.miniLabel);
                using (new EditorGUILayout.HorizontalScope())
                {
                    if (GUILayout.Button("Check page", GUILayout.Width(100)))
                        foreach (var shader in page.objects.Where(x => x.classId == 48 || x.classId == 72))
                            input.selected[node.name + "\0" + shader.id] = new Selection { file = node.name, id = shader.id };
                    using (new EditorGUI.DisabledScope(node.page == 0))
                        if (GUILayout.Button("Previous", GUILayout.Width(70))) ReadObjects(input, node, node.page - 1);
                    using (new EditorGUI.DisabledScope((node.page + 1L) * page.pageSize >= page.total))
                        if (GUILayout.Button("Next", GUILayout.Width(60))) ReadObjects(input, node, node.page + 1);
                    EditorGUILayout.LabelField($"Page {node.page + 1}   {page.total:N0} matches", EditorStyles.miniLabel);
                }
                foreach (var item in page.objects)
                {
                    using (new EditorGUILayout.HorizontalScope())
                    {
                        if (item.classId == 48 || item.classId == 72)
                        {
                            string key = node.name + "\0" + item.id;
                            bool selected = input.selected.ContainsKey(key);
                            if (GUILayout.Toggle(selected, GUIContent.none, GUILayout.Width(17)) != selected)
                            {
                                if (selected) input.selected.Remove(key);
                                else input.selected[key] = new Selection { file = node.name, id = item.id };
                            }
                        }
                        EditorGUILayout.LabelField($"{item.kind}   {item.details?.name ?? item.name}   #{item.id}");
                        if ((item.classId == 21 || item.classId == 48 || item.classId == 72) && GUILayout.Button(item.details == null ? "Details" : "Hide", GUILayout.Width(65)))
                        {
                            if (item.details == null) ReadDetails(input, node, item);
                            else item.details = null;
                        }
                    }
                    if (item.details == null) continue;
                    using (new EditorGUI.IndentLevelScope())
                    {
                        foreach (var program in item.details.programs ?? Array.Empty<ProgramInfo>())
                            EditorGUILayout.LabelField($"Slot {program.slot}   {program.format} × {program.count}   " +
                                (program.format == "DXBC" ? "DXBC backend, bindings required" : "GPU payload analysis"), EditorStyles.miniLabel);
                        foreach (var reference in item.details.references ?? Array.Empty<string>())
                            EditorGUILayout.LabelField(reference, EditorStyles.miniLabel);
                        foreach (var error in item.details.errors ?? Array.Empty<string>())
                            EditorGUILayout.LabelField(error, EditorStyles.miniLabel);
                    }
                }
            }
        }

        private void OpenInputs(string[] paths)
        {
            paths = paths.Where(p => !string.IsNullOrEmpty(p)).ToArray();
            if (paths.Length == 0) return;
            if (paths.Length != 1 || !File.Exists(paths[0])) { result = "Choose one file at a time."; return; }
            RunJson<Discovery>("Scanning files…", "discover " + string.Join(" ", paths.Select(Quote)), value =>
            {
                inputs.Clear();
                search = "";
                var input = value.inputs.FirstOrDefault();
                if (input != null)
                {
                    input.selected = new Dictionary<string, Selection>();
                    input.open = true;
                    inputs.Add(input);
                    result = input.format;
                    if (selective && input.format != "Unrecognized") OpenContainer(input);
                }
                if (value.errors.Length > 0) result += "\n" + string.Join("\n", value.errors.Take(8));
            });
        }

        private string BrowseArgs(string command, Input input) =>
            command + (input.fallback ? " --reader unitypy" : "") + " -- " + Quote(input.path);

        private void OpenContainer(Input input) =>
            RunJson<Outline>("Reading container directory…", BrowseArgs("outline", input), value => {
                input.outline = value;
                foreach (var node in value.files) node.open = node.serialized;
                SearchOpenFiles();
            });

        private void SearchOpenFiles()
        {
            var open = new Queue<(Input input, Node node)>(inputs.SelectMany(i => (i.outline?.files ?? Array.Empty<Node>())
                .Where(n => i.open && n.open && n.serialized).Select(n => (i, n))));
            if (open.Count == 0) { if (inputs.Count == 1 && inputs[0].outline == null) OpenContainer(inputs[0]); else result = "No serialized files."; return; }
            void Next()
            {
                if (open.Count == 0) { result = "Matching shaders: " + inputs.Sum(i => i.outline.files.Sum(n => n.objects?.total ?? 0)); return; }
                var (input, node) = open.Dequeue();
                ReadObjects(input, node, 0, Next);
            }
            Next();
        }

        private void ReadObjects(Input input, Node node, int page, Action next = null) =>
            RunJson<ObjectPage>("Indexing serialized objects…",
                BrowseArgs($"objects --node {node.index} --page {page} --query=" + Quote("shader:" + search.Trim()), input),
                value => { node.page = page; node.objects = value; next?.Invoke(); });

        private void ReadDetails(Input input, Node node, AssetObject item) =>
            RunJson<Details>("Reading object details…", BrowseArgs($"details --node {node.index} --id {item.id}", input),
                value => item.details = value);

        private void RunJson<T>(string label, string args, Action<T> read) where T : class
        {
            if (process != null) return;
            result = "";
            try
            {
                StartProcess("asset_browser.py", args, label, true, (exit, json) =>
                {
                    if (exit == 0) read(JsonUtility.FromJson<T>(json) ?? throw new InvalidDataException("Empty browser response."));
                    else result = json.Length == 0 ? $"Browser request failed (exit {exit})." : json.Trim();
                });
            }
            catch (Exception ex) { result = ex.Message; }
        }

        // Quote arguments using the Windows CRT rules, including trailing slashes.
        private static string Quote(string arg)
        {
            var value = new StringBuilder("\"");
            int slashes = 0;
            foreach (char c in arg)
            {
                if (c == '\\') { slashes++; continue; }
                value.Append('\\', c == '"' ? slashes * 2 + 1 : slashes).Append(c);
                slashes = 0;
            }
            return value.Append('\\', slashes * 2).Append('"').ToString();
        }

        private static string LauncherFlags(string executable) =>
            string.Equals(Path.GetFileNameWithoutExtension(executable), "py", StringComparison.OrdinalIgnoreCase) ? "-3 " : "";

        private static ProcessStartInfo PythonProcess(string executable, string arguments)
        {
            var info = new ProcessStartInfo(executable, LauncherFlags(executable) + arguments)
            {
                UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
            };
            info.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            info.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
            return info;
        }

        private string FindPython()
        {
            string configured = python.Trim();
            foreach (string candidate in configured.Length == 0 ? new[] { "py", "python3", "python" } : new[] { configured })
            {
                try
                {
                    using (var probe = Process.Start(PythonProcess(candidate,
                        "-B -c " + Quote("import sys; sys.exit(0 if sys.version_info >= (3,10) and sys.version_info.major == 3 else 3)"))))
                    {
                        if (!probe.WaitForExit(2000)) { probe.Kill(); continue; }
                        if (probe.ExitCode == 0) return candidate;
                    }
                }
                catch (System.ComponentModel.Win32Exception) { }
            }
            throw new InvalidOperationException("Python 3.10 or newer was not found. Set the path to python.exe under Advanced settings.");
        }

        private static bool IsWithin(string path, string folder) =>
            (path.TrimEnd('\\', '/') + Path.DirectorySeparatorChar).StartsWith(
                folder.TrimEnd('\\', '/') + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase);

        private void StartDecompile(bool all)
        {
            if (process != null) return;
            result = ""; log = ""; exports.Clear(); dashboardReports.Clear(); completed = failures = 0;
            try
            {
                var sources = inputs.Where(i => all ? i.format != "Unrecognized" : i.selected.Count > 0).ToArray();
                if (sources.Length == 0) return;
                string project = Path.GetDirectoryName(Application.dataPath);
                if (string.IsNullOrWhiteSpace(output))
                    throw new InvalidOperationException("Choose an output directory before decompiling.");
                string target = Path.GetFullPath(output);
                if (new[] { Application.dataPath, Path.Combine(project, "Packages"), Path.Combine(project, "Library") }
                    .Any(folder => IsWithin(target, folder)))
                    throw new InvalidOperationException("Choose an output outside Assets, Packages, and Library.");
                if (File.Exists(target) || Directory.Exists(target) && Directory.EnumerateFileSystemEntries(target).Any())
                    throw new InvalidOperationException("Choose a new or empty output directory.");
                if (external.Length > 0 && !File.Exists(external))
                    throw new FileNotFoundException("The external DXBC executable could not be found.");
                runOutput = target;
                totalJobs = sources.Length;
                for (int i = 0; i < sources.Length; i++)
                {
                    var input = sources[i];
                    jobs.Enqueue(new Job { source = input.path, fallback = input.fallback,
                        destination = sources.Length == 1 ? target : Path.Combine(target, $"input-{i + 1:D4}"),
                        shaders = all ? null : input.selected.Values.ToArray() });
                }
                RunNext();
            }
            catch (Exception exception)
            {
                Cancel();
                result = exception.Message;
                log += exception.ToString() + "\n";
            }
        }

        private void RunNext()
        {
            DeleteSelection();
            if (jobs.Count == 0)
            {
                result = $"Recovery finished - {exports.Count} exports - {failures} incomplete runs";
                var reports = dashboardReports.ToArray();
                if (reports.Length > 0) RecoveryDashboard.RememberRun(reports);
                if (exports.Count > 0) EditorApplication.delayCall += () => AssetDatabase.Refresh();
                if (reports.Length > 0) EditorApplication.delayCall += () => RecoveryDashboard.ShowRun(reports);
                string project = Path.GetDirectoryName(Application.dataPath);
                if (IsWithin(runOutput, Path.Combine(project, "ShaderReforgeAnalysis")))
                    output = NewOutput(project);
                return;
            }
            var job = jobs.Dequeue();
            var args = new StringBuilder(Quote(job.source)).Append(" -o ").Append(Quote(job.destination));
            if (job.shaders != null)
            {
                selectionFile = Path.GetTempFileName();
                File.WriteAllText(selectionFile, JsonUtility.ToJson(new SelectionList { shaders = job.shaders }));
                args.Append(" --selection-file ").Append(Quote(selectionFile));
            }
            if (exportProject) args.Append(" --export-project ").Append(Quote(Path.GetDirectoryName(Application.dataPath)));
            if (exportProject && partial) args.Append(" --observed-sparse");
            if (exportProject && modern && !legacyExport) args.Append(" --modern");
            if (exportProject && legacyExport) args.Append(" --legacy-export");
            if (job.shaders == null)
            {
                if (!excludeKnown) args.Append(" --include-known");
                if (!excludePostprocessing) args.Append(" --include-postprocessing");
            }
            if (job.fallback) args.Append(" --reader unitypy");
            if (external.Length > 0) args.Append(" --decompiler ").Append(Quote(Path.GetFullPath(external)));
            int exportStart = exports.Count;
            StartProcess("shaderreforge.py", args.ToString(), "Reading shader programs", false,
                (exit, _) => {
                    var exportPath = exports.Skip(exportStart).LastOrDefault();
                    dashboardReports.Add(new RecoveryDashboard.Location { input = job.source,
                        analysis = Path.Combine(job.destination, "report.json"),
                        export = exportPath == null ? null : Path.Combine(exportPath, "ExportReport.json") });
                    completed++; if (exit != 0) failures++; RunNext();
                });
        }

        private void StartProcess(string script, string args, string label, bool json, Action<int, string> callback)
        {
            string project = Path.GetDirectoryName(Application.dataPath);
            string editor = AssetDatabase.GetAssetPath(MonoScript.FromScriptableObject(this));
            if (string.IsNullOrEmpty(editor))
                throw new FileNotFoundException("Cannot locate the ShaderReforge Editor script.");
            // A Git/registry UPM installation uses a virtual Packages path.
            // PackageInfo resolves it to the actual (possibly read-only) cache directory.
            var package = UnityEditor.PackageManager.PackageInfo.FindForAssetPath(editor);
            string core;
            if (package != null && !string.IsNullOrEmpty(package.resolvedPath))
                core = Path.GetFullPath(Path.Combine(package.resolvedPath, "Core"));
            else if (editor.StartsWith("Assets/", StringComparison.Ordinal))
                core = Path.GetFullPath(Path.Combine(project, Path.GetDirectoryName(editor), "../Core"));
            else
                throw new DirectoryNotFoundException("Cannot resolve the ShaderReforge package path: " + editor);
            string entry = Path.Combine(core, script);
            if (!File.Exists(entry)) throw new FileNotFoundException("The Python core is missing. Reinstall ShaderReforge.", entry);
            if (pythonSetting != python || string.IsNullOrEmpty(resolvedPython))
            {
                resolvedPython = FindPython();
                pythonSetting = python;
            }
            var info = PythonProcess(resolvedPython, "-B -u -X utf8 " + Quote(entry) + " " + args);
            info.WorkingDirectory = core;
            if (!json) info.EnvironmentVariables["SR_PROGRESS"] = "1";
            response.Clear();
            jsonResponse = json;
            var queue = new ConcurrentQueue<(string, bool)>();
            pending = queue;
            activity = label; started = EditorApplication.timeSinceStartup; fraction = 0;
            finished = callback;
            var child = new Process { StartInfo = info };
            child.OutputDataReceived += (_, e) => { if (e.Data != null) queue.Enqueue((e.Data, false)); };
            child.ErrorDataReceived += (_, e) => { if (e.Data != null) queue.Enqueue((e.Data, true)); };
            try
            {
                child.Start();
                process = child;
                child.BeginOutputReadLine();
                child.BeginErrorReadLine();
            }
            catch
            {
                if (process != null) Cancel(); else child.Dispose();
                throw;
            }
        }

        private void Poll()
        {
            if (process == null) return;
            Drain();
            if (!process.HasExited) return;
            process.WaitForExit();
            Drain();
            int exit = process.ExitCode;
            process.Dispose();
            process = null;
            var callback = finished;
            finished = null;
            try { callback(exit, response.ToString()); }
            catch (Exception exception)
            {
                Cancel();
                result = exception.Message;
                log += exception.ToString() + "\n";
            }
            Repaint();
        }

        private void Drain()
        {
            const string exportPrefix = "PROJECT EXPORT ";
            while (pending.TryDequeue(out var item))
            {
                if (jsonResponse)
                    response.AppendLine(item.line);
                else
                {
                    if (item.line.StartsWith("SR_EXPORT ") || item.line.StartsWith("SR_READ ")) {
                        var parts = item.line.Split(' ');
                        if (parts.Length == 3 && int.TryParse(parts[1], out int done) && int.TryParse(parts[2], out int total) && total > 0) {
                            fraction = (float)done / total;
                            activity = (parts[0] == "SR_READ" ? "Reading shaders" : "Writing ShaderLab") + $"   {done} / {total}";
                        }
                        continue;
                    }
                    log += item.line + "\n";
                    if (item.line.StartsWith(exportPrefix, StringComparison.Ordinal))
                        exports.Add(item.line.Substring(exportPrefix.Length).Trim());
                }
            }
            if (log.Length > 30000) log = "[Earlier output omitted]\n" + log.Substring(log.Length - 30000);
        }

        private void DeleteSelection()
        {
            // Clear ownership before attempting cleanup; Unity may restore an empty string.
            string path = selectionFile;
            selectionFile = null;
            if (string.IsNullOrWhiteSpace(path)) return;
            try { File.Delete(path); }
            catch (Exception ex) when (ex is IOException || ex is UnauthorizedAccessException ||
                                       ex is ArgumentException || ex is NotSupportedException ||
                                       ex is System.Security.SecurityException)
            {
                log += "Selection cleanup failed: " + ex.Message + "\n";
            }
        }

        private void Cancel()
        {
            jobs.Clear();
            finished = null;
            if (process != null)
            {
                try
                {
                    if (!process.HasExited)
                    {
                        string tool = Path.Combine(Environment.SystemDirectory, "taskkill.exe");
                        if (Application.platform == RuntimePlatform.WindowsEditor && File.Exists(tool))
                            using (var kill = Process.Start(new ProcessStartInfo(tool, $"/PID {process.Id} /T /F")
                                { UseShellExecute = false, CreateNoWindow = true }))
                                kill.WaitForExit(1000);
                        if (!process.HasExited) process.Kill();
                        process.WaitForExit(1000);
                    }
                    result = jsonResponse ? "Opening cancelled." : "Decompilation cancelled. Incomplete output may remain.";
                }
                catch (Exception exception) { log += exception.Message + "\n"; }
                finally { process.Dispose(); process = null; }
            }
            DeleteSelection();
            Repaint();
        }
    }
}
