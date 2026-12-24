# 多益 750 每日十題

題庫共 52 回、520 題。每天練習 Part 2 聽力與 Part 5、6、7 閱讀，附中文解析。

Part 2 使用 [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) 合成的英語 MP3。每個檔案包含一道問句和 A、B、C 三個回應。曾播放的音檔會存入瀏覽器快取，可在離線時重播。

## 新增每日題目

在 `index.html` 的 `SCHEDULED_BANK` 追加一回，填入發佈日 `publishedOn`、練習日 `date` 及唯一的遞增回次 `round`。保留原有排程資料和固定輪替的題庫，讓舊作答紀錄繼續對應原題。同步更新本頁的題庫回數。

將該回物件存成 JSON，再用 `scripts/generate-listening.py` 製作兩個 Part 2 音檔。使用 Python 3.12，從專案根目錄執行。首次建立合成環境時下載模型並安裝套件。

```sh
mkdir -p .toeic-audio
python3.12 -m pip install --target .toeic-audio/libs 'kokoro-onnx==0.4.9' 'lameenc==1.9.0'
curl -fL https://huggingface.co/onnx-community/Kokoro-82M-v1.0-ONNX/resolve/main/onnx/model_quantized.onnx -o .toeic-audio/kokoro.onnx
curl -fL https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin -o .toeic-audio/voices.bin
```

```sh
PYTHONPATH=.toeic-audio/libs python3.12 scripts/generate-listening.py .toeic-audio/round-37.json
```

確認兩個音檔可播放後，把題目及 `audio/` 下對應的 MP3 一併提交。

也可以用 `scripts/add-round.py` 自動驗證並安全寫入 `index.html` 與同步更新本頁題數：

```sh
python3.12 scripts/add-round.py --status
python3.12 scripts/add-round.py --validate-json .toeic-audio/round-52.json
python3.12 scripts/add-round.py .toeic-audio/round-52.json
python3.12 scripts/add-round.py --validate-only
```

