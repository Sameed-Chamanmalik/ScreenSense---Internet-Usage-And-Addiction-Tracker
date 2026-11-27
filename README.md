# ScreenSense

### Internet Usage & Digital Addiction Tracker

ScreenSense is a full-stack digital wellbeing, sleep analysis, and parental control platform built as a Final Year B.Tech Computer Science and Engineering project.

---

## Project Structure

```text
ScreenSense/
├── backend/       # Python Flask server, PostgreSQL/SQLite DB layer, web dashboard (templates/ + static/)
├── extension/     # Chrome Extension (Manifest V3) for browser telemetry & site blocking
└── android/       # Android application (Kotlin) for UsageStats tracking & app blocking
```

---

## Key Features

- User Authentication and Role-Based Access Control (Admin, Parent, Child, Researcher)
- Screen Time & Application Usage Monitoring
- Digital Addiction Score (0–100) & Wellbeing Insights (AI Coach)
- Sleep Pattern Monitoring & Activity Heatmaps
- Parental Monitoring, App Limits, Focus Mode & Blocking Schedules
- Weekly Usage Reports & Research Data Export
- Chrome Extension (Manifest V3) & Android App Integration

---

## Technology Stack

- **Backend & Web UI:** Python, Flask, Gunicorn, SQLite / PostgreSQL (`psycopg`), HTML5, CSS3, JavaScript, Jinja2, Chart.js
- **Browser Extension:** Chrome Extension (Manifest V3)
- **Mobile App:** Android (Kotlin, UsageStatsManager, AccessibilityService, WorkManager, OkHttp)

---

## Running Locally

### 1. Backend & Web Dashboard

```bash
cd backend
python -m venv venv
# Windows: venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Open `http://127.0.0.1:5000`. The SQLite database (`screensense.db`) is initialized automatically on first run.
For production WSGI: `gunicorn -w 2 -b 0.0.0.0:$PORT wsgi:app` (see `backend/.env.example` for environment variables).

### 2. Chrome Extension

1. Open `chrome://extensions/` and enable **Developer mode**.
2. Click **Load unpacked** and select the `extension/` folder.
3. Open the popup, set your server URL (default `http://127.0.0.1:5000`), and pair with a 6-digit code or device token.

### 3. Android App

1. Open the `android/` folder in **Android Studio**.
2. Sync Gradle and run `:app` on an emulator or device.
3. Enter your backend URL (`http://10.0.2.2:5000` for emulator, or your PC's LAN IP / live URL) and pair the device.

---

## Deploying Backend on Render

1. Connect the GitHub repository on Render as a **Web Service**.
2. Set **Root Directory** to `backend`.
3. **Build Command:** `pip install -r requirements.txt`
4. **Start Command:** `gunicorn -w 2 -b 0.0.0.0:$PORT wsgi:app`
5. Configure environment variables (`SCREENSENSE_ENV=production`, `SCREENSENSE_SECRET`, `DATABASE_URL`, `SESSION_COOKIE_SECURE=true`).

---

## Developer

**Mohammad Sameed Chamanmalik** — Final Year B.Tech CSE Project
