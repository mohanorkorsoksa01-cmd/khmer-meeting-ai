# 🎙️ Khmer Smart Meeting AI & Telegram Bot — Complete Source Code Guide

ឯកសារនេះណែនាំរចនាសម្ព័ន្ធកូដទាំងអស់ ដើម្បីងាយស្រួលបង ឬអ្នកអភិវឌ្ឍន៍ (Developer) បន្តកែសម្រួល និងដាក់ដំណើរការទៅថ្ងៃមុខ។

---

## ១. រចនាសម្ព័ន្ធឯកសារ (Project Structure)

```text
Khmer_Meeting_AI/
├── app/
│   ├── main.py              # FastAPI Server & API Endpoints ទាំងអស់ (Live, Upload, Studio, Export, Auth)
│   ├── ai_engine.py         # ម៉ាស៊ីនស្តាប់សំឡេង (Soniox, ElevenLabs, Krama, Google) & បង្កើតរបាយការណ៍ ៣ កម្រិត
│   ├── audio_processor.py   # FFmpeg កាត់តសំឡេង Studio (Trim, Cut, Remove Silence, Enhance, Split, Merge)
│   ├── exporter.py          # នាំចេញរបាយការណ៍ផ្លូវការកម្ពុជា Word (.docx), A4 PDF (Chromium), SRT, TXT, CSV
│   ├── telegram_bot.py      # Telegram Bot (គាំទ្រឯកសារ 2GB–4GB តាម Telethon MTProto + Auto-Process)
│   ├── krama_asr.py         # ម៉ាស៊ីនស្តាប់សំឡេងខ្មែរ Offline Krama ONNX (1,568h)
│   ├── database.py          # SQLite Database Schema & CRUD (Meetings, Chunks, Speakers, Settings)
│   ├── config.py            # គ្រប់គ្រងការកំណត់ Environment & Cloud URL (Render / Hugging Face / Local)
│   ├── security.py          # ប្រព័ន្ធចាក់សោពាក្យសម្ងាត់ (PBKDF2 + Signed Cookie 30 ថ្ងៃ)
│   └── tunnel.py            # Cloudflare Tunnel (សម្រាប់ដំណើរការលើកុំព្យូទ័រផ្ទាល់ខ្លួន)
├── templates/
│   └── index.html           # ផ្ទាំងអ្នកប្រើប្រាស់ (UI) ទាំងមូល
├── static/
│   ├── js/app.js            # Logic ខាង Frontend (ថតផ្ទាល់, បញ្ចូលសំឡេង, Waveform Studio, របាយការណ៍)
│   ├── js/lucide.min.js     # Icons
│   ├── css/style.css        # រចនាបថ UI (Desktop + Mobile)
│   ├── fonts/               # ពុម្ពអក្សរផ្លូវការ Khmer OS Muol Light & Khmer OS Siemreap
│   ├── icons/logo.svg       # ឡូហ្គោកម្មវិធី
│   └── manifest.json        # PWA Mobile App Manifest
├── launcher.py              # កម្មវិធីបើក Server លើ Windows/Local
├── Start_Report_Meeting.bat # ចុចបើកលើ Windows
├── Stop_Report_Meeting.bat  # ចុចបិទលើ Windows
├── Dockerfile               # Docker សម្រាប់ដាក់លើ Render / VPS / Cloud
├── render.yaml              # Render Blueprint Configuration
├── requirements.txt         # Python Libraries ពេញលេញ (រួមទាំង Krama ONNX សម្រាប់ Local/VPS 2GB+ RAM)
├── requirements-cloud.txt   # Python Libraries ស្រាល (សម្រាប់ Cloud RAM 512MB)
└── .env.example             # គំរូឯកសារកំណត់ API Keys (Copy ទៅជា .env)
```

---

## ២. របៀបបើកកែសម្រួល និងដំណើរការលើកុំព្យូទ័រផ្ទាល់ខ្លួន (Local Development)

1. ដំឡើង **Python 3.12+** និង **FFmpeg** (សម្រាប់ដំណើរការសំឡេង)។
2. Copy ឯកសារ `.env.example` ប្តូរឈ្មោះជា `.env` រួចបំពេញ API Keys របស់អ្នក (`GEMINI_API_KEY`, `ELEVENLABS_API_KEY` ឬ `SONIOX_API_KEY`, `TELEGRAM_BOT_TOKEN`, `APP_PASSWORD`)។
3. បើក Terminal ក្នុង Folder កម្មវិធី រួចរត់ពាក្យបញ្ជាទាំង ៣ នេះ៖

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Mac / Linux:
source .venv/bin/activate

pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

4. បើក Browser ចូល `http://127.0.0.1:8000`។

---

## ៣. របៀបដាក់លើ Cloud / VPS (Docker ឬ Render.com)

- **Render.com (RAM 512MB):** ប្រើ `Dockerfile` លំនាំដើម (`INCLUDE_KRAMA=0`) + កំណត់ Environment Variables ពី `.env.example` + ដាក់ `DISABLE_KRAMA=1`។
- **VPS / Render Standard (RAM 2GB+ ដើម្បីប្រើ Krama Offline 1,568h):**
  ```bash
  docker build --build-arg INCLUDE_KRAMA=1 -t khmer-meeting-ai .
  docker run -d -p 7860:7860 --env-file .env -v $(pwd)/data:/app/data khmer-meeting-ai
  ```

---

## ៤. ចំណុចសំខាន់សម្រាប់អ្នកបន្តកែសម្រួល (Quick Edit Map)
- **កែរូបរាង UI / ម៉ឺនុយ / ប៊ូតុង៖** `templates/index.html` + `static/css/style.css`
- **កែមុខងារថតផ្ទាល់ / បញ្ចូលសំឡេង / កាត់តសំឡេងខាង Browser៖** `static/js/app.js`
- **កែម៉ាស៊ីនស្តាប់សំឡេង (ASR) ឬ Prompt បង្កើតរបាយការណ៍៖** `app/ai_engine.py`
- **កែទម្រង់ក្បាលរបាយការណ៍ Word / PDF ក្រសួង៖** `app/exporter.py`
- **កែប៊ូតុង ឬពាក្យបញ្ជា Telegram Bot៖** `app/telegram_bot.py`
