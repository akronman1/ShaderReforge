# Codex — локальная приёмка public.8

Основная оставшаяся задача — визуальное сравнение исходной сцены и реконструкции. Нужна воспроизводимая исходная сцена с материалами, зависимостями и зафиксированным состоянием либо эквивалентный штатный стенд владельца мира. Для компиляции достаточно исходного VRCW. Работать в новом каталоге и отдельной копии проекта. Не устанавливать поверх рабочего проекта, не менять исходные материалы и не публиковать результаты. Отчёт и снимки оставить локально.

## Повторная проверка с нуля

Из распакованного Source ZIP в PowerShell задайте `$bundle` как путь к VRCW и `$project` как абсолютный путь к новому закрытому проекту Built-in Unity 2022.3.22f1 с импортированным UnityPackage. Нужны Windows x64, D3D11 и доступ к GPU. Не используйте `-nographics`. Все каталоги результатов ниже должны быть новыми.

```powershell
$unity = 'C:\Program Files\Unity\Hub\Editor\2022.3.22f1\Editor\Unity.exe'
$core = 'Assets/ShaderReforge/Core'
$hash = '87c91441aec29a9a3d1ef4120cb90d32bf0fe373b9e0b11854f9c658228477d7'
if ((Get-FileHash $bundle).Hash -ne $hash) { throw 'Input mismatch' }
python -m unittest discover -s tests
python "$core/shaderreforge.py" $bundle -o analysis --export-project $project --modern --observed-sparse
$export = Join-Path $project 'Assets/RecoveredShaders/87c91441aec2'
python tools/check_stages.py $unity $export audit-clean --jobs 3
if ($LASTEXITCODE) { throw 'Inspect audit-clean/*/compile.log and checks.tsv' }
python tools/verify_stages.py $export analysis audit-clean | Set-Content -Encoding utf8 stages-clean.json
if ($LASTEXITCODE) { throw 'Invalid stage evidence' }
```

Ожидаются 37 шейдеров, 81 проход, 2 460 запросов VS/PS, 144 inferredPair и propertiesOnlyDifference=0 для единственного чистого запуска. Проверить каждое сообщение компилятора. В сводном прогоне разработки было шесть предупреждений PointLightShadowRuntimeBlur. Новые ошибки, несовпадения маркеров и исчезновение проходов требуют отдельного разбора.

## Импорт, сборка, семплер и Instancing

```powershell
function Invoke-ShaderReforgeCheck([string]$Root, [string]$Method) {
    $log = Join-Path $Root "$Method.log"
    & $unity -batchmode -quit -force-d3d11 -force-gfx-direct -buildTarget Win64 -projectPath $Root -executeMethod $Method -logFile $log | Out-Null
    if ($LASTEXITCODE) { throw "Inspect $log" }
}
$editor = Join-Path $project 'Assets/Editor'
New-Item -ItemType Directory -Force $editor | Out-Null
Copy-Item tools/CheckExport.cs,tools/RuntimeCheck.cs,tools/StateProbe.cs $editor
Invoke-ShaderReforgeCheck $project CheckExport.Run
Invoke-ShaderReforgeCheck $project RuntimeCheck.Run
Invoke-ShaderReforgeCheck $project StateProbe.CheckRecovered
python "$core/shaderreforge.py" "$project/PartialBuild/partial" -o partial-analysis
```

Проверить 37 импортов без ошибок, 341 строку properties.tsv по именам, типам и флагам из metadata.json, PARTIAL_BUILT 2, сохранение s1=1622 у Snow при обратном чтении. В журнале дескриптор s1 должен начинаться с `85,3,3,3,0,8`. Проверить 12 identical=True в UsePass, mismatch=0,0,0 у трёх экземпляров и чувствительность к изменению оси и скорости. Проверки StateProbe читают нативное состояние D3D11 и рассчитаны только на данный профиль и прямой графический поток.

## Независимый синтетический контроль

```powershell
python tools/sampler_probe.py generate probe
$probe = (Resolve-Path probe).Path
Invoke-ShaderReforgeCheck $probe ShaderReforgeSamplerProbe.Build
python "$core/shaderreforge.py" "$probe/SamplerProbeBuild/samplerprobe" -o sampler-analysis
python tools/sampler_probe.py inspect sampler-analysis measured.json
Copy-Item tools/Scopes.shader,tools/Properties.shader "$probe/Assets"
Copy-Item tools/ScopeProbe.cs,tools/StateProbe.cs,tools/ScopeRender.cs,tools/PropertyProbe.cs "$probe/Assets/Editor"
Invoke-ShaderReforgeCheck $probe ScopeProbe.Run
Invoke-ShaderReforgeCheck $probe PropertyProbe.Run
python "$core/shaderreforge.py" "$probe/ScopeBuild/scopes" -o scope-analysis
python "$core/project_export.py" scope-analysis $probe --modern --observed-sparse --stage-export scope-out
$source = @(Get-ChildItem scope-out -Recurse -Filter Recovered.shader)
if ($source.Count -ne 1) { throw 'Scope export failed' }
Copy-Item $source[0].FullName "$probe/Assets/RecoveredScopes.shader"
Invoke-ShaderReforgeCheck $probe ScopeRender.Run
python "$core/shaderreforge.py" "$probe/PropertyBuild/properties" -o property-analysis
python "$core/project_export.py" property-analysis $probe --modern --stage-export property-out
```

Требуется 60 измерений без ошибок и одно совпадение 1622 с Trilinear_Clamp_Aniso8. Проверить разные MaxAnisotropy у контрольных 4/8/16. Сверить четыре пользовательских ключа с m_KeywordFlags и масками. Ожидается SCOPE_AB для 16 различных кадров. Проверить флаги из Properties.shader и Integer = 17 в восстановленном файле.

## Визуальный A/B на исходном мире

1. Выбрать одинаковые камеры и зафиксировать разрешение, цветовое пространство, MSAA, качество, освещение, отражения, тени, время, состояние частиц и аудиовход. Сравнить два кадра оригинала для оценки шума. Сохранить линейные кадры до постобработки и итоговые снимки.
2. Во второй копии заменить только шейдеры на копиях материалов. Сверить имена, значения и типы свойств, texture scale/offset, ключи, render queue, instancing и включённые проходы. Для каждого кадра записать фактические ключи, источник и статус пары. Не изобретать данные для отсутствующих веток.
3. Сравнить Snow в доступных состояниях обоих переключателей, с туманом и без него, на наклонной поверхности при разной дистанции. Для Fairy Lights проверить оба FORWARD и ShadowCaster. Проверить 5ka/Simple Rotate при нескольких значениях времени с instancing on/off. Для Void, TV и AudioLink проверить тени от направленного и точечного света. PointLightShadowRuntimeBlur проверить на контрастной границе при нескольких уровнях качества.
4. Для 144 выводимых пар указать отдельные результаты либо причину отсутствия оригинального контроля. Не повышать их статус на основании компиляции. Сохранить число отличающихся пикселей, максимум и среднюю абсолютную ошибку по каналам и карту различий. Разобрать расхождения, превышающие разброс двух исходных кадров, по проходу и ключам.
5. Если доступен только VRCW без воспроизводимой исходной сцены, отметить визуальный этап как непроверенный. В отчёт включить версию Unity, GPU и драйвер, хеши входа и пакета, команды, журналы и таблицу результатов с пропусками. Не переносить материалы, исходники сторонних шейдеров и снимки в дистрибутив.
