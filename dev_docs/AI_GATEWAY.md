# ADR-003　方案 G：透過外部 AI Gateway 產生摘要

**G7 已開放逐筆確認的 [CLIProxyAPI 摘要](../README.md#use-cliproxyapi-for-summaries)。** [離線示範](../README.md#try-the-offline-gateway-preview)只使用合成資料及模擬傳輸。既有 Codex CLI 與人工交換維持可用。G6 已完成本機 CLIProxyAPI 啟動、裝置登入、模型清單及合成 Direct、兩筆 Map、Reduce 與離線復原測試。G6 已完成。LiteLLM 等有需求時再安排相容性測試，不列入 G7 前置條件。

## 決策與範圍

[產品規格 §2](Podcast-Intelligence-Project-v2.md) 的 ADR-001 將預設摘要方式綁定 Codex CLI。希望改用已部署的 CLIProxyAPI 時，使用者應能沿用既有逐字稿、任務包和摘要驗證流程。ADR-003 取代 ADR-001 對預設供應方式的決策，保留 Codex 專屬認證、隔離及逐次確認規則。

```text
本機 CLI 或 React 預覽
        ↓
AutoPodcast Python 後端（任務包、授權、驗證、復原）
        ↓  HTTP POST /v1/chat/completions
外部 Gateway（CLIProxyAPI）
        ↓
已核准的上游模型
```

OpenAI-compatible Chat Completions 是上圖 HTTP 請求和回應的格式。後端用通用 HTTP 函式庫直接呼叫 Gateway。Gateway 由操作者獨立部署及管理，負責上游認證、路由與配額。專案不自建代理服務、不安裝 OpenAI 或 LiteLLM SDK，也不把 Gateway 加入 PostgreSQL Compose。逐一整合各家 SDK 會重複 Gateway 已提供的功能，代價是第一版只支援共同介面，特殊模型參數需另行驗證。

新安裝環境優先推薦 `gateway`。既有 `codex` 指令與設定繼續可用，`manual` 保留離線交換。未設定 Gateway 時仍可轉錄、讀取、驗證及匯出。選用 Gateway 不檢查 Codex 登入，也不需要本機安裝 Codex CLI。

## G1 共用執行介面

[請求組裝](../apps/backend/autopodcast/providers/requests.py)從任務包建立不可變的提示詞與 Schema 快照。Direct、map、reduce 的檢視、大小計算與實際執行使用同一份位元組。[共用介面](../apps/backend/autopodcast/providers/base.py)允許各服務使用自己的設定和用量型別。`execute_once` 只呼叫一次，舊執行器回傳純位元組時，用量保持未知。

呼叫端仍須先取得授權，並負責回覆大小限制、保存及證據驗證。Codex 原有的登入、推理強度、訂閱確認和收據格式留在 Codex 模組。人工流程仍可獨立準備及匯入任務包。

## G2 HTTP 介面

[GatewayProvider](../apps/backend/autopodcast/providers/gateway.py) 使用選用的 `gateway` 依賴組合。呼叫端須提供傳輸物件及逐次確認函式。G2 僅在[離線測試](../tests/unit/test_gateway.py)注入模擬傳輸。介面本身不讀取環境變數，也不建立預設網路連線。

- 基底網址須以 `/v1` 或 `/v1/` 結尾。明文 HTTP 只接受 `127.0.0.1` 或 `[::1]`。正式連線前須另驗證 TLS、路由及計費政策。
- 送出前對序列化的 JSON 計算 SHA-256，確認範圍包含目的地、模型、格式、雜湊及位元組數。確認後只處理同一份請求一次。逾時設定套用於各項 HTTP 操作，預設 300 秒。
- 原始提示詞與 Schema 合計及編碼後的請求各限 20 MiB。只接受未壓縮的 HTTP 200 回覆，逐段讀取最多 4 MiB，單一助理訊息上限 512 KiB。只接受正常結束的回覆，未知用量維持空值。
- 這層檢查 HTTP 回覆結構，保留候選訊息供 G3 接入本機驗證和失敗復原。回覆內的摘要尚未通過證據驗證。

## G3 工作區摘要與復原

[工作區執行入口](../apps/backend/autopodcast/episodes/gateway_summary.py)每次鎖定一個工作區，依既有逐字稿和驗證結果選出整集直出、下一個缺少的 map 或最後的 reduce。確認範圍包含任務 ID、階段、分批編號及 G2 的請求資訊。確認後再次檢查計畫與任務包。取消或輸入不一致時不送出。G4 的 CLI 測試沿用同一個執行入口。

| 工作區內的狀態 | 處理方式 |
|---|---|
| 已核准，尚未發送 | 在任務的 `gateway-usage/` 建立私有收據，檔名依階段為 `direct.json`、`c001.json` 等分批編號或 `reduce.json`。寫入失敗時停止。 |
| 執行中斷或結果不明 | `started` 或 `delivery_unknown` 表示發送可能已發生。若沒有相符成果或可檢視回覆，工作區顯示 `review_attempt`，停止後續請求。 |
| 已取得候選訊息 | 先在任務目錄保存 `gateway-direct-response.json`、`gateway-map-response-c001.json` 或 `gateway-reduce-response.json`。收據的 `response_received` 只記錄取得回覆。 |
| 引用或格式未通過 | 保留原回覆。`episode status` 提供本機修復及匯入指引，修訂另存副本。 |
| 有效 map | 重新驗證後跳過已完成分批。所有分批通過才允許 reduce。 |
| 已有有效整集摘要 | 只需本機匯出。即使 Markdown 寫入失敗也不重送。 |

[收據](../apps/backend/autopodcast/providers/gateway_usage.py)只記錄任務、階段、分批、請求雜湊、格式、模型、執行狀態、耗時及可用的 token 計數。費用未知。若設定的模型名稱包含金鑰，在確認前拒絕。若服務回報的模型名稱包含金鑰或格式無效，收據中的回報名稱為 `null`。舊 Codex 收據維持原樣。工作區的監督執行共用復原檢查，切換服務不會解除未決嘗試。現有 `summary usage` 仍只列出 Codex 收據。

## G4 通用 CLI 與診斷

[CLI](../apps/backend/autopodcast/commands/provider_cli.py) 的 `summary run-direct`、`run-map`、`run-reduce` 都需要 `--workspace PATH`。優先使用 `--provider`，其次讀取 `SUMMARY_PROVIDER`，兩者皆未指定時停止。每次只執行指定階段的一步。Map 選擇下一個缺少的分批。既有專用指令不讀取這項設定。

- `manual` 只準備私有任務包。取得回覆後使用既有匯入指令。
- `codex` 沿用明示模型、推理強度、訂閱計費與互動確認。Reduce 須提供 `--export-dir`。
- `gateway` 只允許 `AI_MODEL`，選用的 `--model` 必須與它一致。摘要須有 `ALLOW_CLOUD_EXPORT=true`，仍需在終端逐次確認資料範圍、路由、上游及無額外費用。付費與自動重試均停用。

`podcast-ai gateway status` 只做本機驗證。缺少必要設定或選用依賴時回傳非零狀態。`gateway test` 和 `gateway models` 在指定本機服務時各查詢一次模型清單，前者只確認清單可讀，後者僅顯示已配置且列出的別名。清單不支援時提示操作者，摘要不依賴清單。

## G5 本機 React 預覽

[摘要面板](../apps/web/src/summary-panel.tsx)在後端注入模擬 Gateway 時提供一個允許的模型別名。若同時有 Codex，可選擇摘要服務。一般啟動不會讀取 Gateway 金鑰或開放連線。私人閱讀端維持唯讀。

- 開啟頁面、選擇服務和刷新狀態都不會聯絡模型。預覽只在本機建立請求，顯示資料範圍、目的地、格式、模型、大小與可展開的任務 ID 和雜湊。
- [本機服務](../apps/backend/autopodcast/preview_summary.py)只接受指定的模型，拒絕瀏覽器自行指定目的地。切換設定後需要重新預覽。授權限五分鐘、單次使用。後端在排他鎖下重算請求，比對工作區、任務、分批與完整傳輸範圍。Gateway 和 Codex 的計費確認不能互用。
- 預設每次確認只處理一步。沿用進度查詢、送達不明時停止、原始回覆下載、修正副本與 Markdown 匯出。回覆若帶有金鑰原文或其 JSON 跳脫形式，會在保存前停止，不能下載或自動重送。
- 各服務分開顯示最近一筆本機收據。Gateway 保留可用的精確 token 數，未回報的欄位及費用標示未知。未啟用服務仍可讀取已有紀錄和修復回覆。

## G6 獨立服務實測

CLIProxyAPI v8.1.31 搭配 gpt-6-luna 與 json_schema 的四次合成測試共使用 14,047 tokens。操作者核對兩個測試時段，確認付費點數消耗及額外扣款均為零。這項結果只適用於該帳號的測試時段。

依[帳務核對步驟](VERIFICATION.md#checking-g6-charges)，分別確認訂閱用量、已購點數消耗及新增扣款。應以相同帳號和工作區的紀錄核對測試時段。若只有 token 收據或無法區分同期其他活動，單筆實際費用維持未知。

[本機 CLIProxyAPI](../README.md#local-cliproxyapi) 使用獨立的 Docker Compose 專案及裝置登入。帳號資料和本機用戶端金鑰留在私有目錄，與既有 Codex CLI 登入檔分開。

[驗收測試](VERIFICATION.md#gateway-acceptance)僅建立合成雨量逐字稿，不接受外部工作區。Direct 一筆、兩個 map 和最後的 reduce 各自確認。若回報模型缺失或與核准模型不符，停止後續驗收。模型清單和 HTTP 成功狀態都不足以驗證推理品質、費用或資料政策。

## G7 啟用與升級

- 新安裝建議使用 CLIProxyAPI v8.1.31、Codex `gpt-6-luna` 與 `json_schema`。在 CLI 指定 `--provider gateway`，React 預覽另須明確指定 `--gateway --import-dir PATH`。摘要需要 `ALLOW_CLOUD_EXPORT=true` 與明確確認，預設逐筆。預覽和確認均核對 `gateway_live`，舊版模擬頁面無法授權實際傳送。
- Docker、設定檔、裝置登入及單一帳號檢查由獨立的 ai_gateway 專案管理。AutoPodcast 僅接收用戶端金鑰與連線設定，依[操作指南](../README.md#use-cliproxyapi-for-summaries)設定。每次確認後重查後端程序的設定與授權開關，無法偵測外部帳號或政策異動。更換帳號或服務前須停止所有用戶端，核對後重新啟動與授權。
- 回報模型缺失或不符時停止並保留未決收據。既有工作區、收據、驗證與離線復原格式不變。停用及回退步驟見[操作指南](../README.md#use-cliproxyapi-for-summaries)。

## 設定契約

[設定範本](../.env.example) 的 Gateway 設定可放在目前工作目錄的私有 .env。程序環境變數優先，不展開變數或修改程序環境。SUMMARY_PROVIDER 與直連 OPENAI_API_KEY 仍只讀程序環境。服務端直接使用 Docker Compose 管理。

```dotenv
AI_BASE_URL=http://127.0.0.1:8317/v1
AI_API_KEY=
AI_MODEL=gpt-6-luna
AI_TIMEOUT_SECONDS=300
AI_MAX_RETRIES=0
AI_RESPONSE_FORMAT=json_schema
# Set true to allow the supervised preview. Each transfer still requires approval.
ALLOW_CLOUD_EXPORT=false
ALLOW_PAID_API=false
```

- 日常連線限已驗證的本機 CLIProxyAPI。URL、用戶端金鑰及模型由後端設定提供。金鑰遵循 HTTP 用戶端的可列印 ASCII 規則，無固定長度或十六進位要求。舊版 AI_CLIPROXY_DIR 必須移除。其他格式與 HTTPS 保留通用介面測試。
- 只允許後端配置的目的地與模型。遠端要求 HTTPS 並驗證憑證，HTTP 限 loopback。拒絕 URL 內嵌憑證、查詢參數、片段及重新導向。瀏覽器不能指定任意 URL 或取得金鑰。
- 由後端私密設定提供 Gateway 金鑰。範本留空。缺少必要設定或指定不支援的格式時，在發送前停止。第一版重試次數固定為零。
- 雲端傳輸、付費及[私人儲存發布](PUBLICATION.md)各自授權。設定值、登入成功或選擇模型均不能取代單次確認。即使使用 loopback，上游仍可能在雲端。無法確認上游、計費或資料政策時停止。

## HTTP 與資料契約

| 操作 | 請求及成功條件 |
|---|---|
| 摘要 | 在含 `/v1` 的基底 URL 後附加 `/chat/completions`。使用 Bearer 認證、JSON、`model`、`messages`、`stream=false`，每次只傳核准的 direct、單一 map 或 reduce 包。 |
| 輸出格式 | 依設定明確選擇 `json_schema`、`json_object` 或 `text`。前兩者指定對應的 `response_format`，文字模式透過提示詞要求 JSON。禁止自動降級。 |
| 回應 | 要求成功的 HTTP 狀態及完整、非空的 `choices[0].message.content`。拒絕截斷、拒答及工具呼叫。限時、限制請求大小、讀取時限制回應大小。 |
| 模型查詢 | 操作者手動觸發選用的 `GET /v1/models`，只顯示已允許的模型。不支援查詢時可用已配置的模型。連線測試不送逐字稿，不自行發起推理。 |

Direct、Map、Reduce 共用 Gateway 專屬回覆格式。每筆引文只含 `segment_ids`（恰好一個 ID）與 `translation`（整段的摘要語言翻譯或 `null`）。沒有引文時回傳空陣列。模型不得傳入 `quote`。原文與翻譯可能無法逐字對齊，因此選取單位是完整段落，不猜測字元範圍或做繁簡模糊匹配。後端從本機核對過的逐字稿提取完整 `raw_text`，再驗證段落範圍、原文及展開後的大小。拒絕重複選取、空白原文與範圍外的 ID。翻譯另列為 AI 翻譯，不作原文證據，亦未查核語義。

核准雜湊涵蓋實際傳送的提示與 Schema。原始回覆照存，復原時只有該步驟留有 Gateway 回覆才接受段落選取。已發出的人工及 Codex 包保持原樣，舊引文仍按 NFC 與空白正規化核對。新摘要的選填 `translation` 欄位可能使舊版讀取失敗。回退前保留工作區，使用新版讀取含翻譯的結果，不修改已簽發檔案。

本機保留大小合規的候選回覆供復原，與通過驗證的成果分開。所有模式沿用 Pydantic、逐字稿雜湊、任務與分批識別、段落引用及引文比對。時間由原始段落推導。Reduce 只能取用完整且已驗證的 map 證據。逐字稿視為資料，禁止執行工具或指令。

## 授權、用量與復原

1. 確認目的地、模型、輸出模式、任務包與傳輸範圍。預設每次核准一筆，單獨核准 Map 不涵蓋 Reduce。只有明確選用 [D5 單集授權](#d5-單集授權) 才會連續處理剩餘步驟。切換設定須重新確認。啟動應用程式、開啟 UI 或恢復工作均不自動發送。
2. 私有工作區記錄嘗試、階段、chunk、請求模型、回報模型、狀態、耗時、token 和費用。未知欄位保留 `null`，不從別名推算費用。用量紀錄與日誌排除金鑰、提示詞、逐字稿和原始回覆。舊 Codex 收據保持可讀。
3. 401/403 提示認證或權限問題，404 檢查路徑與模型，429 等待額度。5xx、取消或逾時保留進度，無法確認送達時先釐清再決定。禁止自動重送、切換模型或帳號。另查核 [Gateway 上游行為](PRIVATE_DEPLOYMENT.md#external-ai-gateway)。
4. 缺漏或無效結果阻擋發布。保留已驗證且輸入相符的 checkpoint。修復副本須重新匯入驗證。Markdown 寫入失敗只重跑本機匯出。

## 方案 D 整集流程

- D1 以 `gateway progress --workspace PATH` 重新驗證工作區，彙整已記錄的 Gateway 用量。剩餘請求數是假設每一步成功時的估計。待檢查或無效時不估算。沿用現有收據，不儲存新的狀態。
- D2 以合成資料與模擬傳輸驗證一次授權涵蓋的剩餘步驟、取消、輸入變動及復原。授權不持久化。
  - 一般執行器的 `confirm_simulation` 只能使用沒有本機帳號的 `httpx2.MockTransport`。真實路徑仍須逐筆比對實際請求。這樣可先測試整集權限邊界，不會改變既有確認的意義。
  - 同一個工作區鎖內固定任務、逐字稿與 manifest 雜湊、目標語言、端點、模型、格式、已驗證 Map 檔案雜湊及有序的剩餘步驟。Reduce 的資料由同一任務通過驗證的 Map 和原文證據構成，建立前無法預知完整請求雜湊。
  - 每一步重新比對範圍。中斷、資料異動、交付未明或驗證失敗即停。保留現有 checkpoint 與收據，重新執行需重新確認，不沿用授權。停用時回到原本逐步指令即可。
- D3 將進度及復原串接到前景 CLI。實際雲端沿用逐筆確認，無人值守與雲端整集授權需另行驗收。

`gateway run-episode --workspace PATH` 只處理已備妥的單集。先顯示本機進度，在同一個終端依序確認每筆傳送，逐步回報驗證結果，完成後列出收據統計。按 Enter 暫停，再次執行會重新檢查狀態。已完成時不需要帳號。需要檢視的回覆沿用原有離線復原方式。命令不會發布或寫入筆記。

- D4 讓 React 顯示本集 Gateway 收據合計及預估剩餘步驟，保留每次預覽、取消與確認。用量以十進位字串傳送，避免瀏覽器失去精度。
- D4 的一次確認實測限於測試程式新建的雨量資料，明列兩筆 Map 及一筆 Reduce。只允許同一個已核對的本機路由、任務與固定順序，每步核對收據及證據。操作者須明確授權這三筆，執行前以當次任務確認，取消或失敗即停止。此特例不適用於 React、一般 CLI、G6 或使用者工作區，不會保存授權。

### D5 單集授權

D5 將逐筆確認保留為預設。明確選用 CLI 的 `--approve-episode` 或 React 分段預覽的整集選項，才可一次核准當前任務的所有剩餘請求。這是一般 Gateway 逐筆規則的唯一產品例外。Codex、人工交換、G6 測試及既有客戶端維持原行為。整集核准降低反覆確認成本，使用者無法事先審閱後續 Map 生成的摘要，因此須在啟動前揭露合併所含的資料與最大請求數。

核准只存在記憶體，綁定工作區、任務、來源雜湊、目標語言、已驗證分段、剩餘順序、端點、模型、格式與用戶端金鑰。Reduce 限同一任務驗證過的摘要及其引用原文。每筆重查範圍及用戶端設定，保留各自收據。上游帳號由獨立服務管理，操作者須確認全程固定。預覽五分鐘內須確認，核准後限此次執行。實際路由只支援 G7 的固定組合。模擬與實際傳送不可互換。

停止只阻止尚未開始的步驟。已開始的請求仍會完成驗證及保存。瀏覽器離開頁面不會暫停，關閉預覽服務則要求停止。狀態檢查、重新開頁及復原不會另行發送。續跑須重新預覽並授權。取消、變更帳號、輸入異動、交付不明或錯誤都不得重試或切換。舊工作區無須遷移，回退時先停止並核對進度，再使用原有逐筆指令。

## G9 引文翻譯一致性

Gateway 合併回覆以 ID 選引時，若同一段落 ID 與完整原文在已驗證的 Map 中只有一筆非空翻譯，後端沿用該翻譯。新選段落、缺少譯文或有歧義時保留合併回覆的翻譯。離線復原套用相同規則。保留原始回覆與既有成果，人工與 Codex 的原文引文格式不變。

## G10 整集估算

以 G8 英文樣本的 900 秒、17,944 輸入與 10,923 輸出 tokens 按逐字稿時間跨度線性推估，兩者分開四捨五入。2026-12-21 [Luna 標準 API 價格](https://developers.openai.com/api/docs/models/gpt-6-luna)每百萬輸入 0.10 美元、輸出 0.50 美元。忽略快取、長上下文、固定提示開銷與語速差異。短片與不同語言誤差可能很大。只供比較，不能用來授權付費。整集從頭處理的請求數與續跑剩餘次數分開顯示。收據欄位缺失時相應累計值為未知。

## G11 OpenAI API

實驗性 CLI 指令 `gateway run-openai` 僅預覽後停止。正式工作區鎖定傳送，待合成測試與審查通過才另行開放。只有獨立授權的實測可透過既有 HTTP 傳輸呼叫 `https://api.openai.com/v1/chat/completions`。固定 gpt-6-luna、json_schema、store=false。只讀獨立的 OPENAI_API_KEY。金鑰與明確付費、雲端開關均不可取代逐筆輸入 PAY。無整集授權、瀏覽器入口、重新導向、重送或備援。CLIProxyAPI 的免費用量確認不適用於此路徑。

在工作區鎖內核對任務，按請求位元組加 4,096 及輸出上限 16,384 預留 tokens。每次指定任務總預算（1 至 2,000,000），扣除同任務既有直連收據的預留量、回報總量、輸入加輸出三者最大值。這是本機防護，非精確 tokenizer 或帳務硬上限。由操作者確認服務端硬上限。缺少回報模型或名稱不符時停止，包含供應商回報不同版本名稱的情況。

G11 新增收據選填欄位 `openai_reserved_tokens`。舊收據可讀，非直連收據不寫新欄位。請保留目前版本處理新收據，舊版可能拒讀新欄位。回退時清除付費設定，核對未決收據後才手動改用其他方式。實際付費、金鑰及模型相容性須另行驗收。

## G12 整合與回退

[入口對照](../README.md#select-a-summary-provider)列出可用範圍。首選 CLIProxyAPI。各路徑沿用同一工作區鎖及驗證流程。G11 只允許本機預覽與另行授權的合成驗收，不更改既有供應商。G8 人工品質驗收與 G11 實際計費均獨立追蹤。未完成雲端驗收前不開放付費工作區或背景派送。

切換版本前先停止前景執行，保留原始回覆及收據，核對 `gateway progress`。升級後重建 React。回退先停用雲端與付費設定。一般工作區可沿用舊收據，直連測試工作區留在支援該欄位的版本。不得刪除收據以繞過待確認狀態。

## 交付順序與驗收

| 階段 | 交付成果 | 完成條件 |
|---|---|---|
| G0 | ADR、產品規格、設定範本、開發及驗收文件 | 本機連結、範例和現況一致 |
| G1 | 從現有 Runner 抽出共用請求、結果與錯誤，隔離 Codex 設定 | 假執行器、既有 Codex 與人工流程通過回歸測試 |
| G2 | 通用 HTTP 用戶端、設定驗證、認證、輸出格式與錯誤分類 | 模擬傳輸覆蓋成功、拒絕、大小限制、逾時與保密 |
| G3 | 串接 direct、map、reduce、用量、驗證與復原 | 中斷後不重送已完成分批，錯誤引用無法發布，匯出可獨立重跑 |
| G4 | 通用 CLI 與診斷 | 未安裝 Codex 的環境可用模擬 Gateway 完成摘要，舊指令仍可用 |
| G5 | 本機 React 預覽支援模型選擇、授權、進度、用量及復原 | 前端及瀏覽器測試通過，密鑰不出現在瀏覽器，私人閱讀端維持唯讀 |
| G6 | 驗證 CLIProxyAPI | 經授權的合成資料實測，逐組記錄版本、模型、輸出能力及限制 |
| G7 | 新安裝推薦與升級指引 | 僅推薦通過驗證的組合，舊工作區、收據與設定回歸通過 |
| G8 | [跨語言單集品質驗收](VERIFICATION.md#g8-multilingual-episode-quality) | 分別檢查英文與簡體中文原文、繁中摘要、引文定位及翻譯。沒有引文時保留待驗狀態 |
| G9 | 合併沿用分段譯文 | 重新排序、改寫及空譯文均保留已驗證翻譯 |
| G10 | 整集估算與收據 | 分開顯示參考價、實際用量與耗時 |
| G11 | 選用 OpenAI 直連 | 隔離金鑰、逐筆授權與預算限制，付費實測另行驗收 |
| G12 | 分支整合 | 核對回歸測試、文件、審閱與回退路徑 |

G4 已新增 `podcast-ai summary run-direct`、`run-map`、`run-reduce` 及 `podcast-ai gateway status`、`test`、`models`。`status` 只讀本機設定。G1–G5 使用離線替身，真實傳送須通過[獨立驗收](VERIFICATION.md#gateway-acceptance)。

**回退方式**　停用 Gateway，明確選回人工交換或已驗證的 Codex 路徑。保留原始檔、收據與未決嘗試，先確認先前請求狀態。無資料庫遷移或自動轉送。

方案 G 排在方案 C 的隔離實作之後、方案 D 的整集授權與流程整合之前。實機部署、付費啟用、無人值守、RSS、排程、背景工作及 RAG 另行驗收。G6 無法取代真實單集品質驗收。
