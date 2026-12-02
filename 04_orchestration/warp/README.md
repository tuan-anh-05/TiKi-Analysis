# Lá Chắn Chống Chặn IP (Cloudflare WARP Anti-Ban SOCKS5 Proxy)

Thư mục này chứa toàn bộ cấu hình đóng gói container Docker cho **Cloudflare WARP Client**, cung cấp giải pháp vượt rào cản kiểm soát tần suất (Rate Limiting) và chống khóa IP từ máy chủ Tiki/Cloudflare WAF.

---

## 1. Cơ Chế Hoạt Động

```mermaid
flowchart LR
    Crawler["Crawler Scripts<br/>(proxy_manager.py)"] -->|1. Request API| SOCKS5["WARP SOCKS5 Proxy<br/>:1080"]
    SOCKS5 -->|2. Traffic mã hóa| CF_Edge["Cloudflare Edge Servers<br/>(HAN/SGN)"]
    CF_Edge -->|3. Forward Request| Tiki["Tiki Public API"]
    
    Crawler -.->|4. Gặp 429/403: POST /rotate| API["Rotate Control API<br/>:8000"]
    API -.->|5. warp-cli reconnect| SOCKS5
```

1. **Che giấu địa chỉ IP gốc**: Mọi request thu thập dữ liệu từ các crawler trong Docker đều được chuyển tiếp qua cổng proxy SOCKS5 nội bộ `socks5h://warp:1080`. Địa chỉ IP đích mà sàn Tiki ghi nhận thuộc dải IP Anycast của Cloudflare Edge (khu vực Hà Nội / TP.HCM), bảo vệ an toàn tuyệt đối cho IP mạng của bạn.
2. **Xoay IP tự động (Dynamic IP Rotation)**: Một tiến trình HTTP daemon siêu nhẹ ([`rotate_api.py`](rotate_api.py)) chạy tại cổng `8000`, lắng nghe lệnh điều khiển từ các crawler. Khi phát hiện mã lỗi `HTTP 429 Too Many Requests` hoặc `HTTP 403 Forbidden`, crawler tự động kích hoạt đổi IP tức thời chỉ trong 2–3 giây.

---

## 2. Danh Mục Các Tệp Trong Thư Mục

| Tệp tin | Vai trò & Chức năng |
|---|---|
| **`Dockerfile`** | Cài đặt `cloudflare-warp`, `socat` và `curl` trên nền Ubuntu 22.04 LTS; chuẩn hóa định dạng LF cho script khởi động và cấu hình daemon + API điều khiển. |
| **`entrypoint.sh`** | Script khởi động container: Khởi tạo daemon `warp-svc`, chấp nhận TOS, đăng ký client, bật chế độ SOCKS5 tại cổng nội bộ `127.0.0.1:40000`, dùng `socat` forward `0.0.0.0:1080 -> 127.0.0.1:40000` cho mạng Docker và khởi chạy `rotate_api.py`. |
| **`rotate_api.py`** | Server HTTP đa luồng (`ThreadingHTTPServer`) thuần Python có khóa `_rotate_lock`, cung cấp REST API kiểm tra health/trạng thái và điều khiển xoay IP. |

---

## 3. Các Endpoint Của Rotate Control API (Port 8000)

| Phương thức | Endpoint | Chức năng | Phản hồi mẫu (JSON) |
|:---:|---|---|---|
| **`GET`** | `/health` | Healthcheck cho Docker: trả HTTP `200` chỉ khi WARP đang `connected` **và** lấy được IP thật qua cổng SOCKS5 `1080`, ngược lại trả HTTP `503`. | `{"status": "connected", "ip": "104.28.x.x", "proxy_port": "1080"}` |
| **`GET`** | `/status`, `/ip` | Kiểm tra trạng thái kết nối WARP và lấy địa chỉ IP công khai hiện tại (luôn trả HTTP `200`). | `{"status": "connected", "ip": "104.28.x.x", "proxy_port": "1080"}` |
| **`POST`** | `/rotate` | Ngắt và kết nối lại phiên WARP để nhận địa chỉ IP mới; nếu IP không đổi sẽ tự động fallback sang reset đăng ký. | `{"message": "Rotated successfully", "old_ip": "104.28.x.x", "new_ip": "104.28.y.y"}` |
| **`POST`** | `/reset` | Xóa và đăng ký tài khoản WARP mới hoàn toàn (`warp-cli registration new`) rồi cấu hình lại chế độ proxy. | `{"message": "Registration reset successfully", "old_ip": "104.28.x.x", "new_ip": "104.28.z.z"}` |

---

## 4. Cấu Hình Docker Compose

Trong [`04_orchestration/airflow/docker-compose.yml`](../airflow/docker-compose.yml), service `warp` yêu cầu quyền can thiệp giao diện mạng:

```yaml
  warp:
    build:
      context: ../warp
    image: tiki-warp:local
    restart: unless-stopped
    cap_add:
      - NET_ADMIN          # Quyền quản trị mạng để tạo interface ảo (Cloudflare WARP)
    devices:
      - /dev/net/tun:/dev/net/tun  # Thiết bị TUN/TAP bắt buộc cho WARP
    environment:
      - WARP_PORT=1080             # Cổng proxy SOCKS5 mở trên 0.0.0.0 qua socat
      - WARP_INTERNAL_PORT=40000   # Cổng nội bộ loopback của warp-svc
      - API_PORT=8000              # Cổng điều khiển xoay IP
    healthcheck:
      test: ["CMD", "curl", "-fsS", "http://127.0.0.1:8000/health"]
      interval: 15s
      timeout: 10s
      retries: 5
      start_period: 20s
```

---

## 5. Kiểm Tra Thủ Công

Từ máy host (nếu port được expose) hoặc từ bên trong một container trong cùng mạng Docker:

```bash
# 1. Kiểm tra trạng thái kết nối và IP hiện tại
curl http://localhost:8000/status

# 2. Thử nghiệm gửi request qua SOCKS5 Proxy
curl -x socks5h://localhost:1080 https://api.ipify.org?format=json

# 3. Kích hoạt lệnh đổi IP ngay lập tức
curl -X POST http://localhost:8000/rotate
```
