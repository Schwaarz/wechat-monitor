# WeChat Link Monitor

在微信内置浏览器（WebView）中定时检测指定链接的访问状态，自动截图，检测到拦截时发送邮件告警。

## 功能特性

- 真实微信环境检测（非普通浏览器），准确反映链接在微信中的状态
- 自动检测微信拦截页（"已停止访问该网页"、"风险提示"等）
- UI 文本匹配 + OCR 双层检测，高准确率
- 异常立即告警邮件 + 恢复通知邮件（含截图）
- 支持多台 Android 手机同时监控
- 状态持久化，重启不丢失告警历史

## 环境要求

- Python 3.10+
- Android 手机（已登录微信，开启 USB 调试）
- ADB（Android SDK Platform Tools）
- tesseract-ocr（OCR 兜底检测，可选）

## 快速部署

### 1. 安装系统依赖

**macOS**
```bash
brew install android-platform-tools tesseract tesseract-lang
```

**Ubuntu / Debian**
```bash
sudo apt install adb tesseract-ocr tesseract-ocr-chi-sim
```

**Windows**
- 下载 [platform-tools](https://developer.android.com/studio/releases/platform-tools)，加入 PATH
- 下载 [Tesseract installer](https://github.com/UB-Mannheim/tesseract/wiki)，安装时勾选中文语言包

### 2. 安装 Python 依赖

```bash
cd wechat-monitor
pip install -r requirements.txt
```

### 3. 连接手机

手机开启开发者模式 → USB 调试，连接电脑后：

```bash
adb devices
```

输出示例：
```
List of devices attached
R3CN70BXXXXX    device
```

WiFi 连接（需同一局域网）：
```bash
adb tcpip 5555
adb connect 192.168.1.100:5555
```

### 4. 修改配置文件

复制并编辑 `config.yaml`：

```bash
cp config.yaml my_config.yaml
```

关键配置项：

```yaml
urls:
  - id: "my_site"
    url: "https://your-domain.com/page"
    label: "我的站点"

devices:
  - serial: "R3CN70BXXXXX"   # adb devices 显示的序列号
    name: "Phone1"

email:
  smtp_host: "smtp.gmail.com"
  smtp_port: 587
  sender: "your@gmail.com"
  recipients:
    - "notify@example.com"
```

### 5. 设置邮件密码

**方式一（推荐）：环境变量**
```bash
export EMAIL_PASSWORD="your_app_password"
```

**方式二：直接写入配置**
```yaml
email:
  password: "your_app_password"
```

> Gmail 用户需使用「应用专用密码」，在 Google 账号安全设置中生成。

### 6. 测试连接与邮件

```bash
# 测试设备连接（截一张截图确认）
python monitor.py --test-device

# 测试邮件发送
python monitor.py --test-email
```

### 7. 启动监控

```bash
python monitor.py
```

指定配置文件：
```bash
python monitor.py --config my_config.yaml
```

## 后台运行

**Linux（systemd）**

创建 `/etc/systemd/system/wechat-monitor.service`：
```ini
[Unit]
Description=WeChat Link Monitor
After=network.target

[Service]
WorkingDirectory=/path/to/wechat-monitor
ExecStart=/usr/bin/python3 monitor.py
Environment=EMAIL_PASSWORD=your_password
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now wechat-monitor
sudo systemctl status wechat-monitor
```

**macOS / Linux（nohup）**
```bash
nohup python monitor.py > logs/stdout.log 2>&1 &
```

## 告警邮件示例

**异常告警**
- 主题：`[微信拦截告警] 我的站点`
- 内容：链接地址、检测设备、匹配关键词、首次发现时间、截图

**恢复通知**
- 主题：`[微信恢复通知] 我的站点`
- 内容：链接地址、异常持续时长、截图

## 目录说明

```
wechat-monitor/
├── config.yaml          # 配置文件（需修改）
├── monitor.py           # 主入口
├── wechat_checker.py    # 微信 UI 自动化
├── detector.py          # 异常检测
├── notifier.py          # 邮件通知
├── state_manager.py     # 状态管理
├── config_loader.py     # 配置加载
├── requirements.txt     # Python 依赖
├── state.json           # 运行时状态（自动生成）
├── screenshots/         # 普通截图（7天自动清理）
│   └── anomalies/       # 异常截图（永久保留）
└── logs/
    └── monitor.log      # 运行日志
```

## 常见问题

**Q: adb devices 显示 unauthorized**
A: 手机屏幕上会弹出授权对话框，点击"允许"后重试。

**Q: 微信 UI 元素找不到（报错）**
A: 微信版本更新可能改变资源 ID。查看 `logs/monitor.log` 中的报错，
参考 `wechat_checker.py` 顶部的 `_Sel` 类更新对应的资源 ID。
可用以下命令 dump 当前 UI 层级查看 ID：
```bash
adb shell uiautomator dump /sdcard/ui.xml && adb pull /sdcard/ui.xml
```

**Q: OCR 检测不准确**
A: 确认已安装中文语言包（`tesseract-ocr-chi-sim`）。
也可在 `config.yaml` 中设置 `detection.use_ocr: false` 关闭 OCR，仅依赖 UI 文本检测。

**Q: 手机锁屏导致检测失败**
A: 建议手机设置为"永不锁屏"，或在开发者选项中开启"保持屏幕唤醒（充电时）"。
