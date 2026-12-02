# Hướng dẫn sử dụng Termux Agent (`agent-W`)

AI agent chạy bằng **Python standard library** với giao diện web kiểu ChatGPT.
Không cần `pip`, không dùng database, không dùng `litellm`. Node.js chỉ cần thiết
cho công cụ Code Mode `execute` (và vẫn có fallback nếu thiếu).

---

## 1. Yêu cầu

| Môi trường | Cần cài |
| --- | --- |
| Termux (Android) | `python`, `nodejs` |
| Máy tính / server | Python 3.10+, Node.js 18+ (tuỳ chọn) |

Ngoài ra cần một API tương thích OpenAI: OpenAI, Groq, Together, OpenRouter,
Ollama local, hoặc gateway riêng của bạn.

---

## 2. Cài đặt & chạy

### Trên Termux

```sh
pkg update -y
pkg install python nodejs -y
cd ~
git clone https://github.com/Quan3s/agent-W.git
cd agent-W
sh start.sh
```

Sau đó mở trình duyệt trong điện thoại: **http://127.0.0.1:8080**

Nếu muốn agent truy cập thẻ nhớ:

```sh
termux-setup-storage
```

rồi đặt **Workspace directory** trong Settings thành `/sdcard/Download` (ví dụ).

### Trên máy tính / server

```sh
python3 server.py --port 8080
```

Biến môi trường hỗ trợ (tuỳ chọn): `AI_BASE_URL`, `AI_API_KEY`, `AI_MODEL`,
`AI_MODEL_NAME`, `PORT`.

---

## 3. Cấu hình API (bắt buộc để dùng)

1. Trên giao diện bấm **Settings** (góc phải trên), hoặc gõ `/settings`.
2. Điền các trường:

| Trường | Ví dụ |
| --- | --- |
| OpenAI Base URL | `https://api.openai.com/v1` · `https://api.groq.com/openai/v1` · `http://127.0.0.1:11434/v1` |
| API Key | khóa API của bạn (gửi dưới dạng `Authorization: Bearer ...`) |
| Model | `gpt-4o-mini`, `llama-3.3-70b`, ... bấm **Load models** để lấy danh sách |
| Display name | tên hiển thị trên giao diện |
| Temperature / Max tokens | 0.7 / 8192 |
| Workspace directory | thư mục gốc cho `shell`, `read`, `write`, `edit`, `glob`, `grep` |
| Extra system prompt | instruction bổ sung nối sau system prompt của OpenCode |

3. Bấm **Test connection**. Thấy `Kết nối OK: ...` là cấu hình đúng.
4. Bấm **Save settings**.

> **Bảo mật:** `config.json` chứa API key của bạn và đã nằm trong `.gitignore`.
> Repo này chỉ có `config.example.json` làm mẫu. Đừng commit file cấu hình thật.

---

## 4. Giao diện & thao tác

| Khu vực | Chức năng |
| --- | --- |
| Sidebar | Danh sách chat, tìm kiếm, xoá session, nút **New chat** |
| Header | Chọn model, badge token (`prompt / completion · total`), Activity, theme, Settings |
| Composer | Ô nhập; Enter gửi, Shift+Enter xuống dòng; nút **+** đính kèm file/ảnh; mic nhập giọng nói |
| Trong lúc chạy | Thought process (reasoning stream), thẻ tool (đang chạy / xong / lỗi + thời gian + output), token stream |
| Tools & skills | Xem 45 tool, skill, plugin, MCP server; nút **Reload all** |

### Lệnh slash

Gõ `/` trong ô nhập để mở menu (dùng ↑/↓ và Enter):

- `/new` — tạo chat mới
- `/clear` — xoá chat hiện tại
- `/settings` — mở cấu hình
- `/model` — chọn model
- `/tools` — xem tool/integration
- `/usage` — hiện số token
- `/help` — chèn câu hỏi hướng dẫn
- `/<tên-skill>` — chèn nhanh skill, ví dụ `/web-research`

### Upload file

Bấm **+** → **Upload files** (mọi loại file) hoặc **Upload image** (chỉ ảnh) → chọn file.
File lưu tại `uploads/<session-id>/`.

- File text (< 200 KB) được nhúng vào nội dung gửi cho model (tối đa 20.000 ký tự).
- File khác chỉ gửi kèm đường dẫn và có thể được agent đọc bằng tool `read`.
- Ảnh (PNG/JPG/GIF/WebP, tối đa 8 MB) được gửi dưới dạng `image_url` với dữ liệu
  `data:...;base64` để model có thể **nhìn** ảnh. Ảnh > 400 KB được tự động resize
  về tối đa 1600 px (JPEG quality 0.85) trước khi upload; GIF được giữ nguyên.
  Model phải hỗ trợ multimodal (ví dụ `gpt-4o`, `gpt-4o-mini`) — nếu không, API sẽ
  trả lỗi rõ ràng. Ảnh hiển thị thumbnail trong ô nhập và trong lịch sử chat;
  bấm vào ảnh để xem full-size.

---

## 5. Tool của OpenCode

Repo có sẵn:

- `assets/opencode_system_prompt.txt` — system prompt nguyên bản OpenCode v2.3.0
- `assets/opencode_tools.json` — **45 tool schema**, gộp từ các bản capture thật của
  `opencode2api`: 41 tool OpenCode v2.3.0 + `patch` (capture v2) + `bash`, `task`,
  `todowrite` (capture v1).

Các tool chạy trực tiếp bằng Python: `shell`, `bash`, `read`, `write`, `edit`,
`patch`, `glob`, `grep`, `webfetch`, `websearch`, `skill`, `subagent`, `task`,
`todowrite`, `question`, `execute`, ... (`bash` là alias của `shell` với timeout
tính bằng mili-giây; `task` là alias của `subagent`; `todowrite` lưu danh sách
công việc dùng chung trong phiên).

### Subagent thật

`subagent` và `task` tạo một **agent con thật sự**: context mới, có tool, có vòng
lặp tool-call riêng, chạy tới khi xong rồi trả một báo cáo cuối về agent cha.
Agent con được lưu thành session JSON riêng (ẩn khỏi sidebar) và có thể chạy tiếp
bằng `sessionID` / `task_id` mà tool trả về. Có hai loại:

- `explore` — chỉ đọc: `read`, `glob`, `grep`, `webfetch`, `websearch`, `skill`.
- `general` — đầy đủ tool, trừ `subagent`/`task` để chống đệ quy.

Bấm **Stop** hoặc `Esc` ở agent cha sẽ dừng luôn agent con.

Các tool browser (`playwright_browser_*`) và Railway (`railway-machine_*`) được
forward sang MCP server nếu bạn cấu hình; nếu không sẽ trả thông báo
"unavailable" thay vì giả vờ chạy.

---

## 6. Code Mode với Node.js

Tool `execute` chạy JavaScript thật qua `assets/code_mode.js`. Trong script có thể
gọi mọi tool khác:

```js
const files = await tools.glob({ pattern: "**/*.py", path: "." });
const first = await tools.opencode.read({ path: files[0], limit: 40 });
console.log(first);
return { count: files.length };
```

`tools.shell({...})` và `tools.opencode.shell({...})` đều hoạt động.
Kết quả `console.*` và giá trị `return` được trả về cho model.
Nếu không có Node: `pkg install nodejs` (Termux).

---

## 7. Skill / MCP / Plugin

### Skill

Tạo `skills/<tên>/SKILL.md`:

```markdown
---
name: web-research
description: Nghiên cứu web và tóm tắt có nguồn.
---

Hướng dẫn chi tiết cho agent...
```

Model gọi tool `skill` để đọc; bạn gõ `/web-research` để chèn nhanh.

### MCP

Sửa `mcp.json` (hỗ trợ stdio và streamable HTTP):

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/sdcard"]
    },
    "remote": { "url": "https://example.com/mcp", "headers": {} }
  }
}
```

Tool MCP được expose dưới tên `mcp__<server>__<tool>`.

### Plugin

Tạo `plugins/<tên>.py` export `TOOLS` (schema OpenAI function) và `HANDLERS`
(name → hàm). Xem `plugins/example.py.disabled` → đổi thành `.py` để bật.

---

## 8. Session & dữ liệu

- Mỗi session là một file JSON: `session/<id>.json`
  (messages, reasoning, tool calls/results, activity, token totals).
- Xoá file = xoá session. Không dùng database.
- Activity drawer ghi lại toàn bộ sự kiện (cả sau khi reload trang).

---

## 9. API HTTP

```
GET    /api/config            POST   /api/config
GET    /api/models            POST   /api/test
GET    /api/sessions          POST   /api/session/new
GET    /api/session/<id>      DELETE /api/session/<id>
POST   /api/chat              (SSE streaming)
POST   /api/upload            GET    /api/file?path=...
GET    /api/tools             /api/skills  /api/plugins  /api/mcp
GET    /api/commands          POST   /api/reload
```

---

## 10. Xử lý sự cố

| Triệu chứng | Cách sửa |
| --- | --- |
| `Chưa cấu hình OpenAI Base URL` | Vào Settings điền Base URL + Model rồi Save |
| `HTTP 401 / invalid token` | Kiểm tra API Key; một số gateway cần đúng dạng `https://.../v1` |
| `Không kết nối được tới API` | Kiểm tra mạng / URL; với Ollama dùng `http://127.0.0.1:11434/v1` |
| `Code Mode needs Node.js` | `pkg install nodejs` |
| Tool browser/Railway `unavailable` | Thêm MCP server tương ứng vào `mcp.json` |
| Trang trắng sau clone | Chạy `python3 server.py --port 8080`, truy cập đúng cổng 8080 |
