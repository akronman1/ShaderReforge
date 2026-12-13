# ShaderReforge 0.7.0-preview-public.8

Редактор Unity и консольный декомпилятор DXBC под [OSL-3.0](LICENSE). [Атрибуция](THIRD_PARTY_NOTICES.md) сохранена. Проверенный профиль современного экспорта — Unity 2022.3.22f1, Windows x64, D3D11, Built-in RP.

## Установка

1. Установите Python 3.10 или новее. Штатный анализ использует стандартную библиотеку. UnityPy и внешние инструменты необязательны.
2. В отдельном проекте импортируйте все элементы UnityPackage через **Assets → Import Package → Custom Package**. Исходная поставка содержит те же файлы в `Assets/ShaderReforge` и соседний `.meta`.
3. Откройте **Tools → ShaderReforge**. В разделе **Python and export options** укажите интерпретатор, если автоматический поиск его не нашёл. Выберите новый каталог анализа.
4. Откройте файл или папку и выберите **Decompile Selected** либо **Decompile All**. Два включённых фильтра имён относятся только к **Decompile All**. Явная выборка учитывает однозначные зависимости.

Для PlayerSubPrograms включите **Create recovered shaders in Assets**, выключите старые пути и включите **Reconstruct Unity 2022.3.22f1 D3D11 PlayerSubPrograms**. По умолчанию новая реконструкция выключена. **Include partial keyword variants** дополнительно разрешает неполные наборы ключей, выводимые пары стадий и зависимости от точных проходов таких шейдеров.

## Команды из корня Source ZIP

Задайте `$bundle` как полный путь к своему входу, `$project` как путь к отдельному существующему проекту Unity. Каталоги вывода должны быть новыми. Эти команды оставят оба варианта экспорта вне проекта.

```powershell
$core = 'Assets/ShaderReforge/Core'
python "$core/shaderreforge.py" --version
python "$core/shaderreforge.py" $bundle -o analysis
python "$core/project_export.py" analysis $project --modern --stage-export strict
python "$core/project_export.py" analysis $project --modern --observed-sparse --stage-export expanded
```

Для прямого экспорта в Unity выполните отдельно

```powershell
python "$core/shaderreforge.py" $bundle -o analysis-new --modern --observed-sparse --export-project $project
```

Результат находится в `Assets/RecoveredShaders/<первые 12 цифр SHA-256>/`. Повторный запуск сохраняет ранее опубликованные шейдеры и добавляет новые в `Batch-*`. Для сравнения версий используйте свежий анализ и отдельный проект или `--stage-export` вне анализа, Assets и Packages. Старый `--experimental-modern` оставлен для промежуточного экспорта. `--legacy-export` несовместим с `--modern`.

## Как читать результат

| Статус в ExportReport.json | Что проверять |
|---|---|
| DESKTOP_CANDIDATE | Сформирован план без расширений. Нужна проверка на целевой сцене. |
| OBSERVED_ONLY_CANDIDATE | Сохранены доступные состояния. Пропуски перечислены в SparseCoverage.json. |
| INFERRED_STAGE_CANDIDATE | В ValidationPlan.json метка inferredPair выделяет сочетания, полученные по общим ключам и интерфейсам стадий. |
| RESEARCH_DEPENDENCY_CANDIDATE | Используется проверенный по плану именованный проход шейдера с выводимыми парами в других проходах. |
| BLOCKED | Смотрите BlockerDiagnostics.json. |

Сохраните служебные файлы рядом с `Recovered.shader` и Editor-часть пакета. Для неизменённых современных частичных результатов фильтр сборки D3D исключает раздельные состояния совместно встречавшихся локальных ключей. Защитный `#error` остаётся для отсутствующих веток. После редактирования шейдера фильтр перестаёт действовать. На отсутствующие сочетания при выполнении полагаться нельзя. `runtimeQualification: NOT_RUN` отражает состояние в момент экспорта. Проверка в Unity выполняется отдельно.

[Отчёт и ограничения](TEST_REPORT_RU.md) · [Локальная квалификация](CODEX_TASK.md) · [Формат](BINARY_FORMAT.md) · [Миграция](MIGRATION.md)
