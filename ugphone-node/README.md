# UGPhone Remote Device (Node.js)

Client Node.js điều khiển thiết bị UGPhone thông qua proxy `meows.vn` và giao thức WebSocket Redfinger.

## Cài đặt

```bash
cd ugphone-node
npm install
```

## Cookie

Lưu cookie object (JSON) vào `cookie.json`. Cookie là object dạng:

```json
{
  "UGPHONE-PUBLICKEY": "-----BEGIN PUBLIC KEY-----\n...",
  "UGPHONE-Token": "...",
  "UGPHONE-ID": "...",
  "ugBrowserId": "...",
  "ugPhoneLang": "vi"
}
```

## CLI

```bash
node cli.js cookie.json devices          # danh sách thiết bị (đã decrypt)
node cli.js cookie.json session          # lấy session device_apply
node cli.js cookie.json apply <sid>      # actionDevice
node cli.js cookie.json replace <sid>    # đổi máy
node cli.js cookie.json remote <sid>     # kết nối remote (giữ 10s)
node cli.js cookie.json selfcheck        # kiểm tra sign/encrypt
```

## Dùng như module

```js
const UG = require('./ugphone');
const cookie = require('./cookie.json');

(async () => {
  const list = await UG.deviceList(cookie);
  const device = list.data.list[0];

  const session = await UG.getSession(cookie, device.service_id);
  const remote = new UG.RemoteDevice(session.data);

  remote.on((event, data) => {
    if (event === 'message') console.log('ws', data.type, data.sub);
  });

  await remote.connect();

  remote.pressKey(158);          // BACK (HOME=172, MENU=139)
  remote.tap(360, 640);          // chạm vào tọa độ device
  remote.swipe(360, 1000, 360, 300);
  remote.inputText('hello');

  remote.close();
})();
```

## Giao thức

- `secret_pkey` = RSA encrypt random 32 ký tự bằng `UGPHONE-PUBLICKEY`
- `sign` = `md5(timestamp + nonce + loginId + accessToken)`
- Response `code 2001` = AES-CBC, key = `SHA256(nonce)`, IV = 16 byte đầu
- Remote: `wss://<controlIp>:<controlPort>`, handshake `MSG_SHAKE_ONLINE`, sau đó gửi `MSG_INPUT`:
  - `subType 100` = keyboard (key, pressed)
  - `subType 200` = touch (index, type, points)
  - `subType 0` = input string

## Lưu ý

- Cookie trong demo là hàng thật — không chia sẻ công khai.
- Mỗi lần `getSession` tạo session mới; connect ngay để tránh hết hạn.
- `wss` bắt buộc (`ws` trả HTTP 400).
