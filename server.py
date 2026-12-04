from datetime import datetime
from datetime import time as datetime_time
from collections import defaultdict, deque
from email.message import EmailMessage
from email.utils import formataddr
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import smtplib
import ssl
import threading
import time
import unicodedata
from urllib.parse import parse_qs, quote, unquote, urlsplit


ROOT = Path(__file__).resolve().parent
UPLOAD_ROOT = ROOT / "nop_bai"
EMAIL_SCHEDULES_FILE = ROOT / "email_schedules.json"
LEGACY_SCHEDULES_FILE = ROOT / "push_schedules.json"
MAX_UPLOAD_SIZE = 25 * 1024 * 1024
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
SAFE_STORED_NAME = re.compile(r"^lan-[0-9]{4}-[A-Za-z0-9._%\-]{1,220}$")
EMAIL_PATTERN = re.compile(r"^[^@\s]{1,120}@[^@\s]{1,190}\.[^@\s]{2,}$")
EMAIL_SCHEDULE_LOCK = threading.Lock()
EMAIL_RATE_LOCK = threading.Lock()
EMAIL_SEND_WINDOW_SECONDS = 60 * 60
EMAIL_SEND_LIMIT_PER_IP = 30
EMAIL_SEND_LIMIT_PER_RECIPIENT = 10
EMAIL_SEND_TIMES_BY_IP = defaultdict(deque)
EMAIL_SEND_TIMES_BY_RECIPIENT = defaultdict(deque)
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM_EMAIL = os.environ.get("SMTP_FROM_EMAIL", SMTP_USERNAME)
SMTP_FROM_NAME = os.environ.get("SMTP_FROM_NAME", "Quản lý bài tập nhóm")
SMTP_USE_SSL = os.environ.get("SMTP_USE_SSL", "").lower() in ("1", "true", "yes")


def read_json_file(path, default):
    try:
        with path.open("r", encoding="utf-8") as file_stream:
            return json.load(file_stream)
    except FileNotFoundError:
        return default
    except (OSError, json.JSONDecodeError) as error:
        print("Không đọc được dữ liệu email %s: %s" % (path.name, error))
        return default


def write_json_file(path, value):
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    with temporary_path.open("w", encoding="utf-8") as file_stream:
        json.dump(value, file_stream, ensure_ascii=False)
    try:
        os.chmod(temporary_path, 0o600)
    except OSError as error:
        print("Không thể giới hạn quyền file email %s: %s" % (path.name, error))
    temporary_path.replace(path)


def email_is_configured():
    return bool(
        SMTP_HOST
        and 1 <= SMTP_PORT <= 65535
        and EMAIL_PATTERN.fullmatch(SMTP_FROM_EMAIL)
        and "\r" not in SMTP_FROM_NAME
        and "\n" not in SMTP_FROM_NAME
        and SMTP_USERNAME
        and SMTP_PASSWORD
    )


def request_is_same_origin(handler):
    origin = handler.headers.get("Origin", "")
    parsed_origin = urlsplit(origin)
    if parsed_origin.scheme not in ("http", "https") or not parsed_origin.netloc:
        return False
    return hmac.compare_digest(
        parsed_origin.netloc.lower(),
        handler.headers.get("Host", "").lower(),
    )


def allow_email_send(client_ip, email, now=None):
    current_time = time.time() if now is None else now
    cutoff = current_time - EMAIL_SEND_WINDOW_SECONDS
    with EMAIL_RATE_LOCK:
        for key, limit, buckets in (
            (client_ip, EMAIL_SEND_LIMIT_PER_IP, EMAIL_SEND_TIMES_BY_IP),
            (email.lower(), EMAIL_SEND_LIMIT_PER_RECIPIENT, EMAIL_SEND_TIMES_BY_RECIPIENT),
        ):
            expired_keys = [
                bucket_key
                for bucket_key, timestamps in buckets.items()
                if not timestamps or timestamps[-1] <= cutoff
            ]
            for bucket_key in expired_keys:
                del buckets[bucket_key]
            timestamps = buckets[key]
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()
            if len(timestamps) >= limit:
                return False
        EMAIL_SEND_TIMES_BY_IP[client_ip].append(current_time)
        EMAIL_SEND_TIMES_BY_RECIPIENT[email.lower()].append(current_time)
    return True


def send_email(email, title, body):
    if not email_is_configured():
        raise RuntimeError("Máy chủ chưa cấu hình SMTP để gửi email.")
    message = EmailMessage()
    message["From"] = formataddr((SMTP_FROM_NAME, SMTP_FROM_EMAIL))
    message["To"] = email
    message["Subject"] = title
    message.set_content(body)
    try:
        if SMTP_USE_SSL:
            with smtplib.SMTP_SSL(
                SMTP_HOST,
                SMTP_PORT,
                timeout=20,
                context=ssl.create_default_context(),
            ) as smtp:
                smtp.login(SMTP_USERNAME, SMTP_PASSWORD)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as smtp:
                smtp.ehlo()
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
                smtp.login(SMTP_USERNAME, SMTP_PASSWORD)
                smtp.send_message(message)
    except (OSError, smtplib.SMTPException) as error:
        print("Không gửi được email tới %s: %s" % (email, error))
        raise RuntimeError("Máy chủ email từ chối hoặc không gửi được thư.") from error
    return True


def read_email_schedules():
    if EMAIL_SCHEDULES_FILE.exists():
        return read_json_file(EMAIL_SCHEDULES_FILE, [])
    return read_json_file(LEGACY_SCHEDULES_FILE, [])


def mark_email_reminder_sent(task_id, deadline_at, key):
    with EMAIL_SCHEDULE_LOCK:
        schedules = read_email_schedules()
        for schedule in schedules:
            if (
                schedule.get("id") == task_id
                and schedule.get("deadline_at") == deadline_at
            ):
                sent = schedule.setdefault("sent", [])
                if key not in sent:
                    sent.append(key)
        write_json_file(EMAIL_SCHEDULES_FILE, schedules)


def run_notification_scheduler():
    while True:
        time.sleep(30)
        if not email_is_configured():
            continue
        now = datetime.now().astimezone()
        with EMAIL_SCHEDULE_LOCK:
            schedules = read_email_schedules()
            due_notifications = []
            for schedule in schedules:
                if not isinstance(schedule, dict) or schedule.get("completed"):
                    continue
                email = str(schedule.get("email", "")).lower()
                if not EMAIL_PATTERN.fullmatch(email):
                    continue
                try:
                    deadline_text = str(schedule["deadline_at"])
                    if deadline_text.endswith("Z"):
                        deadline_text = deadline_text[:-1] + "+00:00"
                    deadline_at = datetime.fromisoformat(deadline_text)
                except (KeyError, TypeError, ValueError):
                    continue
                sent = schedule.setdefault("sent", [])
                if not isinstance(sent, list):
                    sent = schedule["sent"] = []
                reminder_key = schedule.get("id", "") + ":" + schedule.get("deadline_at", "")
                for event, trigger_at, title, phrase in (
                    ("tomorrow", deadline_at.timestamp() - 24 * 60 * 60, "Còn 1 ngày đến hạn", "còn 1 ngày đến hạn"),
                    ("due", deadline_at.timestamp(), "Đã đến hạn nộp bài", "đã đến hạn và chưa nộp đúng hạn"),
                ):
                    key = reminder_key + ":" + event
                    if event == "tomorrow" and now.timestamp() >= deadline_at.timestamp():
                        continue
                    if key + ":email" not in sent and now.timestamp() >= trigger_at:
                        due_notifications.append((
                            email,
                            title,
                            "%s — %s %s." % (
                                schedule.get("task_name", "Công việc"),
                                schedule.get("owner", "Thành viên"),
                                phrase,
                            ),
                            schedule["id"],
                            schedule["deadline_at"],
                            key,
                        ))
        for email, title, body, task_id, deadline_at, key in due_notifications:
            try:
                send_email(email, title, body)
                mark_email_reminder_sent(
                    task_id,
                    deadline_at,
                    key + ":email",
                )
            except RuntimeError as error:
                print("Không gửi được email nhắc tới %s: %s" % (email, error))


def send_json(handler, status, value):
    body = json.dumps(value, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def parse_deadline(deadline, deadline_time=""):
    try:
        deadline_date = datetime.strptime(deadline, "%Y-%m-%d").date()
        due_time = (
            datetime.strptime(deadline_time, "%H:%M").time()
            if deadline_time
            else datetime_time(23, 59)
        )
    except ValueError as error:
        raise ValueError("Ngày hoặc giờ hạn nộp không hợp lệ.") from error
    return datetime.combine(deadline_date, due_time).astimezone()


def get_storage_directory(task_id, owner):
    if not SAFE_ID.fullmatch(task_id) or not owner.strip() or len(owner) > 80:
        raise ValueError("Thông tin công việc hoặc thành viên không hợp lệ.")
    owner_name = unicodedata.normalize("NFKC", owner.strip())
    owner_folder = "".join(
        character if character.isalnum() or character in "-_" else "_"
        for character in owner_name
    ).strip("_")[:60]
    owner_folder = owner_folder or "thanh_vien"
    owner_key = sha256(owner.strip().casefold().encode("utf-8")).hexdigest()[:8]
    directory = (UPLOAD_ROOT / (owner_folder + "-" + owner_key) / task_id).resolve()
    if not directory.is_relative_to(UPLOAD_ROOT.resolve()):
        raise ValueError("Đường dẫn lưu bài không hợp lệ.")
    return directory


def get_pending_marker(directory, stored_name):
    return directory / (".pending-" + stored_name)


def get_submissions(directory, deadline, deadline_time=""):
    deadline_at = parse_deadline(deadline, deadline_time)
    files = []
    for path in directory.iterdir():
        if path.is_symlink() or not path.is_file() or not SAFE_STORED_NAME.fullmatch(path.name):
            continue
        prefix, original_name = path.name.split("-", 2)[1:]
        submitted_at = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
        files.append({
            "attempt": int(prefix),
            "stored_name": path.name,
            "original_name": unquote(original_name),
            "submitted_at": submitted_at.isoformat(timespec="seconds"),
            "late": submitted_at > deadline_at,
            "size": path.stat().st_size,
            "saved": not get_pending_marker(directory, path.name).is_file(),
        })
    files.sort(key=lambda item: item["attempt"])
    return files


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "BaiTapNhomLocal/1.0"

    def log_message(self, format_string, *args):
        print("%s - %s" % (self.address_string(), format_string % args))

    def do_GET(self):
        parsed_url = urlsplit(self.path)
        if parsed_url.path == "/api/health":
            send_json(self, 200, {"ok": True})
            return

        if parsed_url.path == "/api/notifications/config":
            send_json(self, 200, {
                "enabled": email_is_configured(),
            })
            return

        if parsed_url.path == "/api/submissions":
            query = parse_qs(parsed_url.query)
            task_id = query.get("task_id", [""])[0]
            owner = query.get("owner", [""])[0]
            deadline = query.get("deadline", [""])[0]
            deadline_time = query.get("deadline_time", [""])[0]
            try:
                parse_deadline(deadline, deadline_time)
                directory = get_storage_directory(task_id, owner)
                files = (
                    get_submissions(directory, deadline, deadline_time)
                    if directory.exists()
                    else []
                )
            except ValueError as error:
                send_json(self, 400, {"error": str(error)})
                return
            send_json(self, 200, {"files": files})
            return

        if parsed_url.path == "/api/file":
            query = parse_qs(parsed_url.query)
            task_id = query.get("task_id", [""])[0]
            owner = query.get("owner", [""])[0]
            stored_name = query.get("file", [""])[0]
            try:
                directory = get_storage_directory(task_id, owner)
            except ValueError as error:
                send_json(self, 400, {"error": str(error)})
                return
            if not SAFE_STORED_NAME.fullmatch(stored_name):
                send_json(self, 400, {"error": "Tên file không hợp lệ."})
                return
            file_path = (directory / stored_name).resolve()
            if not file_path.is_relative_to(directory) or not file_path.is_file():
                send_json(self, 404, {"error": "Không tìm thấy file."})
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header(
                "Content-Disposition",
                "attachment; filename*=UTF-8''" + quote(
                    unquote(stored_name.split("-", 2)[-1]),
                    safe="",
                ),
            )
            self.send_header("Content-Length", str(file_path.stat().st_size))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            with file_path.open("rb") as file_stream:
                shutil.copyfileobj(file_stream, self.wfile)
            return

        static_files = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/index.html": ("index.html", "text/html; charset=utf-8"),
            "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json; charset=utf-8"),
        }
        if parsed_url.path in static_files:
            file_name, content_type = static_files[parsed_url.path]
            page_path = ROOT / file_name
            body = page_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
            return

        send_json(self, 404, {"error": "Không tìm thấy trang."})

    def do_POST(self):
        path = urlsplit(self.path).path
        notification_paths = ("/api/notifications/send", "/api/notifications/schedules")
        if path in notification_paths:
            if not request_is_same_origin(self):
                send_json(self, 403, {"error": "Chỉ nhận yêu cầu gửi email từ trang web này."})
                return
            if not email_is_configured():
                send_json(self, 503, {"error": "Máy chủ chưa cấu hình SMTP để gửi email."})
                return
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                send_json(self, 400, {"error": "Kích thước dữ liệu không hợp lệ."})
                return
            if content_length <= 0 or content_length > 256 * 1024:
                send_json(self, 413, {"error": "Dữ liệu thông báo vượt quá giới hạn."})
                return
            try:
                payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                send_json(self, 400, {"error": "Dữ liệu JSON không hợp lệ."})
                return
            if not isinstance(payload, dict):
                send_json(self, 400, {"error": "Dữ liệu email phải là một đối tượng JSON."})
                return

            if path == "/api/notifications/send":
                email = str(payload.get("email", "")).strip().lower()
                title = str(payload.get("title", "")).strip()
                body = str(payload.get("body", "")).strip()
                task_id = str(payload.get("task_id", ""))
                if (
                    not EMAIL_PATTERN.fullmatch(email)
                    or not SAFE_ID.fullmatch(task_id)
                    or not title
                    or not body
                    or "\r" in title
                    or "\n" in title
                    or len(title) > 120
                    or len(body) > 1000
                ):
                    send_json(self, 400, {"error": "Email hoặc nội dung thông báo không hợp lệ."})
                    return
                with EMAIL_SCHEDULE_LOCK:
                    has_recipient_schedule = any(
                        isinstance(schedule, dict)
                        and schedule.get("id") == task_id
                        and schedule.get("email") == email
                        for schedule in read_email_schedules()
                    )
                if not has_recipient_schedule:
                    send_json(self, 404, {
                        "error": "Không tìm thấy email thành viên trong lịch công việc đã đồng bộ."
                    })
                    return
                if not allow_email_send(self.client_address[0], email):
                    send_json(self, 429, {
                        "error": "Đã gửi quá nhiều email gần đây. Vui lòng thử lại sau."
                    })
                    return
                try:
                    send_email(email, title, body)
                except RuntimeError as error:
                    send_json(self, 502, {"error": str(error)})
                    return
                send_json(self, 200, {"ok": True, "email_sent": True})
                return

            schedules = payload.get("schedules")
            if not isinstance(schedules, list) or len(schedules) > 1000:
                send_json(self, 400, {"error": "Danh sách lịch nhắc không hợp lệ."})
                return
            clean_schedules = []
            for schedule in schedules:
                if not isinstance(schedule, dict):
                    send_json(self, 400, {"error": "Một lịch nhắc không hợp lệ."})
                    return
                task_id = str(schedule.get("id", ""))
                email = str(schedule.get("email", "")).strip().lower()
                try:
                    deadline_text = str(schedule.get("deadline_at", ""))
                    if deadline_text.endswith("Z"):
                        deadline_text = deadline_text[:-1] + "+00:00"
                    deadline_at = datetime.fromisoformat(deadline_text)
                except ValueError:
                    send_json(self, 400, {"error": "Thời hạn trong lịch nhắc không hợp lệ."})
                    return
                if (
                    not SAFE_ID.fullmatch(task_id)
                    or not EMAIL_PATTERN.fullmatch(email)
                    or deadline_at.tzinfo is None
                    or len(str(schedule.get("task_name", ""))) > 120
                    or len(str(schedule.get("owner", ""))) > 80
                ):
                    send_json(self, 400, {"error": "Thông tin người nhận/lịch nhắc không hợp lệ."})
                    return
                clean_schedules.append({
                    "id": task_id,
                    "email": email,
                    "task_name": str(schedule.get("task_name", "Công việc")),
                    "owner": str(schedule.get("owner", "Thành viên")),
                    "deadline_at": deadline_at.isoformat(),
                    "completed": schedule.get("completed") is True
                    or schedule.get("has_on_time_submission") is True,
                })
            with EMAIL_SCHEDULE_LOCK:
                previous = read_email_schedules()
                previous_by_key = {
                    (item.get("id"), item.get("deadline_at")): item
                    for item in previous
                    if isinstance(item, dict)
                }
                for schedule in clean_schedules:
                    previous_item = previous_by_key.get((schedule["id"], schedule["deadline_at"]))
                    schedule["sent"] = previous_item.get("sent", []) if previous_item else []
                write_json_file(EMAIL_SCHEDULES_FILE, clean_schedules)
            send_json(self, 200, {"ok": True, "schedules": len(clean_schedules)})
            return

        if path != "/api/upload":
            send_json(self, 404, {"error": "Không tìm thấy chức năng nộp bài."})
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            send_json(self, 400, {"error": "Kích thước file không hợp lệ."})
            return
        if content_length <= 0 or content_length > MAX_UPLOAD_SIZE:
            send_json(self, 413, {"error": "File phải nhỏ hơn hoặc bằng 25 MB."})
            return

        task_id = self.headers.get("X-Task-Id", "")
        owner = unquote(self.headers.get("X-Owner", ""))
        original_name = unquote(self.headers.get("X-File-Name", ""))
        deadline = self.headers.get("X-Deadline", "")
        deadline_time = self.headers.get("X-Deadline-Time", "")
        requested_attempt = self.headers.get("X-Attempt", "")
        if requested_attempt and (
            not requested_attempt.isdecimal()
            or not 1 <= int(requested_attempt) <= 9999
        ):
            send_json(self, 400, {"error": "Lượt nộp không hợp lệ."})
            return
        try:
            deadline_at = parse_deadline(deadline, deadline_time)
            directory = get_storage_directory(task_id, owner)
        except ValueError as error:
            send_json(self, 400, {"error": str(error)})
            return

        safe_name = original_name.replace("\\", "/").rsplit("/", 1)[-1]
        safe_name = "".join(
            character for character in safe_name
            if character.isalnum() or character in "._- "
        ).strip(" .")
        if not safe_name or len(safe_name) > 180:
            send_json(self, 400, {"error": "Tên file không hợp lệ hoặc quá dài."})
            return
        encoded_name = quote(safe_name, safe="._-")
        if len(encoded_name) > 220:
            send_json(self, 400, {"error": "Tên file sau khi mã hóa quá dài."})
            return

        try:
            directory.mkdir(parents=True, exist_ok=True)
            current_submissions = get_submissions(directory, deadline, deadline_time)
            next_file_attempt = max(
                (submission["attempt"] for submission in current_submissions),
                default=0,
            ) + 1
            attempt = int(requested_attempt) if requested_attempt else next_file_attempt
            if attempt < next_file_attempt:
                send_json(self, 409, {"error": "Lượt nộp này đã được sử dụng. Hãy tải lại trang."})
                return
            stored_name = "lan-%04d-%s" % (
                attempt,
                encoded_name,
            )
            file_path = directory / stored_name
            with file_path.open("xb") as file_stream:
                remaining = content_length
                while remaining > 0:
                    chunk = self.rfile.read(min(64 * 1024, remaining))
                    if not chunk:
                        raise OSError("Kết nối bị ngắt giữa lúc tải file.")
                    file_stream.write(chunk)
                    remaining -= len(chunk)
            pending_marker = get_pending_marker(directory, stored_name)
            with pending_marker.open("xb"):
                pass
            submitted_at = datetime.now().astimezone()
            result = {
                "attempt": attempt,
                "stored_name": stored_name,
                "original_name": safe_name,
                "submitted_at": submitted_at.isoformat(timespec="seconds"),
                "late": submitted_at > deadline_at,
                "size": content_length,
                "saved": False,
            }
        except OSError as error:
            if "file_path" in locals() and file_path.exists():
                try:
                    file_path.unlink()
                except OSError as cleanup_error:
                    print("Không thể dọn file tải lên chưa hoàn tất: %s" % cleanup_error)
            if "pending_marker" in locals() and pending_marker.exists():
                try:
                    pending_marker.unlink()
                except OSError as cleanup_error:
                    print("Không thể dọn trạng thái file tải lên: %s" % cleanup_error)
            print("Không thể lưu file bài nộp: %s" % error)
            send_json(self, 500, {"error": "Không lưu được file vào thư mục nộp bài."})
            return

        send_json(self, 201, result)

    def do_DELETE(self):
        parsed_url = urlsplit(self.path)
        if parsed_url.path != "/api/submission":
            send_json(self, 404, {"error": "Không tìm thấy chức năng xóa bài nộp."})
            return

        query = parse_qs(parsed_url.query)
        task_id = query.get("task_id", [""])[0]
        owner = query.get("owner", [""])[0]
        stored_name = query.get("file", [""])[0]
        try:
            directory = get_storage_directory(task_id, owner)
        except ValueError as error:
            send_json(self, 400, {"error": str(error)})
            return
        if not SAFE_STORED_NAME.fullmatch(stored_name):
            send_json(self, 400, {"error": "Tên file không hợp lệ."})
            return

        file_path = directory / stored_name
        if file_path.is_symlink():
            send_json(self, 400, {"error": "Không thể xóa đường dẫn file không hợp lệ."})
            return
        resolved_path = file_path.resolve()
        if not resolved_path.is_relative_to(directory) or not resolved_path.is_file():
            send_json(self, 404, {"error": "Không tìm thấy file bài nộp."})
            return
        pending_marker = get_pending_marker(directory, stored_name)
        if pending_marker.is_symlink() or not pending_marker.is_file():
            send_json(self, 409, {"error": "File đã được lưu cố định và không thể xóa."})
            return
        try:
            resolved_path.unlink()
            pending_marker.unlink()
        except OSError as error:
            print("Không thể xóa file bài nộp: %s" % error)
            send_json(self, 500, {"error": "Không xóa được file bài nộp."})
            return
        send_json(self, 200, {"ok": True})

    def do_PUT(self):
        parsed_url = urlsplit(self.path)
        if parsed_url.path != "/api/submission":
            send_json(self, 404, {"error": "Không tìm thấy chức năng lưu bài nộp."})
            return

        query = parse_qs(parsed_url.query)
        task_id = query.get("task_id", [""])[0]
        owner = query.get("owner", [""])[0]
        stored_name = query.get("file", [""])[0]
        try:
            directory = get_storage_directory(task_id, owner)
        except ValueError as error:
            send_json(self, 400, {"error": str(error)})
            return
        if not SAFE_STORED_NAME.fullmatch(stored_name):
            send_json(self, 400, {"error": "Tên file không hợp lệ."})
            return

        file_path = directory / stored_name
        if file_path.is_symlink():
            send_json(self, 400, {"error": "Đường dẫn file không hợp lệ."})
            return
        resolved_path = file_path.resolve()
        if not resolved_path.is_relative_to(directory) or not resolved_path.is_file():
            send_json(self, 404, {"error": "Không tìm thấy file bài nộp."})
            return
        pending_marker = get_pending_marker(directory, stored_name)
        if pending_marker.is_symlink():
            send_json(self, 400, {"error": "Trạng thái file không hợp lệ."})
            return
        if pending_marker.is_file():
            try:
                pending_marker.unlink()
            except OSError as error:
                print("Không thể lưu cố định file bài nộp: %s" % error)
                send_json(self, 500, {"error": "Không lưu cố định được file bài nộp."})
                return
        send_json(self, 200, {"ok": True, "saved": True})


def main():
    UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    address = (
        os.environ.get("HOST", "127.0.0.1"),
        int(os.environ.get("PORT", "8000")),
    )
    server = ThreadingHTTPServer(address, RequestHandler)
    print("Web quản lý bài tập nhóm đang chạy trên cổng %s" % address[1])
    print("Thư mục lưu bài nộp: %s" % UPLOAD_ROOT)
    if email_is_configured():
        print("Email SMTP đã được cấu hình.")
        threading.Thread(target=run_notification_scheduler, daemon=True).start()
    else:
        print("Email chưa bật: hãy cấu hình máy chủ SMTP để gửi thư.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nĐang dừng máy chủ.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
