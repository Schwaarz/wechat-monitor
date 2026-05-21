"""
monitor.py - WeChat Link Monitor 主入口

用法:
  python monitor.py                    # 正常启动监控
  python monitor.py --test-device      # 测试设备连接与截图
  python monitor.py --test-email       # 测试邮件发送
  python monitor.py --config my.yaml   # 指定配置文件
"""
import argparse
import logging
import logging.handlers
import os
import shutil
import time
from datetime import datetime, timezone
from typing import Optional

import schedule

from config_loader import load_config
from detector import AnomalyDetector
from notifier import EmailNotifier
from state_manager import LinkStatus, StateManager
from wechat_checker import WeChatChecker


def setup_logging(cfg: dict) -> None:
    lcfg = cfg.get('logging', {})
    level = getattr(logging, lcfg.get('level', 'INFO').upper(), logging.INFO)
    log_file = lcfg.get('file', 'logs/monitor.log')
    os.makedirs(os.path.dirname(log_file), exist_ok=True)

    fmt = logging.Formatter(
        '%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
    )
    root = logging.getLogger()
    root.setLevel(level)

    # 控制台
    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    root.addHandler(ch)

    # 文件（滚动）
    fh = logging.handlers.RotatingFileHandler(
        log_file,
        maxBytes=lcfg.get('max_bytes', 10 * 1024 * 1024),
        backupCount=lcfg.get('backup_count', 5),
        encoding='utf-8',
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)


logger = logging.getLogger(__name__)


class Monitor:
    def __init__(self, config_path: str = 'config.yaml'):
        self.config = load_config(config_path)
        setup_logging(self.config)
        self.state_manager = StateManager()
        self.notifier = EmailNotifier(self.config['email'])
        self.detector = AnomalyDetector(
            keywords=self.config['detection']['keywords'],
            use_ocr=self.config['detection']['use_ocr'],
        )
        # 设备连续失败计数 {serial: int}
        self._device_fail_counts: dict = {}
        # 初始化设备 checker 列表（延迟连接）
        self._checkers: list[WeChatChecker] = self._init_checkers()

    def _init_checkers(self) -> list:
        checkers = []
        ss_dir = self.config['screenshot']['save_dir']
        for dev in self.config['devices']:
            checker = WeChatChecker(
                serial=dev['serial'],
                device_name=dev['name'],
                wechat_config=self.config['wechat'],
                screenshot_dir=ss_dir,
            )
            checkers.append(checker)
        return checkers

    # ------------------------------------------------------------------ #
    #  主检测循环                                                          #
    # ------------------------------------------------------------------ #

    def run_check_cycle(self) -> None:
        logger.info("========== 开始新一轮检测 ==========")
        self._cleanup_old_screenshots()

        for url_cfg in self.config['urls']:
            url_id = url_cfg['id']
            url = url_cfg['url']
            label = url_cfg.get('label', url_id)

            checked = False
            for checker in self._checkers:
                if not self._ensure_connected(checker):
                    continue
                try:
                    self._check_url(url_cfg, checker)
                    checked = True
                    break  # 一台设备成功检测即可
                except Exception as e:
                    logger.error(f"[{checker.device_name}] 检测 {url_id} 异常: {e}")
                    self._record_device_fail(checker)

            if not checked:
                logger.warning(f"所有设备均不可用，跳过 {url_id} 本轮检测")

        logger.info("========== 本轮检测完成 ==========")

    def _check_url(self, url_cfg: dict, checker: WeChatChecker) -> None:
        url_id = url_cfg['id']
        url = url_cfg['url']
        label = url_cfg.get('label', url_id)
        threshold = self.config['detection']['consecutive_anomaly_threshold']
        resend_hours = self.config['detection']['resend_alert_interval_hours']

        result = checker.run_check(url_id, url)

        # 设备自身故障（automation 报错，不是页面异常）
        if result.error and not result.screenshot_path:
            self._record_device_fail(checker)
            self.state_manager.update_status(
                url_id, url, LinkStatus.UNREACHABLE,
                consecutive_threshold=threshold,
            )
            return

        # 设备检测成功，重置失败计数
        self._device_fail_counts[checker.serial] = 0

        # 保存异常截图到单独目录
        detection = self.detector.run_detection(
            webview_loaded=result.webview_loaded,
            ui_texts=result.ui_texts,
            screenshot_path=result.screenshot_path,
        )

        if detection.is_anomaly and result.screenshot_path:
            self._archive_anomaly_screenshot(result.screenshot_path)

        new_status = LinkStatus.ANOMALY if detection.is_anomaly else LinkStatus.NORMAL

        anomaly_triggered, recovery_triggered = self.state_manager.update_status(
            url_id=url_id,
            url=url,
            new_status=new_status,
            matched_keywords=detection.matched_keywords,
            consecutive_threshold=threshold,
        )

        state = self.state_manager.get_state(url_id, url)

        if anomaly_triggered and self.config['email']['alert_on_anomaly']:
            ok = self.notifier.send_anomaly_alert(
                url_id=url_id,
                url=url,
                label=label,
                device_name=checker.device_name,
                matched_keywords=detection.matched_keywords,
                detection_method=detection.detection_method,
                screenshot_path=result.screenshot_path,
                first_detected=state.anomaly_first_detected,
            )
            if ok:
                self.state_manager.mark_alert_sent(url_id)
            logger.warning(
                f"[{url_id}] 异常告警{'已发送' if ok else '发送失败'}: "
                f"{detection.matched_keywords or detection.details}"
            )

        elif (not anomaly_triggered and not recovery_triggered
              and new_status == LinkStatus.ANOMALY
              and self.state_manager.should_resend_alert(url_id, resend_hours)):
            ok = self.notifier.send_anomaly_alert(
                url_id=url_id,
                url=url,
                label=label,
                device_name=checker.device_name,
                matched_keywords=detection.matched_keywords,
                detection_method=detection.detection_method,
                screenshot_path=result.screenshot_path,
                first_detected=state.anomaly_first_detected,
            )
            if ok:
                self.state_manager.mark_alert_sent(url_id)
            logger.info(f"[{url_id}] 持续异常重发告警")

        if recovery_triggered and self.config['email']['alert_on_recovery']:
            duration = self.state_manager.get_anomaly_duration(url_id)
            ok = self.notifier.send_recovery_notification(
                url_id=url_id,
                url=url,
                label=label,
                device_name=checker.device_name,
                anomaly_duration=duration,
                screenshot_path=result.screenshot_path,
            )
            if ok:
                self.state_manager.mark_recovery_sent(url_id)
            logger.info(f"[{url_id}] 恢复通知{'已发送' if ok else '发送失败'}")

        status_str = 'ANOMALY' if detection.is_anomaly else 'NORMAL'
        logger.info(
            f"[{url_id}] {status_str} | "
            f"方法: {detection.detection_method} | "
            f"设备: {checker.device_name}"
        )

    # ------------------------------------------------------------------ #
    #  设备管理                                                            #
    # ------------------------------------------------------------------ #

    def _ensure_connected(self, checker: WeChatChecker) -> bool:
        if checker.is_connected():
            return True
        return checker.connect() or checker.reconnect()

    def _record_device_fail(self, checker: WeChatChecker) -> None:
        serial = checker.serial
        self._device_fail_counts[serial] = self._device_fail_counts.get(serial, 0) + 1
        threshold = self.config['email'].get('device_offline_threshold', 3)
        count = self._device_fail_counts[serial]
        if count >= threshold:
            self.notifier.send_device_offline_warning(
                device_name=checker.device_name,
                serial=serial,
                consecutive_failures=count,
            )

    # ------------------------------------------------------------------ #
    #  截图维护                                                            #
    # ------------------------------------------------------------------ #

    def _archive_anomaly_screenshot(self, screenshot_path: str) -> None:
        anomaly_dir = self.config['screenshot']['anomaly_dir']
        os.makedirs(anomaly_dir, exist_ok=True)
        try:
            dst = os.path.join(anomaly_dir, os.path.basename(screenshot_path))
            shutil.copy2(screenshot_path, dst)
        except Exception as e:
            logger.debug(f"归档异常截图失败: {e}")

    def _cleanup_old_screenshots(self) -> None:
        retention_days = self.config['screenshot']['retention_days']
        ss_dir = self.config['screenshot']['save_dir']
        anomaly_dir = self.config['screenshot']['anomaly_dir']
        cutoff = time.time() - retention_days * 86400
        deleted = 0
        try:
            for filename in os.listdir(ss_dir):
                if not filename.endswith('.png'):
                    continue
                path = os.path.join(ss_dir, filename)
                if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                    # 不删除异常截图目录中的文件
                    if not path.startswith(anomaly_dir):
                        os.remove(path)
                        deleted += 1
        except Exception as e:
            logger.debug(f"清理旧截图失败: {e}")
        if deleted:
            logger.info(f"清理 {deleted} 张 {retention_days} 天前的截图")

    # ------------------------------------------------------------------ #
    #  启动                                                                #
    # ------------------------------------------------------------------ #

    def run(self) -> None:
        interval = self.config['check_interval_seconds']
        logger.info(f"WeChat Monitor 启动，检测间隔 {interval}s")
        logger.info(f"监控 {len(self.config['urls'])} 个链接 / {len(self.config['devices'])} 台设备")

        # 立即执行第一次检测
        self.run_check_cycle()

        schedule.every(interval).seconds.do(self.run_check_cycle)
        while True:
            schedule.run_pending()
            time.sleep(1)


# ------------------------------------------------------------------ #
#  测试命令                                                            #
# ------------------------------------------------------------------ #

def cmd_test_device(config_path: str) -> None:
    cfg = load_config(config_path)
    setup_logging(cfg)
    ss_dir = cfg['screenshot']['save_dir']
    for dev in cfg['devices']:
        print(f"\n测试设备: {dev['name']} ({dev['serial']})")
        checker = WeChatChecker(
            serial=dev['serial'],
            device_name=dev['name'],
            wechat_config=cfg['wechat'],
            screenshot_dir=ss_dir,
        )
        if not checker.connect():
            print(f"  ✗ 连接失败")
            continue
        checker.ensure_screen_on()
        path = checker._take_screenshot('test')
        if path:
            print(f"  ✓ 截图成功: {path}")
        else:
            print(f"  ✗ 截图失败")


def cmd_test_email(config_path: str) -> None:
    cfg = load_config(config_path)
    setup_logging(cfg)
    notifier = EmailNotifier(cfg['email'])
    print("发送测试邮件...")
    ok = notifier.send_anomaly_alert(
        url_id='test',
        url='https://example.com',
        label='测试站点',
        device_name='TestDevice',
        matched_keywords=['风险提示'],
        detection_method='ui_text',
        screenshot_path=None,
        first_detected=datetime.now(timezone.utc),
    )
    print(f"  {'✓ 发送成功' if ok else '✗ 发送失败，请检查邮件配置'}")


def main():
    parser = argparse.ArgumentParser(description='WeChat Link Monitor')
    parser.add_argument('--config', default='config.yaml', help='配置文件路径')
    parser.add_argument('--test-device', action='store_true', help='测试设备连接')
    parser.add_argument('--test-email', action='store_true', help='测试邮件发送')
    args = parser.parse_args()

    if args.test_device:
        cmd_test_device(args.config)
    elif args.test_email:
        cmd_test_email(args.config)
    else:
        Monitor(config_path=args.config).run()


if __name__ == '__main__':
    main()
