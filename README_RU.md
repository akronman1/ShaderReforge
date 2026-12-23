# ShaderReforge 0.7.0-preview-public.9

Редактор Unity и консольный декомпилятор DXBC под [OSL-3.0](LICENSE). [Атрибуция](THIRD_PARTY_NOTICES.md) сохранена. Проверенный профиль современного экспорта — Unity 2022.3.22f1, Windows x64, D3D11, Built-in RP.

**Новые исходные версии Unity:** CLI source probe поддерживает попытку восстановления по проверяемой структуре для patch-релизов 2022.3, включая 2022.3.67f2. Владелец проекта подтвердил успешное восстановление шейдеров из ресурсов более новой версии Unity при локальной проверке. Это не подтверждает полноту всех бинарных вариантов, stripped-схем или ComputeShader. См. [техническую справку](docs/REFERENCE.md#newer-source-versions).

## Установка через Package Manager

1. Установите Git (доступный в PATH) и Python 3.10+.
2. Если ранее импортировали UnityPackage, удалите только старую папку `Assets/ShaderReforge` после резервного копирования локальных правок. Восстановленные Assets не трогайте.
3. Откройте **Window → Package Manager → + → Add package from git URL…** и вставьте:

```text
https://github.com/akronman1/ShaderReforge.git?path=/Assets/ShaderReforge
```

После импорта откройте **Tools → ShaderReforge**. Пока репозиторий приватный, Git требует авторизацию. Python-ядро запускается из фактической папки пакета, результаты пишутся вне кэша UPM. Не устанавливайте одновременно Git-пакет и UnityPackage.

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

## Панель результатов

После анализа или экспорта автоматически открывается ShaderReforge Results. Повторно открыть её можно через **Tools → ShaderReforge Results** или кнопку Recovery results в основном окне. Поддерживаются отчёты report.json и ExportReport.json, переключение RU/EN, показатели извлечения, фильтры по всем пяти статусам, поиск, причины блокировок и переход к файлам. Hotfix 1 исправляет повторное открытие: пустые, недействительные и удалённые пути отбрасываются. Отсутствующие планы не считаются успешной GPU-проверкой.

## Как читать результат

| Статус в ExportReport.json | Что проверять |
|---|---|
| DESKTOP_CANDIDATE | Сформирован план без расширений. Нужна проверка на целевой сцене. |
| OBSERVED_ONLY_CANDIDATE | Сохранены доступные состояния. Пропуски перечислены в SparseCoverage.json. |
| INFERRED_STAGE_CANDIDATE | В ValidationPlan.json метка inferredPair выделяет сочетания, полученные по общим ключам и интерфейсам стадий. |
| RESEARCH_DEPENDENCY_CANDIDATE | Используется проверенный по плану именованный проход шейдера с выводимыми парами в других проходах. |
| BLOCKED | Смотрите BlockerDiagnostics.json. |

Сохраните служебные файлы рядом с `Recovered.shader` и Editor-часть пакета. Для неизменённых современных частичных результатов фильтр сборки D3D исключает раздельные состояния совместно встречавшихся локальных ключей. Защитный `#error` остаётся для отсутствующих веток. После редактирования шейдера фильтр перестаёт действовать. На отсутствующие сочетания при выполнении полагаться нельзя. `runtimeQualification: NOT_RUN` отражает состояние в момент экспорта. Проверка в Unity выполняется отдельно.

[Техническая справка](docs/REFERENCE.md) · [История изменений](CHANGELOG.md) · [English](README.md)
