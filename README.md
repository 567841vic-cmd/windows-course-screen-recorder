# Windows Course Screen Recorder

這是一個 Windows 螢幕錄影工具，用來錄製螢幕中播放的網路課程串流影片。工具以 Python Tkinter 提供 UI，實際錄影與轉檔由 FFmpeg 負責。

請只錄製你有權保存或備份的內容。

## 功能

- 螢幕錄影輸出 `.mp4`
- 可另外匯出 `.mp3`
- 可用 `faster-whisper` 或 `openai-whisper` 產生 `.srt` 字幕
- 可選 480p、720p、1080p
- 錄製中即時預估匯出檔案大小
- 錄製期間阻止 Windows 黑屏、休眠，並建立關機阻擋提示
- 可設定開始時間與結束時間；不設定則手動開始/停止
- 預設檔名格式：`YYYY-MM-DD-SS-SSS`

## 檔案說明

| 檔案 | 用途 |
| --- | --- |
| `windows_course_recorder.py` | 主程式 |
| `run_course_recorder.bat` | 建議啟動方式 |
| `scripts/install_windows.ps1` | 在新 Windows 電腦安裝 FFmpeg 與 Whisper 套件 |
| `scripts/check_environment.ps1` | 檢查 FFmpeg、Python、Whisper 是否可用 |
| `requirements.txt` | Whisper 相關 Python 套件 |

## 快速部署

在另一台 Windows 電腦用 Codex 或 Git clone 取得此 repo 後，在 PowerShell 執行：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_windows.ps1
```

安裝完成後，執行：

```powershell
.\run_course_recorder.bat
```

## Codex 重新部署建議

在另一台電腦開啟 Codex 後，可以要求 Codex：

```text
請 clone 這個 repo，執行 scripts/install_windows.ps1，然後用 run_course_recorder.bat 啟動工具。
```

如果新電腦尚未有 Codex bundled Python，請先開啟一次 Codex；或自行安裝 Python 3.10 以上版本。

## 系統音訊錄製

如果音訊來源只能看到「麥克風」，代表 Windows 沒有把「系統播放聲音」暴露成可錄音裝置。這不是 Python UI 的主要問題。

可使用以下其中一種方式：

1. 啟用 Windows/Realtek 的 `立體聲混音 / Stereo Mix`
   - 按 `Win + R`
   - 輸入 `mmsys.cpl`
   - 到「錄製」分頁
   - 在空白處右鍵，勾選「顯示停用的裝置」
   - 若看到「立體聲混音 / Stereo Mix」，啟用它
   - 回到錄影工具按「重新偵測」

2. 使用虛擬音訊線
   - 例如 VB-CABLE 或 VoiceMeeter
   - 將瀏覽器或系統聲音輸出到虛擬音訊裝置
   - 在錄影工具內選擇對應的虛擬錄音來源

目前工具使用 FFmpeg DirectShow 擷取音訊，因此 UI 只能列出 Windows/DirectShow 實際提供的錄音來源。

## 字幕模型

`.srt` 會優先使用 `faster-whisper`，若不可用再使用 `openai-whisper`。

預設 Whisper 模型為 `base`。若要改用其他模型，可在啟動前設定：

```powershell
$env:WHISPER_MODEL = "small"
.\run_course_recorder.bat
```

第一次使用某個 Whisper 模型時，套件可能會下載模型檔案，時間取決於網路速度。

## 手動安裝

如果不使用安裝腳本，可手動完成：

1. 安裝 FFmpeg
   - 下載來源：https://www.gyan.dev/ffmpeg/builds/
   - 建議使用 `ffmpeg-release-essentials.zip`
   - 解壓到 `%USERPROFILE%\Documents\Codex\tools\ffmpeg`
   - 將 `%USERPROFILE%\Documents\Codex\tools\ffmpeg\bin` 加入使用者 PATH

2. 安裝 Whisper 套件

```powershell
python -m pip install --upgrade --target "$env:USERPROFILE\Documents\Codex\tools\course-recorder-packages" faster-whisper openai-whisper
```

3. 啟動工具

```powershell
.\run_course_recorder.bat
```

## 疑難排解

### 找不到 FFmpeg

執行：

```powershell
.\scripts\install_windows.ps1 -SkipWhisper
```

或確認：

```powershell
%USERPROFILE%\Documents\Codex\tools\ffmpeg\bin\ffmpeg.exe
```

存在。

### 只能錄到麥克風

請參考「系統音訊錄製」章節。必須讓 Windows 提供 Stereo Mix 或虛擬音訊來源，工具才錄得到串流影片的播放聲音。

### 產生字幕很慢

Whisper 轉寫需要 CPU/GPU 運算。可先用 `tiny` 或 `base` 模型測試：

```powershell
$env:WHISPER_MODEL = "tiny"
.\run_course_recorder.bat
```

### openai-whisper 與 faster-whisper 是否都需要？

工具會優先用 `faster-whisper`，因為通常速度較快。`openai-whisper` 作為 fallback。兩者都安裝是為了提高可用性。
