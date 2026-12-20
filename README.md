# APPLE BACKUP ASSISTANT

跨系統蘋果手機照片與影片自動備份小幫手，同時支援**視窗電腦（Windows）** 與 **蘋果電腦（macOS）**，採用蘋果極簡純白雙欄介面。

> **最新穩定版：202612.v8.2**（2026-12-15 發布）
> 👉 [前往 GitHub Release 下載](https://github.com/kentislove/Apple_backup_assistant/releases/latest)

---

## 一、下載（請務必認明最新版）

請到 [Releases 頁面](https://github.com/kentislove/Apple_backup_assistant/releases/latest) 下載對應平台的檔案：

| 平台 | 檔名 |
|---|---|
| 蘋果 M 系列晶片（Apple Silicon：M1 / M2 / M3 / M4） | `APPLE_BACKUP_ASSISTANT_202612.v8_Mac_AppleSilicon.dmg` |
| 蘋果 Intel 晶片電腦 | `APPLE_BACKUP_ASSISTANT_202612.v8_Mac_Intel.dmg` |
| 視窗電腦（Windows 10 / 11） | `APPLE_BACKUP_ASSISTANT_202612.v8_Windows.zip` |

> ⚠️ **DMG 檔名顯示 `v8_` 是打包命名的規則，不是版本舊**。版本以 Release 頁面的 tag（例如 `v202612.v8.2`）為準，也可以在 app 打開後，左上角版本號欄位看到實際版本（例如「`202612.v8.2`」）。

---

## 二、蘋果電腦（macOS）完整安裝教學

### 🔸 情境 A：第一次安裝，電腦裡沒有舊版

#### 步驟 1：下載對應晶片的 DMG
從 [Releases 頁面](https://github.com/kentislove/Apple_backup_assistant/releases/latest) 下載。不確定自己是 Apple Silicon 還是 Intel？打開「**🍎 → 關於這台 Mac**」，看「**晶片**」那一欄：
- 寫 **Apple M1 / M2 / M3 / M4** → 下載 Apple Silicon 版
- 寫 **Intel** → 下載 Intel 版

#### 步驟 2：安裝 app
1. 雙擊下載好的 `.dmg` 檔
2. 彈出的視窗裡，把 `APPLE BACKUP ASSISTANT.app` **拖到 Applications 捷徑上**
3. 關掉 DMG 視窗，Finder 左側邊欄按 DMG 旁邊的 ⏏ 退出

#### 步驟 3：繞過 macOS Gatekeeper（這一步一定要做）

因為 app 沒有付費向蘋果申請公證（notarize），macOS 第一次會擋下來說「無法打開」。打開「終端機」(Terminal.app)，貼下列指令並按 Enter：

```bash
sudo xattr -dr com.apple.quarantine "/Applications/APPLE BACKUP ASSISTANT.app"
```

會問你 Mac 開機密碼，輸入後按 Enter（密碼不會顯示，正常現象）。看到指令跑完沒報錯就 OK。

#### 步驟 4：打開 app 並確認版本號

從 Launchpad 或 Applications 資料夾打開 APPLE BACKUP ASSISTANT。

**打開後請務必看「左上角側欄」的版本號**：
- ✅ 顯示 `202612.v8.2`（或更新版本） → 裝對了，繼續使用
- ❌ 顯示 `202612.v6`、`202612.v7` 或更舊 → 裝到舊版，請跳到下面「情境 B」把舊版徹底清掉重裝

#### 步驟 5：第一次連接 iPhone
1. 用原廠 Lightning / USB-C 線把 iPhone 接到 Mac
2. 解鎖 iPhone 螢幕，手機會跳「**信任這台電腦嗎？**」→ 按「**信任**」→ 輸入 iPhone 密碼
3. 回到 app 畫面，左側會出現你的 iPhone 名稱和「已連線並完成信任驗證」
4. 選擇備份目的地（本機 / 外接硬碟 / 谷歌雲端），按「**立即開始備份**」

---

### 🔸 情境 B：電腦有舊版，要升級到最新版

**macOS 對同名 app 的行為很囉嗦**：就算你把新 DMG 的 app 拖到 Applications、覆蓋舊的，系統有時候還是會「開回舊的快取 bundle」。所以升級最乾淨的做法是**先把舊版徹底清除再裝新版**。

#### 一鍵完全清除舊版（複製整段貼進終端機）

```bash
echo "===== 步驟 1：強制關掉所有 app 執行緒 ====="
pkill -9 -f "APPLE BACKUP ASSISTANT" 2>/dev/null
osascript -e 'tell application "APPLE BACKUP ASSISTANT" to quit' 2>/dev/null
sleep 1

echo "===== 步驟 2：退掉所有已掛載的 DMG ====="
for v in "/Volumes/APPLE BACKUP ASSISTANT"*; do [ -d "$v" ] && hdiutil detach "$v" -force 2>/dev/null; done

echo "===== 步驟 3：刪掉 Applications 裡的 app ====="
sudo rm -rf "/Applications/APPLE BACKUP ASSISTANT.app"
rm -rf "$HOME/Applications/APPLE BACKUP ASSISTANT.app" 2>/dev/null

echo "===== 步驟 4：刪 app 偏好設定、快取、日誌、保存狀態 ====="
rm -rf "$HOME/Library/Preferences/com.applebackupassistant.v202612.plist"
rm -rf "$HOME/Library/Preferences/com.applebackupassistant.v202612.plist.lockfile"
rm -rf "$HOME/Library/Application Support/APPLE BACKUP ASSISTANT"
rm -rf "$HOME/Library/Application Support/com.applebackupassistant.v202612"
rm -rf "$HOME/Library/Caches/com.applebackupassistant.v202612"
rm -rf "$HOME/Library/Caches/APPLE BACKUP ASSISTANT"
rm -rf "$HOME/Library/Logs/APPLE BACKUP ASSISTANT"
rm -rf "$HOME/Library/Saved Application State/com.applebackupassistant.v202612.savedState"
rm -rf "$HOME/Library/WebKit/com.applebackupassistant.v202612"
rm -rf "$HOME/Library/HTTPStorages/com.applebackupassistant.v202612"
rm -rf "$HOME/Library/HTTPStorages/com.applebackupassistant.v202612.binarycookies"

echo "===== 步驟 5：刪 pywebview 的 WebView cookie 殘留 ====="
rm -rf "$HOME/Library/Containers/com.applebackupassistant.v202612" 2>/dev/null
rm -rf "$HOME/Library/Group Containers/com.applebackupassistant.v202612" 2>/dev/null

echo "===== 步驟 6：刪下載資料夾裡的 DMG 殘檔（只刪本 app 的，其他檔案不動） ====="
rm -f "$HOME/Downloads/APPLE_BACKUP_ASSISTANT"*.dmg
rm -f "$HOME/Downloads/ABA_v"*.dmg

echo "===== 步驟 7：清 Launch Services 快取（避免系統還記得舊 app） ====="
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -kill -r -domain local -domain system -domain user

echo "===== 步驟 8：重啟 Finder & Dock（讓系統徹底忘掉舊圖示） ====="
killall Finder 2>/dev/null
killall Dock 2>/dev/null

echo ""
echo "✅ 完全清除完畢。現在重新下載新版 DMG 即可。"
```

> **這段指令不會動到你的備份照片**。
> 不論你之前把照片備份到 `~/Pictures/蘋果手機照片備份`、外接硬碟 `/Volumes/你的硬碟/蘋果手機照片備份`、或谷歌雲端，**完全不會被碰到**。只刪 app 本體和它自己的設定、快取、日誌。

跑完以後，回到上面「情境 A」從步驟 1 重新裝一次。

---

### 🔸 情境 C：一鍵下載 + 安裝 Apple Silicon 版（進階用戶）

把下面整段貼進終端機，自動下載 + 掛載 DMG：

```bash
curl -L -o ~/Downloads/ABA_latest.dmg "https://github.com/kentislove/Apple_backup_assistant/releases/download/v202612.v8.2/APPLE_BACKUP_ASSISTANT_202612.v8_Mac_AppleSilicon.dmg" && open ~/Downloads/ABA_latest.dmg
```

掛載後把 app 拖到 Applications，再執行：

```bash
sudo xattr -dr com.apple.quarantine "/Applications/APPLE BACKUP ASSISTANT.app"
```

Intel Mac 版的話把網址裡 `AppleSilicon.dmg` 改成 `Intel.dmg` 就好。

---

## 三、常見錯誤與排除

### ❓ 打開 app 版本號還是 `v6` 或 `v7`
代表實際跑起來的是舊 bundle，不是你剛下載的新版。請跟著「**情境 B**」把舊版徹底清掉再重裝一次。

### ❓ 打開 app 跳「無法打開，因為無法確認開發者」
沒跑「繞 Gatekeeper」那一步。開終端機執行：
```bash
sudo xattr -dr com.apple.quarantine "/Applications/APPLE BACKUP ASSISTANT.app"
```

### ❓ iPhone 接上去 app 不認得
1. iPhone 螢幕有沒有解鎖？解鎖後會跳「信任這台電腦」提示
2. 線有沒有換一條試試（充電線很多只能充電不能傳資料）
3. 系統設定 → 隱私權與安全性 → 完整磁碟取用權，把 APPLE BACKUP ASSISTANT 加進去

### ❓ 掃描完成卻顯示 0 個照片與影片
這是 v6 / v7 的已知 bug（pymobiledevice3 新舊版 async 相容問題），**v8.2 已完整修復**。如果你在 v8.2 上還是遇到這個狀況，請把「即時備份紀錄」整段截圖開 issue。

---

## 四、視窗電腦（Windows）安裝

1. 下載 `APPLE_BACKUP_ASSISTANT_202612.v8_Windows.zip`
2. 解壓縮到你喜歡的位置（例如桌面）
3. 進入資料夾雙擊 `APPLE BACKUP ASSISTANT.exe`
4. Windows SmartScreen 第一次會擋，點「**其他資訊**」→「**仍要執行**」
5. 第一次接 iPhone 會跳「允許這台電腦存取」，按「**允許**」

---

## 五、核心特色

- **跨系統雙引擎手機讀取**：蘋果電腦原生高速直連；視窗電腦支援免驅動內建通道與蘋果直連雙引擎自動切換。
- **四大備份目的地自由切換**：本機電腦、外接硬碟／隨身碟、谷歌雲端直傳（單檔接力省空間）、谷歌官方虛擬磁碟。
- **精準雙層年／月分類**：自動讀取照片拍攝時間與影片錄製時間，建立「`年份資料夾 / 月份資料夾`」並雙重防重。
- **安全唯讀與中文報表**：絕不刪除手機原檔，每次完成自動產出繁體中文明細報表。
- **pymobiledevice3 4.x 完整相容**：session 層級共用 event loop，解決新版 async AFC 跨 loop 問題。

---

## 六、雲端自動封裝

每次推 tag `v202612.*` 到 main，GitHub Actions 自動產出：
1. Apple Silicon Mac DMG
2. Intel Mac DMG
3. Windows 獨立執行壓縮包

並自動發布到 [Releases](https://github.com/kentislove/Apple_backup_assistant/releases) 頁。
