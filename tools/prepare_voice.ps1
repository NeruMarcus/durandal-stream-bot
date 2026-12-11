# Подготовка референсных реплик для клонирования голоса.
#
# Берёт WAV из MIDA (48 кГц, стерео) и делает пригодный для TTS референс:
# моно, 24 кГц, 16 бит, тишина по краям срезана, громкость выровнена.
#
# Запуск:
#   powershell -ExecutionPolicy Bypass -File tools\prepare_voice.ps1 `
#     -In "C:\...\MIDA Unpack\Sound\sr_audio_01d7_ru" -Out voice_samples
#
# Исходники не трогаются. Дальше вручную отбери 3-8 клипов 6-15 с: сухая речь,
# без музыки, выкриков и наложенных эффектов.

param(
    [Parameter(Mandatory = $true)][string]$In,
    [Parameter(Mandatory = $true)][string]$Out
)

$ErrorActionPreference = "Stop"

# ffmpeg из venv (imageio-ffmpeg), иначе — из PATH.
$py = Join-Path $PSScriptRoot "..\venv\Scripts\python.exe"
$ff = $null
if (Test-Path $py) {
    $ff = & $py -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())" 2>$null
}
if (-not $ff -or -not (Test-Path $ff)) { $ff = "ffmpeg" }

if (-not (Test-Path $In)) { throw "Нет папки с исходниками: $In" }
New-Item -ItemType Directory -Force -Path $Out | Out-Null

$filter = @(
    "highpass=f=60",                       # убрать гул/инфраниз
    "silenceremove=start_periods=1:start_duration=0:start_silence=0.1:start_threshold=-45dB:detection=peak",
    "areverse",
    "silenceremove=start_periods=1:start_duration=0:start_silence=0.1:start_threshold=-45dB:detection=peak",
    "areverse",
    "loudnorm=I=-18:TP=-3:LRA=11"          # ровная громкость, без клиппинга
) -join ","

$ok = 0
$failed = @()
Get-ChildItem $In -File -Filter *.wav | ForEach-Object {
    $dst = Join-Path $Out $_.Name
    & $ff -y -hide_banner -loglevel error -i $_.FullName `
        -af $filter -ac 1 -ar 24000 -c:a pcm_s16le -map_metadata -1 $dst
    if ($LASTEXITCODE -eq 0 -and (Test-Path $dst)) {
        $ok++
    } else {
        $failed += $_.Name
    }
}

Write-Host "Готово: $ok файлов -> $Out"
if ($failed.Count -gt 0) {
    Write-Warning "Не обработаны: $($failed -join ', ')"
    exit 1
}
