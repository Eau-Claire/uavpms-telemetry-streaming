import bisect
import json
import re
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
import piexif
from pymavlink import mavutil

GPS_EPOCH_UNIX = 315964800  # 1980-01-06 00:00:00 UTC
GPS_LEAP_SECONDS = 18       # Độ lệch GPS time so với UTC hiện tại


# =========================================================
# BƯỚC 4: ĐỌC FILE .BIN BẰNG PYMAVLINK & TRÍCH XUẤT GPS
# =========================================================
def gps_week_ms_to_unix(gwk: int, gms: int) -> float:
    return GPS_EPOCH_UNIX + (gwk * 7 * 86400) + (gms / 1000.0) - GPS_LEAP_SECONDS


def extract_gps_from_bin(bin_path: str) -> list[dict]:
    mav = mavutil.mavlink_connection(bin_path)
    records = []

    while True:
        msg = mav.recv_match(type=["GPS"], blocking=False)
        if msg is None:
            break

        # Chỉ lấy bản ghi có 3D Fix trở lên và tọa độ hợp lệ
        status = getattr(msg, "Status", 0)
        raw_lat = getattr(msg, "Lat", 0)
        raw_lng = getattr(msg, "Lng", 0)
        if status < 3 or raw_lat == 0 or raw_lng == 0:
            continue

        # Chuẩn hóa về độ (một số log lưu dạng int * 1e7, DataFlash thường đã là float)
        lat = raw_lat / 1e7 if abs(raw_lat) > 180 else float(raw_lat)
        lon = raw_lng / 1e7 if abs(raw_lng) > 180 else float(raw_lng)
        alt = float(getattr(msg, "Alt", 0.0))

        gwk = int(getattr(msg, "GWk", 0))
        gms = int(getattr(msg, "GMS", 0))
        if gwk <= 0:
            continue

        ts = gps_week_ms_to_unix(gwk, gms)
        records.append({
            "timestamp": ts,
            "lat": round(lat, 7),
            "lon": round(lon, 7),
            "alt": round(alt, 2),
            "satellites": int(getattr(msg, "NSats", 0)),
        })

    # Sắp xếp theo thời gian và loại bỏ timestamp trùng lặp
    records.sort(key=lambda r: r["timestamp"])
    deduped = []
    for r in records:
        if not deduped or r["timestamp"] > deduped[-1]["timestamp"]:
            deduped.append(r)

    return deduped


# =========================================================
# BƯỚC 5: ĐỌC METADATA MP4 (FFPROBE) & NỘI SUY TỌA ĐỘ
# =========================================================
def read_mp4_metadata(mp4_path: str) -> dict:
    cmd = [
        "ffprobe",
        "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        mp4_path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    info = json.loads(res.stdout)

    fmt = info.get("format", {})
    duration = float(fmt.get("duration", 0.0))

    tags = fmt.get("tags", {})
    creation_str = tags.get("creation_time")
    if not creation_str:
        for stream in info.get("streams", []):
            creation_str = stream.get("tags", {}).get("creation_time")
            if creation_str:
                break

    if not creation_str:
        raise ValueError("Không tìm thấy creation_time trong metadata MP4.")

    dt = datetime.fromisoformat(creation_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    return {
        "duration_sec": duration,
        "creation_unix": dt.timestamp(),
        "creation_iso": dt.isoformat(),
    }


def interpolate_gps(
    gps_records: list[dict],
    timestamps: list[float],
    target_ts: float,
    max_gap_sec: float = 5.0,
) -> Optional[dict]:
    if not gps_records:
        return None

    idx = bisect.bisect_left(timestamps, target_ts)

    if idx == 0:
        if abs(timestamps[0] - target_ts) <= max_gap_sec:
            return gps_records[0]
        return None
    if idx >= len(timestamps):
        if abs(target_ts - timestamps[-1]) <= max_gap_sec:
            return gps_records[-1]
        return None

    t0, t1 = timestamps[idx - 1], timestamps[idx]
    if (t1 - t0) > max_gap_sec:
        return None

    ratio = (target_ts - t0) / (t1 - t0)
    p0, p1 = gps_records[idx - 1], gps_records[idx]

    return {
        "lat": round(p0["lat"] + (p1["lat"] - p0["lat"]) * ratio, 7),
        "lon": round(p0["lon"] + (p1["lon"] - p0["lon"]) * ratio, 7),
        "alt": round(p0["alt"] + (p1["alt"] - p0["alt"]) * ratio, 2),
    }


# =========================================================
# BƯỚC 6: XUẤT .JSON, .SRT VÀ GHÉP VÀO .MP4 BẰNG FFMPEG
# =========================================================
def format_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def build_gps_track_and_merge(
    bin_path: str,
    mp4_path: str,
    output_dir: str,
    step_sec: float = 1.0,
    manual_offset_sec: float = 0.0,
    camera_tz_offset_hours: float = 0.0,
    creation_is_end_time: bool = False,
    align_to_log_start: bool = False,
) -> dict:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = Path(mp4_path).stem

    # 1. Đọc BIN & MP4 metadata
    gps_records = extract_gps_from_bin(bin_path)
    if not gps_records:
        raise RuntimeError("Không có bản ghi GPS hợp lệ (3D Fix) trong file .BIN.")
    timestamps = [r["timestamp"] for r in gps_records]

    meta = read_mp4_metadata(mp4_path)
    duration = meta["duration_sec"]

    # Tính thời điểm bắt đầu video theo chuẩn UTC Unix timestamp
    if align_to_log_start:
        # Chế độ test/demo: ép giây 0 của video khớp với điểm GPS đầu tiên trong .BIN
        video_start_ts = gps_records[0]["timestamp"] + manual_offset_sec
    else:
        video_start_ts = meta["creation_unix"] - (camera_tz_offset_hours * 3600.0)
        if creation_is_end_time:
            video_start_ts -= duration
        video_start_ts += manual_offset_sec

    # 2. Nội suy theo từng mốc thời gian của video
    track_points = []
    srt_blocks = []
    t = 0.0
    sub_idx = 1

    while t < duration:
        next_t = min(t + step_sec, duration)
        pos = interpolate_gps(gps_records, timestamps, video_start_ts + t)

        point = {
            "video_time_sec": round(t, 2),
            "timestamp_utc": round(video_start_ts + t, 3),
            "lat": pos["lat"] if pos else None,
            "lon": pos["lon"] if pos else None,
            "alt": pos["alt"] if pos else None,
        }
        track_points.append(point)

        text = (
            f"Lat: {pos['lat']:.7f} | Lon: {pos['lon']:.7f} | Alt: {pos['alt']:.1f}m"
            if pos else "GPS: No Fix"
        )
        srt_blocks.append(
            f"{sub_idx}\n"
            f"{format_srt_time(t)} --> {format_srt_time(next_t)}\n"
            f"{text}\n"
        )
        sub_idx += 1
        t += step_sec

    # 3. Xuất file .json & .srt
    json_path = out / f"{stem}_gps.json"
    srt_path = out / f"{stem}_gps.srt"
    merged_mp4_path = out / f"{stem}_with_gps.mp4"

    json_payload = {
        "video_file": Path(mp4_path).name,
        "bin_file": Path(bin_path).name,
        "duration_sec": duration,
        "video_start_utc": datetime.fromtimestamp(video_start_ts, tz=timezone.utc).isoformat(),
        "step_sec": step_sec,
        "points": track_points,
    }
    json_path.write_text(json.dumps(json_payload, indent=2), encoding="utf-8")
    srt_path.write_text("\n".join(srt_blocks), encoding="utf-8")

    # 4. Ghép SRT vào MP4 không re-encode video (rất nhanh) và ghi metadata ISO-6709
    first_valid = next(
        (p for p in track_points if p["lat"] is not None and p["lon"] is not None),
        gps_records[0],
    )
    alt_val = first_valid["alt"] if first_valid["alt"] is not None else 0.0
    iso6709_location = f"{first_valid['lat']:+.7f}{first_valid['lon']:+.7f}{alt_val:+.2f}/"

    ffmpeg_cmd = [
        "ffmpeg", "-y",
        "-i", mp4_path,
        "-i", str(srt_path),
        "-map_metadata", "0",
        "-c:v", "copy",
        "-c:a", "copy",
        "-c:s", "mov_text",
        "-metadata:s:s:0", "language=eng",
        "-metadata", f"location={iso6709_location}",
        str(merged_mp4_path),
    ]
    subprocess.run(ffmpeg_cmd, check=True)

    return {
        "json": str(json_path),
        "srt": str(srt_path),
        "mp4": str(merged_mp4_path),
    }


# =========================================================
# TRÍCH XUẤT NGƯỢC .SRT, .JSON VÀ FRAME ẢNH CÓ GPS TỪ MP4
# =========================================================
_SRT_TIME_RE = re.compile(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})")
_SRT_GPS_RE = re.compile(
    r"Lat:\s*([+-]?\d+(?:\.\d+)?)\s*\|\s*Lon:\s*([+-]?\d+(?:\.\d+)?)\s*\|\s*Alt:\s*([+-]?\d+(?:\.\d+)?)m?",
    re.IGNORECASE,
)


def parse_srt_time(time_str: str) -> float:
    m = _SRT_TIME_RE.search(time_str.strip())
    if not m:
        return 0.0
    h, mn, s, ms = map(int, m.groups())
    return h * 3600.0 + mn * 60.0 + s + ms / 1000.0


def parse_srt_file(srt_path: Path) -> list[dict]:
    content = srt_path.read_text(encoding="utf-8", errors="replace").strip()
    if not content:
        return []

    blocks = re.split(r"\r?\n\s*\r?\n", content)
    entries = []
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if len(lines) < 2:
            continue

        time_line_idx = 1 if "-->" in lines[1] else 0
        if "-->" not in lines[time_line_idx]:
            continue

        start_str, end_str = lines[time_line_idx].split("-->", 1)
        start_sec = round(parse_srt_time(start_str), 3)
        end_sec = round(parse_srt_time(end_str), 3)
        text = " ".join(lines[time_line_idx + 1:])

        gps_match = _SRT_GPS_RE.search(text)
        lat = float(gps_match.group(1)) if gps_match else None
        lon = float(gps_match.group(2)) if gps_match else None
        alt = float(gps_match.group(3)) if gps_match else None

        entries.append({
            "start_sec": start_sec,
            "end_sec": end_sec,
            "lat": lat,
            "lon": lon,
            "alt": alt,
            "raw_text": text,
        })
    return entries


def _deg_to_dms_rational(deg: float) -> tuple:
    abs_deg = abs(deg)
    d = int(abs_deg)
    m_float = (abs_deg - d) * 60.0
    m = int(m_float)
    s = round((m_float - m) * 60.0 * 10000)
    return ((d, 1), (m, 1), (s, 10000))


def embed_gps_exif(jpg_path: Path, lat: float, lon: float, alt: float) -> None:
    """Gắn tọa độ GPS (Lat, Lon, Alt) trực tiếp vào EXIF của file ảnh JPG."""
    gps_ifd = {
        piexif.GPSIFD.GPSVersionID: (2, 3, 0, 0),
        piexif.GPSIFD.GPSLatitudeRef: b"N" if lat >= 0 else b"S",
        piexif.GPSIFD.GPSLatitude: _deg_to_dms_rational(lat),
        piexif.GPSIFD.GPSLongitudeRef: b"E" if lon >= 0 else b"W",
        piexif.GPSIFD.GPSLongitude: _deg_to_dms_rational(lon),
        piexif.GPSIFD.GPSAltitudeRef: 0 if alt >= 0 else 1,
        piexif.GPSIFD.GPSAltitude: (int(round(abs(alt) * 100)), 100),
    }
    exif_bytes = piexif.dump({"GPS": gps_ifd})
    piexif.insert(exif_bytes, str(jpg_path))


def extract_gps_and_frames_from_video(
    mp4_path: str,
    output_dir: str,
    frame_interval_sec: float = 1.0,
    target_time_sec: Optional[float] = None,
) -> dict:
    """Từ video MP4 đã nhúng GPS: trích xuất .srt, .json và các frame ảnh .jpg có EXIF GPS."""
    out = Path(output_dir)
    frames_dir = out / "frames"
    out.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(mp4_path).stem

    # 1. Kiểm tra stream phụ đề & metadata bằng ffprobe
    probe_cmd = [
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", mp4_path,
    ]
    probe_res = subprocess.run(probe_cmd, capture_output=True, text=True, check=True)
    info = json.loads(probe_res.stdout)

    sub_streams = [s for s in info.get("streams", []) if s.get("codec_type") == "subtitle"]
    if not sub_streams:
        raise RuntimeError("Video này không có track phụ đề GPS (subtitle stream).")

    fmt = info.get("format", {})
    duration = float(fmt.get("duration", 0.0))
    location_tag = fmt.get("tags", {}).get("location")

    # 2. Trích xuất track phụ đề ra file .srt
    srt_path = out / f"{stem}_extracted.srt"
    subprocess.run(
        ["ffmpeg", "-y", "-i", mp4_path, "-map", "0:s:0", "-c:s", "srt", str(srt_path)],
        check=True,
        capture_output=True,
    )

    # 3. Parse .srt thành danh sách GPS
    points = parse_srt_file(srt_path)

    def find_gps_at(t_sec: float) -> Optional[dict]:
        for p in points:
            if p["start_sec"] <= t_sec <= p["end_sec"] and p["lat"] is not None:
                return p
        return None

    # 4. Trích xuất frame ảnh JPG tại các mốc có GPS và gắn EXIF GPS
    extracted_frames = []
    step = max(0.1, float(frame_interval_sec))

    if target_time_sec is not None:
        if target_time_sec < 0 or target_time_sec > duration:
            raise ValueError(f"Mốc giây ({target_time_sec}s) nằm ngoài thời lượng video (0 - {duration:.2f}s).")
        target_times = [float(target_time_sec)]
    else:
        target_times = []
        t = 0.0
        while t < duration:
            target_times.append(t)
            t += step

    for idx, t in enumerate(target_times, start=1):
        gps = find_gps_at(t)
        if gps is None and target_time_sec is None:
            continue

        frame_name = f"frame_{idx:04d}_{t:.2f}s.jpg"
        frame_path = frames_dir / frame_name

        if gps is not None:
            alt_disp = gps["alt"] if gps["alt"] is not None else 0.0
            overlay_text = f"Lat {gps['lat']:.7f} | Lon {gps['lon']:.7f} | Alt {alt_disp:.1f}m | {t:.2f}s"
        else:
            overlay_text = f"GPS No Fix | {t:.2f}s"

        # Escape ký tự ':' cho bộ lọc drawtext của FFmpeg (hỗ trợ cả Windows & Linux Docker)
        safe_text = overlay_text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
        font_candidates = [
            "C:/Windows/Fonts/arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
        font_path = next((p for p in font_candidates if Path(p).exists()), None)
        font_opt = f"fontfile='{font_path.replace(':', '\\:')}':" if font_path else ""
        drawtext_filter = (
            f"drawtext={font_opt}text='{safe_text}':"
            "fontcolor=white:fontsize=24:"
            "box=1:boxcolor=black@0.65:boxborderw=10:"
            "x=(w-text_w)/2:y=h-th-24"
        )

        subprocess.run(
            [
                "ffmpeg", "-y",
                "-ss", f"{t:.3f}",
                "-i", mp4_path,
                "-vf", drawtext_filter,
                "-frames:v", "1",
                "-update", "1",
                "-q:v", "2",
                str(frame_path),
            ],
            check=True,
            capture_output=True,
        )
        if frame_path.exists():
            lat = gps["lat"] if gps else None
            lon = gps["lon"] if gps else None
            alt_val = (gps["alt"] if gps and gps["alt"] is not None else 0.0) if gps else None
            if lat is not None and lon is not None:
                embed_gps_exif(frame_path, lat, lon, alt_val)
            extracted_frames.append({
                "file": frame_name,
                "time_sec": round(t, 2),
                "lat": lat,
                "lon": lon,
                "alt": alt_val,
            })

    # 5. Đóng gói các frame thành file .zip để tải nhanh trên Web
    zip_path = out / f"{stem}_frames.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for fr in extracted_frames:
            zf.write(frames_dir / fr["file"], arcname=fr["file"])

    # 6. Lưu file .json tổng hợp
    json_path = out / f"{stem}_extracted.json"
    json_payload = {
        "video_file": Path(mp4_path).name,
        "duration_sec": duration,
        "location_tag": location_tag,
        "frame_interval_sec": step,
        "points": points,
        "frames": extracted_frames,
    }
    json_path.write_text(json.dumps(json_payload, indent=2), encoding="utf-8")

    return {
        "json": str(json_path),
        "srt": str(srt_path),
        "frames_zip": str(zip_path),
        "frames_dir": str(frames_dir),
        "frames": extracted_frames,
    }


if __name__ == "__main__":
    result = build_gps_track_and_merge(
        bin_path=r"d:\UAV_GPS_PROCESSING\Input\2026-09-16 15-26-21.bin",
        mp4_path=r"d:\UAV_GPS_PROCESSING\Input\test.mp4",
        output_dir=r"d:\UAV_GPS_PROCESSING\Output",
        step_sec=0.5,
        manual_offset_sec=0.0,
        camera_tz_offset_hours=0.0,
        creation_is_end_time=False,
        align_to_log_start=True,
    )
    print("Hoàn tất:", result)