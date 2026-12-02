# UGPhone Remote Grid (Web)

Web app điều khiển nhiều UGPhone remote device cùng lúc: thêm cookie trong web, lưu localStorage, hiện device dạng lưới, xem video đã decode và điều khiển cảm ứng/phím.

## Chạy

```bash
# từ thư mục gốc repo
cd ugphone-node && npm install
cd ../ugphone-web && npm install
PORT=8090 node server.js
```

Mở `http://localhost:8090/` (hoặc domain public nếu chạy trên Railway :8080).

## Tính năng

- **Quản lý cookie**: thêm/sửa/xóa nhiều cookie, đặt tên gợi nhớ (`name`), lưu trong `localStorage` key `ugphone.cookies.v1`. Mỗi cookie là một "namedDevice".
- **Lưới thiết bị**: mỗi cookie lấy `deviceList` + `actionDevice`, hiện các máy dạng card.
- **Video decode**: mỗi card là một iframe riêng chạy `bgs-sdk.js` của UGPhone/Redfinger → decode H264/AAC thật, không chỉ packet thô.
- **Điều khiển**:
  - Chạm/vuốt trên vùng video (gửi `sendTouchMulti` qua `postMessage`).
  - Nút Home/Back/Menu (`sendCommand` 172/158/139).
  - Ô nhập chữ → `sendInputString`.
- **Tự làm mới** 60s, tìm kiếm theo tên/id.

## Kiến trúc

| File | Vai trò |
|---|---|
| `server.js` | API `/api/session`, `/api/action`, proxy decoder CDN `/vendor/*`, static |
| `public/index.html` | UI chính |
| `public/app.js` | Quản lý cookie, lưới, điều khiển |
| `public/player.html` | Player iframe (mỗi device một SDK instance) |
| `public/vendor/bgs-sdk.js` | SDK decode/control của UGPhone |

Lý do dùng iframe: `bgs-sdk.js` là **singleton** (`window.redfinger`), không thể mở nhiều device trong cùng một trang. Mỗi iframe là một instance độc lập.

## Lưu ý

- Cookie lưu trong localStorage của trình duyệt — không gửi lên server ngoài việc proxy API.
- Decoder được tải từ CDN `yunapp-static.cdn.bcebos.com` qua `/vendor/` để tránh CORS.
- Nếu dùng Railway, đặt `PORT=8080`.
