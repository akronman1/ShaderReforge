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

            [NonSerialized] public ObjectPage objects;
        }
        [Serializable] private sealed class ObjectPage
        {
            public int total;
            public string outputKey;
            public string unity, target, typeTree;
            public AssetObject[] objects;
        }
        [Serializable] private sealed class AssetObject
        {
            public string id, kind, name, exclusion;
            public int classId, variants;
            [NonSerialized] public Node source;
            public long size;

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

        private string PathField(string label, string value, bool folder = false)
        {
            EditorGUILayout.LabelField(label, EditorStyles.miniLabel);
            using (new EditorGUILayout.HorizontalScope())
            {
                string edited = EditorGUILayout.TextField(value, GUILayout.MinWidth(45));
                if (!GUILayout.Button(T("Browse…", "Выбрать…"), GUILayout.Width(85))) return edited;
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

        private Vector2 settingsScroll;
        private bool russian;
        private int filter;
        private string T(string en, string ru) => russian ? ru : en;
        private AssetObject[] catalog = Array.Empty<AssetObject>();
        private string outputKey = "";

        private static Color Surface(byte dark, byte light)
        {
            byte shade = EditorGUIUtility.isProSkin ? dark : light;
            return new Color32(shade, shade, shade, 255);
        }

        private bool Excluded(AssetObject item) =>
            (excludeKnown && item.exclusion == "KNOWN_BUILTIN_NAME") ||
            (excludePostprocessing && item.exclusion == "KNOWN_POSTPROCESSING_NAMESPACE");

        private static string Key(AssetObject item) => item.source.name + "\0" + item.id;

        private bool Checked(Input input, AssetObject item) =>
            selective ? input.selected.ContainsKey(Key(item)) : item.classId == 48 && !Excluded(item);

        private void Select(Input input, AssetObject item, bool value)
        {
            if (value) input.selected[Key(item)] = new Selection { file = item.source.name, id = item.id };
            else input.selected.Remove(Key(item));
        }

        private void Manual(Input input)
        {
            if (selective) return;
            input.selected.Clear();
            foreach (var item in catalog)
                if (Checked(input, item)) Select(input, item, true);
            selective = true;
        }

        private void PickFile() => OpenInputs(new[] { EditorUtility.OpenFilePanel(T("Open Unity file", "Файл Unity"), "", "") });

        private void Commands(Input input)
        {
            var menu = new GenericMenu();
            menu.AddItem(new GUIContent(T("Results", "Результаты")), false, RecoveryDashboard.Open);
            menu.AddItem(new GUIContent(russian ? "English" : "Русский"), false,
                () => EditorPrefs.SetBool("ShaderReforge.DashboardRussian", !russian));
            menu.AddItem(new GUIContent(T("Log", "Журнал")), showLog, () => { showLog = !showLog; Repaint(); });
            if (Directory.Exists(runOutput))
                menu.AddItem(new GUIContent(T("Analysis folder", "Папка анализа")), false, () => EditorUtility.RevealInFinder(runOutput));
            if (exports.Count > 0)
                menu.AddItem(new GUIContent(T("Shader folder", "Папка шейдеров")), false, () => EditorUtility.RevealInFinder(exports[0]));
            if (input != null && process == null)
            {
                menu.AddItem(new GUIContent(T("Clear", "Очистить")), false, () => {
                    inputs.Clear();
                    ClearBrowser();
                    result = "";
                    Repaint();
                });
                menu.AddItem(new GUIContent("UnityPy"), input.fallback, () => {
                    input.fallback = !input.fallback;
                    input.selected.Clear();
                    input.outline = null;
                    ClearBrowser();
                    OpenContainer(input);
                });
            }
            menu.ShowAsContext();
        }

        private void ClearBrowser()
        {
            catalog = Array.Empty<AssetObject>();
            outputKey = search = "";
            filter = 0;
            scroll = Vector2.zero;
            selective = false;
        }

        private void OnGUI()
        {
            windowVisible = true;
            if (Event.current.type == EventType.Layout)
            {
                Poll();
                russian = EditorPrefs.GetBool("ShaderReforge.DashboardRussian", true);
            }
            var input = inputs.FirstOrDefault();
            float width = position.width;
            bool wide = width >= 715;
            float listWidth = wide ? width - 260 : width;
            float bottom = (process != null || HasMessage() ? 26 : 0) + (showLog ? 95 : 0);
            float height = position.height - bottom - 27;
            float listHeight = wide ? height : Mathf.Max(115, height * .54f);
            EditorGUI.DrawRect(new Rect(0, 0, width, 27), Surface(65, 201));
            if (GUI.Button(new Rect(width - 30, 3, 26, 21), new GUIContent("⋮", T("Results and options", "Результаты и настройки"))))
                Commands(input);
            using (new EditorGUI.DisabledScope(process != null))
            {
                DrawSource(input, width);
                DrawCatalog(input, listWidth, listHeight);
                Rect side = wide ? new Rect(listWidth, 27, 260, height) :
                    new Rect(0, 27 + listHeight, width, height - listHeight);
                DrawOptions(input, side);
            }
            float y = position.height - bottom;
            if (process != null)
            {
                EditorGUI.ProgressBar(new Rect(4, y, width - 100, 21), fraction, activity);
                if (GUI.Button(new Rect(width - 92, y, 88, 21), T("Cancel", "Отмена"))) Cancel();
            }
            else if (HasMessage())
            {
                GUI.Label(new Rect(5, y, width - 105, 22), new GUIContent(result, result), EditorStyles.miniLabel);
                if (GUI.Button(new Rect(width - 98, y, 94, 21), T("Results", "Результаты"))) RecoveryDashboard.Open();
            }
            if (showLog)
            {
                GUILayout.BeginArea(new Rect(0, position.height - 95, width, 95));
                logScroll = EditorGUILayout.BeginScrollView(logScroll);
                EditorGUILayout.TextArea(log);
                EditorGUILayout.EndScrollView();
                GUILayout.EndArea();
            }
        }

        private bool HasMessage() => !string.IsNullOrEmpty(result);

        private void DrawSource(Input input, float width)
        {
            string file = input == null ? T("Open file…", "Открыть файл…") : Path.GetFileName(input.path);
            int suffix = file.IndexOf("-Asset-", StringComparison.OrdinalIgnoreCase);
            if (suffix > 0) file = file.Substring(0, suffix).Replace("World-", "").Replace('-', ' ') + Path.GetExtension(file);
            float size = Mathf.Clamp(EditorStyles.popup.CalcSize(new GUIContent(file)).x + 14, 140, width - 310);
            if (GUI.Button(new Rect(7, 3, size, 22), new GUIContent(file, input?.path), EditorStyles.popup)) PickFile();
            if (input != null && GUI.Button(new Rect(size + 13, 3, 102, 21), T("Change file", "Другой файл"))) PickFile();
            var right = new GUIStyle(EditorStyles.miniLabel) { alignment = TextAnchor.MiddleRight };
            if (input != null) GUI.Label(new Rect(width - 220, 4, 182, 19), input.format + "    " + input.outline?.unity, right);
            var evt = Event.current;
            if (process == null && (evt.type == EventType.DragUpdated || evt.type == EventType.DragPerform))
            {
                DragAndDrop.visualMode = DragAndDropVisualMode.Copy;
                if (evt.type == EventType.DragPerform)
                {
                    DragAndDrop.AcceptDrag();
                    OpenInputs(DragAndDrop.paths);
                }
                evt.Use();
            }
        }

        private bool Matches(AssetObject item)
        {
            if (filter == 3 ? item.classId != 72 : item.classId != 48) return false;
            if (filter == 1 && Excluded(item) || filter == 2 && !Excluded(item)) return false;
            return search.Length == 0 || item.name.IndexOf(search, StringComparison.OrdinalIgnoreCase) >= 0 ||
                item.id.Contains(search) || (item.exclusion ?? "").IndexOf(search, StringComparison.OrdinalIgnoreCase) >= 0;
        }

        private void DrawCatalog(Input input, float width, float height)
        {
            var field = new Rect(7, 34, width - 201, 22);
            GUI.SetNextControlName("ShaderSearch");
            EditorGUI.BeginChangeCheck();
            search = EditorGUI.TextField(field, search, EditorStyles.toolbarSearchField);
            if (search.Length == 0 && GUI.GetNameOfFocusedControl() != "ShaderSearch")
                GUI.Label(new Rect(23, 35, field.width - 22, 18), T("Search by name or ID", "Поиск по имени или ID"), EditorStyles.miniLabel);
            filter = EditorGUI.Popup(new Rect(width - 188, 35, 122, 21), filter,
                new[] { T("All shaders", "Все шейдеры"), T("Custom", "Пользовательские"), T("Excluded", "Исключённые"), "ComputeShader" });
            if (EditorGUI.EndChangeCheck()) scroll = Vector2.zero;
            if (GUI.Button(new Rect(width - 61, 33, 55, 22), T("Reset", "Сброс")))
            {
                GUI.FocusControl(null);
                search = "";
                filter = 0;
                scroll = Vector2.zero;
            }
            var visible = catalog.Where(Matches).ToArray();
            EditorGUI.DrawRect(new Rect(0, 62, width, 23), Surface(42, 178));
            bool all = visible.Length > 0 && visible.All(item => Checked(input, item));
            using (new EditorGUI.DisabledScope(visible.Length == 0))
            {
                if (GUI.Toggle(new Rect(9, 65, 16, 18), all, GUIContent.none) != all)
                {
                    Manual(input);
                    foreach (var item in visible) Select(input, item, !all);
                }
            }
            GUI.Label(new Rect(30, 63, 180, 21), T("Shader", "Шейдер"));
            GUI.Label(new Rect(width - 192, 63, 105, 21), T("Processing", "Обработка"));
            var right = new GUIStyle(EditorStyles.miniLabel) { alignment = TextAnchor.MiddleRight };
            GUI.Label(new Rect(width - 91, 63, 83, 21), new GUIContent(T("Variants", "Варианты"), T("From the last export", "По последнему экспорту")), right);
            float viewport = Mathf.Max(22, height - 80);
            if (visible.Length == 0 && process == null)
                GUI.Label(new Rect(0, 90, width, 40), input == null ? T("Drop an AssetBundle here", "Перетащите AssetBundle сюда") :
                    T("No matches", "Совпадений нет"), EditorStyles.centeredGreyMiniLabel);
            float content = width - (visible.Length * 23 > viewport ? 16 : 0);
            scroll = GUI.BeginScrollView(new Rect(0, 85, width, viewport), scroll, new Rect(0, 0, content, visible.Length * 23));
            int first = Mathf.Max(0, Mathf.FloorToInt(scroll.y / 23));
            int end = Mathf.Min(visible.Length, first + Mathf.CeilToInt(viewport / 23) + 1);
            for (int i = first; i < end; i++)
            {
                var item = visible[i];
                float y = i * 23;
                bool selected = Checked(input, item);
                EditorGUI.DrawRect(new Rect(0, y, content, 23), i % 2 == 0 ? Surface(56, 205) : Surface(51, 194));
                if (GUI.Toggle(new Rect(9, y + 3, 16, 18), selected, GUIContent.none) != selected)
                {
                    Manual(input);
                    Select(input, item, !selected);
                }
                string label = string.IsNullOrEmpty(item.name) ? item.kind + " #" + item.id : item.name;
                if (GUI.Button(new Rect(30, y + 2, width - 226, 20), new GUIContent(label, label + "  #" + item.id), EditorStyles.label))
                    ReadDetails(input, item.source, item);
                GUI.Label(new Rect(width - 192, y + 2, 110, 20), Excluded(item) && !selected ? T("Excluded", "Исключён") : item.kind, EditorStyles.miniLabel);
                GUI.Label(new Rect(content - 65, y + 2, 59, 20), item.variants < 0 ? "—" : item.variants.ToString("N0"), right);
            }
            GUI.EndScrollView();
            float footer = height + 5;
            EditorGUI.DrawRect(new Rect(0, footer, width, 22), Surface(42, 178));
            GUI.Label(new Rect(8, footer, 240, 21), T("Showing ", "Показано ") + visible.Length + T(" of ", " из ") +
                catalog.Count(item => item.classId == (filter == 3 ? 72 : 48)), EditorStyles.miniLabel);
            GUI.Label(new Rect(width - 185, footer, 175, 21), T("Selected ", "Выбрано ") + catalog.Count(item => Checked(input, item)), right);
        }

        private void DrawOptions(Input input, Rect area)
        {
            EditorGUI.DrawRect(area, Surface(54, 194));
            EditorGUI.DrawRect(new Rect(area.x, area.y, area.x > 0 ? 2 : area.width, area.x > 0 ? area.height : 2), Surface(33, 143));
            GUILayout.BeginArea(new Rect(area.x + 10, area.y + 9, area.width - 18, Mathf.Max(40, area.height - 12)));
            settingsScroll = EditorGUILayout.BeginScrollView(settingsScroll, GUILayout.Height(Mathf.Max(40, area.height - 15)));
            GUILayout.Label(T("Recovery settings", "Параметры запуска"), EditorStyles.boldLabel);
            GUILayout.Space(7);
            EditorGUI.DrawRect(EditorGUILayout.GetControlRect(false, 1), Surface(34, 144));
            GUILayout.Space(8);
            GUILayout.Label(T("Recovery scope", "Область восстановления"), EditorStyles.miniLabel);
            using (new EditorGUI.DisabledScope(input == null))
            {
                bool manual = GUILayout.Toolbar(selective ? 1 : 0, new[] { T("All custom", "Все из списка"), T("Manual", "Вручную") }) == 1;
                if (manual != selective)
                {
                    if (manual) Manual(input);
                    else selective = false;
                }
            }
            GUILayout.Space(10);
            int found = catalog.Count(item => item.classId == 48);
            int count = catalog.Count(item => Checked(input, item));
            CountLine(T("Found", "Найдено"), found);
            CountLine(T("Built-ins and effects", "Встроенные и эффекты"), catalog.Count(Excluded));
            CountLine(T("To recover", "К восстановлению"), count);
            if (filter == 3)
                EditorGUILayout.HelpBox(T("Compute kernels are analyzed automatically in all mode. Select individual kernels manually.",
                    "В общем режиме ComputeShader анализируются автоматически. Для выборочного запуска отметьте нужные объекты."), MessageType.Info);
            GUILayout.Space(8);
            EditorGUI.DrawRect(EditorGUILayout.GetControlRect(false, 1), Surface(34, 144));
            GUILayout.Space(9);
            GUILayout.Label(T("Output", "Папка экспорта"), EditorStyles.miniLabel);
            string destination = exportProject && !legacyExport ? "Assets/RecoveredShaders/" + outputKey : output;
            var pathStyle = new GUIStyle(EditorStyles.wordWrappedMiniLabel) { padding = new RectOffset(8, 8, 6, 6) };
            var box = EditorGUILayout.GetControlRect(false, Mathf.Max(35, pathStyle.CalcHeight(new GUIContent(destination), area.width - 40)));
            EditorGUI.DrawRect(box, Surface(41, 213));
            GUI.Label(box, destination, pathStyle);
            GUILayout.Space(9);
            using (new EditorGUI.DisabledScope(input == null || input.format == "Unrecognized" || (selective && count == 0)))
            {
                var button = EditorGUILayout.GetControlRect(false, 29);
                EditorGUI.DrawRect(button, GUI.enabled ? new Color32(52, 109, 161, 255) : Surface(75, 156));
                var style = new GUIStyle(EditorStyles.whiteBoldLabel) { alignment = TextAnchor.MiddleCenter };
                if (GUI.Button(button, T("Recover", "Восстановить") + (count > 0 ? "  " + count : "") + "   →", style))
                    StartDecompile(!selective);
            }
            GUILayout.Space(6);
            settings = EditorGUILayout.Foldout(settings, T("Advanced settings", "Расширенные настройки"), true);
            if (settings) DrawAdvanced();
            EditorGUILayout.EndScrollView();
            GUILayout.EndArea();
        }

        private static void CountLine(string label, int value)
        {
            using (new EditorGUILayout.HorizontalScope())
            {
                GUILayout.Label(label);
                GUILayout.FlexibleSpace();
                GUILayout.Label(value.ToString("N0"), EditorStyles.boldLabel);
            }
        }

        private void DrawAdvanced()
        {
            output = PathField(T("Output directory", "Папка анализа"), output, true);
            if (GUILayout.Button(T("Choose a new project output", "Новая папка проекта")))
                output = NewOutput(Path.GetDirectoryName(Application.dataPath));
            python = PathField(T("Python 3.10+ (blank = auto)", "Python 3.10+ (пусто — авто)"), python);
            external = PathField(T("External DXBC tool (optional)", "Внешний декомпилятор DXBC"), external);
            exportProject = EditorGUILayout.ToggleLeft(T("Create recovered shaders in Assets", "Создать шейдеры в Assets"), exportProject);
            if (exportProject)
            {
                partial = EditorGUILayout.ToggleLeft(T("Include partial keyword variants", "Включить неполные наборы вариантов"), partial);
                legacyExport = EditorGUILayout.ToggleLeft(T("Use legacy export paths and shader names", "Старые пути и имена шейдеров"), legacyExport);
                if (!legacyExport)
                {
                    modern = EditorGUILayout.ToggleLeft(T("Reconstruct Unity 2022.3.22f1 D3D11 PlayerSubPrograms", "Unity 2022.3.22f1 · D3D11"), modern);
                    if (modern && partial)
                        EditorGUILayout.HelpBox(T("Includes inferred stage pairs and partial keyword sets. Review ValidationPlan.json before use.", "Включены выведенные пары стадий и неполные наборы ключей. Проверьте ValidationPlan.json."), MessageType.Info);
                }
            }
            EditorGUI.BeginChangeCheck();
            excludeKnown = EditorGUILayout.ToggleLeft(new GUIContent(T("Exclude known Unity built-in shaders", "Исключить встроенные шейдеры Unity"), "Exact Unity 2022.3.22f1 names, including editor resources and legacy particle aliases. Choose shaders to recover a custom shader with a matching name."), excludeKnown);
            excludePostprocessing = EditorGUILayout.ToggleLeft(T("Exclude Unity PostProcessing shaders", "Исключить PostProcessing"), excludePostprocessing);
            if (EditorGUI.EndChangeCheck())
            {
                EditorPrefs.SetBool(Pref + "ExcludeKnown", excludeKnown);
                EditorPrefs.SetBool(Pref + "ExcludePostprocessing", excludePostprocessing);
            }
            EditorGUILayout.LabelField(T("Exclusions apply to All custom shaders only.", "Исключения действуют в режиме «Все»."), EditorStyles.miniLabel);
        }

        private void OpenInputs(string[] paths)
        {
            paths = paths.Where(p => !string.IsNullOrEmpty(p)).ToArray();
            if (paths.Length == 0) return;
            if (paths.Length != 1 || !File.Exists(paths[0])) { result = "Choose one file at a time."; return; }
            RunJson<Discovery>("Scanning files…", "discover " + string.Join(" ", paths.Select(Quote)), value =>
            {
                inputs.Clear();
                ClearBrowser();
                var input = value.inputs.FirstOrDefault();
                if (input != null)
                {
                    input.selected = new Dictionary<string, Selection>();
                    input.open = true;
                    inputs.Add(input);
                    result = input.format;
                    if (input.format != "Unrecognized") OpenContainer(input);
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
                if (open.Count == 0)
                {
                    catalog = inputs.SelectMany(i => i.outline.files)
                        .Where(n => n.objects != null)
                        .SelectMany(n => n.objects.objects)
                        .OrderBy(item => Excluded(item))
                        .ToArray();
                    result = "";
                    Repaint();
                    return;
                }
                var (input, node) = open.Dequeue();
                string project = Path.GetDirectoryName(Application.dataPath);
                string command = $"catalog --node {node.index} --project " + Quote(project) + " --source=" + Quote(node.name);
                RunJson<ObjectPage>(T("Reading shaders…", "Чтение шейдеров…"), BrowseArgs(command, input), value =>
                {
                    node.objects = value;
                    outputKey = value.outputKey;
                    foreach (var item in value.objects)
                    {
                        item.source = node;
                        item.name ??= "";
                    }
                    Next();
                });
            }
            Next();
        }

        private void ReadDetails(Input input, Node node, AssetObject item) =>
            RunJson<Details>(T("Reading details…", "Чтение данных…"),
                BrowseArgs($"details --node {node.index} --id {item.id}", input), value =>
                {
                    var lines = new List<string> { node.name, item.kind + " #" + item.id };
                    foreach (var program in value.programs ?? Array.Empty<ProgramInfo>())
                        lines.Add($"Slot {program.slot}   {program.format} × {program.count}");
                    lines.AddRange(value.references ?? Array.Empty<string>());
                    lines.AddRange(value.errors ?? Array.Empty<string>());
                    EditorApplication.delayCall += () => EditorUtility.DisplayDialog(value.name ?? item.name,
                        string.Join("\n", lines), "OK");
                });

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
