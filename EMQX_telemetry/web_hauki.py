import json
import os
import uuid
from pathlib import Path
from flask import Flask, jsonify, render_template_string, request, send_from_directory
from werkzeug.utils import secure_filename

from hauki import build_gps_track_and_merge, extract_gps_and_frames_from_video

BASE_DIR = Path(__file__).resolve().parent
JOBS_DIR = BASE_DIR / "web_jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024 * 1024  # Tối đa 2GB mỗi lần upload

HTML_PAGE = """<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>UAV-PMS | Ghép & Trích Xuất GPS Video</title>
  <style>
    :root {
      --bg: #0f172a;
      --card: #1e293b;
      --border: #334155;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-hover: #0ea5e9;
      --ok: #22c55e;
      --err: #ef4444;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 24px;
    }
    .container { max-width: 900px; margin: 0 auto; }
    h1 { font-size: 1.5rem; margin: 0 0 6px; }
    .sub { color: var(--muted); margin-bottom: 18px; font-size: 0.95rem; }
    .tabs { display: flex; gap: 10px; margin-bottom: 18px; }
    .tab-btn {
      flex: 1;
      padding: 11px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--muted);
      font-weight: 600;
      cursor: pointer;
      margin-top: 0;
    }
    .tab-btn.active {
      background: var(--accent);
      color: #082f49;
      border-color: var(--accent);
    }
    .tab-panel { display: none; }
    .tab-panel.active { display: block; }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 20px;
      margin-bottom: 18px;
    }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
    .grid-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin-top: 14px; }
    label { display: block; font-size: 0.88rem; color: var(--muted); margin-bottom: 6px; }
    input[type="file"], input[type="number"] {
      width: 100%;
      padding: 10px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: #0b1220;
      color: var(--text);
      font-size: 0.92rem;
    }
    .checks { display: flex; flex-wrap: wrap; gap: 18px; margin-top: 14px; }
    .check-item { display: flex; align-items: center; gap: 8px; font-size: 0.9rem; cursor: pointer; }
    button.primary {
      margin-top: 18px;
      width: 100%;
      padding: 12px;
      border: none;
      border-radius: 8px;
      background: var(--accent);
      color: #082f49;
      font-weight: 700;
      font-size: 1rem;
      cursor: pointer;
    }
    button.primary:hover { background: var(--accent-hover); }
    button.primary:disabled { opacity: 0.6; cursor: not-allowed; }
    .status { margin-top: 14px; font-size: 0.92rem; display: none; }
    .status.error { color: var(--err); display: block; }
    .status.loading { color: var(--accent); display: block; }
    .result { display: none; }
    .result.show { display: block; }
    .btns { display: flex; flex-wrap: wrap; gap: 10px; margin: 14px 0; }
    .dl-btn {
      display: inline-block;
      padding: 9px 14px;
      border-radius: 8px;
      background: #0b1220;
      border: 1px solid var(--accent);
      color: var(--accent);
      text-decoration: none;
      font-weight: 600;
      font-size: 0.9rem;
    }
    .dl-btn:hover { background: rgba(56, 189, 248, 0.12); }
    video { width: 100%; border-radius: 8px; margin-top: 10px; background: #000; }
    pre {
      background: #0b1220;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 12px;
      overflow-x: auto;
      font-size: 0.84rem;
      max-height: 260px;
    }
    .frames-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
      gap: 12px;
      margin-top: 12px;
    }
    .frame-card {
      background: #0b1220;
      border: 1px solid var(--border);
      border-radius: 8px;
      overflow: hidden;
      font-size: 0.8rem;
    }
    .frame-card img { width: 100%; height: 130px; object-fit: cover; display: block; }
    .frame-meta { padding: 8px 10px; line-height: 1.45; color: var(--muted); }
    .frame-meta b { color: var(--text); }
    @media (max-width: 640px) {
      .grid, .grid-3 { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <div class="container">
    <h1>UAV-PMS — Xử Lý GPS Video Hậu Kỳ</h1>
    <div class="sub">Ghép GPS từ .BIN vào .MP4 hoặc trích xuất lại .JSON, .SRT và Frame ảnh có EXIF GPS từ video đã ghép.</div>

    <div class="tabs">
      <button class="tab-btn active" onclick="switchTab('merge', this)">1. Ghép GPS vào Video (.BIN + .MP4)</button>
      <button class="tab-btn" onclick="switchTab('extract', this)">2. Trích xuất GPS & Frame ảnh từ Video</button>
    </div>

    <!-- TAB 1: GHÉP GPS -->
    <div id="tab-merge" class="tab-panel active">
      <form id="uploadForm" class="card">
        <div class="grid">
          <div>
            <label for="bin_file">1. File Flight Log (.BIN)</label>
            <input id="bin_file" name="bin_file" type="file" accept=".bin,.BIN" required />
          </div>
          <div>
            <label for="mp4_file">2. Video chuyến bay (.MP4)</label>
            <input id="mp4_file" name="mp4_file" type="file" accept=".mp4,.MP4,.mov,.MOV" required />
          </div>
        </div>

        <div class="grid-3">
          <div>
            <label for="step_sec">Chu kỳ nội suy (giây)</label>
            <input id="step_sec" name="step_sec" type="number" step="0.1" min="0.1" value="0.5" />
          </div>
          <div>
            <label for="manual_offset_sec">Bù lệch thời gian (giây)</label>
            <input id="manual_offset_sec" name="manual_offset_sec" type="number" step="0.1" value="0.0" />
          </div>
          <div>
            <label for="camera_tz_offset_hours">Lệch múi giờ camera (giờ)</label>
            <input id="camera_tz_offset_hours" name="camera_tz_offset_hours" type="number" step="0.5" value="0.0" />
          </div>
        </div>

        <div class="checks">
          <label class="check-item">
            <input type="checkbox" name="align_to_log_start" checked />
            Ghép từ đầu log (chế độ test khi 2 file khác ngày/chuyến bay)
          </label>
          <label class="check-item">
            <input type="checkbox" name="creation_is_end_time" />
            creation_time là giờ kết thúc quay
          </label>
        </div>

        <button id="submitBtn" class="primary" type="submit">Xử lý ghép GPS</button>
        <div id="status" class="status"></div>
      </form>

      <div id="resultCard" class="card result">
        <h2 style="margin-top:0; font-size:1.15rem; color:var(--ok);">Ghép GPS hoàn tất</h2>
        <div id="summary" style="font-size:0.92rem; color:var(--muted);"></div>
        <div class="btns">
          <a id="dlJson" class="dl-btn" href="#" target="_blank">Tải .JSON</a>
          <a id="dlSrt" class="dl-btn" href="#" target="_blank">Tải .SRT</a>
          <a id="dlMp4" class="dl-btn" href="#" target="_blank">Tải Video MP4 đã ghép GPS</a>
        </div>
        <video id="videoPreview" controls></video>
        <h3 style="font-size:0.95rem; margin:16px 0 8px;">Xem trước dữ liệu GPS (.JSON)</h3>
        <pre id="jsonPreview"></pre>
      </div>
    </div>

    <!-- TAB 2: TRÍCH XUẤT NGƯỢC TỪ VIDEO ĐÃ GHÉP -->
    <div id="tab-extract" class="tab-panel">
      <form id="extractForm" class="card">
        <div class="grid-3" style="margin-top:0;">
          <div>
            <label for="extract_mp4_file">Video đã có track GPS (.MP4)</label>
            <input id="extract_mp4_file" name="mp4_file" type="file" accept=".mp4,.MP4,.mov,.MOV" required />
          </div>
          <div>
            <label for="frame_interval_sec">Chu kỳ cắt frame ảnh (giây)</label>
            <input id="frame_interval_sec" name="frame_interval_sec" type="number" step="0.5" min="0.5" value="1.0" />
          </div>
          <div>
            <label for="target_time_sec">Cắt tại mốc giây cụ thể (VD: 5.0)</label>
            <input id="target_time_sec" name="target_time_sec" type="number" step="0.1" min="0" placeholder="Để trống nếu cắt đều" />
          </div>
        </div>
        <button id="extractBtn" class="primary" type="submit">Trích xuất .JSON, .SRT &amp; Frame ảnh GPS</button>
        <div id="extractStatus" class="status"></div>
      </form>

      <div id="extractResultCard" class="card result">
        <h2 style="margin-top:0; font-size:1.15rem; color:var(--ok);">Trích xuất hoàn tất</h2>
        <div id="extractSummary" style="font-size:0.92rem; color:var(--muted);"></div>
        <div class="btns">
          <a id="exDlJson" class="dl-btn" href="#" target="_blank">Tải .JSON</a>
          <a id="exDlSrt" class="dl-btn" href="#" target="_blank">Tải .SRT</a>
          <a id="exDlZip" class="dl-btn" href="#" target="_blank">Tải tất cả Frame ảnh có EXIF GPS (.ZIP)</a>
        </div>
        <h3 style="font-size:0.95rem; margin:16px 0 8px;">Danh sách Frame ảnh đã gắn EXIF GPS</h3>
        <div id="framesGrid" class="frames-grid"></div>
      </div>
    </div>
  </div>

  <script>
    function switchTab(name, btn) {
      document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("tab-" + name).classList.add("active");
    }

    // Tab 1: Ghép GPS
    const form = document.getElementById("uploadForm");
    const submitBtn = document.getElementById("submitBtn");
    const statusEl = document.getElementById("status");
    const resultCard = document.getElementById("resultCard");

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      resultCard.classList.remove("show");
      statusEl.className = "status loading";
      statusEl.textContent = "Đang upload và xử lý (.BIN + FFmpeg)... Vui lòng chờ.";
      submitBtn.disabled = true;

      try {
        const res = await fetch("/api/process", { method: "POST", body: new FormData(form) });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "Xử lý thất bại");

        statusEl.className = "status";
        statusEl.style.display = "none";

        document.getElementById("summary").innerHTML =
          `Thời lượng: <b>${data.duration_sec.toFixed(2)}s</b> | ` +
          `Số mốc GPS: <b>${data.valid_points}/${data.total_points}</b> | ` +
          `Bắt đầu (UTC): <b>${data.video_start_utc}</b>`;

        document.getElementById("dlJson").href = data.files.json + "?download=1";
        document.getElementById("dlSrt").href = data.files.srt + "?download=1";
        document.getElementById("dlMp4").href = data.files.mp4 + "?download=1";

        const videoEl = document.getElementById("videoPreview");
        videoEl.src = data.files.mp4;
        videoEl.load();

        document.getElementById("jsonPreview").textContent = JSON.stringify(data.preview_points, null, 2);
        resultCard.classList.add("show");
      } catch (err) {
        statusEl.className = "status error";
        statusEl.textContent = "Lỗi: " + err.message;
      } finally {
        submitBtn.disabled = false;
      }
    });

    // Tab 2: Trích xuất ngược
    const extractForm = document.getElementById("extractForm");
    const extractBtn = document.getElementById("extractBtn");
    const extractStatus = document.getElementById("extractStatus");
    const extractResultCard = document.getElementById("extractResultCard");

    extractForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      extractResultCard.classList.remove("show");
      extractStatus.className = "status loading";
      extractStatus.textContent = "Đang trích xuất .SRT, .JSON và cắt frame ảnh gắn EXIF GPS...";
      extractBtn.disabled = true;

      try {
        const res = await fetch("/api/extract", { method: "POST", body: new FormData(extractForm) });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "Trích xuất thất bại");

        extractStatus.className = "status";
        extractStatus.style.display = "none";

        document.getElementById("extractSummary").innerHTML =
          `Thời lượng: <b>${data.duration_sec.toFixed(2)}s</b> | ` +
          `Số frame có GPS: <b>${data.frames.length}</b> | ` +
          `Tag location: <b>${data.location_tag || "Không có"}</b>`;

        document.getElementById("exDlJson").href = data.files.json + "?download=1";
        document.getElementById("exDlSrt").href = data.files.srt + "?download=1";
        document.getElementById("exDlZip").href = data.files.frames_zip + "?download=1";

        const grid = document.getElementById("framesGrid");
        grid.innerHTML = data.frames.map(fr => `
          <div class="frame-card">
            <a href="${fr.url}" target="_blank"><img src="${fr.url}" alt="${fr.file}" /></a>
            <div class="frame-meta">
              <b>${fr.file}</b><br/>
              Time: ${fr.time_sec}s<br/>
              Lat: ${fr.lat ?? "N/A"}<br/>
              Lon: ${fr.lon ?? "N/A"} | Alt: ${fr.alt ?? "N/A"}m<br/>
              <a href="${fr.url}?download=1" style="color:var(--accent); text-decoration:none; font-weight:600;">Tải ảnh JPG</a>
            </div>
          </div>
        `).join("");

        extractResultCard.classList.add("show");
      } catch (err) {
        extractStatus.className = "status error";
        extractStatus.textContent = "Lỗi: " + err.message;
      } finally {
        extractBtn.disabled = false;
      }
    });
  </script>
</body>
</html>
"""


@app.get("/")
def index():
    return render_template_string(HTML_PAGE)


@app.post("/api/process")
def process_files():
    bin_file = request.files.get("bin_file")
    mp4_file = request.files.get("mp4_file")
    if not bin_file or not bin_file.filename or not mp4_file or not mp4_file.filename:
        return jsonify({"error": "Vui lòng chọn đầy đủ cả file .BIN và .MP4."}), 400

    job_id = uuid.uuid4().hex[:10]
    job_dir = JOBS_DIR / job_id
    input_dir = job_dir / "input"
    output_dir = job_dir / "output"
    input_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    bin_path = input_dir / secure_filename(bin_file.filename)
    mp4_path = input_dir / secure_filename(mp4_file.filename)
    bin_file.save(bin_path)
    mp4_file.save(mp4_path)

    step_sec = float(request.form.get("step_sec", 0.5))
    manual_offset_sec = float(request.form.get("manual_offset_sec", 0.0))
    camera_tz_offset_hours = float(request.form.get("camera_tz_offset_hours", 0.0))
    align_to_log_start = request.form.get("align_to_log_start") == "on"
    creation_is_end_time = request.form.get("creation_is_end_time") == "on"

    try:
        result = build_gps_track_and_merge(
            bin_path=str(bin_path),
            mp4_path=str(mp4_path),
            output_dir=str(output_dir),
            step_sec=step_sec,
            manual_offset_sec=manual_offset_sec,
            camera_tz_offset_hours=camera_tz_offset_hours,
            creation_is_end_time=creation_is_end_time,
            align_to_log_start=align_to_log_start,
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500

    json_data = json.loads(Path(result["json"]).read_text(encoding="utf-8"))
    points = json_data.get("points", [])
    valid_points = sum(1 for p in points if p.get("lat") is not None)

    return jsonify({
        "job_id": job_id,
        "duration_sec": json_data.get("duration_sec", 0.0),
        "video_start_utc": json_data.get("video_start_utc"),
        "total_points": len(points),
        "valid_points": valid_points,
        "preview_points": points[:10],
        "files": {
            "json": f"/files/{job_id}/{Path(result['json']).name}",
            "srt": f"/files/{job_id}/{Path(result['srt']).name}",
            "mp4": f"/files/{job_id}/{Path(result['mp4']).name}",
        },
    })


@app.post("/api/extract")
def extract_from_video():
    mp4_file = request.files.get("mp4_file")
    if not mp4_file or not mp4_file.filename:
        return jsonify({"error": "Vui lòng chọn file video .MP4 đã có track GPS."}), 400

    job_id = uuid.uuid4().hex[:10]
    job_dir = JOBS_DIR / job_id
    input_dir = job_dir / "input"
    output_dir = job_dir / "output"
    input_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    mp4_path = input_dir / secure_filename(mp4_file.filename)
    mp4_file.save(mp4_path)

    frame_interval_sec = float(request.form.get("frame_interval_sec") or 1.0)
    raw_target = (request.form.get("target_time_sec") or "").strip()
    target_time_sec = float(raw_target) if raw_target != "" else None

    try:
        result = extract_gps_and_frames_from_video(
            mp4_path=str(mp4_path),
            output_dir=str(output_dir),
            frame_interval_sec=frame_interval_sec,
            target_time_sec=target_time_sec,
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500

    json_data = json.loads(Path(result["json"]).read_text(encoding="utf-8"))
    frames_with_urls = [
        {**fr, "url": f"/files/{job_id}/frames/{fr['file']}"}
        for fr in result["frames"]
    ]

    return jsonify({
        "job_id": job_id,
        "duration_sec": json_data.get("duration_sec", 0.0),
        "location_tag": json_data.get("location_tag"),
        "frames": frames_with_urls,
        "files": {
            "json": f"/files/{job_id}/{Path(result['json']).name}",
            "srt": f"/files/{job_id}/{Path(result['srt']).name}",
            "frames_zip": f"/files/{job_id}/{Path(result['frames_zip']).name}",
        },
    })


@app.get("/files/<job_id>/<path:filename>")
def serve_output_file(job_id: str, filename: str):
    output_dir = JOBS_DIR / secure_filename(job_id) / "output"
    as_attachment = request.args.get("download") == "1"
    return send_from_directory(output_dir, filename, as_attachment=as_attachment)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
