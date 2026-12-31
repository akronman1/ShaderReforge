using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using UnityEditor;
using UnityEngine;

namespace ShaderReforge.Editor
{
    // Read-only view of the existing report contract. No changes to the exporter.
    internal sealed partial class RecoveryDashboard : EditorWindow
    {
        [Serializable] internal sealed class Location { public string analysis, export, input; }
        [Serializable] private sealed class Locations { public Location[] items; }
        [Serializable] private sealed class Analysis { public string input, input_sha256, status; public Summary summary; }
        [Serializable] private sealed class Summary
        {
            public int compute_shaders, compute_programs, compute_candidates;
            public Formats gpu_formats;
            public int discovered_shaders, excluded_shaders, shaders, materials, program_entries, unique_payloads, errors;
            public Formats unique_formats, entry_formats;
            public Bindings variant_bindings;
            public IrStatus ir_status;
        }
        [Serializable] private sealed class Formats { public int DXIL, SPIRV, SPIRV_SMOLV, GLSL, GLES, METAL;
            public int DXBC, PARAMETERS_DECODED, PARAMETERS_UNDECODED; }
        [Serializable] private sealed class Bindings { public int MATCHED, UNRESOLVED, AMBIGUOUS; }
        [Serializable] private sealed class IrStatus { public int PARSED, ERROR; }
        [Serializable] private sealed class Export { public string input, input_sha256, analysis; public int selected, excluded; public ShaderRow[] shaders; }
        [Serializable] private sealed class ShaderRow
        {
            public string original, folder, status, reason, shader;
            public Dependency[] dependencies;
            [NonSerialized] public int checkedStages, failedStages;
            [NonSerialized] public bool planFailed;
            [NonSerialized] public int observed, declared, stages, inferred, reusedVertex;
            [NonSerialized] public bool missingVertex, missingFragment;
            [NonSerialized] public bool planLoaded;
            [NonSerialized] public string detailError, importDetails, assetPath;
            [NonSerialized] public ImportState import;
            [NonSerialized] public Diagnostic diagnostic;
        }
        [Serializable] private sealed class Dependency { public string kind, original, resolved, source; }
        [Serializable] private sealed class Diagnostics { public string input_sha256; public Diagnostic[] blocked; }
        [Serializable] private sealed class Diagnostic { public string folder, reason, phase, stage, profile; public int subshader, passIndex; public string[] keywords; }
        [Serializable] private sealed class Coverage { public CoveragePass[] passes; }
        [Serializable] private sealed class CoveragePass { public int observedCount, declaredCount; public string missingStage; }
        [Serializable] private sealed class Plan { public int version; public string shader, sourceSha256; public PlanPass[] passes; }
        [Serializable] private sealed class PlanPass { public int subshader, passCount, passIndex; public string name; public Variant[] variants; }
        [Serializable] private sealed class Variant { public string[] keywords; public string reusedVertexWithout, marker, vertexSha256, fragmentSha256, geometrySha256, hullSha256, domainSha256; public bool inferredPair; }
        private const string SessionKey = "ShaderReforge.RecoveryDashboard.Reports";
        private static readonly string[] Statuses = { "DESKTOP_CANDIDATE", "OBSERVED_ONLY_CANDIDATE", "INFERRED_STAGE_CANDIDATE", "RESEARCH_DEPENDENCY_CANDIDATE", "BLOCKED" };
        private static readonly Color[] Colors = { new Color(.22f,.66f,.43f), new Color(.83f,.62f,.19f), new Color(.35f,.57f,.84f), new Color(.58f,.49f,.79f), new Color(.80f,.30f,.30f) };
        private Location[] reports = Array.Empty<Location>();
        private int current, filter, page, view;
        private const int PageSize = 25;
        private Analysis analysis;
        private Export export;
        private ShaderRow[] rows = Array.Empty<ShaderRow>();
        private string error = "", search = "";
        private bool diagnostics, russian, showReasons = true;
        private Vector2 scroll;
        private ShaderRow expanded;
        private GUIStyle big, wrap, smallWrap;
        private Action pendingUi;
        private void Defer(Action action) { pendingUi += action; Repaint(); }
        private string T(string en, string ru) => russian ? ru : en;
        private static string N(int n) => n.ToString("N0");
        private static bool Has(string s) => !string.IsNullOrWhiteSpace(s);

        // JsonUtility can restore unset strings as empty strings. Normalize
        // optional paths before using them, including old SessionState entries.
        private static string ExistingReport(string path)
        {
            if (!Has(path)) return null;
            try
            {
                string full = Path.GetFullPath(path);
                return File.Exists(full) ? full : null;
            }
            catch (Exception ex) when (ex is ArgumentException || ex is NotSupportedException || ex is IOException || ex is System.Security.SecurityException || ex is UnauthorizedAccessException) { return null; }
        }
        private static Location[] NormalizeLocations(IEnumerable<Location> locations)
        {
            return (locations ?? Enumerable.Empty<Location>()).Where(x => x != null)
                .Select(x => new Location { input = x.input, analysis = ExistingReport(x.analysis), export = ExistingReport(x.export) })
                .Where(x => Has(x.analysis) || Has(x.export)).ToArray();
        }
        // Display labels are not filesystem paths. Avoid Path APIs on values
        // restored from JSON, which may be empty, foreign-platform or malformed.
        private static string DisplayName(string value)
        {
            if (!Has(value)) return "";
            string trimmed = value.TrimEnd('/', '\\');
            int i = Math.Max(trimmed.LastIndexOf('/'), trimmed.LastIndexOf('\\'));
            return trimmed.Substring(i + 1);
        }
        private string LocationLabel(Location loc, int index)
        {
            string name = DisplayName(loc?.input);
            if (!Has(name))
            {
                string report = Has(loc?.export) ? loc.export : loc?.analysis;
                if (Has(report))
                {
                    int slash = Math.Max(report.LastIndexOf('/'), report.LastIndexOf('\\'));
                    if (slash >= 0) name = DisplayName(report.Substring(0, slash));
                }
            }
            return (index + 1) + ". " + (Has(name) ? name : T("Report", "Отчёт"));
        }
        private static void SaveLocations(Location[] items)
        {
            SessionState.SetString(SessionKey, JsonUtility.ToJson(new Locations { items = items }));
        }

        [MenuItem("Tools/ShaderReforge Results")]
        internal static void Open() => GetWindow<RecoveryDashboard>("ShaderReforge Results").Show();

        internal static void RememberRun(IEnumerable<Location> locations)
        {
            var items = NormalizeLocations(locations);
            if (items.Length > 0) SaveLocations(items);
        }

        internal static void ShowRun(IEnumerable<Location> locations)
        {
            var items = NormalizeLocations(locations);
            if (items.Length == 0) return;
            SaveLocations(items);
            var window = GetWindow<RecoveryDashboard>("ShaderReforge Results");
            window.reports = items; window.current = 0; window.Load(); window.Show();
        }
        private void OnEnable()
        {
            minSize = new Vector2(320, 300);
            russian = EditorPrefs.GetBool("ShaderReforge.DashboardRussian", true);
            try { reports = NormalizeLocations(JsonUtility.FromJson<Locations>(SessionState.GetString(SessionKey, "{}"))?.items); }
            catch (Exception) { reports = Array.Empty<Location>(); }
            SaveLocations(reports);
            current = 0; Load();
        }
        private static A Read<A>(string path, long limit = 64L * 1024 * 1024) where A : class
        {
            if (!Has(path) || !File.Exists(path)) return null;
            if (new FileInfo(path).Length > limit) throw new IOException("Report exceeds dashboard size limit: " + Path.GetFileName(path));
            var value = JsonUtility.FromJson<A>(File.ReadAllText(path));
            if (value == null) throw new IOException("Invalid report: " + Path.GetFileName(path));
            return value;
        }
        private static string Child(string report, string folder, string file)
        {
            // Export folders are single relative names, never arbitrary paths.
            string full = ExistingReport(report);
            if (!Has(full) || !Has(folder) || folder == "." || folder == ".." || folder.IndexOfAny(new[] {'/', '\\', ':'}) >= 0 || folder.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0) return null;
            return Path.Combine(Path.GetDirectoryName(full), folder, file);
        }
        private void AddError(string text) { error += (error.Length == 0 ? "" : "\n") + text; }
        private void Load()
        {
            StopChecks();
            failuresOnly = false;
            profileWarning = false;
            analysis = null; export = null; rows = Array.Empty<ShaderRow>(); error = ""; expanded = null; page = 0; filter = 0; search = ""; view = 0; scroll = Vector2.zero;
            if (reports.Length == 0) return;
            current = Mathf.Clamp(current, 0, reports.Length - 1);
            var loc = reports[current];
            try
            {
                export = Read<Export>(loc.export);
                if (export != null && (export.shaders == null || export.selected != export.shaders.Length || !Has(export.input_sha256)))
                    throw new IOException("Invalid ExportReport.json: missing shader records or input hash.");
            }
            catch (Exception ex) { export = null; AddError(ex.Message); }
            try
            {
                analysis = Read<Analysis>(loc.analysis);
                if (analysis == null && export != null && Has(export.analysis))
                    {
                    string candidate = ExistingReport(Path.Combine(export.analysis, "report.json"));
                    analysis = Read<Analysis>(candidate);
                    if (analysis != null && analysis.input_sha256 == export.input_sha256) loc.analysis = candidate;
                }
                if (analysis != null && (analysis.summary == null || !Has(analysis.input_sha256))) throw new IOException("Invalid analysis report.");
                if (analysis != null && export != null && analysis.input_sha256 != export.input_sha256) throw new IOException("Analysis and export refer to different input hashes.");
            }
            catch (Exception ex) { analysis = null; AddError(ex.Message); }
            if (export == null) return;
            rows = export.shaders.Where(x => x != null).ToArray();
            Dictionary<string, Diagnostic> diagnostics = new Dictionary<string, Diagnostic>();
            try
            {
                var d = Read<Diagnostics>(Path.Combine(Path.GetDirectoryName(loc.export), "BlockerDiagnostics.json"));
                if (d != null && d.input_sha256 == export.input_sha256)
                    foreach (var item in d.blocked ?? Array.Empty<Diagnostic>()) if (item != null && Has(item.folder)) diagnostics[item.folder] = item;
            }
            catch (Exception ex) { AddError(ex.Message); }
            foreach (var row in rows)
            {
                if (Has(row.folder) && diagnostics.TryGetValue(row.folder, out var diagnostic)) row.diagnostic = diagnostic;
                try
                {
                    var coverage = Read<Coverage>(Child(loc.export, row.folder, "SparseCoverage.json"));
                    foreach (var p in coverage?.passes ?? Array.Empty<CoveragePass>()) {
                        row.observed += p.observedCount;
                        row.declared += p.declaredCount;
                        row.missingVertex |= p.missingStage == "progVertex";
                        row.missingFragment |= p.missingStage == "progFragment";
                    }
                    var plan = Read<Plan>(Child(loc.export, row.folder, "ValidationPlan.json"));
                    row.planLoaded = plan != null && plan.passes != null;
                    foreach (var p in plan?.passes ?? Array.Empty<PlanPass>())
                        foreach (var v in p.variants ?? Array.Empty<Variant>())
                        {
                            row.stages += new[] { v.vertexSha256, v.fragmentSha256, v.geometrySha256, v.hullSha256, v.domainSha256 }.Count(Has);
                            if (v.inferredPair) row.inferred++;
                            if (v.reusedVertexWithout == "VERTEXLIGHT_ON") row.reusedVertex++;
                        }
                }
                catch (Exception ex) { row.detailError = ex.Message; }
            }
            StartChecks();
        }
        private void OpenReport()
        {
            string path = EditorUtility.OpenFilePanel(T("Open report.json or ExportReport.json", "Открыть report.json или ExportReport.json"), "", "json");
            if (!Has(path)) return;
            var loc = new Location();
            if (Path.GetFileName(path).Equals("ExportReport.json", StringComparison.OrdinalIgnoreCase)) loc.export = path;
            else if (Path.GetFileName(path).Equals("report.json", StringComparison.OrdinalIgnoreCase)) loc.analysis = path;
            else { EditorUtility.DisplayDialog("ShaderReforge", T("Select report.json or ExportReport.json.", "Выберите report.json или ExportReport.json."), "OK"); return; }
            Defer(() => {
                var items = NormalizeLocations(new[] { loc });
                if (items.Length == 0) { AddError(T("Report no longer exists.", "Файл отчёта больше недоступен.")); return; }
                reports = NormalizeLocations(reports.Concat(items)); current = reports.Length - 1;
                SaveLocations(reports); Load();
            });
        }
        private string Label(string status)
        {
            switch (status)
            {
                case "DESKTOP_CANDIDATE": return T("Desktop candidate", "Desktop-кандидат");
                case "OBSERVED_ONLY_CANDIDATE": return T("Partial variants", "Частичные варианты");
                case "INFERRED_STAGE_CANDIDATE": return T("Inferred stage pairs", "Выведенные пары стадий");
                case "RESEARCH_DEPENDENCY_CANDIDATE": return T("Research dependencies", "Исслед. зависимости");
                case "BLOCKED": return T("Blocked", "Заблокировано");
                default: return Has(status) ? status : T("Unknown", "Неизвестно");
            }
        }
        private Color ColorFor(string status) { int i = Array.IndexOf(Statuses, status); return i < 0 ? Color.gray : Colors[i]; }
        private string Reason(string r)
        {
            if (!Has(r)) return T("No blocker reported.", "Причина не указана.");
            if (!russian) return r;
            if (r.StartsWith("unsupported Unity global ")) return "Не поддерживается встроенная переменная Unity: " + r.Substring("unsupported Unity global ".Length);
            if (r.StartsWith("Fallback target blocked: ")) return "Заблокирован зависимый Fallback: " + r.Substring("Fallback target blocked: ".Length);
            if (r.StartsWith("unresolved Fallback shader ")) return "Не найден Fallback: " + r.Substring("unresolved Fallback shader ".Length);
            if (r.StartsWith("sparse keyword domain:")) return "Восстановлены только наблюдаемые комбинации ключей; отсутствующие ветки защищены от компиляции.";
            switch (r) {
                case "unsupported property": return "Неподдерживаемое свойство ShaderLab";
                case "structured constant buffer": return "Неподдерживаемая структура константного буфера";
                case "shader dependencies": return "Неподдерживаемые зависимости шейдера";
                case "no executable passes": return "Нет исполняемых проходов";
                default: return r;
            }
        }
        private float measuredWidth;
        private float ContentWidth => measuredWidth > 0 ? measuredWidth : position.width;

        private void MetricRow(params string[] cells)
        {
            const float gap = 4f;
            float width = Mathf.Floor((ContentWidth - gap * 2) / 3);
            float padding = width < 130 ? 5 : 10;
            float inner = width - padding * 2;
            float captionHeight = 16;
            var style = new GUIStyle(big) { alignment = TextAnchor.MiddleLeft };
            for (int i = 0; i < cells.Length; i += 2)
            {
                captionHeight = Mathf.Max(captionHeight, smallWrap.CalcHeight(new GUIContent(cells[i]), inner));
                var number = new GUIContent(cells[i + 1]);
                while (style.fontSize > 11 && style.CalcSize(number).x > inner)
                    style.fontSize--;
            }

            // Reserve one fixed-height row. Only wrapped labels can increase its height.
            float height = Mathf.Ceil(captionHeight) + 38;
            var row = EditorGUILayout.GetControlRect(false, height, GUILayout.ExpandWidth(true),
                GUILayout.Height(height), GUILayout.ExpandHeight(false));
            for (int i = 0; i < 3; i++)
            {
                float span = (row.width + gap) / 3f;
                float x = row.x + Mathf.Round(i * span);
                width = row.x + Mathf.Round((i + 1) * span) - gap - x;
                inner = Mathf.Max(1, width - padding * 2);
                GUI.Box(new Rect(x, row.y, width, height), GUIContent.none, EditorStyles.helpBox);
                GUI.Label(new Rect(x + padding, row.y + 5, inner, captionHeight), cells[i * 2], smallWrap);
                GUI.Label(new Rect(x + padding, row.y + height - 31, inner, 27), cells[i * 2 + 1], style);
            }
        }

        private void Bar(int[] counts, Color[] colors)
        {
            var rect = GUILayoutUtility.GetRect(0, 12, GUILayout.ExpandWidth(true));
            if (Event.current.type != EventType.Repaint) return;
            EditorGUI.DrawRect(rect, new Color(.5f,.5f,.5f,.20f));
            int total = counts.Sum(); if (total <= 0) return;
            float x = rect.x;
            for (int i = 0; i < counts.Length; i++) { float w = rect.width * counts[i] / total; if (w > 0) EditorGUI.DrawRect(new Rect(x, rect.y, w, rect.height), colors[i]); x += w; }
        }
        private void OnGUI()
        {
            if (Event.current.type == EventType.Layout && pendingUi != null)
            { var action = pendingUi; pendingUi = null; action(); }
            big = big ?? new GUIStyle(EditorStyles.boldLabel) { fontSize = 22 };
            wrap = wrap ?? new GUIStyle(EditorStyles.wordWrappedLabel) { richText = false };
            smallWrap = smallWrap ?? new GUIStyle(EditorStyles.miniLabel) { wordWrap = true, richText = false };
            using (new EditorGUILayout.HorizontalScope(EditorStyles.toolbar))
            {
                if (GUILayout.Button(T("Open report…", "Открыть отчёт…"), EditorStyles.toolbarButton)) OpenReport();
                using (new EditorGUI.DisabledScope(reports.Length == 0))
                    if (GUILayout.Button(T("Reload", "Обновить"), EditorStyles.toolbarButton)) Defer(Load);
                GUILayout.FlexibleSpace();
                if (GUILayout.Button(russian ? "EN" : "RU", EditorStyles.toolbarButton, GUILayout.Width(38))) { Defer(() => { russian = !russian; EditorPrefs.SetBool("ShaderReforge.DashboardRussian", russian); }); }
            }
            if (reports.Length == 0) { EditorGUILayout.HelpBox(T("Run a decompilation or open an existing report.", "Запустите декомпиляцию или откройте существующий отчёт."), MessageType.Info); return; }
            int index = reports.Length > 1 ? EditorGUILayout.Popup(current, reports.Select(LocationLabel).ToArray()) : current;
            if (index != current) Defer(() => { current = index; Load(); });
            var loc = reports[current];
            using (new EditorGUILayout.HorizontalScope())
            {
                using (new EditorGUI.DisabledScope(!File.Exists(loc.export))) if (GUILayout.Button("ExportReport.json")) EditorUtility.RevealInFinder(loc.export);
                using (new EditorGUI.DisabledScope(!File.Exists(loc.analysis))) if (GUILayout.Button("report.json")) EditorUtility.RevealInFinder(loc.analysis);
            }
            if (export != null)
            {
                int nextView = GUILayout.Toolbar(view, new[] { T("Overview", "Сводка"), T("Shaders", "Шейдеры") + " (" + rows.Length + ")" });
                if (nextView != view) Defer(() => { view = nextView; scroll = Vector2.zero; });
            }
            scroll.x = 0;
            scroll = GUILayout.BeginScrollView(scroll, false, false, GUIStyle.none, GUI.skin.verticalScrollbar);
            GUILayout.BeginVertical(GUILayout.ExpandWidth(true));
            string filename = DisplayName(Has(export?.input) ? export.input : Has(analysis?.input) ? analysis.input : loc.input);
            var title = new GUIContent(filename, filename);
            var titleRect = EditorGUILayout.GetControlRect(false, 20, GUILayout.ExpandWidth(true));
            if (Event.current.type == EventType.Repaint && Mathf.Abs(measuredWidth - titleRect.width) > .5f)
            {
                measuredWidth = titleRect.width;
                Repaint();
            }
            if (Event.current.type == EventType.Repaint && EditorStyles.label.CalcSize(title).x > titleRect.width)
            {
                int keep = filename.Length;
                while (keep > 10 && EditorStyles.label.CalcSize(title).x > titleRect.width)
                {
                    keep -= 2;
                    title.text = filename.Substring(0, keep - 8) + "…" + filename.Substring(filename.Length - 8);
                }
            }
            GUI.Label(titleRect, title);
            if (Has(error)) EditorGUILayout.HelpBox(error, MessageType.Warning);
            var s = analysis?.summary;
            if (view == 0 && s != null && (s.compute_shaders > 0 || s.gpu_formats != null))
            {
                var g = s.gpu_formats ?? new Formats();
                if (s.compute_shaders > 0)
                    MetricRow("ComputeShader", N(s.compute_shaders), T("Programs", "Программы"), N(s.compute_programs), T("Candidates", "Кандидаты"), N(s.compute_candidates));
                int extra = g.SPIRV + g.SPIRV_SMOLV + g.GLSL + g.GLES + g.METAL + g.DXIL;
                if (extra > 0)
                    EditorGUILayout.LabelField($"SPIR-V {g.SPIRV} · SMOL-V {g.SPIRV_SMOLV} · GLSL {g.GLSL} · GLES {g.GLES} · Metal {g.METAL} · DXIL {g.DXIL}", smallWrap);
                if ((s.compute_shaders > 0 || extra > 0) && File.Exists(loc.analysis) &&
                    GUILayout.Button(T("Open analysis folder", "Открыть папку анализа")))
                    EditorUtility.RevealInFinder(loc.analysis);
            }
            if (export != null) DrawChecks();
            if (view == 0 && export != null) DrawExport();
            if (view == 0 && s != null)
                diagnostics = EditorGUILayout.Foldout(diagnostics, T("Extraction details", "Подробности анализа"), true);
            if (view == 0 && s != null && diagnostics)
            {
                EditorGUILayout.LabelField(T("Extraction", "Извлечение и анализ"), EditorStyles.boldLabel);
                MetricRow(T("Found shaders", "Найдено шейдеров"), N(s.discovered_shaders), T("Selected", "Обработано"), N(s.shaders), T("Excluded", "Исключено"), N(s.excluded_shaders));
                MetricRow("DXBC", N(s.unique_formats?.DXBC ?? 0), T("Materials", "Материалы"), N(s.materials), T("Extraction errors", "Ошибки извлечения"), N(s.errors));
                MetricRow(T("Parsed IR", "Разобрано IR"), N(s.ir_status?.PARSED ?? 0), T("Matched bindings", "Привязки MATCHED"), N(s.variant_bindings?.MATCHED ?? 0), T("Decoded parameters", "Блоки параметров"), N(s.entry_formats?.PARAMETERS_DECODED ?? 0));
                if (s.variant_bindings != null && (s.variant_bindings.UNRESOLVED > 0 || s.variant_bindings.AMBIGUOUS > 0)) EditorGUILayout.HelpBox(T("Unresolved / ambiguous bindings: ", "Неразрешённые / неоднозначные привязки: ") + s.variant_bindings.UNRESOLVED + " / " + s.variant_bindings.AMBIGUOUS, MessageType.Warning);
            }
            else if (view == 0 && s == null) EditorGUILayout.HelpBox(T("Analysis report unavailable. Extraction metrics are not shown.", "Отчёт анализа недоступен. Метрики извлечения не показаны."), MessageType.Info);
            if (export != null) { if (view != 0) DrawList(); }
            else EditorGUILayout.HelpBox(T("No project export report loaded. Extraction is not proof of ShaderLab recovery.", "Отчёт экспорта не загружен. Извлечение не означает восстановление ShaderLab."), MessageType.Info);
            GUILayout.EndVertical();
            GUILayout.EndScrollView();
        }
        private void DrawExport()
        {
            EditorGUILayout.Space(8);
            EditorGUILayout.LabelField(T("ShaderLab recovery", "Восстановление ShaderLab"), EditorStyles.boldLabel);
            int[] counts = Statuses.Select(k => rows.Count(r => r.status == k)).Concat(new[] { rows.Count(r => !Statuses.Contains(r.status)) }).ToArray();
            int recovered = counts.Take(4).Sum();
            MetricRow(T("Exported candidates", "Экспортировано кандидатов"), N(recovered) + " / " + N(export.selected), T("Export rate", "Доля экспорта"), export.selected == 0 ? "—" : ((double)recovered / export.selected).ToString("P1"), T("Blocked", "Заблокировано"), N(counts[4]));
            EditorGUILayout.LabelField(T("Selected / excluded: ", "Обработано / исключено: ") + N(export.selected) + " / " + N(export.excluded), EditorStyles.miniLabel);
            GUILayout.Space(4);
            using (new EditorGUILayout.HorizontalScope())
            {
                GUILayout.Space(9);
                Bar(counts, Colors.Concat(new[] { Color.gray }).ToArray());
                GUILayout.Space(9);
            }
            GUILayout.Space(4);
            for (int i = 0; i < counts.Length; i++)
            {
                if (counts[i] == 0) continue;
                using (new EditorGUILayout.HorizontalScope())
                {
                    GUILayout.Space(6);
                    var rect = GUILayoutUtility.GetRect(14, 18, GUILayout.Width(14));
                    if (Event.current.type == EventType.Repaint)
                    {
                        Handles.BeginGUI();
                        using (new Handles.DrawingScope(i < Colors.Length ? Colors[i] : Color.gray))
                            Handles.DrawSolidDisc(rect.center, Vector3.forward, 4f);
                        Handles.EndGUI();
                    }
                    EditorGUILayout.LabelField(i < Statuses.Length ? Label(Statuses[i]) : T("Unknown", "Неизвестно"));
                    if (GUILayout.Button(N(counts[i]), GUILayout.Width(62))) { int next = i < Statuses.Length ? i + 1 : 0; Defer(() => { filter = next; search = ""; page = 0; expanded = null; view = 1; scroll = Vector2.zero; }); }
                }
            }
            int missingPlans = rows.Count(x => x.status != "BLOCKED" && !x.planLoaded);
            if (missingPlans > 0) EditorGUILayout.HelpBox(T("Plans unavailable for ", "Недоступны планы для шейдеров: ") + missingPlans + T(" shaders; stage total may be incomplete.", "; число стадий может быть неполным."), MessageType.Warning);
            EditorGUILayout.HelpBox(T("Click a count to inspect shaders. Partial exports can fail on missing keyword combinations. Check compilation in Unity.", "Нажмите на число для просмотра списка. Частичные шейдеры могут не компилироваться при недостающих комбинациях ключевых слов. Проверьте результат в Unity."), MessageType.Info);
            var groups = rows.Where(r => r.status == "BLOCKED").GroupBy(r => r.reason ?? "").OrderByDescending(g => g.Count()).ThenBy(g => g.Key).ToArray();
            if (groups.Length > 0)
            {
                bool nextReasons = EditorGUILayout.Foldout(showReasons, T("Blockers by reason", "Причины блокировок") + " (" + counts[4] + ")", true);
                if (nextReasons != showReasons) Defer(() => showReasons = nextReasons);
                if (showReasons)
                    foreach (var g in groups)
                    {
                        using (new EditorGUILayout.HorizontalScope())
                        { EditorGUILayout.LabelField(Reason(g.Key), wrap, GUILayout.MinWidth(40), GUILayout.ExpandWidth(true)); if (GUILayout.Button(N(g.Count()), GUILayout.Width(42))) Defer(() => { filter = 5; search = g.Key; page = 0; expanded = null; view = 1; scroll = Vector2.zero; }); }
                        Bar(new[] { g.Count(), counts[4] - g.Count() }, new[] { Colors[4], new Color(.5f,.5f,.5f,.20f) });
                    }
            }
            }
        private void DrawList()
        {
            EditorGUILayout.Space(8); EditorGUILayout.LabelField(T("Shader list", "Список шейдеров"), EditorStyles.boldLabel);
            EditorGUILayout.LabelField(T("Search by name or blocker", "Поиск по названию или причине"), EditorStyles.miniLabel);
            using (new EditorGUILayout.HorizontalScope())
            {
                EditorGUI.BeginChangeCheck();
                string nextSearch = EditorGUILayout.TextField(search, GUILayout.MinWidth(36), GUILayout.ExpandWidth(true));
                int nextFilter = EditorGUILayout.Popup(filter, new[] { T("All statuses", "Все статусы") }.Concat(Statuses.Select(Label)).ToArray(), GUILayout.Width(Mathf.Min(185, ContentWidth * .4f)));
                if (EditorGUI.EndChangeCheck()) Defer(() => { search = nextSearch; filter = nextFilter; page = 0; expanded = null; });
                if (GUILayout.Button(T("Reset", "Сброс"), GUILayout.Width(62))) Defer(() => { search = ""; failuresOnly = false; filter = 0; page = 0; expanded = null; });
            }
            var visible = rows.Where(r => (!failuresOnly || Failed(r)) && (filter == 0 || r.status == Statuses[filter-1]) && (Contains(r.original, search) || Contains(r.reason, search) || Contains(r.importDetails, search) || Contains(Reason(r.reason), search))).OrderBy(r => r.original, StringComparer.OrdinalIgnoreCase).ToArray();
            int pages = Math.Max(1, (visible.Length + PageSize - 1) / PageSize); page = Mathf.Clamp(page, 0, pages - 1);
            using (new EditorGUILayout.HorizontalScope())
            {
                EditorGUILayout.LabelField(N(visible.Length) + T(" shaders", " шейдеров"), GUILayout.MinWidth(60), GUILayout.ExpandWidth(true));
                using (new EditorGUI.DisabledScope(page == 0)) if (GUILayout.Button("‹", GUILayout.Width(30))) Defer(() => { page--; expanded = null; });
                GUILayout.Label((page+1) + " / " + pages, GUILayout.Width(64));
                using (new EditorGUI.DisabledScope(page + 1 >= pages)) if (GUILayout.Button("›", GUILayout.Width(30))) Defer(() => { page++; expanded = null; });
            }
            foreach (var r in visible.Skip(page * PageSize).Take(PageSize)) DrawRow(r);
        }
        private static bool Contains(string value, string filter) => !Has(filter) || (value ?? "").IndexOf(filter, StringComparison.OrdinalIgnoreCase) >= 0;
        private void DrawRow(ShaderRow r)
        {
            using (new EditorGUILayout.VerticalScope(EditorStyles.helpBox))
            {
                using (new EditorGUILayout.HorizontalScope())
                {
                    var rect = GUILayoutUtility.GetRect(8, 8, GUILayout.Width(8)); if (Event.current.type == EventType.Repaint) EditorGUI.DrawRect(rect, ColorFor(r.status));
                    EditorGUILayout.LabelField(r.original ?? "?", wrap, GUILayout.MinWidth(40), GUILayout.ExpandWidth(true));
                    if (GUILayout.Button(Label(r.status), GUILayout.Width(Mathf.Min(185, ContentWidth * .4f)))) Defer(() => expanded = expanded == r ? null : r);
                }
                DrawImportRow(r);
                if (Has(r.reason)) EditorGUILayout.LabelField(Reason(r.reason), smallWrap);
                if (r.missingVertex || r.missingFragment)
                {
                    string stages = r.missingVertex && r.missingFragment ? "VS / PS" : r.missingVertex ? "VS" : "PS";
                    EditorGUILayout.LabelField(T("Skipped combinations missing a stage: ", "Пропущены комбинации без стадии ") + stages + " · SparseCoverage.json", smallWrap);
                }
                if (r.declared > 0)
                {
                    EditorGUILayout.LabelField(T("Affected pass coverage: ", "Покрытие затронутых проходов: ") + r.observed + "/" + r.declared + " (" + ((double)r.observed/r.declared).ToString("P1") + ")", smallWrap);
                    Bar(new[] { r.observed, Math.Max(0, r.declared-r.observed) }, new[] { Colors[1], new Color(.5f,.5f,.5f,.25f) });
                }
                if (expanded != r) return;
                EditorGUILayout.LabelField(r.status ?? "UNKNOWN", EditorStyles.miniLabel);
                if (Has(r.reason)) EditorGUILayout.SelectableLabel(r.reason, wrap, GUILayout.Height(Math.Max(36, wrap.CalcHeight(new GUIContent(r.reason), Math.Max(250, position.width-70)))));
                if (r.diagnostic != null) EditorGUILayout.LabelField($"{r.diagnostic.phase} | {r.diagnostic.stage} {r.diagnostic.profile} | SubShader {r.diagnostic.subshader}, Pass {r.diagnostic.passIndex}\n{string.Join(", ", r.diagnostic.keywords ?? Array.Empty<string>())}", wrap);
                foreach (var d in r.dependencies ?? Array.Empty<Dependency>()) EditorGUILayout.LabelField(d.kind + ": " + d.original + " → " + (d.resolved ?? "?"), wrap);
                if (r.planLoaded) EditorGUILayout.LabelField(T("Planned stages: ", "Стадий к проверке: ") + r.stages + T(" | Inferred pairs: ", " | Выведенные пары: ") + r.inferred, smallWrap);
                if (r.reusedVertex > 0) EditorGUILayout.LabelField(T("Reused vertex programs without VERTEXLIGHT_ON", "Пары с вершинной программой без VERTEXLIGHT_ON") + " — " + r.reusedVertex, smallWrap);
                if (Has(r.detailError)) EditorGUILayout.HelpBox(r.detailError, MessageType.Warning);
                string recovery = Child(reports[current].export, r.folder, "Recovery.json");
                using (new EditorGUI.DisabledScope(!File.Exists(recovery))) if (GUILayout.Button(T("Open shader files", "Открыть файлы шейдера"))) EditorUtility.RevealInFinder(recovery);
            }
        }
    }
}
