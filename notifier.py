"""
notifier.py - 邮件通知（SMTP）
"""
import logging
import smtplib
import time
from datetime import datetime, timezone
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional

logger = logging.getLogger(__name__)

# 设备离线告警节流：同一设备两次告警的最小间隔（秒）
_DEVICE_WARN_MIN_INTERVAL = 1800  # 30 分钟


class EmailNotifier:
    def __init__(self, config: dict):
        self.cfg = config
        # 记录设备离线告警的上次发送时间 {device_name: timestamp}
        self._device_warn_sent: dict = {}

    # ------------------------------------------------------------------ #
    #  公开接口                                                            #
    # ------------------------------------------------------------------ #

    def send_anomaly_alert(
        self,
        url_id: str,
        url: str,
        label: str,
        device_name: str,
        matched_keywords: list,
        detection_method: str,
        screenshot_path: Optional[str] = None,
        first_detected: Optional[datetime] = None,
    ) -> bool:
        subject = f"[微信拦截告警] {label}"
        detected_str = (
            first_detected.strftime('%Y-%m-%d %H:%M:%S UTC')
            if first_detected else '未知'
        )
        html = f"""
<html><body>
<h2 style="color:#d32f2f;">⚠️ 微信链接拦截告警</h2>
<table border="0" cellpadding="6" style="font-size:14px;">
  <tr><td><b>站点名称</b></td><td>{label}</td></tr>
  <tr><td><b>链接地址</b></td><td><a href="{url}">{url}</a></td></tr>
  <tr><td><b>检测设备</b></td><td>{device_name}</td></tr>
  <tr><td><b>检测方式</b></td><td>{detection_method}</td></tr>
  <tr><td><b>匹配关键词</b></td><td style="color:#d32f2f;">{', '.join(matched_keywords) if matched_keywords else '加载失败'}</td></tr>
  <tr><td><b>首次发现</b></td><td>{detected_str}</td></tr>
</table>
{"<p><img src='cid:screenshot' style='max-width:100%;border:1px solid #ccc;'/></p>" if screenshot_path else ""}
<p style="color:#777;font-size:12px;">此邮件由 WeChat Monitor 自动发送</p>
</body></html>
"""
        return self._send(subject, html, screenshot_path)

    def send_recovery_notification(
        self,
        url_id: str,
        url: str,
        label: str,
        device_name: str,
        anomaly_duration: str,
        screenshot_path: Optional[str] = None,
    ) -> bool:
        subject = f"[微信恢复通知] {label}"
        html = f"""
<html><body>
<h2 style="color:#2e7d32;">✅ 微信链接已恢复正常</h2>
<table border="0" cellpadding="6" style="font-size:14px;">
  <tr><td><b>站点名称</b></td><td>{label}</td></tr>
  <tr><td><b>链接地址</b></td><td><a href="{url}">{url}</a></td></tr>
  <tr><td><b>检测设备</b></td><td>{device_name}</td></tr>
  <tr><td><b>异常持续时长</b></td><td>{anomaly_duration}</td></tr>
</table>
{"<p><img src='cid:screenshot' style='max-width:100%;border:1px solid #ccc;'/></p>" if screenshot_path else ""}
<p style="color:#777;font-size:12px;">此邮件由 WeChat Monitor 自动发送</p>
</body></html>
"""
        return self._send(subject, html, screenshot_path)

    def send_device_offline_warning(
        self,
        device_name: str,
        serial: str,
        consecutive_failures: int,
    ) -> bool:
        """发送设备离线告警，同一设备 30 分钟内只发一次。"""
        now = time.monotonic()
        last = self._device_warn_sent.get(device_name, 0)
        if now - last < _DEVICE_WARN_MIN_INTERVAL:
            logger.debug(f"设备 {device_name} 离线告警已节流，跳过")
            return False

        subject = f"[设备离线告警] {device_name}"
        html = f"""
<html><body>
<h2 style="color:#e65100;">⚠️ 检测设备离线</h2>
<table border="0" cellpadding="6" style="font-size:14px;">
  <tr><td><b>设备名称</b></td><td>{device_name}</td></tr>
  <tr><td><b>ADB Serial</b></td><td>{serial}</td></tr>
  <tr><td><b>连续失败次数</b></td><td>{consecutive_failures}</td></tr>
</table>
<p>请检查手机是否在线、USB/WiFi ADB 连接是否正常。</p>
<p>可尝试：<code>adb kill-server &amp;&amp; adb start-server &amp;&amp; adb connect {serial}</code></p>
<p style="color:#777;font-size:12px;">此邮件由 WeChat Monitor 自动发送</p>
</body></html>
"""
        result = self._send(subject, html)
        if result:
            self._device_warn_sent[device_name] = now
        return result

    # ------------------------------------------------------------------ #
    #  内部方法                                                            #
    # ------------------------------------------------------------------ #

    def _send(
        self,
        subject: str,
        html_body: str,
        screenshot_path: Optional[str] = None,
        max_retries: int = 3,
    ) -> bool:
        msg = MIMEMultipart('related')
        msg['Subject'] = subject
        msg['From'] = self.cfg['sender']
        msg['To'] = ', '.join(self.cfg['recipients'])

        alt = MIMEMultipart('alternative')
        alt.attach(MIMEText(html_body, 'html', 'utf-8'))
        msg.attach(alt)

        if screenshot_path:
            try:
                with open(screenshot_path, 'rb') as f:
                    img_data = f.read()
                img = MIMEImage(img_data)
                img.add_header('Content-ID', '<screenshot>')
                img.add_header(
                    'Content-Disposition', 'attachment',
                    filename='screenshot.png'
                )
                msg.attach(img)
            except Exception as e:
                logger.warning(f"附加截图失败: {e}")

        for attempt in range(1, max_retries + 1):
            try:
                conn = self._connect()
                conn.sendmail(
                    self.cfg['sender'],
                    self.cfg['recipients'],
                    msg.as_bytes(),
                )
                conn.quit()
                logger.info(f"邮件发送成功: {subject}")
                return True
            except smtplib.SMTPAuthenticationError as e:
                logger.error(f"邮件认证失败（检查账号密码/应用密码）: {e}")
                return False  # 认证错误无需重试
            except Exception as e:
                logger.warning(f"邮件发送失败 (第{attempt}次): {e}")
                if attempt < max_retries:
                    time.sleep(5 * attempt)

        logger.error(f"邮件发送最终失败: {subject}")
        return False

    def _connect(self) -> smtplib.SMTP:
        conn = smtplib.SMTP(self.cfg['smtp_host'], self.cfg['smtp_port'], timeout=30)
        if self.cfg.get('use_tls', True):
            conn.starttls()
        password = self.cfg.get('password', '')
        if password:
            conn.login(self.cfg['sender'], password)
        return conn
