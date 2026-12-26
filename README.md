# Windows Course Screen Recorder

這是一個 Windows 螢幕錄影工具，用來錄製螢幕中播放的網路課程串流影片。工具以 Python Tkinter 提供 UI，實際錄影與轉檔由 FFmpeg 負責。

請只錄製你有權保存或備份的內容。

## 功能

- 螢幕錄影輸出 `.mp4`
- 直接錄下電腦播放的聲音（瀏覽器影片、播放器等），不需安裝虛擬音訊線
- 可另外匯出 `.mp3`
- 可用 `faster-whisper` 或 `openai-whisper` 產生 `.srt` 字幕
- 畫質可選 480p、720p、1080p、最佳畫質（原始解析度）
- 音質可選標準 128k、高音質 192k、最佳音質 320k（同時套用於 `.mp4` 與 `.mp3`）
- 按下開始後可延遲錄影，並顯示置頂倒數視窗
- 可設定錄製時長，時間到自動停止
- 錄完並匯出後可自動關機，關機前倒數 60 秒且可取消
- 錄製中即時預估匯出檔案大小
- 錄製期間阻止 Windows 黑屏、休眠，並建立關機阻擋提示
- 可設定開始時間與結束時間；不設定則手動開始/停止
- 預設檔名格式：`YYYY-MM-DD-SS-SSS`

## 檔案說明

| 檔案 | 用途 |
| --- | --- |
| `windows_course_recorder.py` | 主程式 |
| `windows_loopback.py` | 擷取電腦播放的聲音（WASAPI loopback） |
| `run_course_recorder.bat` | 建議啟動方式 |
| `scripts/install_windows.ps1` | 在新 Windows 電腦安裝 FFmpeg 與 Whisper 套件 |
| `scripts/check_environment.ps1` | 檢查 FFmpeg、Python、Whisper 是否可用 |
| `tests/test_recorder.py` | 單元測試 |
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

## 倒數、時長與自動關機

- **按下後延遲**：按「開始錄影」後等待指定的時、分、秒才開始。倒數視窗可隱藏或取消，開始前會自動收起，不會被錄進畫面。
- **開始時間**：設定未來的開始時間時，以該時間為準，不套用延遲；最後 10 秒會顯示倒數視窗。
- **錄製時長**：填 0 為不限。與「結束時間」同時設定時，先到者生效。
- **錄完自動關機**：
  - 錄影和所有匯出（含字幕）完成後，才開始 60 秒倒數，按「取消關機」可中止。
  - 手動按「停止錄製」也會觸發；錄製途中可隨時勾選或取消勾選。
  - 錄製失敗或錄製檔可能不完整時不會關機。僅 `.mp3` 或 `.srt` 匯出失敗時仍會關機，錄製檔會保留。
  - 不會強制關閉其他程式；若有程式存在未儲存的內容，Windows 可能會停在關機畫面等待。

等待開始、錄製與匯出期間都會阻止電腦自動休眠，但無法阻止闔上筆電螢幕造成的休眠。

## 畫質與音質

「最佳畫質」不縮放畫面，以 30fps、H.264 CRF 17 編碼。檔案大小隨畫面內容變動，介面上的數字只是粗估，請預留足夠的磁碟空間。

最佳音質提高的是編碼位元率，實際效果仍取決於影片原本的音質。

## 系統音訊錄製

「音訊來源」預設為 **電腦播放的聲音**，會直接擷取 Windows 預設播放裝置（喇叭或耳機）的聲音，包含瀏覽器中播放的影片。不需要啟用立體聲混音，也不需要 VB-CABLE。

| 選項 | 錄到的內容 |
| --- | --- |
| 電腦播放的聲音（建議，自動跟隨…） | 目前預設喇叭或耳機播放的聲音 |
| 電腦播放的聲音：Headphones… 等 | 固定錄指定播放裝置的聲音 |
| 麥克風（只錄外部聲音）：Microphone… 等 | 只有麥克風收到的聲音，**不含影片聲音** |

有線耳機的麥克風名稱（例如 `Microphone (Realtek(R) Audio)`）與耳機（`Headphones (Realtek(R) Audio)`）很相似，請勿選錯。

- 所有正在播放的聲音都會被錄下，包含通知音效；錄影時建議開啟「勿擾」模式。
- 影片或瀏覽器分頁不可靜音。
- 若在 Windows「音量混音程式」中，把瀏覽器指定到非預設的播放裝置，請在「音訊來源」改選該播放裝置。
- 錄製途中切換預設播放裝置時，會自動改錄新裝置，切換瞬間可能有短暫靜音。
- 此選項不會錄到麥克風；若要錄麥克風，請在「音訊來源」改選麥克風。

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

### 錄到的影片沒有聲音

1. 確認「音訊來源」是「電腦播放的聲音」，而不是麥克風。
2. 確認影片與瀏覽器分頁沒有靜音，且自己聽得到聲音。
3. 查看日誌：若整段都沒有偵測到聲音，錄製結束時會顯示提醒。

### 產生字幕很慢

Whisper 轉寫需要 CPU/GPU 運算。可先用 `tiny` 或 `base` 模型測試：

```powershell
$env:WHISPER_MODEL = "tiny"
.\run_course_recorder.bat
```

### openai-whisper 與 faster-whisper 是否都需要？

工具會優先用 `faster-whisper`，因為通常速度較快。`openai-whisper` 作為 fallback。兩者都安裝是為了提高可用性。

## 執行測試

```powershell
python -m unittest discover -s tests
```
