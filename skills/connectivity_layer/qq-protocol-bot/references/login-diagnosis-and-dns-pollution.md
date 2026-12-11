# 登录态失效排查：DNS 污染是根因（2026-12-06/07 实测）

## 症状全家桶

- `isLogin=false`
- `loginPhase=waiting_qrcode` 但 `qrcodeurl` 为空
- `GetQuickLoginListNew` 返回空数组
- `GetQQLoginQrcode` 返 `QRCode Get Error`
- `RefreshQRCode` 返「QQ登录服务未返回新的二维码」
- WebUI「刷新二维码」点了**后端不响应**

去掉 `ACCOUNT` 环境变量重建容器**无效**。网络层已排除（容器内 IPv4 请求
`ssl.ptlogin2.qq.com` 返回 302 / 0.28s）→ 结论是 QQ 登录服务侧不吐码。

## 真正的根因：DNS 污染

本机网络污染腾讯登录域名：

- `msfwifi.3g.qq.com` / `ssl.ptlogin2.qq.com` 被解析到**不可达 IP 段**
  （43.x / 183.x / 14.22.x 全部超时，只有 101.91.x / 101.89.x 网关通）
- QQ 拿到假节点后永远 `coreReady=false`，二维码根本不生成

## 解法：启动 Cloudflare WARP

```bash
systemctl start warp-svc && warp-cli --accept-tos connect
```

WARP 开启后 DNS 返回真实 IP（`ssl.ptlogin2` → `129.226.103.162`），
二维码立刻正常生成并每 2 分钟轮换。

> WARP 免费版出口归属地锁死 `loc=CN`，能解 DNS 污染类封锁，但
> **不能**用于 OpenAI 地域解锁（OpenAI 被 SNI 精确匹配拦截）。

## 诊断要点

1. **容器 /proc/net/tcp 里的 IP 是字节序反的**：`3AFD0731` = 49.7.253.58。
   看真实对端要用宿主机的 `ss -tnp`。
2. **容器用 `--network host` 后，DNAT 规则要加在 nat/OUTPUT 链**——
   容器出站流量不走 PREROUTING 的 DOCKER 链。
3. WARP 开着时 `check_qrconnect` 可能必返 4031「网站存在安全风险」；
   `warp-cli disconnect` 换成真实电信 IP 后 4031 消失。

## 诊断脚本

```bash
python3 ~/.hermes/scripts/napcat_login_diag.py       # 查登录状态
python3 ~/.hermes/scripts/napcat_relogin_probe.py     # 取二维码
python3 ~/.hermes/scripts/napcat_login_watch.py 180 /tmp/qr.png  # 轮询+自动刷新PNG
python3 ~/.hermes/scripts/napcat_qr_server.py         # 局域网二维码服务 :8877
```

WebUI API：`POST /api/auth/login`，body `{"hash": sha256(token+".napcat")}`
换 Credential，之后带 `Authorization: Bearer` 头调 `/api/QQLogin/*`
（CheckLoginStatus / GetQQLoginQrcode / GetQuickLoginQQ）。

## 二维码交付给用户

给 QQ 发二维码图片**不可靠**（QQ 不显示）。改用局域网
`http://<lan-ip>:8877/` 让用户手机浏览器打开。

## 登录成功的判据

`get_login_info` 返回 `{"user_id":2045204375,"nickname":"元"}`。
「登录需要手Q验证」= 登录态已存住、只差验证（比「已失效」更接近成功）。

**onebot「✓ connected」不代表 QQ 在线**：Hermes 走 NapCat → Hermes 反向 WS
(:18800)，NapCat 未登录也能连上。真实状态看容器内 OneBot HTTP 3000 的
`get_status`——3000 未监听 = 未登录。
