# Ускорение ShaderReforge на Rust

Экспериментальная ветка perf/rust для Windows x64, Unity 2022.3.22f1 и 64-битного Python 3.10+. Основная логика восстановления остаётся на Python. DLL ускоряет пропуск полей TypeTree при чтении имён и метаданных Shader и распаковку отдельных блоков LZ4. Внешнее сжатие LZMA обрабатывает прежний модуль.

## Сборка и проверка

Нужны Rust stable с целевой платформой x86_64-pc-windows-msvc и инструменты сборки MSVC. Зависимостей из crates.io нет. В PowerShell из корня ветки выполните команды ниже. Укажите свой путь к миру.

```powershell
cargo test --manifest-path native/Cargo.toml --locked --offline
cargo build --manifest-path native/Cargo.toml --release --locked --offline
$env:SHADERREFORGE_NATIVE = (Resolve-Path native/target/release/shaderreforge_native.dll).Path
python -B -m unittest discover -s tests
python -B tools/bench_native.py "D:\Worlds\example.vrcw"
```

Сравнение запускает оба режима на одних данных и прерывается при расхождении. Время открытия контейнера исключено. Если полное чтение объекта превышает лимит памяти декодера, сравнение имён и метаданных сохраняется, а объект пропускается при проверке LZ4.

## Unity

В тестовом проекте подключите локальный пакет этой ветки через Package Manager → Add package from disk → Assets/ShaderReforge/package.json. Запустите Unity.exe из той же сессии PowerShell, чтобы редактор унаследовал переменную окружения. Для возврата к Python откройте редактор без этой переменной.

Задавайте только абсолютный путь к собственной сборке DLL. В архив Unity двоичный файл не входит. Если путь отсутствует или DLL не загружается, используется Python. Данные с обратным порядком байтов для обхода TypeTree, объекты и выходные блоки размером более 64 МиБ также обрабатывает Python. При отказе ускорителя Python повторяет чтение с исходной позиции.
